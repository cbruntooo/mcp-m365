"""Real local filesystem and harmless-child checks; no Exchange or cloud access."""

from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from shared_mailbox_mcp.runtime_security import (
    ProcessDeadlineError, ProcessOutputLimitError, RuntimeSecurityError,
    ensure_private_directory, require_private_file, require_trusted_code_file,
    run_bounded_process,
)


@unittest.skipUnless(os.name == "posix", "The privileged runtime requires verified POSIX permissions")
class PrivatePathsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def private_file(self, name="credential"):
        path = self.root / name
        path.write_text("synthetic-credential")
        path.chmod(0o600)
        return path

    def test_creates_private_directories_without_changing_insecure_existing_paths(self):
        path = self.root / "new" / "state"
        self.assertEqual(ensure_private_directory(path), path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        path.chmod(0o755)
        with self.assertRaisesRegex(RuntimeSecurityError, "group or other"):
            ensure_private_directory(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o755)

    def test_private_files_require_real_private_owned_regular_files(self):
        path = self.private_file()
        self.assertEqual(require_private_file(path), path)
        path.chmod(0o640)
        with self.assertRaisesRegex(RuntimeSecurityError, "group or other"):
            require_private_file(path)
        path.chmod(0o600)
        with patch("shared_mailbox_mcp.runtime_security.os.geteuid", return_value=os.geteuid() + 10000):
            with self.assertRaisesRegex(RuntimeSecurityError, "owned"):
                require_private_file(path)
        with self.assertRaises(RuntimeSecurityError):
            require_private_file(self.root)

    def test_symlinks_and_hardlinks_are_rejected(self):
        original = self.private_file()
        link = self.root / "linked"
        link.symlink_to(original)
        with self.assertRaises(RuntimeSecurityError):
            require_private_file(link)
        directory_link = self.root / "directory-link"
        directory_link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(RuntimeSecurityError):
            require_private_file(directory_link / original.name)
        with self.assertRaises(RuntimeSecurityError):
            ensure_private_directory(directory_link)
        hardlink = self.root / "hardlink"
        os.link(original, hardlink)
        with self.assertRaises(RuntimeSecurityError):
            require_private_file(original)

    def test_untrusted_writable_ancestor_is_rejected(self):
        parent = self.root / "mutable"
        parent.mkdir(mode=0o777)
        parent.chmod(0o777)
        path = parent / "credential"
        path.write_text("synthetic")
        path.chmod(0o600)
        with self.assertRaisesRegex(RuntimeSecurityError, "ancestors"):
            require_private_file(path)
        with self.assertRaisesRegex(RuntimeSecurityError, "ancestors"):
            ensure_private_directory(parent / "state")

    def test_readable_installed_code_is_allowed_but_other_writers_are_not(self):
        script = self.private_file("bridge.ps1")
        script.chmod(0o644)
        self.assertEqual(require_trusted_code_file(script), script)
        script.chmod(0o664)
        with self.assertRaises(RuntimeSecurityError):
            require_trusted_code_file(script)

    def test_unverified_platform_fails_closed(self):
        with patch("shared_mailbox_mcp.runtime_security.os.name", "nt"):
            with self.assertRaisesRegex(RuntimeSecurityError, "POSIX"):
                require_private_file(self.root / "unused")


@unittest.skipUnless(os.name == "posix", "The privileged executor uses POSIX bounded pipes")
class BoundedProcessTests(unittest.TestCase):
    def run_child(self, script, **options):
        defaults = {"input": "", "timeout": 3, "env": {"PATH": os.defpath}}
        return run_bounded_process([sys.executable, "-c", script], **(defaults | options))

    def test_round_trip_has_fixed_process_options_and_discards_stderr(self):
        original = subprocess.Popen
        calls = []

        def spawn(*args, **kwargs):
            calls.append(kwargs)
            return original(*args, **kwargs)

        with patch("shared_mailbox_mcp.runtime_security.subprocess.Popen", side_effect=spawn):
            result = self.run_child(
                "import sys; print(sys.stdin.read()); print('private-child-diagnostic', file=sys.stderr)",
                input="structured-input",
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "structured-input\n")
        self.assertEqual(result.stderr, "")
        self.assertIs(calls[0]["shell"], False)
        self.assertIs(calls[0]["close_fds"], True)
        self.assertIs(calls[0]["start_new_session"], True)

    def test_stdout_and_stderr_are_bounded_during_collection(self):
        for descriptor in (1, 2):
            with self.subTest(descriptor=descriptor):
                with self.assertRaises(ProcessOutputLimitError) as caught:
                    self.run_child(
                        f"import os; os.write({descriptor}, b'sensitive-child-data' * 20000)",
                        stdout_limit=1024, stderr_limit=1024,
                    )
                self.assertNotIn("sensitive-child-data", str(caught.exception))

    def test_deadline_kills_and_reaps_child_that_does_not_read_input(self):
        original = subprocess.Popen
        children = []

        def spawn(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child

        started = time.monotonic()
        with patch("shared_mailbox_mcp.runtime_security.subprocess.Popen", side_effect=spawn):
            with self.assertRaises(ProcessDeadlineError):
                self.run_child("import time; time.sleep(60)", input="x" * 32768, timeout=0.15)
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll())

    def test_deadline_still_applies_after_child_closes_output_pipes(self):
        with self.assertRaises(ProcessDeadlineError):
            self.run_child("import os,time; os.close(1); os.close(2); time.sleep(60)", timeout=0.15)

    def test_oversized_request_is_rejected_before_process_creation(self):
        with patch("shared_mailbox_mcp.runtime_security.subprocess.Popen") as spawn:
            with self.assertRaises(RuntimeSecurityError):
                self.run_child("pass", input="x" * 32769)
            spawn.assert_not_called()

    def test_nonzero_exit_is_preserved_without_diagnostics(self):
        result = self.run_child("import sys; print('private-error', file=sys.stderr); sys.exit(7)")
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stderr, "")


if __name__ == "__main__":
    unittest.main()
