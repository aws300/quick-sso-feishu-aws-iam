"""Offline tests for oa-mcp-proxy/template.yaml.

- the network, load balancer, ECS and CloudFront settings the design depends on;
- the Envoy configuration CloudFormation builds from the parameters (oa-mcp-proxy/tests/render.py),
  and, if Docker has the pinned image locally, `envoy --mode validate` on it;
- the inline custom-resource Lambda, against fake AWS clients.
"""
import copy
import importlib.util
import io
import json
import shutil
import subprocess
import types
from pathlib import Path

import pytest
import yaml

TEMPLATE = Path(__file__).resolve().parents[1] / "oa-mcp-proxy" / "template.yaml"
CACHING_DISABLED = "4135ea2d-6df8-44a3-9df3-4b5a84be39ad"
ALL_VIEWER_AND_CLOUDFRONT_HEADERS = "33f36d7e-f396-46d9-90e0-52428a34d9dc"


class Tag(dict):
    """A CloudFormation intrinsic, kept as {"!Ref": value} so tests can look inside."""


class Loader(yaml.SafeLoader):
    pass


def _tag(loader, suffix, node):
    if isinstance(node, yaml.ScalarNode):
        value = loader.construct_scalar(node)
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return Tag({"!" + suffix: value})


Loader.add_multi_constructor("!", _tag)
T = yaml.load(TEMPLATE.read_text(), Loader=Loader)
R = T["Resources"]


def props(name):
    return R[name]["Properties"]


def ref(name):
    return {"!Ref": name}


def getatt(value):
    return {"!GetAtt": value}


# --------------------------------------------------------------------------------------------
# Network
def test_proxy_subnets_are_ipv6_only_with_dns64():
    for name in ("ProxySubnet1", "ProxySubnet2"):
        p = props(name)
        assert p["Ipv6Native"] is True and p["EnableDns64"] is True and p["AssignIpv6AddressOnCreation"] is True
        assert "CidrBlock" not in p  # an IPv6-only subnet has no IPv4 range
        assert p["PrivateDnsNameOptionsOnLaunch"]["HostnameType"] == "resource-name"


def test_alb_and_public_subnets_are_dual_stack():
    for name in ("PublicSubnet1", "PublicSubnet2", "AlbSubnet1", "AlbSubnet2"):
        p = props(name)
        assert "CidrBlock" in p and "Ipv6CidrBlock" in p and "Ipv6Native" not in p
        assert p["MapPublicIpOnLaunch"] is False
        assert R[name]["DependsOn"] == "VpcIpv6Cidr"


def test_every_subnet_gets_its_own_64():
    blocks = [props(n)["Ipv6CidrBlock"]["!Select"] for n in R if R[n]["Type"] == "AWS::EC2::Subnet"]
    assert sorted(b[0] for b in blocks) == [0, 1, 2, 3, 4, 5]
    assert all(b[1]["!Cidr"][1:] == [6, 64] for b in blocks)


def routes_of(table):
    return {props(n).get("DestinationIpv6CidrBlock") or props(n).get("DestinationCidrBlock"): props(n)
            for n in R if R[n]["Type"] == "AWS::EC2::Route" and props(n)["RouteTableId"] == ref(table)}


def test_proxy_routes_ipv6_out_eigw_and_nat64_to_the_nat_gateway():
    one, two = routes_of("ProxyRouteTable1"), routes_of("ProxyRouteTable2")
    assert set(one) == set(two) == {"::/0", "64:ff9b::/96"}  # no IPv4 route at all
    for table in (one, two):
        assert table["::/0"]["EgressOnlyInternetGatewayId"] == ref("EgressOnlyInternetGateway")
    assert one["64:ff9b::/96"]["NatGatewayId"] == ref("NatGateway1")
    # zone 2 uses its own NAT gateway, or the only one when NatGatewayCount is 1
    assert two["64:ff9b::/96"]["NatGatewayId"] == {"!If": ["TwoNatGateways", ref("NatGateway2"), ref("NatGateway1")]}


def test_public_routes_and_alb_routes():
    assert {k: v["GatewayId"] for k, v in routes_of("PublicRouteTable").items()} == {
        "0.0.0.0/0": ref("InternetGateway"), "::/0": ref("InternetGateway")}
    assert {k: v["EgressOnlyInternetGatewayId"] for k, v in routes_of("AlbRouteTable").items()} == {
        "::/0": ref("EgressOnlyInternetGateway")}
    for nat in ("NatGateway1", "NatGateway2"):
        assert props(nat)["SubnetId"]["!Ref"].startswith("PublicSubnet")
    assert R["NatGateway2"]["Condition"] == R["NatEip2"]["Condition"] == "TwoNatGateways"


