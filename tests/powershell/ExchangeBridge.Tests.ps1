BeforeAll {
    . "$PSScriptRoot/../../src/shared_mailbox_mcp/powershell/exchange_bridge.ps1" -LibraryOnly
    # Stubs make the actual bridge testable without the Exchange module or credentials.
    function Connect-ExchangeOnline { [CmdletBinding()] param($AppId, $Organization, $Certificate, $ShowBanner) }
    function Disconnect-ExchangeOnline { [CmdletBinding()] param([switch]$Confirm) }
    function Get-EXOMailbox { [CmdletBinding()] param($PrimarySmtpAddress, $Properties, $ResultSize) }
    function Get-EXORecipient { [CmdletBinding()] param($PrimarySmtpAddress, $Properties, $ResultSize) }
    function Get-EXOMailboxPermission { [CmdletBinding()] param($ExternalDirectoryObjectId, $User, $ResultSize) }
    function Get-EXORecipientPermission { [CmdletBinding()] param($ExternalDirectoryObjectId, $Trustee, $AccessRights, $ResultSize) }
    function Add-MailboxPermission { [CmdletBinding()] param($Identity, $User, $AccessRights, $InheritanceType, $AutoMapping, [switch]$Confirm) }
    function Add-RecipientPermission { [CmdletBinding()] param($Identity, $Trustee, $AccessRights, [switch]$Confirm) }
    function Remove-MailboxPermission { [CmdletBinding()] param($Identity, $User, $AccessRights, $InheritanceType, [switch]$Confirm) }
    function Remove-RecipientPermission { [CmdletBinding()] param($Identity, $Trustee, $AccessRights, [switch]$Confirm) }
    function Request([string]$Operation, $Expected = $null) {
        $payload = @{ operation = $Operation; mailbox = 'finance@example.com'; user = 'jane@example.com' }
        if ($Operation -in @('grant', 'remove')) {
            $payload.permissions = @('FullAccess', 'SendAs')
            $payload.expected = $Expected
        }
        Invoke-BridgeRequest ($payload | ConvertTo-Json -Depth 12 -Compress)
    }
}

