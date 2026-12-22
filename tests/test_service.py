from __future__ import annotations

import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path

from shared_mailbox_mcp.config import Settings
from shared_mailbox_mcp.core import MailboxError, Snapshot
from shared_mailbox_mcp.demo import DemoProvider
from shared_mailbox_mcp.service import MailboxService
from shared_mailbox_mcp.store import Store


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = Settings.from_env({"MAILBOX_MCP_MODE": "demo", "MAILBOX_MCP_STATE_DIR": self.tmp.name})
        self.store = Store(Path(self.tmp.name))
        self.provider = DemoProvider(self.store)
        self.now = 1800000000.0
        self.service = MailboxService(self.settings, self.store, self.provider, clock=lambda: self.now)

    def plan(self, user="jane@example.com", permissions=None):
        return self.service.plan_access("finance@example.com", user,
                                       permissions or ["FullAccess", "SendAs"], "IT-1234 requested delegation")

    def approved(self):
        plan = self.plan()
        self.service.approve_plan(plan["plan_id"], "test-reviewer")
        return plan

    def test_full_workflow_and_idempotent_replay(self):
        plan = self.approved()
        self.assertEqual(plan["to_add"], ["FullAccess", "SendAs"])
        result = self.service.apply_plan(plan["plan_id"])
        self.assertEqual(result["status"], "applied")
        self.assertEqual(result["result"]["verification"], "confirmed")
        self.assertTrue(result["result"]["access"]["full_access"])
        self.assertTrue(result["result"]["access"]["send_as"])
        repeat = self.service.apply_plan(plan["plan_id"])
        self.assertTrue(repeat["idempotent_replay"])
        self.assertEqual(sum(e["event"] == "apply_started" for e in self.store.audit_events()), 1)
        self.assertEqual(self.plan()["status"], "no_change")

    def test_existing_full_access_only_plans_send_as(self):
        plan = self.plan(user="alex@example.com")
        self.assertEqual(plan["to_add"], ["SendAs"])
        self.assertEqual(plan["already_present"], ["FullAccess"])

    def test_permission_types_are_independent(self):
        plan = self.plan(permissions=["SendAs"])
        self.service.approve_plan(plan["plan_id"], "reviewer")
        self.service.apply_plan(plan["plan_id"])
        access = self.service.inspect_access("finance@example.com", "jane@example.com")["access"]
        self.assertTrue(access["send_as"])
        self.assertFalse(access["full_access"])

    def test_unapproved_plan_does_not_write(self):
        plan = self.plan()
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"])
        self.assertFalse(self.provider.inspect("finance@example.com", "jane@example.com")["full_access"])

    def test_expiry_is_enforced_for_approval_and_apply(self):
        pending = self.plan()
        approved = self.approved()
        self.now += 901
        self.assertEqual(self.service.get_plan(pending["plan_id"])["status"], "expired")
        with self.assertRaisesRegex(MailboxError, "expired"):
            self.service.approve_plan(pending["plan_id"], "reviewer")
        with self.assertRaisesRegex(MailboxError, "expired"):
            self.service.apply_plan(approved["plan_id"])

    def test_changed_permissions_make_plan_stale(self):
        plan = self.approved()
        with self.store.connection() as con:
            con.execute("INSERT INTO demo_permissions(mailbox,user,full_access) VALUES (?,?,1)",
                        ("finance@example.com", "jane@example.com"))
        result = self.service.apply_plan(plan["plan_id"])
        self.assertEqual(result["status"], "stale")
        self.assertFalse(result["result"]["changed"])
        self.assertFalse(self.provider.inspect("finance@example.com", "jane@example.com")["send_as"])

    def test_recreated_identity_at_same_address_is_rejected(self):
        plan = self.approved()
        with self.store.connection() as con:
            con.execute("UPDATE demo_users SET object_id=? WHERE address=?", ("different-person", "jane@example.com"))
        self.assertEqual(self.service.apply_plan(plan["plan_id"])["status"], "stale")

    def test_scope_and_input_validation(self):
        for mailbox, user in [("other@example.com", "jane@example.com"),
                              ("finance@example.com", "jane@external.example"),
                              ("finance@example.com; Get-Mailbox", "jane@example.com"),
                              ("finance@example.com", "Jane"),
                              ("finance@example.com", "finance@example.com")]:
            with self.subTest(mailbox=mailbox, user=user), self.assertRaises(MailboxError):
                self.service.inspect_access(mailbox, user)
        with self.assertRaises(MailboxError):
            self.plan(permissions=["SendOnBehalf"])
        with self.assertRaises(MailboxError):
            self.service.get_plan("../../secrets")

    def test_unsupported_targets_are_rejected(self):
        for mailbox, user in [("personal@example.com", "jane@example.com"),
                              ("hidden@example.com", "jane@example.com"),
                              ("finance@example.com", "team@example.com")]:
            with self.subTest(mailbox=mailbox, user=user), self.assertRaises(MailboxError):
                self.service.plan_access(mailbox, user, ["FullAccess"], "Test request")

    def test_reported_deny_prevents_grant(self):
        with self.store.connection() as con:
            con.execute("INSERT INTO demo_permissions(mailbox,user,denied) VALUES (?,?,?)",
                        ("finance@example.com", "jane@example.com", '["FullAccess"]'))
        with self.assertRaisesRegex(MailboxError, "deny"):
            self.plan()

    def test_context_change_cannot_reuse_approval(self):
        plan = self.approved()
        for settings in [replace(self.settings, mode="exchange"),
                         replace(self.settings, organization="another-tenant"),
                         replace(self.settings, app_id="another-app"),
                         replace(self.settings, allowed_mailboxes=frozenset({"finance@example.com"}))]:
            other = MailboxService(settings, self.store, self.provider, clock=lambda: self.now)
            with self.subTest(settings=settings), self.assertRaisesRegex(MailboxError, "another backend"):
                other.apply_plan(plan["plan_id"])

    def test_write_toggle_is_enforced(self):
        plan = self.approved()
        readonly = MailboxService(replace(self.settings, enable_writes=False), self.store,
                                  self.provider, clock=lambda: self.now)
        with self.assertRaisesRegex(MailboxError, "disabled"):
            readonly.apply_plan(plan["plan_id"])

    def test_partial_success_is_not_reported_as_applied(self):
        plan = self.approved()
        real = self.provider

        class PartialProvider:
            inspect = real.inspect

            def grant(self, mailbox, user, permissions, expected):
                result = real.grant(mailbox, user, ["FullAccess"], expected)
                result["errors"] = {"SendAs": "upstream internals must not leak"}
                return result

        self.service.provider = PartialProvider()
        result = self.service.apply_plan(plan["plan_id"])
        self.assertEqual(result["status"], "needs_review")
        self.assertTrue(result["result"]["access"]["full_access"])
        self.assertFalse(result["result"]["access"]["send_as"])
        self.assertNotIn("upstream internals", str(result))
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"])

    def test_unknown_write_outcome_is_not_automatically_retried(self):
        plan = self.approved()
        real = self.provider
        calls = []

        class UnknownProvider:
            inspect = real.inspect

            def grant(self, *args):
                calls.append(1)
                raise TimeoutError("password=fake-secret")

        self.service.provider = UnknownProvider()
        result = self.service.apply_plan(plan["plan_id"])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["result"]["verification"], "unknown")
        self.assertNotIn("fake-secret", str(result))
        with self.assertRaises(MailboxError):
            self.service.apply_plan(plan["plan_id"])
        self.assertEqual(calls, [1])

    def test_known_grants_survive_failed_post_change_verification(self):
        plan = self.approved()
        real = self.provider

        class VerificationFailureProvider:
            inspect = real.inspect

            def grant(self, *args):
                result = real.grant(*args)
                result["errors"] = {"verification": "private provider error"}
                result["snapshot"] = None
                return result

        self.service.provider = VerificationFailureProvider()
        result = self.service.apply_plan(plan["plan_id"])
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["result"]["added"], ["FullAccess", "SendAs"])
        self.assertIn("verification", result["result"]["errors"])
        self.assertNotIn("private provider error", str(result))

    def test_lookup_failure_cannot_become_empty_permissions(self):
        class BrokenProvider:
            def inspect(self, *args):
                raise RuntimeError("password=fake-secret")

        self.service.provider = BrokenProvider()
        with self.assertRaises(MailboxError) as caught:
            self.plan()
        self.assertNotIn("fake-secret", str(caught.exception))

    def test_incomplete_and_string_boolean_snapshots_are_rejected(self):
        snapshot = self.provider.inspect("finance@example.com", "jane@example.com")
        with self.assertRaises(MailboxError):
            Snapshot.parse({"mailbox": "finance@example.com"})
        snapshot["full_access"] = "false"
        with self.assertRaises(MailboxError):
            Snapshot.parse(snapshot)

    def test_concurrent_apply_claims_plan_once(self):
        plan = self.approved()
        real = self.provider
        entered, release = threading.Event(), threading.Event()
        calls, results = [], []

        class SlowProvider:
            inspect = real.inspect

            def grant(self, *args):
                calls.append(1)
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test release timed out")
                return real.grant(*args)

        self.service.provider = SlowProvider()
        thread = threading.Thread(target=lambda: results.append(self.service.apply_plan(plan["plan_id"])))
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            with self.assertRaises(MailboxError):
                self.service.apply_plan(plan["plan_id"])
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(calls, [1])
        self.assertEqual(results[0]["status"], "applied")


