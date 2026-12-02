#!/usr/bin/env bash
# Offline verify: unit + protocol tests (no AWS or Feishu credentials needed).
set -euo pipefail
cd "$(dirname "$0")/.."
[ -x .venv/bin/python ] || { python3 -m venv .venv && .venv/bin/pip install -q -r requirements-dev.txt; }
[ -x .venv/bin/cfn-lint ] && .venv/bin/python -c 'import yaml' 2>/dev/null || .venv/bin/pip install -q -r requirements-dev.txt
.venv/bin/python -m pytest -q -p no:warnings tests
.venv/bin/cfn-lint oa-mcp-proxy/template.yaml
for t in infra/*.yaml; do python3 -I -c "import sys; d=open(sys.argv[1]).read(); assert 'AWSTemplateFormatVersion' in d" "$t"; done
# oa-mcp-connector/ holds only deployment files (the source is aws300/oa-mcp-connector): they must parse.
.venv/bin/python -I -c 'import sys, yaml
for f in sys.argv[1:]:
    docs = [d for d in yaml.safe_load_all(open(f)) if d]
    assert docs, f
cfg = yaml.safe_load(open(sys.argv[1]))
assert [p["name"] for p in cfg["products"]] == ["agentx", "scaffold"], "config.example.yaml: products"' \
  oa-mcp-connector/config.example.yaml oa-mcp-connector/deploy/kubernetes.yaml oa-mcp-connector/deploy/docker-compose.yaml
echo "verify: OK"
