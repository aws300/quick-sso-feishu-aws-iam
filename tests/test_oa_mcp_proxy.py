"""Offline tests for oa-mcp-proxy/template.yaml.

- the network, load balancer, ECS and CloudFront settings the design depends on;
- the nginx startup script embedded in the task definition, run with /bin/sh and a stand-in nginx
  (and, if Docker has the pinned image locally, `nginx -t` in that image);
- the inline custom-resource Lambda, against fake AWS clients.
"""
import copy
import io
import json
import os
import shutil
import stat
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
def test_alb_accepts_only_cloudfront_prefix_lists_on_the_listener_port():
    ingress = [props(n) for n in R if R[n]["Type"] == "AWS::EC2::SecurityGroupIngress"
               and props(n)["GroupId"] == getatt("AlbSecurityGroup.GroupId")]
    assert sorted(i["SourcePrefixListId"]["!GetAtt"] for i in ingress) == [
        "CloudFrontPrefixLists.Ipv4", "CloudFrontPrefixLists.Ipv6"]
    port = {"!If": ["AlbHttps", 443, 80]}
    assert all(i["FromPort"] == i["ToPort"] == port and i["IpProtocol"] == "tcp" for i in ingress)
    assert "SecurityGroupIngress" not in props("AlbSecurityGroup")
    assert props("AlbSecurityGroup")["SecurityGroupEgress"] == [{
        "IpProtocol": "tcp", "FromPort": 8080, "ToPort": 8080,
        "DestinationSecurityGroupId": getatt("ProxySecurityGroup.GroupId"), "Description": "to the nginx tasks"}]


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


def test_task_definition_arm64_readonly_no_task_role():
    td = props("ProxyTaskDefinition")
    assert td["RuntimePlatform"] == {"CpuArchitecture": "ARM64", "OperatingSystemFamily": "LINUX"}
    assert td["NetworkMode"] == "awsvpc" and td["RequiresCompatibilities"] == ["FARGATE"]
    assert "TaskRoleArn" not in td  # the container gets no AWS permissions
    c = td["ContainerDefinitions"][0]
    assert c["ReadonlyRootFilesystem"] is True and c["EntryPoint"] == ["/bin/sh", "-c"]
    assert {m["ContainerPath"] for m in c["MountPoints"]} == {"/etc/nginx/conf.d", "/run", "/var/cache/nginx"}
    assert T["Parameters"]["ProxyImage"]["Default"].startswith("ecr-public.aws.com/")  # dual-stack registry name
    assert props("ProxyLogGroup")["RetentionInDays"] == 14


def test_execution_role_can_only_pull_log_and_read_the_origin_secret():
    statements = props("TaskExecutionRole")["Policies"][0]["PolicyDocument"]["Statement"]
    actions = []
    for s in statements:
        s = s["!If"][1] if "!If" in s else s
        actions += [s["Action"]] if isinstance(s["Action"], str) else s["Action"]
    assert sorted(actions) == sorted([
        "logs:CreateLogStream", "logs:PutLogEvents", "ecr:GetAuthorizationToken", "ecr:BatchCheckLayerAvailability",
        "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer", "secretsmanager:GetSecretValue"])
    assert statements[0]["Resource"] == getatt("ProxyLogGroup.Arn")
    assert statements[3]["!If"][0] == "HasOriginSecret" and statements[3]["!If"][1]["Resource"] == ref("OriginSecretArn")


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
    assert [b["PathPattern"] for b in d["CacheBehaviors"]] == ["/_/proxy/*"]
    header = origin["OriginCustomHeaders"]["!If"]
    assert header[0] == "HasOriginSecret"
    assert header[1][0]["HeaderValue"] == {"!Sub": "{{resolve:secretsmanager:${OriginSecretArn}:SecretString}}"}


def test_existing_distribution_route_uses_the_same_policies():
    p = props("ExistingDistributionRoute")
    assert (p["PathPattern"], p["CachePolicyId"], p["OriginRequestPolicyId"]) == (
        "/_/proxy/*", CACHING_DISABLED, ALL_VIEWER_AND_CLOUDFRONT_HEADERS)
    assert R["ExistingDistributionRoute"]["Condition"] == "ExistingDistribution"


def test_outputs_name_the_fixed_egress_addresses():
    out = T["Outputs"]
    assert "NatEip1.PublicIp" in json.dumps(out["EgressIpv4Addresses"])
    assert "ProxySubnet1.Ipv6CidrBlocks" in json.dumps(out["EgressIpv6Prefixes"])
    assert "ProxySubnet2.Ipv6CidrBlocks" in json.dumps(out["EgressIpv6Prefixes"])
    assert {"AllowlistOnTarget", "LoadBalancerArn", "VpcOriginId", "DistributionDomainName", "ClusterName", "ServiceName"} <= set(out)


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
# nginx startup script
SCRIPT = props("ProxyTaskDefinition")["ContainerDefinitions"][0]["Command"][0]
IMAGE = T["Parameters"]["ProxyImage"]["Default"]


