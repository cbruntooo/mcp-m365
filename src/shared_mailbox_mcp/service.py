"""Inspect, policy-authorise or review, recheck and apply narrowly scoped changes."""
from __future__ import annotations
from functools import wraps
import hashlib
import json
import time
import uuid
from typing import Callable, Protocol
from .config import Settings
from .core import MailboxError, Snapshot, checked_plan_id, email_address, iso_time, requested_permissions
from .demo import DemoProvider
from .identity import Principal
from .store import Store


class Provider(Protocol):
    def inspect(self, mailbox: str, user: str) -> dict: ...
    def grant(self, mailbox: str, user: str, permissions: list[str], expected: dict) -> dict: ...


def audited(action: str):
    def decorate(function):
        @wraps(function)
        def invoke(self, *args, **kwargs):
            try:
                return function(self, *args, **kwargs)
            except MailboxError:
                principal = kwargs.get("principal")
                self.store.record_event("request_denied", None,
                                        {"action": action, "actor": principal.as_dict() if isinstance(principal, Principal) else None})
                raise
        return invoke
    return decorate


_PLAN_FIELDS = ("plan_id", "mode", "mailbox", "user", "permissions", "to_add", "already_present", "reason",
                "before", "created_at", "expires_at", "automapping_for_new_full_access", "requester",
                "approval_mode", "policy_fingerprint")


