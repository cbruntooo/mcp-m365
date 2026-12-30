# Security

## Reporting a problem

Use GitHub's **Report a vulnerability** control on this repository's Security tab when private reporting is enabled. If it is unavailable, ask the maintainer to arrange a private reporting channel before sharing sensitive details. Do not put access tokens, tenant data, private keys, or usable exploitation details in a public issue. Rotate any exposed credential immediately; removing a file from the latest commit does not remove it from Git history.

## Operating boundary

Authentication establishes the caller's identity. The server then authorises each action against its configured policy. Administrators can preauthorise bounded routine grants; actions configured for additional approval must meet that requirement. Keep the Exchange application credential, the operator's token cache, and the service state on their designated trusted hosts with restrictive file permissions. Exchange private keys and application secrets must never be supplied in an OpenCode or other AI client's configuration.

See [hosting](docs/HOSTING.md), [Exchange setup](docs/CONNECT_EXCHANGE.md), and the repository's security remediation documentation for deployment gates and remaining operational responsibilities. Passing repository checks does not validate a live tenant's identity assignments, Exchange permissions, network boundary, backup handling, or monitoring.

## Reproducible checks

`uv.lock` records the full runtime and development dependency graph, exact versions, public PyPI sources, and distribution hashes. `uv sync --locked --all-groups` rejects a stale manifest. CI installs from this lock in a clean environment. GitHub Actions are pinned to reviewed full commit SHAs, and the uv bootstrap requires a bundled checksum for its pinned version.

Run the same checks locally from a complete checkout:

```sh
uv sync --locked --all-groups
uv run --locked --no-sync python -m unittest discover -s tests -v
uv run --locked --no-sync python scripts/check_secrets.py --history
uv run --locked --no-sync bandit -r src/shared_mailbox_mcp --severity-level medium --confidence-level medium
uv run --locked --no-sync python scripts/export_audit_requirements.py /tmp/mcp-requirements.txt
uv run --locked --no-sync pip-audit --require-hashes --disable-pip --progress-spinner off -r /tmp/mcp-requirements.txt
```

The dependency audit includes development tools, transitives, and packages selected only on other platforms, and fails on known advisories. Its generated inventory retains the lock's exact versions and hashes; it is for advisory lookup only and must not be used to install dependencies. CI records its JSON result in the job log. Bandit checks Python application code for medium and high severity findings at medium or high confidence; it is not a PowerShell analyser or a proof of safety. A separate CI step uses PowerShell's parser to validate bridge syntax without executing the script, loading Exchange modules, or contacting a tenant. Tests and the isolated demo do not need live tenant credentials. Scheduled CI reruns the audit weekly; Dependabot proposes package and Action updates. Review an updated lock and rerun the checks before merging dependency changes.

The credential gate uses the locked `detect-secrets` provider-format detectors plus a fine-grained GitHub token rule. It scans tracked files and non-ignored new files, then every unique blob reachable through the refs fetched by CI. It refuses shallow history, unsupported binary/oversized files, symlinks, and credential/state file types instead of silently skipping them. It prints locations and detector names, never matched values, and never sends candidate credentials to providers. Entropy, generic keyword, and public-IP detectors are deliberately disabled to avoid treating lock hashes, examples, and addresses as credentials. One reviewed synthetic invalid-URL fixture is exempted by its exact full-line hash and Basic Auth detector, limited to its test path and one historical blob; regression tests ensure other values, lines, locations and detector findings still fail. This cannot prove that the repository contains no secrets: arbitrary passwords, opaque Entra client secrets, encoded content, inaccessible/deleted refs, Git LFS contents, and remote systems need separate review. Enable GitHub secret scanning and push protection where available; those repository settings are not enabled by committing a workflow.

## Required repository protection

The branch-protection templates are proposed configurations, **not enabled protection rules**. Both require pull requests, the exact checks **Python tests and isolated demo** and **Security checks**, an up-to-date branch, resolved conversations, and enforcement for administrators. Both block branch deletion and force pushes. Choose the review requirement explicitly:

| Profile | Template | Review requirement |
| --- | --- | --- |
| Team (recommended when another maintainer can review) | `.github/branch-protection.json` | One approving reviewer; stale reviews are dismissed. |
| Sole maintainer | `.github/branch-protection-solo.json` | Zero required approving reviewers; the owner still uses a PR and must pass both checks. |

A PR author cannot supply their own approving review, so the team profile can block a sole maintainer. The solo profile deliberately trades independent review for a workable personal-repository process; automated checks cannot replace a human security review. Neither profile creates an application change-approval requirement for routine MCP actions.

Once the new CI jobs have succeeded, a repository administrator should review existing rules, apply the selected configuration using their own authenticated GitHub CLI, and read the effective settings back. For the sole-maintainer profile:

```sh
gh api --method PUT repos/cbruntooo/mcp-m365/branches/main/protection --input .github/branch-protection-solo.json
gh api repos/cbruntooo/mcp-m365/branches/main/protection
```

For the team profile, use `.github/branch-protection.json` in the apply command instead. Applying a template replaces branch-protection settings, so preserve any stronger existing restrictions. The repository should also enable private vulnerability reporting, dependency alerts, secret scanning and push protection through its available security settings. Those administrator-controlled settings must be verified separately.

Reference: [uv lock and sync](https://docs.astral.sh/uv/concepts/projects/sync/), [GitHub Actions secure use](https://docs.github.com/en/actions/reference/security/secure-use), [Dependabot ecosystems](https://docs.github.com/en/code-security/reference/supply-chain-security/supported-ecosystems-and-repositories), [protected branches](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches).
