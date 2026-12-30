"""Private local state and transactions for a single protected service instance."""
from __future__ import annotations
import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from .core import MailboxError
from .runtime_security import ensure_private_directory, require_private_file, RuntimeSecurityError


class _Connection(sqlite3.Connection):
    audit_to_stderr: bool = False


class Store:
    def __init__(self, directory: Path, *, audit_to_stderr: bool = False):
        try:
            directory = ensure_private_directory(directory)
            self.path = directory / "mailbox-mcp.db"
            if not self.path.exists():
                flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                try:
                    fd = os.open(self.path, flags, 0o600)
                    os.close(fd)
                except FileExistsError:
                    pass
            require_private_file(self.path)
        except (OSError, RuntimeSecurityError):
            raise MailboxError("State must use an owned private directory and regular database file; symlinks and broad permissions are rejected.") from None
        self.audit_to_stderr = audit_to_stderr
        with self.connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA max_page_count=65536")
            con.executescript("""
                CREATE TABLE IF NOT EXISTS plans (
                    plan_id TEXT PRIMARY KEY, context_id TEXT NOT NULL,
                    status TEXT NOT NULL, expires_epoch REAL NOT NULL, payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    event TEXT NOT NULL, plan_id TEXT, details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS target_claims (
                    context_id TEXT NOT NULL, mailbox TEXT NOT NULL, delegate TEXT NOT NULL,
                    plan_id TEXT NOT NULL UNIQUE,
                    PRIMARY KEY(context_id, mailbox, delegate)
                );
                CREATE TABLE IF NOT EXISTS demo_mailboxes (
                    address TEXT PRIMARY KEY, object_id TEXT NOT NULL,
                    kind TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS demo_users (
                    address TEXT PRIMARY KEY, object_id TEXT NOT NULL, kind TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS demo_permissions (
                    mailbox TEXT NOT NULL, user TEXT NOT NULL,
                    full_access INTEGER NOT NULL DEFAULT 0, send_as INTEGER NOT NULL DEFAULT 0,
                    denied TEXT NOT NULL DEFAULT '[]', PRIMARY KEY(mailbox, user)
                );
            """)

    @contextmanager
    def connection(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        try:
            ensure_private_directory(self.path.parent)
            for name in (self.path, Path(str(self.path) + "-wal"), Path(str(self.path) + "-shm")):
                if name.exists() or name.is_symlink():
                    require_private_file(name)
        except (OSError, RuntimeSecurityError):
            raise MailboxError("The protected state path no longer passes its access checks.") from None
        con = sqlite3.connect(self.path, timeout=15, factory=_Connection)
        con.row_factory = sqlite3.Row
        con.audit_to_stderr = self.audit_to_stderr
        try:
            if immediate:
                con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @staticmethod
    def event(con: sqlite3.Connection, event: str, plan_id: str | None, details: dict) -> None:
        if con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] >= 100000:
            raise MailboxError("Audit capacity reached. Archive protected state under the retention runbook before continuing.")
        payload = json.dumps(details, sort_keys=True, separators=(",", ":"))
        con.execute("INSERT INTO audit(event, plan_id, details) VALUES (?, ?, ?)", (event, plan_id, payload))
        if getattr(con, "audit_to_stderr", False):
            # systemd/the collector owns the durable external copy. No tokens or raw errors.
            timestamp = con.execute("SELECT strftime('%Y-%m-%dT%H:%M:%fZ','now')").fetchone()[0]
            record = json.dumps({"source": "mcp-m365", "time": timestamp, "event": event,
                                 "plan_id": plan_id, "details": details}, sort_keys=True) + "\n"
            data = record.encode()
            while data:
                written = os.write(2, data)
                if written <= 0:
                    raise MailboxError("External audit delivery failed; review service state before retrying.")
                data = data[written:]

    def record_event(self, event: str, plan_id: str | None, details: dict) -> None:
        with self.connection(immediate=True) as con:
            self.event(con, event, plan_id, details)

    def create_plan(self, plan: dict, context_id: str, expires_epoch: float, *,
                    max_pending: int = 100, max_total: int = 10000, now: float = 0) -> None:
        with self.connection(immediate=True) as con:
            total = con.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
            active = con.execute("SELECT COUNT(*) FROM plans WHERE status IN ('pending','approved','applying','needs_review') AND expires_epoch>?", (now,)).fetchone()[0]
            if total >= max_total or active >= max_pending:
                raise MailboxError("The plan capacity limit was reached. An operator must review and archive state before more plans are created.")
            con.execute("INSERT INTO plans VALUES (?, ?, ?, ?, ?)",
                        (plan["plan_id"], context_id, plan["status"], expires_epoch, json.dumps(plan)))
            self.event(con, "plan_created", plan["plan_id"], {"mode": plan["mode"], "to_add": plan["to_add"],
                       "requester": plan.get("requester"), "approval_mode": plan.get("approval_mode")})
            if plan.get("approval_type") == "policy":
                self.event(con, "policy_authorised", plan["plan_id"],
                           {"requester": plan.get("requester"), "policy": plan.get("policy_fingerprint")})

    def load(self, plan_id: str, con: sqlite3.Connection | None = None) -> tuple[dict, str, float]:
        if con is None:
            with self.connection() as owned:
                return self.load(plan_id, owned)
        row = con.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            raise MailboxError("Plan unavailable in this service context.")
        try:
            plan = json.loads(row["payload"])
            if not isinstance(plan, dict) or plan.get("plan_id") != row["plan_id"] or plan.get("status") != row["status"]:
                raise ValueError("Invalid plan record")
            return plan, row["context_id"], row["expires_epoch"]
        except (ValueError, TypeError):
            raise MailboxError("Invalid stored plan. An operator must inspect protected service state.") from None

    @staticmethod
    def save(con: sqlite3.Connection, plan: dict) -> None:
        con.execute("UPDATE plans SET status=?, payload=? WHERE plan_id=?", (plan["status"], json.dumps(plan), plan["plan_id"]))

    @staticmethod
    def claim_target(con: sqlite3.Connection, context_id: str, plan: dict) -> None:
        cursor = con.execute("INSERT OR IGNORE INTO target_claims VALUES (?,?,?,?)",
                             (context_id, plan["mailbox"], plan["user"], plan["plan_id"]))
        if cursor.rowcount != 1:
            raise MailboxError("This mailbox/delegate has an in-flight or unresolved change. Reconcile that operation first.")

    @staticmethod
    def release_target(con: sqlite3.Connection, plan_id: str) -> None:
        con.execute("DELETE FROM target_claims WHERE plan_id=?", (plan_id,))

    def audit_events(self, limit: int = 20) -> list[dict]:
        limit = min(max(int(limit), 1), 200)
        with self.connection() as con:
            rows = con.execute("SELECT * FROM audit ORDER BY event_id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(row) | {"details": json.loads(row["details"])} for row in rows]
