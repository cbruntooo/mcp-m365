"""Exercise protected MCP/custom routes and ingress limits without a live tenant."""

from __future__ import annotations

import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp.server.auth.provider import AccessToken
from mcp.types import LATEST_PROTOCOL_VERSION
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from shared_mailbox_mcp.auth import HTTPAuthConfig, HTTPBoundaryMiddleware, MAX_REQUEST_BYTES
from shared_mailbox_mcp.core import MailboxError
from shared_mailbox_mcp.server import create_server


TENANT = "11111111-1111-4111-8111-111111111111"
AUDIENCE = "22222222-2222-4222-8222-222222222222"
CLIENT = "33333333-3333-4333-8333-333333333333"
REQUESTER = "44444444-4444-4444-8444-444444444444"
APPROVER = "55555555-5555-4555-8555-555555555555"
PLAN_ID = "a" * 32
PLAN_DIGEST = "b" * 64


def config(**changes):
    return replace(HTTPAuthConfig(TENANT, AUDIENCE, frozenset({CLIENT}), "https://mcp.example.test/mcp"), **changes)


class FixedVerifier:
    def __init__(self):
        self.calls = []

    async def verify_token(self, token):
        self.calls.append(token)
        if token not in {"requester", "approver"}:
            return None
        actor = REQUESTER if token == "requester" else APPROVER
        roles = ["M365.Read", "M365.Request", "M365.Apply"] if token == "requester" else ["M365.Approve"]
        return AccessToken(token=token, client_id=CLIENT, scopes=["Mailbox.Access", config().resource_scope],
                           expires_at=int(time.time()) + 300, subject=actor,
                           resource=config().public_url,
                           claims={"tid": TENANT, "oid": actor, "azp": CLIENT, "roles": roles})


class RecordedWorkflow:
    def __init__(self, mode="exchange"):
        self.settings = SimpleNamespace(mode=mode)
        self.calls = []

    def info(self, *, principal):
        self.calls.append(("info", principal))
        return {"mode": "exchange", "actor": principal.object_id}

    def get_plan(self, plan_id, *, principal):
        self.calls.append(("get_plan", principal, plan_id))
        return {"plan_id": plan_id, "plan_digest": PLAN_DIGEST, "approval_mode": "review", "status": "pending"}

    def approve_plan(self, plan_id, *, principal, reviewed_digest):
        self.calls.append(("approve_plan", principal, plan_id, reviewed_digest))
        if reviewed_digest != PLAN_DIGEST:
            raise MailboxError("The reviewed plan no longer matches.")
        return {"plan_id": plan_id, "status": "approved", "approved_by": principal.object_id}

    def reconcile_plan(self, plan_id, *, principal, reviewed_digest, reason):
        self.calls.append(("reconcile_plan", principal, plan_id, reviewed_digest, reason))
        return {"plan_id": plan_id, "status": "reconciled"}


