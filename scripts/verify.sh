#!/usr/bin/env bash
# Offline verify: unit + protocol tests (no AWS or Feishu credentials needed).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt; }
.venv/bin/python -m pytest -q -p no:warnings tests
for t in infra/*.yaml; do python3 -I -c "import sys; d=open(sys.argv[1]).read(); assert 'AWSTemplateFormatVersion' in d" "$t"; done
if command -v go >/dev/null; then oa-mcp-connector/scripts/verify.sh; else echo "go not found: skipping oa-mcp-connector" >&2; fi
echo "verify: OK"
