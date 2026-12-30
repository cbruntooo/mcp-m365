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
    def remove(self, mailbox: str, user: str, permissions: list[str], expected: dict) -> dict: ...
    def review(self, mailbox: str) -> dict: ...


class MailboxService:
    def __init__(self, settings: Settings, store: Store, provider: Provider,
                 clock: Callable[[], float] = time.time, jira=None):
        self.settings = settings
        self.store = store
        self.provider = provider
        self.clock = clock
        self.jira = jira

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
        from .jira import JiraClient
        return cls(settings, store, provider, jira=JiraClient.from_env() if settings.mode == "exchange" else None)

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

    def plan_access(self, mailbox: str, user: str, permissions: list[str], reason: str,
                    action: str = "grant", ticket: str | None = None) -> dict:
        if action not in {"grant", "remove"}:
            raise MailboxError("Action must be grant or remove.")
        if ticket and self.jira is None:
            raise MailboxError("Configure Jira in live mode before linking a ticket.")
        permissions = requested_permissions(permissions)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise MailboxError("Supply a short reason or ticket reference, between 1 and 500 characters.")
        mailbox, user = self._scope(mailbox, user)
        snapshot = self._snapshot(mailbox, user)
        self._target(snapshot)
        missing = [permission for permission in permissions if snapshot.has(permission) == (action == "remove")]
        linked_ticket = self.jira.resolve(ticket) if ticket else None
        now = self.clock()
        plan = {
            "plan_id": uuid.uuid4().hex, "mode": self.settings.mode, "action": action,
            "jira": linked_ticket,
            "status": "pending" if missing else "no_change",
            "mailbox": mailbox, "user": user, "permissions": permissions,
            ("to_add" if action == "grant" else "to_remove"): missing,
            ("already_present" if action == "grant" else "already_absent"): [p for p in permissions if p not in missing],
            "reason": reason.strip(), "before": snapshot.as_dict(),
            "created_at": iso_time(now), "expires_at": iso_time(now + self.settings.plan_lifetime_seconds),
            "automapping_for_new_full_access": False,
            "notes": ["Only the listed direct permissions are changed; group-derived access is not evaluated.",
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
            action = plan.get("action", "grant")
            if action not in {"grant", "remove"}:
                raise MailboxError("Unsupported plan action.")
            removing = action == "remove"
            changes = plan["to_remove" if removing else "to_add"]
            changed_key, unchanged_key = ("removed", "already_absent") if removing else ("added", "already_present")
            if plan["status"] in {"applied", "no_change"}:
                return plan | {"idempotent_replay": True}
            if not self.settings.enable_writes:
                raise MailboxError("Live writes are disabled. Configure MAILBOX_MCP_ENABLE_WRITES=true after testing and reviewing the live setup.")
            self._unexpired(expires)
            if plan["status"] != "approved":
                raise MailboxError("This plan is not approved or is no longer applicable. Review it with the local approval command; otherwise create a new plan.")
            plan.update(status="applying", started_at=iso_time(self.clock()))
            self.store.save(con, plan)
            self.store.event(con, "apply_started", plan_id, {"mode": self.settings.mode, "action": action, "permissions": changes, "jira": plan.get("jira")})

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
            outcome = getattr(self.provider, action)(mailbox, user, changes, current.as_dict())
            if not isinstance(outcome, dict):
                raise ValueError("Invalid grant result")
            added, present, errors = outcome.get(changed_key), outcome.get(unchanged_key), outcome.get("errors")
            if not isinstance(added, list) or not isinstance(present, list) or not isinstance(errors, dict):
                raise ValueError("Incomplete grant result")
            if any(p not in changes for p in added + present):
                raise ValueError("Unexpected permission in result")
            if any(p not in set(changes) | {"verification"} for p in errors):
                raise ValueError("Unexpected error in result")
            if len(set(added)) != len(added) or len(set(present)) != len(present) or set(added) & set(present):
                raise ValueError("Inconsistent grant result")
            if not set(changes).issubset(set(added) | set(present) | set(errors)):
                raise ValueError("The provider did not account for every grant")
            after = Snapshot.parse(outcome["snapshot"]) if outcome.get("snapshot") is not None else None
            if after is not None and (after.mailbox_id != current.mailbox_id or after.user_id != current.user_id
                    or after.mailbox != mailbox or after.user != user or after.source != self.settings.mode):
                raise ValueError("Identity changed during grant")
            if after is not None:
                self._target(after)
            confirmed = bool(after and not after.denied_permissions
                             and all(after.has(p) != removing for p in plan["permissions"]))
            result = {
                "grant_attempted": not removing, "change_attempted": True, "action": action, changed_key: added, unchanged_key: present,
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
            return self._finish(plan, "needs_review", {"grant_attempted": not removing, "change_attempted": True, "action": action,
                "verification": "unknown",
                "message": "The provider did not return a complete result. Some changes may have been accepted. Inspect current permissions before preparing a new plan; do not blindly retry."})

    def review_access(self, mailboxes: list[str]) -> dict:
        from .reports import validate_review
        if not isinstance(mailboxes, list) or not 1 <= len(mailboxes) <= 20:
            raise MailboxError("Select between 1 and 20 allowed shared mailboxes.")
        selected = sorted(set(email_address(m) for m in mailboxes))
        if any(m not in self.settings.allowed_mailboxes for m in selected):
            raise MailboxError("A review mailbox is outside the configured allowlist.")
        results = []
        for mailbox in selected:
            try:
                results.append(validate_review(self.provider.review(mailbox), mailbox, self.settings.mode))
            except Exception:
                raise MailboxError("Mailbox review failed; no complete report is available. Check scope and provider permissions.") from None
        return {"checked_at": iso_time(self.clock()), "mode": self.settings.mode,
                "scope": "direct_entries_only", "complete": True, "mailboxes": results,
                "notes": ["Trustees are provider identifiers; groups, system entries and unresolved SIDs may appear.",
                          "Inherited and group-derived effective access are not calculated.",
                          "User-domain restrictions apply to individual changes, not trustee listings."]}

    def sync_jira(self, plan_id: str) -> dict:
        if self.jira is None or not self.jira.enable_comments:
            raise MailboxError("Configure Jira and explicitly enable comments before publishing.")
        plan_id = checked_plan_id(plan_id)
        with self.store.connection(immediate=True) as con:
            plan, context, _ = self.store.load(plan_id, con)
            self._bound(context)
            if not plan.get("jira") or plan["status"] != "applied" or plan.get("result", {}).get("verification") != "confirmed":
                raise MailboxError("Only a linked plan with a verified completed change can be published.")
            sync = plan.get("jira_sync", {})
            if sync.get("status") == "sent":
                return sync
            if sync.get("status") in {"sending", "needs_review"}:
                raise MailboxError("Previous Jira publication is uncertain; check the issue manually. No automatic retry.")
            plan["jira_sync"] = {"status": "sending"}
            self.store.save(con, plan)
            self.store.event(con, "jira_publish_started", plan_id, {"jira": plan["jira"]})
        try:
            comment_id = self.jira.publish(plan)
            outcome = {"status": "sent", "comment_id": comment_id}
        except Exception:
            outcome = {"status": "needs_review", "message": "Comment outcome uncertain. Inspect Jira manually; Exchange changes are not repeated."}
        with self.store.connection(immediate=True) as con:
            plan["jira_sync"] = outcome
            self.store.save(con, plan)
            self.store.event(con, "jira_publish_finished", plan_id, outcome)
        return outcome
