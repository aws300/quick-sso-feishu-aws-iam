#!/usr/bin/env bash
# Build one arm64 Lambda bundle (all three functions share it): build/lambda
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
[ -x "$PY" ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt; }
rm -rf build/lambda && mkdir -p build/lambda
"$PY" -m pip install -q --platform manylinux2014_aarch64 --implementation cp --python-version 3.13 \
  --only-binary=:all: --target build/lambda signxml lxml cryptography
cp -r src/feishu_idc_bridge src/feishu_inbox_mcp src/feishu_idc_sync build/lambda/
find build/lambda -name __pycache__ -prune -exec rm -rf {} +
du -sh build/lambda