# --------------------------------------------------------------------------------------------
# Security groups
ALB_GROUPS = {"AlbSecurityGroup": "CloudFrontPrefixLists.Ipv4", "AlbSecurityGroupIpv6": "CloudFrontPrefixLists.Ipv6"}
# Weight of an AWS-managed prefix list = rules it takes in a security group; CloudFront: 55
# (https://docs.aws.amazon.com/vpc/latest/userguide/working-with-aws-managed-prefix-lists.html).
CLOUDFRONT_PREFIX_LIST_WEIGHT = 55
DEFAULT_RULES_PER_SECURITY_GROUP = 60


def _ingress_of(group):
    inline = props(group).get("SecurityGroupIngress", [])
    return inline + [props(n) for n in R if R[n]["Type"] == "AWS::EC2::SecurityGroupIngress"
                     and props(n)["GroupId"] == getatt(f"{group}.GroupId")]


def test_alb_accepts_only_cloudfront_prefix_lists_on_the_listener_port():
    assert props("LoadBalancer")["SecurityGroups"] == [getatt(f"{g}.GroupId") for g in ALB_GROUPS]
    port = {"!If": ["AlbHttps", 443, 80]}
    for group, prefix_list in ALB_GROUPS.items():
        ingress = _ingress_of(group)
        assert [i["SourcePrefixListId"]["!GetAtt"] for i in ingress] == [prefix_list]
        assert all(i["FromPort"] == i["ToPort"] == port and i["IpProtocol"] == "tcp" for i in ingress)
        assert props(group)["SecurityGroupEgress"] == [{
            "IpProtocol": "tcp", "FromPort": 8080, "ToPort": 8080,
            "DestinationSecurityGroupId": getatt("ProxySecurityGroup.GroupId"), "Description": "to the Envoy tasks"}]


def test_every_security_group_fits_the_default_rule_quota():
    """A prefix-list rule counts its weight against both the IPv4 and the IPv6 quota of its group:
    the two CloudFront lists (55 + 55) in one group fail with RulesPerSecurityGroupLimitExceeded
    (live, us-east-1, 2026-12-02). So: at most one CloudFront list per group, total <= 60."""
    for group in (n for n in R if R[n]["Type"] == "AWS::EC2::SecurityGroup"):
        ingress = _ingress_of(group)
        prefix_lists = [i for i in ingress if "SourcePrefixListId" in i]
        assert len(prefix_lists) <= 1, group
        weight = CLOUDFRONT_PREFIX_LIST_WEIGHT * len(prefix_lists) + len(ingress) - len(prefix_lists)
        assert weight <= DEFAULT_RULES_PER_SECURITY_GROUP, group


def test_tasks_accept_only_the_alb_on_8080_and_go_out_on_443_80():
    ingress = [props(n) for n in R if R[n]["Type"] == "AWS::EC2::SecurityGroupIngress"
               and props(n)["GroupId"] == getatt("ProxySecurityGroup.GroupId")]
    assert ingress == [{"GroupId": getatt("ProxySecurityGroup.GroupId"), "IpProtocol": "tcp", "FromPort": 8080,
                        "ToPort": 8080, "SourceSecurityGroupId": getatt("AlbSecurityGroup.GroupId"),
                        "Description": "from the internal ALB"}]
    egress = {(e["FromPort"], e.get("CidrIpv6") or e.get("CidrIp")) for e in props("ProxySecurityGroup")["SecurityGroupEgress"]}
    assert egress == {(443, "::/0"), (80, "::/0"), (443, "0.0.0.0/0"), (80, "0.0.0.0/0")}
    assert R["ProxyEgressTargetPortIpv6"]["Condition"] == "CustomTargetPort"


# --------------------------------------------------------------------------------------------
# Load balancer, ECS
def test_internal_dual_stack_alb_with_an_ipv6_target_group():
    lb = props("LoadBalancer")
    assert lb["Scheme"] == "internal" and lb["IpAddressType"] == "dualstack"
    assert lb["Subnets"] == [ref("AlbSubnet1"), ref("AlbSubnet2")]
    assert {"Key": "idle_timeout.timeout_seconds", "Value": ref("AlbIdleTimeout")} in lb["LoadBalancerAttributes"]
    tg = props("TargetGroup")
    assert (tg["TargetType"], tg["IpAddressType"], tg["Port"], tg["HealthCheckPath"]) == ("ip", "ipv6", 8080, "/healthz")
    assert T["Parameters"]["AlbIdleTimeout"]["MinValue"] > 60  # above CloudFront's keep-alive (60 s)


