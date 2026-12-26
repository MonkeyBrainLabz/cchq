# Starts Command Center for your phone over Tailscale (private; nothing public).
# Safe to run at logon: waits for Tailscale, does nothing if already running.
# Login link for a new device: http://<tailscale-ip>:8765/?t=<contents of %LOCALAPPDATA%\MBLCommandCenter\token.txt>
$ts = (Get-Command tailscale -ErrorAction SilentlyContinue).Source
if (-not $ts) { $ts = "C:\Program Files\Tailscale\tailscale.exe" }
if (-not (Test-Path $ts)) { Write-Error "Tailscale isn't installed."; exit 1 }

$ip = $null
for ($i = 0; $i -lt 60 -and -not $ip; $i++) {
    try { $ip = (& $ts ip -4 2>$null | Select-Object -First 1) } catch { }
    if (-not $ip) { Start-Sleep -Seconds 3 } else { $ip = $ip.Trim() }
}
if (-not $ip) { Write-Error "Tailscale has no IPv4 (not logged in or not running)."; exit 1 }

if (Get-NetTCPConnection -LocalAddress $ip -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue) { exit 0 }

# Never inherit PyInstaller vars from a parent exe (stale extraction-dir trap)
Get-ChildItem Env: | Where-Object { $_.Name -like '_PYI*' -or $_.Name -like '_MEIPASS*' } | ForEach-Object { Remove-Item "Env:\$($_.Name)" }

Set-Location $PSScriptRoot
python -B server.py --host $ip --port 8765
