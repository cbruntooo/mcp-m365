"""Command-line entry points. Only `serve` speaks the MCP stdio protocol."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import tempfile
from pathlib import Path

from .config import Settings
from .core import MailboxError
from .demo import DemoProvider
from .service import MailboxService
from .store import Store


def show(value: dict | list) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def run_demo() -> None:
    """An isolated walkthrough; explicitly ignores all live Exchange environment."""
    with tempfile.TemporaryDirectory(prefix="shared-mailbox-demo-") as directory:
        settings = Settings.from_env({"MAILBOX_MCP_MODE": "demo", "MAILBOX_MCP_STATE_DIR": directory})
        store = Store(Path(directory))
        service = MailboxService(settings, store, DemoProvider(store))
        before = service.inspect_access("finance@example.com", "jane@example.com")
        plan = service.plan_access("finance@example.com", "jane@example.com", ["FullAccess", "SendAs"],
                                   "Synthetic onboarding example")
        try:
            service.apply_plan(plan["plan_id"])
            raise AssertionError("Unapproved plan unexpectedly applied")
        except MailboxError:
            approval_blocked = True
        service.approve_plan(plan["plan_id"], actor="simulated-demo-reviewer")
        applied = service.apply_plan(plan["plan_id"])
        repeat = service.plan_access("finance@example.com", "jane@example.com", ["FullAccess", "SendAs"],
                                     "Repeated synthetic request")
        show({"mode": "demo", "synthetic_data": True, "microsoft_contacted": False,
              "before": before["access"], "proposed_changes": plan["to_add"],
              "unapproved_apply_blocked": approval_blocked,
              "approval": "Simulated locally for this isolated demonstration only.",
              "apply_status": applied["status"], "after": applied.get("result", {}).get("access"),
              "repeat_request_status": repeat["status"],
              "note": "Temporary demo state is discarded. The MCP server uses persistent, separately stored state."})


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Shared Mailbox MCP: demo, inspect, plan, approve and serve.")
    subs = result.add_subparsers(dest="command", required=True)
    subs.add_parser("serve", help="Run the local synthetic-demo stdio MCP server.")
    subs.add_parser("serve-http", help="Run the authenticated service behind a local HTTPS reverse proxy.")
    for name in ("approve-remote", "reconcile-remote"):
        remote = subs.add_parser(name, help="Optional review/recovery through the authenticated service.")
        remote.add_argument("plan_id")
        remote.add_argument("--server", required=True, help="Public HTTPS MCP URL ending /mcp.")
        remote.add_argument("--tenant", required=True, help="Entra tenant UUID.")
        remote.add_argument("--client-id", required=True, help="Registered public approval-client UUID.")
        remote.add_argument("--audience", required=True, help="MCP API application UUID.")
        if name == "reconcile-remote":
            remote.add_argument("--reason", required=True)

    subs.add_parser("demo", help="Run an isolated synthetic walkthrough, with no Microsoft connection.")
    subs.add_parser("status", help="Show the configured mode and supported operations.")
    inspect = subs.add_parser("inspect", help="Read direct mailbox permissions.")
    inspect.add_argument("mailbox")
    inspect.add_argument("user")
    plan = subs.add_parser("plan", help="Create a plan; this does not grant live permissions.")
    plan.add_argument("mailbox")
    plan.add_argument("user")
    plan.add_argument("--permissions", nargs="+", required=True, choices=["FullAccess", "SendAs"])
    plan.add_argument("--reason", required=True)
    for name, help_text in [("show", "Show a stored plan."), ("approve", "Review and approve one exact plan locally."),
                            ("apply", "Apply an already approved, unexpired plan.")]:
        item = subs.add_parser(name, help=help_text)
        item.add_argument("plan_id")
    subs.add_parser("audit", help="Show the latest 20 local audit events.")
    return result


def remote_review(args) -> None:
    """Optional human review; normal policy-authorised MCP calls need no CLI approval."""
    from urllib.parse import urlsplit
    import httpx
    import msal
    from .identity import object_id
    from .core import checked_plan_id

    plan_id = checked_plan_id(args.plan_id)
    try:
        target = urlsplit(args.server)
        if (target.scheme != "https" or not target.hostname or target.username or target.password
                or target.path != "/mcp" or target.query or target.fragment):
            raise ValueError("Invalid service URL")
        tenant, client_id, audience = (object_id(value) for value in (args.tenant, args.client_id, args.audience))
    except (ValueError, TypeError):
        raise MailboxError("Use an HTTPS MCP URL ending /mcp and valid Entra application/tenant IDs.") from None
    application = msal.PublicClientApplication(client_id=client_id, authority=f"https://login.microsoftonline.com/{tenant}")
    result = application.acquire_token_interactive(scopes=[f"api://{audience}/Mailbox.Access"], prompt="select_account")
    token = result.get("access_token") if isinstance(result, dict) else None
    if not isinstance(token, str):
        raise MailboxError("Microsoft sign-in did not return an access token for this review client.")
    base = f"https://{target.netloc}"
    with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=30, follow_redirects=False, trust_env=False) as client:
        response = client.get(f"{base}/approvals/{plan_id}")
        if response.status_code != 200 or len(response.content) > 262144:
            raise MailboxError("The authenticated service refused access to this review plan.")
        plan = response.json()
        show(plan)
        digest = plan.get("plan_digest") if isinstance(plan, dict) else None
        if not isinstance(digest, str) or len(digest) != 64:
            raise MailboxError("The service did not return a valid review digest.")
        if args.command == "reconcile-remote":
            if not args.reason.strip() or len(args.reason) > 500:
                raise MailboxError("Supply a reconciliation explanation between 1 and 500 characters.")
            question = "Have you checked actual Exchange state and want to release this unresolved plan? Type yes: "
            endpoint = f"{base}/reconciliation/{plan_id}"
            body = {"plan_digest": digest, "reason": args.reason}
        else:
            question = "Approve these exact permissions for this exact delegate and mailbox? Type yes: "
            endpoint = f"{base}/approvals/{plan_id}"
            body = {"plan_digest": digest}
        if input(question).strip().lower() != "yes":
            print("No review decision submitted.")
            return
        response = client.post(endpoint, json=body)
        if response.status_code != 200 or len(response.content) > 262144:
            raise MailboxError("The service rejected this decision. Check the role, plan state and exact reviewed content.")
        show(response.json())


def main() -> None:
    args = parser().parse_args()
    try:
        if args.command == "serve-http":
            from .server import run_http
            run_http()
            return
        if args.command in {"approve-remote", "reconcile-remote"}:
            remote_review(args)
            return
        if args.command == "serve":
            from .server import run
            run()
            return
        if args.command == "demo":
            run_demo()
            return
        if os.environ.get("MAILBOX_MCP_MODE", "demo").lower() != "demo":
            raise MailboxError("Live commands run through the authenticated service. Connect your MCP client to its HTTPS endpoint; local CLI approval cannot authorise live changes.")
        service = MailboxService.from_env()
        if args.command == "status":
            show(service.info())
        elif args.command == "inspect":
            show(service.inspect_access(args.mailbox, args.user))
        elif args.command == "plan":
            show(service.plan_access(args.mailbox, args.user, args.permissions, args.reason))
        elif args.command == "show":
            show(service.get_plan(args.plan_id))
        elif args.command == "approve":
            plan = service.get_plan(args.plan_id)
            show(plan)
            if plan["status"] == "no_change":
                print("No permission change is needed.")
                return
            if plan["status"] != "pending":
                raise MailboxError("Only a pending, unexpired plan can be approved.")
            answer = input("Approve this exact plan? Type yes to approve: ")
            if answer.strip().lower() != "yes":
                print("Plan left unapproved.")
                return
            show(service.approve_plan(args.plan_id, actor=getpass.getuser()))
        elif args.command == "apply":
            show(service.apply_plan(args.plan_id))
        elif args.command == "audit":
            show(service.store.audit_events())
    except MailboxError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(2) from None
    except (KeyboardInterrupt, EOFError):
        print("Cancelled. No new approval was recorded.", file=sys.stderr)
        raise SystemExit(130) from None
    except Exception:
        print("Error: the operation could not be completed. Check local configuration and inspect any in-flight plan before retrying.", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
