"""Exercise the delivered server through a real MCP subprocess and stdio client."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def result_data(result) -> dict:
    if result.isError:
        raise AssertionError(f"Unexpected MCP error: {result.content!r}")
    if isinstance(result.structuredContent, dict):
        return result.structuredContent
    for item in result.content:
        if item.type == "text":
            return json.loads(item.text)
    raise AssertionError("The MCP tool did not return structured or JSON data.")


class MCPProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_backend_errors_are_not_exposed(self):
        from mcp.server.fastmcp.exceptions import ToolError
        from shared_mailbox_mcp.server import create_server

        class BrokenWorkflow:
            def info(self):
                raise RuntimeError("sensitive-upstream-credential=do-not-return")

        server = create_server(BrokenWorkflow())
        with self.assertRaises(ToolError) as raised:
            await server.call_tool("server_status", {})
        self.assertNotIn("sensitive-upstream-credential", str(raised.exception))
        self.assertNotIn("do-not-return", str(raised.exception))
        self.assertIn("failed unexpectedly", str(raised.exception))

    async def test_discovery_validation_approval_and_apply_over_stdio(self):
        # Neither credentials nor a user's real state directory are inherited.
        base_env = {
            name: os.environ[name]
            for name in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE")
            if name in os.environ
        }
        with tempfile.TemporaryDirectory(prefix="mailbox-mcp-protocol-") as state_dir:
            env = {
                **base_env,
                "PYTHONPATH": str(PROJECT_ROOT / "src"),
                "MAILBOX_MCP_MODE": "demo",
                "MAILBOX_MCP_STATE_DIR": state_dir,
            }
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["-m", "shared_mailbox_mcp", "serve"],
                cwd=str(PROJECT_ROOT),
                env=env,
            )
            async with asyncio.timeout(40):
                async with stdio_client(parameters) as (reader, writer):
                    async with ClientSession(
                        reader, writer, read_timeout_seconds=timedelta(seconds=15)
                    ) as session:
                        await session.initialize()
                        tools = {item.name: item for item in (await session.list_tools()).tools}
                        self.assertEqual(
                            set(tools),
                            {
                                "server_status",
                                "inspect_shared_mailbox_access",
                                "plan_shared_mailbox_access",
                                "get_change_plan",
                                "apply_change_plan",
                                "plan_shared_mailbox_removal",
                                "review_shared_mailbox_access",
                            },
                        )
                        self.assertTrue(tools["inspect_shared_mailbox_access"].annotations.readOnlyHint)
                        self.assertFalse(tools["apply_change_plan"].annotations.readOnlyHint)
                        self.assertTrue(tools["apply_change_plan"].annotations.destructiveHint)
                        schema = tools["plan_shared_mailbox_access"].inputSchema
                        self.assertEqual(
                            set(schema["properties"]["permissions"]["items"]["enum"]),
                            {"FullAccess", "SendAs"},
                        )

                        info = result_data(await session.call_tool("server_status", {}))
                        self.assertEqual(info["mode"], "demo")
                        identities = {"mailbox": "finance@example.com", "user": "jane@example.com"}
                        before = result_data(
                            await session.call_tool("inspect_shared_mailbox_access", identities)
                        )
                        self.assertEqual(before["mode"], "demo")
                        self.assertFalse(before["access"]["full_access"])
                        self.assertFalse(before["access"]["send_as"])

                        invalid = await session.call_tool(
                            "plan_shared_mailbox_access",
                            {**identities, "permissions": ["SendOnBehalf"], "reason": "IT-DEMO"},
                        )
                        self.assertTrue(invalid.isError)

                        plan = result_data(
                            await session.call_tool(
                                "plan_shared_mailbox_access",
                                {
                                    **identities,
                                    "permissions": ["FullAccess", "SendAs"],
                                    "reason": "IT-DEMO: access requested by the mailbox owner",
                                },
                            )
                        )
                        self.assertEqual(plan["mode"], "demo")
                        self.assertEqual(set(plan["to_add"]), {"FullAccess", "SendAs"})
                        self.assertEqual(plan["status"], "pending")
                        plan_args = {"plan_id": plan["plan_id"]}

                        denied = await session.call_tool("apply_change_plan", plan_args)
                        self.assertTrue(denied.isError)
                        after_denial = result_data(
                            await session.call_tool("inspect_shared_mailbox_access", identities)
                        )
                        self.assertFalse(after_denial["access"]["full_access"])
                        self.assertFalse(after_denial["access"]["send_as"])

                        # Simulate a distinct local approver. This method is not an MCP tool.
                        from shared_mailbox_mcp.service import MailboxService

                        with patch.dict(os.environ, env, clear=True):
                            workflow = MailboxService.from_env()
                            workflow.approve_plan(plan["plan_id"], actor="protocol-test-approver")

                        applied = result_data(await session.call_tool("apply_change_plan", plan_args))
                        self.assertEqual(applied["mode"], "demo")
                        self.assertEqual(applied["status"], "applied")
                        after = result_data(
                            await session.call_tool("inspect_shared_mailbox_access", identities)
                        )
                        self.assertTrue(after["access"]["full_access"])
                        self.assertTrue(after["access"]["send_as"])

                        saved = result_data(await session.call_tool("get_change_plan", plan_args))
                        self.assertEqual(saved["status"], "applied")
                        report = result_data(await session.call_tool("review_shared_mailbox_access", {
                            "mailboxes": ["finance@example.com"]}))
                        self.assertTrue(report["complete"])
                        self.assertTrue(any(row["trustee"] == "jane@example.com" for row in report["mailboxes"][0]["entries"]))
                        removal = result_data(await session.call_tool("plan_shared_mailbox_removal", {
                            **identities, "permissions": ["FullAccess"], "reason": "Synthetic role change"}))
                        self.assertEqual(removal["to_remove"], ["FullAccess"])
                        removal_args = {"plan_id": removal["plan_id"]}
                        self.assertTrue((await session.call_tool("apply_change_plan", removal_args)).isError)
                        workflow.approve_plan(removal["plan_id"], actor="protocol-test-approver")
                        removed = result_data(await session.call_tool("apply_change_plan", removal_args))
                        self.assertEqual(removed["status"], "applied")
                        self.assertFalse(removed["result"]["access"]["full_access"])
                        self.assertTrue(removed["result"]["access"]["send_as"])



if __name__ == "__main__":
    unittest.main()

