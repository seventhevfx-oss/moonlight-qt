<#
.SYNOPSIS
  WRC SHIRONO - give this workstation's second monitor its own stream ("screen 2").

.DESCRIPTION
  Sunshine sends one monitor per copy. This script sets up a second copy of
  Sunshine for monitor 2, reachable on a second IP address of this workstation,
  so both screens use the standard Sunshine ports (no new firewall ports).

    Screen 1: normal Sunshine,  this PC's IP (e.g. 192.168.2.11),  monitor 1
    Screen 2: second Sunshine,  second IP    (e.g. 192.168.2.111), monitor 2

  What it does (safe to run again, e.g. after a Sunshine update):
    1. Adds the second IP address to the network card (not used for the PC's
       own traffic and not registered in DNS).
    2. Ties the normal Sunshine to the main IP and to monitor 1.
    3. Copies Sunshine to "C:\Program Files\Sunshine-Screen2" with its own
       settings: second IP, monitor 2, no sound (screen 1 carries the sound).
       It keeps the same certificate, admin login and paired devices, so the
       WRC SHIRONO sign-in service can manage both screens the same way.
    4. Creates the "SunshineScreen2" Windows service (starts automatically,
       restarts if it stops) and a Windows Firewall rule for it.
    5. Restarts both and checks that both screens are listening.

  Requirements: run as administrator; fixed IP address; Sunshine installed and
  started at least once (its log lists the monitors); two monitors connected
  and switched on.

.PARAMETER Screen2IP
  Second IP address. Default: same network, last number + 100
  (192.168.2.11 -> 192.168.2.111).

.PARAMETER Screen1DeviceId
  Sunshine device_id of monitor 1. Default: the Windows main monitor.

.PARAMETER Screen2DeviceId
  Sunshine device_id of monitor 2. Default: the other monitor (left-most first).

.PARAMETER Remove
  Undo everything: remove screen 2 and give the normal Sunshine back all
  addresses and the default monitor.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File Setup-DualMonitor.ps1

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File Setup-DualMonitor.ps1 -Screen2IP 192.168.2.211
#>
[CmdletBinding()]
param(
  [string]$Screen2IP,
  [string]$Screen1DeviceId,
  [string]$Screen2DeviceId,
  [switch]$Remove
)

$ErrorActionPreference = 'Stop'

$Src      = Join-Path $env:ProgramFiles 'Sunshine'
$Dst      = Join-Path $env:ProgramFiles 'Sunshine-Screen2'
$Svc1     = 'SunshineService'
$Svc2     = 'SunshineScreen2'
$FwName   = 'WRC SHIRONO - Sunshine screen 2'
$WebPort  = 47990
$ManagedKeys = @('sunshine_name', 'bind_address', 'output_name', 'stream_audio',
                 'csrf_allowed_origins', 'log_path', 'file_state', 'credentials_file',
                 'file_apps', 'pkey', 'cert', 'port', 'upnp', 'global_prep_cmd',
                 'origin_web_ui_allowed')

function Write-Step($text) { Write-Host ''; Write-Host "== $text" -ForegroundColor Cyan }
function Write-Ok($text)   { Write-Host "   OK  $text" -ForegroundColor Green }
function Write-Note($text) { Write-Host "   $text" }

# --- sunshine.conf helpers (key = value lines) -------------------------------

function Get-ConfLines([string]$File) {
  if (Test-Path $File) { return @(Get-Content -LiteralPath $File) } else { return @() }
}

function Get-ConfValue([string[]]$Lines, [string]$Key) {
  foreach ($l in $Lines) {
    if ($l -match "^\s*$([regex]::Escape($Key))\s*=\s*(.*)$") { return $Matches[1].Trim() }
  }
  return $null
}

