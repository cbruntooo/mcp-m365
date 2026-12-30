# MCP M365

[![Tests](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml/badge.svg)](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml)

A small MCP server for Microsoft 365 administration. Its first module checks, grants, removes and reports **direct Full Access and Send As permissions** on shared mailboxes. Optional Jira Cloud integration links a change plan to a request and publishes its verified result.

Ask an MCP client such as OpenCode:

> Check whether jane@example.com has Full Access and Send As on finance@example.com. Prepare a plan for anything missing, with the reason “approved Finance access request”.

The server checks the current permissions, stores a specific change plan, and applies that plan after you approve it in your terminal. A built-in demo lets you try the complete workflow without a Microsoft 365 tenant.

## See the project

[Recorded synthetic demo and interview walkthrough](docs/PORTFOLIO_DEMO.md) · [Architecture](docs/ARCHITECTURE.md) · [Jira setup](docs/JIRA.md)

Developed by Craig Brunton with AI-assisted coding.

```mermaid
flowchart TD
    Request["Inspect or request a change"] --> Plan["Store exact grant or removal plan"]
    Plan --> Review["Operator reviews and approves"]
    Review --> Apply["Recheck, apply and verify"]
    Apply --> Audit["Local audit and optional Jira result"]
    Request --> Report["Read-only access review report"]
```

## Try the demo

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git, then clone the project. It requires Python 3.11 or newer.

```sh
git clone https://github.com/cbruntooo/mcp-m365.git
cd mcp-m365
uv sync
uv run shared-mailbox-mcp demo
```

The repository is named `mcp-m365`; the first module's Python package and command remain `shared-mailbox-mcp`.

The demonstration uses fictional mailboxes and users. It shows the initial permissions, a proposed change, simulated approval and the resulting permissions. It explicitly ignores live Exchange configuration and discards its temporary state afterwards.

To try the individual operations in the default, persistent demo environment:

```sh
uv run shared-mailbox-mcp status
uv run shared-mailbox-mcp inspect finance@example.com jane@example.com
uv run shared-mailbox-mcp plan finance@example.com jane@example.com --permissions FullAccess SendAs --reason "Demo request"
```

The normal demo server keeps its state separately, by default under `~/.shared-mailbox-mcp/demo`. The isolated walkthrough does not alter that state.

To run the tests:

```sh
uv run python -m unittest discover -s tests -v
```

The live Exchange adapter is included, but it has **not been exercised against a real Exchange tenant**. Follow [Connect to Exchange Online](docs/CONNECT_EXCHANGE.md) when you are ready to configure it.

For an online deployment, see [Hosting](docs/HOSTING.md). GitHub Pages can serve the project website; a hosted MCP endpoint needs a backend that can run the Python and PowerShell components.

## Connect it to OpenCode

Use the example matching your installed OpenCode generation:

- [OpenCode V2 configuration](examples/opencode.v2.json)
- [OpenCode V1 configuration](examples/opencode.v1.json)

Merge the example into your existing project configuration. Replace the example absolute project path with your checkout's full path. On Windows, forward slashes in the JSON path avoid backslash escaping.

The server runs locally over **stdio**: OpenCode starts it as a child process and calls its tools. Running the `serve` command directly waits for an MCP client; it does not open a web page.

```sh
uv run shared-mailbox-mcp serve
```

