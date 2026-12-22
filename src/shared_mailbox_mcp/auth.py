"""Entra resource-server authentication and bounded HTTP ingress.

This module validates access tokens using PyJWT and Microsoft's tenant JWKS.
It does not issue tokens, handle passwords, or forward caller tokens to Exchange.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import json
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Mapping
from urllib.parse import urlsplit
from uuid import UUID

import jwt
from mcp.server.auth.provider import AccessToken
from pydantic import AnyHttpUrl
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .core import MailboxError

if TYPE_CHECKING:
    from .identity import Principal

REQUIRED_SCOPE = "Mailbox.Access"
KNOWN_ROLES = frozenset({"M365.Read", "M365.Request", "M365.Approve", "M365.Apply"})
MAX_TOKEN_LENGTH = 16 * 1024
MAX_REQUEST_BYTES = 32 * 1024
SECURITY_LOG = logging.getLogger("shared_mailbox_mcp.security")


def security_event(event: str, reason: str) -> None:
    """Only fixed event/reason codes are logged; never headers or token contents."""
    SECURITY_LOG.warning(json.dumps({"event": event, "reason": reason}, separators=(",", ":")))


def _guid(value: Any, name: str) -> str:
    try:
        parsed = UUID(value) if isinstance(value, str) else None
    except (ValueError, AttributeError):
        parsed = None
    if parsed is None or parsed.int == 0:
        raise MailboxError(f"{name} must be a nonzero UUID.")
    return str(parsed)


@dataclass(frozen=True)
class HTTPAuthConfig:
    tenant_id: str
    audience: str
    allowed_client_ids: frozenset[str]
    public_url: str
    bind_host: str = "127.0.0.1"
    port: int = 8000
    request_limit: int = 120
    concurrent_requests: int = 8
    body_timeout_seconds: float = 10.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "tenant_id", _guid(self.tenant_id, "MAILBOX_MCP_AUTH_TENANT_ID"))
        object.__setattr__(self, "audience", _guid(self.audience, "MAILBOX_MCP_AUTH_AUDIENCE"))
        if not self.allowed_client_ids or len(self.allowed_client_ids) > 32:
            raise MailboxError("Configure between one and 32 authorised OAuth client IDs.")
        object.__setattr__(self, "allowed_client_ids", frozenset(
            _guid(item, "MAILBOX_MCP_AUTH_CLIENT_IDS") for item in self.allowed_client_ids
        ))
        try:
            url = urlsplit(self.public_url)
            valid_port = url.port
        except (ValueError, TypeError):
            raise MailboxError("MAILBOX_MCP_PUBLIC_URL must be the HTTPS /mcp URL.") from None
        if (url.scheme != "https" or not url.hostname or url.username is not None
                or url.password is not None or url.path != "/mcp" or url.query or url.fragment
                or any(c.isspace() for c in self.public_url) or "\\" in self.public_url
                or (valid_port is not None and not 1 <= valid_port <= 65535)):
            raise MailboxError("MAILBOX_MCP_PUBLIC_URL must be the HTTPS /mcp URL, without credentials or query parameters.")
        # Use the same URL normalisation as AuthSettings. In particular, the
        # resource string must match after default ports/hostname case normalise.
        object.__setattr__(self, "public_url", str(AnyHttpUrl(self.public_url)))
        if self.bind_host not in {"127.0.0.1", "::1"}:
            raise MailboxError("The HTTP worker must bind to loopback behind a local HTTPS reverse proxy.")
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise MailboxError("MAILBOX_MCP_PORT must be between 1024 and 65535.")
        if not 1 <= self.request_limit <= 1000 or not 1 <= self.concurrent_requests <= 32:
            raise MailboxError("HTTP request limits are outside the permitted range.")
        if not 0 < self.body_timeout_seconds <= 30:
            raise MailboxError("HTTP body timeout must be positive and no greater than 30 seconds.")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "HTTPAuthConfig":
        env = os.environ if env is None else env
        try:
            port = int(env.get("MAILBOX_MCP_PORT", "8000"))
        except ValueError:
            raise MailboxError("MAILBOX_MCP_PORT must be an integer.") from None
        return cls(
            tenant_id=env.get("MAILBOX_MCP_AUTH_TENANT_ID", ""),
            audience=env.get("MAILBOX_MCP_AUTH_AUDIENCE", ""),
            allowed_client_ids=frozenset(x.strip() for x in env.get("MAILBOX_MCP_AUTH_CLIENT_IDS", "").split(",") if x.strip()),
            public_url=env.get("MAILBOX_MCP_PUBLIC_URL", ""),
            bind_host=env.get("MAILBOX_MCP_BIND_HOST", "127.0.0.1"),
            port=port,
        )

    @property
    def issuer(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/v2.0"

    @property
    def jwks_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/discovery/v2.0/keys"

    @property
    def resource_scope(self) -> str:
        # Entra's OAuth request needs the full API scope; its issued `scp`
        # claim contains only the permission name validated below.
        return f"api://{self.audience}/{REQUIRED_SCOPE}"

    @property
    def public_origin(self) -> str:
        url = urlsplit(self.public_url)
        return f"https://{url.netloc.lower()}"

    @property
    def allowed_hosts(self) -> frozenset[str]:
        return frozenset({urlsplit(self.public_url).netloc.lower(), f"127.0.0.1:{self.port}", f"[::1]:{self.port}"})


class EntraTokenVerifier:
    """Accept only delegated v2 access tokens for this tenant/API/client set."""

    def __init__(self, config: HTTPAuthConfig) -> None:
        self.config = config
        self._jwks = jwt.PyJWKClient(config.jwks_url, cache_jwk_set=True, lifespan=300, timeout=5)

    def _verify(self, token: str) -> AccessToken | None:
        try:
            if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
                raise ValueError("invalid token length")
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str) or not 1 <= len(header["kid"]) <= 128:
                raise ValueError("unsupported token header")
            key = self._jwks.get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token, key, algorithms=["RS256"], audience=self.config.audience,
                issuer=self.config.issuer, leeway=30,
                options={"strict_aud": True, "require": [
                    "exp", "nbf", "iat", "iss", "aud", "tid", "oid", "azp", "ver", "scp", "roles",
                ]},
            )
            if (claims.get("ver") != "2.0" or claims.get("idtyp") == "app"
                    or _guid(claims["tid"], "tid") != self.config.tenant_id):
                raise ValueError("wrong token type or tenant")
            actor = _guid(claims["oid"], "oid")
            client = _guid(claims["azp"], "azp")
            if client not in self.config.allowed_client_ids:
                raise ValueError("unauthorised OAuth client")
            if any(type(claims[name]) is not int for name in ("exp", "nbf", "iat")):
                raise ValueError("invalid token timestamps")
            if claims["exp"] <= max(claims["iat"], claims["nbf"]):
                raise ValueError("invalid token validity interval")
            scopes = claims["scp"].split() if isinstance(claims["scp"], str) else []
            if REQUIRED_SCOPE not in scopes:
                raise ValueError("missing delegated permission")
            supplied_roles = claims["roles"]
            if (not isinstance(supplied_roles, list) or len(supplied_roles) > 32
                    or any(not isinstance(role, str) for role in supplied_roles)):
                raise ValueError("invalid roles")
            roles = sorted(set(supplied_roles) & KNOWN_ROLES)
            if not roles:
                raise ValueError("no authorised application role")
            # Keep only identity/role claims needed by the service. Names, email
            # addresses and arbitrary claims do not enter the authorisation path.
            safe_claims = {"tid": self.config.tenant_id, "oid": actor, "azp": client, "roles": roles}
            return AccessToken(token=token, client_id=client, scopes=sorted(set(scopes) | {self.config.resource_scope}),
                               expires_at=claims["exp"], resource=self.config.public_url,
                               subject=actor, claims=safe_claims)
        except Exception:
            # JWKS/network/library failures fail closed; their errors can contain
            # raw tokens or claims and must not become application logs.
            security_event("authentication_denied", "invalid_access_token")
            return None

    async def verify_token(self, token: str) -> AccessToken | None:
        return await asyncio.to_thread(self._verify, token)


def principal_from_access_token(token: AccessToken | None) -> "Principal":
    from .identity import Principal

    if token is None or not isinstance(token.claims, dict) or REQUIRED_SCOPE not in token.scopes:
        raise MailboxError("An authenticated MCP access token is required.")
    claims = token.claims
    try:
        tenant = _guid(claims["tid"], "tid")
        actor = _guid(claims["oid"], "oid")
        client = _guid(claims["azp"], "azp")
        roles = claims["roles"]
        if not isinstance(roles, list) or any(role not in KNOWN_ROLES for role in roles) or not roles:
            raise ValueError("invalid roles")
        return Principal(tenant_id=tenant, object_id=actor, client_id=client, roles=frozenset(roles))
    except (KeyError, ValueError, TypeError, MailboxError):
        raise MailboxError("An authenticated MCP access token is required.") from None


class HTTPBoundaryMiddleware:
    """Apply transport limits before authentication or custom route execution.

    The limits are intentionally per worker. The reference service runs one
    worker behind a local TLS proxy; horizontally scaled deployments need a
    shared ingress limiter. X-Forwarded-* headers do not select rate-limit keys.
    """

    def __init__(self, app: ASGIApp, config: HTTPAuthConfig) -> None:
        self.app = app
        self.config = config
        self._active = 0
        self._requests: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def _rate_allowed(self, peer: str, now: float) -> bool:
        while self._requests:
            first, (started, _) = next(iter(self._requests.items()))
            if now - started < 60:
                break
            self._requests.pop(first)
        if peer in self._requests:
            started, count = self._requests[peer]
            if count >= self.config.request_limit:
                return False
            self._requests[peer] = (started, count + 1)
        elif len(self._requests) >= 1024:
            return False
        else:
            self._requests[peer] = (now, 1)
        return True

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def safe_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                if message.get("status") in {401, 403}:
                    security_event("http_authorisation_denied", "authentication_or_policy")
                headers = [(k, v) for k, v in message.get("headers", []) if k.lower() not in {b"cache-control", b"x-content-type-options"}]
                message = {**message, "headers": headers + [(b"cache-control", b"no-store"), (b"x-content-type-options", b"nosniff")]}
            await send(message)

        async def reject(status: int, code: str) -> None:
            security_event("http_request_denied", code)
            response = JSONResponse({"error": code}, status_code=status,
                                    headers={"Retry-After": "1"} if status == 429 else None)
            await response(scope, receive, safe_send)

        fields: dict[bytes, list[bytes]] = {}
        for name, value in scope.get("headers", []):
            fields.setdefault(name.lower(), []).append(value)
        hosts = fields.get(b"host", [])
        if len(hosts) != 1 or hosts[0].decode("latin-1").lower() not in self.config.allowed_hosts:
            await reject(421, "untrusted_host")
            return
        origins = fields.get(b"origin", [])
        if len(origins) > 1 or (origins and origins[0].decode("latin-1").lower() != self.config.public_origin):
            await reject(403, "untrusted_origin")
            return
        if len(fields.get(b"authorization", [])) > 1:
            await reject(400, "ambiguous_authorization")
            return
        lengths = fields.get(b"content-length", [])
        if len(lengths) > 1:
            await reject(400, "invalid_content_length")
            return
        if lengths:
            try:
                content_length = int(lengths[0]) if lengths[0].isdigit() and len(lengths[0]) <= 12 else -1
            except ValueError:
                content_length = -1
            if content_length < 0:
                await reject(400, "invalid_content_length")
                return
            if content_length > MAX_REQUEST_BYTES:
                await reject(413, "request_too_large")
                return
        peer = str((scope.get("client") or ("unknown", 0))[0])
        if not self._rate_allowed(peer, time.monotonic()) or self._active >= self.config.concurrent_requests:
            await reject(429, "request_limit")
            return
        # No await separates this check/increment; the single ASGI event loop
        # owns the counter. It is released even when downstream processing fails.
        self._active += 1
        try:
            chunks: list[bytes] = []
            total = 0
            try:
                async with asyncio.timeout(self.config.body_timeout_seconds):
                    while True:
                        message = await receive()
                        if message["type"] == "http.disconnect":
                            return
                        if message["type"] != "http.request":
                            await reject(400, "invalid_request_body")
                            return
                        chunk = message.get("body", b"")
                        total += len(chunk)
                        if total > MAX_REQUEST_BYTES:
                            await reject(413, "request_too_large")
                            return
                        chunks.append(chunk)
                        if not message.get("more_body", False):
                            break
            except TimeoutError:
                await reject(408, "request_body_timeout")
                return
            body = b"".join(chunks)
            delivered = False

            async def replay_receive() -> dict[str, Any]:
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            await self.app(scope, replay_receive, safe_send)
        finally:
            self._active -= 1
