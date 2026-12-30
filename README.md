# M365 MCP — shared mailbox access

[![Tests](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml/badge.svg)](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml)

**Check, grant, remove and review access to Microsoft 365 shared mailboxes—with a clear approval step before changes.**

For example, an IT team receives a request to give Jane access to the Finance mailbox. This tool checks what she already has, prepares the missing changes, and waits for an operator to approve them. It then applies the changes and checks the result.

You can use it from a terminal or an AI coding assistant such as OpenCode. **MCP (Model Context Protocol)** is the connection that lets the assistant use the tool.

Developed by Craig Brunton with AI-assisted coding.

## What it can do

| Task | What happens |
| --- | --- |
| Check access | Shows whether a user has Full Access or Send As assigned directly. |
| Grant access | Prepares a plan to add missing permissions. |
| Remove access | Prepares a plan to remove selected permissions. |
| Review a mailbox | Lists its direct permission entries and exports JSON or CSV. |
| Link a Jira request | Records the ticket against the plan and, when explicitly requested, posts the verified result. |

**Full Access** lets someone open and use the mailbox. **Send As** lets them send messages using the mailbox's identity. These are separate permissions.

The tool itself does not read or send email.

## Try it without a Microsoft 365 account

The demo uses fictional users and mailboxes. It does not connect to Microsoft or Jira, and it deletes its temporary data afterwards.

You need **Python 3.11 or newer**, **Git** and [uv](https://docs.astral.sh/uv/getting-started/installation/), which installs the project's Python dependencies.

```sh
git clone https://github.com/cbruntooo/mcp-m365.git
cd mcp-m365
uv sync
uv run shared-mailbox-mcp demo
```

If you are trying the additions in PR #2 before it is merged, run `git switch feat/access-lifecycle-reviews-jira` after cloning and before `uv sync`.

For the longer demo showing **grant → review → remove**:

```sh
uv run python scripts/portfolio_demo.py
```

Approval is simulated in these demos. Normal use requires you to approve the plan yourself.

Prefer to watch? [Open the recorded-demo guide](docs/PORTFOLIO_DEMO.md). It explains how to play the recording from a downloaded copy.

## How a real change works

1. **Check:** identify the mailbox, user and current permissions.
2. **Plan:** save the exact changes and the reason for them.
3. **Approve:** review that plan in your terminal and confirm it.
4. **Apply:** recheck the current state, make the approved changes and verify the result.
5. **Record:** save the outcome in the local audit log.

Plans expire after **15 minutes**. If the identities or permissions change after planning, create a fresh plan. A failed or partly completed change needs review; it is not automatically repeated.

### Example: give Jane access

These commands use the default demo environment:

```sh
uv run shared-mailbox-mcp inspect finance@example.com jane@example.com

uv run shared-mailbox-mcp plan finance@example.com jane@example.com --permissions FullAccess SendAs --reason "Finance access request"
```

The plan command returns a `plan_id`. Replace `PLAN_ID` below with that value:

```sh
uv run shared-mailbox-mcp approve PLAN_ID
uv run shared-mailbox-mcp apply PLAN_ID
uv run shared-mailbox-mcp inspect finance@example.com jane@example.com
```

Unlike the one-command demos, these individual commands keep their demo data between runs.

### Example: remove Full Access

```sh
uv run shared-mailbox-mcp plan finance@example.com alex@example.com --action remove --permissions FullAccess --reason "Role change"
```

Review, approve and apply the returned plan using the same steps above. This removes only the selected direct permission.

### Example: export a review

```sh
uv run shared-mailbox-mcp review finance@example.com --format csv --output mailbox-review.csv
```

You can review up to 20 allowed shared mailboxes at once. The command will not overwrite an existing file. Keep reports from a real tenant private.

## Use it with OpenCode

Add the appropriate example to your OpenCode configuration:

- [OpenCode V2](examples/opencode.v2.json)
- [OpenCode V1](examples/opencode.v1.json)

Replace the example project path with the full path to your checkout. OpenCode starts the server locally; there is no website to open.

Then ask:

> Check Jane's access to finance@example.com. Prepare a plan for Full Access and Send As, and show me the changes.

Approve the returned plan **yourself in a separate terminal**, then ask OpenCode to apply it. The server and terminal must use the same configuration and saved-data directory.

## Connect a real tenant or Jira

**Demo mode is the default. Real Exchange changes are disabled until you explicitly enable them.**

Follow the [Exchange setup guide](docs/CONNECT_EXCHANGE.md) to configure authentication, permitted mailboxes and Exchange permissions. Start with a read-only check in a test tenant.

For Jira, follow the [Jira setup guide](docs/JIRA.md). You can add `--ticket IT-123` when creating a plan. After a verified change, publish its result with:

```sh
uv run shared-mailbox-mcp jira-sync PLAN_ID
```

A linked ticket does **not** approve a change. Posting the result is a separate, explicit action.

## Current limits

- **Direct permissions only:** access through groups is not calculated. Removing a direct permission does not prove someone has no remaining access.
- **Limited change scope:** grants and removals support shared mailboxes and individual users with mailboxes. Use their full primary email addresses, not names or aliases.
- **Local approval:** another program running under your account could also run the approval command. This is not an independent enterprise approval system.
- **Live testing still needed:** automated tests and fictional demos pass, but real Exchange and Jira connections still need validation in a lab.

## Tests and technical detail

**61 Python tests and 13 PowerShell tests passed** for the implementation. The PowerShell tests run the bridge with simulated Exchange commands; they do not contact a tenant. See the [validation report](docs/TEST_REPORT.md) for evidence and limits.

Run the Python tests:

```sh
uv run python -m unittest discover -s tests -v
```

| Guide | What you will find |
| --- | --- |
| [Architecture](docs/ARCHITECTURE.md) | How the components, approval and audit records fit together. |
| [Technical reference](docs/REFERENCE.md) | MCP tools, configuration, project files and SDK compatibility. |
| [Exchange setup](docs/CONNECT_EXCHANGE.md) | Connecting and testing against a real tenant. |
| [Jira setup](docs/JIRA.md) | Request linking, comments and handling uncertain results. |
| [Demo walkthrough](docs/PORTFOLIO_DEMO.md) | Recording, reproduction steps and interview discussion points. |
| [Hosting](docs/HOSTING.md) | What would be needed for a hosted service. |
