"""Offline tests for scripts/proxy_route.py: the Kubernetes objects and the CloudFront behavior."""
import argparse
import copy
import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "proxy_route", Path(__file__).resolve().parents[1] / "scripts" / "proxy_route.py")
pr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr)

# Shape of the real distribution: the Feishu route first, then the platform's own patterns.
CFG = {
    "Origins": {"Quantity": 2, "Items": [
        {"Id": "EnvoyGatewayNLB", "CustomHeaders": {"Quantity": 1, "Items": [
            {"HeaderName": "X-CloudFront-Secret", "HeaderValue": "s3cret"}]}},
        {"Id": "feishu-sso-bridge", "CustomHeaders": {"Quantity": 0}}]},
    "CacheBehaviors": {"Quantity": 3, "Items": [
        {"PathPattern": "/feishu-sso/*", "TargetOriginId": "feishu-sso-bridge"},
        {"PathPattern": "/api/*", "TargetOriginId": "EnvoyGatewayNLB"},
        {"PathPattern": "/*/v1/*", "TargetOriginId": "EnvoyGatewayNLB"}]},
}


def objects(**kw):
    args = dict(name="quick-proxy", namespace="quick-proxy", prefix=pr.PREFIX,
                upstream=pr.parse_upstream(pr.DEFAULT_UPSTREAM), hosts=["d111.cloudfront.net"], gateway="eg",
                gateway_namespace="envoy-gateway-system", strip_headers=["X-CloudFront-Secret"])
    args.update(kw)
    return {o["kind"]: o for o in pr.manifests(**args)}


@pytest.mark.parametrize("url,host,port", [
    ("https://www.example.com/", "www.example.com", 443),
    ("https://OA.Example.com", "oa.example.com", 443),
    ("https://oa.example.com:8443/", "oa.example.com", 8443),
])
def test_upstream_is_host_and_port(url, host, port):
    assert pr.parse_upstream(url) == pr.Upstream(host, port)


@pytest.mark.parametrize("url", [
    "http://www.example.com/",        # clear text over the internet
    "https://www.example.com/base",   # the request path is forwarded unchanged
    "https://www.example.com/?a=1",
    "https://user:pw@www.example.com/",
    "https://10.0.0.5/",              # TLS validation and the FQDN backend need a name
    "https://localhost/",
    "www.example.com",
])
def test_upstream_rejects_what_the_route_cannot_express(url):
    with pytest.raises(ValueError):
        pr.parse_upstream(url)


def test_default_upstream_round_trips():
    assert pr.parse_upstream(pr.DEFAULT_UPSTREAM).url == pr.DEFAULT_UPSTREAM
    assert pr.parse_upstream("https://oa.example.com:8443").url == "https://oa.example.com:8443/"


def test_route_forwards_the_prefix_to_the_upstream_host():
    o = objects()
    rule = o["HTTPRoute"]["spec"]["rules"][0]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/_/proxy"}}]
    assert o["HTTPRoute"]["spec"]["hostnames"] == ["d111.cloudfront.net"]
    filters = {f["type"]: f for f in rule["filters"]}
    # Host is rewritten; the path is not, so /_/proxy/<customer>/x arrives as /_/proxy/<customer>/x.
    assert filters["URLRewrite"]["urlRewrite"] == {"hostname": "www.example.com"}
    assert rule["backendRefs"] == [{"group": "gateway.envoyproxy.io", "kind": "Backend", "name": "quick-proxy-upstream"}]
    assert o["Backend"]["spec"]["endpoints"] == [{"fqdn": {"hostname": "www.example.com", "port": 443}}]


def test_static_egress_needs_ipv4_only_resolution():
    # IPv6 leaves the cluster with the pod's own address; only IPv4 goes through the NAT gateways.
    policy = objects()["BackendTrafficPolicy"]["spec"]
    assert policy["dns"] == {"lookupFamily": "IPv4"}
    assert policy["targetRefs"] == [{"group": "gateway.networking.k8s.io", "kind": "HTTPRoute", "name": "quick-proxy"}]