def test_service_runs_in_ipv6_only_subnets_without_public_ip():
    svc = props("Service")
    net = svc["NetworkConfiguration"]["AwsvpcConfiguration"]
    assert net == {"AssignPublicIp": "DISABLED", "Subnets": [ref("ProxySubnet1"), ref("ProxySubnet2")],
                   "SecurityGroups": [getatt("ProxySecurityGroup.GroupId")]}
    assert svc["DeploymentConfiguration"]["DeploymentCircuitBreaker"] == {"Enable": True, "Rollback": True}
    assert svc["LaunchType"] == "FARGATE"
    # the image pull and the logs need the routes before the first task starts
    assert {"ProxyRoute1Ipv6", "ProxyRoute1Nat64", "ProxyRoute2Ipv6", "ProxyRoute2Nat64", "Listener"} <= set(R["Service"]["DependsOn"])
    policy = props("CpuScaling")["TargetTrackingScalingPolicyConfiguration"]
    assert policy["TargetValue"] == 60
    assert policy["PredefinedMetricSpecification"]["PredefinedMetricType"] == "ECSServiceAverageCPUUtilization"
    assert props("ScalableTarget")["MinCapacity"] == ref("MinTasks") and props("ScalableTarget")["MaxCapacity"] == ref("MaxTasks")
    # One task per zone even when idle (target tracking scales in to MinTasks).
    assert T["Parameters"]["MinTasks"]["Default"] == T["Parameters"]["DesiredCount"]["Default"] == 2


def test_task_definition_envoy_from_docker_hub_arm64_readonly_no_task_role():
    td = props("ProxyTaskDefinition")
    assert td["RuntimePlatform"] == {"CpuArchitecture": "ARM64", "OperatingSystemFamily": "LINUX"}
    assert td["NetworkMode"] == "awsvpc" and td["RequiresCompatibilities"] == ["FARGATE"]
    assert "TaskRoleArn" not in td  # the container gets no AWS permissions
    c = td["ContainerDefinitions"][0]
    assert c["Name"] == "envoy" and c["ReadonlyRootFilesystem"] is True and "MountPoints" not in c
    assert c["EntryPoint"] == ["/usr/local/bin/envoy"]
    assert T["Parameters"]["ProxyImage"]["Default"].startswith("envoyproxy/envoy:distroless-v1.40.")
    assert c["RepositoryCredentials"]["!If"][0] == "HasImageCredentials"
    assert props("ProxyLogGroup")["RetentionInDays"] == 14
    assert T["Transform"] == "AWS::LanguageExtensions"  # Fn::ToJsonString


