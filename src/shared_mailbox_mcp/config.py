"""Explicit configuration. Live authority comes from protected deployment policy."""
from __future__ import annotations
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping
from .core import MailboxError, email_address
from .policy import Policy
from .identity import object_id


@dataclass(frozen=True)
class Settings:
    mode: str
    state_dir: Path
    enable_writes: bool
    allowed_mailboxes: frozenset[str]
    allowed_user_domains: frozenset[str]
    organization: str = ""
    app_id: str = ""
    plan_lifetime_seconds: int = 900
    policy: Policy | None = None
    max_pending_plans: int = 100
    max_total_plans: int = 10000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        mode = env.get("MAILBOX_MCP_MODE", "demo").lower()
        if mode not in {"demo", "exchange"}:
            raise MailboxError("MAILBOX_MCP_MODE must be demo or exchange.")
        path = env.get("MAILBOX_MCP_STATE_DIR")
        state_dir = Path(path).expanduser().absolute() if path else Path.home() / ".shared-mailbox-mcp" / mode
        mailbox_text = env.get("MAILBOX_MCP_ALLOWED_MAILBOXES", "")
        domains_text = env.get("MAILBOX_MCP_ALLOWED_USER_DOMAINS", "")
        if mode == "demo":
            mailbox_text = mailbox_text or "finance@example.com,support@example.com,hidden@example.com,personal@example.com"
            domains_text = domains_text or "example.com"
        if not mailbox_text or not domains_text:
            raise MailboxError("Live mode requires MAILBOX_MCP_ALLOWED_MAILBOXES and MAILBOX_MCP_ALLOWED_USER_DOMAINS.")
        mailboxes = frozenset(email_address(x.strip()) for x in mailbox_text.split(",") if x.strip())
        domains = frozenset(x.strip().lower() for x in domains_text.split(",") if x.strip())
        if not mailboxes or not domains or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9.\-]*[a-z0-9])?\.[a-z]{2,63}", d) for d in domains):
            raise MailboxError("Configure exact mailbox addresses and user domains; wildcards are not supported.")
        write_value = env.get("MAILBOX_MCP_ENABLE_WRITES", "false").lower()
        if write_value not in {"true", "false"}:
            raise MailboxError("MAILBOX_MCP_ENABLE_WRITES must be true or false.")
        policy = None
        if mode == "exchange":
            if not env.get("MAILBOX_MCP_POLICY_FILE"):
                raise MailboxError("Live mode requires a protected MAILBOX_MCP_POLICY_FILE.")
            policy = Policy.from_file(env["MAILBOX_MCP_POLICY_FILE"])
            try:
                tenant = object_id(env.get("MAILBOX_MCP_AUTH_TENANT_ID", ""))
            except (ValueError, TypeError):
                raise MailboxError("Configure the expected Entra authentication tenant.") from None
            if tenant != policy.tenant_id or not mailboxes.issubset(policy.mailboxes):
                raise MailboxError("The deployment scope must match its authenticated tenant and authorisation policy.")
            if any(user.rsplit("@", 1)[1] not in domains for address in mailboxes for user in policy.mailboxes[address].delegates):
                raise MailboxError("Every policy delegate must be in the configured domain scope.")
        return cls(mode, state_dir, mode == "demo" or write_value == "true", mailboxes, domains,
                   env.get("EXO_ORGANIZATION", "").lower() if mode == "exchange" else "demo",
                   env.get("EXO_APP_ID", "").lower() if mode == "exchange" else "demo", policy=policy)

    @property
    def context_id(self) -> str:
        return json.dumps({"mode": self.mode, "organization": self.organization, "app_id": self.app_id,
                           "allowed_mailboxes": sorted(self.allowed_mailboxes),
                           "allowed_user_domains": sorted(self.allowed_user_domains),
                           "policy": self.policy.fingerprint if self.policy else None}, sort_keys=True)
