# Implementation references

Official documentation checked on **22 December 2026**. Product documentation changes over time; retain the package version pin and review the live setup against your tenant's requirements.

## Microsoft 365 and Exchange

| Source | Used for |
| --- | --- |
| [Manage permissions for recipients in Exchange Online](https://learn.microsoft.com/en-us/exchange/recipients-in-exchange-online/manage-permissions-for-recipients) | Full Access, Send As and Send on Behalf semantics; mailbox delegation and automapping. |
| [App-only authentication for Exchange Online PowerShell](https://learn.microsoft.com/en-us/powershell/exchange/app-only-auth-powershell-v2?view=exchange-ps) | Application permission, certificate authentication, organisation domain and Exchange custom role groups for service principals. |
| [Connect-ExchangeOnline](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/connect-exchangeonline?view=exchange-ps) | Certificate-object authentication used by the bridge. |
| [Exchange Online PowerShell module](https://learn.microsoft.com/en-us/powershell/exchange/exchange-online-powershell-v2?view=exchange-ps) | Module installation and supported PowerShell/OS combinations. |
| [Add-MailboxPermission](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-mailboxpermission?view=exchange-ps) | Direct Full Access grants and the AutoMapping parameter. |
| [Add-RecipientPermission](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/add-recipientpermission?view=exchange-ps) | Direct Send As grants. |
| [Get-ManagementRole](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/get-managementrole?view=exchange-ps) | Finding the roles containing a required Exchange command. |
| [New-RoleGroup](https://learn.microsoft.com/en-us/powershell/module/exchangepowershell/new-rolegroup?view=exchange-ps) | Custom role-group and recipient write-scope parameters. |
| [Microsoft Graph permissions reference](https://learn.microsoft.com/en-us/graph/permissions-reference) | Distinguishing an application's mail API permissions from a user's mailbox delegation. |

## MCP and development tools

| Source | Used for |
| --- | --- |
| [Official MCP Python SDK repository](https://github.com/modelcontextprotocol/python-sdk) | The official SDK; this project pins the installed and tested v1 package to `mcp==1.29.0`. |
| [Current MCP Python SDK documentation](https://py.sdk.modelcontextprotocol.io/) | Current documentation is for v2; do not mix its import examples with the pinned v1 dependency. |
| [OpenCode MCP servers](https://opencode.ai/docs/mcp-servers/) | Local stdio connections and the current V2 `mcp.servers` configuration format. |
| [uv installation](https://docs.astral.sh/uv/getting-started/installation/) | Installing the Python environment/package runner on the user's operating system. |

## What is verified by this project and what is not

Local tests exercise the demo workflow, configuration and input boundaries, mocked Exchange subprocess behavior and MCP protocol integration. They do not establish that a particular tenant permits the configured app to execute the required commands.

The Exchange adapter follows documented cmdlets and authentication mechanisms. A tenant administrator must provision the app, authorise its commands and validate the live connection. No real tenant access or mailbox change was performed while creating this project.
