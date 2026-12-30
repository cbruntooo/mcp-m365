# Technical reference

Start with the [README](../README.md) for the project overview and everyday examples.

## Tools

| Tool | Purpose |
| --- | --- |
| `server_status` | Show the active mode and configuration status. |
| `inspect_shared_mailbox_access` | Check a specified user's direct Full Access and Send As grants on a specified shared mailbox. |
| `plan_shared_mailbox_access` | Resolve the identities, compare requested grants with existing direct grants and save a plan. |
| `get_change_plan` | Read a saved plan and its current status. |
| `apply_change_plan` | Recheck and execute an approved, unexpired grant or removal plan. |
| `plan_shared_mailbox_removal` | Prepare removal of selected direct grants; separate terminal approval remains required. |
| `review_shared_mailbox_access` | List direct permission entries for selected allowed shared mailboxes. |

Use complete **primary SMTP addresses**. This version requires an exact mailbox and an exact user instead of resolving ambiguous display names. An alias or a sign-in UPN that differs from the recipient's primary email address is not accepted.

`plan_shared_mailbox_access` accepts:

```json
{
  "mailbox": "finance@example.com",
  "user": "jane@example.com",
  "permissions": ["FullAccess", "SendAs"],
  "reason": "Approved Finance access request"
}
```

## Configuration

Demo mode is the default. The Exchange setup guide lists the live configuration and app prerequisites.

| Variable | Use |
| --- | --- |
| `MAILBOX_MCP_MODE` | `demo` or `exchange`. |
| `MAILBOX_MCP_STATE_DIR` | Optional directory for local state, plans and audit records. Use the same value for the server and approval CLI. |
| `MAILBOX_MCP_ENABLE_WRITES` | Live grants and removals require `true`; the live default is disabled. |
| `MAILBOX_MCP_ALLOWED_MAILBOXES` | Exact shared-mailbox addresses allowed in Exchange mode, separated by commas. |
| `MAILBOX_MCP_ALLOWED_USER_DOMAINS` | Allowed delegate email domains in Exchange mode, separated by commas. |

Environment variables must be present in the process that starts the server. A file containing variable names is not automatically loaded just because it exists in the project directory.

Local state contains mailbox addresses, permission snapshots, plan reasons and change results. Use a private state directory and avoid placing it in a source-code repository.

## Project structure

| Path | Responsibility |
| --- | --- |
| `src/shared_mailbox_mcp/server.py` | MCP tool definitions and stdio transport. |
| `src/shared_mailbox_mcp/service.py` | Checks, planning and application workflow. |
| `src/shared_mailbox_mcp/exchange.py` | Python-to-PowerShell Exchange adapter. |
| `src/shared_mailbox_mcp/powershell/exchange_bridge.ps1` | Fixed Exchange commands with JSON input and output. |
| `src/shared_mailbox_mcp/jira.py` | Optional Jira request validation and result publication. |
| `src/shared_mailbox_mcp/reports.py` | Report validation and CSV output. |
| `tests/` | Workflow, adapter and MCP protocol tests. |
| `examples/` | OpenCode configuration examples. |

The dependency is deliberately pinned to the tested **official MCP Python SDK 1.29.0**. Its `FastMCP` import differs from the current SDK v2 documentation. Upgrade the SDK and integration together, rather than mixing snippets from the two major versions.

See [Sources](SOURCES.md) for the official documentation used in the implementation.


## OpenCode compatibility

OpenCode starts this server as a local child process and communicates over stdio (standard input/output). Running `uv run shared-mailbox-mcp serve` directly waits for a client; it does not open a web page.

Use the [V2 example](../examples/opencode.v2.json) or [V1 example](../examples/opencode.v1.json) for your installed generation. V2 uses `mcp.servers`; V1 uses entries directly under `mcp`. The V2 example selects `protocol: "legacy"` for this project's tested SDK v1. Replace the absolute checkout path and use the same environment and state directory in the server and approval CLI.

New Full Access grants use `AutoMapping=false`. Existing automapping is not inferred. Send on Behalf, group expansion and hosted HTTP transport are outside the current scope.

Reports include direct allow/deny entries and provider trustee identifiers; those identifiers may represent users, groups, system identities or SIDs. Inherited and group-derived effective access are excluded. A failed lookup fails the report rather than returning misleading empty results.
