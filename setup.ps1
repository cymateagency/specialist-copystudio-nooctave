# Cymate copy terminal: one-time setup on a CSM's laptop (no GitHub or Vercel account needed).
# Right-click > Run with PowerShell, or in PowerShell: powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

Write-Host "`nCymate copy terminal setup`n"

# 1. Python
$py = $null
foreach ($c in @("py -3", "python")) {
    try { $v = & ($c.Split(" ")[0]) @($c.Split(" ") | Select-Object -Skip 1) --version 2>&1; if ("$v" -match "Python 3\.(1[0-9])") { $py = $c; break } } catch {}
}
if (-not $py) {
    Write-Host "Python 3.10 or newer isn't installed. Install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH'), then run this again." -ForegroundColor Yellow
    Read-Host "Press Enter to close"; exit 1
}

# 2. The terminal's own Python environment
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Setting up Python (about a minute)..."
    & ($py.Split(" ")[0]) @($py.Split(" ") | Select-Object -Skip 1) -m venv .venv
}
& .venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "Installing the packages failed: send Jairo a screenshot." -ForegroundColor Yellow; Read-Host "Press Enter to close"; exit 1 }

# 3. The team database (so copy saved here shows on the website). Asked once, never shown on screen.
$envFile = Join-Path $PSScriptRoot ".env.copystudio"
if (-not ((Test-Path $envFile) -and (Select-String -Path $envFile -Pattern "^DATABASE_URL=" -Quiet))) {
    $sec = Read-Host "Paste the team database link Jairo sent you (it starts with postgres), then press Enter" -AsSecureString
    $val = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec)).Trim()
    if ($val -notmatch "^postgres") { Write-Host "That doesn't look like the database link. Run setup again and paste it." -ForegroundColor Yellow; Read-Host "Press Enter to close"; exit 1 }
    Set-Content -Path $envFile -Value "DATABASE_URL=$val" -Encoding ascii
}

# 4. Check it works
$out = & .venv\Scripts\python.exe scripts\terminal.py clients 2>&1 | Out-String
if ($out -match '"error"') { Write-Host "Setup finished, but the database didn't answer. Check the link with Jairo." -ForegroundColor Yellow }
else { Write-Host "Connected to the team database." -ForegroundColor Green }

Write-Host "`nDone. To write copy: open this folder in Claude Code and type  /copy <client> <campaign brief>`n"
Read-Host "Press Enter to close"
