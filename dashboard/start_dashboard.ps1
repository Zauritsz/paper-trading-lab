# Launch the control panel (stdlib-only Python server) and open it in the browser.
# Optional: $env:PANEL_REMOTE = "1" also allows READ-ONLY access from your Tailscale devices (100.64.0.0/10).
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command py -ErrorAction SilentlyContinue).Source }
if (-not $py) { Write-Error "Python 3.10+ not found on PATH"; exit 1 }
Start-Process "http://127.0.0.1:8765"
& $py "$PSScriptRoot\server.py"
