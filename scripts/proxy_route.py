"""Proxy /_/proxy/* on the shared CloudFront distribution to a customer HTTPS endpoint through
Envoy Gateway on EKS, with a static egress IP and no caching anywhere on the path.

  viewer -> CloudFront (behavior /_/proxy/*, CachingDisabled) -> VPC origin -> internal ALB
         -> Envoy Gateway (HTTPRoute, upstream resolved over IPv4 only) -> NAT gateway (Elastic IP)
         -> https://<upstream>/_/proxy/...      (path and query are forwarded unchanged)

With --customer ID the commands work on one customer's route instead, which has its own upstream
and hides the proxy from it:
  https://<host>/_/proxy/<ID>/x  ->  https://<upstream>/x
The upstream gets X-Forwarded-Host and X-Forwarded-Prefix (/_/proxy/<ID>), so a service that
builds absolute URLs (OAuth metadata, redirects) can name itself by its public address. The OAuth
metadata locations at the host root are routed as well:
  https://<host>/.well-known/<kind>/_/proxy/<ID>/x  ->  https://<upstream>/.well-known/<kind>/x
They need a CloudFront behavior that sends /.well-known/* to the same origin; the script does not
create it (distribution E2V3J4KZLOTESV has one, cached for one hour).

Usage: .venv/bin/python scripts/proxy_route.py <command> [options]
  render   print the Kubernetes objects and the CloudFront behavior; changes nothing
  apply    create or update both. --upstream sets where requests go; without it the deployed
           upstream is kept (https://www.example.com/ on first use)
  status   what is deployed, and the egress IPs the customer has to allowlist
  egress   only the static egress IPs, one per line. Needs no kubectl and no CloudFront access,
           just eks:DescribeCluster and ec2:DescribeNatGateways
  verify   live check through CloudFront with a temporary route (deleted afterwards): the egress
           IP is one of the NAT gateway Elastic IPs and nothing on the path caches
  delete   remove the route, its namespace and the CloudFront behavior. With --customer: only
           that customer's route

Why each piece is there (sources in docs/solution.md section 9):
- The cluster is IPv6. Pods reach IPv6 destinations with their own address, which changes with
  every pod; only IPv4 leaves through the NAT gateways. Envoy already prefers IPv4 for a name that
  has both record types (measured); resolving over IPv4 only removes the IPv6 fallback as well.
- The CloudFront origin sends a shared-secret header to the load balancer. It is removed before
  the request leaves for the customer.
- CloudFront matches behaviors in order, so the behavior goes before any pattern that could also
  match /_/proxy/ (for example /*/v1/*).
"""
import argparse
import ipaddress
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import NamedTuple
from urllib.parse import urlsplit

PREFIX = "/_/proxy"
DEFAULT_UPSTREAM = "https://www.example.com/"
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # managed cache policy
ALL_VIEWER = "216adef6-5c7f-47e4-b989-5492eafa07d3"  # managed origin request policy
# AWS, has A and AAAA records. It answers with X-Forwarded-For when that header is present, so the
# temporary route removes the header to get the address of the TCP connection instead.
IP_ECHO = "https://checkip.global.api.aws/"
UPSTREAM_IDLE = "30s"  # must stay well below the NAT gateway's 350 s idle timeout
MANAGED_BY = "proxy-route"
WELL_KNOWN = ("oauth-authorization-server", "oauth-protected-resource", "openid-configuration")
_CUSTOMER = re.compile(r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$")
_HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]([a-z0-9-]{0,61}[a-z0-9])?$")


class Upstream(NamedTuple):
    host: str
    port: int

    @property
    def url(self):
        return f"https://{self.host}/" if self.port == 443 else f"https://{self.host}:{self.port}/"


def parse_upstream(url: str) -> Upstream:
    """https://host[:port]/ only: the request path is forwarded as is, so a base path has no meaning."""
    u = urlsplit(url.strip())
    if u.scheme != "https":
        raise ValueError(f"upstream must start with https:// (got {url!r})")
    if u.path not in ("", "/") or u.query or u.fragment or u.username or u.password:
        raise ValueError(f"upstream must be https://host[:port]/ without path, query or credentials (got {url!r})")
    host = (u.hostname or "").lower().rstrip(".")
    if not _HOST.match(host):
        raise ValueError(f"upstream host must be a DNS name, not an IP address (got {host!r})")
    return Upstream(host, u.port or 443)


