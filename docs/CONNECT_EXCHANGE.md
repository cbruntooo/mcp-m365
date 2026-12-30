# Connect the authenticated service to Exchange Online

Version 0.2 provides an authenticated Streamable HTTP MCP service for direct **Full Access** and **Send As** grants. An administrator can preauthorise exact mailbox/delegate/permission combinations in a protected policy file. An authorised user can then ask the MCP client to plan and apply a matching change without a terminal approval step.

Live Exchange runs in an isolated Linux service account behind HTTPS. The client receives an Entra access token for the MCP API; only the backend service holds the Exchange certificate. Live stdio and the old local `inspect`, `plan`, `approve` and `apply` command path are blocked. The synthetic local demo remains available without a tenant.

The code and reference configuration do not create an Entra registration, deploy a host or establish a tested tenant connection. Complete the validation gates below before enabling writes.

## 1. Prepare a supported service host

Use Python 3.11 or newer and PowerShell 7.6 or newer on a maintained Linux host. Ubuntu 24.04 is a suitable reference target. Review and pin one ExchangeOnlineManagement release; the example configuration uses **3.10.1**. Microsoft's current matrix supports module 3.10.0+ with PowerShell 7.6+ on Ubuntu 22.04/24.04. This is a compatibility reference, not a claim that this repository has run that combination against your tenant. See the [module compatibility and release notes](https://learn.microsoft.com/en-us/powershell/exchange/exchange-online-powershell-v2?view=exchange-ps).

As a host administrator, install the selected release in a system module location which the service account cannot modify. For example, in an administrative PowerShell session:

```powershell
Install-Module ExchangeOnlineManagement -RequiredVersion 3.10.1 -Scope AllUsers
Import-Module ExchangeOnlineManagement -RequiredVersion 3.10.1
Get-Module ExchangeOnlineManagement | Select-Object Name, Version
$PSVersionTable.PSVersion
```

Follow your organisation's package approval and installation process. Set `EXO_MODULE_VERSION` to the exact installed version; the bridge uses `Import-Module -RequiredVersion` and will not silently choose another release. Set `EXO_PWSH_PATH` to the installed absolute executable path.

Install the Python package and its locked dependencies in a root-owned, non-editable environment under `/opt/mcp-m365`. The service user must be unable to modify the code, PowerShell runtime or installed modules. See [HOSTING.md](HOSTING.md) and the reference systemd unit for the account, private state and credential mounts. Windows live hosting is not supported by these POSIX permission checks.

## 2. Register the MCP API and its clients

Keep these identities separate:

| Identity | Purpose | Service setting |
| --- | --- | --- |
| MCP resource API app | Audience for signed-in callers' access tokens. | `MAILBOX_MCP_AUTH_AUDIENCE` |
| Approved OAuth client app(s) | Your MCP client and, optionally, the separate review client. | `MAILBOX_MCP_AUTH_CLIENT_IDS` |
| Exchange backend app | Certificate authentication for the fixed Exchange commands. | `EXO_APP_ID` |
| Signed-in user | The person requesting or applying a change. | Tenant object ID in the policy actor lists. |

