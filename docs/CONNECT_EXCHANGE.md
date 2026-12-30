# Connect to Exchange Online

The demo runs without a tenant. This guide configures the included adapter for a Microsoft 365 commercial tenant with Exchange Online. Tenant authentication, role assignments and real mailbox operations still need validation in your own environment.

The adapter grants and removes **direct Full Access and Send As** permissions for individual user mailboxes, and can report direct permission entries on selected shared mailboxes. It uses Exchange Online PowerShell and app certificate authentication.

## 1. Install the local prerequisites

Use Python 3.11 or newer and `uv` for the Python project. For a new Exchange setup, use **PowerShell 7.6 or newer with a compatible current ExchangeOnlineManagement module**.

Microsoft's current matrix requires PowerShell 7.6+ for ExchangeOnlineManagement 3.10.0+. Earlier supported module/OS combinations have different requirements; check the [module compatibility matrix](https://learn.microsoft.com/en-us/powershell/exchange/exchange-online-powershell-v2?view=exchange-ps) for your operating system.

Open PowerShell and install the module for your account:

```powershell
Install-Module -Name ExchangeOnlineManagement -Scope CurrentUser
Import-Module ExchangeOnlineManagement
Get-Module ExchangeOnlineManagement | Select-Object Name, Version
$PSVersionTable.PSVersion
```

The executable must be available as `pwsh`, or set `EXO_PWSH_PATH` to its absolute path. Follow your organisation's PowerShell execution policy and module-installation process.

## 2. Provision an application identity

Have a tenant administrator configure a dedicated application for this project:

1. Create a single-tenant Entra app registration and note its Application/client ID.
2. Add the **Office 365 Exchange Online → Application → Exchange.ManageAsApp** permission and grant admin consent.
3. Associate an approved authentication certificate with the app. Upload its public certificate in Entra; keep the private-key PFX available only to the local runtime account.
4. Configure the app's Exchange command permissions using a custom role group and appropriate recipient write scope.

Use the tenant's primary `.onmicrosoft.com` domain for `EXO_ORGANIZATION`.

