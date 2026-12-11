<#
.SYNOPSIS
    Windows Firewall rules on prod-sql-01: allow 80 and 443 in, block 1433
    from outside the VM.

.DESCRIPTION
    The second layer behind the Azure NSG (infra/modules/network.bicep). Both
    layers say the same thing, so a mistake in one doesn't expose the server:

      Port  NSG (Azure)               Windows Firewall (this script)
      443   allow from internet       allow   (Caddy, HTTPS for the API)
      80    allow from internet       allow   (Let's Encrypt challenges; Caddy
                                               redirects everything else to 443)
      3389  allow from your IP only   left to Windows' built-in Remote Desktop
                                       rules, which the image already enables
      1433  deny (first rule)         BLOCK for remote addresses

    The 1433 rule blocks connections from any remote address. Connections from
    the VM itself (the API, sqlcmd, SSMS on the VM) use the loopback interface,
    which Windows Firewall doesn't filter, so they keep working. In Windows
    Firewall a block rule always wins over an allow rule, so no other rule can
    re-open 1433.

    Also turns the firewall on for all three profiles (Domain, Private,
    Public) in case it was off.

    ONE EXCEPTION, Phase 7 (decision 20): with -AtlasSubnet (Atlas's Container
    Apps subnet, the same /27 as the Bicep parameter atlasSubnetPrefix):
      - the block rule covers every remote address EXCEPT that /27 (block still
        wins for everyone else: the internet, snet-sql's neighbours, the rest
        of the VNet), and
      - a separate allow rule admits 1433 from that /27 only (Atlas's read-only
        atlas_reader login).
    Without -AtlasSubnet the script returns to local-only: block from Any, and
    the allow rule is removed if it exists. Run it in a maintenance window
    (atlas/setup/azure-hosting.md says when and how to check the result).

    Safe to re-run: rules are matched by their display names and updated in
    place; nothing is duplicated.

.PARAMETER AtlasSubnet
    Optional. Atlas's subnet in CIDR form, e.g. 10.10.2.0/27.

.EXAMPLE
    .\04-configure-firewall.ps1

.EXAMPLE
    .\04-configure-firewall.ps1 -AtlasSubnet 10.10.2.0/27