def render(tmp_path, **env):
    """Run the script with /bin/sh; a stand-in `nginx` records its arguments instead of starting."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "nginx"
    fake.write_text('#!/bin/sh\necho "nginx $*" >> "$NGINX_CALLS"\n')
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    conf = tmp_path / "default.conf"
    calls = tmp_path / "calls"
    base = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PROXY_CONF_FILE": str(conf), "NGINX_CALLS": str(calls),
            "PROXY_RESOLVER": "[fd00:ec2::253]", "PROXY_TARGET_ORIGIN": "https://www.example.com"}
    base.update(env)
    run = subprocess.run(["/bin/sh", "-c", SCRIPT], env=base, capture_output=True, text=True)
    return run, (conf.read_text() if conf.exists() else ""), (calls.read_text() if calls.exists() else "")


def test_default_keeps_the_path_resolves_aaaa_and_starts_nginx(tmp_path):
    run, conf, calls = render(tmp_path)
    assert run.returncode == 0, run.stderr
    assert calls.splitlines() == ["nginx -t -q", "nginx -g daemon off;"]
    assert "server www.example.com:443 resolve;" in conf
    assert "resolver [fd00:ec2::253] valid=30s ipv4=off ipv6=on;" in conf
    assert "proxy_pass https://oa_mcp_target$oa_mcp_upstream_uri;" in conf
    assert "~^/_/proxy" not in conf  # no prefix stripping: upstream URI is $request_uri
    assert "proxy_set_header Host www.example.com;" in conf and "proxy_ssl_name www.example.com;" in conf
    assert "proxy_ssl_verify on;" in conf and "proxy_ssl_server_name on;" in conf
    assert "proxy_buffering off;" in conf and "proxy_request_buffering off;" in conf
    assert "listen [::]:8080" in conf and "location = /healthz" in conf
    assert 'proxy_set_header X-Origin-Verify "";' in conf  # never forwarded upstream
    assert "default 0;" in conf.split("$oa_mcp_denied")[1]  # no origin secret: nothing denied


def test_upstream_never_comes_from_the_request(tmp_path):
    _, conf, _ = render(tmp_path)
    proxy_pass = [line.strip() for line in conf.splitlines() if line.strip().startswith("proxy_pass")]
    assert proxy_pass == ["proxy_pass https://oa_mcp_target$oa_mcp_upstream_uri;"]
    # the only variable part is the URI, which always starts with "/"
    assert "default $request_uri;" in conf
    for request_value in ("$http_host", "$host;", "$arg_", "$http_x_"):
        assert request_value not in proxy_pass[0]


def test_ipv4_fixed_strip_secret_and_custom_port(tmp_path):
    secret = "Abc_def-0123456789abcdefghijklmnop"
    run, conf, _ = render(tmp_path, PROXY_TARGET_ORIGIN="https://api.example.com", PROXY_TARGET_PORT="8443",
                          PROXY_EGRESS_MODE="ipv4-fixed", PROXY_TARGET_IPV4="93.184.215.14",
                          PROXY_STRIP_PREFIX="on", PROXY_ORIGIN_SECRET=secret, PROXY_BUFFERING="on")
    assert run.returncode == 0, run.stderr
    assert "server [64:ff9b::5db8:d70e]:8443;" in conf  # 93.184.215.14 behind the NAT64 prefix
    assert "resolve;" not in conf
    assert "proxy_set_header Host api.example.com:8443;" in conf and "proxy_ssl_name api.example.com;" in conf
    assert '"~^/_/proxy(?<oa_mcp_rest>/.*)$" $oa_mcp_rest;' in conf
    denied = conf.split("$oa_mcp_denied")[1]
    # a case-sensitive regex: plain map strings would also accept the secret in another letter case
    assert "default 1;" in denied and f'"~^{secret}$" 0;' in denied
    assert "proxy_buffering on;" in conf
    assert secret not in run.stdout + run.stderr  # the start-up line does not print it


def test_ipv4_literal_is_written_canonically(tmp_path):
    run, conf, _ = render(tmp_path, PROXY_EGRESS_MODE="ipv4-fixed", PROXY_TARGET_IPV4="192.0.2.10")
    assert run.returncode == 0, run.stderr
    assert "server [64:ff9b::c000:20a]:443;" in conf


def test_no_redirects_that_reveal_the_internal_port(tmp_path):
    _, conf, _ = render(tmp_path)
    assert "absolute_redirect off;" in conf and "port_in_redirect off;" in conf
    exact = conf.split("location = /_/proxy {")[1].split("}")[0]
    assert "return 404;" in exact  # instead of nginx's 301 to /_/proxy/


def test_http_target_has_no_tls_settings(tmp_path):
    run, conf, _ = render(tmp_path, PROXY_TARGET_ORIGIN="http://plain.example.com", PROXY_TLS_VERIFY="off")
    assert run.returncode == 0, run.stderr
    assert "proxy_pass http://oa_mcp_target" in conf and "proxy_ssl" not in conf
    assert "server plain.example.com:80 resolve;" in conf


def test_resolver_defaults_to_the_tasks_resolv_conf(tmp_path):
    run, conf, _ = render(tmp_path, PROXY_RESOLVER="")
    assert run.returncode == 0, run.stderr
    servers = [line.split()[1] for line in Path("/etc/resolv.conf").read_text().splitlines()
               if line.split()[:1] == ["nameserver"]]
    want = " ".join(f"[{s}]" if ":" in s else s for s in servers) or "[fd00:ec2::253]"
    assert f"resolver {want} valid=30s" in conf


@pytest.mark.parametrize("env,message", [
    ({"PROXY_TARGET_ORIGIN": "ftp://x.example.com"}, "must be https://host"),
    ({"PROXY_TARGET_ORIGIN": "https://Upper.example.com"}, "lower-case DNS name"),
    ({"PROXY_TARGET_ORIGIN": "https://x.example.com/path"}, "lower-case DNS name"),
    ({"PROXY_TARGET_ORIGIN": "https://x.example.com;evil"}, "lower-case DNS name"),
    ({"PROXY_TARGET_ORIGIN": "https://localhost"}, "fully qualified"),
    ({"PROXY_TARGET_PORT": "0443"}, "1-65535"),
    ({"PROXY_TARGET_PORT": "70000"}, "1-65535"),
    ({"PROXY_EGRESS_MODE": "ipv4-fixed"}, "dotted IPv4"),
    ({"PROXY_EGRESS_MODE": "ipv4-fixed", "PROXY_TARGET_IPV4": "01.2.3.4"}, "dotted IPv4"),
    ({"PROXY_EGRESS_MODE": "ipv4-fixed", "PROXY_TARGET_IPV4": "1.2.3.256"}, "dotted IPv4"),
    ({"PROXY_EGRESS_MODE": "nat"}, "PROXY_EGRESS_MODE"),
    ({"PROXY_ORIGIN_SECRET": "short"}, "at least 32"),
    ({"PROXY_ORIGIN_SECRET": "a" * 32 + '";'}, "may only contain"),
    ({"PROXY_BUFFERING": "yes"}, "on or off"),
    ({"PROXY_RESOLVER": "1.1.1.1; include /etc/passwd"}, "unsafe resolver"),
])
def test_bad_settings_stop_the_container_before_nginx(tmp_path, env, message):
    run, _, calls = render(tmp_path, **env)
    assert run.returncode != 0 and message in run.stderr
    assert calls == ""  # nginx was never started


def docker_image_present():
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


@pytest.mark.skipif(not docker_image_present(), reason=f"docker or image {IMAGE} not available locally")
@pytest.mark.parametrize("env", [
    {},
    {"PROXY_EGRESS_MODE": "ipv4-fixed", "PROXY_TARGET_IPV4": "192.0.2.10", "PROXY_STRIP_PREFIX": "on",
     "PROXY_ORIGIN_SECRET": "x" * 40, "PROXY_TARGET_PORT": "8443"},
    {"PROXY_TARGET_ORIGIN": "http://plain.example.com", "PROXY_BUFFERING": "on"},
])
def test_real_nginx_accepts_the_config(env):
    """`nginx -t` in the pinned image, read-only root as on Fargate."""
    check = SCRIPT.replace("exec nginx -g 'daemon off;'", "echo CONFIG-OK")
    args = ["docker", "run", "--rm", "--read-only", "--tmpfs", "/run", "--tmpfs", "/var/cache/nginx",
            "--tmpfs", "/etc/nginx/conf.d", "--entrypoint", "/bin/sh",
            "-e", "PROXY_TARGET_ORIGIN=https://www.example.com"]
    for key, value in env.items():
        args += ["-e", f"{key}={value}"]
    run = subprocess.run([*args, IMAGE, "-c", check], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0 and "CONFIG-OK" in run.stdout, run.stdout + run.stderr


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
