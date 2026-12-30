#requires -Version 7.2
<#
Fixed Exchange Online bridge. Requests are JSON on stdin; no caller-supplied
PowerShell is accepted. The parent process keeps this script's stdout private.
Only one sanitised result envelope is returned to Python.

Uses supported Get-EXO* / Add-* cmdlets and certificate app-only authentication.
This implements direct grants only, not an effective-access/group expansion.
#>
param([switch]$LibraryOnly)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
$InformationPreference = 'SilentlyContinue'
$VerbosePreference = 'SilentlyContinue'
$DebugPreference = 'SilentlyContinue'
$script:FailureCode = 'bridge_failed'
$connected = $false
$certificate = $null
$response = $null

function Stop-Bridge([string]$Code) {
    $script:FailureCode = $Code
    throw [System.InvalidOperationException]::new($Code)
}

function Assert-Email([object]$Value) {
    if ($Value -isnot [string] -or $Value.Length -gt 254 -or
        $Value -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._%+\-]*@[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]*[A-Za-z0-9])?)+$') {
        Stop-Bridge 'invalid_request'
    }
    return $Value.ToLowerInvariant()
}

function Assert-Scope([string]$Mailbox, [string]$UserAddress, [bool]$Write) {
    $mailboxes = @(([string]$env:MAILBOX_MCP_ALLOWED_MAILBOXES).Split(',') | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
    $domains = @(([string]$env:MAILBOX_MCP_ALLOWED_USER_DOMAINS).Split(',') | ForEach-Object { $_.Trim().ToLowerInvariant() } | Where-Object { $_ })
    if ($mailboxes.Count -eq 0 -or $domains.Count -eq 0 -or
        $mailboxes -notcontains $Mailbox -or $domains -notcontains $UserAddress.Split('@')[-1]) {
        Stop-Bridge 'scope_denied'
    }
    if ($Write -and ([string]$env:MAILBOX_MCP_ENABLE_WRITES).Trim().ToLowerInvariant() -cne 'true') {
        Stop-Bridge 'writes_disabled'
    }
}

function Get-RequiredBoolean([object]$Object, [string]$Property) {
    $member = $Object.PSObject.Properties[$Property]
    if ($null -eq $member -or $member.Value -isnot [bool]) {
        Stop-Bridge 'invalid_snapshot'
    }
    return [bool]$member.Value
}

function Get-RequiredGuid([object]$Value) {
    $parsed = [guid]::Empty
    if (-not [guid]::TryParse([string]$Value, [ref]$parsed) -or $parsed -eq [guid]::Empty) {
        Stop-Bridge 'invalid_snapshot'
    }
    return $parsed.ToString()
}

function Get-ResolvedState([string]$Mailbox, [string]$UserAddress) {
    $script:FailureCode = 'lookup_failed'
    # PrimarySmtpAddress never accepts an empty/name-only/ambiguous identity.
    # Verify cardinality and the returned address before reading permissions.
    $mailboxResults = @(Get-EXOMailbox -PrimarySmtpAddress $Mailbox -Properties @(
        'PrimarySmtpAddress', 'ExternalDirectoryObjectId', 'Guid',
        'RecipientTypeDetails', 'HiddenFromAddressListsEnabled'
    ) -ResultSize 2 -ErrorAction Stop)
    $userResults = @(Get-EXORecipient -PrimarySmtpAddress $UserAddress -Properties @(
        'PrimarySmtpAddress', 'ExternalDirectoryObjectId', 'Guid', 'RecipientTypeDetails'
    ) -ResultSize 2 -ErrorAction Stop)
    if ($mailboxResults.Count -ne 1 -or $userResults.Count -ne 1) { Stop-Bridge 'ambiguous_identity' }
    $mailboxObject = $mailboxResults[0]
    $userObject = $userResults[0]
    if (([string]$mailboxObject.PrimarySmtpAddress).ToLowerInvariant() -cne $Mailbox -or
        ([string]$userObject.PrimarySmtpAddress).ToLowerInvariant() -cne $UserAddress) {
        Stop-Bridge 'ambiguous_identity'
    }
    if ([string]$mailboxObject.RecipientTypeDetails -cne 'SharedMailbox' -or
        [string]$userObject.RecipientTypeDetails -cne 'UserMailbox') {
        Stop-Bridge 'unsupported_target'
    }
    $mailboxId = Get-RequiredGuid $mailboxObject.ExternalDirectoryObjectId
    $userId = Get-RequiredGuid $userObject.ExternalDirectoryObjectId
    # Native Exchange GUIDs are accepted by the mutation cmdlets and avoid
    # retargeting a grant if an SMTP address is reassigned during the request.
    $mailboxGuid = Get-RequiredGuid $mailboxObject.Guid
    $userGuid = Get-RequiredGuid $userObject.Guid
    $hidden = Get-RequiredBoolean $mailboxObject 'HiddenFromAddressListsEnabled'

    $script:FailureCode = 'lookup_failed'
    $fullRows = @(Get-EXOMailboxPermission -ExternalDirectoryObjectId $mailboxId -User $userGuid -ResultSize Unlimited -ErrorAction Stop)
    $sendRows = @(Get-EXORecipientPermission -ExternalDirectoryObjectId $mailboxId -Trustee $userGuid -AccessRights SendAs -ResultSize Unlimited -ErrorAction Stop)
    $fullAccess = $false
    $sendAs = $false
    $denied = [System.Collections.Generic.List[string]]::new()
    foreach ($row in $fullRows) {
        $rights = @($row.AccessRights | ForEach-Object { [string]$_ })
        if ($rights -notcontains 'FullAccess') { continue }
        $isDenied = Get-RequiredBoolean $row 'Deny'
        $isInherited = Get-RequiredBoolean $row 'IsInherited'
        if ($isDenied) { $denied.Add('FullAccess') }
        elseif (-not $isInherited) { $fullAccess = $true }
    }
    foreach ($row in $sendRows) {
        $rights = @($row.AccessRights | ForEach-Object { [string]$_ })
        if ($rights -notcontains 'SendAs') { continue }
        $isInherited = Get-RequiredBoolean $row 'IsInherited'
        $accessType = [string]$row.AccessControlType
        if ($accessType -eq 'Deny') { $denied.Add('SendAs') }
        elseif ($accessType -eq 'Allow') {
            if (-not $isInherited) { $sendAs = $true }
        }
        else { Stop-Bridge 'invalid_snapshot' }
    }
    return @{
        mailbox_guid = $mailboxGuid
        user_guid = $userGuid
        snapshot = [ordered]@{
            mailbox = $Mailbox
            mailbox_id = $mailboxId
            mailbox_type = 'SharedMailbox'
            user = $UserAddress
            user_id = $userId
            user_type = 'UserMailbox'
            full_access = $fullAccess
            send_as = $sendAs
            denied_permissions = @($denied | Sort-Object -Unique)
            hidden_from_address_lists = $hidden
            source = 'exchange'
        }
    }
}

function Assert-ExpectedSnapshot([System.Collections.IDictionary]$Current, [System.Collections.IDictionary]$Expected) {
    if ($null -eq $Expected) { Stop-Bridge 'invalid_request' }
    foreach ($key in @('mailbox', 'mailbox_id', 'mailbox_type', 'user', 'user_id', 'user_type', 'source')) {
        if (-not $Expected.Contains($key) -or $Expected[$key] -isnot [string] -or
            [string]$Current[$key] -cne [string]$Expected[$key]) { Stop-Bridge 'stale_snapshot' }
    }
    foreach ($key in @('full_access', 'send_as', 'hidden_from_address_lists')) {
        if (-not $Expected.Contains($key) -or $Expected[$key] -isnot [bool] -or
            $Current[$key] -ne $Expected[$key]) { Stop-Bridge 'stale_snapshot' }
    }
    if (-not $Expected.Contains('denied_permissions')) { Stop-Bridge 'invalid_request' }
    $expectedDenials = @($Expected.denied_permissions | Sort-Object -Unique)
    if (($expectedDenials -join ',') -cne (@($Current.denied_permissions | Sort-Object -Unique) -join ',')) {
        Stop-Bridge 'stale_snapshot'
    }
}

function New-BridgeCertificate {
    return [System.Security.Cryptography.X509Certificates.X509Certificate2]::new(
        [string]$env:EXO_CERTIFICATE_PATH,
        [string]$env:EXO_CERTIFICATE_PASSWORD,
        [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::EphemeralKeySet
    )
}

function Get-MailboxReview([string]$Mailbox) {
    $script:FailureCode = 'lookup_failed'
    $targets = @(Get-EXOMailbox -PrimarySmtpAddress $Mailbox -Properties @(
        'PrimarySmtpAddress', 'ExternalDirectoryObjectId', 'RecipientTypeDetails'
    ) -ResultSize 2 -ErrorAction Stop)
    if ($targets.Count -ne 1 -or ([string]$targets[0].PrimarySmtpAddress).ToLowerInvariant() -cne $Mailbox) {
        Stop-Bridge 'ambiguous_identity'
    }
    if ([string]$targets[0].RecipientTypeDetails -cne 'SharedMailbox') { Stop-Bridge 'unsupported_target' }
    $id = Get-RequiredGuid $targets[0].ExternalDirectoryObjectId
    $entries = [System.Collections.Generic.List[object]]::new()
    foreach ($row in @(Get-EXOMailboxPermission -ExternalDirectoryObjectId $id -ResultSize Unlimited -ErrorAction Stop)) {
        if (@($row.AccessRights | ForEach-Object { [string]$_ }) -notcontains 'FullAccess') { continue }
        if (Get-RequiredBoolean $row 'IsInherited') { continue }
        $denied = Get-RequiredBoolean $row 'Deny'
        $trustee = [string]$row.User
        if ([string]::IsNullOrWhiteSpace($trustee)) { Stop-Bridge 'invalid_snapshot' }
        $entries.Add(@{ trustee = $trustee; permission = 'FullAccess'; access_type = $(if ($denied) { 'Deny' } else { 'Allow' }) })
    }
    foreach ($row in @(Get-EXORecipientPermission -ExternalDirectoryObjectId $id -AccessRights SendAs -ResultSize Unlimited -ErrorAction Stop)) {
        if (@($row.AccessRights | ForEach-Object { [string]$_ }) -notcontains 'SendAs') { continue }
        if (Get-RequiredBoolean $row 'IsInherited') { continue }
        $trustee = [string]$row.Trustee
        $accessType = [string]$row.AccessControlType
        if ([string]::IsNullOrWhiteSpace($trustee) -or $accessType -cnotin @('Allow', 'Deny')) { Stop-Bridge 'invalid_snapshot' }
        $entries.Add(@{ trustee = $trustee; permission = 'SendAs'; access_type = $accessType })
    }
    if ($entries.Count -gt 10000) { Stop-Bridge 'invalid_snapshot' }
    return @{ mailbox = $Mailbox; mailbox_id = $id; source = 'exchange'; entries = @($entries.ToArray()) }
}

function Invoke-BridgeRequest([string]$Raw) {
$script:FailureCode = 'bridge_failed'
$connected = $false
$certificate = $null
$response = $null
try {

    if ($raw.Length -eq 0 -or $raw.Length -gt 32768) { Stop-Bridge 'invalid_request' }
    $script:FailureCode = 'invalid_request'
    $request = ConvertFrom-Json -InputObject $raw -AsHashtable -Depth 12 -ErrorAction Stop
    if ($request -isnot [System.Collections.IDictionary] -or
        -not $request.Contains('operation') -or $request.operation -cnotin @('inspect', 'grant', 'remove', 'review')) {
        Stop-Bridge 'invalid_request'
    }
    $mailbox = Assert-Email $request.mailbox
    $write = $request.operation -cin @('grant', 'remove')
    if ($request.operation -ceq 'review') {
        $allowed = @(([string]$env:MAILBOX_MCP_ALLOWED_MAILBOXES).Split(',') | ForEach-Object { $_.Trim().ToLowerInvariant() })
        if ($allowed -notcontains $mailbox) { Stop-Bridge 'scope_denied' }
    }
    else {
        $userAddress = Assert-Email $request.user
        Assert-Scope $mailbox $userAddress $write
    }
    if ($write) {
        if (-not $request.Contains('permissions') -or $request.permissions -isnot [array] -or
            $request.permissions.Count -lt 1 -or $request.permissions.Count -gt 2 -or
            -not $request.Contains('expected') -or $request.expected -isnot [System.Collections.IDictionary]) {
            Stop-Bridge 'invalid_request'
        }
        foreach ($permission in $request.permissions) {
            if ($permission -isnot [string] -or $permission -cnotin @('FullAccess', 'SendAs')) { Stop-Bridge 'invalid_request' }
        }
        if (@($request.permissions | Sort-Object -Unique).Count -ne $request.permissions.Count) { Stop-Bridge 'invalid_request' }
    }

    $script:FailureCode = 'module_unavailable'
    Import-Module ExchangeOnlineManagement -ErrorAction Stop | Out-Null
    $script:FailureCode = 'certificate_failed'
    # A deployment can inject the password from its secret store. It is never
    # part of the request, process arguments, returned JSON or application log.
    $certificate = New-BridgeCertificate
    if (-not $certificate.HasPrivateKey) { Stop-Bridge 'certificate_failed' }
    $script:FailureCode = 'connection_failed'
    Connect-ExchangeOnline -AppId $env:EXO_APP_ID -Organization $env:EXO_ORGANIZATION -Certificate $certificate -ShowBanner:$false -ErrorAction Stop | Out-Null
    $connected = $true

    if ($request.operation -ceq 'review') {
        $result = Get-MailboxReview $mailbox
    }
    else {
    $state = Get-ResolvedState $mailbox $userAddress
    if (-not $write) {
        $result = $state.snapshot
    }
    else {
        # This read and comparison happen inside the same authenticated process,
        # immediately before the grants. Exchange does not offer an atomic
        # compare-and-swap across these two different permission cmdlets.
        Assert-ExpectedSnapshot $state.snapshot $request.expected
        if (@($state.snapshot.denied_permissions).Count -gt 0) { Stop-Bridge 'denied_permission' }
        if ($state.snapshot.hidden_from_address_lists) { Stop-Bridge 'hidden_mailbox' }
        $removing = $request.operation -ceq 'remove'
        $added = [System.Collections.Generic.List[string]]::new()
        $alreadyPresent = [System.Collections.Generic.List[string]]::new()
        $errors = @{}
        $stopped = $false
        foreach ($permission in $request.permissions) {
            if ($stopped) { $errors[$permission] = 'not_attempted'; continue }
            $present = if ($permission -ceq 'FullAccess') { $state.snapshot.full_access } else { $state.snapshot.send_as }
            if ($present -ne $removing) { $alreadyPresent.Add($permission); continue }
            try {
                if ($removing -and $permission -ceq 'FullAccess') {
                    Remove-MailboxPermission -Identity $state.mailbox_guid -User $state.user_guid -AccessRights FullAccess -InheritanceType All -Confirm:$false -ErrorAction Stop | Out-Null
                }
                elseif ($removing) {
                    Remove-RecipientPermission -Identity $state.mailbox_guid -Trustee $state.user_guid -AccessRights SendAs -Confirm:$false -ErrorAction Stop | Out-Null
                }
                elseif ($permission -ceq 'FullAccess') {
                    Add-MailboxPermission -Identity $state.mailbox_guid -User $state.user_guid -AccessRights FullAccess -InheritanceType All -AutoMapping $false -Confirm:$false -ErrorAction Stop | Out-Null
                }
                else {
                    Add-RecipientPermission -Identity $state.mailbox_guid -Trustee $state.user_guid -AccessRights SendAs -Confirm:$false -ErrorAction Stop | Out-Null
                }
                $added.Add($permission)
            }
            catch {
                # A server error can follow a committed change. Never retry or
                # remove another successfully applied permission automatically.
                $errors[$permission] = 'grant_failed'
                $stopped = $true
            }
        }
        $after = $null
        try { $after = (Get-ResolvedState $mailbox $userAddress).snapshot }
        catch { $errors['verification'] = 'verification_failed' }
        $result = [ordered]@{ errors = $errors; snapshot = $after }
        if ($removing) {
            $result['removed'] = @($added.ToArray())
            $result['already_absent'] = @($alreadyPresent.ToArray())
        }
        else {
            $result['added'] = @($added.ToArray())
            $result['already_present'] = @($alreadyPresent.ToArray())
        }
    }
    }
    $response = @{ ok = $true; result = $result }
}
catch {
    # Raw exceptions are intentionally kept out of both streams and result JSON.
    $response = @{ ok = $false; code = $script:FailureCode }
}
finally {
    if ($connected) {
        try { Disconnect-ExchangeOnline -Confirm:$false -ErrorAction SilentlyContinue -WarningAction SilentlyContinue -InformationAction SilentlyContinue | Out-Null }
        catch { }
    }
    if ($null -ne $certificate) { $certificate.Dispose() }
}

return $response
}

if (-not $LibraryOnly) {
    $response = Invoke-BridgeRequest ([Console]::In.ReadToEnd())
    [Console]::Out.WriteLine('__MAILBOX_MCP_JSON__' + ($response | ConvertTo-Json -Depth 12 -Compress))
    if (-not $response.ok) { exit 1 }
}