def test_execution_role_can_only_write_logs_and_read_the_two_secrets():
    statements = props("TaskExecutionRole")["Policies"][0]["PolicyDocument"]["Statement"]
    assert statements[0] == {"Effect": "Allow", "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                             "Resource": getatt("ProxyLogGroup.Arn")}
    conditional = [s["!If"] for s in statements[1:]]
    assert [(c[0], c[1]["Action"], c[1]["Resource"]) for c in conditional] == [
        ("HasOriginSecret", "secretsmanager:GetSecretValue", ref("OriginSecretArn")),
        ("HasImageCredentials", "secretsmanager:GetSecretValue", ref("ImageRepositoryCredentialsArn"))]
    assert all(c[2] == ref("AWS::NoValue") for c in conditional)


# --------------------------------------------------------------------------------------------
# CloudFront
def test_vpc_origin_dual_stack_and_follows_the_listener():
    c = props("VpcOrigin")["VpcOriginEndpointConfig"]
    assert c["IpAddressType"] == "dualstack" and c["Arn"] == ref("LoadBalancer")
    assert c["OriginProtocolPolicy"] == {"!If": ["AlbHttps", "https-only", "http-only"]}
    assert props("Listener")["Port"] == {"!If": ["AlbHttps", 443, 80]}


def test_new_distribution_ipv6_and_proxy_behavior_never_caches():
    d = props("Distribution")["DistributionConfig"]
    assert d["IPV6Enabled"] is True
    (origin,) = d["Origins"]
    assert origin["VpcOriginConfig"]["VpcOriginId"] == getatt("VpcOrigin.Id")
    for behavior in [d["DefaultCacheBehavior"], *d["CacheBehaviors"]]:
        assert behavior["CachePolicyId"] == CACHING_DISABLED
        assert behavior["OriginRequestPolicyId"] == ALL_VIEWER_AND_CLOUDFRONT_HEADERS
        assert sorted(behavior["AllowedMethods"]) == sorted(["GET", "HEAD", "OPTIONS", "PUT", "PATCH", "POST", "DELETE"])
        assert behavior["ViewerProtocolPolicy"] == ref("ViewerProtocolPolicy")
    assert [b["PathPattern"] for b in d["CacheBehaviors"]] == [{"!Sub": "/_/proxy/${CustomerId}/*"}]
    header = origin["OriginCustomHeaders"]["!If"]
    assert header[0] == "HasOriginSecret"
    assert header[1][0]["HeaderValue"] == {"!Sub": "{{resolve:secretsmanager:${OriginSecretArn}:SecretString}}"}


def test_existing_distribution_route_uses_the_same_policies():
    p = props("ExistingDistributionRoute")
    assert (p["PathPattern"], p["CachePolicyId"], p["OriginRequestPolicyId"]) == (
        {"!Sub": "/_/proxy/${CustomerId}/*"}, CACHING_DISABLED, ALL_VIEWER_AND_CLOUDFRONT_HEADERS)
    assert R["ExistingDistributionRoute"]["Condition"] == "ExistingDistribution"


def test_outputs_name_the_fixed_egress_addresses():
    out = T["Outputs"]
    assert "NatEip1.PublicIp" in json.dumps(out["EgressIpv4Addresses"])
    assert "ProxySubnet1.Ipv6CidrBlocks" in json.dumps(out["EgressIpv6Prefixes"])
    assert "ProxySubnet2.Ipv6CidrBlocks" in json.dumps(out["EgressIpv6Prefixes"])
    assert {"AllowlistOnTarget", "LoadBalancerArn", "VpcOriginId", "DistributionDomainName", "ClusterName", "ServiceName",
            "ProxyUrl", "ProxyPathPattern", "ProxyTarget"} <= set(out)
    assert out["ProxyUrl"]["Value"] == {"!Sub": "https://${Distribution.DomainName}/_/proxy/${CustomerId}/"}
    defaults = T["Parameters"]
    assert (defaults["CustomerId"]["Default"], defaults["TargetUrl"]["Default"]) == ("example", "https://example.com/")


def test_every_taggable_resource_has_project_and_environment():
    untaggable = {"AWS::EC2::VPCCidrBlock", "AWS::EC2::VPCGatewayAttachment", "AWS::EC2::Route",
                  "AWS::EC2::SubnetRouteTableAssociation", "AWS::EC2::SecurityGroupIngress",
                  "AWS::EC2::SecurityGroupEgress", "AWS::ElasticLoadBalancingV2::Listener",
                  "AWS::ApplicationAutoScaling::ScalableTarget", "AWS::ApplicationAutoScaling::ScalingPolicy"}
    for name, res in R.items():
        if res["Type"] in untaggable or res["Type"].startswith("Custom::"):
            continue
        keys = {t["Key"]: t["Value"] for t in res["Properties"].get("Tags", [])}
        assert keys.get("Project") == ref("Project") and keys.get("Environment") == ref("Environment"), name


def test_no_secret_values_in_the_template():
    text = TEMPLATE.read_text()
    assert "{{resolve:secretsmanager:${OriginSecretArn}:SecretString}}" in text
    for marker in ("BEGIN PRIVATE KEY", "aws_secret_access_key", "AKIA"):
        assert marker not in text


# --------------------------------------------------------------------------------------------
# Envoy configuration (rendered from the template exactly as CloudFormation does it; checked
# against a processed change set on 2026-12-02)
_spec = importlib.util.spec_from_file_location("render", TEMPLATE.parent / "tests" / "render.py")
render = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(render)
TPL = render.Template(TEMPLATE)
IMAGE = TPL.params()["ProxyImage"]


def hcm(cfg):
    return cfg["static_resources"]["listeners"][0]["filter_chains"][0]["filters"][0]["typed_config"]


def routes(cfg):
    return hcm(cfg)["route_config"]["virtual_hosts"][0]["routes"]


def cluster(cfg, name):
    return next(c for c in cfg["static_resources"]["clusters"] if c["name"] == name)


def endpoint(c):
    return c["load_assignment"]["endpoints"][0]["lb_endpoints"][0]["endpoint"]["address"]["socket_address"]


def test_defaults_map_the_customer_prefix_to_the_target_root():
    cfg = TPL.envoy_config()
    healthz, proxy, rest = routes(cfg)
    assert healthz == {"match": {"path": "/healthz"}, "direct_response": {"status": 200, "body": {"inline_string": "ok\n"}}}
    assert proxy["match"] == {"prefix": "/_/proxy/example/"}
    assert proxy["route"]["cluster"] == "target_https"
    assert proxy["route"]["prefix_rewrite"] == "/"  # /_/proxy/example/a/b -> https://example.com/a/b
    assert proxy["route"]["host_rewrite_literal"] == "example.com"
    assert rest == {"match": {"prefix": "/"}, "direct_response": {"status": 404}}
    c = cluster(cfg, "target_https")
    assert endpoint(c) == {"address": "example.com", "port_value": 443}
    tls = c["transport_socket"]["typed_config"]
    assert tls["sni"] == "example.com"
    assert tls["common_tls_context"]["validation_context"] == {
        "trusted_ca": {"filename": "/etc/ssl/certs/ca-certificates.crt"},
        "match_typed_subject_alt_names": [{"san_type": "DNS", "matcher": {"exact": "example.com"}}]}


def test_no_cache_on_any_hop():
    cfg = TPL.envoy_config()
    filters = [f["name"] for f in hcm(cfg)["http_filters"]]
    assert "envoy.filters.http.cache" not in filters and filters[-1] == "envoy.filters.http.router"
    assert routes(cfg)[1]["response_headers_to_add"] == [
        {"header": {"key": "cache-control", "value": "no-store"}, "append_action": "OVERWRITE_IF_EXISTS_OR_ADD"}]


def test_headers_to_the_target():
    proxy = routes(TPL.envoy_config())[1]
    assert proxy["request_headers_to_remove"] == ["x-origin-verify", "x-envoy-external-address"]
    assert proxy["request_headers_to_add"] == [{"header": {"key": "x-forwarded-proto", "value": "%REQ(CLOUDFRONT-FORWARDED-PROTO)%"},
                                                "append_action": "OVERWRITE_IF_EXISTS_OR_ADD"}]
    assert proxy["route"]["append_x_forwarded_host"] is True and proxy["route"]["timeout"] == "0s"
    h = hcm(TPL.envoy_config())
    assert h["use_remote_address"] is True  # appends the ALB to X-Forwarded-For
    assert (h["normalize_path"], h["merge_slashes"], h["path_with_escaped_slashes_action"]) == (False, False, "KEEP_UNCHANGED")
    assert h["upgrade_configs"] == [{"upgrade_type": "websocket"}]


def test_upstream_never_comes_from_the_request():
    cfg = TPL.envoy_config()
    for r in routes(cfg):
        route = r.get("route", {})
        assert not {"cluster_header", "host_rewrite_header", "auto_host_rewrite", "host_rewrite_path_regex"} & set(route)
    for c in cfg["static_resources"]["clusters"]:
        assert c["type"] in ("LOGICAL_DNS", "STATIC") and "cluster_type" not in c  # no dynamic forward proxy
    assert [c["name"] for c in cfg["static_resources"]["clusters"]] == ["target_https", "target_http"]


def test_ipv6_first_resolution_and_timeouts_below_the_nat_idle_limit():
    for c in TPL.envoy_config()["static_resources"]["clusters"]:
        assert c["type"] == "LOGICAL_DNS" and c["dns_lookup_family"] == "V6_ONLY"
        options = c["typed_extension_protocol_options"]["envoy.extensions.upstreams.http.v3.HttpProtocolOptions"]
        assert int(options["common_http_protocol_options"]["idle_timeout"].rstrip("s")) < 350
        assert c["upstream_connection_options"]["tcp_keepalive"]["keepalive_time"] < 350
    h = hcm(TPL.envoy_config())
    assert h["request_timeout"] == "0s" and h["stream_idle_timeout"] == "3600s"
    # downstream idle longer than the ALB's maximum idle timeout, so the ALB closes first
    assert int(h["common_http_protocol_options"]["idle_timeout"].rstrip("s")) > T["Parameters"]["AlbIdleTimeout"]["MaxValue"]


def test_ipv4_fixed_custom_port_and_kept_path():
    cfg = TPL.envoy_config(EgressMode="ipv4-fixed", TargetIPv4="93.184.215.14", TargetPort="8443",
                           StripPathPrefix="false", CustomerId="acme_1")
    proxy = routes(cfg)[1]
    assert proxy["match"] == {"prefix": "/_/proxy/acme_1/"} and proxy["route"]["prefix_rewrite"] == "/_/proxy/acme_1/"
    assert proxy["route"]["host_rewrite_literal"] == "example.com:8443"
    c = cluster(cfg, "target_https")
    assert c["type"] == "STATIC" and endpoint(c) == {"address": "64:ff9b::93.184.215.14", "port_value": "8443"}
    assert c["transport_socket"]["typed_config"]["sni"] == "example.com"  # SNI and Host stay the name


def test_http_target_uses_the_plain_cluster():
    cfg = TPL.envoy_config(TargetUrl="http://plain.example.com/")
    assert routes(cfg)[1]["route"]["cluster"] == "target_http"
    plain = cluster(cfg, "target_http")
    assert endpoint(plain) == {"address": "plain.example.com", "port_value": 80} and "transport_socket" not in plain
    assert routes(TPL.envoy_config(TargetUrl="https://x.example.com"))[1]["route"]["host_rewrite_literal"] == "x.example.com"


def test_tls_verification_can_be_turned_off():
    tls = cluster(TPL.envoy_config(TargetTlsVerify="false"), "target_https")["transport_socket"]["typed_config"]
    assert tls["common_tls_context"]["validation_context"] == {}


def test_origin_secret_is_checked_by_lua_from_the_environment():
    arn = "arn:aws:secretsmanager:us-west-2:111122223333:secret:origin"
    args = TPL.envoy_command(OriginSecretArn=arn)
    first = hcm(json.loads(args[1]))["http_filters"][0]
    assert first["name"] == "envoy.filters.http.lua"
    code = first["typed_config"]["default_source_code"]["inline_string"]
    assert 'os.getenv("PROXY_ORIGIN_SECRET")' in code and '#secret >= 32' in code  # fail closed when unusable
    assert 'headers:get("x-origin-verify") ~= secret' in code and '":path") == "/healthz"' in code
    assert arn not in args[1]  # the configuration only names the variable, never the value
    container = TPL.resolve(TPL.doc["Resources"]["ProxyTaskDefinition"]["Properties"]["ContainerDefinitions"][0],
                            OriginSecretArn=arn)
    assert container["Secrets"] == [{"Name": "PROXY_ORIGIN_SECRET", "ValueFrom": arn}]
    assert [f["name"] for f in hcm(TPL.envoy_config())["http_filters"]] == ["envoy.filters.http.router"]


def test_access_log_drops_the_query_string():
    log = hcm(TPL.envoy_config())["access_log"][0]["typed_config"]["log_format"]
    assert log["json_format"]["path"] == "%REQ_WITHOUT_QUERY(:PATH)%"
    assert "%REQ(:PATH)%" not in json.dumps(log)


def test_command_line_and_worker_threads():
    args = TPL.envoy_command()
    assert args[0] == "--config-yaml" and args[2:] == ["--disable-hot-restart", "--concurrency", "1", "--log-level", "info"]
    assert TPL.envoy_command(TaskCpu="4096", TaskMemory="8192")[4] == "4"
    assert "admin" not in TPL.envoy_config()  # no admin interface


def docker_image_present():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


@pytest.mark.skipif(not docker_image_present(), reason=f"docker or image {IMAGE} not available locally")
@pytest.mark.parametrize("params", [
    {},
    {"EgressMode": "ipv4-fixed", "TargetIPv4": "192.0.2.10", "TargetPort": "8443", "StripPathPrefix": "false",
     "OriginSecretArn": "arn:aws:secretsmanager:us-west-2:111122223333:secret:x"},
    {"TargetUrl": "http://plain.example.com/", "TargetTlsVerify": "false", "TaskCpu": "4096", "TaskMemory": "8192"},
])
def test_real_envoy_accepts_the_config(params):
    """`envoy --mode validate` in the pinned image, read-only root, default (non-root) user."""
    run = subprocess.run(["docker", "run", "--rm", "--read-only", IMAGE, "--mode", "validate", *TPL.envoy_command(**params)],
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0 and "OK" in run.stdout + run.stderr, run.stdout + run.stderr


# --------------------------------------------------------------------------------------------
# Custom resource Lambda
class FakeEc2:
    def __init__(self, lists):
        self.lists = lists

    def describe_managed_prefix_lists(self, Filters):
        (name,) = Filters[0]["Values"]
        return {"PrefixLists": [{"PrefixListId": self.lists[name]}] if name in self.lists else []}


class PreconditionFailed(Exception):
    pass


class FakeCloudFront:
    exceptions = types.SimpleNamespace(PreconditionFailed=PreconditionFailed)

    def __init__(self, cfg, conflicts=0):
        self.cfg, self.etag, self.conflicts, self.updates = cfg, 1, conflicts, 0

    def get_distribution_config(self, Id):
        return {"ETag": f"E{self.etag}", "DistributionConfig": copy.deepcopy(self.cfg)}

    def update_distribution(self, Id, IfMatch, DistributionConfig):
        if self.conflicts:
            self.conflicts -= 1
            self.etag += 1
            raise PreconditionFailed()
        assert IfMatch == f"E{self.etag}"
        self.cfg, self.etag, self.updates = DistributionConfig, self.etag + 1, self.updates + 1


class FakeSecrets:
    def get_secret_value(self, SecretId):
        return {"SecretString": "s" * 40}


def lambda_module(clients):
    """Load the inline ZipFile code with boto3, urllib and time replaced."""
    code = props("CustomResourceFunction")["Code"]["ZipFile"]
    sent = []

    class Request:
        def __init__(self, url, data, method, headers):
            sent.append(json.loads(data))

    fake_boto3 = types.SimpleNamespace(client=lambda name: clients[name])
    fake_urllib = types.SimpleNamespace(request=types.SimpleNamespace(Request=Request, urlopen=lambda r, timeout: io.BytesIO()))
    ns = {"__name__": "index"}
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) else __builtins__.__import__

    def fake_import(name, *args, **kwargs):
        if name == "boto3":
            return fake_boto3
        if name == "urllib.request":
            return types.SimpleNamespace(request=fake_urllib.request)
        if name == "time":
            return types.SimpleNamespace(sleep=lambda s: None)
        return real_import(name, *args, **kwargs)

    builtins = dict(__builtins__) if isinstance(__builtins__, dict) else dict(vars(__builtins__))
    builtins["__import__"] = fake_import
    ns["__builtins__"] = builtins
    exec(compile(code, "index.py", "exec"), ns)
    return ns, sent


CONTEXT = types.SimpleNamespace(log_stream_name="stream")


def event(kind, request="Create", physical=None, **extra):
    e = {"RequestType": request, "StackId": "stack", "RequestId": "r1", "LogicalResourceId": "X",
         "ResponseURL": "https://cfn-response.example/x", "ResourceProperties": {"Kind": kind, **extra}}
    if physical:
        e["PhysicalResourceId"] = physical
    return e


def test_prefix_lists_lookup():
    ns, sent = lambda_module({"ec2": FakeEc2({
        "com.amazonaws.global.cloudfront.origin-facing": "pl-4", "com.amazonaws.global.ipv6.cloudfront.origin-facing": "pl-6"})})
    ns["handler"](event("PrefixLists"), CONTEXT)
    assert sent[-1]["Status"] == "SUCCESS" and sent[-1]["Data"] == {"Ipv4": "pl-4", "Ipv6": "pl-6"}
    ns2, sent2 = lambda_module({"ec2": FakeEc2({})})
    ns2["handler"](event("PrefixLists"), CONTEXT)
    assert sent2[-1]["Status"] == "FAILED" and "does not exist" in sent2[-1]["Reason"]


ROUTE = {"DistributionId": "E123", "OriginId": "oa-mcp-proxy-s", "OriginDomain": "internal-alb.elb.amazonaws.com",
         "VpcOriginId": "vo_1", "OriginReadTimeout": "60", "OriginKeepaliveTimeout": "60",
         "ViewerProtocolPolicy": "redirect-to-https", "PathPattern": "/_/proxy/*",
         "CachePolicyId": CACHING_DISABLED, "OriginRequestPolicyId": ALL_VIEWER_AND_CLOUDFRONT_HEADERS, "SecretArn": ""}
EXISTING = {
    "Origins": {"Quantity": 2, "Items": [{"Id": "app"}, {"Id": "envoy"}]},
    "CacheBehaviors": {"Quantity": 3, "Items": [
        {"PathPattern": "/api/*", "TargetOriginId": "app"},
        {"PathPattern": "/*/v1/*", "TargetOriginId": "app"},
        {"PathPattern": "/_/proxy/*", "TargetOriginId": "envoy"}]},
}


def test_route_is_added_first_and_replaces_an_older_proxy_behavior():
    cf = FakeCloudFront(copy.deepcopy(EXISTING), conflicts=1)
    ns, sent = lambda_module({"cloudfront": cf, "secretsmanager": FakeSecrets()})
    ns["handler"](event("DistributionRoute", **ROUTE), CONTEXT)
    assert sent[-1]["Status"] == "SUCCESS" and sent[-1]["PhysicalResourceId"] == "E123|oa-mcp-proxy-s|/_/proxy/*"
    behaviors = cf.cfg["CacheBehaviors"]["Items"]
    assert [b["PathPattern"] for b in behaviors] == ["/_/proxy/*", "/api/*", "/*/v1/*"]
    assert behaviors[0]["TargetOriginId"] == "oa-mcp-proxy-s" and behaviors[0]["CachePolicyId"] == CACHING_DISABLED
    origin = cf.cfg["Origins"]["Items"][-1]
    assert origin["VpcOriginConfig"] == {"VpcOriginId": "vo_1", "OriginReadTimeout": 60, "OriginKeepaliveTimeout": 60}
    assert origin["CustomHeaders"] == {"Quantity": 0}
    assert [o["Id"] for o in cf.cfg["Origins"]["Items"]] == ["app", "envoy", "oa-mcp-proxy-s"]
    # apply again: same result, no duplicates
    ns["handler"](event("DistributionRoute", "Update", sent[-1]["PhysicalResourceId"], **ROUTE), CONTEXT)
    assert [b["PathPattern"] for b in cf.cfg["CacheBehaviors"]["Items"]] == ["/_/proxy/*", "/api/*", "/*/v1/*"]
    assert cf.cfg["Origins"]["Quantity"] == 3


def test_route_sends_the_origin_secret_header():
    cf = FakeCloudFront(copy.deepcopy(EXISTING))
    ns, sent = lambda_module({"cloudfront": cf, "secretsmanager": FakeSecrets()})
    ns["handler"](event("DistributionRoute", **{**ROUTE, "SecretArn": "arn:aws:secretsmanager:us-west-2:1:secret:x"}), CONTEXT)
    assert cf.cfg["Origins"]["Items"][-1]["CustomHeaders"] == {
        "Quantity": 1, "Items": [{"HeaderName": "X-Origin-Verify", "HeaderValue": "s" * 40}]}
    assert "s" * 40 not in json.dumps(sent)  # not echoed back to CloudFormation


def test_delete_removes_only_this_stacks_origin_and_behavior():
    cf = FakeCloudFront(copy.deepcopy(EXISTING))
    ns, sent = lambda_module({"cloudfront": cf, "secretsmanager": FakeSecrets()})
    ns["handler"](event("DistributionRoute", **ROUTE), CONTEXT)
    physical = sent[-1]["PhysicalResourceId"]
    cf.cfg["CacheBehaviors"]["Items"].append({"PathPattern": "/other/*", "TargetOriginId": "app"})
    ns["handler"](event("DistributionRoute", "Delete", physical, **ROUTE), CONTEXT)
    assert sent[-1]["Status"] == "SUCCESS"
    assert [o["Id"] for o in cf.cfg["Origins"]["Items"]] == ["app", "envoy"]
    assert [b["PathPattern"] for b in cf.cfg["CacheBehaviors"]["Items"]] == ["/api/*", "/*/v1/*", "/other/*"]


def test_delete_never_blocks_the_stack():
    class Gone(FakeCloudFront):
        def get_distribution_config(self, Id):
            raise RuntimeError("NoSuchDistribution")

    ns, sent = lambda_module({"cloudfront": Gone({}), "secretsmanager": FakeSecrets()})
    ns["handler"](event("DistributionRoute", "Delete", "E123|oa-mcp-proxy-s|/_/proxy/*", **ROUTE), CONTEXT)
    assert sent[-1]["Status"] == "SUCCESS"
    ns["handler"](event("DistributionRoute", "Delete", "X-not-created", **ROUTE), CONTEXT)
    assert sent[-1]["Status"] == "SUCCESS"


def test_create_failure_is_reported():
    class Broken(FakeCloudFront):
        def get_distribution_config(self, Id):
            raise RuntimeError("AccessDenied")

    ns, sent = lambda_module({"cloudfront": Broken({}), "secretsmanager": FakeSecrets()})
    ns["handler"](event("DistributionRoute", **ROUTE), CONTEXT)
    assert sent[-1]["Status"] == "FAILED" and "AccessDenied" in sent[-1]["Reason"]
    assert sent[-1]["PhysicalResourceId"] == "X-not-created"
