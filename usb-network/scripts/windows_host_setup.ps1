#Requires -Version 5.1
<#
.SYNOPSIS
  Check the K40S USB management route and bypass local proxies.
.DESCRIPTION
  Defaults to a read-only check. Run -Apply in an elevated PowerShell for
  the current user. Add -AddHosts only if k40s.local needs a hosts entry.
  A high interface metric keeps Wi-Fi preferred. Set -InterfaceMetric 5
  to prefer USB when the device advertises a gateway in tethering mode.
#>
[CmdletBinding(DefaultParameterSetName = 'Check')]
param(
    [Parameter(ParameterSetName = 'Check')][switch]$CheckOnly,
    [Parameter(Mandatory, ParameterSetName = 'Apply')][switch]$Apply,
    [Parameter(ParameterSetName = 'Apply')][switch]$AddHosts,
    [ValidateRange(1, 9999)][int]$InterfaceMetric = 500
)
$ErrorActionPreference = 'Stop'
$device = '172.16.42.1'
$aliasName = 'k40s.local'
$internet = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings'
$hostsFile = Join-Path $env:SystemRoot 'System32\drivers\etc\hosts'

function Merge-BypassList([string]$Value, [string]$Separator) {
    $items = @($Value.Split([char]$Separator) | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    foreach ($item in @($device, $aliasName)) {
        if ($items -notcontains $item) { $items += $item }
    }
    return ($items -join $Separator)
}

function Get-K40SInterfaces {
    $addresses = Get-NetIPAddress -AddressFamily IPv4 | Where-Object {
        $_.IPAddress -match '^172\.16\.42\.(\d+)$' -and [int]$Matches[1] -in 2..254
    }
    foreach ($index in ($addresses.InterfaceIndex | Sort-Object -Unique)) {
        if ($null -eq $index) { continue }
        $adapter = Get-NetAdapter -InterfaceIndex $index -IncludeHidden
        if ($adapter.PnPDeviceID -like 'USB\*' -and $adapter.InterfaceDescription -match 'NCM') {
            Get-NetIPInterface -InterfaceIndex $index -AddressFamily IPv4
        }
    }
}

$interfaces = @(Get-K40SInterfaces)
$userBypass = [Environment]::GetEnvironmentVariable('NO_PROXY', 'User')
$proxyBypass = (Get-ItemProperty -LiteralPath $internet).ProxyOverride
$baseBypass = $userBypass
if (-not $baseBypass) { $baseBypass = [Environment]::GetEnvironmentVariable('NO_PROXY', 'Machine') }
$newUser = Merge-BypassList $baseBypass ','
$newProxy = Merge-BypassList $proxyBypass ';'
$hostAddresses = @(foreach ($line in (Get-Content -LiteralPath $hostsFile)) {
    $fields = ($line.Split('#')[0].Trim() -split '\s+')
    if ($fields -contains $aliasName) { $fields[0] }
})

if ($Apply) {
    $principal = [Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run -Apply from an elevated PowerShell window.'
    }
    if ($AddHosts -and ($hostAddresses | Where-Object { $_ -ne $device })) {
        throw 'k40s.local already maps to another address. Resolve the conflict before using -AddHosts.'
    }
    foreach ($nic in $interfaces) {
        if ($nic.InterfaceMetric -ne $InterfaceMetric -or $nic.AutomaticMetric -ne 'Disabled') {
            Set-NetIPInterface -InterfaceIndex $nic.InterfaceIndex -AddressFamily IPv4 -AutomaticMetric Disabled -InterfaceMetric $InterfaceMetric
        }
    }
    if ($userBypass -ne $newUser) {
        [Environment]::SetEnvironmentVariable('NO_PROXY', $newUser, 'User')
    }
    $env:NO_PROXY = Merge-BypassList $env:NO_PROXY ','
    if ($proxyBypass -ne $newProxy) {
        New-ItemProperty -LiteralPath $internet -Name ProxyOverride -Value $newProxy -PropertyType String -Force | Out-Null
    }
    if ($AddHosts -and $hostAddresses -notcontains $device) {
        [IO.File]::AppendAllText($hostsFile, [Environment]::NewLine + "$device $aliasName" + [Environment]::NewLine, [Text.Encoding]::ASCII)
        $hostAddresses += $device
    }
    $interfaces = @(Get-K40SInterfaces)
    $userBypass = [Environment]::GetEnvironmentVariable('NO_PROXY', 'User')
    $proxyBypass = (Get-ItemProperty -LiteralPath $internet).ProxyOverride
}
if (-not $interfaces.Count) {
    Write-Warning 'No USB NCM adapter with a 172.16.42.x lease was found. No route metric was changed.'
}
[pscustomobject]@{
    Applied = [bool]$Apply
    NO_PROXY = $userBypass
    ProxyOverride = $proxyBypass
    ProxyBypassReady = ($newUser -eq $userBypass -and $newProxy -eq $proxyBypass)
    HostsAddresses = $hostAddresses -join ','
    TargetMetric = $InterfaceMetric
}
$interfaces | Select-Object InterfaceIndex, InterfaceAlias, InterfaceMetric, AutomaticMetric
