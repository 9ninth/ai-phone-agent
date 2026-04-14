# Build the Nethen desktop exe via PyInstaller.
# Usage: pwsh desktop/build.ps1

$ErrorActionPreference = "Stop"
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo

python -m pip install --upgrade pip | Out-Null
python -m pip install -r requirements.txt
python -m pip install -r desktop/requirements.txt

pyinstaller desktop/phone-agent.spec --clean --noconfirm

Write-Host ""
Write-Host "Built: $repo\dist\ai-phone-agent.exe" -ForegroundColor Green
