"""Persistent, synthetic Exchange-like data. This module never makes network calls."""

from __future__ import annotations

import json
import sqlite3

from .core import MailboxError, Snapshot, requested_permissions
from .store import Store


class DemoProvider:
    def __init__(self, store: Store):
        self.store = store
        with store.connection(immediate=True) as con:
            con.executemany("INSERT OR IGNORE INTO demo_mailboxes VALUES (?, ?, ?, ?)", [
                ("finance@example.com", "demo-mailbox-finance", "SharedMailbox", 0),
                ("support@example.com", "demo-mailbox-support", "SharedMailbox", 0),
                ("hidden@example.com", "demo-mailbox-hidden", "SharedMailbox", 1),
                ("personal@example.com", "demo-mailbox-personal", "UserMailbox", 0),
            ])
            con.executemany("INSERT OR IGNORE INTO demo_users VALUES (?, ?, ?)", [
                ("jane@example.com", "demo-user-jane", "UserMailbox"),
                ("alex@example.com", "demo-user-alex", "UserMailbox"),
                ("team@example.com", "demo-group-team", "MailUniversalSecurityGroup"),
            ])
            con.execute("INSERT OR IGNORE INTO demo_permissions(mailbox,user,full_access) VALUES (?,?,1)",
                        ("finance@example.com", "alex@example.com"))

    def _inspect(self, con: sqlite3.Connection, mailbox: str, user: str) -> dict:
        target = con.execute("SELECT * FROM demo_mailboxes WHERE address=?", (mailbox,)).fetchone()
        delegate = con.execute("SELECT * FROM demo_users WHERE address=?", (user,)).fetchone()
        if target is None or delegate is None:
            raise MailboxError("Demo mailbox or user not found. Try finance@example.com and jane@example.com.")
        rights = con.execute("SELECT * FROM demo_permissions WHERE mailbox=? AND user=?", (mailbox, user)).fetchone()
        return {
            "mailbox": mailbox, "mailbox_id": target["object_id"], "mailbox_type": target["kind"],
            "user": user, "user_id": delegate["object_id"], "user_type": delegate["kind"],
            "full_access": bool(rights["full_access"]) if rights else False,
            "send_as": bool(rights["send_as"]) if rights else False,
            "denied_permissions": json.loads(rights["denied"]) if rights else [],
            "hidden_from_address_lists": bool(target["hidden"]), "source": "demo",
        }

    def inspect(self, mailbox: str, user: str) -> dict:
        with self.store.connection() as con:
            return self._inspect(con, mailbox, user)

    def grant(self, mailbox: str, user: str, permissions: list[str], expected: dict) -> dict:
        permissions = requested_permissions(permissions)
        with self.store.connection(immediate=True) as con:
            current = Snapshot.parse(self._inspect(con, mailbox, user))
            if current != Snapshot.parse(expected):
                raise MailboxError("The permissions changed before the demo grant. Prepare a fresh plan.")
            added = [p for p in permissions if not current.has(p)]
            already = [p for p in permissions if current.has(p)]
            con.execute("""INSERT INTO demo_permissions(mailbox,user,full_access,send_as)
                VALUES (?,?,?,?) ON CONFLICT(mailbox,user) DO UPDATE SET
                full_access=excluded.full_access,send_as=excluded.send_as""",
                (mailbox, user, int(current.full_access or "FullAccess" in added),
                 int(current.send_as or "SendAs" in added)))
            return {"added": added, "already_present": already, "errors": {},
                    "snapshot": self._inspect(con, mailbox, user)}


    def remove(self, mailbox: str, user: str, permissions: list[str], expected: dict) -> dict:
        permissions = requested_permissions(permissions)
        with self.store.connection(immediate=True) as con:
            current = Snapshot.parse(self._inspect(con, mailbox, user))
            if current != Snapshot.parse(expected):
                raise MailboxError("State changed before removal; prepare a fresh plan.")
            removed = [p for p in permissions if current.has(p)]
            con.execute("UPDATE demo_permissions SET full_access=?, send_as=? WHERE mailbox=? AND user=?",
                        (int(current.full_access and "FullAccess" not in removed),
                         int(current.send_as and "SendAs" not in removed), mailbox, user))
            return {"removed": removed, "already_absent": [p for p in permissions if p not in removed],
                    "errors": {}, "snapshot": self._inspect(con, mailbox, user)}

    def review(self, mailbox: str) -> dict:
        with self.store.connection() as con:
            target = con.execute("SELECT * FROM demo_mailboxes WHERE address=?", (mailbox,)).fetchone()
            if target is None or target["kind"] != "SharedMailbox":
                raise MailboxError("Review target must be a shared mailbox.")
            rows = con.execute("SELECT * FROM demo_permissions WHERE mailbox=?", (mailbox,)).fetchall()
            entries = []
            for row in rows:
                for permission, column in (("FullAccess", "full_access"), ("SendAs", "send_as")):
                    if row[column]:
                        entries.append({"trustee": row["user"], "permission": permission, "access_type": "Allow"})
                for permission in json.loads(row["denied"]):
                    entries.append({"trustee": row["user"], "permission": permission, "access_type": "Deny"})
            return {"mailbox": mailbox, "mailbox_id": target["object_id"], "source": "demo", "entries": entries}
