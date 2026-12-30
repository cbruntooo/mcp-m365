# Architecture and trust boundaries

```mermaid
flowchart TD
    Client["Local MCP client"] --> Server["Typed MCP tools"]
    CLI["Operator CLI"] --> Service["Plan and review service"]
    Server --> Service
    Service --> Store["SQLite plans and audit"]
    Service --> Adapter["Exchange adapter"]
    Adapter --> Bridge["Fixed PowerShell bridge"]
    Bridge --> Exchange["Exchange Online"]
    Service --> Jira["Optional Jira Cloud client"]
```

The MCP client can inspect, prepare grants/removals, review direct permissions and apply approved plans. It cannot approve or publish Jira comments through an MCP tool. The CLI exposes those two explicit operator actions.

## Access-change lifecycle

```mermaid
stateDiagram-v2
    [*] --> pending: plan requires changes
    pending --> approved: local approval
    approved --> applying: transactional claim
    applying --> applied: desired direct state verified
    applying --> stale: pre-change state differs
    applying --> needs_review: failed or uncertain outcome
    pending --> expired: lifetime elapsed
    approved --> expired: lifetime elapsed
```

A request already at its desired direct state produces `no_change`. A completed plan returns its stored result on replay; it is not a fresh access check. The plan contains the action, exact identities, requested permissions, original snapshot, expiry, reason and optional validated Jira issue identity. Old plans without an action retain their original grant semantics.

Before mutation, the service verifies backend/tenant/app/allowlist context and current state. The bridge resolves and checks identities again, uses Exchange GUIDs for mutations, and returns a post-change snapshot. Full Access and Send As are separate operations, not an atomic transaction. Partial results and timeouts require manual review; no automatic rollback or blind mutation retry occurs.

## Review reports

Review only accepts exact allowed shared mailboxes, up to 20 per request. It lists direct Full Access and Send As allow/deny entries, including groups, system identities and unresolved trustee identifiers. It does not expand groups, infer effective access, or treat a missing direct entry as proof of no access. User-domain allowlists govern individual mutations; review deliberately lists all trustees on an allowed mailbox. Empty results are explicit. A failed or oversized lookup fails the report rather than quietly omitting a mailbox. CSV fields are protected against formula interpretation and CLI-created reports use restrictive permissions on POSIX.

## Jira

Optional Jira Cloud support validates a project-allowlisted key and captures its immutable issue ID/site while planning. It never consumes descriptions as instructions or treats a ticket as approval. After a verified change, the operator explicitly invokes `jira-sync`. The integration rechecks the issue identity, posts an ADF comment to its immutable ID and records the comment ID locally. It does not include request text, mailbox addresses or tenant details in comments.

Publication is claimed in SQLite before HTTP. A timeout, crash or ambiguous response blocks automatic retries; inspect the issue for the plan ID and reconcile manually. This is conservative local duplicate prevention, not globally exactly-once delivery. Jira failures never rerun Exchange changes. No automatic issue transitions or assignments are made.

## Limits

- Local approval and audit are a trusted-operator workflow, not isolation from another process with the same account's shell/filesystem access.
- Exchange RBAC remains the service-side authority. Application allowlists do not replace tenant permissions.
- Audit records are local and mutable by the host account; use central append-only logging for an organisational service.
- Hidden mailboxes, direct denies and non-UserMailbox delegates remain outside automatic change scope.
- No hosted HTTP transport, group expansion or mail-content access is implemented.
- Mocked tests do not establish tenant consent, RBAC, module property types, propagation or actual Outlook access.
