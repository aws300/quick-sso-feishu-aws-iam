# OA MCP connector for Amazon Quick

A Go service that lets Amazon Quick (Chat, Agents, Flows) use an intranet OA system through MCP,
as the signed-in employee. It follows the design in `../oauth-oa/quick-oa-mcp-connector.md` and has
two modes, which can run side by side:

| Mode | For | Sign-in | Tools reach the OA through |
|---|---|---|---|
| **OAuth mode** (1B) | an OA with an OAuth server and an API | upstream identity provider | the OA gateway, HTTPS + mTLS |
| **Browser mode** (2A) | an OA without OAuth and without an API (JSP applications) | the OA session of the user's browser | a headless Chrome per call |

The browser mode is described in [Browser mode](#browser-mode). The rest of this section is the
OAuth mode, where the connector is the OAuth 2.1 authorization server for Quick and an OAuth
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
| `cmd/server` | entry point: main port, auth port, session keeper; `server hash-secret` hashes a client secret for the config |
| `configs/config.yaml` | configuration of the OAuth mode; secrets come from `${ENV}` |
| `configs/config.browser.yaml` | configuration of the browser mode (product `nx`) |
| `docs/quick-connector.md` | how to connect Amazon Quick to the browser mode (Chinese): client registration, console fields, self-check, first use |
| `internal/config` | loading, defaults, validation |
| `internal/oauth` | authorization server: metadata (RFC 8414, RFC 9728), authorize, consent, token, revoke, upstream custody |
| `internal/upstream` | OIDC client for the upstream IdP (discovery, PKCE, refresh, userinfo) |
| `internal/mcpserver` | MCP Streamable HTTP (official Go SDK, stateless JSON), Bearer check, Origin check, tools |
| `internal/oa` | OA backends: `demo` (sample data per user) and `gateway` (intranet OA gateway over mTLS) |
| `internal/product` | browser mode: one OA system. Sign-in page (auth port), operations with session lock and cookie sync, REST API |
| `internal/session` | browser mode: cookie model, sealed session pool, HTTP refresher, keeper |
| `internal/browser` | browser mode: one headless Chrome per operation (chromedp), the step engine |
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

## Browser mode

For web applications that have no OAuth server for third parties and no API. The user's identity
exists only in their browser (cookies, localStorage, sessionStorage), and the only interface is
the pages. The connector takes that browser state over once, keeps it alive, and works on the
pages in a headless Chrome. This is a way to connect a non-standard application through browser
automation, so read [Limits to know](#limits-to-know) before using it.

```
user's browser ──► https://agentx.nx.run/_/mcp/auth?txn=…   (same origin as the application)
                ──► application's reverse proxy, /_/mcp/* ──► :8081 auth port ──► capture
                    (not signed in: the page opens the application's login in a new tab)    ▼
Amazon Quick, Claude Code, Kiro                                                       session pool
             ──► https://<cloudfront>/_/proxy/customer101/_/connector/nx/*
             ──► proxy route (prefix removed) ──► https://mcp-oa.nx.run/_/connector/nx/*
             ──► :8080 main port ──► headless Chrome per call ──► agentx.nx.run
                                          ▲
                        keeper, every refreshInterval, each session at its own moment
```

One process, two listeners, three services:

| Service | Where | What it does |
|---|---|---|
| Sign-in page | `server.authAddr` (`:8081`), reached as `https://<application host>/_/mcp/auth` | Shows what will be shared, takes the cookies from the request (HttpOnly ones too) and localStorage / sessionStorage from the page, checks the session against the application, stores it |
| Connector | `server.addr` (`:8080`), `/_/connector/<product>/…` | OAuth endpoints for Quick, `/mcp`, `/api/*`. Each tool call starts a headless Chrome with the caller's session |
| Keeper | background | Opens each session's check page every `refreshInterval` and writes back what the application rotates |

Each product is its own OAuth issuer, MCP server and session pool. A token of one product is not
accepted by another.

### Public address

The connector does not have one fixed public address. It names itself (issuer, endpoints in the
metadata, the `resource` of its tokens, redirects) by the address of the request:

| Request | Address used |
|---|---|
| direct, `Host: mcp-oa.nx.run` | `https://mcp-oa.nx.run/_/connector/nx` |
| through a proxy that removes `/_/proxy/customer101` and sends `X-Forwarded-Host: <cloudfront>` and `X-Forwarded-Prefix: /_/proxy/customer101` | `https://<cloudfront>/_/proxy/customer101/_/connector/nx` |

The forwarded headers are used only when the resulting address matches a pattern in
`server.trustedBases` (for example `https://d111.cloudfront.net/_/proxy/*`; `*` does not cross
`/`). Otherwise the `Host` of the request is used. A token is bound to the address it was issued
under: a token obtained through one customer's prefix is refused under another prefix and at the
direct address. An authorization started under one address cannot be finished under another.

`scripts/proxy_route.py apply --customer customer101 --upstream https://mcp-oa.nx.run/` creates
such a route. It sets both headers itself, so values sent by a client do not arrive.

### Sign-in

1. The client opens `<address>/oauth/authorize` (PKCE). The connector stores the transaction, sets
   a cookie that binds it to this browser, and redirects to the sign-in page on the application
   host: `https://agentx.nx.run/_/mcp/auth?txn=…`. The application's reverse proxy forwards
   `/_/mcp/` to the auth port.
2. The page names the client (from the configuration, by the client ID of the transaction) and
   the scopes and asks **允许 / 拒绝**. On 允许 it posts the localStorage and sessionStorage of the
   origin to `/_/mcp/auth/approve`. That is a same-site request, so `SameSite=Strict` cookies are
   included. The connector opens `session.checkUrl` with the captured state. Only a session the
   application accepts is stored.
3. Not signed in: the page offers **去登录**, which opens the application's login entry
   (`redirect_uri` of the product) in a new tab, and continues by itself when the origin's
   storage changes or the user comes back to the tab.
4. The browser returns to `<address>/oauth/callback` with a single-use code (60 s). The callback
   requires the cookie from step 1, so a sign-in link sent to someone else cannot be completed in
   their browser. The client then exchanges its code for tokens as in the OAuth mode.

The sign-in does not start at the application's login with a return address
(`…/login?redirect_uri=/_/mcp/auth`), although that looks simpler: the return is in the
application's hands. A single-page application returns by changing the address bar from its
router (measured with agentx: `navigate(returnUrl)` after the OIDC callback), so the browser
shows `/_/mcp/auth` without ever loading it from the server, and the user sits in the
application instead of on the sign-in page.

Quick only receives the connector's own tokens. The browser state stays in the store, sealed with
AES-256-GCM and bound to the product and the user.

### When the session ends

The application can end a session at any time (sign-out, expiry, a sign-in elsewhere). The
connector notices it when a page lands on the login page: after a `goto`, after a click, at the
end of a call, or in the keeper. It then removes the stored session but **keeps Quick's tokens**,
and the tool answers with an error that carries a link:

```
The NX.RUN session has ended. Ask the user to open this link, sign in and allow access; then
repeat the request: https://agentx.nx.run/_/mcp/auth?reauth=…
```

The link is valid for 30 minutes and works once. The page behind it names the client whose token
asked for the link and stores the new session under the same user; with `session.identity` set,
another account is refused. The model can also ask
for the link with `<prefix>_signin` when a page looks signed out although no rule caught it.
Without an MCP token at all, Quick gets `401` and runs the sign-in above.

Signing out in the user's own browser ends the connector's session only when the application
ends the session on its server. An application that just clears its localStorage on sign-out
(agentx.nx.run and scaffold.nx.run do) leaves the tokens in the connector's copy valid: the
connector keeps working as that user until `<prefix>_signin`, `DELETE /api/session`, or the
tokens expire.

The approve form is accepted from the auth page only: by the browser's `Sec-Fetch-Site` when it
is sent, else by an `Origin` that names the host. The pages carry `Referrer-Policy: same-origin`
(under `no-referrer` Chrome posts the form with `Origin: null`). A refusal is logged as
`approve_refused`.

### Operations and the session pool

- A tool call takes the lock of the caller's session, starts a new Chrome process with a temporary
  profile, loads the cookies, the storage and the user agent captured at sign-in, and runs the steps.
- While the lock is held, the keeper skips that session. A second call of the same user waits.
- When the steps end (also when one fails), the cookies and the storage of the product origin are
  read back from Chrome and saved. Then Chrome exits and its profile is deleted.
- The keeper gives every session a random first start within `refreshInterval` and keeps that
  phase, so the refreshes of many users (one Chrome each in browser mode) are spread over the
  interval, also after a restart. In browser refresh mode at most half of `chrome.maxConcurrent`
  refresh at once (8 in http mode), so tool calls keep their share of the Chrome processes. A refresh that fails for another reason than a sign-out (network, HTTP 5xx) keeps
  the session.
- `refreshMode: browser` opens the check page in Chrome, lets its scripts run (`session.settle`)
  and saves cookies and storage back. Use it for single-page applications. `refreshMode: http` is
  a plain request that follows redirects and merges every `Set-Cookie`; it is enough for
  server-rendered pages (JSP), and cannot see that a single-page application is signed out,
  because that application answers 200 with the same HTML either way.
- `session.maxAge: -1` keeps a session for as long as the application accepts it.

### Tools and REST

| Tool | Scope | What |
|---|---|---|
| `<prefix>_session` | oa.read | whether the session is active, the user, last refresh. No cookie values |
| `<prefix>_signin` | oa.read | drops the stored session and returns the link to authorize again |
| `<prefix>_open` | oa.read | opens a page; returns title, text, links, form fields with selectors, frames |
| `<prefix>_browser` | oa.write | runs steps: `goto`, `click`, `fill`, `press`, `wait`, `text`, `html`, `snapshot`, `screenshot` |
| `<prefix>_<name>` | oa.read / oa.write | tools written in the configuration as steps with parameters (`products[].tools`) |

`<prefix>` is `products[].toolPrefix`, default `oa`. Each product is its own MCP server, so two
products may share it; give them different prefixes when one assistant uses both.

`alert`, `confirm` and `prompt` dialogs are accepted and their messages returned, because JSP
pages report results that way. Steps work on the top document; a page inside a frame is opened by
its own URL (the snapshot lists them). `goto` only accepts the product origin and `allowedHosts`.
`eval` (JavaScript) is available to configured tools; the model may use it only with
`browser.allowEval: true`. Set `browser.genericTools: false` to offer configured tools only.

| REST (same Bearer token) | |
|---|---|
| `GET <address>/api/session` | session state |
| `DELETE <address>/api/session` | forget the session and revoke the caller's tokens |
| `POST <address>/api/browser` | `{"steps":[…]}`; same as `<prefix>_browser`. Without a session: `409` with `authorize_url` |

### Which clients may connect

Only the applications in `oauth.clients`. There is no dynamic client registration and no client
metadata document, so a client that is not listed gets no token: `/oauth/authorize` answers 400
for an unknown `client_id` or redirect address, before any sign-in page.

| Client | Kind | What proves it |
|---|---|---|
| Amazon Quick | confidential | its client secret at the token endpoint, and its fixed HTTPS redirect address |
| Claude Code, Kiro | public (a program on the user's machine, PKCE) | nothing cryptographic. The redirect must be the registered loopback address (the port is not compared, RFC 8252 section 7.3), and the program must name itself as an allowed MCP client |

For the public clients, `mcpClients` lists the allowed `clientInfo.name` values and `userAgents`
the allowed `User-Agent` patterns. A request that names its MCP client (`initialize`, or `_meta`
of every request in the stateless protocol) must name an allowed one; a request that names none
is served only for a grant whose client named itself before. The REST endpoints follow the same
rule, so they are not a way around it. A refusal is `403 client_not_allowed` and is logged as
`client_refused`.

This keeps other MCP clients and scripts out. It does not stop a program written to imitate an
allowed client: a public client's ID, name and User-Agent are all things the program says about
itself. Only a confidential client (Quick) is identified for certain.

Measured: Claude Code 2.1.334 sends `User-Agent: claude-code/2.1.334 (sdk-cli)` and
`clientInfo.name` `claude-code`; Kiro CLI 3.8.1 sends no User-Agent and `clientInfo.name`
`Q DEV CLI`; Amazon Quick (2026-12-02) sends `User-Agent: Java-http-client/25.0.4.1` and
`clientInfo.name` `Amazon Quick Suite MCP Client`, so its client has
`mcpClients: ["Amazon Quick*"]` and no `userAgents`. Every handshake is logged as `mcp_client`
with the name and User-Agent, which is where to look when a client is refused. Kiro's
redirect path is not confirmed with a live sign-in (a refused address is logged with
`authorize_failed`).

```bash
claude mcp add --transport http --client-id claude-code --callback-port 53998 oa <address>/mcp
kiro-cli mcp add --name oa --url <address>/mcp --oauth-mode browser --oauth-client-id kiro-cli
```

### Set up

1. **Application reverse proxy**, on each application host: forward `/_/mcp/` to the auth port
   and keep the `Host` header, which selects the product.

   ```nginx
   location ^~ /_/mcp/ {
       proxy_pass http://oa-mcp-connector.intra:8081;
       proxy_set_header Host $host;
       proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
   }
   ```

   On a Gateway API cluster this is an `HTTPRoute` for the host with `PathPrefix: /_/mcp/`. Add it
   only to a host that already has a route with a catch-all rule: a route with an exact host name
   takes the host away from a wildcard route, and every other path then answers 404.
   If the session cookie has a narrower path than `/` (Tomcat scopes `JSESSIONID` to the context
   path), mount the route below it and set `authUrl`, e.g. `https://w3.example.com/portal/_/mcp/auth`.
2. **Connector address.** Publish the main port, for example as `https://mcp-oa.nx.run`. For a
   customer prefix on CloudFront, add the proxy route (`docs/usage.md` "Customer proxy route") and
   the pattern in `server.trustedBases`. Do not publish the auth port there.
3. **Configuration.** `configs/config.browser.yaml` with `QUICK_CLIENT_SECRET_SHA256`,
   `STORE_ENCRYPTION_KEY`, optional `REDIS_URL`. Per product set `origin`, `redirect_uri` (the
   application's login entry that returns to `/_/mcp/auth`), `session.checkUrl`, and where needed
   `session.loginUrlPattern` and `session.identity`.
4. **Quick.** One connector per product, created once by a Quick administrator (ADMIN_PRO; other
   roles are refused) with **Share with all Quick users** switched on; each user then signs in
   once. The step-by-step guide, verified in a real Quick account, is
   [docs/quick-connector.md](docs/quick-connector.md) (Chinese). In short, as in [Create the connector in Quick](#create-the-connector-in-quick),
   with the address in place of `<PUBLIC_BASE_URL>`:
   `https://<cloudfront>/_/proxy/customer101/_/connector/nx/mcp`, `…/oauth/authorize`, `…/oauth/token`.

The pod needs to reach the application hosts by the same names the users use, because cookies are
bound to the host name. `chrome.extraArgs: ["--host-resolver-rules=MAP w3.example.com 10.0.0.5"]`
covers a pod without that DNS.

### Example: the verification deployment

The values of the deployment used to verify the browser mode (EKS `nxdev`, namespace
`oa-mcp-verify`, product `nx` for `https://agentx.nx.run`). Replace them with your own; the
shape stays the same.

| What | Value |
|---|---|
| Connector address through the CloudFront customer prefix (for Quick, Claude Code, Kiro) | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx` |
| Connector address, direct | `https://mcp-oa.nx.run/_/connector/nx` |
| Sign-in page (the user's browser, same origin as the application) | `https://agentx.nx.run/_/mcp/auth` |
| Application | `https://agentx.nx.run` |
| Fixed egress IPs of the proxy route | `44.245.183.134`, `52.10.34.97`, `52.13.14.73` (`scripts/proxy_route.py egress`) |
| Scopes | `oa.read`, `oa.write` |
| Tools | `oa_session`, `oa_signin`, `oa_open`, `oa_browser` |

A token is bound to the address it was issued under, so the three URLs of a client must use the
same address.

**Amazon Quick connector** (steps in [docs/quick-connector.md](docs/quick-connector.md); created
by an administrator of test account 131166810173 as `NX oa-mcp verify`, with **Share with all
Quick users** on). A second connector `Scaffold oa-mcp verify` uses the same client and secret
with `scaffold` in place of `nx` in the three URLs:

| Field | Value |
|---|---|
| MCP server endpoint | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp` |
| Authentication | User authentication |
| Client ID | `quick-oa-connector` |
| Public OAuth client | not checked |
| Client Secret | the secret whose SHA-256 is in `oauth.clients[].clientSecretSha256`. It is not in this repository; for the verification deployment it is in `/tmp/oa-verify/secret.txt` on the workspace machine |
| Token URL | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/oauth/token` |
| Authorization URL | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/oauth/authorize` |
| Redirect URL | `https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback` (the only region registered; another region needs its URL in `redirectUris`) |

A new secret: `openssl rand -hex 32 | tee quick-secret.txt | go run ./cmd/server hash-secret`,
put the printed hash into the configuration, restart, and enter the content of
`quick-secret.txt` in Quick.

**Claude Code** (public client, no secret; any free port):

```bash
claude mcp add --transport http --client-id claude-code --callback-port 53998 nx \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp
claude mcp add --transport http --client-id claude-code --callback-port 53999 scaffold \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/scaffold/mcp
# then /mcp -> nx (and scaffold) -> Authenticate
```

**Kiro CLI** (public client, no secret; its redirect path is not confirmed with a live sign-in):

```bash
kiro-cli mcp add --name nx --scope global --oauth-mode browser --oauth-client-id kiro-cli \
  --url https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp
```

**Server configuration** of that deployment:

```yaml
server:
  addr: ":8080"
  authAddr: ":8081"
  trustedBases: ["https://dga7hxx09ji7k.cloudfront.net/_/proxy/*"]
oauth:
  clients:
    - clientId: quick-oa-connector
      name: Amazon Quick
      clientSecretSha256: ["${QUICK_CLIENT_SECRET_SHA256}"]
      redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]
      mcpClients: ["Amazon Quick*"]
    - clientId: claude-code
      name: Claude Code
      public: true
      redirectUris: ["http://localhost/callback"]
      mcpClients: ["claude-code"]
      userAgents: ["claude-code/*"]
    - clientId: kiro-cli
      name: Kiro
      public: true
      redirectUris: ["http://localhost/callback", "http://127.0.0.1/callback"]
      mcpClients: ["Q DEV CLI", "Kiro*"]
store: {encryptionKey: "${STORE_ENCRYPTION_KEY}"}   # no redis: memory, one replica
chrome: {noSandbox: true, maxConcurrent: 2, opTimeout: 45s, stepTimeout: 10s}
products:
  - name: nx
    title: NX.RUN
    origin: https://agentx.nx.run
    redirect_uri: "https://agentx.nx.run/auth/oidc/login?redirect_uri=/_/mcp/auth"
    session:
      refreshInterval: 1m
      refreshMode: browser
      maxAge: -1
      checkUrl: /
      settle: 3s
      identity: {localStorage: app-credentials, field: sub}
  - name: scaffold
    title: Scaffold
    origin: https://scaffold.nx.run
    redirect_uri: "https://scaffold.nx.run/auth/oidc/login?redirect_uri=/_/mcp/auth"
    session:
      refreshInterval: 1m
      refreshMode: browser
      maxAge: -1
      checkUrl: /
      settle: 3s
      identity: {localStorage: credentials, field: sub}
```

**Routes** of that deployment:

| Public | Goes to |
|---|---|
| `https://agentx.nx.run/_/mcp/*` | `HTTPRoute` `oa-mcp-auth` → service `oa-mcp-connector:8081` |
| `https://scaffold.nx.run/_/mcp/*` | `HTTPRoute` `oa-mcp-auth-scaffold` → service `oa-mcp-connector:8081` |
| `https://mcp-oa.nx.run/*` | `HTTPRoute` `oa-mcp-api` → service `oa-mcp-connector:8080` |
| `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/*` | `scripts/proxy_route.py apply --customer customer101 --upstream https://mcp-oa.nx.run/` → `https://mcp-oa.nx.run/*` |

It is a temporary deployment: one pod with the binary copied in, the store in memory (a restart
drops every session and token), and log level debug.

### Limits to know

- **Signed-out detection is a rule, not a certainty.** By default a page counts as the login page
  when it ends on another host (the identity provider) or on the path of `redirect_uri`. An
  application that shows its login form in place, on the same URL, needs `session.loginUrlPattern`
  or `session.loggedInPattern`; until then the model sees the login page as content and should
  call `<prefix>_signin`.
- **Tokens kept in the page.** A single-page application usually holds an access token and a
  refresh token in localStorage. If its refresh token rotates, the copy in the pool and the copy
  in the user's own browser invalidate each other: whoever refreshes second is signed out. The
  keeper saves storage back after every refresh, which keeps the pool current, but cannot protect
  the user's browser. Check how the application rotates before production use.
- **Without `session.identity` the user is a fingerprint of the session**, so the same person
  authorizing twice is two users, and the re-authorization link cannot check that the same
  account came back. Set `identity`: a cookie, a pattern on the check page, or a field of a
  localStorage entry (`{localStorage: app-credentials, field: sub}` for agentx).
- **One tool call must finish in `chrome.opTimeout` (45 s).** The proxy route returns 504 after
  60 s without data (`docs/solution.md` 9.7).
- **Cookie scope is not visible at sign-in.** A `Cookie` header carries names and values only. The
  captured cookies are set for the application host and path `/`; set `session.cookieDomain` for a
  single sign-on cookie shared between hosts. The first `Set-Cookie` of the same name replaces the guess.
- **sessionStorage is per tab.** The sign-in page sees the sessionStorage of its own tab.
  localStorage is shared and captured in full.
- **Sessions bound to the client IP do not work**: the application sees the pod's address, not the
  user's. The user agent is carried over.
- **Cost.** Each Chrome takes about 300 MB and a few seconds. In browser refresh mode every
  session starts one per `refreshInterval`: 100 users at 1 minute are 100 starts a minute.
- **Metadata location.** MCP clients look for the metadata of an issuer with a path at the host
  root first (`/.well-known/oauth-authorization-server/<path>`, RFC 8414). The connector answers
  there for its direct address, and `scripts/proxy_route.py --customer` routes those locations
  for a customer prefix. Where the root of the public host belongs to something else that
  answers 200 with HTML, Claude Code fails instead of falling back to
  `<address>/.well-known/openid-configuration`, which the connector also serves. The Quick
  connector is given the authorization and token URLs explicitly; not yet checked against a live
  Quick account.
- **Holding user sessions is acting as the user.** Get the approval of the application owner and
  the security team, and keep the auth port off the internet except through the application host.

## Run

```bash
scripts/verify.sh                       # gofmt, vet, tests with -race, build
go run ./cmd/server -c configs/config.yaml            # OAuth mode
go run ./cmd/server -c configs/config.browser.yaml    # browser mode; needs chromium or google-chrome
docker build -t oa-mcp-connector .      # alpine, non-root, with chromium, CJK fonts and tini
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
(Enterprise; design doc 10.1). In the console as seen on 2026-12-02 the entry is **Customize** →
**Connectors** → **Create your own connectors** → **Model Context Protocol**; the name takes
letters, digits, spaces, `-`, `_` and `&` only. One connector serves the whole organization: share
it as Viewer with every group that is mapped to a Quick role, see `docs/quick-connector.md`.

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
- `internal/app` (browser mode): a fake JSP-style OA that rotates a ticket cookie on every page and
  rejects a stale one, so a cookie that is not synced fails the test. It covers the routes below
  `/_/connector/<product>/`, the same flow behind a proxy that removes `/_/proxy/<customer>`
  (address from the forwarded headers, tokens bound to it, untrusted headers ignored), sign-in
  through the OA's login entry, the re-authorization link (single use, another account refused),
  the client restriction (`mcpClients`, `userAgents`, REST), client names on the sign-in pages,
  the sign-in page (not signed in, wrong CSRF value, foreign
  Origin, another product's host, deny, a link opened in another browser), token isolation between
  products, the keeper (refresh, pause while a session is in use, sign-out), and with a real
  headless Chrome: page snapshot, form fill and submit, dialogs, configured tools, host and scheme
  limits, storage and cookie sync, REST. The Chrome tests are skipped when no Chrome is installed.
- `internal/session`: cookie scoping and merging, the HTTP refresher (redirects, GBK pages), the
  sealed pool and its lock, the keeper's spread of first refreshes.
- `internal/oa`: the gateway over real mTLS (generated CA). It checks headers, status mapping, the
  refusal without a client certificate, and the refusal of an unknown server CA.
- `internal/store`: the same contract on memory and Redis (miniredis), including atomic single use,
  key listing and the per-product namespaces.
- `internal/seal`, `internal/config`: tampering, wrong AAD, validation, and the shipped config.

Not documented by AWS, so handled leniently and to be confirmed with Quick (design doc 3.2):
whether Quick sends `resource` on refresh (an absent value means this server), and the default
scope when `scopes_supported` is missing (unknown scopes are dropped).
