# Usage

Three AWS Lambda functions (Python 3.13, arm64) that connect Feishu (Lark) with Amazon Quick
Enterprise through IAM Identity Center. The design, the API evidence and the verification record
are in [`solution.md`](solution.md) (Chinese).

## Commands

| Command | What it does |
|---|---|
| `scripts/verify.sh` | Offline tests (creates `.venv` from `requirements-dev.txt` on first run) |
| `scripts/build.sh` | Builds the shared arm64 bundle `build/lambda` used by all templates |
| `python scripts/make_secret.py <name> <region>` | Creates the bridge secret: SAML key + self-signed cert, state key, `FEISHU_APP_SECRET` from env |
| `aws cloudformation package` + `deploy` on `infra/*.yaml` | Deploys a component (SAM transform; needs `CAPABILITY_IAM CAPABILITY_AUTO_EXPAND`) |
| `python scripts/verify_idc_jit.py <identity-store-id> <region>` | Live JIT check with a temporary user and group, deleted afterwards |
| `python scripts/e2e_deployed.py <bridge-url> <acs> <issuer>` | Drives a deployed bridge end to end and validates the SAML response |
| `python scripts/mcp_probe.py <mcp-url>/mcp <bearer>` | Calls a deployed MCP server with the official MCP SDK client |
| `.venv/bin/python scripts/proxy_route.py apply [--upstream https://host/]` | Creates or updates the customer proxy route `/_/proxy/*` (Envoy Gateway objects + CloudFront behavior) |
| `.venv/bin/python scripts/proxy_route.py verify` | Live check of the proxy route with a temporary route, deleted afterwards: egress IP and no caching |
| `.venv/bin/python scripts/proxy_route.py egress` | Prints the fixed egress IPs of the proxy route, one per line |
| `aws cloudformation deploy --template-file oa-mcp-proxy/template.yaml --s3-bucket <b> --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameter-overrides CustomerId=<id> TargetUrl=https://<host>/` | Standalone fixed-egress proxy stack (CloudFront VPC origin, ALB, Fargate nginx); see `oa-mcp-proxy/README.md` |
| `.venv/bin/python oa-mcp-proxy/tests/functional_test.py` | Envoy of that stack in Docker against a local TLS upstream (needs Docker) |

## Single-file deployment (`cloudformation/feishu-sso.yaml`)

Upload the file in the CloudFormation console (us-east-1); only `FeishuAppId` and
`FeishuAppSecret` are required. The Feishu-side setup (before and after deploying) and
troubleshooting are in the README; the Chinese guide is `docs/solution.md` section 6.0. Custom resources (`src/deploy_custom/`):
`IdentityCenter` (find or create the instance, check Quick and Kiro), `IdentityStoreGroup`,
`QuickRoleMembership`, `SigningMaterial`, `DistributionRoute`, `IdentitySource` (switch IdC to the
bridge, replacing other external IdPs; stores IdC ACS URLs and issuer in the bridge secret). Rebuild
the zips with `scripts/build.sh && .venv/bin/python scripts/package_oneclick.py vX.Y.Z`.

## One-click deployment from a checkout (`infra/stack.yaml`, `scripts/deploy.sh`)

Feishu sign-in for Amazon Quick and Kiro in one stack (us-east-1, because of Lambda@Edge):
bridge Lambda (Function URL `AWS_IAM`, reachable only through CloudFront OAC), Lambda@Edge
origin-request function that adds `x-amz-content-sha256` for POST bodies, OAC, a new CloudFront
distribution or a `<PathPrefix>/*` route on an existing one, signing key/cert and state key in
Secrets Manager, the IdC group for new users with its Quick role, and a Kiro plan per new user.

```bash
FEISHU_APP_ID=cli_xxx FEISHU_APP_SECRET=... IDENTITY_STORE_ID=d-xxxxxxxxxx \
IDC_ACS_URLS="<dual-stack ACS>,<IPv4 ACS>" IDC_ISSUER_URL=<issuer> \
[EXISTING_DISTRIBUTION_ID=E... PUBLIC_HOST=sso.example.com] STACK=feishu-sso scripts/deploy.sh
```