In the intended Entra tenant, register a single-tenant MCP resource API. Set its Application ID URI to `api://API_APPLICATION_ID`, expose the delegated scope `Mailbox.Access`, and configure admin consent according to your tenant policy. Configure the resource's `api.requestedAccessTokenVersion` as `2` in the Microsoft Graph manifest format. The backend accepts v2 access tokens. See Microsoft's [expose an API guide](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-configure-app-expose-web-apis) and [access-token version setting](https://learn.microsoft.com/en-us/graph/api/resources/apiapplication?view=graph-rest-1.0).

Define these enabled app roles on the API, with **Users/Groups** as the allowed member type. Assign them to the intended users through the API's Enterprise Application:

| User function | App roles | Policy membership |
| --- | --- | --- |
| Routine ask-and-do operator | `M365.Read`, `M365.Request`, `M365.Apply` | `requesters` and `executors` for each permitted mailbox. |
| Optional independent reviewer/recovery operator | `M365.Read`, `M365.Approve` | `approvers` for each permitted mailbox. |
| Read-only operator | `M365.Read` | At least one actor list for the permitted mailbox. |

The role claim is only one check: the mailbox-specific policy must also permit the user's immutable tenant object ID. Use the Object ID of the user in this tenant, not their email address, display name, app registration ID or home-tenant ID. Microsoft's [app role documentation](https://learn.microsoft.com/en-us/entra/identity-platform/howto-add-app-roles-in-apps) describes role definitions and user/group assignments.

Register the approved MCP client as a public desktop OAuth application, without a client secret. Add delegated permission to `api://API_APPLICATION_ID/Mailbox.Access`, grant the intended consent, and register the exact redirect used by that client. Put its Application/client ID in `MAILBOX_MCP_AUTH_CLIENT_IDS`. For the supplied OpenCode example, the native redirect is `http://localhost:19876/callback`; see the [README](../README.md) for the matching client configuration and refresh scope. The optional interactive review CLI uses an approved public desktop client with a loopback redirect compatible with MSAL's interactive sign-in; allowlist its client ID as well if it is a separate registration.

The service verifies the token's signature, issuer, tenant, API audience, time claims, approved client ID, delegated scope and role claims. It requires a delegated access token for this API. An ID token, a Microsoft Graph token, an application-only caller token or an unapproved OAuth client is rejected. The backend does not issue caller tokens, dynamically register clients or forward the caller's token to Exchange. Client OAuth support must be tested with your actual client.

## 3. Provision the Exchange backend identity and tenant scope

Have a tenant administrator create a separate single-tenant app for the backend, add **Office 365 Exchange Online → Application → Exchange.ManageAsApp**, grant admin consent and upload the public part of an approved certificate. Protect the private PFX and password on the service host. Use the tenant's primary `.onmicrosoft.com` domain for `EXO_ORGANIZATION`. Follow Microsoft's [certificate app-only authentication guidance](https://learn.microsoft.com/en-us/powershell/exchange/app-only-auth-powershell-v2?view=exchange-ps).

Configure custom Exchange roles and a recipient write scope limited to the chosen shared mailboxes. The fixed bridge uses:

| Operation | Commands |
| --- | --- |
| Resolve exact identities and direct grants | `Get-EXOMailbox`, `Get-EXORecipient`, `Get-EXOMailboxPermission`, `Get-EXORecipientPermission`. |
| Add the two supported grant types | `Add-MailboxPermission`, `Add-RecipientPermission`. |
| Connect, verify session identity and disconnect | `Connect-ExchangeOnline`, `Get-ConnectionInformation`, `Disconnect-ExchangeOnline`. |

The `Get-EXO*` functions depend on underlying Exchange read permissions; a matching module function name does not establish that a custom role contains the required capability. An Exchange administrator should identify the parent roles with `Get-ManagementRole -Cmdlet Add-MailboxPermission` and `Get-ManagementRole -Cmdlet Add-RecipientPermission`, create reduced child roles, and assign them through a scoped role group. See [Get-ManagementRole](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/get-managementrole?view=exchange-ps), [New-ManagementRole](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/new-managementrole?view=exchange-ps), [New-ManagementScope](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/new-managementscope?view=exchange-ps) and [New-RoleGroup](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/new-rolegroup?view=exchange-ps).

Register the app's service principal in Exchange, using the Object ID from **Enterprise applications**, then add that principal to the custom role group. The app registration's Object ID is a different value. Follow the [custom-role-group setup](https://learn.microsoft.com/en-us/powershell/exchange/app-only-auth-powershell-v2?view=exchange-ps#option-2-assign-custom-role-groups-to-the-application-using-service-principals). Avoid additional broad directory or Exchange role assignments: permissions combine and can defeat the intended recipient restriction.

After connecting, the bridge requires exactly one active certificate-authenticated connection. Its `TenantID` must equal `MAILBOX_MCP_AUTH_TENANT_ID` and its `AppId` must equal `EXO_APP_ID` before any recipient lookup or grant. [Get-ConnectionInformation](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/get-connectioninformation?view=exchange-ps) reads connection metadata from the current PowerShell instance; no additional tenant administrator role is needed merely to inspect that local connection metadata. Missing, ambiguous or mismatched metadata fails closed.

**A tested Exchange recipient write scope is a release gate.** The application policy limits ordinary MCP calls, while Exchange RBAC limits what a stolen backend credential could do. Verify both add commands are denied outside the selected target scope in an approved test tenant. Do not infer this from one successful in-scope read or from the configuration screen.

## 4. Install an explicit policy for routine changes

Start from [policy.example.json](../examples/policy.example.json), replace every ID/address and have the service owner review it. Its exact schema is:

```json
{
  "tenant_id": "11111111-1111-4111-8111-111111111111",
  "mailboxes": {
    "finance@example.com": {
      "delegates": {"jane@example.com": ["FullAccess", "SendAs"]},
      "requesters": ["22222222-2222-4222-8222-222222222222"],
      "executors": ["22222222-2222-4222-8222-222222222222"],
      "approvers": ["33333333-3333-4333-8333-333333333333"],
      "approval_mode": "policy"
    }
  }
}
```

`approval_mode: "policy"` preauthorises the listed grant combinations. The routine operator needs both the request and apply roles and both policy memberships. Planning records an explicit policy approval; the client can then call `apply_change_plan` during the same conversation. A request outside the configured mailbox, delegate, rights or actor lists is denied. This mode does not represent a human having reviewed each individual plan.

For a mailbox that requires a separate person to review each change, set `approval_mode: "review"`. An authorised approver with a different object ID must review the exact plan and submit its `plan_digest` through the authenticated review endpoint. See the optional [authenticated review client](HOSTING.md#optional-authenticated-review-and-reconciliation-client) for the `approve-remote` command and registration requirements. The old local approval command cannot approve live work.

Keep a named recovery approver even for policy mode: a completed partial or uncertain attempt in `needs_review` requires inspection and authenticated reconciliation before another grant can target the same mailbox/delegate pair. An orphaned `applying` plan requires separate offline recovery as described in the hosting runbook. This recovery role is separate from routine approval.

The policy uses exact primary SMTP addresses and individual user object IDs. It has no wildcard delegates, arbitrary commands or role inheritance. Install it as a private file, preferably a root-owned source copied into the service by `LoadCredential=`. The public example itself is deliberately unsuitable as a live credential-policy path. A changed policy requires a controlled restart and fresh plans; existing plans are bound to the policy fingerprint and deployment context.

## 5. Configure only the isolated service

Set these values on the host service. Do not export them into OpenCode, another AI process or an end-user shell that the client can execute commands in.

| Variable | Required value or purpose |
| --- | --- |
| `MAILBOX_MCP_MODE` | `exchange`. |
| `MAILBOX_MCP_ENABLE_WRITES` | Start with `false`; use `true` only after validation. |
| `MAILBOX_MCP_AUTH_TENANT_ID` | The single allowed tenant GUID; must match the policy and connected Exchange tenant. |
| `MAILBOX_MCP_AUTH_AUDIENCE` | MCP API Application/client ID GUID. |
| `MAILBOX_MCP_AUTH_CLIENT_IDS` | Comma-separated approved caller OAuth Application/client IDs. |
| `MAILBOX_MCP_PUBLIC_URL` | Exact externally reachable `https://host/mcp` URL, without a trailing slash, query or fragment. |
| `MAILBOX_MCP_BIND_HOST` / `MAILBOX_MCP_PORT` | Loopback `127.0.0.1` and `8000` in the reference deployment. |
| `MAILBOX_MCP_ALLOWED_MAILBOXES` | Explicit comma-separated primary SMTP mailbox addresses present in the policy. |
| `MAILBOX_MCP_ALLOWED_USER_DOMAINS` | Explicit delegate domains; no wildcard or implicit subdomains. |
| `MAILBOX_MCP_POLICY_FILE` | Private policy path readable by the worker and controlled by the service owner. |
| `MAILBOX_MCP_STATE_DIR` | Private persistent absolute directory, `/var/lib/mcp-m365` in the reference unit. |
| `EXO_ORGANIZATION` / `EXO_APP_ID` | Tenant `.onmicrosoft.com` domain and dedicated Exchange backend client ID. |
| `EXO_CERTIFICATE_PATH` | Private regular `.pfx` or `.p12` file with the certificate and private key. |
| `EXO_CERTIFICATE_PASSWORD_FILE` | Private UTF-8 password file; one final newline is allowed. |
| `EXO_MODULE_VERSION` | Exact reviewed installed version, such as `3.10.1`. |
| `EXO_PWSH_PATH` | Absolute installed `pwsh` path. |
| `EXO_TIMEOUT_SECONDS` | Optional invocation timeout, 10–300 seconds; default 120. |

The runtime rejects the old `EXO_CERTIFICATE_PASSWORD` environment variable. Credential files must be regular files owned by the worker or root, with no group/other access, no symlink components and no extra hard links. Parent paths must be trusted and not writable by other users. State directories must already be private or be created privately; the service will not conceal unsafe existing permissions by automatically changing them.

The PFX is loaded as an `X509Certificate2` object for `Connect-ExchangeOnline -Certificate`; it does not depend on a Windows certificate store. Managed identity and sovereign-cloud endpoints are not implemented. Review Microsoft's [connection parameters](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/connect-exchangeonline?view=exchange-ps) when provisioning the certificate.

## 6. Validate through the authenticated MCP endpoint

Keep writes disabled and use a designated test mailbox/delegate pair. Confirm the installed runtime/module versions and record the deployment/policy version with the test results.

1. Sign in using the approved MCP client, request the API's delegated scope and call `server_status`. Check the backend is Exchange and that only your allowed mailbox scope is returned.
2. Inspect direct permissions. Confirm the returned exact primary SMTP identities, immutable object IDs and expected mailbox types. Only `SharedMailbox` targets and individual `UserMailbox` delegates are supported. Aliases or UPNs differing from primary SMTP are rejected.
3. Create a matching plan. In policy mode, confirm it records policy approval and a bounded expiry. Applying while writes are disabled must fail without a grant.
4. Check rejection of an unapproved caller/client, wrong tenant/audience, absent role, an out-of-policy delegate/right and a mailbox outside the service allowlist. Use test accounts and tenant-approved validation fixtures; do not put access tokens into issue reports or logs.
5. Independently validate the backend app's Exchange recipient write scope for **both** grant commands, including an out-of-scope negative test. Record the connected tenant/app metadata and required read-command availability. A passing local mock test cannot establish these tenant controls.

After these checks, enable writes in the protected service configuration, restart and create a fresh plan. Ask the client to plan and apply the selected grant. In policy mode there is no terminal approval step. Inspect the result and actual Exchange permissions afterwards. In review mode, obtain the independent authenticated approval before applying.

New Full Access grants use `AutoMapping=false`; existing automapping is not changed. Permission entries do not prove that every Outlook/client or message-delivery path has propagated. See Microsoft's [Full Access](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-mailboxpermission?view=exchange-ps) and [Send As](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-recipientpermission?view=exchange-ps) cmdlet references.

## Recovery and ongoing operation

The service adds missing direct grants only. It does not calculate effective access through groups, remove existing grants or roll back a partial outcome. A timeout, lost response or failed post-check can leave the actual result uncertain. Do not repeatedly submit a new plan; inspect actual access, preserve the audit trail and use the authenticated reconciliation workflow for a completed attempt in `needs_review`. A plan in `applying` cannot be unlocked through that endpoint, even after a crash and restart. No supported orphaned-apply recovery command exists in this release; follow the [offline recovery limitation](HOSTING.md#audit-limits-and-recovery) and involve the maintainer while keeping the affected target blocked.

Stopping the service or disabling writes does not revoke permissions already granted. An authorised Exchange administrator must remove unwanted grants manually using the appropriate [Remove-MailboxPermission](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/remove-mailboxpermission?view=exchange-ps) and [Remove-RecipientPermission](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/remove-recipientpermission?view=exchange-ps) operations, checking exactly what was added first.

Keep one service process per SQLite deployment. Each Exchange call starts a fresh PowerShell process; concurrency, input, output and time limits deliberately bound that work. Follow the [hosting runbook](HOSTING.md) for independent audit retention, backup, credential rotation and the limits that still require operational validation.