# An empty value removes the key
function Set-ConfValue([string[]]$Lines, [string]$Key, [string]$Value) {
  $out = New-Object System.Collections.Generic.List[string]
  $done = $false
  $remove = [string]::IsNullOrEmpty($Value)
  foreach ($l in $Lines) {
    if ($l -match "^\s*$([regex]::Escape($Key))\s*=") {
      if (-not $done -and -not $remove) { $out.Add("$Key = $Value"); $done = $true }
      continue
    }
    $out.Add($l)
  }
  if (-not $done -and -not $remove) { $out.Add("$Key = $Value") }
  return ,$out.ToArray()
}

function Save-Conf([string]$File, [string[]]$Lines) {
  # Sunshine reads UTF-8 without BOM
  $enc = New-Object System.Text.UTF8Encoding($false)
  [System.IO.File]::WriteAllLines($File, $Lines, $enc)
}

function Add-CsrfOrigin([string[]]$Lines, [string]$Origin) {
  $current = Get-ConfValue $Lines 'csrf_allowed_origins'
  $list = @()
  if ($current) { $list = @($current.Split(',') | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
  if ($list -notcontains $Origin) { $list += $Origin }
  return Set-ConfValue $Lines 'csrf_allowed_origins' ($list -join ', ')
}

# --- checks ------------------------------------------------------------------

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
  throw 'Run this script as administrator (right-click PowerShell > Run as administrator).'
}
if (-not (Test-Path (Join-Path $Src 'sunshine.exe'))) {
  throw "Sunshine is not installed in $Src."
}
if (-not (Test-Path (Join-Path $Src 'tools\sunshinesvc.exe'))) {
  throw "Sunshine's service program was not found in $Src\tools. Reinstall Sunshine with the service option."
}

$Conf1 = Join-Path $Src 'config\sunshine.conf'
$Conf2 = Join-Path $Dst 'config\sunshine.conf'

# Main network card = the one with the default gateway
$net = Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1
if (-not $net) { throw 'No connected network card with a default gateway was found.' }
$ip1Obj = Get-NetIPAddress -InterfaceIndex $net.InterfaceIndex -AddressFamily IPv4 |
          Where-Object { -not $_.SkipAsSource -and $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1
if (-not $ip1Obj) { throw 'Could not find the main IPv4 address of this workstation.' }
$Ip1    = $ip1Obj.IPAddress
$Prefix = $ip1Obj.PrefixLength

# --- remove ------------------------------------------------------------------

if ($Remove) {
  Write-Step 'Removing screen 2'
  if (Get-Service $Svc2 -ErrorAction SilentlyContinue) {
    Stop-Service $Svc2 -Force -ErrorAction SilentlyContinue
    & sc.exe delete $Svc2 | Out-Null
    Write-Ok "Service $Svc2 removed"
  }
  Get-NetFirewallRule -DisplayName $FwName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
  if (-not $Screen2IP) { $Screen2IP = Get-ConfValue (Get-ConfLines $Conf2) 'bind_address' }
  if ($Screen2IP) {
    $a = Get-NetIPAddress -IPAddress $Screen2IP -ErrorAction SilentlyContinue
    if ($a -and $a.SkipAsSource) {
      Remove-NetIPAddress -IPAddress $Screen2IP -Confirm:$false
      Write-Ok "Second IP $Screen2IP removed"
    }
  }
  if (Test-Path $Dst) { Remove-Item -Recurse -Force $Dst; Write-Ok "$Dst deleted" }
  $lines = Get-ConfLines $Conf1
  $lines = Set-ConfValue $lines 'bind_address' $null
  $lines = Set-ConfValue $lines 'output_name' $null
  Save-Conf $Conf1 $lines
  Restart-Service $Svc1
  Write-Ok 'Normal Sunshine is back on all addresses and the default monitor'
  Write-Host ''
  Write-Host 'Done. Remember to clear "Screen 2 address" for this workstation in the WRC SHIRONO sign-in service.'
  return
}

if ($ip1Obj.PrefixOrigin -eq 'Dhcp') {
  throw "This workstation gets its IP ($Ip1) from DHCP. Give it a fixed IP address first."
}

# --- 1. second IP ------------------------------------------------------------

Write-Step 'Second IP address'
if (-not $Screen2IP) {
  $o = $Ip1.Split('.')
  $last = [int]$o[3] + 100
  if ($last -gt 254) { throw "Cannot work out a second IP from $Ip1 (+100 is past 254). Run again with -Screen2IP <address>." }
  $Screen2IP = "$($o[0]).$($o[1]).$($o[2]).$last"
}
if ($Screen2IP -eq $Ip1) { throw 'Screen 2 IP must be different from the workstation IP.' }

$existing = Get-NetIPAddress -IPAddress $Screen2IP -ErrorAction SilentlyContinue
if ($existing) {
  if ($existing.InterfaceIndex -ne $net.InterfaceIndex) { throw "$Screen2IP is already set on another network card of this PC." }
  if (-not $existing.SkipAsSource) { Set-NetIPAddress -InputObject $existing -SkipAsSource $true }
  Write-Ok "$Screen2IP is already on $($net.InterfaceAlias)"
} else {
  if (Test-Connection -ComputerName $Screen2IP -Count 2 -Quiet -ErrorAction SilentlyContinue) {
    throw "$Screen2IP answers on the network: it is already used by another device. Pick a free address with -Screen2IP."
  }
  New-NetIPAddress -InterfaceIndex $net.InterfaceIndex -IPAddress $Screen2IP -PrefixLength $Prefix -SkipAsSource $true | Out-Null
  Write-Ok "Added $Screen2IP/$Prefix to $($net.InterfaceAlias) (not used for this PC's own traffic, not registered in DNS)"
}

# --- 2. monitors -------------------------------------------------------------

Write-Step 'Monitors'
if (-not $Screen1DeviceId -or -not $Screen2DeviceId) {
  $logFile = Join-Path $Src 'config\sunshine.log'
  if (-not (Test-Path $logFile)) { throw "Sunshine's log ($logFile) was not found. Start Sunshine once, then run this again." }
  $logText = Get-Content -LiteralPath $logFile -Raw
  $found = [regex]::Matches($logText, '(?s)Currently available display devices:\s*(\[.*?\r?\n\])')
  if ($found.Count -eq 0) { throw "Sunshine's log does not list the monitors yet. Restart Sunshine ($Svc1), wait 20 seconds and run this again." }
  $parsed = $found[$found.Count - 1].Groups[1].Value | ConvertFrom-Json
  $devices = @($parsed | Where-Object { $_.info })
  if ($devices.Count -lt 2) {
    throw "Sunshine sees only $($devices.Count) active monitor. Connect and switch on both monitors (Windows 'Extend these displays'), restart $Svc1 and run this again."
  }
  $primary = $devices | Where-Object { $_.info.primary } | Select-Object -First 1
  if (-not $primary) { $primary = $devices | Sort-Object { $_.info.origin_point.x } | Select-Object -First 1 }
  $other = $devices | Where-Object { $_.device_id -ne $primary.device_id } | Sort-Object { $_.info.origin_point.x } | Select-Object -First 1
  if (-not $Screen1DeviceId) { $Screen1DeviceId = $primary.device_id }
  if (-not $Screen2DeviceId) { $Screen2DeviceId = $other.device_id }
  foreach ($d in $devices) {
    $role = if ($d.device_id -eq $Screen1DeviceId) { 'screen 1' } elseif ($d.device_id -eq $Screen2DeviceId) { 'screen 2' } else { 'not used' }
    $res = $d.info.resolution
    Write-Note ("{0,-9} {1} ({2}x{3}) {4}" -f $role, $d.friendly_name, $res.width, $res.height, $d.device_id)
  }
}
if ($Screen1DeviceId -eq $Screen2DeviceId) { throw 'Screen 1 and screen 2 must be different monitors.' }

# --- 3. normal Sunshine = screen 1 -------------------------------------------

Write-Step 'Screen 1 (normal Sunshine)'
$lines1 = Get-ConfLines $Conf1
$lines1 = Set-ConfValue $lines1 'bind_address' $Ip1
$lines1 = Set-ConfValue $lines1 'output_name' $Screen1DeviceId
$lines1 = Add-CsrfOrigin $lines1 "https://${Ip1}:$WebPort"
Save-Conf $Conf1 $lines1
Write-Ok "Listens only on $Ip1, sends monitor 1"
Write-Note "Its settings page is now https://${Ip1}:$WebPort (localhost no longer works)"

# --- 4. second Sunshine = screen 2 -------------------------------------------

Write-Step 'Screen 2 (second Sunshine)'
if (Get-Service $Svc2 -ErrorAction SilentlyContinue) { Stop-Service $Svc2 -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2

# Program files (the config and temp folders of screen 2 are kept)
& robocopy.exe $Src $Dst /MIR /XD (Join-Path $Src 'config') (Join-Path $Dst 'config') (Join-Path $Dst 'temp') /R:2 /W:2 /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying Sunshine to $Dst failed (robocopy code $LASTEXITCODE)." }
New-Item -ItemType Directory -Force -Path (Join-Path $Dst 'config'), (Join-Path $Dst 'temp') | Out-Null

# Same certificate, admin login and paired devices as screen 1
$srcCfg = Join-Path $Src 'config'
$dstCfg = Join-Path $Dst 'config'
if (Test-Path (Join-Path $srcCfg 'credentials')) {
  & robocopy.exe (Join-Path $srcCfg 'credentials') (Join-Path $dstCfg 'credentials') /MIR /R:2 /W:2 /NFL /NDL /NJH /NJS /NP | Out-Null
}
# Paired devices and admin login come from screen 1 the first time only; later runs keep
# screen 2's own pairings. Screen 2 must have its OWN unique id: with the same id, WRC
# SHIRONO treats both screens as one computer and pairing screen 2 fails.
$state1 = Join-Path $srcCfg 'sunshine_state.json'
$state2 = Join-Path $dstCfg 'sunshine_state.json'
$idPattern = '"uniqueid"\s*:\s*"([^"]*)"'
if (-not (Test-Path $state2) -and (Test-Path $state1)) {
  Copy-Item $state1 $state2
}
if (Test-Path $state2) {
  $text2 = [System.IO.File]::ReadAllText($state2)
  $id1 = $null
  if (Test-Path $state1) {
    $m1 = [regex]::Match([System.IO.File]::ReadAllText($state1), $idPattern)
    if ($m1.Success) { $id1 = $m1.Groups[1].Value }
  }
  $m2 = [regex]::Match($text2, $idPattern)
  if ($m2.Success -and ($m2.Groups[1].Value -eq $id1 -or -not $m2.Groups[1].Value)) {
    $newId = [guid]::NewGuid().ToString().ToUpper()
    $text2 = $text2.Substring(0, $m2.Groups[1].Index) + $newId + $text2.Substring($m2.Groups[1].Index + $m2.Groups[1].Length)
    [System.IO.File]::WriteAllText($state2, $text2, (New-Object System.Text.UTF8Encoding($false)))
    Write-Ok 'Screen 2 has its own id (so WRC SHIRONO lists it as a separate computer)'
  }
}
if (-not (Test-Path (Join-Path $dstCfg 'apps.json')) -and (Test-Path (Join-Path $srcCfg 'apps.json'))) {
  Copy-Item (Join-Path $srcCfg 'apps.json') $dstCfg
}

# Settings: same video/encoder settings as screen 1, plus screen 2's own
$lines2 = @()
foreach ($l in $lines1) {
  $keep = $true
  foreach ($k in $ManagedKeys) { if ($l -match "^\s*$([regex]::Escape($k))\s*=") { $keep = $false; break } }
  if ($keep) { $lines2 += $l }
}
# Named after screen 1 as WRC SHIRONO lists it (Sunshine's name, by default the
# full host name), so the client finds and pairs screen 2 by itself
$name1 = Get-ConfValue $lines1 'sunshine_name'
if (-not $name1) { $name1 = [System.Net.Dns]::GetHostName() }
$lines2 = Set-ConfValue $lines2 'sunshine_name' "$name1-screen2"
$lines2 = Set-ConfValue $lines2 'bind_address' $Screen2IP
$lines2 = Set-ConfValue $lines2 'output_name' $Screen2DeviceId
$lines2 = Set-ConfValue $lines2 'stream_audio' 'disabled'
$lines2 = Set-ConfValue $lines2 'origin_web_ui_allowed' 'lan'
$lines2 = Set-ConfValue $lines2 'csrf_allowed_origins' "https://${Screen2IP}:$WebPort"
Save-Conf $Conf2 $lines2
Write-Ok "Copied to $Dst; listens only on $Screen2IP, sends monitor 2, no sound"

# Service (own Temp folder: the Sunshine service writes a start-up log there)
if (-not (Get-Service $Svc2 -ErrorAction SilentlyContinue)) {
  New-Service -Name $Svc2 -BinaryPathName "`"$Dst\tools\sunshinesvc.exe`"" `
              -DisplayName 'Sunshine screen 2 (WRC SHIRONO)' -StartupType Automatic `
              -Description 'Sends the second monitor of this workstation to WRC SHIRONO.' | Out-Null
}
$svcKey = "HKLM:\SYSTEM\CurrentControlSet\Services\$Svc2"
New-ItemProperty -Path $svcKey -Name Environment -PropertyType MultiString `
                 -Value @("TMP=$Dst\temp", "TEMP=$Dst\temp") -Force | Out-Null
& sc.exe failure $Svc2 reset= 86400 actions= restart/5000/restart/5000/restart/30000 | Out-Null
Set-Service $Svc2 -StartupType Automatic
Write-Ok "Service $Svc2 (starts with Windows, restarts if it stops)"

# Windows Firewall (Sunshine's own rule only covers the normal copy)
Get-NetFirewallRule -DisplayName $FwName -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $FwName -Direction Inbound -Action Allow `
                    -Program (Join-Path $Dst 'sunshine.exe') -Profile Domain, Private | Out-Null
Write-Ok 'Windows Firewall rule added (Domain and Private networks)'

# --- 5. restart and check ----------------------------------------------------

Write-Step 'Starting both screens'
Restart-Service $Svc1
Start-Service $Svc2
Write-Note 'Waiting for Sunshine to start (up to 60 seconds)...'
$ok1 = $false; $ok2 = $false
for ($i = 0; $i -lt 30 -and -not ($ok1 -and $ok2); $i++) {
  Start-Sleep -Seconds 2
  $listen = Get-NetTCPConnection -State Listen -LocalPort 47989 -ErrorAction SilentlyContinue
  $ok1 = [bool]($listen | Where-Object { $_.LocalAddress -eq $Ip1 })
  $ok2 = [bool]($listen | Where-Object { $_.LocalAddress -eq $Screen2IP })
}
if ($ok1) { Write-Ok "Screen 1 is listening on ${Ip1}" } else { Write-Host "   !!  Screen 1 is not listening on $Ip1 yet. See $Src\config\sunshine.log" -ForegroundColor Yellow }
if ($ok2) { Write-Ok "Screen 2 is listening on ${Screen2IP}" } else { Write-Host "   !!  Screen 2 is not listening on $Screen2IP yet. See $Dst\config\sunshine.log" -ForegroundColor Yellow }

Write-Host ''
Write-Host 'Done.' -ForegroundColor Green
Write-Host "  Screen 1: $Ip1         settings page https://${Ip1}:$WebPort"
Write-Host "  Screen 2: $Screen2IP   settings page https://${Screen2IP}:$WebPort  (same admin login)"
Write-Host ''
Write-Host 'Next: in the WRC SHIRONO sign-in service, open this workstation and set'
Write-Host "  Screen 2 address = $Screen2IP"
Write-Host 'After a Sunshine update, run this script again to update screen 2.'
