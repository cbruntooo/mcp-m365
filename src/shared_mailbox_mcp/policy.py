"""Administrator-managed, exact live authorisation policy; no policy comes from tools."""
from __future__ import annotations
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

from .core import MailboxError, email_address, requested_permissions
from .identity import Principal, object_id

ROLES = {"read": "M365.Read", "request": "M365.Request", "approve": "M365.Approve", "apply": "M365.Apply"}
_MAX_POLICY = 128 * 1024


def _read(path: Path) -> dict:
    from .runtime_security import require_private_file
    try:
        secure = require_private_file(path)
        with secure.open("rb") as stream:
            raw = stream.read(_MAX_POLICY + 1)
        if len(raw) > _MAX_POLICY:
            raise ValueError("Oversized policy")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Invalid policy")
        return data
    except (OSError, ValueError, TypeError):
        raise MailboxError("The live policy must be a private, regular JSON file with valid configuration.") from None


def _digest(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class MailboxRule:
    delegates: Mapping[str, frozenset[str]]
    requesters: frozenset[str]
    approvers: frozenset[str]
    executors: frozenset[str]
    approval_mode: str


@dataclass(frozen=True)
class Policy:
    tenant_id: str
    mailboxes: Mapping[str, MailboxRule]
    fingerprint: str
    path: Path

    @classmethod
    def from_file(cls, path: str | Path) -> "Policy":
        path = Path(path).expanduser().absolute()
        data = _read(path)
        try:
            if set(data) != {"tenant_id", "mailboxes"}:
                raise ValueError("Unknown policy fields")
            tenant = object_id(data["tenant_id"])
            entries = data["mailboxes"]
            if not isinstance(entries, dict) or not 1 <= len(entries) <= 200:
                raise ValueError("Invalid mailbox policy")
            rules = {}
            for address, entry in entries.items():
                mailbox = email_address(address)
                if address != mailbox or mailbox in rules or not isinstance(entry, dict):
                    raise ValueError("Use canonical exact addresses")
                if set(entry) != {"delegates", "requesters", "approvers", "executors", "approval_mode"}:
                    raise ValueError("Unknown mailbox policy fields")
                mode = entry["approval_mode"]
                if mode not in {"policy", "review"}:
                    raise ValueError("Select an explicit approval mode")
                delegates = entry["delegates"]
                if not isinstance(delegates, dict) or not 1 <= len(delegates) <= 500:
                    raise ValueError("Invalid delegate policy")
                permitted = {}
                for delegate, permissions in delegates.items():
                    canonical = email_address(delegate)
                    if canonical != delegate or canonical == mailbox:
                        raise ValueError("Use exact eligible delegates")
                    permitted[canonical] = frozenset(requested_permissions(permissions))
                principals = {}
                for field in ("requesters", "approvers", "executors"):
                    values = entry[field]
                    if not isinstance(values, list) or len(values) > 200 or any(not isinstance(v, str) for v in values):
                        raise ValueError("Invalid operator policy")
                    principals[field] = frozenset(object_id(v) for v in values)
                if not principals["requesters"] or not principals["executors"]:
                    raise ValueError("Requester and executor policy is required")
                if mode == "review" and not principals["approvers"]:
                    raise ValueError("Review mode requires approvers")
                rules[mailbox] = MailboxRule(MappingProxyType(permitted), approval_mode=mode, **principals)
            return cls(tenant, MappingProxyType(rules), _digest(data), path)
        except (KeyError, ValueError, TypeError, MailboxError):
            raise MailboxError("Invalid live policy: specify exact targets, permissions, operator IDs and approval mode.") from None

    def assert_current(self) -> None:
        if _digest(_read(self.path)) != self.fingerprint:
            raise MailboxError("The authorisation policy changed. Restart the service and prepare a fresh plan.")

    def visible_mailboxes(self, principal: Principal) -> list[str]:
        self.assert_current()
        if not isinstance(principal, Principal) or principal.tenant_id != self.tenant_id:
            raise MailboxError("This identity is not authorised for the service.")
        return sorted(address for address, rule in self.mailboxes.items()
                      if principal.object_id in rule.requesters | rule.approvers | rule.executors)

    def require(self, principal: Principal | None, action: str, mailbox: str,
                user: str | None = None, permissions: list[str] | None = None) -> MailboxRule:
        self.assert_current()
        if not isinstance(principal, Principal) or principal.tenant_id != self.tenant_id:
            raise MailboxError("An authenticated, authorised operator is required.")
        rule = self.mailboxes.get(mailbox)
        if rule is None or ROLES[action] not in principal.roles:
            raise MailboxError("This operator is not authorised for the requested action and mailbox.")
        allowed = {"read": rule.requesters | rule.approvers | rule.executors,
                   "request": rule.requesters, "approve": rule.approvers, "apply": rule.executors}[action]
        if principal.object_id not in allowed:
            raise MailboxError("This operator is not authorised for the requested action and mailbox.")
        if user is not None and user not in rule.delegates:
            raise MailboxError("The delegate is not explicitly authorised for this mailbox.")
        if permissions is not None and not set(permissions).issubset(rule.delegates.get(user, frozenset())):
            raise MailboxError("The requested permissions exceed the configured delegate policy.")
        return rule
