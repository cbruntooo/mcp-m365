"""The workflow, independent of MCP: inspect, plan, review, recheck and grant."""

from __future__ import annotations

import time
import uuid
from typing import Callable, Protocol

from .config import Settings
from .core import MailboxError, Snapshot, checked_plan_id, email_address, iso_time, requested_permissions
from .demo import DemoProvider
from .store import Store


class Provider(Protocol):
    def inspect(self, mailbox: str, user: str) -> dict: ...
    def grant(self, mailbox: str, user: str, permissions: list[str], expected: dict) -> dict: ...


class MailboxService:
    def __init__(self, settings: Settings, store: Store, provider: Provider,
                 clock: Callable[[], float] = time.time):
        self.settings = settings
        self.store = store
        self.provider = provider
        self.clock = clock

    @classmethod
    def from_env(cls) -> "MailboxService":
        settings = Settings.from_env()
        store = Store(settings.state_dir)
        if settings.mode == "demo":
            provider = DemoProvider(store)
        else:
            from .exchange import ExchangeProvider
            try:
                provider = ExchangeProvider()
            except Exception:
                raise MailboxError("Exchange configuration is incomplete. Follow docs/CONNECT_EXCHANGE.md and check the local environment.") from None
        return cls(settings, store, provider)

    def info(self) -> dict:
        result = {
            "name": "Shared Mailbox MCP", "version": "0.1.0", "mode": self.settings.mode,
            "transport": "local_stdio", "writes_enabled": self.settings.enable_writes,
            "supported_permissions": ["FullAccess", "SendAs"],
            "permission_scope": "direct_individual_grants_only",
            "approval": "local_terminal_command", "plan_lifetime_seconds": self.settings.plan_lifetime_seconds,
            "tenant": self.settings.organization,
            "allowed_mailboxes": sorted(self.settings.allowed_mailboxes),
            "allowed_user_domains": sorted(self.settings.allowed_user_domains),
            "notes": ["The MCP server does not read or send email.",
                      "Group membership and effective access are not calculated.",
                      "Approval is a local review workflow, not an isolation boundary from a trusted host with shell access."],
        }
        if self.settings.mode == "demo":
            result["demo"] = {"mailbox": "finance@example.com", "user": "jane@example.com",
                              "synthetic_data": True, "contacts_microsoft": False}
        return result

    def _scope(self, mailbox: str, user: str) -> tuple[str, str]:
        mailbox, user = email_address(mailbox), email_address(user)
        if mailbox not in self.settings.allowed_mailboxes:
            raise MailboxError("This mailbox is outside the configured mailbox allowlist.")
        if user.split("@", 1)[1] not in self.settings.allowed_user_domains:
            raise MailboxError("This user's domain is outside the configured user-domain allowlist.")
        if mailbox == user:
            raise MailboxError("The shared mailbox and delegate must be different addresses.")
        return mailbox, user

    def _snapshot(self, mailbox: str, user: str) -> Snapshot:
        try:
            snapshot = Snapshot.parse(self.provider.inspect(mailbox, user))
        except MailboxError:
            raise
        except Exception:
            raise MailboxError("The provider lookup failed. Check the exact addresses, connection configuration and Exchange permissions. No grant was attempted.") from None
        if snapshot.mailbox != mailbox or snapshot.user != user or snapshot.source != self.settings.mode:
            raise MailboxError("The provider identity did not match the requested addresses and backend.")
        return snapshot

    @staticmethod
    def _target(snapshot: Snapshot) -> None:
        if snapshot.mailbox_type != "SharedMailbox":
            raise MailboxError("The target must be a SharedMailbox. Personal mailboxes are outside this project's scope.")
        if snapshot.user_type != "UserMailbox":
            raise MailboxError("This version supports individual UserMailbox delegates; groups and external mail users are not supported.")
        if snapshot.denied_permissions:
            raise MailboxError("A deny permission was reported. Resolve it manually before preparing a grant.")
        if snapshot.hidden_from_address_lists:
            raise MailboxError("The mailbox is hidden from address lists. Review its visibility before granting delegation.")

    def inspect_access(self, mailbox: str, user: str) -> dict:
        mailbox, user = self._scope(mailbox, user)
        snapshot = self._snapshot(mailbox, user)
        return {
            "mode": self.settings.mode, "checked_at": iso_time(self.clock()),
            "scope": "direct_permissions_only", "access": snapshot.as_dict(),
            "notes": ["False means no direct allow grant was found; access through groups is not evaluated.",
                      "FullAccess and SendAs are independent permissions.",
                      "This check does not establish that the user can sign in or that Outlook has finished updating."],
        }

    def plan_access(self, mailbox: str, user: str, permissions: list[str], reason: str) -> dict:
        permissions = requested_permissions(permissions)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise MailboxError("Supply a short reason or ticket reference, between 1 and 500 characters.")
        mailbox, user = self._scope(mailbox, user)
        snapshot = self._snapshot(mailbox, user)
        self._target(snapshot)
        missing = [permission for permission in permissions if not snapshot.has(permission)]
        now = self.clock()
        plan = {
            "plan_id": uuid.uuid4().hex, "mode": self.settings.mode,
            "status": "pending" if missing else "no_change",
            "mailbox": mailbox, "user": user, "permissions": permissions,
            "to_add": missing, "already_present": [p for p in permissions if p not in missing],
            "reason": reason.strip(), "before": snapshot.as_dict(),
            "created_at": iso_time(now), "expires_at": iso_time(now + self.settings.plan_lifetime_seconds),
            "automapping_for_new_full_access": False,
            "notes": ["This plan adds direct grants only; existing permissions will not be removed.",
                      "Effective group access and existing automapping settings are not inspected.",
                      "Review and approve this exact plan in the local terminal before applying it."],
        }
        self.store.create_plan(plan, self.settings.context_id, now + self.settings.plan_lifetime_seconds)
        return plan

    def _bound(self, context_id: str) -> None:
        if context_id != self.settings.context_id:
            raise MailboxError("This plan belongs to another backend, tenant, app or allowlist. Create a fresh plan in the current context.")

    def _unexpired(self, expires: float) -> None:
        if self.clock() >= expires:
            raise MailboxError("This plan has expired. Prepare a fresh plan using current permissions.")

    def get_plan(self, plan_id: str) -> dict:
        plan, context, expires = self.store.load(checked_plan_id(plan_id))
        self._bound(context)
        if plan["status"] in {"pending", "approved"} and self.clock() >= expires:
            return plan | {"status": "expired"}
        return plan

    def approve_plan(self, plan_id: str, actor: str) -> dict:
        """Local review operation. Deliberately not exposed as an MCP tool."""
        plan_id = checked_plan_id(plan_id)
        if not isinstance(actor, str) or not actor.strip() or len(actor) > 200:
            raise MailboxError("A local reviewer name is required.")
        with self.store.connection(immediate=True) as con:
            plan, context, expires = self.store.load(plan_id, con)
            self._bound(context)
            self._unexpired(expires)
            if plan["status"] == "no_change":
                return plan
            if plan["status"] != "pending":
                raise MailboxError("Only a pending plan can be approved. Check the plan's current status.")
            plan.update(status="approved", approved_by=actor.strip(), approved_at=iso_time(self.clock()))
            self.store.save(con, plan)
            self.store.event(con, "plan_approved", plan_id, {"actor": actor.strip()})
            return plan

    def _finish(self, plan: dict, status: str, result: dict) -> dict:
        plan.update(status=status, completed_at=iso_time(self.clock()), result=result)
        with self.store.connection(immediate=True) as con:
            self.store.save(con, plan)
            self.store.event(con, "apply_finished", plan["plan_id"], {"status": status, "result": result})
        return plan

    def apply_plan(self, plan_id: str) -> dict:
        plan_id = checked_plan_id(plan_id)
        with self.store.connection(immediate=True) as con:
            plan, context, expires = self.store.load(plan_id, con)
            self._bound(context)
            if plan["status"] in {"applied", "no_change"}:
                return plan | {"idempotent_replay": True}
            if not self.settings.enable_writes:
                raise MailboxError("Live writes are disabled. Configure MAILBOX_MCP_ENABLE_WRITES=true after testing and reviewing the live setup.")
            self._unexpired(expires)
            if plan["status"] != "approved":
                raise MailboxError("This plan is not approved or is no longer applicable. Review it with the local approval command; otherwise create a new plan.")
            plan.update(status="applying", started_at=iso_time(self.clock()))
            self.store.save(con, plan)
            self.store.event(con, "apply_started", plan_id, {"mode": self.settings.mode, "to_add": plan["to_add"]})

        # Claim the plan before any remote call. A second process cannot replay a grant
        # while the first one is in flight, and a crashed/unknown operation needs review.
        try:
            mailbox, user = self._scope(plan["mailbox"], plan["user"])
            current = self._snapshot(mailbox, user)
            self._target(current)
            if current != Snapshot.parse(plan["before"]):
                return self._finish(plan, "stale", {"changed": False,
                    "message": "The identity or permission state changed after planning. No grant was attempted; create a new plan.",
                    "current": current.as_dict()})
        except MailboxError as exc:
            return self._finish(plan, "needs_review", {"grant_attempted": False, "message": str(exc)})
        except Exception:
            return self._finish(plan, "needs_review", {"grant_attempted": False,
                "message": "The pre-change check failed. Inspect access before preparing a new plan."})

        try:
            outcome = self.provider.grant(mailbox, user, plan["to_add"], current.as_dict())
            if not isinstance(outcome, dict):
                raise ValueError("Invalid grant result")
            added, present, errors = outcome.get("added"), outcome.get("already_present"), outcome.get("errors")
            if not isinstance(added, list) or not isinstance(present, list) or not isinstance(errors, dict):
                raise ValueError("Incomplete grant result")
            if any(p not in plan["to_add"] for p in added + present):
                raise ValueError("Unexpected permission in result")
            if any(p not in set(plan["to_add"]) | {"verification"} for p in errors):
                raise ValueError("Unexpected error in result")
            if len(set(added)) != len(added) or len(set(present)) != len(present) or set(added) & set(present):
                raise ValueError("Inconsistent grant result")
            if not set(plan["to_add"]).issubset(set(added) | set(present) | set(errors)):
                raise ValueError("The provider did not account for every grant")
            after = Snapshot.parse(outcome["snapshot"]) if outcome.get("snapshot") is not None else None
            if after is not None and (after.mailbox_id != current.mailbox_id or after.user_id != current.user_id
                    or after.mailbox != mailbox or after.user != user or after.source != self.settings.mode):
                raise ValueError("Identity changed during grant")
            if after is not None:
                self._target(after)
            confirmed = bool(after and not after.denied_permissions
                             and all(after.has(p) for p in plan["permissions"]))
            result = {
                "grant_attempted": True, "added": added, "already_present": present,
                "errors": {p: ("The post-change check failed. Inspect current permissions before retrying."
                               if p == "verification" else
                               "The provider did not confirm this grant. Inspect current permissions before retrying.")
                           for p in errors},
                "verification": "confirmed" if confirmed and not errors else "needs_review",
                "access": after.as_dict() if after else None,
                "message": ("The requested direct permissions were verified." if confirmed and not errors else
                            "The operation was only partly confirmed or the result has not propagated. Inspect access; changes are not automatically rolled back or retried."),
            }
            return self._finish(plan, "applied" if confirmed and not errors else "needs_review", result)
        except Exception:
            return self._finish(plan, "needs_review", {"grant_attempted": True,
                "verification": "unknown",
                "message": "The provider did not return a complete result. Some changes may have been accepted. Inspect current permissions before preparing a new plan; do not blindly retry."})
