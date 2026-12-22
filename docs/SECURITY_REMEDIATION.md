# Security remediation and operating responsibilities

Prepared on 22 December 2026 for version 0.2.0. The earlier assessment covered the local 0.1 prototype. This change implements an authenticated service and supports permitted changes after a single client connection.

## Intended user experience

The operator signs in through a registered MCP client. The client retains connection credentials and refreshes access tokens. Each request passes token validation and exact resource policy. `approval_mode: "policy"` authorises permitted plans automatically; the client can plan and apply in one conversation. Separate human approval applies only to `approval_mode: "review"`.

Pre-authorisation is an administrator's policy decision, not evidence that each change received independent human review. A ticket reference or model instruction never adds authority. Expiry, revocation or identity policy can require sign-in again. The API does not implement continuous access evaluation; Entra role/session changes are not an immediate revocation check for an already-issued access token. Disable the service, or update its operator policy and restart, when an immediate stop is required. A systemd credential mount retains its current policy copy until restart. The optional review CLI uses a fresh interactive login when invoked.

## Findings and status

| Finding | Implemented | Deployment evidence still required |
| --- | --- | --- |
| F01: Shared client/approval/credential OS boundary | Live stdio/local CLI refused; authenticated HTTP; exact policy pre-authorisation; optional distinct authenticated reviewer. | Separate the AI client/shell from service code, account, credentials and state. Protect the policy and approve its intended automatic capabilities. |
| F02: No remote identity or ownership | Fixed tenant/issuer/audience/client, delegated scope, app roles, immutable user IDs, exact delegates/rights, plan ownership and explicit custom-route auth. | Register the API/client, assign roles and validate login, refresh and denial against the deployed endpoint. |
| F03: Tenant RBAC and entitlement unverified | Exact mailbox/delegate/right policy, identity/state rechecks and expected Exchange tenant/app verification. | Scope Exchange application commands and recipients; prove Exchange itself rejects an out-of-scope mailbox. Confirm read as well as write scope. |
| F04: Mutable local state/audit | Private files, parameterised transactions, plan bindings, stable execution claims and structured events to SQLite and stderr. | Independent log collection/retention, protected host account, backups and restore tests. Digests bind versions; they do not defend against the service account itself. |
| F05: Repository/dependencies/releases | Full hashed lock, MCP 1.30.0, commit-pinned Actions, read-only CI, dependency audit, current/history credential-format scan, static analysis, Dependabot and protection templates. | Apply and read back branch protection; review updates and failures; keep real credentials/exports out of every branch. |
| F06: Credential custody/rotation | Private PFX/password files, no password environment variable/argument, minimal subprocess environment, trusted paths, explicit module version and sanitised errors. | Provision/rotate the certificate, restrict host administration and test replacement/expiry. |
| F07: Live acceptance/recovery | Synthetic positive/negative tests, authenticated reconciliation, no blind retries and concrete setup/recovery instructions. | Complete real-tenant login, read, controlled grant, denial and recovery tests on the pinned runtime. Crashed applying workers need stopped-service operator recovery. |
| F08: Execution/concurrency/retention | Bounded requests/output, subprocess deadlines, worker admission limits, same-target claims and plan/audit/database quotas. | Single-worker host limits, capacity alerts and controlled archive/retention procedures before limits are reached. |

Source changes do not fully close deployment-dependent findings. The remaining steps require the actual host, identities and tenant configuration.

## RACI for this model

Suggested roles may be held by one person in a personal lab. Assign them explicitly in an organisation; each activity has one accountable owner.

| Activity | Platform/service owner | Identity/Exchange admin | Requesting operator | Independent reviewer | Security/assurance |
| --- | --- | --- | --- | --- | --- |
| Define mailboxes, delegates, rights and automatic/review mode | A/R | C | C | C | C |
| Register apps, consent, assign roles and scope Exchange | C | A/R | I | I | C |
| Isolate/deploy/patch the host and mount credentials | A/R | C | I | I | C |
| Request/apply a policy-authorised change | A | C | R | I | I |
| Decide a plan explicitly configured for review | A | C | R for request | R for independent decision | I |
| Reconcile outcomes and recover stopped workers | A/R | R | I | C | C |
| Retain audit evidence, alert and investigate | R | C | I | I | A/R |
| Review source/dependencies and enforce CI | A/R | I | I | C | C |

R = responsible, A = accountable, C = consulted, I = informed. Normal automatic changes do not invent a reviewer: the policy owner authorises a bounded capability in advance.

## Threat-control mapping

These defensive ATT&CK mappings describe the earlier assessment's scenarios. They do not claim that tests simulated an entire technique.

| Scenario | ATT&CK category | Controls and remaining exposure |
| --- | --- | --- |
| Misuse of a cloud identity | [T1078.004: Cloud Accounts](https://attack.mitre.org/techniques/T1078/004/) | Token validation and per-resource policy; a stolen access token can exercise allowed rights until expiry; an immediate stop requires service/policy action because continuous revocation is not implemented. |
| Theft of a client/API token | [T1528: Steal Application Access Token](https://attack.mitre.org/techniques/T1528/) | TLS, secret-safe logs, protected client cache and no forwarding to Exchange. The endpoint account still needs protection. |
| Credentials exposed to an AI shell | [T1552.001: Credentials In Files](https://attack.mitre.org/techniques/T1552/001/) | Separate service identity and protected mounts; root/service compromise remains in scope for host controls. |
| Excessive mailbox delegation | [T1098.002: Additional Email Delegate Permissions](https://attack.mitre.org/techniques/T1098/002/) | Exact mailbox/delegate/right policy, caller-bound plans, state checks, audit and tenant-side scope. Review the authorised policies themselves. |
| PowerShell misuse | [T1059.001: PowerShell](https://attack.mitre.org/techniques/T1059/001/) | Fixed script, structured input, restricted environment, pinned module and process bounds. Protect installed code/module paths. |
| Dependency/source compromise | [T1195.002: Compromise Software Supply Chain](https://attack.mitre.org/techniques/T1195/002/) | Locked packages, pinned Actions, audit/scanning and enforced review/checks once configured. Scanners cannot detect every malicious change. |
| Audit evidence removal | [T1070: Indicator Removal](https://attack.mitre.org/techniques/T1070/) | Structured local records plus an independently managed collector and retention, which must be deployed. |

## Acceptance evidence

Retain the reviewed source commit and successful CI checks, branch-protection read-back, API/client registration IDs and roles, protected policy version, redacted tenant-scope denial results, controlled successful grant and recovery exercise. Record certificate-expiry monitoring and audit retention. Never publish tokens, certificates, passwords, user exports or tenant logs with this evidence.

See [Hosting](HOSTING.md), [Connect to Exchange Online](CONNECT_EXCHANGE.md), [Validation](TEST_REPORT.md) and [SECURITY.md](../SECURITY.md).