Describe 'Executed Exchange PowerShell bridge with mocked external commands' {
    BeforeEach {
        $env:MAILBOX_MCP_ALLOWED_MAILBOXES = 'finance@example.com'
        $env:MAILBOX_MCP_ALLOWED_USER_DOMAINS = 'example.com'
        $env:MAILBOX_MCP_ENABLE_WRITES = 'true'
        $env:EXO_APP_ID = '33333333-3333-4333-8333-333333333333'
        $env:EXO_ORGANIZATION = 'example.onmicrosoft.com'
        $script:Full = $false
        $script:Send = $false
        $script:Deny = $false
        $script:Inherited = $false
        $script:FailSend = $false
        $script:FailLookup = $false
        Mock Import-Module {} -ParameterFilter { $Name -eq 'ExchangeOnlineManagement' }
        Mock New-BridgeCertificate {
            $cert = [pscustomobject]@{ HasPrivateKey = $true }
            $cert | Add-Member -MemberType ScriptMethod -Name Dispose -Value { }
            return $cert
        }
        Mock Connect-ExchangeOnline {}
        Mock Disconnect-ExchangeOnline {}
        Mock Get-EXOMailbox {
            if ($script:FailLookup) { throw 'secret-upstream-error' }
            [pscustomobject]@{ PrimarySmtpAddress = 'finance@example.com'; RecipientTypeDetails = 'SharedMailbox';
                ExternalDirectoryObjectId = '11111111-1111-4111-8111-111111111111';
                Guid = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'; HiddenFromAddressListsEnabled = $false }
        }
        Mock Get-EXORecipient {
            [pscustomobject]@{ PrimarySmtpAddress = 'jane@example.com'; RecipientTypeDetails = 'UserMailbox';
                ExternalDirectoryObjectId = '22222222-2222-4222-8222-222222222222';
                Guid = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb' }
        }
        Mock Get-EXOMailboxPermission {
            if ($script:Full -or $script:Deny) {
                [pscustomobject]@{ AccessRights = @('FullAccess'); Deny = $script:Deny;
                    IsInherited = $script:Inherited; User = 'jane@example.com' }
            }
        }
        Mock Get-EXORecipientPermission {
            if ($script:Send) {
                [pscustomobject]@{ AccessRights = @('SendAs'); AccessControlType = 'Allow';
                    IsInherited = $script:Inherited; Trustee = 'jane@example.com' }
            }
        }
        Mock Add-MailboxPermission { $script:Full = $true }
        Mock Add-RecipientPermission { if ($script:FailSend) { throw 'secret-upstream-error' }; $script:Send = $true }
        Mock Remove-MailboxPermission { $script:Full = $false }
        Mock Remove-RecipientPermission { if ($script:FailSend) { throw 'secret-upstream-error' }; $script:Send = $false }
    }
    It 'reads an empty state as booleans and JSON arrays' {
        $result = Request inspect
        $result.ok | Should -BeTrue
        $result.result.full_access | Should -BeFalse
        $roundtrip = $result | ConvertTo-Json -Depth 12 | ConvertFrom-Json -AsHashtable
        $roundtrip.result.denied_permissions | Should -HaveCount 0
        Should -Invoke Disconnect-ExchangeOnline -Times 1 -Exactly
    }
    It 'grants both permissions with immutable Exchange identities' {
        $before = (Request inspect).result
        $result = Request grant $before
        $result.ok | Should -BeTrue
        $result.result.added | Should -HaveCount 2
        $result.result.snapshot.full_access | Should -BeTrue
        $result.result.snapshot.send_as | Should -BeTrue
        Should -Invoke Add-MailboxPermission -Times 1 -Exactly -ParameterFilter {
            $Identity -eq 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa' -and
            $User -eq 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb' -and $AutoMapping -eq $false
        }
    }
    It 'removes both direct permissions and verifies absence' {
        $script:Full = $true; $script:Send = $true
        $result = Request remove (Request inspect).result
        $result.ok | Should -BeTrue
        $result.result.removed | Should -HaveCount 2
        $result.result.snapshot.full_access | Should -BeFalse
        $result.result.snapshot.send_as | Should -BeFalse
        Should -Invoke Remove-MailboxPermission -Times 1 -Exactly
        Should -Invoke Remove-RecipientPermission -Times 1 -Exactly
        Should -Invoke Add-MailboxPermission -Times 0 -Exactly
    }
    It 'does not repeat a removal when the direct entries are absent' {
        $result = Request remove (Request inspect).result
        $result.result.already_absent | Should -HaveCount 2
        Should -Invoke Remove-MailboxPermission -Times 0 -Exactly
    }
    It 'blocks stale plans before mutation' {
        $before = (Request inspect).result
        $script:Full = $true
        $result = Request grant $before
        $result.ok | Should -BeFalse
        $result.code | Should -Be 'stale_snapshot'
        Should -Invoke Add-MailboxPermission -Times 0 -Exactly
    }
    It 'preserves partial removal and sanitises the error' {
        $script:Full = $true; $script:Send = $true; $script:FailSend = $true
        $result = Request remove (Request inspect).result
        $result.result.removed | Should -Contain 'FullAccess'
        $result.result.errors.SendAs | Should -Be 'grant_failed'
        $result.result.snapshot.send_as | Should -BeTrue
        ($result | ConvertTo-Json -Depth 12) | Should -Not -Match 'secret-upstream-error'
    }
    It 'requires explicit write enablement for removal' {
        $before = (Request inspect).result
        $env:MAILBOX_MCP_ENABLE_WRITES = 'false'
        $result = Request remove $before
        $result.code | Should -Be 'writes_disabled'
        Should -Invoke Remove-MailboxPermission -Times 0 -Exactly
    }
    It 'blocks unlisted mailboxes before connecting' {
        $result = Invoke-BridgeRequest '{"operation":"review","mailbox":"payroll@example.com"}'
        $result.code | Should -Be 'scope_denied'
        Should -Invoke Connect-ExchangeOnline -Times 0 -Exactly
    }
    It 'lists direct entries without writes or user lookup' {
        $script:Full = $true; $script:Send = $true
        $result = Request review
        $result.ok | Should -BeTrue
        $result.result.entries | Should -HaveCount 2
        Should -Invoke Get-EXORecipient -Times 0 -Exactly
        Should -Invoke Remove-MailboxPermission -Times 0 -Exactly
    }
    It 'excludes inherited entries from direct review' {
        $script:Full = $true; $script:Inherited = $true
        (Request review).result.entries | Should -HaveCount 0
    }
    It 'never reports a lookup failure as an empty successful report' {
        $script:FailLookup = $true
        $result = Request review
        $result.ok | Should -BeFalse
        $result.code | Should -Be 'lookup_failed'
    }
    It 'rejects malformed requests before connecting' {
        foreach ($raw in @('{}', '{broken', '{"operation":"run","mailbox":"finance@example.com"}')) {
            (Invoke-BridgeRequest $raw).ok | Should -BeFalse
        }
        Should -Invoke Connect-ExchangeOnline -Times 0 -Exactly
    }
    It 'blocks a direct deny before changing permissions' {
        $script:Deny = $true
        $result = Request grant (Request inspect).result
        $result.code | Should -Be 'denied_permission'
        Should -Invoke Add-MailboxPermission -Times 0 -Exactly
    }
}
