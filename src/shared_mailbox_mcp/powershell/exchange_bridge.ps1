#requires -Version 7.6
<#
Fixed Exchange Online bridge. Requests are JSON on stdin; no caller-supplied
PowerShell is accepted. The parent process keeps this script's stdout private.
Only one sanitised result envelope is returned to Python.

Uses supported Get-EXO* / Add-* cmdlets and certificate app-only authentication.
This implements direct grants only, not an effective-access/group expansion.
#>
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
$certificatePassword = $null
$response = $null

function Stop-Bridge([string]$Code) {
    $script:FailureCode = $Code
    throw [System.InvalidOperationException]::new($Code)
}

function Read-BoundedText([System.IO.TextReader]$Reader, [int]$Maximum) {
    # Allocate only the fixed budget plus one character used to detect overflow.
    $buffer = [char[]]::new($Maximum + 1)
    $count = $Reader.ReadBlock($buffer, 0, $buffer.Length)
    if ($count -gt $Maximum) { Stop-Bridge 'invalid_request' }
    return [string]::new($buffer, 0, $count)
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

function Assert-ConnectionIdentity {
    # Read module-local connection metadata before any tenant lookup or write.
    # A fresh -NoProfile process must have exactly one certificate connection.
    $script:FailureCode = 'connection_mismatch'
    $connections = @(Get-ConnectionInformation -ErrorAction Stop)
    if ($connections.Count -ne 1) { Stop-Bridge 'connection_mismatch' }
    $connection = $connections[0]
    $expectedTenant = [guid]::Empty
    $expectedApplication = [guid]::Empty
    $actualTenant = [guid]::Empty
    $actualApplication = [guid]::Empty
    if (-not [guid]::TryParse([string]$env:MAILBOX_MCP_AUTH_TENANT_ID, [ref]$expectedTenant) -or
        -not [guid]::TryParse([string]$env:EXO_APP_ID, [ref]$expectedApplication) -or
        -not [guid]::TryParse([string]$connection.TenantID, [ref]$actualTenant) -or
        -not [guid]::TryParse([string]$connection.AppId, [ref]$actualApplication) -or
        $expectedTenant -eq [guid]::Empty -or $expectedApplication -eq [guid]::Empty -or
        $actualTenant -ne $expectedTenant -or $actualApplication -ne $expectedApplication -or
        $connection.CertificateAuthentication -isnot [bool] -or
        $connection.CertificateAuthentication -ne $true -or
        [string]$connection.State -cne 'Connected') {
        Stop-Bridge 'connection_mismatch'
    }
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

try {
    $raw = Read-BoundedText ([Console]::In) 32768
    if ($raw.Length -eq 0) { Stop-Bridge 'invalid_request' }
    $script:FailureCode = 'invalid_request'
    $request = ConvertFrom-Json -InputObject $raw -AsHashtable -Depth 12 -ErrorAction Stop
    if ($request -isnot [System.Collections.IDictionary] -or
        -not $request.Contains('operation') -or $request.operation -cnotin @('inspect', 'grant')) {
        Stop-Bridge 'invalid_request'
    }
    $mailbox = Assert-Email $request.mailbox
    $userAddress = Assert-Email $request.user
    $write = $request.operation -ceq 'grant'
    Assert-Scope $mailbox $userAddress $write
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
    if (([string]$env:EXO_MODULE_VERSION) -cnotmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?$') {
        Stop-Bridge 'module_unavailable'
    }
    Import-Module ExchangeOnlineManagement -RequiredVersion $env:EXO_MODULE_VERSION -ErrorAction Stop | Out-Null
    $script:FailureCode = 'certificate_failed'
    # The credential mount is restricted and validated by the parent process.
    # Password contents never enter environment variables or the tool request.
    $reader = [System.IO.StreamReader]::new(
        [string]$env:EXO_CERTIFICATE_PASSWORD_FILE,
        [System.Text.UTF8Encoding]::new($false, $true)
    )
    try { $certificatePassword = Read-BoundedText $reader 4096 }
    finally { $reader.Dispose() }
    if ($certificatePassword.EndsWith("`r`n")) {
        $certificatePassword = $certificatePassword.Substring(0, $certificatePassword.Length - 2)
    }
    elseif ($certificatePassword.EndsWith("`n")) {
        $certificatePassword = $certificatePassword.Substring(0, $certificatePassword.Length - 1)
    }
    if ($certificatePassword.Length -eq 0 -or $certificatePassword.Contains("`n") -or
        $certificatePassword.Contains("`r") -or $certificatePassword.Contains([char]0)) {
        Stop-Bridge 'certificate_failed'
    }
    $certificate = [System.Security.Cryptography.X509Certificates.X509Certificate2]::new(
        [string]$env:EXO_CERTIFICATE_PATH,
        $certificatePassword,
        [System.Security.Cryptography.X509Certificates.X509KeyStorageFlags]::EphemeralKeySet
    )
    $certificatePassword = $null
    if (-not $certificate.HasPrivateKey) { Stop-Bridge 'certificate_failed' }
    $script:FailureCode = 'connection_failed'
    Connect-ExchangeOnline -AppId $env:EXO_APP_ID -Organization $env:EXO_ORGANIZATION -Certificate $certificate -ShowBanner:$false -ErrorAction Stop | Out-Null
    $connected = $true
    Assert-ConnectionIdentity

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
        $added = [System.Collections.Generic.List[string]]::new()
        $alreadyPresent = [System.Collections.Generic.List[string]]::new()
        $errors = @{}
        $stopped = $false
        foreach ($permission in $request.permissions) {
            if ($stopped) { $errors[$permission] = 'not_attempted'; continue }
            $present = if ($permission -ceq 'FullAccess') { $state.snapshot.full_access } else { $state.snapshot.send_as }
            if ($present) { $alreadyPresent.Add($permission); continue }
            try {
                if ($permission -ceq 'FullAccess') {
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
        $result = [ordered]@{
            added = @($added.ToArray())
            already_present = @($alreadyPresent.ToArray())
            errors = $errors
            snapshot = $after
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
    $certificatePassword = $null
}

[Console]::Out.WriteLine('__MAILBOX_MCP_JSON__' + ($response | ConvertTo-Json -Depth 12 -Compress))
if (-not $response.ok) { exit 1 }
