"""Live-mode policy tests use only a synthetic provider and private temporary files."""
from __future__ import annotations
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from shared_mailbox_mcp.config import Settings
from shared_mailbox_mcp.core import MailboxError
from shared_mailbox_mcp.demo import DemoProvider
from shared_mailbox_mcp.identity import Principal
from shared_mailbox_mcp.policy import Policy
from shared_mailbox_mcp.service import MailboxService
from shared_mailbox_mcp.store import Store

TENANT = "11111111-1111-4111-8111-111111111111"
REQUESTER = "22222222-2222-4222-8222-222222222222"
REVIEWER = "33333333-3333-4333-8333-333333333333"
OTHER = "44444444-4444-4444-8444-444444444444"
CLIENT = "55555555-5555-4555-8555-555555555555"
ALL_ROLES = frozenset({"M365.Read", "M365.Request", "M365.Apply", "M365.Approve"})


def policy_data(mode="policy"):
    return {"tenant_id": TENANT, "mailboxes": {"finance@example.com": {
        "delegates": {"jane@example.com": ["FullAccess", "SendAs"]},
        "requesters": [REQUESTER, OTHER], "executors": [REQUESTER, OTHER],
        "approvers": [REVIEWER, REQUESTER], "approval_mode": mode}}}


class FakeExchange:
    def __init__(self, store):
        self.demo = DemoProvider(store)
        self.grants = 0

    def inspect(self, mailbox, user):
        return self.demo.inspect(mailbox, user) | {"source": "exchange"}

    def grant(self, mailbox, user, permissions, expected):
        self.grants += 1
        result = self.demo.grant(mailbox, user, permissions, expected | {"source": "demo"})
        result["snapshot"]["source"] = "exchange"
        return result


class LiveAuthorisationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="mcp-live-policy-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "policy.json"
        self.data = policy_data()
        self.write_policy()
        self.store = Store(self.root / "state")
        self.provider = FakeExchange(self.store)
        self.operator = Principal(TENANT, REQUESTER, CLIENT, ALL_ROLES)
        self.reviewer = Principal(TENANT, REVIEWER, CLIENT, ALL_ROLES)
        self.other = Principal(TENANT, OTHER, CLIENT, frozenset({"M365.Read", "M365.Request", "M365.Apply"}))
        self.configure()

    def write_policy(self):
        self.path.write_text(json.dumps(self.data))
        self.path.chmod(0o600)

    def configure(self):
        self.settings = Settings("exchange", self.root / "state", True,
            frozenset({"finance@example.com"}), frozenset({"example.com"}),
            organization="example.onmicrosoft.com", app_id=CLIENT, policy=Policy.from_file(self.path))
        self.service = MailboxService(self.settings, self.store, self.provider)

    def plan(self, principal=None, permissions=None):
        return self.service.plan_access("finance@example.com", "jane@example.com", permissions or ["FullAccess", "SendAs"],
                                        "Synthetic policy test", principal=principal or self.operator)

    def test_policy_authorised_request_runs_without_cli_or_human_approval(self):
        plan = self.plan()
        self.assertEqual(plan["status"], "approved")
        self.assertEqual(plan["approval_type"], "policy")
        self.assertEqual(plan["approved_by"]["type"], "policy")
        result = self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.assertEqual(result["status"], "applied")
        self.assertEqual(self.provider.grants, 1)
        self.assertTrue(self.service.apply_plan(plan["plan_id"], principal=self.operator)["idempotent_replay"])
        self.assertIn("policy_authorised", {row["event"] for row in self.store.audit_events()})

    def test_missing_identity_wrong_tenant_and_missing_role_are_rejected(self):
        identities = [None, Principal(OTHER, REQUESTER, CLIENT, ALL_ROLES),
                      Principal(TENANT, REQUESTER, CLIENT, frozenset({"M365.Read", "M365.Request"}))]
        for identity in identities:
            with self.subTest(identity=identity), self.assertRaises(MailboxError):
                self.service.plan_access("finance@example.com", "jane@example.com", ["FullAccess"], "Denied", principal=identity)
        self.assertEqual(self.provider.grants, 0)
        with self.assertRaises(MailboxError):
            self.service.info()

    def test_same_domain_does_not_authorise_an_unlisted_delegate(self):
        with self.assertRaises(MailboxError):
            self.service.plan_access("finance@example.com", "alex@example.com", ["FullAccess"], "Denied", principal=self.operator)
        self.assertEqual(self.provider.grants, 0)

    def test_policy_can_allow_fullaccess_without_allowing_sendas(self):
        self.data["mailboxes"]["finance@example.com"]["delegates"]["jane@example.com"] = ["FullAccess"]
        self.write_policy()
        self.configure()
        with self.assertRaises(MailboxError):
            self.plan(permissions=["SendAs"])
        self.assertEqual(self.plan(permissions=["FullAccess"])["status"], "approved")

    def test_other_operator_cannot_read_or_apply_another_requesters_plan(self):
        plan = self.plan()
        for method in (self.service.get_plan, self.service.apply_plan):
            with self.assertRaises(MailboxError):
                method(plan["plan_id"], principal=self.other)
        self.assertEqual(self.provider.grants, 0)

    def test_review_mode_requires_different_identity_and_exact_digest(self):
        self.data = policy_data("review")
        self.write_policy()
        self.configure()
        plan = self.plan()
        self.assertEqual(plan["status"], "pending")
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"], principal=self.operator)
        with self.assertRaisesRegex(MailboxError, "different"):
            self.service.approve_plan(plan["plan_id"], principal=self.operator, reviewed_digest=plan["plan_digest"])
        with self.assertRaisesRegex(MailboxError, "digest"):
            self.service.approve_plan(plan["plan_id"], principal=self.reviewer, reviewed_digest="0"*64)
        with self.assertRaises(MailboxError):
            self.service.approve_plan(plan["plan_id"], actor="pretend-admin")
        self.service.approve_plan(plan["plan_id"], principal=self.reviewer, reviewed_digest=plan["plan_digest"])
        self.assertEqual(self.service.apply_plan(plan["plan_id"], principal=self.operator)["status"], "applied")

    def test_changed_policy_requires_restart_and_invalidates_old_authorisation(self):
        plan = self.plan()
        self.data["mailboxes"]["finance@example.com"]["delegates"]["jane@example.com"] = ["FullAccess"]
        self.write_policy()
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.configure()
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.assertEqual(self.provider.grants, 0)

    def test_expiry_during_inspection_prevents_grant_and_releases_target(self):
        now = [1800000000.0]
        self.service.clock = lambda: now[0]
        plan = self.plan(permissions=["FullAccess"])
        original_inspect = self.provider.inspect

        def slow_inspect(mailbox, user):
            snapshot = original_inspect(mailbox, user)
            now[0] += self.settings.plan_lifetime_seconds + 1
            return snapshot

        with patch.object(self.provider, "inspect", side_effect=slow_inspect):
            result = self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["result"]["grant_attempted"])
        self.assertIn("expired", result["result"]["message"])
        self.assertEqual(self.provider.grants, 0)
        fresh = self.plan(permissions=["FullAccess"])
        self.assertEqual(self.service.apply_plan(fresh["plan_id"], principal=self.operator)["status"], "applied")
        self.assertEqual(self.provider.grants, 1)

    def test_policy_revocation_during_inspection_prevents_grant_and_releases_target(self):
        plan = self.plan(permissions=["SendAs"])
        original_inspect = self.provider.inspect

        def revoke_during_inspect(mailbox, user):
            snapshot = original_inspect(mailbox, user)
            self.data["mailboxes"]["finance@example.com"]["delegates"]["jane@example.com"] = ["FullAccess"]
            self.write_policy()
            return snapshot

        with patch.object(self.provider, "inspect", side_effect=revoke_during_inspect):
            result = self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["result"]["grant_attempted"])
        self.assertIn("policy changed", result["result"]["message"])
        self.assertEqual(self.provider.grants, 0)
        self.configure()
        fresh = self.plan(permissions=["FullAccess"])
        self.assertEqual(self.service.apply_plan(fresh["plan_id"], principal=self.operator)["status"], "applied")
        self.assertEqual(self.provider.grants, 1)

    def test_modified_plan_content_is_rejected(self):
        plan = self.plan()
        with self.store.connection() as con:
            row = con.execute("SELECT payload FROM plans WHERE plan_id=?", (plan["plan_id"],)).fetchone()
            payload = json.loads(row[0])
            payload["reason"] = "Changed after authorisation"
            con.execute("UPDATE plans SET payload=? WHERE plan_id=?", (json.dumps(payload), plan["plan_id"]))
        with self.assertRaisesRegex(MailboxError, "reviewed content"):
            self.service.apply_plan(plan["plan_id"], principal=self.operator)
        self.assertEqual(self.provider.grants, 0)

    def test_distinct_overlapping_plans_cannot_execute_concurrently(self):
        first, second = self.plan(), self.plan()
        entered, release = threading.Event(), threading.Event()
        original = self.provider.grant
        def slow(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release")
            return original(*args)
        self.provider.grant = slow
        results=[]
        thread = threading.Thread(target=lambda: results.append(self.service.apply_plan(first["plan_id"], principal=self.operator)))
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            with self.assertRaisesRegex(MailboxError, "in-flight"):
                self.service.apply_plan(second["plan_id"], principal=self.operator)
        finally:
            release.set()
            thread.join(5)
        self.assertEqual(results[0]["status"], "applied")
        self.assertEqual(self.provider.grants, 1)

    def test_unresolved_claim_survives_policy_restart_until_authenticated_reconciliation(self):
        original = self.provider.grant
        def unknown(*args):
            raise TimeoutError("synthetic unknown outcome")
        self.provider.grant = unknown
        first = self.plan()
        self.assertEqual(self.service.apply_plan(first["plan_id"], principal=self.operator)["status"], "needs_review")
        self.data["mailboxes"]["finance@example.com"]["approvers"].append(OTHER)
        self.write_policy()
        self.configure()
        second = self.plan()
        with self.assertRaisesRegex(MailboxError, "unresolved"):
            self.service.apply_plan(second["plan_id"], principal=self.operator)
        with self.assertRaises(MailboxError):
            self.service.reconcile_plan(first["plan_id"], principal=self.other, reviewed_digest=first["plan_digest"], reason="Checked")
        self.service.reconcile_plan(first["plan_id"], principal=self.reviewer, reviewed_digest=first["plan_digest"], reason="Checked synthetic remote state")
        self.provider.grant = original
        self.assertEqual(self.service.apply_plan(second["plan_id"], principal=self.operator)["status"], "applied")

    def test_plan_capacity_is_enforced_and_denial_is_audited(self):
        self.service.settings = replace(self.settings, max_pending_plans=1)
        self.plan()
        with self.assertRaisesRegex(MailboxError, "capacity"):
            self.plan()
        self.assertEqual(self.store.audit_events()[0]["event"], "request_denied")

    def test_live_local_cli_fails_before_service_or_credential_loading(self):
        from shared_mailbox_mcp.cli import main
        with patch.dict(os.environ, {"MAILBOX_MCP_MODE": "exchange"}, clear=True), \
             patch("sys.argv", ["shared-mailbox-mcp", "approve", "a"*32]), \
             patch("shared_mailbox_mcp.cli.MailboxService.from_env") as factory, \
             self.assertRaises(SystemExit) as raised:
            main()
        self.assertEqual(raised.exception.code, 2)
        factory.assert_not_called()


class PrivateStateTests(unittest.TestCase):
    def test_insecure_existing_directory_or_database_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / "state"
            directory.mkdir(mode=0o755)
            with self.assertRaises(MailboxError):
                Store(directory)
            directory.chmod(0o700)
            store = Store(directory)
            store.path.chmod(0o644)
            with self.assertRaises(MailboxError):
                Store(directory)

    def test_symlinked_database_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real = root / "real"
            real.write_text("")
            real.chmod(0o600)
            directory = root / "state"
            directory.mkdir(mode=0o700)
            (directory / "mailbox-mcp.db").symlink_to(real)
            with self.assertRaises(MailboxError):
                Store(directory)


if __name__ == "__main__":
    unittest.main()
