"""Verify scanner redaction, actual provider detection and deleted-file history."""

from contextlib import redirect_stdout
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from scripts import check_secrets as gate


HAS_DETECT_SECRETS = importlib.util.find_spec("detect_secrets") is not None


class SecretGateTests(unittest.TestCase):
    def test_credential_file_policy_allows_only_example_environment(self):
        self.assertFalse(gate.forbidden_path(".env.example"))
        for path in (".env", "config/.env.prod", "certificate.pfx", "token.key", "state.db", "operator.token-cache.json"):
            with self.subTest(path=path):
                self.assertTrue(gate.forbidden_path(path))

    def test_diagnostic_escapes_control_characters(self):
        rendered = gate.Finding("config\nfile.txt", 8, "Provider token").redacted()
        self.assertNotIn("\n", rendered)
        self.assertIn("\\n", rendered)

    def test_history_includes_deleted_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            def git(*args):
                subprocess.run(["git", "-C", str(root), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            git("init")
            git("config", "user.name", "Scanner Test")
            git("config", "user.email", "scanner@example.invalid")
            (root / "removed.txt").write_text("synthetic-sensitive-content")
            git("add", "removed.txt")
            git("commit", "-m", "Add test fixture")
            git("rm", "removed.txt")
            git("commit", "-m", "Remove test fixture")
            with patch.object(gate, "scan_content", return_value=set()) as scan:
                findings, count = gate.history(root)
            self.assertEqual(findings, set())
            self.assertEqual(count, 1)
            self.assertEqual(scan.call_args.args[0], b"synthetic-sensitive-content")

    def test_shallow_history_fails_closed(self):
        with patch.object(gate, "git", return_value=b"true\n"):
            with self.assertRaises(gate.ScanError):
                gate.history(Path.cwd())

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_provider_format_is_detected_without_network_or_value_output(self):
        token = "ghp_" + "A" * 36
        with gate.credential_detectors(), patch("requests.sessions.Session.request", side_effect=AssertionError("network forbidden")):
            findings = gate.scan_content(f"TOKEN={token}".encode(), "sample.txt")
        self.assertTrue(findings)
        rendered = "\n".join(item.redacted() for item in findings)
        self.assertNotIn(token, rendered)
        self.assertIn("GitHub", rendered)

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_private_key_and_fine_grained_token_formats(self):
        header = "-----BEGIN " + "PRIVATE KEY-----"
        token = "github_pat_" + "A" * 82
        with gate.credential_detectors():
            findings = gate.scan_content(f"{header}\n{token}".encode(), "sample.txt")
        self.assertEqual({item.line for item in findings}, {1, 2})
        self.assertNotIn(token, repr(findings))

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_cli_reports_failure_without_candidate_credentials(self):
        token = "ghp_" + "B" * 36
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            subprocess.run(["git", "init", str(root)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            (root / "config.txt").write_text(token)
            output = io.StringIO()
            with redirect_stdout(output):
                result = gate.main(["--root", str(root)])
            self.assertEqual(result, 1)
            self.assertNotIn(token, output.getvalue())

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_unsupported_source_fails_closed(self):
        with gate.credential_detectors():
            for data in (b"\x00binary", b"\xff"):
                with self.subTest(data=data):
                    with self.assertRaises(gate.ScanError):
                        gate.scan_content(data, "unsupported")

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_reviewed_synthetic_url_exception_is_exact_and_location_bound(self):
        line = " " * 12 + '{"public_url": "' + "https://" + "user:password@" + 'mcp.example.test/mcp"},'
        with gate.credential_detectors():
            for location in gate.REVIEWED_URL_FIXTURE_LOCATIONS:
                self.assertFalse(gate.scan_content(line.encode(), location))
            self.assertTrue(gate.scan_content(line.encode(), "production.py"))
            self.assertTrue(gate.scan_content(line.encode(), "history:" + "f" * 40))
            changed = line.replace("password", "different-password")
            self.assertTrue(gate.scan_content(changed.encode(), "tests/test_auth.py"))

    @unittest.skipUnless(HAS_DETECT_SECRETS, "requires locked dev dependency detect-secrets")
    def test_reviewed_fixture_does_not_exempt_other_lines_or_detectors(self):
        line = " " * 12 + '{"public_url": "' + "https://" + "user:password@" + 'mcp.example.test/mcp"},'
        token = "ghp_" + "C" * 36
        with gate.credential_detectors():
            separate_line = gate.scan_content((line + "\n" + token).encode(), "tests/test_auth.py")
            same_line = gate.scan_content((line + token).encode(), "tests/test_auth.py")
        self.assertEqual({finding.line for finding in separate_line}, {2})
        self.assertTrue(any(finding.detector == "GitHub Token" for finding in same_line))
        self.assertTrue(any(finding.detector == "Basic Auth Credentials" for finding in same_line))


if __name__ == "__main__":
    unittest.main()
