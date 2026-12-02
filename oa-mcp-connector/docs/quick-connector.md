# 在 Amazon Quick 中接入 OA MCP 服务

本文说明怎样在 Amazon Quick 里创建一个 MCP 连接器（connector），接到 `oa-mcp-connector` 的浏览器模式上。接好之后，Quick 的 Chat、Agent、Flow 可以用登录员工本人的身份打开和操作 OA 页面。

读者是两类人：部署 `oa-mcp-connector` 的运维，和在 Quick 里创建连接器的管理员。最后一节是普通用户第一次使用时会看到什么。

> **验证状态**：本文的服务端行为（发现、授权、令牌、工具调用）已用 Claude Code 2.1.334 在线上走通，第 5 节的自检命令都是对线上服务实际执行过的。**还没有在真实的 Amazon Quick 账号里创建过这个连接器**；Quick 侧的步骤和字段来自 AWS 官方文档，逐条标了出处。没有官方依据的地方单独列在第 8 节。

## 1. 要准备什么

| 项 | 要求 | 依据 |
|---|---|---|
| Quick 订阅 | 创建连接器的人需要 Enterprise；被共享的 Professional 用户可以使用 | [integration-console-setup-process](https://docs.aws.amazon.com/quick/latest/userguide/integration-console-setup-process.html)："Configuring integrations requires an Enterprise subscription. ... Users with a Professional subscription can use integrations that have been shared with them." |
| MCP 服务 | 远程服务，Streamable HTTP。本服务符合 | [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)："MCP integration supports remote servers only. HTTP streaming is preferred over Server-Sent Events (SSE)." |
| 连接器地址 | Quick 能访问到的 HTTPS 地址，见第 2 节 | 同上："You can connect to MCP servers that are reachable over the public internet." |
| 授权页地址 | 员工的浏览器能访问 `https://<OA 域名>/_/mcp/auth`（OA 的反向代理把 `/_/mcp/` 转给连接器的认证端口） | 本项目 `README.md` 的 Set up |
| 一个客户端密钥 | 只给 Quick 用，服务端只保存它的 SHA-256 | 第 3 节 |

## 2. 确定连接器地址

下文用 `<地址>` 表示某个产品的连接器地址，它有两种形态：

| 访问方式 | `<地址>` |
|---|---|
| 经 CloudFront 客户前缀（固定出口 IP，推荐） | `https://<cloudfront 域名>/_/proxy/<customer_id>/_/connector/<product>` |
| 直连 | `https://<连接器域名>/_/connector/<product>` |

验证环境的值是 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx`。

两点要注意：

- **令牌绑定地址**。从哪个地址完成授权，令牌就只在那个地址有效；换前缀或改成直连都要重新授权。所以 Quick 里填的三个 URL 必须是同一个 `<地址>`。
- **经客户前缀访问时**，`server.trustedBases` 里要有对应的模式（例如 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/*`），并且用 `scripts/proxy_route.py apply --customer <customer_id> --upstream https://<连接器域名>/` 建好路由。见 `docs/usage.md` 的 "Customer proxy route"。

## 3. 服务端：登记 Quick 这个客户端

本服务不开放动态客户端注册，只有配置文件 `oauth.clients` 里登记的客户端能拿到令牌。Quick 在授权服务不支持动态注册时，由管理员手工填写凭据：

> "If the authorization server does not support DCR, then you must manually provide the client credentials." — [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)

**3.1 生成密钥和它的哈希**

```bash
openssl rand -hex 32 | tee quick-secret.txt | go run ./cmd/server hash-secret
```

`quick-secret.txt` 里是密钥原文，稍后填进 Quick；命令输出的是 SHA-256，写进配置（或放进环境变量 `QUICK_CLIENT_SECRET_SHA256`）。密钥原文不要进配置文件和代码仓库。

**3.2 配置**（`configs/config.browser.yaml` 已含这一段）

```yaml
oauth:
  clients:
    - clientId: quick-oa-connector
      name: Amazon Quick                 # 授权页上显示的名字
      clientSecretSha256: ["${QUICK_CLIENT_SECRET_SHA256}"]
      redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]
```

- `redirectUris` 是 Quick 的回调地址，按 Quick 所在区域填写，必须和 Quick 里的 Redirect URL **逐字符一致**。格式出自 AWS 文档："enter the AWS Quick callback URL: `https://{region}.quicksight.aws.amazon.com/sn/oauthcallback`"（[slack-integration](https://docs.aws.amazon.com/quick/latest/userguide/slack-integration.html)）。回调地址没登记时连接器创建会失败："Connector creation might fail if the AWS Quick callback URI is not allow-listed"（mcp-integration）。
- `clientSecretSha256` 是列表，轮换密钥时先把新哈希加进去，Quick 里换完再删旧的。
- Quick 这个客户端**不要**配 `mcpClients` / `userAgents`：Quick 发来的客户端名称没有实测过，配错会把它挡在外面。它是带密钥的机密客户端，密钥本身就是身份证明。

改完配置重启服务。

## 4. 在 Quick 里创建连接器

以下步骤和字段名来自 [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)（User authentication 的字段："Client ID ... Public OAuth client (Optional) ... Client Secret ... Token URL ... Authorization URL ... Redirect URL"）。

1. Quick 控制台 → **Connectors** → **Create for your team** → **Model Context Protocol (MCP)**。
2. 填写连接信息：

   | 字段 | 值 |
   |---|---|
   | Name | 例如 `OA 助手` |
   | Description | 例如"以你的身份查看和操作 OA 页面" |
   | MCP server endpoint | `<地址>/mcp` |
   | Connection type | **Public network** |
   | Auth server connection type | **Public network** |

3. **Next**，认证方式选 **User authentication**：

   | 字段 | 值 |
   |---|---|
   | Client ID | `quick-oa-connector` |
   | Public OAuth client | 不勾选 |
   | Client Secret | `quick-secret.txt` 里的原文 |
   | Token URL | `<地址>/oauth/token` |
   | Authorization URL | `<地址>/oauth/authorize` |
   | Redirect URL | `https://<region>.quicksight.aws.amazon.com/sn/oauthcallback`，与第 3 节一致 |

   Token URL 和 Authorization URL 建议手工填上，不依赖自动发现。

4. **Create and continue**。Quick 读取工具列表，逐个检查后启用。
5. 设置工具权限（第 6 节），然后把连接器共享给需要的用户或组。

验证环境的填法：

| 字段 | 值 |
|---|---|
| MCP server endpoint | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp` |
| Token URL | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/oauth/token` |
| Authorization URL | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/oauth/authorize` |

**Quick 会用到的协议行为，本服务的对应实现：**

| Quick 的行为（mcp-integration） | 本服务 |
|---|---|
| PKCE S256 加 RFC 8707 资源指示："using Proof Key for Code Exchange (PKCE) with the S256 challenge method and Resource Indicators (RFC 8707)" | 只接受 S256；令牌绑定 `<地址>/mcp` |
| 用 RFC 9728 发现授权服务：未带令牌访问 `/mcp` 得到 401，从 `WWW-Authenticate` 的 `resource_metadata` 取元数据 | 401 里给出完整的元数据 URL；`<地址>/.well-known/oauth-protected-resource/mcp` 返回授权服务地址 |
| 权限范围取自元数据，不取 401 里的 `scope`："AWS Quick does not extract the `scope` parameter from the server's initial 401 `WWW-Authenticate` challenge." | 元数据里有 `scopes_supported: ["oa.read","oa.write"]` |
| 不发自定义请求头："Custom HTTP headers are not supported in MCP operations." | 只用标准的 `Authorization: Bearer` |
| 工具的 `inputSchema` 要符合 JSON Schema Draft 7 及以上 | 工具的 schema 只用 Draft 7 的关键字，`required` 在根上 |
| 令牌存在 Quick 的令牌库里，用刷新令牌续期（[quick-action-auth](https://docs.aws.amazon.com/quick/latest/userguide/quick-action-auth.html)） | 访问令牌 1 小时，刷新令牌 30 天，每次使用后轮换 |

## 5. 创建前后的自检

把 `B` 换成你的 `<地址>`。下面的预期结果是对验证环境实际执行得到的。

```bash
B=https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx

# 1. 未带令牌：401，并指出元数据地址
curl -s -o /dev/null -D - -X POST -H 'content-type: application/json' -d '{}' $B/mcp | grep -i '^HTTP\|^www-auth'
#   HTTP/2 401
#   www-authenticate: Bearer realm="oa-mcp", resource_metadata="<B>/.well-known/oauth-protected-resource/mcp", scope="oa.read oa.write"

# 2. 资源元数据：resource 是 <B>/mcp，authorization_servers 是 <B>
curl -s $B/.well-known/oauth-protected-resource/mcp

# 3. 授权服务元数据：issuer 是 <B>，端点都在 <B>/oauth/ 下，没有 registration_endpoint
curl -s $B/.well-known/oauth-authorization-server

# 4. Quick 的客户端和回调地址已登记：302 到 OA 域名上的授权页
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' \
  "$B/oauth/authorize?response_type=code&client_id=quick-oa-connector&redirect_uri=https%3A%2F%2Fus-east-1.quicksight.aws.amazon.com%2Fsn%2Foauthcallback&state=s&code_challenge=SV7Xij1LpU0GIE0QqyGw_2h89vUrG91IuBYqLjX4Uuw&code_challenge_method=S256"
#   302 https://<OA 域名>/_/mcp/auth?txn=...
#   400 表示 client_id 或 redirect_uri 没有登记（看服务日志的 authorize_failed，里面有收到的 redirect_uri）

# 5. 密钥校验生效：错误的密钥得到 401 invalid_client
curl -s -w ' -> %{http_code}\n' -u quick-oa-connector:wrong -d grant_type=authorization_code -d code=x \
  -d redirect_uri=https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback -d code_verifier=x $B/oauth/token
```

第 2、3 步返回的地址如果不是 `<B>`（比如变成了连接器的内部域名），说明代理没有带上 `X-Forwarded-Host` / `X-Forwarded-Prefix`，或 `server.trustedBases` 里没有匹配的模式。

## 6. 工具和权限

每个产品的连接器提供这些工具，`<prefix>` 是 `products[].toolPrefix`，默认 `oa`：

| 工具 | 作用 | `readOnlyHint` | 建议的权限 |
|---|---|---|---|
| `<prefix>_session` | 登录状态是否有效 | 是 | 默认 |
| `<prefix>_signin` | 给出重新授权的链接 | 是 | 默认 |
| `<prefix>_open` | 打开一个页面，返回文字、链接、表单字段 | 是 | 默认 |
| `<prefix>_browser` | 在页面上点击、填写、提交 | 否 | **Always ask** |
| `<prefix>_<名称>` | 配置文件里定义的业务动作 | 按配置 | 写操作设 **Always ask** |

Quick 只把带 `readOnlyHint` 的工具当成读操作，其余默认每次询问："Quick treats a tool as a read task only when the server marks it as read-only with the `readOnlyHint` annotation."（[integrations-connectors](https://docs.aws.amazon.com/quick/latest/userguide/integrations-connectors.html)）。连接器的所有者可以对单个工具强制 **Always ask** 或 **Disabled**（同一页面）。`<prefix>_browser` 能提交表单，建议强制 **Always ask**。

服务端改了工具（新增配置的业务动作、改了前缀）之后，要在连接器页面手工 **Sync**："Custom connectors require the connector owner to trigger a sync manually."（mcp-integration）

## 7. 用户第一次使用

1. 用户在 Quick 的连接器页面点 **Sign in**，浏览器打开 `https://<OA 域名>/_/mcp/auth?...`。
2. 页面只问一句："允许 Amazon Quick 以你的身份使用 <OA 名称>？"
   - 已登录 OA：点 **允许**。
   - 未登录 OA：页面提示"去登录"，在新标签页登录后回到原页面，它会自动继续，再点 **允许**。
3. 浏览器回到 Quick，连接器显示已连接。之后在 Chat、Agent、Flow 里就能使用这些工具。

用户需要在能访问 OA 的网络里完成这一步（办公网或 VPN）。之后的工具调用由连接器在后台完成，不要求用户在线。

**OA 会话失效时**（OA 里退出登录、会话过期、在别处登录被挤下线）：工具返回一段说明和一条链接，Quick 会把链接给用户。用户打开链接、登录、点 **允许**，然后重复刚才的请求即可，**不需要**在 Quick 里重新 Sign in。链接 30 分钟内有效，只能用一次。

## 8. 限制和未确认的事项

**Quick 的限制（官方文档）**

- 每个 MCP 服务最多 100 个工具，多出的不注册（mcp-integration）。
- 一次操作固定 5 分钟超时，超时返回 HTTP 424；连接失败不重试（mcp-integration）。实际上本服务更紧：一次工具调用要在 `chrome.opTimeout`（45 秒）内完成，CloudFront 代理路由在 60 秒没有数据时返回 504。
- 不支持 step-up 授权（mcp-integration）。本服务不使用它。
- 经 VPC 连接的自定义 MCP 连接器不支持 Sync（mcp-integration）。本文走公网入口，不受影响。

**没有官方依据、需要在真实 Quick 账号上确认的**

- Quick 发来的 MCP `clientInfo.name` 和 `User-Agent` 是什么。因此没有对 Quick 做客户端名称限制。
- Quick 刷新令牌时是否带 `resource` 参数。本服务在不带时按当前地址处理。
- 元数据里没有 `scopes_supported` 时 Quick 申请哪些范围。本服务的元数据里有，不依赖默认值。
- 响应大小上限。文档里没有找到；`<prefix>_open` 返回的页面文字由 `browser.maxTextChars` 截断。
- 授权服务的地址带路径（`<地址>` 不在域名根上）时 Quick 的自动发现是否正常。第 4 节让管理员手工填 Token URL 和 Authorization URL，就是为了不依赖这一点。

**出问题时看哪里**

| 现象 | 看什么 |
|---|---|
| 创建连接器失败 | 第 5 节自检第 4 步；服务日志里的 `authorize_failed`（记录了收到的 `client_id` 和 `redirect_uri`） |
| Sign in 后回到 Quick 报错 | 服务日志里的 `invalid_client`（密钥不对）或 PKCE / `redirect_uri` 不一致 |
| 工具调用 401 | 令牌是在另一个地址下拿到的（改过前缀或域名），在 Quick 里重新 Sign in |
| 工具返回"session has ended"和一条链接 | 正常情况，见第 7 节 |
| 工具调用 403 `client_not_allowed` | 给 Quick 的客户端误配了 `mcpClients` / `userAgents`，删掉 |
