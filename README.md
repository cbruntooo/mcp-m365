# MCP M365

[![Tests and security](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml/badge.svg)](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml)

A Microsoft 365 administration MCP. Its first module checks and grants **direct Full Access and Send As permissions** on shared mailboxes.

**Connect your MCP client once, then ask it to make an allowed change.** The live service authenticates your Microsoft identity, checks an administrator-managed policy, prepares an exact plan and applies it. With `approval_mode: "policy"`, permitted requests are automatically authorised. There is no separate terminal approval step for those requests.

> Give jane@example.com Full Access to finance@example.com for ticket IT-1234. Apply the change if our policy allows it, then check the result.

The client can call the planning and application tools in that conversation. Its own tool-confirmation settings still apply. The service rejects any mailbox, delegate, permission or operator outside its configured policy.

Version 0.2 adds authenticated remote access and service isolation. Synthetic workflows are tested; **real tenant authentication, Exchange RBAC and a live grant still require deployment validation**. See [Validation](docs/TEST_REPORT.md) and [Security remediation](docs/SECURITY_REMEDIATION.md).

## Choose how to try it

| Use | Connection | Credentials |
| --- | --- | --- |
| Try the fictional demo | Local stdio | None; Microsoft is never contacted. |
| Administer your tenant | HTTPS Streamable HTTP | Sign in to the registered MCP API through your client. Exchange credentials stay on the service host. |

The reference backend runs on Linux under a dedicated account. Private-file checks require POSIX ownership and permissions; native Windows service/demo operation is not currently supported. A remote MCP client can run on a different supported operating system.

## Run the demo

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git. Python 3.11 or newer is required; CI uses Python 3.12.

```sh
git clone https://github.com/cbruntooo/mcp-m365.git
cd mcp-m365
uv sync --locked --all-groups
uv run --locked --no-sync shared-mailbox-mcp demo
```

The walkthrough uses temporary fictional data, simulates local review, verifies a grant and discards its state. It ignores live Exchange configuration.

For a local MCP conversation, use [OpenCode V2](examples/opencode.v2.json) or [OpenCode V1](examples/opencode.v1.json), replacing the absolute checkout path. These examples explicitly select demo mode. Local `serve`, `inspect`, `plan`, `approve`, `apply` and `audit` commands are for the demo. **Live mode refuses local stdio and local CLI changes.**

## Connect once for live administration

First deploy the service using [Connect to Exchange Online](docs/CONNECT_EXCHANGE.md) and [Hosting](docs/HOSTING.md). The guides cover an Entra API registration, a public client registration, separate Exchange application credentials, a private policy and a TLS proxy.

For OpenCode V2, merge [opencode.remote.v2.json](examples/opencode.remote.v2.json) into your configuration. Set these non-secret values in the environment that starts OpenCode:

| Variable | Meaning |
| --- | --- |
| `M365_MCP_URL` | Your deployed URL, for example `https://mcp.example.com/mcp`. |
| `M365_MCP_CLIENT_ID` | The pre-registered public desktop client's application ID. |
| `M365_MCP_API_ID` | The MCP API application's ID, also configured as the service audience. |

The example requests `api://<API_ID>/Mailbox.Access offline_access` and uses `http://localhost:19876/callback`. Register that same redirect under **Mobile and desktop applications**. No client secret belongs in this public client configuration.

```sh
opencode mcp auth m365
```

