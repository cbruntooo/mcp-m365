"""Local SQLite state for plans, review records, audit events and demo permissions."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .core import MailboxError


class Store:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / "mailbox-mcp.db"
        if not self.path.exists():
            try:
                fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                os.close(fd)
            except FileExistsError:
                pass
        with self.connection() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
                CREATE TABLE IF NOT EXISTS plans (
                    plan_id TEXT PRIMARY KEY,
                    context_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    expires_epoch REAL NOT NULL,
                    payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                    event TEXT NOT NULL,
                    plan_id TEXT,
                    details TEXT NOT NULL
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
                    full_access INTEGER NOT NULL DEFAULT 0,
                    send_as INTEGER NOT NULL DEFAULT 0,
                    denied TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (mailbox, user)
                );
            """)

    @contextmanager
    def connection(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self.path, timeout=15)
        con.row_factory = sqlite3.Row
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
        con.execute("INSERT INTO audit(event, plan_id, details) VALUES (?, ?, ?)",
                    (event, plan_id, json.dumps(details, sort_keys=True)))

    def create_plan(self, plan: dict, context_id: str, expires_epoch: float) -> None:
        with self.connection(immediate=True) as con:
            con.execute("INSERT INTO plans VALUES (?, ?, ?, ?, ?)",
                        (plan["plan_id"], context_id, plan["status"], expires_epoch, json.dumps(plan)))
            self.event(con, "plan_created", plan["plan_id"], {"mode": plan["mode"], "action": plan.get("action", "grant"),
                "permissions": plan.get("to_add", plan.get("to_remove", [])), "jira": plan.get("jira")})

    def load(self, plan_id: str, con: sqlite3.Connection | None = None) -> tuple[dict, str, float]:
        if con is None:
            with self.connection() as owned:
                return self.load(plan_id, owned)
        row = con.execute("SELECT * FROM plans WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            raise MailboxError("Plan not found. Use the same mode and state directory as the MCP server.")
        return json.loads(row["payload"]), row["context_id"], row["expires_epoch"]

    def save(self, con: sqlite3.Connection, plan: dict) -> None:
        con.execute("UPDATE plans SET status=?, payload=? WHERE plan_id=?",
                    (plan["status"], json.dumps(plan), plan["plan_id"]))

    def audit_events(self, limit: int = 20) -> list[dict]:
        with self.connection() as con:
            rows = con.execute("SELECT * FROM audit ORDER BY event_id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(row) | {"details": json.loads(row["details"])} for row in rows]

