"""Exchange Online adapter using a fixed, data-only PowerShell bridge.

No mailbox content is read. The adapter reports direct grants to one named user;
it does not calculate effective access through groups or inherited allow entries.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any
from uuid import UUID


class ExchangeError(RuntimeError):
    """An intentionally sanitised Exchange configuration or execution error."""


_EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+\Z")
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+\Z")
_PERMISSIONS = frozenset({"FullAccess", "SendAs"})
_MARKER = "__MAILBOX_MCP_JSON__"
_MAX_RESPONSE = 256 * 1024
_ERRORS = {
    "invalid_request": "Exchange rejected an invalid bridge request.",
    "scope_denied": "The mailbox or user is outside the configured Exchange scope.",
    "writes_disabled": "Live Exchange writes are disabled.",
    "module_unavailable": "Install the ExchangeOnlineManagement PowerShell module before using live mode.",
    "certificate_failed": "The Exchange certificate could not be loaded. Check the configured PFX and password.",
    "connection_failed": "Exchange sign-in failed. Check application consent, certificate and Exchange role assignments.",
    "lookup_failed": "Exchange could not read the exact mailbox, user or permission records. Check the primary SMTP addresses and app permissions.",
    "unsupported_target": "Live mode supports a SharedMailbox target and an individual UserMailbox delegate only.",
    "ambiguous_identity": "Exchange did not return exactly the requested primary SMTP identities.",
    "invalid_snapshot": "Exchange returned incomplete or unexpected permission data; no assumption about access was made.",
    "stale_snapshot": "The mailbox, user or permissions changed after planning. Inspect access and create a new plan.",
    "denied_permission": "A deny entry was found for this user; automatic changes are blocked.",
    "hidden_mailbox": "The target mailbox is hidden from address lists; automatic changes are blocked.",
    "grant_failed": "Exchange did not confirm this change. Its outcome may be uncertain; inspect before creating a new plan.",
    "not_attempted": "This permission was not attempted after an earlier failure.",
    "verification_failed": "The post-change permission check failed. Inspect access before taking further action.",
    "bridge_failed": "The Exchange bridge failed. Inspect access before retrying a change.",
}


def _email(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 254 or not _EMAIL.fullmatch(value):
        raise ExchangeError("Supply one exact primary SMTP email address, without a display name, wildcard or shell syntax.")
    return value.lower()


def _uuid(value: Any) -> str:
    try:
        parsed = UUID(value) if isinstance(value, str) else None
    except (ValueError, AttributeError, TypeError):
        parsed = None
    if parsed is None or parsed.int == 0:
        raise ExchangeError("Exchange returned an invalid immutable object identifier.")
    return str(parsed)


def _snapshot(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ExchangeError(_ERRORS["invalid_snapshot"])
    try:
        result = {key: value[key] for key in (
            "mailbox", "mailbox_id", "mailbox_type", "user", "user_id", "user_type",
            "full_access", "send_as", "denied_permissions", "hidden_from_address_lists", "source",
        )}
        result["mailbox"] = _email(result["mailbox"])
        result["user"] = _email(result["user"])
        result["mailbox_id"] = _uuid(result["mailbox_id"])
        result["user_id"] = _uuid(result["user_id"])
        if result["mailbox_type"] != "SharedMailbox" or result["user_type"] != "UserMailbox":
            raise ExchangeError(_ERRORS["unsupported_target"])
        if result["source"] != "exchange":
            raise ExchangeError(_ERRORS["invalid_snapshot"])
        for key in ("full_access", "send_as", "hidden_from_address_lists"):
            if type(result[key]) is not bool:
                raise ExchangeError(_ERRORS["invalid_snapshot"])
        denied = result["denied_permissions"]
        if not isinstance(denied, list) or any(not isinstance(p, str) or p not in _PERMISSIONS for p in denied):
            raise ExchangeError(_ERRORS["invalid_snapshot"])
        result["denied_permissions"] = sorted(set(denied))
        return result
    except (KeyError, TypeError):
        raise ExchangeError(_ERRORS["invalid_snapshot"]) from None


class ExchangeProvider:
    """A single configured tenant; environment changes require a server restart.

    Required: EXO_ORGANIZATION, EXO_APP_ID, EXO_CERTIFICATE_PATH,
    MAILBOX_MCP_ALLOWED_MAILBOXES and MAILBOX_MCP_ALLOWED_USER_DOMAINS.
    Optional: EXO_CERTIFICATE_PASSWORD, EXO_PWSH_PATH, EXO_TIMEOUT_SECONDS.
    Writes additionally require MAILBOX_MCP_ENABLE_WRITES=true.
    """

    def __init__(self) -> None:
        self._environment = dict(os.environ)
        self._script = Path(__file__).parent / "powershell" / "exchange_bridge.ps1"

    def _check_scope(self, mailbox: str, user: str, *, write: bool) -> tuple[str, str]:
        mailbox, user = _email(mailbox), _email(user)
        configured_mailboxes = self._environment.get("MAILBOX_MCP_ALLOWED_MAILBOXES", "")
        configured_domains = self._environment.get("MAILBOX_MCP_ALLOWED_USER_DOMAINS", "")
        try:
            mailboxes = {_email(item.strip()) for item in configured_mailboxes.split(",") if item.strip()}
        except ExchangeError:
            raise ExchangeError("MAILBOX_MCP_ALLOWED_MAILBOXES must contain exact primary SMTP addresses.") from None
        domains = {item.strip().lower() for item in configured_domains.split(",") if item.strip()}
        if not mailboxes or not domains or any(not _DOMAIN.fullmatch(item) for item in domains):
            raise ExchangeError("Live mode requires explicit allowed mailboxes and user domains; wildcards are not supported.")
        if mailbox not in mailboxes or user.rsplit("@", 1)[1] not in domains:
            raise ExchangeError(_ERRORS["scope_denied"])
        if write and self._environment.get("MAILBOX_MCP_ENABLE_WRITES", "").strip().lower() != "true":
            raise ExchangeError(_ERRORS["writes_disabled"])
        return mailbox, user

    def _connection(self) -> tuple[str, int, dict[str, str]]:
        environment = self._environment.copy()
        organization = environment.get("EXO_ORGANIZATION", "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9\-]*\.onmicrosoft\.com", organization):
            raise ExchangeError("Set EXO_ORGANIZATION to the tenant's primary .onmicrosoft.com domain.")
        try:
            app_id = str(UUID(environment.get("EXO_APP_ID", "")))
        except ValueError:
            raise ExchangeError("Set EXO_APP_ID to the application client ID.") from None
        if UUID(app_id).int == 0:
            raise ExchangeError("Set EXO_APP_ID to the application client ID.")
        try:
            certificate = Path(environment.get("EXO_CERTIFICATE_PATH", "")).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            raise ExchangeError("Set EXO_CERTIFICATE_PATH to an existing PFX certificate file.") from None
        if not certificate.is_file() or certificate.suffix.lower() not in {".pfx", ".p12"}:
            raise ExchangeError("Set EXO_CERTIFICATE_PATH to an existing PFX certificate file.")
        try:
            timeout = int(environment.get("EXO_TIMEOUT_SECONDS", "120"))
        except ValueError:
            raise ExchangeError("EXO_TIMEOUT_SECONDS must be an integer between 10 and 300.") from None
        if not 10 <= timeout <= 300:
            raise ExchangeError("EXO_TIMEOUT_SECONDS must be an integer between 10 and 300.")
        executable = shutil.which(environment.get("EXO_PWSH_PATH", "pwsh"))
        if not executable:
            raise ExchangeError("PowerShell 7 is required for live mode. Install pwsh or set EXO_PWSH_PATH.")
        if not self._script.is_file():
            raise ExchangeError("The packaged Exchange bridge script is missing. Reinstall this project.")
        environment["EXO_ORGANIZATION"] = organization
        environment["EXO_APP_ID"] = app_id
        environment["EXO_CERTIFICATE_PATH"] = str(certificate)
        return executable, timeout, environment

    def _invoke(self, payload: dict[str, Any]) -> Any:
        executable, timeout, environment = self._connection()
        arguments = [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(self._script)]
        try:
            # subprocess.run kills and waits for the child if its timeout expires.
            # Tool inputs are stdin JSON, never PowerShell expressions or arguments.
            completed = subprocess.run(
                arguments, input=json.dumps(payload, separators=(",", ":")),
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=timeout, check=False, shell=False, env=environment,
            )
        except subprocess.TimeoutExpired:
            raise ExchangeError("The Exchange call timed out. A change may have reached Exchange; inspect access before creating a new plan.") from None
        except OSError:
            raise ExchangeError("The Exchange PowerShell process could not be started.") from None
        # Never return raw stdout/stderr: external modules can include credentials
        # or tenant details in their errors. Only the fixed envelope is accepted.
        if not isinstance(completed.stdout, str) or len(completed.stdout) > _MAX_RESPONSE:
            raise ExchangeError("Exchange returned an invalid bridge response.")
        records = [line[len(_MARKER):] for line in completed.stdout.splitlines() if line.startswith(_MARKER)]
        if len(records) != 1:
            raise ExchangeError("Exchange returned no unambiguous bridge result. Inspect access before retrying a change.")
        try:
            envelope = json.loads(records[0])
        except (ValueError, TypeError):
            raise ExchangeError("Exchange returned an invalid bridge response.") from None
        if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
            raise ExchangeError("Exchange returned an invalid bridge response.")
        if not envelope["ok"]:
            code = envelope.get("code")
            raise ExchangeError(_ERRORS.get(code, _ERRORS["bridge_failed"]) if isinstance(code, str) else _ERRORS["bridge_failed"])
        if completed.returncode != 0 or "result" not in envelope:
            raise ExchangeError("The Exchange process did not complete cleanly. Inspect access before retrying a change.")
        return envelope["result"]

    def inspect(self, mailbox: str, user: str) -> dict[str, Any]:
        mailbox, user = self._check_scope(mailbox, user, write=False)
        result = _snapshot(self._invoke({"operation": "inspect", "mailbox": mailbox, "user": user}))
        if result["mailbox"] != mailbox or result["user"] != user:
            raise ExchangeError(_ERRORS["ambiguous_identity"])
        return result

    def grant(self, mailbox: str, user: str, permissions: list[str], expected: dict[str, Any]) -> dict[str, Any]:
        return self._change(mailbox, user, permissions, expected, "grant")

    def remove(self, mailbox: str, user: str, permissions: list[str], expected: dict[str, Any]) -> dict[str, Any]:
        return self._change(mailbox, user, permissions, expected, "remove")

    def review(self, mailbox: str) -> dict:
        from .reports import validate_review
        mailbox = _email(mailbox)
        allowed = {_email(m.strip()) for m in self._environment.get("MAILBOX_MCP_ALLOWED_MAILBOXES", "").split(",") if m.strip()}
        if mailbox not in allowed:
            raise ExchangeError(_ERRORS["scope_denied"])
        return validate_review(self._invoke({"operation": "review", "mailbox": mailbox}), mailbox, "exchange")

    def _change(self, mailbox: str, user: str, permissions: list[str], expected: dict[str, Any], action: str) -> dict[str, Any]:
        changed_key, unchanged_key = ("removed", "already_absent") if action == "remove" else ("added", "already_present")
        mailbox, user = self._check_scope(mailbox, user, write=True)
        if not isinstance(permissions, list) or not permissions or any(not isinstance(p, str) or p not in _PERMISSIONS for p in permissions) or len(set(permissions)) != len(permissions):
            raise ExchangeError("Only distinct FullAccess and SendAs grants are supported.")
        expected = _snapshot(expected)
        if expected["mailbox"] != mailbox or expected["user"] != user:
            raise ExchangeError(_ERRORS["stale_snapshot"])
        if expected["denied_permissions"]:
            raise ExchangeError(_ERRORS["denied_permission"])
        if expected["hidden_from_address_lists"]:
            raise ExchangeError(_ERRORS["hidden_mailbox"])
        result = self._invoke({
            "operation": action, "mailbox": mailbox, "user": user,
            "permissions": permissions, "expected": expected,
        })
        if not isinstance(result, dict):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        requested = set(permissions)
        for key in (changed_key, unchanged_key):
            values = result.get(key)
            if not isinstance(values, list) or any(not isinstance(p, str) or p not in requested for p in values) or len(values) != len(set(values)):
                raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        if set(result[changed_key]) & set(result[unchanged_key]):
            raise ExchangeError("Exchange returned an inconsistent grant result; inspect access before continuing.")
        errors = result.get("errors")
        if not isinstance(errors, dict) or any(key not in requested | {"verification"} for key in errors):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        safe_errors = {key: _ERRORS.get(code, _ERRORS["grant_failed"]) for key, code in errors.items() if isinstance(code, str)}
        if len(safe_errors) != len(errors):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        accounted = set(result[changed_key]) | set(result[unchanged_key]) | set(errors)
        if not requested.issubset(accounted):
            raise ExchangeError("Exchange did not account for every requested permission; inspect access before continuing.")
        snapshot = _snapshot(result["snapshot"]) if result.get("snapshot") is not None else None
        if snapshot is None:
            safe_errors["verification"] = _ERRORS["verification_failed"]
        elif any(snapshot[key] != expected[key] for key in ("mailbox", "mailbox_id", "user", "user_id")):
            safe_errors["verification"] = "The post-change identities no longer match the approved identities. Inspect access before continuing."
        return {changed_key: result[changed_key], unchanged_key: result[unchanged_key], "errors": safe_errors, "snapshot": snapshot}