Microsoft documents the [app-only setup](https://learn.microsoft.com/en-us/powershell/exchange/app-only-auth-powershell-v2?view=exchange-ps), including its certificate requirements. Use its supported certificate procedure; the Python project does not generate credentials or register applications.

## 3. Give the application the required Exchange commands

Prefer a custom Exchange role group containing the required commands, with a recipient write scope limited to your intended shared mailboxes. The application needs read access sufficient to resolve the mailbox and delegate and inspect the relevant grants, plus the specific add/remove commands for the operations you enable.

| Operation | Required Exchange capability |
| --- | --- |
| Resolve the mailbox | Read mailbox identity, type, primary SMTP address and hidden-from-address-lists status. |
| Resolve the delegate | Read recipient identity, type and primary SMTP address. |
| Inspect grants | Read mailbox Full Access permissions and recipient Send As permissions. |
| Grant Full Access | `Add-MailboxPermission`. |
| Grant Send As | `Add-RecipientPermission`. |
| Remove Full Access | `Remove-MailboxPermission`. |
| Remove Send As | `Remove-RecipientPermission`. |

The implemented read commands are `Get-EXOMailbox`, `Get-EXORecipient`, `Get-EXOMailboxPermission` and `Get-EXORecipientPermission`. When configuring RBAC, check their underlying Exchange read capabilities as well as the selected add/remove commands; the `Get-EXO*` names are module commands rather than a reason to assume a matching custom role already exists.

The bridge script is the authoritative inventory of the commands used by this version. Your Exchange administrator can identify role membership using commands such as:

```powershell
Get-ManagementRole -Cmdlet Add-MailboxPermission
Get-ManagementRole -Cmdlet Add-RecipientPermission
Get-ManagementRole -Cmdlet Remove-MailboxPermission
Get-ManagementRole -Cmdlet Remove-RecipientPermission
```

Then create reduced custom roles and a role group with the chosen recipient write scope. See [Get-ManagementRole](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/get-managementrole?view=exchange-ps) and [New-RoleGroup](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/new-rolegroup?view=exchange-ps).

Register the tenant's application service principal in Exchange and add it to that role group. The following template assumes an administrator is already connected to Exchange and that the custom role group has been created:

```powershell
$MailboxMcpClientId = 'APPLICATION-CLIENT-ID'
$MailboxMcpEnterpriseObjectId = 'ENTERPRISE-APPLICATION-OBJECT-ID'
$MailboxMcpRoleGroup = 'Shared Mailbox MCP Operators'

New-ServicePrincipal `
    -AppId $MailboxMcpClientId `
    -ObjectId $MailboxMcpEnterpriseObjectId `
    -DisplayName 'Shared Mailbox MCP'

$MailboxMcpServicePrincipal = Get-ServicePrincipal -Identity $MailboxMcpEnterpriseObjectId
Add-RoleGroupMember -Identity $MailboxMcpRoleGroup -Member $MailboxMcpServicePrincipal.Identity
```

Use the Object ID from **Enterprise applications**, not the Object ID of the app registration. Skip creation if the service principal already exists.

Built-in Entra administrator roles cannot be limited by an Exchange custom write scope, and role grants combine. A broad administrator role assigned alongside the custom group can therefore defeat the intended restriction. This project's configured mailbox allowlist is an additional application check; Exchange RBAC is the tenant-side restriction. Microsoft's [custom-role-group guidance](https://learn.microsoft.com/en-us/powershell/exchange/app-only-auth-powershell-v2?view=exchange-ps#option-2-assign-custom-role-groups-to-the-application-using-service-principals) explains the service-principal approach.

## 4. Configure the runtime

Set these variables in the environment that launches OpenCode and the approval CLI:

| Variable | Example or meaning |
| --- | --- |
| `MAILBOX_MCP_MODE` | `exchange` |
| `MAILBOX_MCP_ENABLE_WRITES` | Start with `false`. |
| `MAILBOX_MCP_ALLOWED_MAILBOXES` | `finance@your-domain.example` |
| `MAILBOX_MCP_ALLOWED_USER_DOMAINS` | `your-domain.example` |
| `MAILBOX_MCP_STATE_DIR` | A private absolute directory used by both the server and CLI. |
| `EXO_ORGANIZATION` | `your-tenant.onmicrosoft.com` |
| `EXO_APP_ID` | Application/client ID from the app registration. |
| `EXO_CERTIFICATE_PATH` | Absolute path to the approved private-key PFX. |
| `EXO_CERTIFICATE_PASSWORD` | Password for that PFX, supplied from your local secret-management process. |
| `EXO_PWSH_PATH` | Optional absolute path to `pwsh`. |
| `EXO_TIMEOUT_SECONDS` | Optional timeout, default `120`. |

The bridge loads the PFX as an `X509Certificate2` object and passes that object through `Connect-ExchangeOnline -Certificate`. It does not depend on a Windows certificate thumbprint store. Use a password-protected PFX and provide its password through your local secret-management process. See the [connection parameter reference](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/connect-exchangeonline?view=exchange-ps).

The adapter does not need a Microsoft Graph `Mail.Send` permission. That permission allows a Graph application to send mail and is separate from assigning a user's Exchange delegate permissions.

For a local PowerShell terminal, non-secret values can be set like this:

```powershell
$env:MAILBOX_MCP_MODE = 'exchange'
$env:MAILBOX_MCP_ENABLE_WRITES = 'false'
$env:MAILBOX_MCP_ALLOWED_MAILBOXES = 'finance@your-domain.example'
$env:MAILBOX_MCP_ALLOWED_USER_DOMAINS = 'your-domain.example'
$env:EXO_ORGANIZATION = 'your-tenant.onmicrosoft.com'
$env:EXO_APP_ID = 'APPLICATION-CLIENT-ID'
$env:EXO_CERTIFICATE_PATH = '/absolute/path/to/mailbox-mcp.pfx'
```

Use the appropriate path syntax for your computer and replace every example value. Supply the certificate password through your chosen secret mechanism before starting the client. Keep the PFX and password out of chat, project configuration and source control.

OpenCode processes inherit their parent's environment. If you change the variables after launching OpenCode, restart the relevant MCP process so it receives the new values. The example OpenCode files explicitly select demo mode; change that setting to `exchange` when using this guide.

## 5. Validate a read and a plan

Keep live writes disabled while validating the connection. In OpenCode, ask:

> Use server_status and confirm that this is the Exchange backend. Inspect the direct permissions for USER_EMAIL on SHARED_MAILBOX_EMAIL.

Check that the returned mailbox and user identities are the intended ones. Then prepare a plan for the exact permissions and review the current grants and changes.

The first version accepts only `SharedMailbox` targets and individual `UserMailbox` delegates, addressed by their exact primary SMTP addresses. An alias or sign-in UPN that differs from the primary SMTP address is rejected. It does not expand groups or calculate every path through which a user might already have access.

If a read fails, check the certificate, tenant domain, service-principal identity and assigned Exchange read commands. A successful connection alone does not establish that every required cmdlet is authorised.

## 6. Enable the first approved change

When the read and plan match your intended test, set `MAILBOX_MCP_ENABLE_WRITES=true` for the runtime. Restart its MCP process and prepare a fresh plan. In a terminal using the same mode and state directory:

```sh
uv run shared-mailbox-mcp approve PLAN_ID
```

Review the printed plan and confirm. Ask the client to call `apply_change_plan` for that ID, then inspect the permissions again.

The adapter rechecks the resolved identities and permission state. It calls `Add-MailboxPermission` for Full Access and `Add-RecipientPermission` for Send As. New Full Access grants use `AutoMapping=false`; adding a grant does not reconfigure existing automapping. See the [Full Access cmdlet](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-mailboxpermission?view=exchange-ps) and [Send As cmdlet](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-recipientpermission?view=exchange-ps).

Allow for Exchange propagation and check the user's client experience separately. Seeing a permission entry is not an end-to-end Outlook or message-delivery test.

## Operational limits of this version

- Each Exchange invocation opens a PowerShell connection; initial calls may take time. This is a local prototype, not a pooled production service.
- Plans are tied to the configured backend and captured identities. Recreate expired or stale plans.
- A partial or uncertain outcome needs inspection. The adapter does not automatically retry a write or remove a successful grant to compensate for another failed grant.
- The local approval record is useful for review, but a program with the same account's shell/filesystem access can also invoke the approval CLI. Enterprise approvals need an independently enforced identity/workflow boundary.
- This version does not configure sovereign-cloud endpoints, managed identity, delegated interactive authentication or remote multi-user hosting.

Record your validated PowerShell/module versions and test-tenant outcome before using the same configuration for routine work.


## Validate removal and reports

Keep reporting read-only initially:

```sh
uv run shared-mailbox-mcp review finance@your-domain.example --format json
```

Reports list all direct trustees on the allowed mailbox, including groups/system identities; the delegate-domain allowlist restricts individual changes rather than filtering this report. Verify a known direct grant, an empty mailbox, and a permission-read failure in a test tenant. A failed report must not look like a successful empty result.

For a deliberate test removal, enable the relevant `Remove-MailboxPermission` and `Remove-RecipientPermission` commands in the app's scoped Exchange roles. Use an exact test user and mailbox, inspect the existing permissions, and create a separate removal plan:

```sh
uv run shared-mailbox-mcp plan finance@your-domain.example test-user@your-domain.example --action remove --permissions FullAccess SendAs --reason "Approved lab validation"
uv run shared-mailbox-mcp approve PLAN_ID
uv run shared-mailbox-mcp apply PLAN_ID
uv run shared-mailbox-mcp inspect finance@your-domain.example test-user@your-domain.example
```

Removal does not expand groups or prove the user has no effective access. An existing Full Access grant may have been configured with automapping; Outlook propagation remains a separate client-side check. Preserve unrelated permissions and inspect any partial/uncertain result before further action.
