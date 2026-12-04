#!/usr/bin/env bash
# Deploys the session example to the cluster of the current kubectl context.
#   ./deploy.sh           create or update        ./deploy.sh delete      remove everything
set -euo pipefail
cd "$(dirname "$0")"
NS=oa-session-example
if [[ "${1:-}" == delete ]]; then
  kubectl delete namespace "$NS" --ignore-not-found
  exit 0
fi
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "$NS" create configmap app --from-file=app.py --dry-run=client -o yaml | kubectl apply -f -
# The key seals what the connector stores; a new key drops the stored sessions, so it is made once.
kubectl -n "$NS" get secret connector >/dev/null 2>&1 ||
  kubectl -n "$NS" create secret generic connector --from-literal=STORE_ENCRYPTION_KEY="$(openssl rand -base64 32)"
# The Quick client uses the secret of the live connector: its hash is copied, never shown.
kubectl -n "$NS" get secret connector -o jsonpath='{.data.QUICK_CLIENT_SECRET_SHA256}' | grep -q . ||
  kubectl -n "$NS" patch secret connector --type merge -p "{\"data\":{\"QUICK_CLIENT_SECRET_SHA256\":\"$(
    kubectl -n oa-mcp get secret oa-mcp-connector -o jsonpath='{.data.QUICK_CLIENT_SECRET_SHA256}')\"}}" >/dev/null
kubectl apply -f kubernetes.yaml
kubectl -n "$NS" rollout restart deploy/app deploy/connector >/dev/null   # app.py or the configuration may have changed
for d in redis app connector; do kubectl -n "$NS" rollout status "deploy/$d" --timeout=300s; done
