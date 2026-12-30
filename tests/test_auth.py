"""Functional token-validation tests using ephemeral keys and no network calls."""

from __future__ import annotations

from dataclasses import replace
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

from shared_mailbox_mcp.auth import EntraTokenVerifier, HTTPAuthConfig, MAX_TOKEN_LENGTH
from shared_mailbox_mcp.core import MailboxError


TENANT = "11111111-1111-4111-8111-111111111111"
AUDIENCE = "22222222-2222-4222-8222-222222222222"
CLIENT = "33333333-3333-4333-8333-333333333333"
ACTOR = "44444444-4444-4444-8444-444444444444"
OTHER = "55555555-5555-4555-8555-555555555555"


def auth_config(**changes):
    return replace(HTTPAuthConfig(TENANT, AUDIENCE, frozenset({CLIENT}), "https://mcp.example.test/mcp"), **changes)


class TokenValidationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        # Library-generated, process-only test material. Nothing is saved or
        # suitable for an actual tenant; this verifies integration behaviour.
        cls.signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    def setUp(self):
        self.config = auth_config()
        self.verifier = EntraTokenVerifier(self.config)
        self.key_lookup = Mock(return_value=SimpleNamespace(key=self.signing_key.public_key()))
        self.verifier._jwks = SimpleNamespace(get_signing_key_from_jwt=self.key_lookup)

    def claims(self, **changes):
        now = int(time.time())
        return {
            "iss": self.config.issuer, "aud": AUDIENCE, "tid": TENANT,
            "oid": ACTOR, "azp": CLIENT, "ver": "2.0", "iat": now - 1,
            "nbf": now - 1, "exp": now + 300, "scp": "Mailbox.Access",
            "roles": ["M365.Read", "M365.Request", "M365.Apply"],
            **changes,
        }

    def token(self, claims=None, key=None, **headers):
        return jwt.encode(claims if claims is not None else self.claims(),
                          key or self.signing_key, algorithm="RS256",
                          headers={"kid": "test-signing-key", **headers})

    async def test_valid_delegated_token_keeps_only_authorisation_claims(self):
        token = self.token(self.claims(name="Private User", email="private@example.test"))
        result = await self.verifier.verify_token(token)
        self.assertIsNotNone(result)
        self.assertEqual(result.client_id, CLIENT)
        self.assertEqual(result.subject, ACTOR)
        self.assertEqual(result.resource, self.config.public_url)
        self.assertIn(self.config.resource_scope, result.scopes)
        self.assertEqual(set(result.claims), {"tid", "oid", "azp", "roles"})
        self.assertNotIn("Private User", str(result.claims))

    async def test_wrong_resource_tenant_issuer_or_client_is_denied(self):
        cases = [{"aud": OTHER}, {"aud": [AUDIENCE]}, {"tid": OTHER},
                 {"iss": "https://untrusted.example.test/tenant"}, {"azp": OTHER}]
        for changes in cases:
            with self.subTest(changes=changes):
                self.assertIsNone(await self.verifier.verify_token(self.token(self.claims(**changes))))

    async def test_expired_and_not_yet_valid_tokens_are_denied(self):
        now = int(time.time())
        for changes in [{"exp": now - 120}, {"nbf": now + 120}, {"iat": now + 120},
                        {"exp": str(now + 300)}, {"nbf": True}]:
            with self.subTest(changes=changes):
                self.assertIsNone(await self.verifier.verify_token(self.token(self.claims(**changes))))

    async def test_id_tokens_app_tokens_and_missing_permission_are_denied(self):
        cases = [self.claims(idtyp="app"), self.claims(ver="1.0"),
                 self.claims(scp="User.Read"), self.claims(scp=["Mailbox.Access"]),
                 self.claims(roles=[]), self.claims(roles="M365.Apply"),
                 self.claims(roles=["Unrelated.Role"]), self.claims(oid="not-an-object-id")]
        id_token = self.claims(nonce="test-login-nonce")
        id_token.pop("scp")
        cases.append(id_token)
        for claims in cases:
            with self.subTest(claims=claims):
                self.assertIsNone(await self.verifier.verify_token(self.token(claims)))

    async def test_required_claims_cannot_be_omitted(self):
        for claim in ("exp", "nbf", "iat", "iss", "aud", "tid", "oid", "azp", "ver", "scp", "roles"):
            claims = self.claims()
            claims.pop(claim)
            with self.subTest(claim=claim):
                self.assertIsNone(await self.verifier.verify_token(self.token(claims)))

    async def test_untrusted_signature_is_denied(self):
        self.assertIsNone(await self.verifier.verify_token(self.token(key=self.other_key)))

    async def test_unsupported_algorithm_and_oversized_tokens_do_not_fetch_keys(self):
        wrong_algorithm = jwt.encode(self.claims(), "synthetic-test-only-signing-value", algorithm="HS256",
                                     headers={"kid": "test"})
        for token in (wrong_algorithm, "not-a-token", "x" * (MAX_TOKEN_LENGTH + 1)):
            with self.subTest(length=len(token)):
                self.assertIsNone(await self.verifier.verify_token(token))
        self.key_lookup.assert_not_called()

    async def test_jwks_failure_is_closed_and_does_not_log_token_or_error(self):
        token = self.token()
        self.key_lookup.side_effect = RuntimeError("private-network-error with token " + token)
        with self.assertLogs("shared_mailbox_mcp.security", level="WARNING") as logs:
            self.assertIsNone(await self.verifier.verify_token(token))
        self.assertNotIn(token, str(logs.output))
        self.assertNotIn("private-network-error", str(logs.output))

    def test_fixed_tenant_jwks_url_and_secure_configuration(self):
        self.assertEqual(self.config.jwks_url,
                         f"https://login.microsoftonline.com/{TENANT}/discovery/v2.0/keys")
        self.assertEqual(auth_config(public_url="https://MCP.EXAMPLE.TEST:443/mcp").public_url,
                         self.config.public_url)
        for changes in [
            {"tenant_id": "common"}, {"audience": "https://graph.microsoft.com"},
            {"allowed_client_ids": frozenset()}, {"public_url": "http://mcp.example.test/mcp"},
            {"public_url": "https://user:password@mcp.example.test/mcp"},
            {"public_url": "https://mcp.example.test/mcp?token=sensitive"},
            {"public_url": "https://mcp.example.test/other"}, {"bind_host": "0.0.0.0"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(MailboxError):
                auth_config(**changes)


if __name__ == "__main__":
    unittest.main()