Optional env: `PATH_PREFIX` (`/quick-sso`), `QUICK_GROUP` (`quick-feishu-users`), `QUICK_ROLE`
(`READER_PRO`, `NONE` = no mapping), `KIRO_SUBSCRIPTION` (`pro`, empty = none),
`ALLOWED_TENANT_KEYS`, `ALLOWED_EMAIL_DOMAINS`, `APP_START_URL`, `IDENTITY_STORE_REGION`,
`ARTIFACT_BUCKET` (default: a private `<account>-<stack>-artifacts` bucket).

Manual steps (no API for them):
1. Feishu app: follow "Step 1: Feishu app" in the README (scopes `contact:user.email:readonly`,
   `contact:user.employee:readonly`, availability, version approval, App ID / App Secret).
2. IdC > Settings > Change identity source > External identity provider: copy both ACS URLs and
   the issuer, keep the wizard open.
3. Run `scripts/deploy.sh`; add output `FeishuRedirectUrl` to the Feishu app's redirect URLs.
4. Upload output `IdpMetadataUrl` in the wizard and confirm. To rotate the certificate later:
   import the new one under Authentication, then delete the old one.
5. With an existing distribution: CNAME `PUBLIC_HOST` to it. If another CloudFormation stack owns
   that distribution, its next update drops the route; run `scripts/deploy.sh` again.

Kiro: `kiro-cli login --license pro --identity-provider <IdC portal URL> --region <region>`.
Kiro plans and Quick roles are billed and survive deletion of the IdC user; unsubscribe first.

## Components

### SAML bridge (`infra/template.yaml`, option B)

Routes on the Function URL:

| Route | Purpose |
|---|---|
| `GET /saml/metadata` | IdP metadata to upload to IAM Identity Center (external identity provider) |
| `GET\|POST /saml/sso` | SP-initiated sign-in from IAM Identity Center |
| `GET /login` | IdP-initiated sign-in |
| `GET /callback` | Feishu OAuth redirect URI (add to the Feishu app's redirect URL list) |

Parameters: `IdentityStoreId`, `IdcAcsUrl`, `IdcIssuerUrl`, `FeishuAppId`, `SecretArn`,
`DefaultGroups` (IdC groups for new users, mapped to a Quick role), `AllowedTenantKeys`,
`AllowedEmailDomains`, `AppStartUrl`, `BaseUrl`, `PathPrefix`, `CloudFrontDistributionArn`
(Function URL becomes `AWS_IAM`), `SsoBindings`, `FeishuScope`, `FeishuPkce` (default `false`:
Feishu rejected every `code_verifier` in a live test), `KiroSubscription`. Secret keys: `feishu_app_secret`, `state_key`,
`saml_private_key_pem`, `saml_cert_pem`.

### Contact sync (`infra/sync.yaml`, option A)

Function URL = Feishu event request URL for `contact.user.created_v3`, `updated_v3`,
`deleted_v3`. EventBridge runs a reconcile every 6 hours; run it by hand with payload
`{"action":"reconcile"}`. Parameters: `IdentityStoreId`, `FeishuAppId`, `SecretArn`
(`feishu_app_secret`, `feishu_encrypt_key`, `feishu_verification_token`), `DefaultGroups`,
`SyncDepartmentIds`, `ReconcileSchedule`. Env `DELETE_ON_REMOVE=true` deletes offboarded users
instead of only removing their group memberships.

### Feishu inbox MCP server (`infra/inbox-mcp.yaml`)

| Route | Purpose |
|---|---|
| `POST /mcp` | MCP (Streamable HTTP, JSON responses); `Authorization: Bearer <Feishu user_access_token>` |
| `GET /.well-known/oauth-protected-resource` | RFC 9728 metadata |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 metadata |
| `GET /oauth/authorize` | Redirects to Feishu authorize with the scopes the tools need |
| `POST /oauth/token` | Forwards to `https://accounts.feishu.cn/oauth/v3/token` |

Tools: `feishu_list_my_tasks`, `feishu_list_unread_messages`, `feishu_get_chat_history`,
`feishu_reply_message`, `feishu_create_task`, `feishu_complete_task`,
`feishu_mark_messages_handled`.

Amazon Quick connector: endpoint `<McpUrl>mcp`, User authentication, Client ID/Secret = Feishu
App ID/Secret, Authorization URL `<McpUrl>oauth/authorize`, Token URL `<McpUrl>oauth/token`,
Redirect URL `https://<region>.quicksight.aws.amazon.com/sn/oauthcallback` (also add it to the
Feishu app). Feishu scopes (override with env `FEISHU_SCOPES`): `offline_access task:task:read
task:task:write im:message im:message:readonly im:message.p2p_msg:get_as_user
im:message.group_msg:get_as_user im:message.send_as_user search:message contact:user:search`.

## Standalone proxy stack (`oa-mcp-proxy/`)

Same job as the route below, without EKS: its own VPC; Envoy v1.40 (Docker Hub, distroless) on ECS
Fargate (ARM64) in IPv6-only subnets behind an internal dual-stack ALB and a dual-stack CloudFront
VPC origin. Defaults: `https://<distribution>/_/proxy/example/*` -> `https://example.com/*`
(parameters `CustomerId`, `TargetUrl`); nothing is cached on any hop (CachingDisabled, and Envoy
sets `Cache-Control: no-store`). IPv6 leaves
through an egress-only internet gateway (source in each proxy subnet's /64), IPv4 through DNS64 /
NAT64 and the NAT gateways' Elastic IPs. Outputs `EgressIpv4Addresses`, `EgressIpv6Prefixes` and
`AllowlistOnTarget` list what the target must allow. It can create a distribution, add itself to an
existing one (`ExistingDistributionId`) or only create the VPC origin. Deployment, parameters,
integration and verification: [`oa-mcp-proxy/README.md`](../oa-mcp-proxy/README.md); sources:
`docs/solution.md` section 10.

## Customer proxy route (`scripts/proxy_route.py`)

`https://<distribution>/_/proxy/<customer_id>/...` is forwarded to
`https://<upstream>/_/proxy/<customer_id>/...` (same path and query, `Host` rewritten). It lets
Amazon Quick reach a service inside a customer network that only admits a fixed source IP, for
example `oa-mcp-connector`. It uses what stack `nx` already runs; nothing new is exposed.

```
viewer -> CloudFront E2V3J4KZLOTESV, behavior /_/proxy/* (first in the list, CachingDisabled)
       -> VPC origin -> internal ALB -> Envoy Gateway on EKS nxdev (namespace quick-proxy)
       -> NAT gateway Elastic IP -> https://<upstream>
```

| Command | Effect |
|---|---|
| `scripts/proxy_route.py apply` | First use: upstream `https://www.example.com/`. Later runs keep the deployed upstream |
| `scripts/proxy_route.py apply --upstream https://oa.customer.com/` | Changes the upstream (`https://host[:port]/` only; Envoy picks it up in seconds, CloudFront is not touched) |
| `scripts/proxy_route.py status` | Deployed upstream, route state, and the egress IPs to allowlist |
| `scripts/proxy_route.py egress` | Only the egress IPs, one per line (no `kubectl`, no CloudFront access needed) |
| `scripts/proxy_route.py verify` | Temporary route to an AWS IP echo service; fails unless the egress IP is a NAT gateway Elastic IP and every request reaches Envoy |
| `scripts/proxy_route.py render` | Prints the objects without changing anything |
| `scripts/proxy_route.py delete` | Removes the route, the namespace `quick-proxy` and the behavior |
| `scripts/proxy_route.py apply --customer customer101 --upstream https://mcp-oa.nx.run/` | Route of one customer: `/_/proxy/customer101/x` goes to `https://mcp-oa.nx.run/x` (prefix removed). `status`, `render` and `delete` take `--customer` too; `delete --customer` removes only that route |

`kubectl` must point at the cluster; other environments set `--distribution`, `--origin`,
`--cluster`, `--region`, `--gateway`, `--host`.

A new environment gets the same objects from the stack template itself
(`platform/deploy/CloudFormation/CloudNativeFormation.yaml`): parameters `ProxyUpstreamHost`
(default `www.example.com`) and `ProxyUpstreamPort`, outputs `ProxyUrl` and `ProxyEgressIps`.
The script and the template write identical objects, so either can change the upstream; a stack
update puts the parameter value back.

- **Egress IPs** (give all three to the customer, one per Availability Zone): `52.10.34.97`,
  `44.245.183.134`, `52.13.14.73`. They are the Elastic IPs of the NAT gateways of stack `nx` and
  are shared with every other workload in that VPC. How to get them: next section.
- **No caching**: CloudFront uses the managed `CachingDisabled` policy (error responses are not
  cached either), Envoy has no cache filter, and every response gets `Cache-Control: no-store`.
- **Limits**: CloudFront ends a response after 60 s without data (origin read timeout of the VPC
  origin). CloudFront talks to the load balancer over HTTP inside the VPC origin connection; TLS
  is used viewer to CloudFront and Envoy to upstream.
- **What the upstream receives**: the original path and query, `Host` of the upstream,
  `X-Forwarded-Host` with the public host, `X-Forwarded-For`. The platform header
  `X-CloudFront-Secret` is removed.
- **Customer routes** (`--customer <id>`): the upstream sees the path without `/_/proxy/<id>`. The
  route sets `X-Forwarded-Host` (the public host; exactly one `--host`), `X-Forwarded-Prefix`
  (`/_/proxy/<id>`) and `X-Forwarded-Proto: https`, replacing anything a client sent, so the
  upstream can build its public URLs; `oa-mcp-connector` does that for addresses listed in
  `server.trustedBases`. A longer prefix wins over the general route, and `/_/proxy/a` does not
  match `/_/proxy/ab`. The three properties above (IPv4 only, no caching, idle timeout) are the same.
  The route also answers the OAuth metadata locations at the host root, where MCP clients look
  first (RFC 8414 section 3.1, RFC 9728 section 3.1):
  `/.well-known/<kind>/_/proxy/<id>/<path>` goes to `<upstream>/.well-known/<kind>/<path>` for
  `oauth-authorization-server`, `oauth-protected-resource` and `openid-configuration`. These
  paths do not use the `/_/proxy/*` behavior: on distribution E2V3J4KZLOTESV the existing
  behavior `/.well-known/*` sends them to the same origin and caches every answer for one hour
  (cache policy `nxdev-html-1h`). The metadata does not change, so that is harmless, but an
  answer fetched before the route existed stays for up to an hour unless it is invalidated
  (`aws cloudfront create-invalidation --paths "/.well-known/oauth-authorization-server/_/proxy/<id>/..."`).

### Getting the fixed egress IPs after deployment

The list is read from AWS, not stored anywhere: it is the Elastic IPs of the public NAT gateways
in the VPC of the EKS cluster.

| Way | Command | Needs |
|---|---|---|
| Script | `.venv/bin/python scripts/proxy_route.py egress [--cluster nxdev --region us-west-2]` | `eks:DescribeCluster`, `ec2:DescribeNatGateways` |
| Script, with the rest of the state | `scripts/proxy_route.py status` (also printed at the end of `apply`) | the above, `kubectl`, `cloudfront:GetDistribution` |
| Stack output | `aws cloudformation describe-stacks --stack-name <stack> --query "Stacks[0].Outputs[?OutputKey=='ProxyEgressIps'].OutputValue" --output text` | a stack created from `CloudNativeFormation.yaml` with the `ProxyRoute` resource. Stack `nx` is older and has no such output: use the script |
| AWS CLI only | `aws ec2 describe-nat-gateways --filter Name=vpc-id,Values=<vpc> Name=state,Values=available --query "NatGateways[?ConnectivityType=='public'].NatGatewayAddresses[].PublicIp" --output text` | `<vpc>` from `aws eks describe-cluster --name <cluster> --query cluster.resourcesVpcConfig.vpcId --output text` |

- All of them go to the customer's allowlist: there is one NAT gateway per Availability Zone and
  a request leaves through the zone its Envoy pod runs in.
- `scripts/proxy_route.py verify` shows what the upstream really receives (30 requests through
  CloudFront to an AWS IP echo service) and fails if an address is not in the list.
- The list changes only when a NAT gateway or its Elastic IP is replaced, for example when the
  stack that owns the VPC is rebuilt. Read it again after such a change and tell the customer.

## Not on GitHub

Nothing: no media; secrets live in AWS Secrets Manager.