Complete Microsoft sign-in and consent. OpenCode stores connection credentials outside project configuration and refreshes tokens, as described in its [OAuth documentation](https://opencode.ai/docs/mcp-servers/#oauth). Session expiry, revocation, Conditional Access or an account change can require another sign-in. Do not paste tokens into chat, source files or a repository.

After connecting:

> Use the M365 tools to check the server status. Give jane@example.com Full Access to finance@example.com for IT-1234 if policy allows it, apply the plan and report the verified result.

The sequence is inspect → plan → apply → verify. Planning does not change Exchange. For a policy-authorised plan, the assistant can immediately call `apply_change_plan`; there is no human review endpoint to visit.

The client holds an access token for this MCP API. The service validates the expected tenant, issuer, audience, approved client, expiry, delegated scope and user roles. It connects to Exchange with its **separate, scoped backend application**. The client token is never forwarded to Exchange. This service does not implement continuous access evaluation: removing an Entra role or revoking a session does not immediately invalidate an already-issued token here. For an immediate stop, disable the service or remove the operator from policy and restart.

## Define what may happen automatically

The [example policy](examples/policy.example.json) specifies exact mailbox/delegate primary SMTP addresses, the rights allowed for each pair and the immutable Entra object IDs allowed to request, apply or review changes.

- `approval_mode: "policy"` means administrator pre-authorisation. Allowed requests can be planned and applied in one conversation.
- `approval_mode: "review"` requires a different authorised identity to approve the exact stored plan digest.

The normal operator needs `M365.Read`, `M365.Request` and `M365.Apply` app roles, plus matching policy entries. A role alone does not authorise every mailbox. A same-domain delegate is not enough: the specific address must be listed for that mailbox. Neither a reason string nor a claimed approver name grants authority.

Protect the policy on the service host and restart after updating it. The systemd credential mount is a snapshot: editing its source does not alter the running copy. A change to the active policy file is detected and blocks further requests until restart; old plans cannot be applied under a different policy. Keep an authorised recovery operator even when normal changes use policy mode. The optional authenticated review/recovery CLI is documented in the deployment guides and performs interactive sign-in when invoked.

## Tools

| Tool | Purpose |
| --- | --- |
| `server_status` | Show mode, write status and resources visible to the authenticated operator. |
| `inspect_shared_mailbox_access` | Read direct Full Access and Send As grants for an allowed mailbox/delegate pair. |
| `plan_shared_mailbox_access` | Resolve identities, compare grants, bind the requester and save the exact change. |
| `get_change_plan` | Read a caller-owned plan, or one the caller may review. |
| `apply_change_plan` | Recheck the caller, policy, plan, identities and current state, then add missing grants. |

For example, `plan_shared_mailbox_access` accepts:

```json
{
  "mailbox": "finance@example.com",
  "user": "jane@example.com",
  "permissions": ["FullAccess"],
  "reason": "IT-1234"
}
```

Use exact **primary SMTP addresses**. This version avoids ambiguous display names and aliases that differ from primary addresses. Plans expire after 15 minutes. Only their authenticated requester may apply them.

## Scope and execution behaviour

Targets must be `SharedMailbox` recipients and delegates must be individual `UserMailbox` recipients. The adapter reads permission metadata and adds missing grants; it has no tools for reading messages or sending email. The grants are nevertheless powerful: Full Access permits access to mailbox contents, and Send As permits sending as that mailbox. See Microsoft's [delegate-permission documentation](https://learn.microsoft.com/en-us/exchange/recipients-in-exchange-online/manage-permissions-for-recipients).

New Full Access grants use `AutoMapping=false`. Existing grants remain unchanged. Permission removal, Send on Behalf, group expansion and Jira integration are outside this version. A missing direct grant does not prove that the user lacks group-derived access.

Plans are bound to the backend, tenant, policy, requester and resolved identities. The service rechecks state and serialises changes for each mailbox/delegate pair. After inspection, it rechecks policy and expiry immediately before attempting a grant.

A timeout or partial result may mean a remote change succeeded. Such outcomes require reconciliation against actual Exchange state; target claims remain held and grants are not blindly retried or automatically undone. A crashed worker left in `applying` is intentionally not unlocked by the remote reconciliation API. See the [recovery runbook](docs/HOSTING.md).

## Security and deployment

The reference deployment separates the MCP client account from the credentialed service account. It includes loopback-only serving behind TLS, Host/Origin checks, request/process limits, protected files and state, bounded PowerShell output and sanitised errors. Live audit events go to SQLite and stderr for an independently managed collector.

These controls depend on deployment. The service account must not share the AI shell's account or own writable source code. Exchange app permissions must be scoped and tested. External audit retention, certificate rotation and branch protection must actually be configured; repository templates do not enable them.

Production installation uses `uv sync --locked --no-dev --no-editable` under administrator control. The full dependency graph is in `uv.lock`, with the official MCP SDK pinned to **1.30.0**. Do not mix SDK v2 import examples into this v1 implementation.

GitHub Pages can host documentation. The Python/PowerShell MCP needs a backend; Pages cannot run it.

## Tests and repository controls

```sh
uv sync --locked --all-groups
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync shared-mailbox-mcp demo
```

The [workflow](.github/workflows/tests.yml) runs synthetic tests and the demo, scans application code and fetched Git history, and audits the complete dependency lock. Actions are pinned to commit SHAs. CI has read-only permissions and no tenant credentials. Check [GitHub Actions](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml) for evidence on the reviewed commit.

[SECURITY.md](SECURITY.md) covers reporting, maintenance, scanner limits and branch-protection templates. [Security remediation](docs/SECURITY_REMEDIATION.md) maps the earlier findings to changes and outstanding deployment checks.

## Project structure

| Path under `src/shared_mailbox_mcp/` | Responsibility |
| --- | --- |
| `auth.py`, `identity.py` | Verified Entra caller identity and app roles. |
| `policy.py`, `config.py` | Administrator-owned exact resource/action policy. |
| `server.py` | MCP tools, HTTP authentication, request controls and demo stdio. |
| `service.py`, `store.py` | Plans, authorisation, execution claims and audit events. |
| `exchange.py`, `runtime_security.py` | Protected configuration and bounded subprocess execution. |
| `powershell/exchange_bridge.ps1` | Fixed Exchange commands and tenant/app checks. |

Deployment templates, client examples and guidance are in `deploy/`, `examples/` and `docs/`. Keep real configuration, certificates, passwords, tokens, tenant exports and runtime state outside this checkout. [Sources](docs/SOURCES.md) lists primary implementation references.