def test_idle_upstream_connections_close_before_the_nat_gateway_drops_them():
    # The NAT gateway drops a flow after 350 s without traffic and resets the next packet (AWS
    # documentation), so Envoy must close idle connections first. Streams are not affected: they
    # have no request timeout.
    timeout = objects()["BackendTrafficPolicy"]["spec"]["timeout"]["http"]
    assert timeout["connectionIdleTimeout"].endswith("s") and int(timeout["connectionIdleTimeout"][:-1]) < 350
    assert timeout["requestTimeout"] == "0s"


def test_nothing_on_the_route_may_be_cached_downstream():
    filters = {f["type"]: f for f in objects()["HTTPRoute"]["spec"]["rules"][0]["filters"]}
    assert filters["ResponseHeaderModifier"]["responseHeaderModifier"]["set"] == [
        {"name": "Cache-Control", "value": "no-store"}]


def test_platform_secret_header_does_not_reach_the_customer():
    assert pr.origin_headers(CFG, "EnvoyGatewayNLB") == ["X-CloudFront-Secret"]
    filters = {f["type"]: f for f in objects()["HTTPRoute"]["spec"]["rules"][0]["filters"]}
    assert filters["RequestHeaderModifier"]["requestHeaderModifier"] == {"remove": ["X-CloudFront-Secret"]}
    no_headers = {f["type"] for f in objects(strip_headers=[])["HTTPRoute"]["spec"]["rules"][0]["filters"]}
    assert "RequestHeaderModifier" not in no_headers  # an empty filter is rejected by the API
    with pytest.raises(SystemExit):
        pr.origin_headers(CFG, "missing")


def test_upstream_certificate_is_validated_against_its_name():
    o = objects(upstream=pr.parse_upstream("https://oa.example.com:8443/"))
    tls = o["BackendTLSPolicy"]["spec"]
    assert tls["validation"] == {"wellKnownCACertificates": "System", "hostname": "oa.example.com"}
    assert tls["targetRefs"] == [{"group": "gateway.envoyproxy.io", "kind": "Backend", "name": "quick-proxy-upstream"}]
    assert o["Backend"]["spec"]["endpoints"][0]["fqdn"] == {"hostname": "oa.example.com", "port": 8443}


def test_behavior_disables_caching_and_passes_every_method():
    b = pr.behavior("EnvoyGatewayNLB")
    assert b["PathPattern"] == "/_/proxy/*" and b["TargetOriginId"] == "EnvoyGatewayNLB"
    assert b["CachePolicyId"] == "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"  # Managed-CachingDisabled
    assert b["OriginRequestPolicyId"] == "216adef6-5c7f-47e4-b989-5492eafa07d3"  # Managed-AllViewer
    assert sorted(b["AllowedMethods"]["Items"]) == ["DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"]
    assert b["ViewerProtocolPolicy"] == "https-only" and b["Compress"] is False
    assert "ResponseHeadersPolicyId" not in b and "ForwardedValues" not in b


def test_behavior_goes_before_patterns_that_match_the_same_paths():
    cfg = copy.deepcopy(CFG)
    assert pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB")) is True
    paths = [b["PathPattern"] for b in cfg["CacheBehaviors"]["Items"]]
    assert paths == ["/_/proxy/*", "/feishu-sso/*", "/api/*", "/*/v1/*"] and cfg["CacheBehaviors"]["Quantity"] == 4
    assert cfg["Origins"] == CFG["Origins"]  # origins are not touched


def test_apply_twice_changes_nothing():
    cfg = copy.deepcopy(CFG)
    pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB"))
    # CloudFront returns method lists in another order and adds fields of its own.
    mine = cfg["CacheBehaviors"]["Items"][0]
    mine["AllowedMethods"]["Items"].reverse()
    mine["ResponseHeadersPolicyId"] = None
    before = copy.deepcopy(cfg)
    assert pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB")) is False and cfg == before


def test_behavior_is_moved_up_when_another_pattern_shadows_it():
    cfg = copy.deepcopy(CFG)
    cfg["CacheBehaviors"]["Items"].append(pr.behavior("EnvoyGatewayNLB"))  # after /*/v1/*
    assert pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB")) is True
    assert [b["PathPattern"] for b in cfg["CacheBehaviors"]["Items"]][0] == "/_/proxy/*"
    # Unrelated patterns in front (a later Feishu redeploy puts /feishu-sso/* first) are fine.
    cfg["CacheBehaviors"]["Items"].insert(0, cfg["CacheBehaviors"]["Items"].pop(1))
    assert cfg["CacheBehaviors"]["Items"][0]["PathPattern"] == "/feishu-sso/*"
    assert pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB")) is False


