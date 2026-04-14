#!/usr/bin/env bash
# Build the Nethen desktop exe via PyInstaller.
# Usage: bash desktop/build.sh

set -euo pipefail
repo="$(cd "$(dirname "$0")/.." && pwd)"
cd "$repo"

python -m pip install --upgrade pip >/dev/null
python -m pip install -r requirements.txt
python -m pip install -r desktop/requirements.txt

pyinstaller desktop/phone-agent.spec --clean --noconfirm

echo ""
echo "Built: $repo/dist/ai-phone-agent.exe"
