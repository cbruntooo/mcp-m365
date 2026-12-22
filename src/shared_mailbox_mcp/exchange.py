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
import threading
from typing import Any
from uuid import UUID

from .runtime_security import (
    ProcessDeadlineError, ProcessOutputLimitError, RuntimeSecurityError,
    require_private_file, require_trusted_code_file, run_bounded_process,
)


class ExchangeError(RuntimeError):
    """An intentionally sanitised Exchange configuration or execution error."""


_EMAIL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+\Z")
_DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?)+\Z")
_PERMISSIONS = frozenset({"FullAccess", "SendAs"})
_MARKER = "__MAILBOX_MCP_JSON__"
_MAX_RESPONSE = 256 * 1024
_RUNTIME_ENV = frozenset({"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LC_CTYPE", "TZ"})
_EXCHANGE_ENV = frozenset({
    "EXO_ORGANIZATION", "EXO_APP_ID", "EXO_CERTIFICATE_PATH",
    "EXO_CERTIFICATE_PASSWORD_FILE", "EXO_PWSH_PATH", "EXO_TIMEOUT_SECONDS",
    "EXO_MODULE_VERSION", "MAILBOX_MCP_ALLOWED_MAILBOXES",
    "MAILBOX_MCP_ALLOWED_USER_DOMAINS", "MAILBOX_MCP_ENABLE_WRITES",
    "MAILBOX_MCP_AUTH_TENANT_ID",
})
_ERRORS = {
    "invalid_request": "Exchange rejected an invalid bridge request.",
    "scope_denied": "The mailbox or user is outside the configured Exchange scope.",
    "writes_disabled": "Live Exchange writes are disabled.",
    "module_unavailable": "Install the ExchangeOnlineManagement PowerShell module before using live mode.",
    "certificate_failed": "The Exchange certificate could not be loaded. Check the configured PFX and password.",
    "connection_failed": "Exchange sign-in failed. Check application consent, certificate and Exchange role assignments.",
    "connection_mismatch": "The Exchange connection does not match the configured tenant and application identity. No mailbox operation was started.",
    "lookup_failed": "Exchange could not read the exact mailbox, user or permission records. Check the primary SMTP addresses and app permissions.",
    "unsupported_target": "Live mode supports a SharedMailbox target and an individual UserMailbox delegate only.",
    "ambiguous_identity": "Exchange did not return exactly the requested primary SMTP identities.",
    "invalid_snapshot": "Exchange returned incomplete or unexpected permission data; no assumption about access was made.",
    "stale_snapshot": "The mailbox, user or permissions changed after planning. Inspect access and create a new plan.",
    "denied_permission": "A deny entry was found for this user; automatic grants are blocked.",
    "hidden_mailbox": "The target mailbox is hidden from address lists; automatic grants are blocked.",
    "grant_failed": "Exchange did not confirm this grant. Its outcome may be uncertain; inspect before creating a new plan.",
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
    EXO_CERTIFICATE_PASSWORD_FILE, EXO_MODULE_VERSION,
    MAILBOX_MCP_AUTH_TENANT_ID, MAILBOX_MCP_ALLOWED_MAILBOXES and
    MAILBOX_MCP_ALLOWED_USER_DOMAINS.
    Optional: EXO_PWSH_PATH, EXO_TIMEOUT_SECONDS.
    Writes additionally require MAILBOX_MCP_ENABLE_WRITES=true.
    """

    _execution_slots = threading.BoundedSemaphore(2)

    def __init__(self) -> None:
        # Do not inherit unrelated cloud, source-control or model credentials.
        self._environment = {key: value for key, value in os.environ.items()
                             if key in _RUNTIME_ENV | _EXCHANGE_ENV}
        self._legacy_password_present = "EXO_CERTIFICATE_PASSWORD" in os.environ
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
        if self._legacy_password_present:
            raise ExchangeError("Remove EXO_CERTIFICATE_PASSWORD; supply EXO_CERTIFICATE_PASSWORD_FILE from protected service storage.")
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
            expected_tenant = UUID(environment.get("MAILBOX_MCP_AUTH_TENANT_ID", ""))
        except ValueError:
            raise ExchangeError("Set MAILBOX_MCP_AUTH_TENANT_ID to the authorised tenant ID.") from None
        if expected_tenant.int == 0:
            raise ExchangeError("Set MAILBOX_MCP_AUTH_TENANT_ID to the authorised tenant ID.")
        try:
            certificate = require_private_file(environment.get("EXO_CERTIFICATE_PATH", ""))
            password_file = require_private_file(environment.get("EXO_CERTIFICATE_PASSWORD_FILE", ""))
            if certificate.suffix.lower() not in {".pfx", ".p12"} or not 0 < certificate.stat().st_size <= 1024 * 1024:
                raise RuntimeSecurityError("Invalid certificate file.")
            if not 0 < password_file.stat().st_size <= 4096:
                raise RuntimeSecurityError("Invalid password file.")
        except (OSError, RuntimeSecurityError):
            raise ExchangeError("Configure private, owned PFX and password files with no symlink paths or access for other users.") from None
        module_version = environment.get("EXO_MODULE_VERSION", "").strip()
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?", module_version):
            raise ExchangeError("Set EXO_MODULE_VERSION to the exact reviewed ExchangeOnlineManagement module version.")
        try:
            timeout = int(environment.get("EXO_TIMEOUT_SECONDS", "120"))
        except ValueError:
            raise ExchangeError("EXO_TIMEOUT_SECONDS must be an integer between 10 and 300.") from None
        if not 10 <= timeout <= 300:
            raise ExchangeError("EXO_TIMEOUT_SECONDS must be an integer between 10 and 300.")
        executable = shutil.which(environment.get("EXO_PWSH_PATH", "pwsh"))
        if not executable or not Path(executable).is_absolute():
            raise ExchangeError("PowerShell 7 is required for live mode. Install pwsh or set EXO_PWSH_PATH.")
        try:
            # Package-managed executable symlinks are normal. Resolve the chosen
            # executable once, then validate and invoke that trusted real path.
            executable = str(require_trusted_code_file(Path(executable).resolve(strict=True)))
            if not os.access(executable, os.X_OK):
                raise RuntimeSecurityError("The selected runtime is not executable.")
            require_trusted_code_file(self._script)
        except (OSError, RuntimeSecurityError):
            raise ExchangeError("Install PowerShell and the Exchange bridge in owned paths which other users cannot modify.") from None
        environment["EXO_ORGANIZATION"] = organization
        environment["EXO_APP_ID"] = app_id
        environment["MAILBOX_MCP_AUTH_TENANT_ID"] = str(expected_tenant)
        environment["EXO_CERTIFICATE_PATH"] = str(certificate)
        environment["EXO_CERTIFICATE_PASSWORD_FILE"] = str(password_file)
        environment["EXO_MODULE_VERSION"] = module_version
        return executable, timeout, environment

    def _invoke(self, payload: dict[str, Any]) -> Any:
        executable, timeout, environment = self._connection()
        arguments = [executable, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(self._script)]
        if not self._execution_slots.acquire(blocking=False):
            raise ExchangeError("The Exchange executor is busy. No new call was started.")
        try:
            completed = run_bounded_process(
                arguments, input=json.dumps(payload, separators=(",", ":")),
                timeout=timeout, env=environment,
            )
        except ProcessDeadlineError:
            raise ExchangeError("The Exchange call timed out. A change may have reached Exchange; inspect access before creating a new plan.") from None
        except ProcessOutputLimitError:
            raise ExchangeError("The Exchange call exceeded an output limit. A change may have reached Exchange; inspect access before creating a new plan.") from None
        except RuntimeSecurityError:
            raise ExchangeError("The Exchange request could not run within the configured runtime security limits.") from None
        except OSError:
            raise ExchangeError("The Exchange PowerShell process could not be started.") from None
        finally:
            self._execution_slots.release()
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
            "operation": "grant", "mailbox": mailbox, "user": user,
            "permissions": permissions, "expected": expected,
        })
        if not isinstance(result, dict):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        requested = set(permissions)
        for key in ("added", "already_present"):
            values = result.get(key)
            if not isinstance(values, list) or any(not isinstance(p, str) or p not in requested for p in values) or len(values) != len(set(values)):
                raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        if set(result["added"]) & set(result["already_present"]):
            raise ExchangeError("Exchange returned an inconsistent grant result; inspect access before continuing.")
        errors = result.get("errors")
        if not isinstance(errors, dict) or any(key not in requested | {"verification"} for key in errors):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        safe_errors = {key: _ERRORS.get(code, _ERRORS["grant_failed"]) for key, code in errors.items() if isinstance(code, str)}
        if len(safe_errors) != len(errors):
            raise ExchangeError("Exchange returned an invalid grant result; inspect access before continuing.")
        accounted = set(result["added"]) | set(result["already_present"]) | set(errors)
        if not requested.issubset(accounted):
            raise ExchangeError("Exchange did not account for every requested permission; inspect access before continuing.")
        snapshot = _snapshot(result["snapshot"]) if result.get("snapshot") is not None else None
        if snapshot is None:
            safe_errors["verification"] = _ERRORS["verification_failed"]
        elif any(snapshot[key] != expected[key] for key in ("mailbox", "mailbox_id", "user", "user_id")):
            safe_errors["verification"] = "The post-change identities no longer match the approved identities. Inspect access before continuing."
        return {"added": result["added"], "already_present": result["already_present"], "errors": safe_errors, "snapshot": snapshot}
