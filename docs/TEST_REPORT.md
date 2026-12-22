# Validation report

Validated on 22 December 2026.

## Result

**37 automated tests passed.** The package also installed locally, built a wheel with its PowerShell bridge included, and completed its isolated command-line demonstration.

Environment: Python 3.12.16, official MCP Python SDK 1.29.0, Pydantic 2.13.4, Linux. The tests use Python's standard `unittest` runner.

## Checks performed

| Area | Verification |
| --- | --- |
| MCP protocol | A real client launched the server as a subprocess, initialized a session, discovered its five tools and invoked them over stdio. |
| Full workflow | Inspected synthetic permissions, planned missing grants, rejected an unapproved apply, recorded separate local approval, applied and verified the result. |
| Repeated requests | Existing Full Access did not request another Full Access grant. A fully satisfied request returned `no_change`. Replaying a completed plan did not call the grant operation again. |
| Plan validity | Expired approvals, changed identities, changed permission state, different contexts and concurrent applications were handled without replaying a grant. |
| Input and scope | Exact addresses, mailbox and domain allowlists, supported recipient types, hidden mailboxes, deny entries and permitted permission names were checked. |
| Provider failures | Read failures remained errors; partial grants and unknown write outcomes required review. Known accepted grants were retained when post-change verification failed. |
| Exchange bridge boundary | Mocked process tests checked fixed-script invocation, JSON stdin, write configuration, response parsing and timeout behavior. Raw subprocess output and fake secret strings were not returned to MCP clients. |
| Packaging | Editable installation and wheel construction succeeded. The wheel contains the fixed PowerShell script. |

## Demonstrated output

The isolated demo began with no direct permissions for `jane@example.com` on `finance@example.com`, proposed `FullAccess` and `SendAs`, and returned:

```json
{
  "mode": "demo",
  "microsoft_contacted": false,
  "unapproved_apply_blocked": true,
  "apply_status": "applied",
  "repeat_request_status": "no_change"
}
```

The local approval in this demonstration was explicitly simulated. The normal MCP workflow uses a stored plan and the terminal approval command.

## Validation limits

- No Microsoft 365 tenant was connected, and no real permissions were changed.
- PowerShell was not installed in the build environment. The PowerShell bridge received a separate static review against Microsoft documentation; it was not executed or parsed by a PowerShell runtime.
- Actual certificate authentication, tenant consent, Exchange RBAC, returned live property types, propagation and Outlook behavior still require a tenant test.
- Package installation used available local dependencies. A clean dependency resolution from the public package index was not performed here.
- Hosted CI results are recorded separately in [GitHub Actions](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml). This report describes local build verification; the workflow does not run live Exchange operations.
- The installed SDK/Pydantic combination emitted a forward-reference warning on stderr. Tests and protocol exchange completed successfully; stdout remained the MCP transport.

## Re-run

After installing the project dependencies:

```sh
uv run python -m unittest discover -s tests -v
uv run shared-mailbox-mcp demo
```

Live setup and a first read-only tenant check are described in `CONNECT_EXCHANGE.md`.
