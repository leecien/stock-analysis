#!/usr/bin/env bash
# 用示範資料跑一次後端，產生 App 內建的示範資料（app/assets/demo/）
set -euo pipefail
cd "$(dirname "$0")/.."
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
PYTHON=$(command -v python3 || command -v python)
export PYTHONPATH=src STOCK_ROOT=$PWD
"$PYTHON" -m stock_analysis --demo --mock-ai --state-dir "$TMP/state" --out-dir "$TMP/public" history
"$PYTHON" -m stock_analysis --demo --mock-ai --state-dir "$TMP/state" --out-dir "$TMP/public" hourly --deep
TMP="$TMP" "$PYTHON" -c "
import json, os
for name in ('latest', 'history'):
    with open(os.path.join(os.environ['TMP'], 'public', name + '.json')) as f:
        data = json.load(f)
    assert data.get('schema_version', 1) >= 1, name
print('示範資料 JSON 驗證通過')
"
cp "$TMP/public/latest.json" "$TMP/public/history.json" app/assets/demo/
echo "已更新 app/assets/demo/"