# --------------------------------------------------------------------------------------------
# Kubernetes objects
def customer_route(customer):
    """(object name, path prefix) of one customer's route."""
    if not _CUSTOMER.match(customer or ""):
        raise ValueError(f"customer id must be lower-case letters, digits and '-', at most 40 (got {customer!r})")
    return f"quick-proxy-{customer}", f"{PREFIX}/{customer}"


def manifests(*, name, namespace, prefix, upstream: Upstream, hosts, gateway, gateway_namespace, strip_headers,
              strip_prefix=False):
    """Backend + TLS validation + HTTPRoute + traffic policy for one path prefix.

    strip_prefix: the upstream sees the path without `prefix`, and learns the public address from
    X-Forwarded-Host and X-Forwarded-Prefix. Both are set here, so a value sent by the client
    never arrives. That needs exactly one public host."""
    meta = {"namespace": namespace, "labels": {"app.kubernetes.io/managed-by": MANAGED_BY,
                                              "app.kubernetes.io/name": name}}
    backend = f"{name}-upstream"
    rewrite = {"hostname": upstream.host}
    modifier = {}
    if strip_headers:
        modifier["remove"] = sorted(strip_headers)
    if strip_prefix:
        if len(hosts) != 1:
            raise ValueError("a route that strips its prefix needs exactly one public host (--host once)")
        # PathPrefix matches whole segments: /_/proxy/a does not match /_/proxy/ab.
        rewrite["path"] = {"type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}
        modifier["set"] = [{"name": "X-Forwarded-Host", "value": hosts[0]},
                           {"name": "X-Forwarded-Prefix", "value": prefix},
                           {"name": "X-Forwarded-Proto", "value": "https"}]  # the behavior is https-only
    def rule(match, rewrite):
        filters = [{"type": "URLRewrite", "urlRewrite": rewrite}]
        if modifier:
            filters.append({"type": "RequestHeaderModifier", "requestHeaderModifier": modifier})
        filters.append({"type": "ResponseHeaderModifier", "responseHeaderModifier": {
            "set": [{"name": "Cache-Control", "value": "no-store"}]}})
        return {"matches": [{"path": {"type": "PathPrefix", "value": match}}], "filters": filters,
                "backendRefs": [{"group": "gateway.envoyproxy.io", "kind": "Backend", "name": backend}]}

    rules = [rule(prefix, rewrite)]
    if strip_prefix:
        # OAuth metadata of an issuer or resource with a path lives at the host root:
        # /.well-known/<kind>/<path> (RFC 8414 section 3.1, RFC 9728 section 3.1). MCP clients ask
        # there first, so a service behind /_/proxy/<id> must answer there too:
        #   /.well-known/<kind>/_/proxy/<id>/<path>  ->  <upstream>/.well-known/<kind>/<path>
        rules += [rule(f"/.well-known/{kind}{prefix}",
                       {"hostname": upstream.host,
                        "path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": f"/.well-known/{kind}"}})
                  for kind in WELL_KNOWN]
    return [
        {"apiVersion": "gateway.envoyproxy.io/v1alpha1", "kind": "Backend",
         "metadata": {**meta, "name": backend},
         "spec": {"endpoints": [{"fqdn": {"hostname": upstream.host, "port": upstream.port}}]}},
        {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "BackendTLSPolicy",
         "metadata": {**meta, "name": backend},
         "spec": {"targetRefs": [{"group": "gateway.envoyproxy.io", "kind": "Backend", "name": backend}],
                  "validation": {"wellKnownCACertificates": "System", "hostname": upstream.host}}},
        {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
         "metadata": {**meta, "name": name},
         "spec": {
             "parentRefs": [{"name": gateway, "namespace": gateway_namespace, "sectionName": s}
                            for s in ("http", "https")],
             "hostnames": list(hosts),
             "rules": rules}},
        {"apiVersion": "gateway.envoyproxy.io/v1alpha1", "kind": "BackendTrafficPolicy",
         "metadata": {**meta, "name": name},
         "spec": {"targetRefs": [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": name}],
                  # IPv4 only: the static egress IP exists on the NAT gateways, not on the IPv6 path.
                  "dns": {"lookupFamily": "IPv4"},
                  # No request timeout: MCP answers may be long-lived streams (CloudFront still ends
                  # idle ones). Idle upstream connections are closed early: the NAT gateway drops a
                  # flow after 350 s without traffic and resets the next packet, which would be a
                  # 503 for the first request after a quiet period.
                  "timeout": {"http": {"requestTimeout": "0s", "connectionIdleTimeout": UPSTREAM_IDLE}}}},
    ]


def namespace_manifest(namespace):
    return {"apiVersion": "v1", "kind": "Namespace",
            "metadata": {"name": namespace, "labels": {"app.kubernetes.io/managed-by": MANAGED_BY}}}


# --------------------------------------------------------------------------------------------
# CloudFront behavior
def behavior(origin_id, path_pattern=f"{PREFIX}/*"):
    return {
        "PathPattern": path_pattern, "TargetOriginId": origin_id,
        "ViewerProtocolPolicy": "https-only",  # tokens must never travel in clear text, not even once
        "AllowedMethods": {"Quantity": 7, "Items": ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"],
                           "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
        "SmoothStreaming": False, "Compress": False, "FieldLevelEncryptionId": "",
        "LambdaFunctionAssociations": {"Quantity": 0}, "FunctionAssociations": {"Quantity": 0},
        "CachePolicyId": CACHING_DISABLED, "OriginRequestPolicyId": ALL_VIEWER,
        "TrustedSigners": {"Enabled": False, "Quantity": 0}, "TrustedKeyGroups": {"Enabled": False, "Quantity": 0},
        "GrpcConfig": {"Enabled": False},
    }


def _norm(v):
    """CloudFront returns method lists in its own order."""
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, list):
        return sorted((_norm(x) for x in v), key=json.dumps)
    return v


def same_behavior(existing, wanted):
    return all(_norm(existing.get(k)) == _norm(v) for k, v in wanted.items())


def may_shadow(pattern, prefix=f"{PREFIX}/"):
    """Could `pattern` match a path under `prefix`? Compares the literal part before the first wildcard."""
    literal = re.split(r"[*?]", pattern, maxsplit=1)[0]
    return literal.startswith(prefix) or prefix.startswith(literal)


def with_behavior(cfg, wanted):
    """Put `wanted` into the distribution config ahead of every pattern that could match the same
    paths. Returns False when the config already is like that (no update needed)."""
    items = list((cfg.get("CacheBehaviors") or {}).get("Items") or [])
    for i, b in enumerate(items):
        if b["PathPattern"] == wanted["PathPattern"]:
            if same_behavior(b, wanted) and not any(may_shadow(x["PathPattern"]) for x in items[:i]):
                return False
            break
    items = [b for b in items if b["PathPattern"] != wanted["PathPattern"]]
    items.insert(0, wanted)
    cfg["CacheBehaviors"] = {"Quantity": len(items), "Items": items}
    return True


def without_behavior(cfg, path_pattern=f"{PREFIX}/*"):
    items = (cfg.get("CacheBehaviors") or {}).get("Items") or []
    kept = [b for b in items if b["PathPattern"] != path_pattern]
    if len(kept) == len(items):
        return False
    cfg["CacheBehaviors"] = {"Quantity": len(kept), "Items": kept} if kept else {"Quantity": 0}
    return True


def origin_headers(cfg, origin_id):
    """Names of the headers CloudFront adds for this origin; they are secrets of this platform."""
    for o in cfg["Origins"]["Items"]:
        if o["Id"] == origin_id:
            return [h["HeaderName"] for h in (o.get("CustomHeaders") or {}).get("Items") or []]
    raise SystemExit(f"origin {origin_id!r} is not on the distribution "
                     f"(have: {', '.join(o['Id'] for o in cfg['Origins']['Items'])})")


# --------------------------------------------------------------------------------------------
# Live access (AWS, kubectl, HTTP)
def kubectl(*args, stdin=None, check=True):
    r = subprocess.run(["kubectl", *args], input=stdin, capture_output=True, text=True)
    if check and r.returncode:
        raise SystemExit(f"kubectl {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout


def kube_apply(objects):
    print(kubectl("apply", "-f", "-", stdin=json.dumps({"apiVersion": "v1", "kind": "List", "items": objects})).strip())


def deployed_upstream(a, name="quick-proxy"):
    out = kubectl("get", "backends.gateway.envoyproxy.io", f"{name}-upstream", "-n", a.namespace, "-o", "json",
                  check=False)
    if not out:
        return None
    fqdn = json.loads(out)["spec"]["endpoints"][0]["fqdn"]
    return Upstream(fqdn["hostname"], fqdn["port"])


def route_problems(a, name):
    """Conditions that are not True on the route and its policies ([] when everything is accepted)."""
    bad = []
    for kind, obj in (("httproute", name), ("backendtrafficpolicy", name), ("backendtlspolicy", f"{name}-upstream")):
        out = kubectl("get", kind, obj, "-n", a.namespace, "-o", "json", check=False)
        if not out:
            bad.append(f"{kind}/{obj}: not found")
            continue
        st = json.loads(out).get("status") or {}
        groups = st.get("parents") or st.get("ancestors") or []
        if not groups:
            bad.append(f"{kind}/{obj}: no status yet")
        for g in groups:
            bad += [f"{kind}/{obj}: {c['type']}={c['status']} ({c.get('message', '')})"
                    for c in g.get("conditions", []) if c["status"] != "True"]
    return bad


def wait_accepted(a, name, timeout=90):
    end = time.time() + timeout
    while True:
        bad = route_problems(a, name)
        if not bad:
            return
        if time.time() > end:
            raise SystemExit("route was not accepted by Envoy Gateway:\n  " + "\n  ".join(bad))
        time.sleep(3)


def aws(service, a):
    import boto3  # not needed for render or the offline tests
    return boto3.client(service, region_name=a.region)


def egress_ips(a):
    """Elastic IPs of the public NAT gateways in the cluster's VPC: every IPv4 path out of it."""
    vpc = aws("eks", a).describe_cluster(name=a.cluster)["cluster"]["resourcesVpcConfig"]["vpcId"]
    nat = aws("ec2", a).describe_nat_gateways(Filter=[{"Name": "vpc-id", "Values": [vpc]},
                                                      {"Name": "state", "Values": ["available"]}])["NatGateways"]
    return sorted(ad["PublicIp"] for n in nat if n.get("ConnectivityType", "public") == "public"
                  for ad in n["NatGatewayAddresses"] if ad.get("PublicIp"))


def http_get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "proxy-route-verify"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode(errors="replace")


def envoy_hits(a, needle):
    """Answered requests whose path contains `needle`, from the access logs of every Envoy pod.
    Attempts the load balancer dropped before an answer (response code 0) are left out: CloudFront
    repeats those, so they would be counted twice."""
    gw_ns, gw = a.gateway.split("/")
    out = kubectl("logs", "-n", gw_ns, "-c", "envoy", "--since=15m", "--tail=-1", "--max-log-requests=50", "-l",
                  f"gateway.envoyproxy.io/owning-gateway-name={gw},gateway.envoyproxy.io/owning-gateway-namespace={gw_ns}")
    hits = []
    for line in out.splitlines():
        if needle in line:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if entry.get("response_code"):
                hits.append(entry)
    return hits


def wait_hits(a, needle, expected, timeout=60):
    """Envoy writes access logs with a delay of a few seconds; wait until `expected` entries are there."""
    end = time.time() + timeout
    while True:
        hits = envoy_hits(a, needle)
        if len(hits) >= expected or time.time() > end:
            return hits
        time.sleep(5)


# --------------------------------------------------------------------------------------------
# Commands
def plan(a):
    cf = aws("cloudfront", a)
    dist = cf.get_distribution(Id=a.distribution)["Distribution"]
    cfg = dist["DistributionConfig"]
    hosts = a.host or [dist["DomainName"]]
    name, prefix = customer_route(a.customer) if a.customer else ("quick-proxy", PREFIX)
    current = deployed_upstream(a, name)
    if a.customer and not (a.upstream or current):
        raise ValueError(f"customer {a.customer} has no route yet: give --upstream https://host[:port]/")
    upstream = parse_upstream(a.upstream) if a.upstream else current or parse_upstream(DEFAULT_UPSTREAM)
    gw_ns, gw = a.gateway.split("/")
    objs = manifests(name=name, namespace=a.namespace, prefix=prefix, upstream=upstream, hosts=hosts,
                     gateway=gw, gateway_namespace=gw_ns, strip_headers=origin_headers(cfg, a.origin),
                     strip_prefix=bool(a.customer))
    return cf, dist, hosts, upstream, objs


def route_name(a):
    return customer_route(a.customer)[0] if a.customer else "quick-proxy"


def cmd_render(a):
    _, _, _, _, objs = plan(a)
    print(json.dumps({"kubernetes": [namespace_manifest(a.namespace), *objs], "cloudfront": behavior(a.origin)},
                     indent=2))


def cmd_apply(a):
    cf, _, hosts, upstream, objs = plan(a)
    kube_apply([namespace_manifest(a.namespace), *objs])
    wait_accepted(a, route_name(a))
    got = cf.get_distribution_config(Id=a.distribution)
    cfg = got["DistributionConfig"]
    if with_behavior(cfg, behavior(a.origin)):
        cf.update_distribution(Id=a.distribution, IfMatch=got["ETag"], DistributionConfig=cfg)
        print(f"cloudfront: behavior {PREFIX}/* written to {a.distribution}")
        if not a.no_wait:
            print("cloudfront: waiting for the change to reach the edge locations (a few minutes)")
            cf.get_waiter("distribution_deployed").wait(Id=a.distribution, WaiterConfig={"Delay": 20, "MaxAttempts": 60})
    else:
        print(f"cloudfront: behavior {PREFIX}/* already in place")
    for h in hosts:
        if a.customer:
            print(f"https://{h}{PREFIX}/{a.customer}/...  ->  {upstream.url}...")
        else:
            print(f"https://{h}{PREFIX}/...  ->  {upstream.url}{PREFIX.lstrip('/')}/...")
    print("egress IPs to allowlist:", ", ".join(egress_ips(a)))


def cmd_status(a):
    cf, dist, hosts, _, _ = plan(a)
    items = dist["DistributionConfig"].get("CacheBehaviors", {}).get("Items") or []
    pos = next((i for i, b in enumerate(items) if b["PathPattern"] == f"{PREFIX}/*"), None)
    if pos is None:
        print(f"cloudfront: no behavior {PREFIX}/* on {a.distribution}")
    else:
        ok = same_behavior(items[pos], behavior(a.origin)) and not any(may_shadow(b["PathPattern"]) for b in items[:pos])
        print(f"cloudfront: behavior {PREFIX}/* at position {pos}, {'as expected' if ok else 'DIFFERS - run apply'}; "
              f"distribution {dist['Status']}")
    up = deployed_upstream(a, route_name(a))
    print(f"upstream of {PREFIX}/{a.customer}/*:" if a.customer else "upstream:", up.url if up else "not deployed")
    if up:
        bad = route_problems(a, route_name(a))
        print("route:", "accepted" if not bad else "; ".join(bad))
        print("hosts:", ", ".join(hosts))
    print("egress IPs to allowlist:", ", ".join(egress_ips(a)))


def cmd_egress(a):
    ips = egress_ips(a)
    if not ips:
        raise SystemExit(f"no public NAT gateway in the VPC of cluster {a.cluster}: it has no static egress IP")
    print("\n".join(ips))


def cmd_verify(a):
    cf, dist, hosts, upstream, _ = plan(a)
    host = hosts[0]
    failures = []

    def check(ok, what):
        print(("PASS  " if ok else "FAIL  ") + what)
        if not ok:
            failures.append(what)

    items = dist["DistributionConfig"].get("CacheBehaviors", {}).get("Items") or []
    pos = next((i for i, b in enumerate(items) if b["PathPattern"] == f"{PREFIX}/*"), None)
    check(pos is not None and same_behavior(items[pos], behavior(a.origin))
          and not any(may_shadow(b["PathPattern"]) for b in items[:pos or 0]) and dist["Status"] == "Deployed",
          f"CloudFront behavior {PREFIX}/* uses CachingDisabled, is not shadowed, distribution is Deployed")
    eips = egress_ips(a)
    check(bool(eips), f"NAT gateway Elastic IPs: {', '.join(eips)}")

    tag = time.strftime("%Y%m%d%H%M%S")
    name, prefix = f"selftest-{tag}", f"{PREFIX}/__selftest-{tag}"
    gw_ns, gw = a.gateway.split("/")
    temp = manifests(name=name, namespace=a.namespace, prefix=prefix, upstream=parse_upstream(IP_ECHO), hosts=hosts,
                     gateway=gw, gateway_namespace=gw_ns,
                     strip_headers=[*origin_headers(dist["DistributionConfig"], a.origin), "X-Forwarded-For"])
    print(f"creating temporary route {prefix} -> {IP_ECHO}")
    kube_apply(temp)
    try:
        wait_accepted(a, name)
        url = f"https://{host}{prefix}/ip"
        end = time.time() + 120
        while http_get(url)[0] != 200 and time.time() < end:  # until every Envoy pod has the route
            time.sleep(3)
        seen, cache_headers = [], set()
        for i in range(a.requests):
            status, headers, body = http_get(f"{url}?n={i}")
            seen.append(body.strip() if status == 200 else f"HTTP {status}")
            cache_headers.add((headers.get("x-cache"), headers.get("cache-control"), headers.get("age")))
            time.sleep(0.2)
        distinct = sorted(set(seen))
        check(all(ip in eips for ip in distinct), f"egress IP over {a.requests} requests: {', '.join(distinct)}")
        check(all(_is_v4(ip) for ip in distinct), "upstream connections use IPv4 (the IPv6 path has no fixed address)")
        check(cache_headers == {("Miss from cloudfront", "no-store", None)},
              f"every response: x-cache=Miss from cloudfront, cache-control=no-store, no age header ({sorted(map(str, cache_headers))})")

        same = f"{prefix}/same"
        for _ in range(5):
            http_get(f"https://{host}{same}")
        hits = wait_hits(a, same, 5)
        check(len(hits) == 5, f"5 identical GETs reached Envoy 5 times (saw {len(hits)}): CloudFront and the ALB cached nothing")
        local = sorted({str(h.get("upstream_local_address")).rsplit(":", 1)[0] for h in hits})
        print(f"      Envoy upstream source addresses (before NAT): {', '.join(local)}")

        err = f"{PREFIX}/__nocache-{tag}"
        codes = [http_get(f"https://{host}{err}")[0] for _ in range(3)]
        hits = wait_hits(a, err, 3)
        check(len(hits) == 3, f"3 identical GETs to {upstream.url} (HTTP {sorted(set(codes))}) reached Envoy "
                              f"3 times (saw {len(hits)}): error responses are not cached either")
    finally:
        kubectl("delete", "httproute,backendtrafficpolicy,backendtlspolicy,backends.gateway.envoyproxy.io", "-n",
                a.namespace, "-l", f"app.kubernetes.io/name={name}", "--ignore-not-found")
        print("deleted temporary route")
    if failures:
        raise SystemExit(f"verify: {len(failures)} check(s) FAILED")
    print("verify: OK")


def _is_v4(s):
    try:
        return ipaddress.ip_address(s).version == 4
    except ValueError:
        return False


def cmd_delete(a):
    if a.customer:
        name = customer_route(a.customer)[0]
        print(kubectl("delete", "httproute,backendtrafficpolicy,backendtlspolicy,backends.gateway.envoyproxy.io", "-n",
                      a.namespace, "-l", f"app.kubernetes.io/name={name}", "--ignore-not-found").strip())
        return
    cf = aws("cloudfront", a)
    got = cf.get_distribution_config(Id=a.distribution)
    cfg = got["DistributionConfig"]
    if without_behavior(cfg):
        cf.update_distribution(Id=a.distribution, IfMatch=got["ETag"], DistributionConfig=cfg)
        print(f"cloudfront: behavior {PREFIX}/* removed")
    print(kubectl("delete", "namespace", a.namespace, "--ignore-not-found").strip())


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["render", "apply", "status", "egress", "verify", "delete"])
    p.add_argument("--upstream", help=f"https://host[:port]/ (first use: {DEFAULT_UPSTREAM})")
    p.add_argument("--customer", help="work on the route of one customer: /_/proxy/<ID>/* -> upstream, prefix removed")
    p.add_argument("--distribution", default="E2V3J4KZLOTESV", help="CloudFront distribution id")
    p.add_argument("--origin", default="EnvoyGatewayNLB", help="origin id of the VPC origin in front of Envoy Gateway")
    p.add_argument("--host", action="append", help="public host name of the route (default: the distribution's domain)")
    p.add_argument("--cluster", default="nxdev", help="EKS cluster (kubectl must already point at it)")
    p.add_argument("--region", default="us-west-2", help="region of the cluster")
    p.add_argument("--gateway", default="envoy-gateway-system/eg", help="namespace/name of the Gateway")
    p.add_argument("--namespace", default="quick-proxy", help="namespace for the route objects")
    p.add_argument("--requests", type=int, default=30, help="verify: requests used to sample the egress IP")
    p.add_argument("--no-wait", action="store_true", help="apply: do not wait for CloudFront to finish deploying")
    a = p.parse_args(argv)
    try:
        {"render": cmd_render, "apply": cmd_apply, "status": cmd_status, "egress": cmd_egress,
         "verify": cmd_verify, "delete": cmd_delete}[a.command](a)
    except ValueError as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main(sys.argv[1:])
