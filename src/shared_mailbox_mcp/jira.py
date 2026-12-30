"""Optional Jira Cloud request linking. Never interprets ticket text as authority."""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.request
from urllib.parse import urlsplit

from .core import MailboxError


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise MailboxError("Jira redirected the request; check the configured site.")


class JiraClient:
    def __init__(self, base_url: str, email: str, token: str, projects: str, enable_comments=False):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+\.atlassian\.net", parsed.hostname or "")
                or parsed.username or parsed.password or parsed.port or parsed.query or parsed.fragment
                or parsed.path not in {"", "/"}):
            raise MailboxError("JIRA_BASE_URL must be an HTTPS Jira Cloud site without a path.")
        self.base_url = "https://" + parsed.hostname
        self.projects = frozenset(p.strip() for p in projects.split(",") if p.strip())
        if not self.projects or any(not re.fullmatch(r"[A-Z][A-Z0-9_]*", p) for p in self.projects):
            raise MailboxError("Configure explicit JIRA_ALLOWED_PROJECTS.")
        if not email or not token:
            raise MailboxError("Jira requires a configured email and API token.")
        self._auth = base64.b64encode(f"{email}:{token}".encode()).decode()
        self.enable_comments = enable_comments

    @classmethod
    def from_env(cls):
        if not os.environ.get("JIRA_BASE_URL"):
            return None
        return cls(os.environ["JIRA_BASE_URL"], os.environ.get("JIRA_EMAIL", ""),
                   os.environ.get("JIRA_API_TOKEN", ""), os.environ.get("JIRA_ALLOWED_PROJECTS", ""),
                   os.environ.get("JIRA_ENABLE_COMMENTS", "false").lower() == "true")

    def key(self, key: str) -> str:
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]*-[1-9][0-9]*", key)
                or key.rsplit("-", 1)[0] not in self.projects):
            raise MailboxError("Use an issue key from an allowed Jira project.")
        return key

    def _request(self, path: str, payload=None):
        request = urllib.request.Request(self.base_url + "/rest/api/3/" + path,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={"Authorization": "Basic " + self._auth, "Accept": "application/json",
                     "Content-Type": "application/json"})
        try:
            # No redirects, retries or raw remote errors. A failed POST may have committed.
            opener = urllib.request.build_opener(NoRedirect())
            with opener.open(request, timeout=20) as response:
                if response.status != (201 if payload is not None else 200):
                    raise ValueError("Unexpected status")
                raw = response.read(65537)
                if len(raw) > 65536:
                    raise ValueError("Oversized response")
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError("Invalid response")
                return result
        except Exception:
            raise MailboxError("Jira request failed. Check access/configuration; a comment may have been accepted. Do not blindly retry.") from None

    def resolve(self, key: str) -> dict:
        key = self.key(key)
        result = self._request(f"issue/{key}?fields=status")
        if result.get("key") != key or not str(result.get("id", "")).isdigit():
            raise MailboxError("Jira returned a different or incomplete issue identity.")
        return {"key": key, "id": str(result["id"]), "base_url": self.base_url}

    def check_link(self, link: dict):
        if link.get("base_url") != self.base_url:
            raise MailboxError("Jira site changed since planning. Refusing to publish.")
        if self.resolve(link["key"]) != link:
            raise MailboxError("Jira issue identity changed since planning.")

    def publish(self, plan: dict) -> str:
        if not self.enable_comments:
            raise MailboxError("Jira comments are disabled; set JIRA_ENABLE_COMMENTS=true.")
        self.check_link(plan["jira"])
        # Do not copy request text, addresses or tenant configuration into comments.
        text = (f"M365 change plan {plan['plan_id']}: {plan.get('action', 'grant')} "
                f"{', '.join(plan['permissions'])}; verified at {plan['completed_at']}. "
                "Direct permissions only; effective group access and Outlook readiness are not assessed.")
        payload = {"body": {"type": "doc", "version": 1, "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": text}]}]}}
        # Use immutable issue ID after validating the approved issue key/site.
        result = self._request(f"issue/{plan['jira']['id']}/comment", payload)
        if not isinstance(result.get("id"), str) or not result["id"].isdigit():
            raise MailboxError("Jira comment result is uncertain; check the issue manually.")
        return result["id"]
