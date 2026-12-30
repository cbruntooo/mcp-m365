# Link requests and publish verified outcomes to Jira Cloud

This optional integration supports Jira Cloud REST API v3 at an `https://SITE.atlassian.net` address. It uses a locally configured email/API token for a small operator-run deployment. Production organisations should use their approved app/OAuth identity strategy. Do not put tokens in chat, tool arguments, repository files or command history. Supply them through your local secret manager/process environment.

| Variable | Meaning |
| --- | --- |
| `JIRA_BASE_URL` | Exact HTTPS site, such as `https://example.atlassian.net`. No path or redirect. |
| `JIRA_EMAIL` | Account associated with the API token. |
| `JIRA_API_TOKEN` | API token, injected locally. |
| `JIRA_ALLOWED_PROJECTS` | Explicit comma-separated project keys, such as `IT,SERVICE`. |
| `JIRA_ENABLE_COMMENTS` | `true` to allow the explicit publication command; default is false. |

The account needs access to the selected issue and permission to add comments. The client uses the site REST API directly; API tokens requiring a different gateway URL are not supported. Nothing connects to Jira in the synthetic demo. Live mode must already be configured per [the Exchange guide](CONNECT_EXCHANGE.md).

## Workflow

```sh
uv run shared-mailbox-mcp plan finance@example.com jane@example.com \
  --permissions FullAccess SendAs --action remove \
  --reason "Mailbox-owner approved leaver request" --ticket IT-123
uv run shared-mailbox-mcp show PLAN_ID
uv run shared-mailbox-mcp approve PLAN_ID
uv run shared-mailbox-mcp apply PLAN_ID
uv run shared-mailbox-mcp jira-sync PLAN_ID
```

Replace the fictional addresses, issue key and plan ID. The request key is also accepted by both MCP planning tools as optional `ticket`. Planning validates issue identity but makes no Jira changes. The stored issue link appears in plan/audit records. Approval is still performed separately in the terminal.

`jira-sync` posts only for a linked `applied` plan whose verification is `confirmed`. Pending, failed, stale and `no_change` plans are not published. It posts the plan ID, action, permission names, completion timestamp and direct-access limitation. This is historical evidence, not a fresh assertion about current access. Issue text is never copied into the comment. The issue's configured comment visibility and notifications apply; this is a standard Jira comment, not a Jira Service Management internal-note integration.

Repeat publication after a confirmed response returns the stored comment ID without sending another comment. For `needs_review` or `sending`, look for the plan ID in Jira and consult the local audit. Do not reset publication state or rerun Exchange automatically. There is intentionally no force-retry option.

No real Jira tickets were used in automated tests or the recorded demo. Tests use mocked HTTP, including denied access, wrong issue/site identity, redirects, and uncertain publication.

[Atlassian issue-comment API](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issue-comments/)
