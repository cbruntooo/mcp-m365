"""Boundary tests; no PowerShell executable, credentials or tenant are used."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from shared_mailbox_mcp.exchange import ExchangeError, ExchangeProvider
from shared_mailbox_mcp.runtime_security import ProcessDeadlineError, ProcessOutputLimitError


def snapshot(**overrides):
    result = {
        "mailbox": "finance@example.com",
        "mailbox_id": "11111111-1111-4111-8111-111111111111",
        "mailbox_type": "SharedMailbox",
        "user": "jane@example.com",
        "user_id": "22222222-2222-4222-8222-222222222222",
        "user_type": "UserMailbox",
        "full_access": False,
        "send_as": False,
        "denied_permissions": [],
        "hidden_from_address_lists": False,
        "source": "exchange",
    }
    result.update(overrides)
    return result


def response(result, *, ok=True, code=None, returncode=0, prefix=""):
    envelope = {"ok": ok, "result": result} if ok else {"ok": False, "code": code}
    return subprocess.CompletedProcess(
        args=[], returncode=returncode,
        stdout=prefix + "__MAILBOX_MCP_JSON__" + json.dumps(envelope) + "\n",
        stderr="private-password-and-provider-diagnostics",
    )


class ExchangeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cert = Path(self.temp.name) / "test-certificate.pfx"
        self.cert.write_bytes(b"unit-test-placeholder-never-loaded-by-powershell")
        self.cert.chmod(0o600)
        self.password_file = Path(self.temp.name) / "certificate-password"
        self.password_file.write_text("test-private-password\n")
        self.password_file.chmod(0o600)
        self.script = Path(self.temp.name) / "exchange_bridge.ps1"
        shutil.copyfile(Path(__file__).parents[1] / "src/shared_mailbox_mcp/powershell/exchange_bridge.ps1", self.script)
        self.script.chmod(0o444)
        self.executable = Path(self.temp.name) / "pwsh"
        self.executable.write_text("unit-test-placeholder-never-executed")
        self.executable.chmod(0o700)
        self.environment = {
            "EXO_ORGANIZATION": "example.onmicrosoft.com",
            "EXO_APP_ID": "33333333-3333-4333-8333-333333333333",
            "EXO_CERTIFICATE_PATH": str(self.cert),
            "EXO_CERTIFICATE_PASSWORD_FILE": str(self.password_file),
            "EXO_MODULE_VERSION": "3.10.0",
            "MAILBOX_MCP_AUTH_TENANT_ID": "44444444-4444-4444-8444-444444444444",
            "AZURE_CLIENT_SECRET": "unrelated-service-secret",
            "GITHUB_TOKEN": "unrelated-repository-secret",
            "LD_PRELOAD": "untrusted-loader-value",
            "MAILBOX_MCP_ALLOWED_MAILBOXES": "finance@example.com",
            "MAILBOX_MCP_ALLOWED_USER_DOMAINS": "example.com",
        }
        self.which = patch("shared_mailbox_mcp.exchange.shutil.which", return_value=str(self.executable)).start()
        self.addCleanup(patch.stopall)

    def provider(self, **updates):
        env = self.environment | updates
        with patch.dict(os.environ, env, clear=True):
            provider = ExchangeProvider()
        provider._script = self.script
        return provider

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_inspect_uses_fixed_file_and_json_stdin_without_command_secrets(self, run):
        run.return_value = response(snapshot(), prefix="Ignored module banner\n")
        provider = self.provider()
        actual = provider.inspect("FINANCE@example.com", "Jane@example.com")
        self.assertFalse(actual["full_access"])
        arguments = run.call_args.args[0]
        options = run.call_args.kwargs
        self.assertIn("-File", arguments)
        self.assertNotIn("-Command", arguments)
        self.assertNotIn("shell", options, "The bounded runner fixes shell=False internally")
        self.assertEqual(json.loads(options["input"]), {
            "operation": "inspect", "mailbox": "finance@example.com", "user": "jane@example.com",
        })
        self.assertNotIn("test-private-password", json.dumps(arguments))
        self.assertNotIn("test-private-password", options["input"])
        self.assertEqual(options["env"]["EXO_CERTIFICATE_PASSWORD_FILE"], str(self.password_file))
        self.assertEqual(options["env"]["EXO_MODULE_VERSION"], "3.10.0")
        self.assertEqual(options["env"]["MAILBOX_MCP_AUTH_TENANT_ID"], self.environment["MAILBOX_MCP_AUTH_TENANT_ID"])
        for secret in ("EXO_CERTIFICATE_PASSWORD", "AZURE_CLIENT_SECRET", "GITHUB_TOKEN", "LD_PRELOAD"):
            self.assertNotIn(secret, options["env"])
        self.assertNotIn("test-private-password", str(options))
        self.assertEqual(options["timeout"], 120)

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_untrusted_addresses_never_reach_powershell(self, run):
        for address in ("", "*", "Jane", "jane@example.com;Write-Host x", "$(Get-Process)@example.com", "jane@example.com\n", "jane@example.com\x00"):
            with self.subTest(address=repr(address)), self.assertRaises(ExchangeError):
                self.provider().inspect("finance@example.com", address)
        run.assert_not_called()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_scope_is_required_for_read_and_write(self, run):
        for config in (
            {"MAILBOX_MCP_ALLOWED_MAILBOXES": ""},
            {"MAILBOX_MCP_ALLOWED_MAILBOXES": "*"},
            {"MAILBOX_MCP_ALLOWED_USER_DOMAINS": ""},
            {"MAILBOX_MCP_ALLOWED_USER_DOMAINS": "*.example.com"},
        ):
            with self.subTest(config=config), self.assertRaises(ExchangeError):
                self.provider(**config).inspect("finance@example.com", "jane@example.com")
        for mailbox, user in (("payroll@example.com", "jane@example.com"), ("finance@example.com", "jane@sub.example.com")):
            with self.subTest(mailbox=mailbox, user=user), self.assertRaises(ExchangeError):
                self.provider().inspect(mailbox, user)
        run.assert_not_called()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_live_grants_disabled_by_default_and_require_exact_true(self, run):
        for enabled in ("", "false", "1", "yes"):
            with self.subTest(enabled=enabled), self.assertRaisesRegex(ExchangeError, "disabled"):
                self.provider(MAILBOX_MCP_ENABLE_WRITES=enabled).grant(
                    "finance@example.com", "jane@example.com", ["FullAccess"], snapshot(),
                )
        run.assert_not_called()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_partial_grant_is_preserved_with_sanitised_failure(self, run):
        run.return_value = response({
            "added": ["FullAccess"], "already_present": [],
            "errors": {"SendAs": "grant_failed"}, "snapshot": snapshot(full_access=True),
        })
        result = self.provider(MAILBOX_MCP_ENABLE_WRITES="true").grant(
            "finance@example.com", "jane@example.com", ["FullAccess", "SendAs"], snapshot(),
        )
        self.assertEqual(result["added"], ["FullAccess"])
        self.assertIn("uncertain", result["errors"]["SendAs"])
        self.assertTrue(result["snapshot"]["full_access"])
        self.assertNotIn("private-password", str(result))
        self.assertEqual(run.call_count, 1, "Mutation must never retry automatically")
        sent = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(sent["expected"]["mailbox_id"], snapshot()["mailbox_id"])

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_no_verification_is_not_reported_as_clean_success(self, run):
        run.return_value = response({"added": ["FullAccess"], "already_present": [], "errors": {}, "snapshot": None})
        result = self.provider(MAILBOX_MCP_ENABLE_WRITES="true").grant(
            "finance@example.com", "jane@example.com", ["FullAccess"], snapshot(),
        )
        self.assertIn("verification", result["errors"])
        self.assertIsNone(result["snapshot"])

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_grants_reject_stale_target_denies_hidden_and_unsupported_rights(self, run):
        provider = self.provider(MAILBOX_MCP_ENABLE_WRITES="true")
        for expected, permissions in (
            (snapshot(mailbox="other@example.com"), ["FullAccess"]),
            (snapshot(user="alex@example.com"), ["FullAccess"]),
            (snapshot(denied_permissions=["FullAccess"]), ["SendAs"]),
            (snapshot(hidden_from_address_lists=True), ["FullAccess"]),
            (snapshot(), ["Owner"]),
            (snapshot(), ["FullAccess", "FullAccess"]),
            (snapshot(), [["FullAccess"]]),
            (snapshot(), []),
        ):
            with self.subTest(expected=expected, permissions=permissions), self.assertRaises(ExchangeError):
                provider.grant("finance@example.com", "jane@example.com", permissions, expected)
        run.assert_not_called()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_stale_snapshot_error_from_live_bridge_is_explicit(self, run):
        run.return_value = response(None, ok=False, code="stale_snapshot", returncode=1)
        with self.assertRaisesRegex(ExchangeError, "changed after planning"):
            self.provider(MAILBOX_MCP_ENABLE_WRITES="true").grant(
                "finance@example.com", "jane@example.com", ["FullAccess"], snapshot(),
            )
        self.assertEqual(run.call_count, 1)

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_connection_identity_mismatch_is_sanitised_and_never_retried(self, run):
        run.return_value = response(None, ok=False, code="connection_mismatch", returncode=1)
        with self.assertRaisesRegex(ExchangeError, "configured tenant and application") as captured:
            self.provider().inspect("finance@example.com", "jane@example.com")
        self.assertIn("No mailbox operation was started", str(captured.exception))
        self.assertNotIn("private-password", str(captured.exception))
        self.assertEqual(run.call_count, 1)

    def test_fixed_script_checks_session_identity_before_first_lookup(self):
        # This verifies the packaged boundary and call order; it is not a
        # substitute for the documented PowerShell/test-tenant deployment gate.
        script = self.script.read_text()
        connect = script.index("    Connect-ExchangeOnline ")
        assertion = script.index("    Assert-ConnectionIdentity\n", connect)
        lookup = script.index("    $state = Get-ResolvedState ", connect)
        self.assertLess(assertion, lookup)
        guard = script[script.index("function Assert-ConnectionIdentity {"):script.index("function Get-ResolvedState(")]
        for expected in (
            "Get-ConnectionInformation -ErrorAction Stop",
            "$connections.Count -ne 1",
            "$env:MAILBOX_MCP_AUTH_TENANT_ID",
            "$actualTenant -ne $expectedTenant",
            "$actualApplication -ne $expectedApplication",
            "$connection.CertificateAuthentication -isnot [bool]",
            "$connection.CertificateAuthentication -ne $true",
            "[string]$connection.State -cne 'Connected'",
        ):
            self.assertIn(expected, guard)

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_timeout_never_exposes_subprocess_output_or_retries(self, run):
        run.side_effect = ProcessDeadlineError("private-password")
        with self.assertRaises(ExchangeError) as captured:
            self.provider().inspect("finance@example.com", "jane@example.com")
        self.assertIn("timed out", str(captured.exception))
        self.assertNotIn("secret", str(captured.exception))
        self.assertNotIn("password", str(captured.exception))
        self.assertEqual(run.call_count, 1)

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_process_error_is_sanitised(self, run):
        run.side_effect = OSError("private-password")
        with self.assertRaisesRegex(ExchangeError, "could not be started") as captured:
            self.provider().inspect("finance@example.com", "jane@example.com")
        self.assertNotIn("private-password", str(captured.exception))

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_output_limit_failure_never_exposes_output_or_retries(self, run):
        run.side_effect = ProcessOutputLimitError("private-password")
        with self.assertRaisesRegex(ExchangeError, "output limit") as captured:
            self.provider().inspect("finance@example.com", "jane@example.com")
        self.assertNotIn("private-password", str(captured.exception))
        self.assertEqual(run.call_count, 1)

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_insecure_credentials_are_rejected_before_process_start(self, run):
        for path in (self.cert, self.password_file):
            path.chmod(0o644)
            with self.subTest(path=path.name), self.assertRaisesRegex(ExchangeError, "private"):
                self.provider().inspect("finance@example.com", "jane@example.com")
            path.chmod(0o600)
        link = Path(self.temp.name) / "linked.pfx"
        link.symlink_to(self.cert)
        with self.assertRaisesRegex(ExchangeError, "private"):
            self.provider(EXO_CERTIFICATE_PATH=str(link)).inspect("finance@example.com", "jane@example.com")
        run.assert_not_called()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_executor_capacity_is_bounded(self, run):
        slots = ExchangeProvider._execution_slots
        self.assertTrue(slots.acquire(blocking=False))
        self.assertTrue(slots.acquire(blocking=False))
        try:
            with self.assertRaisesRegex(ExchangeError, "busy"):
                self.provider().inspect("finance@example.com", "jane@example.com")
            run.assert_not_called()
        finally:
            slots.release()
            slots.release()

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_invalid_and_ambiguous_bridge_responses_fail_closed(self, run):
        samples = [
            subprocess.CompletedProcess([], 1, "raw sensitive error", "private-password"),
            subprocess.CompletedProcess([], 0, "__MAILBOX_MCP_JSON__not-json\n", ""),
            response(snapshot(), returncode=1),
            response(None, ok=False, code="secret-private-password", returncode=1),
            response(None, ok=False, code=["bad-type"], returncode=1),
            response(snapshot(full_access="false")),
            response(snapshot(user="another@example.com")),
            response(snapshot(mailbox_id="")),
        ]
        double = response(snapshot())
        double.stdout += double.stdout
        samples.append(double)
        for sample in samples:
            run.return_value = sample
            with self.subTest(sample=sample.returncode), self.assertRaises(ExchangeError) as captured:
                self.provider().inspect("finance@example.com", "jane@example.com")
            self.assertNotIn("private-password", str(captured.exception))

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_unaccounted_permission_is_not_a_success(self, run):
        run.return_value = response({"added": [], "already_present": [], "errors": {}, "snapshot": snapshot()})
        with self.assertRaisesRegex(ExchangeError, "every requested permission"):
            self.provider(MAILBOX_MCP_ENABLE_WRITES="true").grant(
                "finance@example.com", "jane@example.com", ["FullAccess"], snapshot(),
            )

    @patch("shared_mailbox_mcp.exchange.run_bounded_process")
    def test_missing_runtime_or_config_does_not_attempt_connection(self, run):
        for config in (
            {"EXO_APP_ID": "not-an-id"},
            {"MAILBOX_MCP_AUTH_TENANT_ID": ""},
            {"MAILBOX_MCP_AUTH_TENANT_ID": "not-an-id"},
            {"MAILBOX_MCP_AUTH_TENANT_ID": "00000000-0000-0000-0000-000000000000"},
            {"EXO_ORGANIZATION": "example.com"},
            {"EXO_CERTIFICATE_PATH": str(Path(self.temp.name) / "missing.pfx")},
            {"EXO_TIMEOUT_SECONDS": "0"},
            {"EXO_CERTIFICATE_PASSWORD_FILE": ""},
            {"EXO_MODULE_VERSION": ""},
            {"EXO_MODULE_VERSION": "latest"},
            {"EXO_MODULE_VERSION": "3.10.0; echo bad"},
            {"EXO_CERTIFICATE_PASSWORD": "must-not-be-inherited"},
        ):
            with self.subTest(config=config), self.assertRaises(ExchangeError):
                self.provider(**config).inspect("finance@example.com", "jane@example.com")
        self.which.return_value = None
        with self.assertRaisesRegex(ExchangeError, "PowerShell 7"):
            self.provider().inspect("finance@example.com", "jane@example.com")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
