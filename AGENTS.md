# quick-sso-feishu-aws-iam

Feishu sign-in to Amazon Quick via IAM Identity Center + Lambda, auto registration of Quick users,
and a Feishu inbox MCP server for Quick Flows. Python 3.13 Lambdas (arm64), SAM templates.

## Verify

`scripts/verify.sh` — offline; runs all tests (SAML checked by python3-saml/libxmlsec1, MCP checked
by the official MCP Python SDK client, Feishu event AES/signature). Must pass before a change is done.

## Layout

- `src/feishu_idc_bridge/` SAML IdP bridge + JIT (`app.py` routes, `saml.py`, `feishu.py`, `provision.py`)
- `src/feishu_idc_sync/` contact-event and reconcile sync into the identity store
- `src/feishu_inbox_mcp/` MCP server (`server.py`), tools (`tools.py`), Feishu calls (`feishu_api.py`), OAuth front (`oauth.py`)
- `cloudformation/feishu-sso.yaml` single-file stack (console upload); code zips in `dist/` pinned by SHA-256, rebuilt with `scripts/package_oneclick.py` (commit + tag)
- `infra/stack.yaml` + `scripts/deploy.sh` same stack from a checkout (bridge, Lambda@Edge body hash, OAC, CloudFront or a route on an existing distribution, Quick mapping, Kiro plan); custom resources in `src/deploy_custom/`, edge code in `src/edge_body_hash/`
- `infra/` other SAM templates; build the shared bundle with `scripts/build.sh` first
- `oa-mcp-connector/` deployment of the MCP connector for web applications without an API (Chinese): `README.md` (image `ghcr.io/aws300/deploy:oa-mcp`, config, Kubernetes/Docker, troubleshooting), `config.example.yaml` (products `agentx` = agentx.nx.run, `scaffold` = scaffold.nx.run; OAuth clients are built into the image, env `QUICK_REDIRECT_URIS`), `deploy/`, `docs/quick-connector.md` (Amazon Quick, whole organization). The Go source is the private repository `aws300/oa-mcp-connector`; it runs on EKS `nxdev` in namespace `oa-mcp` on one port (8080): `/_/connector/<product>/` for clients, the sign-in page at `/_/mcp/auth` of each application host
- `oa-session-example/` test application whose sign-in ends quickly in a browser (`app.py`), deployed with a connector of its own at oa-session-example.nx.run (namespace `oa-session-example`, `deploy.sh`); `verify.py` checks live that the connector keeps the sign-in (Playwright + the connector's REST interface, about 8 minutes); the same application as `oa-remote-example.nx.run` is product `remote` without `redirect_uri` (remote login: the user logs in on the sign-in page, in a browser of the connector), checked by `verify.py --remote`; `oa-session-example/jeesite/` is JeeSite 4.1.8 as product `iframe` (`redirect_uri: "<iframe>"` + `remoteLogin: true`, `authUrl` below the context path `/js`) at `oa-iframe-example.nx.run`: its deployment (namespace `oa-example`), the product in the example connector and the image tag `ghcr.io/aws300/deploy:oa-jeesite-4.1.8` were deleted on 2026-12-05, the code stays (`build.sh` image, `deploy.sh`, `verify.py login|iframe|cdp [--mcp]`; to run it again see its README, "重新部署"); the example connector has `server.proxyOnly: true`, so clients reach it only through the customer proxy route `oa-example` (`https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/<product>`, the default `--address`, the way Amazon Quick connects; deleting that route breaks `verify.py`); `--mcp` also calls every tool with the official MCP SDK client (`mcp_check.py`)
- `oa-mcp-proxy/` standalone fixed-egress proxy stack (`template.yaml`: CloudFront VPC origin, internal dual-stack ALB, Envoy (Docker Hub distroless) on Fargate in IPv6-only subnets, NAT64 + EIGW; the Envoy config is structured YAML turned into `--config-yaml` JSON by `Fn::ToJsonString`, the custom-resource Lambda is inline); `oa-mcp-proxy/tests/render.py` renders the Envoy command like CloudFormation; tests in `tests/test_oa_mcp_proxy.py` and `oa-mcp-proxy/tests/functional_test.py`
- `scripts/proxy_route.py` customer proxy route `/_/proxy/*`: CloudFront behavior + Envoy Gateway objects on EKS `nxdev` (namespace `quick-proxy`); `apply`, `status`, `verify`, `delete`; `--customer <id>` for a per-customer route that removes `/_/proxy/<id>`
- `docs/solution.md` the customer document (Chinese by request); `docs/usage.md` endpoints, config, commands; `docs/research/` cited evidence

## Rules

- Every Feishu/AWS behaviour the code relies on must be cited in `docs/solution.md` with an official
  URL; mark anything not documented as such. Do not add endpoints from memory.
- Feishu token exchange uses `https://accounts.feishu.cn/oauth/v3/token` (v2 is legacy).
- IdC needs NameID format `emailAddress` equal to the IdC UserName; the bridge uses the email as both.
- Live checks against AWS (`scripts/verify_idc_jit.py`, self-test stacks) must create only
  temporary, clearly named resources and delete them in the same run. Never add test users to
  groups mapped to Quick roles (that bills them).
- Only CloudFront / Global Accelerator may face the internet: Function URLs use `AWS_IAM` + OAC.
- The test account 131166810173 (IdC account instance) already uses the bridge as external IdP for
  Quick and Kiro (stack `feishu-sso` in us-east-1, route `/feishu-sso/*` on distribution
  E2V3J4KZLOTESV owned by stack `nx`). Kiro Pro and Quick seats are billed: deleting an IdC user does
  not end its subscriptions.

- The proxy route must keep three properties, each checked by `scripts/proxy_route.py verify`:
  upstream resolved over IPv4 only (the static egress IPs are the NAT gateway Elastic IPs of stack
  `nx`), no caching on any hop, upstream idle timeout below the NAT gateway's 350 s.
- `kubectl` in this workspace runs inside pod `box` on managed node group `static-cpu`: updating
  that node group ends the session.

## When X, read Y

- Changing sign-in or provisioning: `docs/solution.md` sections 2–3, `docs/research/aws-identity.md`
- Changing MCP tools or Feishu calls: section 4, `docs/research/feishu-open-platform.md`
- Changing the Flow design: section 5, `docs/research/quick-flows-mcp.md`
- Changing the proxy route or its upstream: section 9, `docs/usage.md` "Customer proxy route"
- Deploying or changing the connector's configuration: `oa-mcp-connector/README.md` (sections 3, 4, 8); a change that was run live goes into its "会出什么错" table
- Changing `oa-mcp-proxy/`: section 10, `oa-mcp-proxy/README.md`; re-run `scripts/verify.sh` (cfn-lint + tests) and `oa-mcp-proxy/tests/functional_test.py`
