# Restart the CCHQ engine (core/server.py), run DETACHED (the dashboard chat runs inside the engine, so whatever
# triggers the restart dies with it). The command center's core_watchdog() owns the engine: this script only stops the
# listener on the engine port and waits for the watchdog to respawn it (detached, no console window), then verifies it.
# Nothing here launches the engine itself, so it can't race the two watchdogs (desktop exe + phone server).
# Launch it so it escapes the caller's process tree, e.g.:
#   Invoke-CimMethod Win32_Process -MethodName Create -Arguments @{CommandLine='powershell -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "<this file>"'}
# Result: core\logs\restart-check.txt. The open command center window needs a manual reload (Ctrl+R): the page token changes every launch.
$ErrorActionPreference = 'Continue'
$here = Split-Path -Parent $PSScriptRoot                       # ...\mbl-command-center\core
$cfgFile = Join-Path $here 'cchq.json'
$port = 8795
if (Test-Path $cfgFile) { try { $c = (Get-Content $cfgFile -Raw -Encoding UTF8).TrimStart([char]0xFEFF) | ConvertFrom-Json; if ($c.port) { $port = [int]$c.port } } catch {} }
$logDir = Join-Path $here 'logs'
New-Item -ItemType Directory -Force $logDir | Out-Null
$out = Join-Path $logDir 'restart-check.txt'
$log = New-Object System.Collections.Generic.List[string]
function Note($m) { $log.Add("$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') $m") }

Start-Sleep -Seconds 4                                          # let the caller finish its reply
$pids = (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue).OwningProcess | Sort-Object -Unique
foreach ($p in $pids) { Note "stopping engine pid $p"; Stop-Process -Id $p -Force -ErrorAction SilentlyContinue }
for ($i = 0; $i -lt 30 -and (Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction SilentlyContinue); $i++) { Start-Sleep -Milliseconds 500 }

$up = $false                                                    # core_watchdog() respawns it within ~10 s
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Seconds 1
    try { $r = Invoke-WebRequest "http://127.0.0.1:$port/api/ping" -UseBasicParsing -TimeoutSec 2; if ($r.StatusCode -eq 200) { $up = $true; break } } catch {}
}
Note "engine up on ${port}: $up"
if (-not $up) { Note "watchdog did not respawn it; is a command center (exe or phone server) running? Start MBLCommandCenter.exe." }
$log | Set-Content -Path $out -Encoding utf8
