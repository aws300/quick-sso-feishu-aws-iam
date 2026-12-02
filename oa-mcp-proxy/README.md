# oa-mcp-proxy

One CloudFormation template (`template.yaml`) that puts a fixed-egress reverse proxy behind
CloudFront: requests to `https://<distribution>/_/proxy/*` go to one upstream that you choose with
a parameter, and that upstream sees them coming from a small, fixed set of addresses it can
allowlist. Typical use: an `oa-mcp-connector` (or any HTTPS API) in a customer network that only
admits known source IPs. Nothing is cached anywhere on the way.

```
client (IPv4 or IPv6)
  -> CloudFront (IPv6 on), behavior /_/proxy/* (CachingDisabled)
  -> CloudFront VPC origin (dual-stack)
  -> internal ALB (dual-stack, private subnets; in: CloudFront origin-facing prefix lists only)
  -> nginx on ECS Fargate, ARM64, IPv6-only subnets (target group: IPv6 IPs, port 8080)
  -> out:
     target has AAAA        -> egress-only internet gateway, source = an address in the subnet's /64
     target has A only      -> DNS64 + NAT64 -> NAT gateway, source = its Elastic IP
     EgressMode=ipv4-fixed  -> always NAT64 to TargetIPv4, source = the Elastic IP
```

Only managed and serverless parts: CloudFront, ALB, ECS Fargate, NAT gateway, one Lambda for two
lookups. No EC2 instances. The ALB and the tasks have no public address; CloudFront is the only
entry from the internet.

## Before you deploy

