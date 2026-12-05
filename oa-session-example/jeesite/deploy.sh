#!/bin/bash
# Deploys JeeSite into namespace oa-example (kubernetes.yaml) and points oa-iframe-example.nx.run
# at it. The first run creates the Secrets: the database password, and the mock account of
# JeeSite (user mock, a random password) that verify.py and people use. Read the password with
#   kubectl -n oa-example get secret jeesite-login -o jsonpath='{.data.password}' | base64 -d
# The SQL that sets it holds a hash only. All other accounts of JeeSite's demo data get a
# random password nobody knows (the default one is public, and the site is reachable).
#   ./deploy.sh          apply; the database is filled again when its pod restarts
#   ./deploy.sh delete   remove the namespace (oa-iframe-example.nx.run then has no application)
# The connector's side is the product iframe in ../kubernetes.yaml. It was removed on 2026-12-05
# together with this deployment and the image: README.md, 重新部署, before running this again.
set -euo pipefail
cd "$(dirname "$0")"
NS=oa-example
if [[ "${1:-}" == delete ]]; then
  kubectl delete namespace "$NS" --ignore-not-found
  kubectl -n oa-session-example delete referencegrant oa-example-routes --ignore-not-found
  exit 0
fi
kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f -
if ! kubectl -n "$NS" get secret jeesite-login >/dev/null 2>&1; then
  python3 - "$NS" <<'PY'
import base64, hashlib, json, os, secrets, subprocess, sys
ns = sys.argv[1]
def jeesite_hash(plain):
    """AuthorizingRealm.encryptPassword of JeeSite 4.1: 8 bytes of salt, 1024 rounds of SHA-1."""
    salt = os.urandom(8)
    r = hashlib.sha1(salt + plain.encode()).digest()
    for _ in range(1023):
        r = hashlib.sha1(r).digest()
    return salt.hex() + r.hex()
password = secrets.token_urlsafe(15)
sql = ("UPDATE jeesite.js_sys_user SET password = '%s' WHERE user_code <> 'admin';\n" % jeesite_hash(secrets.token_urlsafe(24)) +
       "UPDATE jeesite.js_sys_user SET login_code = 'mock', user_name = 'Mock 用户', password = '%s' WHERE user_code = 'admin';\n"
       % jeesite_hash(password))
def secret(name, data):
    obj = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": ns},
           "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}
    subprocess.run(["kubectl", "apply", "-f", "-"], input=json.dumps(obj).encode(), check=True, stdout=subprocess.DEVNULL)
secret("jeesite-db", {"password": secrets.token_urlsafe(18)})
secret("jeesite-init", {"90-mock-user.sql": sql})
secret("jeesite-login", {"username": "mock", "password": password})
print("created the Secrets jeesite-db, jeesite-init and jeesite-login")
PY
fi
# oa-iframe-example.nx.run moves from the route of oa-session-example to the one here.
kubectl -n oa-session-example get httproute oa-session-example -o json | python3 -c '
import json, sys
r = json.load(sys.stdin)
r["spec"]["hostnames"] = [h for h in r["spec"]["hostnames"] if h != "oa-iframe-example.nx.run"]
for k in ("resourceVersion", "uid", "creationTimestamp", "generation", "managedFields"):
    r["metadata"].pop(k, None)
r.pop("status", None)
print(json.dumps(r))' | kubectl apply -f - >/dev/null
kubectl apply -f kubernetes.yaml
kubectl -n "$NS" rollout status deploy/db --timeout=300s
kubectl -n "$NS" rollout status deploy/jeesite --timeout=600s