def test_changed_behavior_is_replaced_not_duplicated():
    cfg = copy.deepcopy(CFG)
    stale = pr.behavior("EnvoyGatewayNLB")
    stale["CachePolicyId"] = "some-caching-policy"
    cfg["CacheBehaviors"]["Items"].insert(0, stale)
    assert pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB")) is True
    mine = [b for b in cfg["CacheBehaviors"]["Items"] if b["PathPattern"] == "/_/proxy/*"]
    assert len(mine) == 1 and mine[0]["CachePolicyId"] == pr.CACHING_DISABLED


@pytest.mark.parametrize("pattern,shadows", [
    ("/*/v1/*", True), ("/*", True), ("*", True), ("/_/*", True), ("/_/proxy/acme/*", True),
    ("/api/*", False), ("/feishu-sso/*", False), ("/.well-known/*", False), ("/_/other/*", False),
])
def test_may_shadow(pattern, shadows):
    assert pr.may_shadow(pattern) is shadows


def test_delete_removes_only_the_proxy_behavior():
    cfg = copy.deepcopy(CFG)
    assert pr.without_behavior(cfg) is False and cfg == CFG
    pr.with_behavior(cfg, pr.behavior("EnvoyGatewayNLB"))
    assert pr.without_behavior(cfg) is True and cfg == CFG


def test_temporary_routes_are_separate_objects():
    main, temp = objects(), objects(name="selftest-1", prefix="/_/proxy/__selftest-1")
    assert {o["metadata"]["name"] for o in main.values()}.isdisjoint(o["metadata"]["name"] for o in temp.values())
    assert all(o["metadata"]["labels"]["app.kubernetes.io/name"] == "selftest-1" for o in temp.values())
    assert temp["BackendTrafficPolicy"]["spec"]["dns"] == {"lookupFamily": "IPv4"}  # same rules as the real route


class FakeEks:
    def describe_cluster(self, name):
        assert name == "nxdev"
        return {"cluster": {"resourcesVpcConfig": {"vpcId": "vpc-1"}}}


class FakeEc2:
    def __init__(self, gateways):
        self.gateways = gateways

    def describe_nat_gateways(self, Filter):
        # Only gateways of the cluster's VPC that can carry traffic now.
        assert {"Name": "vpc-id", "Values": ["vpc-1"]} in Filter and {"Name": "state", "Values": ["available"]} in Filter
        return {"NatGateways": self.gateways}


def fake_aws(monkeypatch, gateways):
    clients = {"eks": FakeEks(), "ec2": FakeEc2(gateways)}
    monkeypatch.setattr(pr, "aws", lambda service, a: clients[service])
    return argparse.Namespace(cluster="nxdev", region="us-west-2")


def test_egress_ips_are_the_elastic_ips_of_the_public_nat_gateways(monkeypatch):
    a = fake_aws(monkeypatch, [
        {"ConnectivityType": "public", "NatGatewayAddresses": [{"PublicIp": "52.10.34.97", "PrivateIp": "10.8.5.21"}]},
        # a gateway with a second Elastic IP uses both as source addresses
        {"ConnectivityType": "public", "NatGatewayAddresses": [{"PublicIp": "44.245.183.134"}, {"PublicIp": "44.245.183.135"}]},
        # a private NAT gateway has no Elastic IP and does not lead to the internet
        {"ConnectivityType": "private", "NatGatewayAddresses": [{"PrivateIp": "10.8.9.9"}]},
    ])
    assert pr.egress_ips(a) == ["44.245.183.134", "44.245.183.135", "52.10.34.97"]


def test_egress_command_prints_one_address_per_line(monkeypatch, capsys):
    a = fake_aws(monkeypatch, [
        {"ConnectivityType": "public", "NatGatewayAddresses": [{"PublicIp": "52.13.14.73"}]},
        {"ConnectivityType": "public", "NatGatewayAddresses": [{"PublicIp": "52.10.34.97"}]},
    ])
    pr.cmd_egress(a)
    assert capsys.readouterr().out == "52.10.34.97\n52.13.14.73\n"