| Check | How |
|---|---|
| Region supports CloudFront VPC origins, and the two zones you use do (e.g. us-east-1 excludes `use1-az3`) | [VPC origins, supported Regions](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html#vpc-origins-supported-regions). Dual-stack VPC origins: all Regions with VPC origins, since 2026-10-15 |
| Region supports ECS tasks in IPv6-only subnets (Fargate platform 1.4.0+) | [Fargate task networking](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html) |
| IPv6 for ECS (recommended; AWS documents it as a dual-stack requirement, not for IPv6-only) | `aws ecs put-account-setting-default --name dualStackIPv6 --value enabled --region <region>`; check with `aws ecs list-account-settings --effective-settings --name dualStackIPv6` |
| Quotas: 2 Elastic IPs, 1 VPC, 2 NAT gateways (or 1) | Service Quotas console |
| Image from a dual-stack registry name | default `ecr-public.aws.com/nginx/nginx:1.30.8-alpine`; private ECR: `<account>.dkr-ecr.<region>.on.aws/<repo>:<tag>`. `public.ecr.aws` has no IPv6 address and would go through NAT64 |

Not available in IPv6-only tasks: ECS Exec.

## Deploy

The template is about 60 KB, over the 51,200-byte limit of `--template-body`. Either upload it in
the CloudFormation console (**Create stack** > **Upload a template file**; the console stores it in
S3 for you), or deploy from a checkout with a bucket of yours:

```bash
aws cloudformation deploy --region us-west-2 --stack-name oa-mcp-proxy \
  --template-file oa-mcp-proxy/template.yaml --s3-bucket <your-bucket> \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides TargetOrigin=https://oa.customer.example \
  --tags Project=oa-mcp-proxy Environment=prod
```

It takes 10-20 minutes (the VPC origin alone can take 15). Change the upstream later with the same
command and new parameters; ECS rolls the tasks without downtime.

### Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `TargetOrigin` | `https://www.example.com` | The only upstream, `https://host` or `http://host` (no port, no path). Requests cannot choose another one |
| `TargetPort` | empty | Upstream port; empty = 443 / 80 |
| `EgressMode` | `ipv6-preferred` | See [Egress and allowlisting](#egress-and-allowlisting) |
| `TargetIPv4` | empty | `ipv4-fixed` only: the target's IPv4 address |
| `StripPathPrefix` | `false` | `false`: `/_/proxy/a/b?q` -> `<target>/_/proxy/a/b?q`. `true`: -> `<target>/a/b?q`. The raw path (e.g. `%2F`) and query are passed unchanged |
| `ProxyBuffering` | `false` | `false` streams requests and responses (SSE, MCP Streamable HTTP, large uploads) |
| `TargetTlsVerify` | `true` | Check the upstream certificate (public CAs, name = target host) |
| `CreateDistribution` | `false` | `true` creates a distribution; `false` only creates the VPC origin |
| `ExistingDistributionId` | empty | With `CreateDistribution=false`: add the origin and the behavior to this distribution automatically |
| `ViewerProtocolPolicy` | `redirect-to-https` | `https-only` makes a plain-HTTP request fail (403) instead of being redirected |
| `OriginSecretArn` | empty | Secrets Manager secret (plain text, 32+ chars of `A-Za-z0-9_-`). CloudFront sends it as `X-Origin-Verify`, nginx returns 403 without it |
| `OriginReadTimeout` | 60 | CloudFront origin response timeout, 1-120 s |
| `VpcIpv4Cidr` | `10.40.0.0/16` | IPv4 range of the new VPC (/16 to /22) |
| `NatGatewayCount` | `2` | `1`: one NAT gateway for both zones (one IPv4 address, cheaper, not zone-redundant) |
| `AvailabilityZone1`, `AvailabilityZone2` | first two zones | Pick zones that support VPC origins |
| `CreateVpcEndpoints` | `false` | Interface endpoints for CloudWatch Logs and ECR plus an S3 gateway endpoint |
| `AlbIdleTimeout` | 120 | ALB idle timeout, 61-4000 s |
| `AlbCertificateArn`, `AlbCertificateDomain` | empty | HTTPS between CloudFront and the ALB; see [Limits](#limits) |
| `ProxyImage` | `ecr-public.aws.com/nginx/nginx:1.30.8-alpine` | nginx 1.27.3 or later with `/bin/sh` |
| `TaskCpu`, `TaskMemory` | 256, 512 | Fargate size |
| `DesiredCount`, `MinTasks`, `MaxTasks` | 2, 1, 10 | Target tracking on 60 % CPU |
| `ContainerInsights` | `enabled` | `enabled`, `enhanced` or `disabled` |
| `Project`, `Environment` | `oa-mcp-proxy`, `prod` | Tags on every resource |

## Use your existing CloudFront distribution

The VPC origin must be in the same account as the distribution (or shared through AWS RAM).

**Automatically.** Deploy with `ExistingDistributionId=E...`. The stack adds the origin and the
`/_/proxy/*` behavior as the **first** behavior (CloudFront uses the first pattern that matches) and
removes both when the stack is deleted. An existing `/_/proxy/*` behavior is replaced; other origins
and behaviors are not touched. With `OriginSecretArn`, the origin gets the `X-Origin-Verify` header.

**By hand.** Deploy with the defaults, then use the outputs:

1. CloudFront console > the distribution > **Origins** > **Create origin**. Origin domain: pick the
   VPC origin `<stack>-alb` (output `VpcOriginId`; the domain is output `LoadBalancerDnsName`).
   Protocol follows the VPC origin (HTTP unless you set a certificate). Response timeout: up to 120.
   With an origin secret: **Add custom header** `X-Origin-Verify` = the secret value.
2. **Behaviors** > **Create behavior**: path pattern `/_/proxy/*`, the new origin, viewer protocol
   **Redirect HTTP to HTTPS** (or HTTPS only), allowed methods **GET, HEAD, OPTIONS, PUT, POST,
   PATCH, DELETE**, cache policy **CachingDisabled** (output `CachePolicyId`), origin request policy
   **AllViewerAndCloudFrontHeaders-2022-06** (output `OriginRequestPolicyId`), no compression, no
   functions.
3. Move the behavior to the top (**Move up**) so no other pattern (for example `/*/v1/*`) catches
   `/_/proxy/...` first. Save and wait for **Deployed**.

The same with the CLI (`jq` edits the exported config):

```bash
D=E2V3J4KZLOTESV; O=$(aws cloudformation describe-stacks --stack-name oa-mcp-proxy \
  --query 'Stacks[0].Outputs' --output json)
out() { echo "$O" | jq -r --arg k "$1" '.[] | select(.OutputKey==$k) | .OutputValue'; }
aws cloudfront get-distribution-config --id $D > dist.json
jq --arg vo "$(out VpcOriginId)" --arg dn "$(out LoadBalancerDnsName)" '
  .DistributionConfig
  | .Origins.Items += [{Id: "oa-mcp-proxy", DomainName: $dn, OriginPath: "",
      CustomHeaders: {Quantity: 0}, ConnectionAttempts: 3, ConnectionTimeout: 10,
      OriginShield: {Enabled: false}, OriginAccessControlId: "",
      VpcOriginConfig: {VpcOriginId: $vo, OriginReadTimeout: 60, OriginKeepaliveTimeout: 60}}]
  | .Origins.Quantity = (.Origins.Items | length)
  | .CacheBehaviors.Items = ([{PathPattern: "/_/proxy/*", TargetOriginId: "oa-mcp-proxy",
      ViewerProtocolPolicy: "redirect-to-https", Compress: false, SmoothStreaming: false,
      FieldLevelEncryptionId: "", GrpcConfig: {Enabled: false},
      TrustedSigners: {Enabled: false, Quantity: 0}, TrustedKeyGroups: {Enabled: false, Quantity: 0},
      LambdaFunctionAssociations: {Quantity: 0}, FunctionAssociations: {Quantity: 0},
      AllowedMethods: {Quantity: 7, Items: ["GET","HEAD","OPTIONS","PUT","POST","PATCH","DELETE"],
        CachedMethods: {Quantity: 2, Items: ["GET","HEAD"]}},
      CachePolicyId: "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",
      OriginRequestPolicyId: "33f36d7e-f396-46d9-90e0-52428a34d9dc"}]
      + ((.CacheBehaviors.Items // []) | map(select(.PathPattern != "/_/proxy/*"))))
  | .CacheBehaviors.Quantity = (.CacheBehaviors.Items | length)' dist.json > new.json
aws cloudfront update-distribution --id $D --if-match "$(jq -r .ETag dist.json)" \
  --distribution-config file://new.json
```

## Egress and allowlisting

| `EgressMode` | Target resolves to | Leaves through | Source address the target sees |
|---|---|---|---|
| `ipv6-preferred` | AAAA (IPv6) | egress-only internet gateway | an address in output `EgressIpv6Prefixes` (one /64 per zone; the address of each task changes, the /64 does not) |
| `ipv6-preferred` | A only | DNS64 answers `64:ff9b::<IPv4>`, NAT gateway translates (NAT64) | an address in output `EgressIpv4Addresses` |
| `ipv4-fixed` | ignored; nginx connects to `64:ff9b::<TargetIPv4>`, Host and SNI stay the target name | NAT gateway (NAT64) | an address in `EgressIpv4Addresses` |

- In `ipv6-preferred`, nginx only asks for AAAA records (DNS64 supplies one for IPv4-only names)
  and re-resolves every 30 s. If the target publishes an AAAA record, IPv6 is used and there is no
  fallback to IPv4. Allow both lists if the target's DNS may change.
- `ipv4-fixed` is for targets that allowlist IPv4 only, or a single address: use
  `NatGatewayCount=1` to have exactly one. If the target's IPv4 address changes, update
  `TargetIPv4`.
- The addresses only change if the NAT gateways (Elastic IPs) or the subnets are replaced, for
  example by deleting the stack. Rolling task updates and scaling keep them.

Read them after deployment (output `AllowlistOnTarget` says which ones apply):

```bash
aws cloudformation describe-stacks --stack-name oa-mcp-proxy --query \
  "Stacks[0].Outputs[?starts_with(OutputKey,'Egress') || OutputKey=='AllowlistOnTarget'].[OutputKey,OutputValue]" --output text
```

## What the upstream receives

The original method, path and query (or the path without `/_/proxy` with `StripPathPrefix=true`),
all headers and the body; `Host` and TLS SNI = the target; `X-Forwarded-For` (client, CloudFront,
ALB), `X-Forwarded-Proto` (from `CloudFront-Forwarded-Proto`), `X-Forwarded-Host` (the public host),
and the CloudFront headers of AllViewerAndCloudFrontHeaders-2022-06 such as
`CloudFront-Viewer-Address`. WebSocket upgrades pass through. `X-Origin-Verify` is removed.
Redirects from the upstream are not rewritten.

## Security

- The upstream is fixed by parameters and validated when the container starts (lower-case DNS name,
  port, IPv4 literal; anything else stops the task). nginx never builds the upstream from request
  data, so the proxy cannot be used to reach other hosts.
- The ALB accepts only the CloudFront origin-facing managed prefix lists (IPv4 and IPv6) on one
  port; the tasks accept only the ALB on 8080. Each prefix list counts as 55 of the 60 rules per
  family, so do not add a second listener port.
- `OriginSecretArn` adds a check that a request came through *your* distribution. The value is
  visible to anyone who can read the distribution config. To rotate: change the secret, then update
  the distribution header (stack update with `CreateDistribution`, or by hand) and run
  `aws ecs update-service --cluster <ClusterName> --service <ServiceName> --force-new-deployment`;
  requests fail with 403 between the two steps.
- The execution role can only write to the stack's log group, pull from ECR and read the origin
  secret. The tasks have no IAM role. The root file system is read-only.
- Access logs (JSON, CloudWatch log group `LogGroupName`) contain the path without the query string,
  status, upstream address and the CloudFront request id.

## Costs (us-west-2, December 2026)

| Item | Price | Defaults |
|---|---|---|
| NAT gateway | $0.045 per hour + $0.045 per GB processed, including NAT64 traffic | 2 gateways: about $66/month + traffic |
| Elastic IP (public IPv4) | $0.005 per hour | 2: about $7/month |
| Egress-only internet gateway | no charge; normal data transfer out | IPv6 traffic avoids NAT processing |
| Fargate ARM | $0.03238 per vCPU-hour, $0.00356 per GB-hour | 2 tasks of 0.25 vCPU / 0.5 GB: about $14/month |
| Interface endpoints (`CreateVpcEndpoints=true`) | $0.01 per endpoint per zone-hour + $0.01/GB | 3 endpoints x 2 zones: about $44/month; the S3 gateway endpoint is free |

Plus the ALB, CloudFront requests and data transfer, CloudWatch Logs. Sources:
[VPC pricing](https://aws.amazon.com/vpc/pricing/), [Fargate pricing](https://aws.amazon.com/fargate/pricing/),
[PrivateLink pricing](https://aws.amazon.com/privatelink/pricing/). `NatGatewayCount=1` saves one
gateway and one address but loses zone redundancy for IPv4 egress.

The endpoints are optional because every service the tasks use has an IPv6 endpoint reachable
through the egress-only gateway (ECR Public `ecr-public.aws.com`, ECR `*.dkr-ecr.<region>.on.aws`,
CloudWatch Logs `logs.<region>.api.aws`, Secrets Manager). Whether Fargate's log driver uses the
IPv6 Logs endpoint in an IPv6-only task is not documented; if it does not, log traffic goes through
NAT64 (works, costs NAT processing). Turn the endpoints on to keep that traffic in the VPC.

## Verify a deployment

Use a test stack (or temporarily point `TargetOrigin` at these services), with `P` = the proxy URL
(`https://<distribution>/_/proxy`):

1. **Both client families reach it**: `curl -6 -sI $P/x` and `curl -4 -sI $P/x` give the
   upstream's answer; `x-cache: Miss from cloudfront` on every request.
2. **IPv4 egress = Elastic IP**: deploy with `TargetOrigin=https://ipv4.icanhazip.com`
   (A records only, so DNS64/NAT64 is used). `curl -s $P/` prints one of `EgressIpv4Addresses`.
   icanhazip reports the TCP source and ignores `X-Forwarded-For`; services that trust that header
   (e.g. checkip.amazonaws.com) show the client instead.
3. **IPv6 egress = proxy /64**: `TargetOrigin=https://ipv6.icanhazip.com`. The address printed is
   inside one of `EgressIpv6Prefixes`.
4. **ipv4-fixed**: `TargetOrigin=https://icanhazip.com`, `EgressMode=ipv4-fixed`,
   `TargetIPv4=<one A record of icanhazip.com>`: prints an Elastic IP although the name has AAAA.
5. **No caching**: repeat the same GET; every response has `x-cache: Miss from cloudfront` and the
   upstream's own headers (nginx sends no `Cache-Control` of its own and stores nothing).
6. **WebSocket**: `TargetOrigin=https://echo.websocket.org`, `StripPathPrefix=true`;
   `websocat wss://<distribution>/_/proxy/` echoes what you type.
7. **Rolling update keeps the addresses**: `aws ecs update-service --cluster <ClusterName>
   --service <ServiceName> --force-new-deployment`, wait for the deployment to finish, repeat 2-3.
   The IPv4 address is the same; the IPv6 address changes but stays in the /64.
8. **Origin secret**: with `OriginSecretArn`, a request straight to the ALB from inside the VPC
   without the header gets 403.

Offline checks in this repository: `scripts/verify.sh` runs `tests/test_oa_mcp_proxy.py`
(template, start-up script with a stand-in nginx and `nginx -t` in the real image, custom-resource
code) and `cfn-lint`. `oa-mcp-proxy/tests/functional_test.py` runs nginx with the generated
configuration in Docker against a local TLS upstream (paths, headers, streaming, WebSocket, origin
secret, TLS verification).

## Limits

- **HTTPS between CloudFront and the ALB is not verified.** CloudFront checks an origin certificate
  against the origin domain name; a certificate cannot cover the ALB's `elb.amazonaws.com` name, so
  the template uses `AlbCertificateDomain` as the origin domain. AWS does not document how VPC
  origins validate certificates. The default (HTTP inside the VPC origin connection) is what the
  existing deployments use.
- CloudFront ends a response after `OriginReadTimeout` seconds without data (max 120) and a
  WebSocket after 10 minutes without data. Viewers cannot use WebSocket over HTTP/2 or HTTP/3.
- Changing the VPC origin's protocol settings (e.g. adding `AlbCertificateArn` later) requires
  removing it from every distribution first.
- The ALB's own subnets have no IPv4 route to the internet; that is intentional.
- No ECS Exec in IPv6-only tasks. To debug, read the access log or run a task with the same image in
  a dual-stack subnet.

## Troubleshooting

| Symptom | Check |
|---|---|
| Tasks stop at start, log line starting `oa-mcp-proxy:` | A parameter was rejected (target host, port, IPv4, secret format) |
| `CannotPullContainerError` | Image name not dual-stack (use `ecr-public.aws.com/...` or `*.dkr-ecr.<region>.on.aws/...`), or no route yet |
| 502 from CloudFront for all requests | ALB security group rules (two prefix-list rules on the listener port), target health in the target group, upstream TLS (`TargetTlsVerify`) |
| 504 from CloudFront | Upstream slower than `OriginReadTimeout`, or the target allowlist does not include the egress addresses |
| 403 from nginx | `X-Origin-Verify` missing or different (secret rotation in progress?) |
| Target sees an unexpected IPv6 address | It is in `EgressIpv6Prefixes`; use `ipv4-fixed` if the target allowlists single IPv4 addresses |
