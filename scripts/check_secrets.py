"""Offline, redacted credential-format checks for source and fetched Git history.

This is a prevention gate, not a guarantee that arbitrary secrets are absent.
Run with the locked dev environment; see SECURITY.md for coverage limits.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Iterator


MAX_BLOB_BYTES = 8 * 1024 * 1024
FORBIDDEN_SUFFIXES = {".pfx", ".p12", ".pem", ".key", ".db", ".sqlite", ".sqlite3"}
FINE_GRAINED_GITHUB_TOKEN = re.compile(r"\bgithub_pat_[A-Za-z0-9_]{80,}\b")

# Reviewed false positive: the exact synthetic userinfo URL on a reserved .test
# host in AuthConfig's rejection test. Restrict the exception to its full line,
# detector, current test path, and the one historical blob already published.
# No file, history range, or other provider finding is exempted.
REVIEWED_URL_FIXTURE_LINE_SHA256 = "2290e392f1e2a959603bf92d6c855d8e1837253b9a03456e45e56f760a7e124e"
REVIEWED_URL_FIXTURE_LOCATIONS = {
    "tests/test_auth.py",
    "history:d86696a0cab206be0a608e3ba466f2b611a20a01",
}


class ScanError(Exception):
    """The scan could not cover the requested source safely."""


@dataclass(frozen=True, order=True)
class Finding:
    location: str
    line: int
    detector: str

    def redacted(self) -> str:
        return f"{json.dumps(self.location)}:{self.line}: {self.detector}"


def git(root: Path, *args: str) -> bytes:
    """Use fixed argv, never a shell, and never echo Git's raw output on failure."""
    try:
        return subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=60,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise ScanError("Git could not provide the requested source or history.") from exc


def forbidden_path(path: str) -> bool:
    name = Path(path).name.lower()
    return (
        (name.startswith(".env") and name != ".env.example")
        or Path(name).suffix in FORBIDDEN_SUFFIXES
        or name.endswith((".token-cache.json", ".db-wal", ".db-shm"))
        or ".state" in Path(path).parts
        or ".secrets" in Path(path).parts
    )


@contextmanager
def credential_detectors() -> Iterator[None]:
    # Import only when scanning: Git traversal tests can run without optional dev tools.
    from detect_secrets.settings import default_settings

    with default_settings() as settings:
        settings.disable_plugins(
            "Base64HighEntropyString", "HexHighEntropyString", "KeywordDetector",
            "IPPublicDetector",
        )
        # Empty configurable filters means no inline allowlist, lock-file exemption,
        # or provider verification. Candidate credentials stay on this host.
        settings.configure_filters([])
        yield


def scan_content(data: bytes, location: str) -> set[Finding]:
    from detect_secrets.core.scan import scan_line

    if len(data) > MAX_BLOB_BYTES:
        raise ScanError("A source blob exceeds the scanner's size limit.")
    if b"\x00" in data:
        raise ScanError("A binary source blob requires explicit scanner support.")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ScanError("A non-UTF-8 source blob requires explicit scanner support.") from exc
    findings: set[Finding] = set()
    for number, line in enumerate(content.splitlines(), start=1):
        for match in scan_line(line):
            if (
                match.type == "Basic Auth Credentials"
                and location in REVIEWED_URL_FIXTURE_LOCATIONS
                and hashlib.sha256(line.encode("utf-8")).hexdigest() == REVIEWED_URL_FIXTURE_LINE_SHA256
            ):
                continue
            # Do not retain, hash for output, verify, or print match.secret_value.
            findings.add(Finding(location, number, match.type))
        if FINE_GRAINED_GITHUB_TOKEN.search(line):
            findings.add(Finding(location, number, "GitHub fine-grained token"))
    return findings


def working_tree(root: Path) -> tuple[set[Finding], int]:
    findings: set[Finding] = set()
    count = 0
    names = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    for raw in sorted(set(names.split(b"\x00")) - {b""}):
        relative = raw.decode("utf-8")
        path = root / relative
        if forbidden_path(relative):
            findings.add(Finding(relative, 0, "Forbidden credential/state file"))
            continue
        if path.is_symlink() or not path.resolve().is_relative_to(root):
            raise ScanError("A source symlink or external path cannot be scanned.")
        if not path.exists():
            continue  # A tracked deletion is still examined by the history scan.
        if not path.is_file() or path.stat().st_size > MAX_BLOB_BYTES:
            raise ScanError("A source entry is unsupported or exceeds the size limit.")
        findings.update(scan_content(path.read_bytes(), relative))
        count += 1
    return findings, count


def history(root: Path) -> tuple[set[Finding], int]:
    if git(root, "rev-parse", "--is-shallow-repository").strip() != b"false":
        raise ScanError("Full history is required; fetch-depth must be 0.")
    findings: set[Finding] = set()
    blobs: set[str] = set()
    commits = git(root, "rev-list", "--all").decode("ascii").splitlines()
    if not commits:
        raise ScanError("No fetched commits were available for the history scan.")
    for commit in commits:
        entries = git(root, "ls-tree", "-r", "-z", commit).split(b"\x00")
        for entry in filter(None, entries):
            metadata, raw_path = entry.split(b"\t", 1)
            mode, kind, oid = metadata.decode("ascii").split()
            path = raw_path.decode("utf-8")
            if kind != "blob" or mode == "120000":
                raise ScanError("A history entry is a symlink or unsupported object.")
            if forbidden_path(path):
                findings.add(Finding(f"history:{oid[:12]}:{path}", 0, "Forbidden credential/state file"))
            blobs.add(oid)
    for oid in sorted(blobs):
        if int(git(root, "cat-file", "-s", oid)) > MAX_BLOB_BYTES:
            raise ScanError("A history blob exceeds the scanner's size limit.")
        findings.update(scan_content(git(root, "cat-file", "blob", oid), f"history:{oid}"))
    return findings, len(blobs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--history", action="store_true", help="require and scan all fetched Git history")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        with credential_detectors():
            findings, files = working_tree(root)
            blobs = 0
            if args.history:
                previous, blobs = history(root)
                findings.update(previous)
    except ImportError:
        print("Secret check unavailable: install the locked development dependencies.", file=sys.stderr)
        return 2
    except (ScanError, OSError, UnicodeError, ValueError):
        # Exception text and raw subprocess output can contain source data.
        print("Secret check incomplete: unsupported source, missing history, or a read failure.", file=sys.stderr)
        return 2
    for finding in sorted(findings):
        print(finding.redacted())
    if findings:
        print(f"Credential gate failed: {len(findings)} finding(s); matched values are redacted.")
        return 1
    print(f"Credential-format scan passed: {files} source files and {blobs} unique fetched-history blobs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
