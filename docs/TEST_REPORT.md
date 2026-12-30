# Validation report

## Access lifecycle extension - 30 December 2026

**61 Python tests and 13 PowerShell tests passed in GitHub Actions** on implementation commit `ee9e79a`. [Run evidence](https://github.com/cbruntooo/mcp-m365/actions/runs/52844850072). **61 Python tests also passed locally** using Python 3.12.16, MCP SDK 1.29.0 and Pydantic 2.13.4. The existing 37 tests were retained; new cases cover removal, reports and optional Jira publication. The real stdio protocol test now invokes the report and removal tools as well as the grant workflow.

| Area | Evidence |
| --- | --- |
| Removal | Only selected present rights are removed; unrelated rights remain. Unapproved, expired, stale and write-disabled plans cannot execute. Partial/uncertain removals require review. |
| Reporting | Allowlisted mailbox selection, explicit empty results, wrong-identity/provider failures and CSV formula handling are tested. |
| Jira | Issue identity and project validation, site binding, explicit comment enablement, ADF payloads, sanitised failures, redirect rejection, stored audit links and local duplicate prevention are tested with mocked HTTP. |
| MCP protocol | A real client/server subprocess exchange discovers all seven tools and performs grant, review and removal. |
| Demo | The synthetic lifecycle demonstration ran through grant, approval rejection, verification, reporting, removal and repeat request. Its stdout was recorded to asciinema v2 and an offline HTML player. |
| Packaging | Wheel build succeeded and includes the PowerShell bridge. Installed-wheel CLI tests outside the checkout passed: removal plan, rejected apply, terminal approval, verified removal, private CSV output, overwrite refusal and disabled Jira. |
| PowerShell CI | Added 13 Pester cases that execute the actual request handler with mocked Exchange commands. CI runs them in a dedicated PowerShell job and fails if tests fail or none run. The job completed with 13 passed, 0 failed, 0 skipped; see the run linked above. |

## Limits

- No real Microsoft 365 or Jira tenant was connected and no live permissions/comments were changed.
- PowerShell is not installed in the local build environment; local Pester execution was unavailable. Added CI tests do not establish live certificate authentication, Exchange RBAC, module compatibility, propagation or Outlook behaviour.
- Fresh local dependency resolution from PyPI is blocked by an environment HTTP 403. Local Python tests/builds used available installed dependencies. GitHub Actions successfully installed dependencies from the package index and passed the tests (Pydantic 2.14.4 in CI).
- A Pydantic forward-reference warning appears on stderr during MCP initialization. Protocol tests pass; stdout remains the MCP transport.
- Browser rendering of the offline HTML player could not be exercised locally because the browser launcher has no installed browser binary. The recording itself comes from successful real demo execution. JavaScript syntax and playback/reset/full-transcript controls passed a Node DOM-stub check; this is not a visual rendering check.
- Local approval/audit are not an independent security boundary against another process running under the same host account.

## Re-run

```sh
uv run python -m unittest discover -s tests -v
uv run python scripts/portfolio_demo.py
uv run python scripts/record_demo.py
```

PowerShell 7 with Pester 5.7.1:

```powershell
Import-Module Pester -RequiredVersion 5.7.1
$result = Invoke-Pester -Path tests/powershell -PassThru -Output Detailed
if ($result.Result -ne 'Passed' -or $result.TotalCount -lt 1) { throw 'Tests failed or did not run.' }
```

Before live use, perform a read-only tenant check, then an explicitly approved test-mailbox grant/removal and post-change inspection. Configure Jira separately, validate an issue link and explicitly publish one verified test outcome. See [Exchange setup](CONNECT_EXCHANGE.md), [Jira setup](JIRA.md) and [GitHub Actions](https://github.com/cbruntooo/mcp-m365/actions/workflows/tests.yml).
