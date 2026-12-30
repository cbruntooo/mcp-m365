"""Command-line entry points. Only `serve` speaks the MCP stdio protocol."""

from __future__ import annotations

import argparse
import getpass
import json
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
    subs.add_parser("serve", help="Run the local stdio MCP server (the AI client starts this).")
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
    plan.add_argument("--action", choices=["grant", "remove"], default="grant")
    plan.add_argument("--ticket", help="Validate and link an allowed Jira Cloud issue key.")
    report = subs.add_parser("review", help="Export direct permission entries for selected shared mailboxes.")
    report.add_argument("mailboxes", nargs="+")
    report.add_argument("--format", choices=["json", "csv"], default="json")
    report.add_argument("--output", help="Create a new private report file; existing files are never overwritten.")
    sync = subs.add_parser("jira-sync", help="Explicitly publish a linked plan's verified result to Jira.")
    sync.add_argument("plan_id")
    for name, help_text in [("show", "Show a stored plan."), ("approve", "Review and approve one exact plan locally."),
                            ("apply", "Apply an already approved, unexpired plan.")]:
        item = subs.add_parser(name, help=help_text)
        item.add_argument("plan_id")
    subs.add_parser("audit", help="Show the latest 20 local audit events.")
    return result


def main() -> None:
    args = parser().parse_args()
    try:
        if args.command == "serve":
            from .server import run
            run()
            return
        if args.command == "demo":
            run_demo()
            return
        service = MailboxService.from_env()
        if args.command == "status":
            show(service.info())
        elif args.command == "inspect":
            show(service.inspect_access(args.mailbox, args.user))
        elif args.command == "plan":
            show(service.plan_access(args.mailbox, args.user, args.permissions, args.reason, args.action, args.ticket))
        elif args.command == "review":
            from .reports import csv_report
            report = service.review_access(args.mailboxes)
            content = csv_report(report) if args.format == "csv" else json.dumps(report, indent=2) + "\n"
            if args.output:
                import os
                fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as output:
                    output.write(content)
                show({"saved": str(Path(args.output).resolve()), "scope": report["scope"]})
            else:
                print(content, end="")
        elif args.command == "jira-sync":
            outcome = service.sync_jira(args.plan_id)
            show(outcome)
            if outcome["status"] != "sent":
                raise SystemExit(2)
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

