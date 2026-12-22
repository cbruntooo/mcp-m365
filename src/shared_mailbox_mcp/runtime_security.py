"""Filesystem and subprocess boundaries for the privileged local runtime.

These checks complement a separately owned service account. They do not isolate
two programs which already have the same operating-system authority.
"""

from __future__ import annotations

import os
from pathlib import Path
import selectors
import signal
import stat
import subprocess
import time
from typing import Mapping, Sequence


class RuntimeSecurityError(ValueError):
    """A safe configuration error which never contains secret file contents."""


class ProcessOutputLimitError(RuntimeError):
    """A child produced more output than the fixed collection budget."""


class ProcessDeadlineError(TimeoutError):
    """A child exceeded its execution deadline."""


def _posix() -> None:
    if os.name != "posix" or not hasattr(os, "geteuid") or not hasattr(os, "O_NOFOLLOW"):
        raise RuntimeSecurityError("Private runtime paths require POSIX ownership and permission checks.")


def _path(value: str | Path) -> Path:
    _posix()
    # Do not resolve symlinks before inspecting them: doing so would hide them.
    return Path(os.path.abspath(Path(value).expanduser()))


def _trusted(stat_result: os.stat_result, *, private: bool, directory: bool = False) -> None:
    if stat_result.st_uid not in {0, os.geteuid()}:
        raise RuntimeSecurityError("Runtime paths must be owned by the service account or root.")
    mode = stat.S_IMODE(stat_result.st_mode)
    if private and mode & 0o077:
        raise RuntimeSecurityError("Private runtime paths must not permit group or other access.")
    if not private and mode & 0o022:
        # A conventional sticky temporary directory is safe to traverse; the
        # leaf beneath it must still be private and owned by this account.
        if not (directory and mode & stat.S_ISVTX):
            raise RuntimeSecurityError("Runtime path ancestors must not be writable by other users.")


def _ancestors(path: Path, *, create: bool = False) -> None:
    parts = list(reversed(path.parents))
    for parent in parts:
        try:
            entry = parent.lstat()
        except FileNotFoundError:
            if not create:
                raise RuntimeSecurityError("A required runtime path does not exist.") from None
            try:
                parent.mkdir(mode=0o700)
            except FileExistsError:
                pass
            entry = parent.lstat()
        if not stat.S_ISDIR(entry.st_mode) or stat.S_ISLNK(entry.st_mode):
            raise RuntimeSecurityError("Runtime paths must not traverse symlinks or non-directories.")
        _trusted(entry, private=False, directory=True)


def require_private_file(value: str | Path) -> Path:
    """Require an existing, owned, private regular file without symlink paths."""
    path = _path(value)
    try:
        _ancestors(path)
        entry = path.lstat()
        if not stat.S_ISREG(entry.st_mode) or stat.S_ISLNK(entry.st_mode) or entry.st_nlink != 1:
            raise RuntimeSecurityError("Private runtime files must be regular files without links.")
        _trusted(entry, private=True)
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
                raise RuntimeSecurityError("The private runtime file changed while being checked.")
            _trusted(opened, private=True)
        finally:
            os.close(descriptor)
    except RuntimeSecurityError:
        raise
    except OSError:
        raise RuntimeSecurityError("The private runtime file is unavailable or its permissions cannot be verified.") from None
    return path


def ensure_private_directory(value: str | Path) -> Path:
    """Create a private state directory or reject an insecure existing path."""
    path = _path(value)
    try:
        _ancestors(path, create=True)
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
        entry = path.lstat()
        if not stat.S_ISDIR(entry.st_mode) or stat.S_ISLNK(entry.st_mode):
            raise RuntimeSecurityError("The state directory must not be a symlink or non-directory.")
        _trusted(entry, private=True, directory=True)
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            opened = os.fstat(descriptor)
            if (opened.st_dev, opened.st_ino) != (entry.st_dev, entry.st_ino):
                raise RuntimeSecurityError("The state directory changed while being checked.")
        finally:
            os.close(descriptor)
    except RuntimeSecurityError:
        raise
    except OSError:
        raise RuntimeSecurityError("The state directory is unavailable or its permissions cannot be verified.") from None
    return path


def require_trusted_code_file(value: str | Path) -> Path:
    """Allow public read access to installed code, but no untrusted writers."""
    path = _path(value)
    try:
        _ancestors(path)
        entry = path.lstat()
        if not stat.S_ISREG(entry.st_mode) or stat.S_ISLNK(entry.st_mode):
            raise RuntimeSecurityError("The installed bridge must be a regular file without symlink paths.")
        _trusted(entry, private=False)
    except RuntimeSecurityError:
        raise
    except OSError:
        raise RuntimeSecurityError("The installed bridge permissions could not be verified.") from None
    return path


def run_bounded_process(
    arguments: Sequence[str], *, input: str, timeout: float,
    env: Mapping[str, str], stdout_limit: int = 256 * 1024,
    stderr_limit: int = 64 * 1024, input_limit: int = 32 * 1024,
) -> subprocess.CompletedProcess[str]:
    """Run a POSIX child with bounded pipes, a deadline and process-group cleanup.

    stderr is drained and counted but never retained or returned. stdout is
    retained only within its fixed byte budget for the bridge-envelope parser.
    No shell is used, and credentials are never supplied in ``input``.
    """
    _posix()
    payload = input.encode("utf-8")
    if len(payload) > input_limit or timeout <= 0 or min(stdout_limit, stderr_limit) < 1:
        raise RuntimeSecurityError("The process request exceeds the configured execution limits.")
    process = subprocess.Popen(
        list(arguments), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, env=dict(env), shell=False, close_fds=True,
        start_new_session=True, bufsize=0,
    )
    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + timeout
    stdout = bytearray()
    stderr_size = 0
    offset = 0

    def close_pipe(pipe) -> None:
        try:
            selector.unregister(pipe)
        except KeyError:
            pass
        pipe.close()

    def kill_group() -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()

    try:
        for stream, name in ((process.stdout, "stdout"), (process.stderr, "stderr")):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, name)
        if payload:
            os.set_blocking(process.stdin.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE, "stdin")
        else:
            process.stdin.close()

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProcessDeadlineError("The child process exceeded its execution deadline.")
            for key, _ in selector.select(min(remaining, 0.1)):
                stream, name = key.fileobj, key.data
                if name == "stdin":
                    try:
                        offset += os.write(stream.fileno(), payload[offset:offset + 8192])
                    except BrokenPipeError:
                        close_pipe(stream)
                        continue
                    except BlockingIOError:
                        continue
                    if offset == len(payload):
                        close_pipe(stream)
                    continue
                available = (stdout_limit - len(stdout)) if name == "stdout" else (stderr_limit - stderr_size)
                try:
                    chunk = os.read(stream.fileno(), min(8192, available + 1))
                except BlockingIOError:
                    continue
                if not chunk:
                    close_pipe(stream)
                    continue
                if len(chunk) > available:
                    raise ProcessOutputLimitError("The child process exceeded an output limit.")
                if name == "stdout":
                    stdout.extend(chunk)
                else:
                    stderr_size += len(chunk)

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ProcessDeadlineError("The child process exceeded its execution deadline.")
        try:
            returncode = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise ProcessDeadlineError("The child process exceeded its execution deadline.") from None
        return subprocess.CompletedProcess(list(arguments), returncode,
                                           stdout.decode("utf-8", errors="replace"), "")
    except BaseException:
        kill_group()
        raise
    finally:
        selector.close()
        for stream in (process.stdin, process.stdout, process.stderr):
            if not stream.closed:
                stream.close()