def test_egress_command_fails_when_the_cluster_has_no_static_egress(monkeypatch, capsys):
    a = fake_aws(monkeypatch, [{"ConnectivityType": "private", "NatGatewayAddresses": [{"PrivateIp": "10.8.9.9"}]}])
    with pytest.raises(SystemExit, match="no static egress IP"):
        pr.cmd_egress(a)
    assert capsys.readouterr().out == ""


# --- customer routes: /_/proxy/<id>/* -> upstream, prefix removed ---------------------------------
def test_customer_route_strips_its_prefix_and_names_the_public_address():
    name, prefix = pr.customer_route("customer101")
    assert (name, prefix) == ("quick-proxy-customer101", "/_/proxy/customer101")
    o = objects(name=name, prefix=prefix, strip_prefix=True, hosts=["d1.cloudfront.net"],
                upstream=pr.parse_upstream("https://mcp-oa.nx.run/"))
    rules = o["HTTPRoute"]["spec"]["rules"]
    rule = rules[0]
    assert rule["matches"] == [{"path": {"type": "PathPrefix", "value": "/_/proxy/customer101"}}]
    # RFC 8414 / RFC 9728 metadata at the host root, for an issuer below the customer prefix.
    for kind, r in zip(pr.WELL_KNOWN, rules[1:], strict=True):
        assert r["matches"] == [{"path": {"type": "PathPrefix", "value": f"/.well-known/{kind}/_/proxy/customer101"}}]
        rw = next(f["urlRewrite"] for f in r["filters"] if f["type"] == "URLRewrite")
        assert rw == {"hostname": "mcp-oa.nx.run",
                      "path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": f"/.well-known/{kind}"}}
        assert [f for f in r["filters"] if f["type"] != "URLRewrite"] == [
            f for f in rule["filters"] if f["type"] != "URLRewrite"]  # same headers as the main rule
    rewrite = next(f["urlRewrite"] for f in rule["filters"] if f["type"] == "URLRewrite")
    assert rewrite == {"hostname": "mcp-oa.nx.run", "path": {"type": "ReplacePrefixMatch", "replacePrefixMatch": "/"}}
    mod = next(f["requestHeaderModifier"] for f in rule["filters"] if f["type"] == "RequestHeaderModifier")
    # "set" replaces whatever the client sent: the upstream trusts these two.
    assert {h["name"]: h["value"] for h in mod["set"]} == {
        "X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Prefix": "/_/proxy/customer101",
        "X-Forwarded-Proto": "https"}


def test_customer_route_keeps_the_properties_of_the_proxy_route():
    name, prefix = pr.customer_route("c1")
    o = objects(name=name, prefix=prefix, strip_prefix=True, hosts=["d1.cloudfront.net"])
    spec = o["BackendTrafficPolicy"]["spec"]
    assert spec["dns"] == {"lookupFamily": "IPv4"}
    assert spec["timeout"]["http"]["connectionIdleTimeout"] == pr.UPSTREAM_IDLE
    filters = o["HTTPRoute"]["spec"]["rules"][0]["filters"]
    assert {"name": "Cache-Control", "value": "no-store"} in next(
        f["responseHeaderModifier"]["set"] for f in filters if f["type"] == "ResponseHeaderModifier")
    base = objects()
    assert {x["metadata"]["name"] for x in o.values()}.isdisjoint({x["metadata"]["name"] for x in base.values()})


def test_customer_route_needs_one_public_host():
    name, prefix = pr.customer_route("c1")
    with pytest.raises(ValueError):
        objects(name=name, prefix=prefix, strip_prefix=True, hosts=["a.example.com", "b.example.com"])


@pytest.mark.parametrize("cid", ["", "A1", "a/b", "a_b", "-a", "a-", "..", "x" * 41])
def test_customer_id_is_a_single_safe_path_segment(cid):
    with pytest.raises(ValueError):
        pr.customer_route(cid)


def test_base_route_is_unchanged_without_a_customer():
    rules = objects()["HTTPRoute"]["spec"]["rules"]
    assert len(rules) == 1
    rule = rules[0]
    rewrite = next(f["urlRewrite"] for f in rule["filters"] if f["type"] == "URLRewrite")
    assert "path" not in rewrite
    assert all("set" not in f.get("requestHeaderModifier", {}) for f in rule["filters"])
