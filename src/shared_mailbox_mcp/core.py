"""Small domain types shared by the service, demo backend and CLI."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any

PERMISSIONS = ("FullAccess", "SendAs")
EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9](?:[A-Za-z0-9.\-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}\Z")
PLAN_ID = re.compile(r"[a-f0-9]{32}\Z")


class MailboxError(RuntimeError):
    """An error whose text is safe to show to an MCP client."""


def email_address(value: str) -> str:
    if not isinstance(value, str) or len(value) > 254 or not EMAIL.fullmatch(value):
        raise MailboxError("Use an exact email address, not a display name, wildcard or command.")
    return value.lower()


def checked_plan_id(value: str) -> str:
    if not isinstance(value, str) or not PLAN_ID.fullmatch(value):
        raise MailboxError("Invalid plan ID. Copy the plan_id returned by the planning tool.")
    return value


def iso_time(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds")


def requested_permissions(values: list[str]) -> list[str]:
    if not isinstance(values, list) or not values or any(v not in PERMISSIONS for v in values):
        raise MailboxError("Request FullAccess, SendAs, or both. Other permission types are not supported.")
    return [permission for permission in PERMISSIONS if permission in values]


@dataclass(frozen=True, slots=True)
class Snapshot:
    mailbox: str
    mailbox_id: str
    mailbox_type: str
    user: str
    user_id: str
    user_type: str
    full_access: bool
    send_as: bool
    denied_permissions: tuple[str, ...]
    hidden_from_address_lists: bool
    source: str

    @classmethod
    def parse(cls, value: Any) -> "Snapshot":
        if not isinstance(value, dict):
            raise MailboxError("The provider did not return a usable permission snapshot.")
        required = set(cls.__dataclass_fields__)
        if not required.issubset(value):
            raise MailboxError("The provider returned an incomplete permission snapshot.")
        for key in ("full_access", "send_as", "hidden_from_address_lists"):
            if type(value[key]) is not bool:
                raise MailboxError("The provider returned an ambiguous permission value.")
        for key in ("mailbox_id", "user_id", "mailbox_type", "user_type", "source"):
            if not isinstance(value[key], str) or not value[key]:
                raise MailboxError("The provider returned an incomplete identity.")
        denied = value["denied_permissions"]
        if not isinstance(denied, (list, tuple)) or any(p not in PERMISSIONS for p in denied):
            raise MailboxError("The provider returned an invalid deny-permission result.")
        return cls(
            mailbox=email_address(value["mailbox"]),
            mailbox_id=value["mailbox_id"],
            mailbox_type=value["mailbox_type"],
            user=email_address(value["user"]),
            user_id=value["user_id"],
            user_type=value["user_type"],
            full_access=value["full_access"],
            send_as=value["send_as"],
            denied_permissions=tuple(sorted(set(denied))),
            hidden_from_address_lists=value["hidden_from_address_lists"],
            source=value["source"],
        )

    def as_dict(self) -> dict:
        result = asdict(self)
        result["denied_permissions"] = list(self.denied_permissions)
        return result

    def has(self, permission: str) -> bool:
        return self.full_access if permission == "FullAccess" else self.send_as