class HTTPRouteTests(unittest.TestCase):
    def setUp(self):
        self.workflow = RecordedWorkflow()
        self.verifier = FixedVerifier()
        self.server = create_server(self.workflow, hosted=True, auth_config=config(), token_verifier=self.verifier)
        self.client = self.enterContext(TestClient(self.server.streamable_http_app(), base_url="https://mcp.example.test"))

    def test_mcp_requires_access_token_and_publishes_resource_metadata(self):
        with self.assertLogs("shared_mailbox_mcp.security", level="WARNING") as logs:
            response = self.client.post("/mcp", json={})
        self.assertEqual(response.status_code, 401)
        self.assertIn("http_authorisation_denied", str(logs.output))
        self.assertIn("resource_metadata", response.headers["www-authenticate"])
        self.assertEqual(self.workflow.calls, [])
        metadata = self.client.get("/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(metadata.status_code, 200)
        self.assertEqual(metadata.json()["resource"], "https://mcp.example.test/mcp")
        self.assertEqual(metadata.json()["authorization_servers"], [config().issuer])
        self.assertEqual(metadata.json()["scopes_supported"], [config().resource_scope])

    def test_custom_approval_routes_require_identity_and_approver_role(self):
        for method in ("GET", "POST"):
            for token, expected in ((None, 401), ("invalid", 401), ("requester", 403)):
                with self.subTest(method=method, token=token):
                    headers = {"Authorization": "Bearer " + token} if token else {}
                    response = self.client.request(method, f"/approvals/{PLAN_ID}",
                                                   json={"plan_digest": PLAN_DIGEST}, headers=headers)
                    self.assertEqual(response.status_code, expected)
        self.assertEqual(self.workflow.calls, [])

    def test_authorised_reviewer_must_submit_exact_reviewed_digest(self):
        headers = {"Authorization": "Bearer approver"}
        review = self.client.get(f"/approvals/{PLAN_ID}", headers=headers)
        self.assertEqual(review.status_code, 200)
        self.assertEqual(review.json()["plan_digest"], PLAN_DIGEST)
        for data, status in (({}, 400), ({"plan_digest": PLAN_DIGEST, "approved_by": "someone"}, 400),
                             ({"plan_digest": "invalid"}, 400), ({"plan_digest": "c" * 64}, 403)):
            with self.subTest(data=data):
                result = self.client.post(f"/approvals/{PLAN_ID}", headers=headers, json=data)
                self.assertEqual(result.status_code, status)
        result = self.client.post(f"/approvals/{PLAN_ID}", headers=headers, json={"plan_digest": PLAN_DIGEST})
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["approved_by"], APPROVER)
        self.assertEqual(result.headers["cache-control"], "no-store")
        principal = self.workflow.calls[-1][1]
        self.assertEqual(principal.tenant_id, TENANT)
        self.assertEqual(principal.client_id, CLIENT)

    def test_authenticated_mcp_call_receives_verified_identity(self):
        headers = {"Authorization": "Bearer requester", "Accept": "application/json, text/event-stream"}
        initialise = self.client.post("/mcp", headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": LATEST_PROTOCOL_VERSION, "capabilities": {},
                       "clientInfo": {"name": "http-security-test", "version": "1"}},
        })
        self.assertEqual(initialise.status_code, 200)
        result = self.client.post("/mcp", headers={**headers, "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION}, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "server_status", "arguments": {}},
        })
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["result"]["structuredContent"]["actor"], REQUESTER)
        self.assertEqual(self.workflow.calls[-1][1].object_id, REQUESTER)

    def test_reconciliation_is_protected_and_requires_exact_fields(self):
        data = {"plan_digest": PLAN_DIGEST, "reason": "Verified current Exchange permissions"}
        for token, status in ((None, 401), ("requester", 403), ("approver", 200)):
            with self.subTest(token=token):
                headers = {"Authorization": "Bearer " + token} if token else {}
                response = self.client.post(f"/reconciliation/{PLAN_ID}", headers=headers, json=data)
                self.assertEqual(response.status_code, status)
        self.assertEqual(len(self.workflow.calls), 1)
        self.assertEqual(self.workflow.calls[0][0], "reconcile_plan")
        for bad in ({"plan_digest": PLAN_DIGEST}, {**data, "reason": ""}, {**data, "reason": "x" * 501}):
            response = self.client.post(f"/reconciliation/{PLAN_ID}", headers={"Authorization": "Bearer approver"}, json=bad)
            self.assertEqual(response.status_code, 400)

    def test_untrusted_host_and_origin_are_rejected_before_token_verification(self):
        for extra, status in (({"Host": "attacker.example.test"}, 421),
                              ({"Origin": "https://attacker.example.test"}, 403),
                              ({"Origin": "null"}, 403)):
            with self.subTest(extra=extra):
                response = self.client.get("/health", headers={"Authorization": "Bearer requester", **extra})
                self.assertEqual(response.status_code, status)
        self.assertEqual(self.verifier.calls, [])

    def test_oversized_approval_body_is_rejected_before_auth_or_service(self):
        response = self.client.post(f"/approvals/{PLAN_ID}", content=b"x" * (MAX_REQUEST_BYTES + 1),
                                    headers={"Authorization": "Bearer approver", "Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.verifier.calls, [])
        self.assertEqual(self.workflow.calls, [])

    def test_unexpected_approval_error_is_sanitised(self):
        with patch.object(self.workflow, "get_plan", side_effect=RuntimeError("credential=private-value")):
            result = self.client.get(f"/approvals/{PLAN_ID}", headers={"Authorization": "Bearer approver"})
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("private-value", result.text)

    def test_demo_cannot_be_exposed_as_an_unauthenticated_http_server(self):
        demo = create_server(RecordedWorkflow(mode="demo"))
        with self.assertRaisesRegex(MailboxError, "authentication"):
            demo.streamable_http_app()
        with self.assertRaisesRegex(MailboxError, "Legacy SSE"):
            demo.sse_app()

    def test_live_stdio_is_rejected_before_loading_live_service(self):
        with patch.dict("os.environ", {"MAILBOX_MCP_MODE": "exchange"}), \
                patch("shared_mailbox_mcp.service.MailboxService.from_env") as load_live:
            with self.assertRaisesRegex(MailboxError, "authenticated HTTP"):
                create_server()
            load_live.assert_not_called()
        with self.assertRaisesRegex(MailboxError, "stdio"):
            create_server(RecordedWorkflow())

    def test_rate_limit_is_enforced_and_health_contains_no_tenant_data(self):
        server = create_server(RecordedWorkflow(), hosted=True, auth_config=config(request_limit=2), token_verifier=FixedVerifier())
        with TestClient(server.streamable_http_app(), base_url="https://mcp.example.test") as client:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            self.assertEqual(client.get("/health").status_code, 200)
            result = client.get("/health")
            self.assertEqual(result.status_code, 429)
            self.assertEqual(result.headers["retry-after"], "1")

    def test_real_service_policy_mode_completes_without_a_review_request(self):
        from shared_mailbox_mcp.config import Settings
        from shared_mailbox_mcp.policy import Policy
        from shared_mailbox_mcp.service import MailboxService
        from shared_mailbox_mcp.store import Store

        class SyntheticExchange:
            def __init__(self):
                self.grants = 0
                self.state = {
                    "mailbox": "finance@example.com", "mailbox_id": AUDIENCE, "mailbox_type": "SharedMailbox",
                    "user": "jane@example.com", "user_id": APPROVER, "user_type": "UserMailbox",
                    "full_access": False, "send_as": False, "denied_permissions": [],
                    "hidden_from_address_lists": False, "source": "exchange",
                }

            def inspect(self, mailbox, user):
                return dict(self.state)

            def grant(self, mailbox, user, permissions, expected):
                self.grants += 1
                if "FullAccess" in permissions:
                    self.state["full_access"] = True
                if "SendAs" in permissions:
                    self.state["send_as"] = True
                return {"added": list(permissions), "already_present": [], "errors": {}, "snapshot": dict(self.state)}

        with tempfile.TemporaryDirectory(prefix="mcp-http-policy-") as directory:
            root = Path(directory)
            policy_path = root / "policy.json"
            policy_path.write_text(json.dumps({"tenant_id": TENANT, "mailboxes": {
                "finance@example.com": {
                    "delegates": {"jane@example.com": ["FullAccess"]}, "requesters": [REQUESTER],
                    "approvers": [APPROVER], "executors": [REQUESTER], "approval_mode": "policy",
                },
            }}))
            os.chmod(policy_path, 0o600)
            settings = Settings("exchange", root / "state", True, frozenset({"finance@example.com"}),
                                frozenset({"example.com"}), organization="example.onmicrosoft.com",
                                app_id=CLIENT, policy=Policy.from_file(policy_path))
            provider = SyntheticExchange()
            service = MailboxService(settings, Store(settings.state_dir), provider)
            server = create_server(service, hosted=True, auth_config=config(), token_verifier=FixedVerifier())
            headers = {"Authorization": "Bearer requester", "Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": LATEST_PROTOCOL_VERSION}
            with TestClient(server.streamable_http_app(), base_url="https://mcp.example.test") as client:
                def call(name, arguments):
                    result = client.post("/mcp", headers=headers, json={"jsonrpc": "2.0", "id": 1,
                        "method": "tools/call", "params": {"name": name, "arguments": arguments}})
                    self.assertEqual(result.status_code, 200)
                    return result.json()["result"]

                arguments = {"mailbox": "finance@example.com", "user": "jane@example.com",
                             "permissions": ["FullAccess"], "reason": "Authorised routine request"}
                for changed in ({"permissions": ["SendAs"]}, {"user": "someone@example.com"}):
                    denied = call("plan_shared_mailbox_access", {**arguments, **changed})
                    self.assertTrue(denied["isError"])
                    self.assertEqual(provider.grants, 0)
                planned = call("plan_shared_mailbox_access", arguments)
                self.assertFalse(planned.get("isError", False))
                plan = planned["structuredContent"]
                self.assertEqual(plan["status"], "approved")
                self.assertEqual(plan["approval_mode"], "policy")
                self.assertEqual(plan["approval_type"], "policy")
                applied = call("apply_change_plan", {"plan_id": plan["plan_id"]})
                self.assertFalse(applied.get("isError", False))
                self.assertEqual(applied["structuredContent"]["status"], "applied")
                self.assertEqual(provider.grants, 1)


class IngressBoundaryTests(unittest.IsolatedAsyncioTestCase):
    def scope(self):
        return {"type": "http", "method": "POST", "path": "/mcp", "headers": [(b"host", b"mcp.example.test")],
                "client": ("127.0.0.1", 1000)}

    @staticmethod
    def receive_messages(messages):
        iterator = iter(messages)

        async def receive():
            return next(iterator, {"type": "http.disconnect"})
        return receive

    async def test_chunked_overflow_is_stopped_before_downstream_execution(self):
        reached = []
        sent = []

        async def downstream(scope, receive, send):
            reached.append(True)

        async def send(message):
            sent.append(message)

        boundary = HTTPBoundaryMiddleware(downstream, config())
        receive = self.receive_messages([
            {"type": "http.request", "body": b"x" * 20000, "more_body": True},
            {"type": "http.request", "body": b"x" * 20000, "more_body": False},
        ])
        await boundary(self.scope(), receive, send)
        self.assertEqual(sent[0]["status"], 413)
        self.assertEqual(reached, [])
        self.assertEqual(boundary._active, 0)

    async def test_parallel_requests_are_bounded_and_capacity_is_released(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def downstream(scope, receive, send):
            entered.set()
            await release.wait()
            await JSONResponse({"ok": True})(scope, receive, send)

        boundary = HTTPBoundaryMiddleware(downstream, config(concurrent_requests=1))
        first_sent, second_sent = [], []

        async def send_first(message):
            first_sent.append(message)

        async def send_second(message):
            second_sent.append(message)

        body = [{"type": "http.request", "body": b"", "more_body": False}]
        task = asyncio.create_task(boundary(self.scope(), self.receive_messages(body), send_first))
        await entered.wait()
        await boundary(self.scope(), self.receive_messages(body), send_second)
        self.assertEqual(second_sent[0]["status"], 429)
        release.set()
        await task
        self.assertEqual(first_sent[0]["status"], 200)
        self.assertEqual(boundary._active, 0)

    async def test_slow_request_body_times_out(self):
        sent = []

        async def never_ready():
            await asyncio.Event().wait()

        async def send(message):
            sent.append(message)

        async def downstream(scope, receive, send):
            self.fail("A stalled body must not reach the application")

        boundary = HTTPBoundaryMiddleware(downstream, config(body_timeout_seconds=0.01))
        await boundary(self.scope(), never_ready, send)
        self.assertEqual(sent[0]["status"], 408)


if __name__ == "__main__":
    unittest.main()