OpenCode V2 places entries under `mcp.servers`; V1 uses entries directly under `mcp`. See the [official OpenCode MCP documentation](https://opencode.ai/docs/mcp-servers/).

The V2 example selects `protocol: "legacy"` because this project uses the tested SDK v1. It avoids an unnecessary probe for the newer protocol before initialization.

### First conversation

Start with:

> Use the shared mailbox tools. Tell me which mode the server is running in, then check jane@example.com on finance@example.com.

Then:

> Prepare a plan to give Jane both Full Access and Send As. Use the reason “demo access request”. Show me the exact changes.

The response includes a plan ID. Review and approve that stored plan in a separate terminal using the same environment and state directory as the server:

```sh
uv run shared-mailbox-mcp approve PLAN_ID
```

The terminal shows the plan and asks you to confirm. Back in OpenCode:

> Apply change plan PLAN_ID, then check the permissions again.

Use the actual returned ID in both places. Plans expire after 15 minutes. If the current permissions or resolved identities have changed, prepare a new plan.

For this review workflow, tell the coding assistant to show you the plan and wait for your terminal approval; it should not run the approval command itself. You can also apply an approved plan from the terminal with `uv run shared-mailbox-mcp apply PLAN_ID`, and inspect recent local events with `uv run shared-mailbox-mcp audit`.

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

Use complete **primary SMTP addresses**. This first version requires an exact mailbox and an exact user instead of resolving ambiguous display names. An alias or a sign-in UPN that differs from the recipient's primary email address is not accepted.

`plan_shared_mailbox_access` accepts:

```json
{
  "mailbox": "finance@example.com",
  "user": "jane@example.com",
  "permissions": ["FullAccess", "SendAs"],
  "reason": "Approved Finance access request"
}
```

## What the first version covers

The project manages direct grants to individual `UserMailbox` recipients on `SharedMailbox` targets. It reads permission metadata, adds missing grants and removes selected existing direct grants. It does not read messages.

**Full Access and Send As are separate permissions.** Full Access permits access to the mailbox's contents; Send As permits sending using the mailbox's identity. The live adapter uses the relevant Exchange Online permission cmdlets. Microsoft's [delegate-permissions documentation](https://learn.microsoft.com/en-us/exchange/recipients-in-exchange-online/manage-permissions-for-recipients) describes these distinctions.

For new Full Access grants, this version uses `AutoMapping=false`. Grant operations leave existing grants unchanged; their automapping configuration is not inferred. Removal operates only on the selected direct grants.

The current scope excludes Send on Behalf, group membership expansion, Jira-driven approval and hosted HTTP deployment. “No direct grant found” is not a conclusion that the user has no effective access: group-based permissions are outside this first version's calculation.

## How a change is handled

1. Resolve the mailbox and user, and check the current direct grants.
2. Save the action, exact requested permissions, required changes, identity snapshot, reason and optional validated Jira issue link.
3. Review and approve that plan through the local CLI.
4. Recheck the environment, identities and permission state before applying it.
5. Return the outcome and record the result locally.

Existing requested grants produce no additional grant; absent direct permissions produce no additional removal. If only part of a multi-permission change succeeds, the result records that partial outcome. Inspect the current permissions before preparing another plan; a timeout is not proof that a remote change did not happen.

Approval is a workflow for a trusted local operator. It is **not an isolation boundary against a client that also has shell or filesystem access to the same account**. For an organisation-wide service, approval should come from your actual identity and change-management system.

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
| `tests/` | Workflow, adapter and MCP protocol tests. |
| `examples/` | OpenCode configuration examples. |

The dependency is deliberately pinned to the tested **official MCP Python SDK 1.29.0**. Its `FastMCP` import differs from the current SDK v2 documentation. Upgrade the SDK and integration together, rather than mixing snippets from the two major versions.

See [Sources](docs/SOURCES.md) for the official documentation used in the implementation.

## Repository and CI

This public repository shares the project and its synthetic demo. Keep the source, tests, documentation, example configurations and workflow in version control. Keep tenant credentials, certificate files and runtime state outside the repository.

The included [GitHub Actions workflow](.github/workflows/tests.yml) runs on pushes and pull requests. It installs the package on Ubuntu with Python 3.12, runs the unittest suite and runs the isolated demo. It needs only read access to repository contents and no tenant secrets; it does not connect to Exchange Online.

A separate PowerShell job installs Pester 5.7.1 and executes the real bridge request handler with mocked Exchange commands, covering grants, removals, reports and failure handling. It requires no tenant credentials.

The workflow uses the stable major versions documented by [actions/checkout](https://github.com/actions/checkout) and [actions/setup-python](https://github.com/actions/setup-python). See [GitHub Actions](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml) for the current hosted test result. Hosted CI runs the synthetic workflow; it does not validate a live Exchange tenant.


## Remove access

```sh
uv run shared-mailbox-mcp plan finance@example.com alex@example.com --action remove --permissions FullAccess --reason "Synthetic role change"
uv run shared-mailbox-mcp approve PLAN_ID
uv run shared-mailbox-mcp apply PLAN_ID
```

The existing `plan` command defaults to `--action grant`. Removal plans expire, require approval and recheck the original snapshot. Only requested direct permissions are removed; this does not establish complete offboarding or remove group-derived access. Partial and uncertain outcomes require review, not automatic retry.

## Export an access review

```sh
uv run shared-mailbox-mcp review finance@example.com support@example.com
uv run shared-mailbox-mcp review finance@example.com --format csv --output mailbox-review.csv
```

Select up to 20 allowed shared mailboxes. JSON includes scope and limitations; CSV includes scope on each row and marks empty mailboxes explicitly. Reports contain direct allow/deny entries and provider trustee identifiers, which may be users, groups, system identities or SIDs. Inherited entries and effective group access are excluded. A lookup error fails the report rather than returning misleading empty results. Keep live reports private. Output files are created exclusively and never overwrite an existing file.

## Optional Jira request link

Add `--ticket IT-123` when planning in configured Exchange mode. After a verified application, explicitly run `uv run shared-mailbox-mcp jira-sync PLAN_ID`. Ticket text never approves changes; publication is not exposed as an MCP tool. Setup and delivery semantics are in [Jira integration](docs/JIRA.md).