class ConfigurationTests(unittest.TestCase):
    def test_demo_is_default(self):
        self.assertEqual(Settings.from_env({}).mode, "demo")

    def test_live_requires_explicit_scope(self):
        with self.assertRaises(MailboxError):
            Settings.from_env({"MAILBOX_MCP_MODE": "exchange"})

    def test_live_writes_default_to_disabled(self):
        import json
        from test_live_authorisation import policy_data, TENANT
        with tempfile.TemporaryDirectory() as directory:
            policy_path = Path(directory) / "policy.json"
            policy_path.write_text(json.dumps(policy_data()))
            policy_path.chmod(0o600)
            settings = Settings.from_env({"MAILBOX_MCP_MODE": "exchange",
                "MAILBOX_MCP_ALLOWED_MAILBOXES": "finance@example.com",
                "MAILBOX_MCP_ALLOWED_USER_DOMAINS": "example.com",
                "MAILBOX_MCP_AUTH_TENANT_ID": TENANT,
                "MAILBOX_MCP_POLICY_FILE": str(policy_path)})
            self.assertFalse(settings.enable_writes)

    def test_invalid_mode_and_wildcard_scope_are_rejected(self):
        for env in [{"MAILBOX_MCP_MODE": "prod"}, {"MAILBOX_MCP_ALLOWED_MAILBOXES": "*@example.com"},
                    {"MAILBOX_MCP_ALLOWED_USER_DOMAINS": "*.example.com"},
                    {"MAILBOX_MCP_ENABLE_WRITES": "yes"}]:
            with self.subTest(env=env), self.assertRaises(MailboxError):
                Settings.from_env(env)


if __name__ == "__main__":
    unittest.main()
