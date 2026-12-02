# OA MCP connector for Amazon Quick

A Go service that lets Amazon Quick (Chat, Agents, Flows) use an intranet OA system through MCP,
as the signed-in employee. It implements the design in `../oauth-oa/quick-oa-mcp-connector.md`,
mode 1B. In mode 1B the connector is the OAuth 2.1 authorization server for Quick and an OAuth
client of the upstream identity provider:

```
Amazon Quick --OAuth (PKCE, resource)--> connector /oauth/*  --OIDC (PKCE)--> upstream IdP
             --MCP + Bearer------------> connector /mcp      --HTTPS + mTLS--> OA gateway
```

Quick only receives tokens that this service issues. The tokens are opaque, bound to
`<publicBaseUrl>/mcp`, and stored as SHA-256 hashes. Access tokens last 1 h. Refresh tokens last
30 days, rotate on every use, and have reuse detection. The upstream tokens never leave the
service. They are sealed with AES-256-GCM, refreshed under a lock, and used by the tools on the
user's behalf. This follows the MCP authorization spec: no token passthrough.

For now the upstream IdP is **Google**, so the flow can be tested end to end. For the OA's own
OAuth server, change `upstream` in the config (issuer or explicit URLs, `subjectClaim`).

## Layout

| Path | What |
|---|---|
| `cmd/server` | entry point; `server hash-secret` hashes a client secret for the config |
| `configs/config.yaml` | configuration; secrets come from `${ENV}` |
| `internal/config` | loading, defaults, validation |
| `internal/oauth` | authorization server: metadata (RFC 8414, RFC 9728), authorize, consent, token, revoke, upstream custody |
| `internal/upstream` | OIDC client for the upstream IdP (discovery, PKCE, refresh, userinfo) |
| `internal/mcpserver` | MCP Streamable HTTP (official Go SDK, stateless JSON), Bearer check, Origin check, tools |
| `internal/oa` | OA backends: `demo` (sample data per user) and `gateway` (intranet OA gateway over mTLS) |
| `internal/store` | key-value store: process memory (one replica) or Redis (several replicas) |
| `internal/seal` | AES-GCM sealing and HMAC tags (consent CSRF) |

## Tools

| Tool | Scope | `readOnlyHint` |
|---|---|---|
| `oa_whoami` | oa.read | yes; calls the upstream userinfo endpoint with the stored upstream token |
| `oa_list_todos`, `oa_get_flow`, `oa_search_flows`, `oa_search_contacts` | oa.read | yes |
| `oa_approve`, `oa_create_leave` | oa.write | no; optional `idempotency_key` (a retry within 10 minutes returns the first result) |

Input schemas use Draft 7 with a root-level `required` array, as Quick requires. A token without
`oa.write` does not see the write tools at all. Every call is logged as
`{"event":"tool_call","sub":…,"tool":…,"ok":…,"ms":…}` with no arguments or tokens.

## Endpoints

| Path | Purpose |
|---|---|
| `POST /mcp` | MCP. Without a valid token: `401` with `WWW-Authenticate: Bearer resource_metadata="…/.well-known/oauth-protected-resource/mcp", scope="oa.read oa.write"` |
| `GET /.well-known/oauth-protected-resource[/mcp]` | protected resource metadata with `scopes_supported` (Quick reads scopes from here) |
| `GET /.well-known/oauth-authorization-server` | AS metadata; S256 only; no `registration_endpoint` (clients are pre-registered) |
| `GET /oauth/authorize` → upstream → `GET /oauth/callback` → `POST /oauth/consent` | sign-in and consent; redirects to Quick with `code`, `state`, `iss` |
| `POST /oauth/token` | `authorization_code` and `refresh_token`; client auth with Basic or `client_secret_post` |
| `POST /oauth/revoke` | RFC 7009 |
| `GET /healthz`, `GET /readyz` | liveness; readiness checks the store |

## Configuration

Edit `configs/config.yaml` and set these environment variables:

| Variable | Value |
|---|---|
| `PUBLIC_BASE_URL` | the URL Quick and browsers use, e.g. `https://oa-mcp.example.com`; also the OAuth issuer |
| `QUICK_CLIENT_SECRET_SHA256` | SHA-256 of the secret you give Quick: `openssl rand -hex 32 \| tee quick-secret.txt \| go run ./cmd/server hash-secret` |
| `UPSTREAM_CLIENT_ID`, `UPSTREAM_CLIENT_SECRET` | the OAuth client at the upstream IdP (Google: a "Web application" client) |
| `STORE_ENCRYPTION_KEY` | `openssl rand -base64 32`; the same value on every replica |
| `REDIS_URL` | empty for a single replica; `redis://:password@redis.intra:6379/0` otherwise |