def plan_digest(plan: dict, context: str) -> str:
    # A review/version binding, not a claim of integrity against the service account.
    data = {key: plan.get(key) for key in _PLAN_FIELDS}
    data["context"] = context
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class MailboxService:
    def __init__(self, settings: Settings, store: Store, provider: Provider,
                 clock: Callable[[], float] = time.time):
        self.settings, self.store, self.provider, self.clock = settings, store, provider, clock

    @classmethod
    def from_env(cls) -> "MailboxService":
        settings = Settings.from_env()
        store = Store(settings.state_dir, audit_to_stderr=settings.mode == "exchange")
        if settings.mode == "demo":
            provider = DemoProvider(store)
        else:
            from .exchange import ExchangeProvider
            try:
                provider = ExchangeProvider()
            except Exception:
                raise MailboxError("Exchange configuration is incomplete. Check the protected service deployment.") from None
        return cls(settings, store, provider)

    def _authorise(self, principal: Principal | None, action: str, mailbox: str,
                   user: str | None = None, permissions: list[str] | None = None):
        if self.settings.mode == "demo":
            return None
        if self.settings.policy is None:
            raise MailboxError("Live actions require a protected authorisation policy.")
        return self.settings.policy.require(principal, action, mailbox, user, permissions)

    @audited("status")
    def info(self, *, principal: Principal | None = None) -> dict:
        mailboxes = sorted(self.settings.allowed_mailboxes)
        modes = {}
        if self.settings.mode == "exchange":
            if self.settings.policy is None or not isinstance(principal, Principal):
                raise MailboxError("An authenticated operator is required.")
            mailboxes = [address for address in self.settings.policy.visible_mailboxes(principal)
                         if address in self.settings.allowed_mailboxes]
            if not mailboxes or not principal.roles.intersection({"M365.Read", "M365.Request", "M365.Approve", "M365.Apply"}):
                raise MailboxError("This operator is not authorised for this service.")
            modes = {address: self.settings.policy.mailboxes[address].approval_mode for address in mailboxes}
        result = {"name": "Shared Mailbox MCP", "version": "0.2.0", "mode": self.settings.mode,
                  "transport": "local_stdio" if self.settings.mode == "demo" else "authenticated_http",
                  "writes_enabled": self.settings.enable_writes, "supported_permissions": ["FullAccess", "SendAs"],
                  "permission_scope": "direct_individual_grants_only",
                  "approval": "local_demo_review" if self.settings.mode == "demo" else "configured_policy_or_independent_review",
                  "approval_modes": modes, "plan_lifetime_seconds": self.settings.plan_lifetime_seconds,
                  "tenant": self.settings.organization, "allowed_mailboxes": mailboxes,
                  "allowed_user_domains": sorted(self.settings.allowed_user_domains),
                  "notes": ["This MCP does not read or send email.", "Group-derived effective access is not calculated.",
                            "Live policy-authorised plans can be applied without a separate approval prompt."]}
        if self.settings.mode == "demo":
            result["demo"] = {"mailbox": "finance@example.com", "user": "jane@example.com", "synthetic_data": True, "contacts_microsoft": False}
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
            raise MailboxError("The provider lookup failed. Check exact addresses, connection configuration and Exchange permissions. No grant was attempted.") from None
        if snapshot.mailbox != mailbox or snapshot.user != user or snapshot.source != self.settings.mode:
            raise MailboxError("The provider identity did not match the requested addresses and backend.")
        return snapshot

    @staticmethod
    def _target(snapshot: Snapshot) -> None:
        if snapshot.mailbox_type != "SharedMailbox":
            raise MailboxError("The target must be a SharedMailbox.")
        if snapshot.user_type != "UserMailbox":
            raise MailboxError("This version supports individual UserMailbox delegates only.")
        if snapshot.denied_permissions:
            raise MailboxError("A deny permission was reported. Resolve it manually before preparing a grant.")
        if snapshot.hidden_from_address_lists:
            raise MailboxError("The mailbox is hidden from address lists. Review its visibility before granting delegation.")

    @audited("inspect")
    def inspect_access(self, mailbox: str, user: str, *, principal: Principal | None = None) -> dict:
        mailbox, user = self._scope(mailbox, user)
        self._authorise(principal, "read", mailbox, user)
        snapshot = self._snapshot(mailbox, user)
        self.store.record_event("access_inspected", None, {"mailbox": mailbox, "delegate": user,
                               "actor": principal.as_dict() if principal else None})
        return {"mode": self.settings.mode, "checked_at": iso_time(self.clock()), "scope": "direct_permissions_only",
                "access": snapshot.as_dict(), "notes": ["False means no direct allow grant was found; group access is not evaluated.",
                "FullAccess and SendAs are independent.", "This does not establish sign-in or Outlook propagation."]}

    @audited("plan")
    def plan_access(self, mailbox: str, user: str, permissions: list[str], reason: str, *, principal: Principal | None = None) -> dict:
        permissions = requested_permissions(permissions)
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 500:
            raise MailboxError("Supply a reason or ticket reference between 1 and 500 characters.")
        mailbox, user = self._scope(mailbox, user)
        rule = self._authorise(principal, "request", mailbox, user, permissions)
        approval_mode = rule.approval_mode if rule else "demo_review"
        if approval_mode == "policy":
            self._authorise(principal, "apply", mailbox, user, permissions)
        snapshot = self._snapshot(mailbox, user)
        self._target(snapshot)
        missing = [permission for permission in permissions if not snapshot.has(permission)]
        now = self.clock()
        plan = {"plan_id": uuid.uuid4().hex, "mode": self.settings.mode,
                "status": "pending" if missing else "no_change", "mailbox": mailbox, "user": user,
                "permissions": permissions, "to_add": missing, "already_present": [p for p in permissions if p not in missing],
                "reason": reason.strip(), "before": snapshot.as_dict(), "created_at": iso_time(now),
                "expires_at": iso_time(now + self.settings.plan_lifetime_seconds), "automapping_for_new_full_access": False,
                "requester": principal.as_dict() if principal else None, "approval_mode": approval_mode,
                "policy_fingerprint": self.settings.policy.fingerprint if self.settings.policy else None,
                "notes": ["Only missing direct grants are added. Existing grants are not removed.",
                          "Policy mode is administrator pre-authorisation, not a claim of human review.",
                          "Review mode requires a different authorised reviewer; demo review is local only."]}
        if missing and approval_mode == "policy":
            plan.update(status="approved", approval_type="policy", approved_at=iso_time(now),
                        approved_by={"type": "policy", "fingerprint": self.settings.policy.fingerprint})
        plan["plan_digest"] = plan_digest(plan, self.settings.context_id)
        self.store.create_plan(plan, self.settings.context_id, now + self.settings.plan_lifetime_seconds,
                               max_pending=self.settings.max_pending_plans, max_total=self.settings.max_total_plans, now=now)
        return plan

    def _bound(self, context_id: str) -> None:
        if context_id != self.settings.context_id:
            raise MailboxError("This plan belongs to another backend, tenant, app, allowlist or policy. Create a fresh plan.")

    def _unexpired(self, expires: float) -> None:
        if self.clock() >= expires:
            raise MailboxError("This plan has expired. Prepare a fresh plan using current permissions.")

    def _checked_plan(self, plan: dict, context: str, *, historical: bool = False) -> None:
        if historical and self.settings.mode == "exchange" and plan.get("status") in {"needs_review", "applying"}:
            if (plan.get("mode") != "exchange" or self.settings.policy is None
                    or (plan.get("requester") or {}).get("tenant_id") != self.settings.policy.tenant_id):
                raise MailboxError("This unresolved plan belongs to another tenant.")
        else:
            self._bound(context)
        if plan.get("plan_digest") != plan_digest(plan, context):
            raise MailboxError("The stored plan no longer matches its reviewed content. Prepare a fresh plan after operator inspection.")

    def _can_view(self, plan: dict, principal: Principal | None) -> None:
        if self.settings.mode == "demo":
            return
        if not isinstance(principal, Principal):
            raise MailboxError("An authenticated operator is required.")
        if plan.get("requester") and principal.key == self._requester_key(plan):
            self._authorise(principal, "request", plan["mailbox"], plan["user"], plan["permissions"])
        else:
            self._authorise(principal, "approve", plan["mailbox"], plan["user"], plan["permissions"])

    @staticmethod
    def _requester_key(plan: dict) -> str:
        requester = plan.get("requester") or {}
        return f"{requester.get('tenant_id')}:{requester.get('object_id')}"

    @audited("get_plan")
    def get_plan(self, plan_id: str, *, principal: Principal | None = None) -> dict:
        plan, context, expires = self.store.load(checked_plan_id(plan_id))
        self._can_view(plan, principal)
        self._checked_plan(plan, context, historical=True)
        self.store.record_event("plan_viewed", plan["plan_id"], {"actor": principal.as_dict() if principal else None})
        if plan["status"] in {"pending", "approved"} and self.clock() >= expires:
            return plan | {"status": "expired"}
        return plan

    @audited("approve")
    def approve_plan(self, plan_id: str, actor: str | None = None, *, principal: Principal | None = None,
                     reviewed_digest: str | None = None) -> dict:
        plan_id = checked_plan_id(plan_id)
        with self.store.connection(immediate=True) as con:
            plan, context, expires = self.store.load(plan_id, con)
            self._checked_plan(plan, context)
            self._unexpired(expires)
            if self.settings.mode == "exchange":
                self._authorise(principal, "approve", plan["mailbox"], plan["user"], plan["permissions"])
                if plan.get("approval_mode") != "review":
                    raise MailboxError("This plan is governed by configured policy and does not accept human approval.")
                if principal.key == self._requester_key(plan):
                    raise MailboxError("Review mode requires a different authorised approver.")
                if reviewed_digest != plan["plan_digest"]:
                    raise MailboxError("Approval must reference the exact plan digest that was reviewed.")
                reviewer = principal.as_dict()
            else:
                if not isinstance(actor, str) or not actor.strip() or len(actor) > 200:
                    raise MailboxError("A local demo reviewer name is required.")
                reviewer = actor.strip()
            if plan["status"] == "no_change":
                return plan
            if plan["status"] != "pending":
                raise MailboxError("Only a pending plan can be approved.")
            plan.update(status="approved", approval_type="review" if principal else "demo_review",
                        approved_by=reviewer, approved_at=iso_time(self.clock()))
            self.store.save(con, plan)
            self.store.event(con, "plan_approved", plan_id, {"actor": reviewer, "plan_digest": plan["plan_digest"]})
            return plan

    def _finish(self, plan: dict, status: str, result: dict) -> dict:
        plan.update(status=status, completed_at=iso_time(self.clock()), result=result)
        with self.store.connection(immediate=True) as con:
            self.store.save(con, plan)
            if status != "needs_review" or result.get("grant_attempted") is False:
                self.store.release_target(con, plan["plan_id"])
            self.store.event(con, "apply_finished", plan["plan_id"], {"status": status, "actor": plan.get("applied_by"), "result": result})
        return plan

    @audited("reconcile")
    def reconcile_plan(self, plan_id: str, *, principal: Principal, reviewed_digest: str, reason: str) -> dict:
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 500:
            raise MailboxError("Reconciliation requires a short explanation.")
        plan, context, _ = self.store.load(checked_plan_id(plan_id))
        self._checked_plan(plan, context, historical=True)
        self._authorise(principal, "approve", plan["mailbox"], plan["user"], plan["permissions"])
        if self.settings.mode != "exchange" or reviewed_digest != plan["plan_digest"] or plan["status"] not in {"needs_review", "applying"}:
            raise MailboxError("Only a reviewed unresolved live plan can be reconciled.")
        # An applying worker may still be running. Never unlock it through this API.
        if plan["status"] == "applying":
            raise MailboxError("An applying plan needs an operator to stop and inspect its worker before recovery.")
        current = self._snapshot(plan["mailbox"], plan["user"])
        self._target(current)
        plan.update(status="reconciled", reconciled_at=iso_time(self.clock()), reconciled_by=principal.as_dict(),
                    reconciliation={"reason": reason.strip(), "access": current.as_dict(), "changed": False})
        with self.store.connection(immediate=True) as con:
            latest, _, _ = self.store.load(plan["plan_id"], con)
            if latest["status"] != "needs_review":
                raise MailboxError("The plan changed during reconciliation.")
            self.store.save(con, plan)
            self.store.release_target(con, plan["plan_id"])
            self.store.event(con, "plan_reconciled", plan["plan_id"], {"actor": principal.as_dict(), "access": current.as_dict()})
        return plan

    @audited("apply")
    def apply_plan(self, plan_id: str, *, principal: Principal | None = None) -> dict:
        plan_id = checked_plan_id(plan_id)
        with self.store.connection(immediate=True) as con:
            plan, context, expires = self.store.load(plan_id, con)
            self._checked_plan(plan, context)
            self._authorise(principal, "apply", plan["mailbox"], plan["user"], plan["permissions"])
            if self.settings.mode == "exchange":
                if principal.key != self._requester_key(plan):
                    raise MailboxError("Only the authorised requester may apply this plan.")
                expected_type = "policy" if plan["approval_mode"] == "policy" else "review"
                if plan["status"] != "no_change" and plan.get("approval_type") != expected_type:
                    raise MailboxError("The plan lacks the required authorisation.")
                if expected_type == "review" and plan["status"] != "no_change":
                    approver = plan.get("approved_by") or {}
                    if not isinstance(approver, dict) or approver.get("tenant_id") != principal.tenant_id or approver.get("object_id") == principal.object_id:
                        raise MailboxError("The plan requires an independent authenticated approval.")
            if plan["status"] in {"applied", "no_change"}:
                return plan | {"idempotent_replay": True}
            if not self.settings.enable_writes:
                raise MailboxError("Live writes are disabled. Enable them only after validating the deployment and tenant scope.")
            self._unexpired(expires)
            if plan["status"] != "approved":
                raise MailboxError("This plan is not approved or is no longer applicable.")
            lock_tenant = self.settings.policy.tenant_id if self.settings.policy else self.settings.organization
            self.store.claim_target(con, f"{self.settings.mode}:{lock_tenant}", plan)
            plan.update(status="applying", started_at=iso_time(self.clock()), applied_by=principal.as_dict() if principal else None)
            self.store.save(con, plan)
            self.store.event(con, "apply_started", plan_id, {"mode": self.settings.mode, "to_add": plan["to_add"], "actor": plan.get("applied_by")})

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
            # Inspection can take time or overlap a policy revocation. These
            # conditions must still hold at the handoff to the grant provider.
            self._unexpired(expires)
            self._authorise(principal, "apply", mailbox, user, plan["permissions"])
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