#>
#Requires -RunAsAdministrator
[CmdletBinding()]
param(
    [ValidatePattern('^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$')]
    [string]$AtlasSubnet = ''
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

function Write-Step([string]$Message) { Write-Host "`n==> $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message)   { Write-Host "[OK]   $Message" -ForegroundColor Green }
function Write-Skip([string]$Message) { Write-Host "[SKIP] $Message" -ForegroundColor DarkGray }

# All rules this script owns share this group, so they're easy to find in
# "Windows Defender Firewall with Advanced Security" (filter by group).
$group = 'ShopLite'
$atlasRuleName = 'ShopLite - SQL from Atlas subnet (1433)'

# -----------------------------------------------------------------------------
# IPv4 arithmetic for -AtlasSubnet: Windows Firewall has no "all except", so the
# block rule lists the ranges BELOW and ABOVE the subnet (plus all of IPv6).
# -----------------------------------------------------------------------------
function ConvertTo-Number([string]$Ip) {
    $bytes = [System.Net.IPAddress]::Parse($Ip).GetAddressBytes()
    [Array]::Reverse($bytes)                       # network order -> the machine's
    return [uint64][BitConverter]::ToUInt32($bytes, 0)
}
function ConvertTo-Ip([uint64]$Number) {
    $bytes = [BitConverter]::GetBytes([uint32]$Number)
    [Array]::Reverse($bytes)
    return ([System.Net.IPAddress]::new($bytes)).ToString()
}
function Get-AllExcept([string]$Cidr) {
    $address, $bits = $Cidr.Split('/')
    $bits = [int]$bits
    if ($bits -lt 8 -or $bits -gt 30) { throw "-AtlasSubnet: use a prefix between /8 and /30, found /$bits." }
    $size = [uint64][math]::Pow(2, 32 - $bits)
    $first = ConvertTo-Number $address
    if ($first % $size -ne 0) {
        throw "-AtlasSubnet: $Cidr isn't a network address (for /$bits it must be a multiple of $size)."
    }
    $last = $first + $size - 1
    $ranges = @()
    if ($first -gt 0) { $ranges += "0.0.0.0-$(ConvertTo-Ip ($first - 1))" }
    if ($last -lt [uint32]::MaxValue) { $ranges += "$(ConvertTo-Ip ($last + 1))-255.255.255.255" }
    $ranges += '::-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'     # all of IPv6
    return $ranges
}

# -----------------------------------------------------------------------------
# 1. Firewall on for every profile
# -----------------------------------------------------------------------------
Write-Step "Firewall profiles"
$offProfiles = @(Get-NetFirewallProfile | Where-Object { -not $_.Enabled })
if ($offProfiles.Count -eq 0) {
    Write-Skip "Domain, Private, and Public profiles are already on."
}
else {
    Set-NetFirewallProfile -Profile Domain, Private, Public -Enabled True
    Write-Ok "Turned on: $(($offProfiles | ForEach-Object Name) -join ', ')."
}

# -----------------------------------------------------------------------------
# 2. The rules
# -----------------------------------------------------------------------------
# Create the rule, or bring an existing rule with the same name back to these
# exact settings.
function Set-ShopLiteRule {
    param(
        [string]$Name,
        [int]$Port,
        [ValidateSet('Allow', 'Block')] [string]$Action,
        [string[]]$RemoteAddress,
        [string]$Description
    )
    $existing = Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue
    if ($existing) {
        Set-NetFirewallRule -DisplayName $Name -Direction Inbound -Action $Action -Enabled True `
                            -Profile Any -Description $Description
        $existing | Get-NetFirewallPortFilter | Set-NetFirewallPortFilter -Protocol TCP -LocalPort $Port
        $existing | Get-NetFirewallAddressFilter | Set-NetFirewallAddressFilter -RemoteAddress $RemoteAddress
        Write-Skip "$Name exists; settings re-applied."
    }
    else {
        New-NetFirewallRule -DisplayName $Name -Group $group -Direction Inbound -Action $Action `
                            -Protocol TCP -LocalPort $Port -RemoteAddress $RemoteAddress `
                            -Profile Any -Enabled True -Description $Description | Out-Null
        Write-Ok "Created $Name."
    }
}

Write-Step "Rules"
Set-ShopLiteRule -Name 'ShopLite - HTTPS in (443)' -Port 443 -Action Allow -RemoteAddress 'Any' `
    -Description 'Caddy: HTTPS for the ShopLite API. Mirrors the NSG rule Allow-HTTPS-Inbound.'
Set-ShopLiteRule -Name 'ShopLite - HTTP in (80)' -Port 80 -Action Allow -RemoteAddress 'Any' `
    -Description "Caddy: Let's Encrypt challenges and redirect to HTTPS. Mirrors Allow-HTTP-Inbound."
# Block rules win over allow rules in Windows Firewall, so this keeps 1433
# closed to remote machines whatever else is configured. Local connections
# (loopback) aren't filtered. With -AtlasSubnet the block covers everything
# but that subnet, and one allow rule admits it.
if ($AtlasSubnet) {
    $blocked = Get-AllExcept $AtlasSubnet
    Set-ShopLiteRule -Name 'ShopLite - Block SQL from outside (1433)' -Port 1433 -Action Block `
        -RemoteAddress $blocked `
        -Description "SQL Server: blocked from every remote address except Atlas's subnet $AtlasSubnet. Mirrors Deny-SQL-Inbound."
    Set-ShopLiteRule -Name $atlasRuleName -Port 1433 -Action Allow -RemoteAddress $AtlasSubnet `
        -Description "Atlas (Phase 7) reads SQL Server as atlas_reader from $AtlasSubnet only. Mirrors Allow-SQL-From-Atlas-Subnet."
    Write-Ok "1433: blocked from $($blocked -join ', '); allowed from $AtlasSubnet."
}
else {
    Set-ShopLiteRule -Name 'ShopLite - Block SQL from outside (1433)' -Port 1433 -Action Block -RemoteAddress 'Any' `
        -Description 'SQL Server is local-only; the API connects on this VM. Mirrors the NSG rule Deny-SQL-Inbound.'
    $atlasRule = Get-NetFirewallRule -DisplayName $atlasRuleName -ErrorAction SilentlyContinue
    if ($atlasRule) {
        $atlasRule | Remove-NetFirewallRule
        Write-Ok "Removed $atlasRuleName (no -AtlasSubnet: back to local-only)."
    }
}

# -----------------------------------------------------------------------------
# 3. Report any OTHER rule that would allow 1433 (the block still wins, but an
#    allow rule for 1433 is a sign someone tried to open it)
# -----------------------------------------------------------------------------
Write-Step "Other rules touching 1433"
$others = @(
    Get-NetFirewallRule -Direction Inbound -Action Allow -Enabled True |
        Where-Object { $_.DisplayGroup -ne $group } |
        Where-Object {
            $ports = @(($_ | Get-NetFirewallPortFilter).LocalPort)
            $ports -contains '1433'
        }
)
if ($others.Count -eq 0) {
    Write-Ok "No other enabled rule allows 1433."
}
else {
    foreach ($rule in $others) {
        Write-Warning "Rule '$($rule.DisplayName)' allows 1433. The ShopLite block rule overrides it, but consider disabling it: Disable-NetFirewallRule -DisplayName '$($rule.DisplayName)'"
    }
}

# -----------------------------------------------------------------------------
# Summary
# -----------------------------------------------------------------------------
Write-Step "Done"
Get-NetFirewallRule -Group $group |
    Select-Object DisplayName, Enabled, Action |
    Format-Table -AutoSize
Write-Host "Remote Desktop (3389) uses Windows' built-in rules; the NSG limits it to your IP."
Write-Host "Setup scripts finished. Continue with server/vm-setup/README.md, step 5 (clone the repo)."