At the upstream IdP, register the redirect URI `<PUBLIC_BASE_URL>/oauth/callback`. For Google,
`authParams: {access_type: offline, prompt: consent}` is needed to get a refresh token.
`upstream.allowedEmailDomains` restricts who can sign in. Only verified emails count.

To go from the demo to the real OA, set `oa.backend: gateway` and fill in `oa.gateway`: base URL,
CA, client certificate and key, and endpoints written as `"METHOD /path"` with `{id}`. Each request
carries the user in `X-MCP-User`, plus the user's upstream token as Bearer when
`forwardUpstreamToken` is true. The gateway or the OA authorizes each user. Status mapping:
401 and 3xx mean the user has to sign in again (all of the user's tokens are revoked); 404 is
not found; 400, 409 and 422 are shown to the user as invalid input.

## Run

```bash
scripts/verify.sh                       # gofmt, vet, tests with -race, build
go run ./cmd/server -c configs/config.yaml
docker build -t oa-mcp-connector .      # static binary on alpine, non-root
```

## Intranet deployment

The service is meant to run inside the corporate network (Kubernetes, ECS, a VM) close to the OA.
Quick reaches it in one of two ways:

1. **Private, through a Quick VPC connection** (design doc 9.5). Run the service behind an internal
   load balancer in a VPC that reaches the intranet over Direct Connect, VPN or a transit gateway.
   In Quick, create a VPC connection and set a Route 53 Resolver inbound endpoint on it, because
   Quick does not use the VPC default resolver. In the connector, choose that VPC connection for
   both *Connection type* and *Auth server connection type*. Employees' browsers must also reach
   `PUBLIC_BASE_URL` for sign-in, so they need the office network or VPN. Trade-off: custom MCP
   connectors that use a VPC connection do not support **Sync**, so tool changes mean re-creating
   the connector.
2. **Public entry through CloudFront only** (design doc 9.1). Only CloudFront or Global Accelerator
   faces the internet. If the origin is a Lambda Function URL with OAC, OAC takes the
   `Authorization` header. In that case, copy the Bearer token to `x-mcp-authorization` in a viewer
   function and set `server.authHeaders: [x-mcp-authorization, Authorization]`.

Either way, terminate TLS in front of the service. Set `server.allowedOrigins` if browsers call
`/mcp` (Quick sends no Origin). Use Redis when you run more than one replica, because codes,
refresh rotation and the upstream refresh lock have to be shared.

## Create the connector in Quick

Quick console → **Connectors** → **Create for your team** → **Model Context Protocol (MCP)**
(Enterprise; design doc 10.1):

| Field | Value |
|---|---|
| MCP server endpoint | `<PUBLIC_BASE_URL>/mcp` |
| Authentication | **User authentication** |
| Client ID / Client Secret | `quick-oa-connector` / the secret in `quick-secret.txt` |
| Token URL | `<PUBLIC_BASE_URL>/oauth/token` |
| Authorization URL | `<PUBLIC_BASE_URL>/oauth/authorize` |
| Redirect URL | `https://<region>.quicksight.aws.amazon.com/sn/oauthcallback`; must match `redirectUris` exactly |

Set `oa_approve` and `oa_create_leave` to **Always ask**, then share the connector. Each user
clicks **Sign in** once, signs in at the upstream IdP, and allows access on the consent page.

## Tests

`go test ./...` runs offline:

- `internal/app`: Quick's whole flow against a fake OIDC provider, with MCP calls made by the
  official Go SDK client. It covers 401 discovery and metadata, consent, code exchange (Basic and
  post), tools, readOnlyHint and the schema shape, and idempotency. It also covers acceptance cases
  T1–T5 (unknown redirect, wrong verifier, code reuse, refresh reuse after the grace period
  revoking the family) and T12 (upstream `invalid_grant` → "sign in again" and every token
  revoked). Further cases: token expiry, scope filtering, the browser-binding cookie, Origin 403,
  and the alternative auth header.
- `internal/oa`: the gateway over real mTLS (generated CA). It checks headers, status mapping, the
  refusal without a client certificate, and the refusal of an unknown server CA.
- `internal/store`: the same contract on memory and Redis (miniredis), including atomic single use.
- `internal/seal`, `internal/config`: tampering, wrong AAD, validation, and the shipped config.

Not documented by AWS, so handled leniently and to be confirmed with Quick (design doc 3.2):
whether Quick sends `resource` on refresh (an absent value means this server), and the default
scope when `scopes_supported` is missing (unknown scopes are dropped).
