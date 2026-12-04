<div class="cover">
<img src="img/cover.jpg" alt="封面插图：左侧是企业内网的 OA 门户，右侧是云端 AI 助手，中间一座带 OAuth 钥匙和门禁的桥，桥心写着 MCP">
<div class="cover-text">
<div class="cover-tag">开发文档 · v1.0</div>
<h1 class="cover-title">Amazon Quick 通过 OAuth<br>接入内网 OA 的 MCP 连接器</h1>
<div class="cover-sub">MCP 在公网 · OA 留在内网 · 标准 OAuth 与 Cookie 桥两种授权</div>
<div class="cover-meta">基于 Amazon Quick MCP 连接器、MCP 授权规范 2025-11-25、nginx 与 AWS Lambda<br>2026 年 12 月</div>
</div>
</div>

<div class="toc" markdown="1">

## 目录

1. 方案摘要
2. 总体架构
3. Amazon Quick MCP 连接器的约束（调研结论）
4. 授权模式选择
5. 模式一：OA 支持标准 OAuth
6. 模式二：nginx + `/_/mcp/auth` Cookie 桥
7. MCP 授权服务开发（两种模式共用）
8. MCP Server 与工具开发
9. 网络与部署
10. 在 Amazon Quick 中创建与使用连接器
11. 安全设计
12. 审计与告警
13. 测试与验收
14. 实施路线图
15. 风险与待确认事项
16. 附录：参考资料

</div>

## 1. 方案摘要

**背景**：OA 系统部署在企业内网，不对公网开放。业务希望在 Amazon Quick（Chat、Flows、Agents）里用自然语言查待办、看流程、做审批，并且每个员工只能以**自己的 OA 身份**操作。Quick 的 MCP 连接器只能主动连接一个 HTTPS 端点，所以需要开发一个放在公网的 MCP 服务，由它经专用链路访问内网 OA。

本文回答三个问题：

1. Quick 的 MCP 连接器对授权和网络有哪些硬性要求？（第 3 章，均附官方出处）
2. OA 支持 OAuth、或者不支持 OAuth 时，用户身份分别怎样安全地传到 MCP 服务？（第 4–7 章）
3. MCP 服务在公网、OA 在内网时，网络、部署、安全和审计怎么做？（第 9–12 章）

**核心结论**：

| 设计决策 | 选择 | 理由 |
|---|---|---|
| 连接器类型 | **Quick 远程 MCP 连接器 · User authentication（3LO）** | 每个用户用自己的 OA 身份；Flows 和 Routines 以运行者身份执行，可以复用同一授权 |
| 授权服务器 | **MCP 服务自建 OAuth 2.1 授权服务（AS）** | Quick 需要 RFC 9728/8414 元数据、PKCE S256、RFC 8707 `resource`；传统 OA 很少同时满足。MCP 规范禁止把 OA 令牌透传给客户端 |
| OA 支持 OAuth（模式一） | **1B 授权代理**：MCP AS 向上做 OA 的 OAuth 客户端 | OA 令牌加密存服务端，Quick 只拿 MCP 自有令牌 |
| OA 不支持 OAuth（模式二） | **nginx 在 `oa.example.com` 下开 `/_/mcp/auth`，由桥接服务读 OA 会话 Cookie** | 同域路径，浏览器自动带上 OA Cookie；无需改 OA。优先 **2B 身份桥**（只确认身份），没有服务端 API 时才用 **2A 会话桥**（托管 Cookie） |
| 公网入口 | **CloudFront + WAF → Lambda Function URL（OAC）** | 只有 CloudFront 面向公网；POST 请求的 body 哈希由 Lambda@Edge 计算 |
| 云到内网 | **Site-to-Site VPN（或 Direct Connect）+ nginx mTLS 网关** | OA 不开公网端口；内网网关只放通 VPC 网段，并校验客户端证书 |
| 令牌 | **不透明令牌**，access 1 小时，refresh 30 天、每次轮换 | 服务端只存哈希；吊销即时生效 |
| 写操作 | 工具标注 `readOnlyHint`；审批类工具设为 **Always ask** | Quick 默认把非只读工具当写操作，执行前要用户确认 |

<div class="callout">
<b>一句话原理</b>：Quick 只认识一个标准的 OAuth 2.1 + MCP 服务端，而这个服务端由我们自己实现。它对 Quick 永远是同一个 MCP 端点、同一套元数据、同一个 Client ID；对内网 OA，它根据 OA 的能力选择“做 OA 的 OAuth 客户端”或者“借 OA 域名下的桥接页读取登录会话”。OA 凭证始终留在服务端或内网，Quick 和公网都看不到。
</div>

<div class="pagebreak"></div>

<section class="wide" markdown="1">

## 2. 总体架构

<figure>
<img src="img/01-overall.png" alt="总体架构图：左侧 Amazon Quick（Chat/Flows/Agents、令牌库、连接器配置）；中间 AWS 账号内 CloudFront+WAF、Lambda@Edge、Lambda Function URL、VPC 私有子网中的 oa-mcp 函数、VPC 端点、Route 53 Resolver 出站端点、VGW/TGW 与 Site-to-Site VPN，下方 DynamoDB、KMS、Secrets Manager、CloudWatch；右侧企业内网的员工浏览器、mcp-auth-bridge、nginx oa.example.com、防火墙、OA 系统和企业 DNS。蓝色虚线是授权时浏览器的跳转，橙色实线是工具调用链路">
<figcaption>图 1 总体架构：蓝色虚线 = 授权时浏览器跳转（①②）；橙色实线 = 工具调用（③ Quick → CloudFront → Lambda → ④ VPN → nginx → ⑤ OA）</figcaption>
</figure>

</section>

| 组件 | 位置 | 作用 |
|---|---|---|
| **Amazon Quick** | AWS 托管 | MCP 客户端。保存每个用户的 MCP 令牌（令牌库），自动刷新 |
| **CloudFront + WAF** | AWS，公网 | 唯一公网入口 `mcp.example.com`；限速、地域与 IP 规则 |
| **CloudFront Function + Lambda@Edge** | AWS 边缘 | viewer request 把 Bearer 令牌搬到 `x-mcp-authorization`；origin request 为 POST 计算 `x-amz-content-sha256`，满足 OAC 对 Lambda Function URL 的要求 |
| **oa-mcp 函数** | AWS，VPC 私有子网 | 一个 Lambda 同时承担：`/mcp`（MCP JSON-RPC）、`/oauth/*`（授权服务）、`/.well-known/*`（元数据） |
| **DynamoDB** | AWS | 授权事务、授权码、令牌哈希、OA 上游凭证（KMS 信封加密），全部带 TTL |
| **KMS / Secrets Manager** | AWS | 数据密钥；Quick 客户端密钥、OA 客户端密钥、mTLS 客户端证书、桥接服务公钥 |
| **Site-to-Site VPN / Direct Connect** | AWS ↔ 内网 | VPC 到内网的私有链路；Route 53 Resolver 出站端点把 `*.example.com` 转发给企业 DNS |
| **nginx（oa.example.com）** | 内网 | 原有 OA 反向代理；模式二新增 `/_/mcp/` 路由到桥接服务 |
| **nginx（oa-mcp-gw）** | 内网 | 给 MCP 服务用的入口：只监听内网地址、只放通 VPC 网段、要求 mTLS，按路径白名单转发到 OA API |
| **mcp-auth-bridge** | 内网 | 仅模式二：读 OA 会话、显示同意页、签发一次性断言；2A 时托管 Cookie |
| **OA 系统** | 内网 | 模式一提供 OAuth 授权服务；两种模式都提供业务 API |

**域名与端点一览**（示例值，按实际替换）：

| 端点 | 方法 | 说明 |
|---|---|---|
| `https://mcp.example.com/mcp` | POST（GET 返回 405） | MCP Streamable HTTP 端点，填入 Quick |
| `/.well-known/oauth-protected-resource/mcp`（及根路径同名文档） | GET | RFC 9728 受保护资源元数据（PRM） |
| `/.well-known/oauth-authorization-server` | GET | RFC 8414 授权服务器元数据 |
| `/oauth/authorize` | GET | Quick 打开的授权地址 |
| `/oauth/token` | POST | 授权码与 refresh 换令牌 |
| `/oauth/callback/oa` | GET | 模式一：OA OAuth 回调 |
| `/oauth/callback/oa-bridge` | POST | 模式二：桥接服务提交断言 |
| `https://oa.example.com/_/mcp/auth` | GET / POST | 模式二：桥接页（内网，浏览器访问） |
| `https://oa-mcp-gw.intra.example.com/_/mcp/api/*` | 任意 | 内网网关，仅 MCP 服务经 VPN + mTLS 调用 |

代码与配置建议的目录结构：

```text
oa-mcp/
├── src/oa_mcp/
│   ├── app.py            # Lambda 入口：按路径分发到 mcp / oauth / well-known
│   ├── oauth_as.py       # 授权服务：authorize / callback / token / 元数据
│   ├── upstream_oauth.py # 模式一：OA OAuth 客户端（PKCE₂、换码、刷新）
│   ├── upstream_bridge.py# 模式二：校验桥接断言
│   ├── store.py          # DynamoDB + KMS 信封加密
│   ├── mcp_server.py     # JSON-RPC：initialize / tools/list / tools/call
│   ├── tools.py          # OA 工具定义（inputSchema Draft 7、readOnlyHint）
│   └── oa_client.py      # 经 VPN + mTLS 调用 oa-mcp-gw
├── bridge/               # 模式二：mcp-auth-bridge（内网部署）
│   └── bridge.py
├── nginx/
│   ├── oa.example.com.conf
│   └── oa-mcp-gw.conf
└── infra/template.yaml   # SAM：Lambda、DynamoDB、KMS、CloudFront、OAC、Lambda@Edge
```

<div class="pagebreak"></div>

## 3. Amazon Quick MCP 连接器的约束（调研结论）

以下约束全部来自 AWS 官方文档（2026-12-01 查阅），是后续设计的前提。出处见第 16 章。

### 3.1 连接与订阅

| 项目 | 官方说明 | 对本方案的影响 |
|---|---|---|
| 传输方式 | 只支持远程服务器；优先 Streamable HTTP，也支持 SSE；不支持 stdio | MCP 服务实现 Streamable HTTP（单一 `/mcp` 端点） |
| 订阅 | 创建 MCP 集成需要 Enterprise；Professional 用户可以使用共享给他们的集成 | 管理员（Enterprise）创建并共享连接器 |
| 网络 | 可连接公网 MCP 服务；也可经 **Quick VPC 连接** 访问私有 MCP 服务（VPC、对等/TGW、DX 或 VPN 后的本地服务） | 本方案按要求走公网；全私有方案见 9.5 |
| 两个独立 VPC 连接 | 资源服务器 VPC 连接（`VpcConnectionArn`）与授权服务器 VPC 连接（`AuthVpcConnectionArn`）互相独立；不设授权服务器 VPC 连接时，OAuth 端点必须能从公网访问 | 自建 AS 放在公网，就不需要 VPC 连接；方案 1A 可以用授权服务器 VPC 连接访问内网 OA |
| DNS | 使用 VPC 连接时，Quick 不用 VPC 默认解析器，必须填 Route 53 Resolver 入站端点 IP | 仅 9.5 的私有方案涉及 |

### 3.2 授权

| 项目 | 官方说明 | 对本方案的影响 |
|---|---|---|
| 认证方式 | User authentication（OAuth 3LO）、Service authentication（client credentials）、No authentication | 选 **User authentication** |
| 元数据发现 | 先发无令牌请求；若返回 401 且 `WWW-Authenticate` 带 `resource_metadata`，按该 URL 取 PRM；否则回退到服务器根路径的 well-known URI | `/mcp` 无令牌时必须返回 401 + `resource_metadata` |
| 客户端注册 | 授权服务支持 DCR 时自动注册；不支持时手工填 Client ID / Secret、Token URL、Authorization URL、Redirect URL。**不支持 Client ID Metadata Documents（CIMD）** | 推荐**不开放 DCR**，手工预注册一个 Quick 客户端（见 7.1） |
| 安全参数 | 使用 PKCE（S256）与 RFC 8707 Resource Indicators 把令牌绑定到具体 MCP 服务 | AS 必须校验 `code_verifier`，并把令牌绑定到 `resource` |
| scope | Quick **不读取** 401 里的 `scope`，而是从 PRM 获取；PRM 没写 `scopes_supported` 时会用默认 scope | PRM 必须写 `scopes_supported`，AS 对未知 scope 宽容处理 |
| 回调地址 | Quick 回调地址形如 `https://{region}.quicksight.aws.amazon.com/sn/oauthcallback`；第三方未加入白名单会导致连接器创建失败 | AS 对 `redirect_uri` 做**精确匹配**白名单 |
| 令牌保存 | Quick 把每个连接器的 OAuth 令牌存在账号内令牌库，并用 refresh token 续期 | AS 必须签发 refresh token |
| 不支持的能力 | 不支持 step-up 授权（`insufficient_scope` 只能整体重新授权） | 首次授权就申请工具需要的全部 scope |

### 3.3 运行时

| 项目 | 官方说明 | 对本方案的影响 |
|---|---|---|
| 超时 | 每次 MCP 操作固定 5 分钟，超时返回 HTTP 424 | 单次工具调用控制在 30 秒内；长任务拆分 |
| 自定义请求头 | 不支持，只发送标准系统头 | 不能靠 API Key 头认证，只能用 OAuth Bearer |
| 重试 | 连接失败立即失败，不重试 | 服务端自己做上游重试与熔断 |
| 工具数量 | 每个 MCP 连接最多 100 个工具，超出只注册前 100 个 | 控制在 20 个以内 |
| `inputSchema` | 发布时按 JSON Schema Draft 7 或更高版本校验；`required` 必须是根级数组 | 工具 schema 用 Draft 7 写法 |
| 工具同步 | 自定义连接器需要所有者手动 **Sync**；同步会重新授权；使用 VPC 连接的自定义连接器不支持同步 | 工具变更后在控制台点 Sync |
| 读写分类 | 只有标注 `readOnlyHint` 的 MCP 工具算读操作，其余都算写操作；写操作默认“每次询问” | 查询类工具都标 `readOnlyHint: true` |
| 运行身份 | Flow 以运行它的用户身份执行，使用该用户的权限 | 定时 Flow 也使用该用户的 OA 授权 |

<div class="callout warn">
<b>文档未说明、需要联调确认的行为</b>：① refresh token 失效（<code>invalid_grant</code>）后 Quick 的界面提示方式；② Quick 刷新令牌时是否再次携带 <code>resource</code>；③ PRM 缺少 <code>scopes_supported</code> 时的“默认 scope”具体取值；④ Quick 访问公网 MCP 时的出口 IP 段（未见公开列表，因此不要依赖源 IP 白名单）。本方案的实现对这几点都做了宽容处理（见 7.4）。
</div>

### 3.4 MCP 授权规范的关键要求（2025-11-25 版）

| 要求 | 规范原文要点 | 落实位置 |
|---|---|---|
| MCP 服务必须提供 PRM（RFC 9728），至少列出一个 `authorization_servers` | MUST | 7.2 |
| 授权服务必须提供 RFC 8414 或 OIDC Discovery 元数据，且声明 `code_challenge_methods_supported` | MUST；缺失时客户端必须拒绝继续 | 7.2 |
| 客户端在授权请求和令牌请求中都携带 `resource` | MUST | Quick 已实现 |
| MCP 服务只接受发给自己的令牌，**不得接受或转发其他令牌** | MUST NOT pass through | 7.4、8.4 |
| 代理型 MCP 服务使用静态客户端 ID 访问第三方授权服务时，对每个动态注册的客户端都要取得用户同意 | MUST（防混淆代理） | 7.1（不开放 DCR）、6.4（同意页） |
| 重定向 URI 精确匹配、使用 `state` | MUST / SHOULD | 7.3 |
| 公有客户端的 refresh token 必须轮换；access token 应短期 | MUST / SHOULD | 7.4 |
| Streamable HTTP 服务端必须校验 `Origin` 头，防 DNS 重绑定 | MUST | 8.3 |

<div class="pagebreak"></div>

<section class="wide" markdown="1">

## 4. 授权模式选择

<figure>
<img src="img/02-decision.png" alt="授权模式决策树：Q1 OA 是否提供 OAuth 授权码模式；是则 Q2 是否同时满足 PKCE、元数据和按 resource 签发 aud，全部满足走 1A 直连，否则走 1B 授权代理（推荐）；Q1 为否则 Q3 OA 是否有可指定用户的服务端 API，有则走 2B 身份桥（推荐），没有走 2A 会话桥（兜底）">
<figcaption>图 2 授权模式决策：四条路线对 Quick 完全一样，差别只在 MCP 授权服务向上游获取 OA 身份与凭证的方式</figcaption>
</figure>

</section>

| 路线 | 适用条件 | OA 改造 | 用户体验 | 主要风险 | 推荐度 |
|---|---|---|---|---|---|
| **1A 直连** | OA 授权服务支持 PKCE S256、RFC 8414/OIDC 元数据、按 `resource` 签发 `aud`，且 OA API 接受该令牌 | OA 已是标准 IdP（如 Keycloak） | 一次 OA 登录 | OA token 端点需要公网可达或配置授权服务器 VPC 连接；MCP 仍不能把该令牌透传给其他系统 | 条件满足时可用 |
| **1B 授权代理** | OA 支持 OAuth 授权码模式即可 | 注册一个 OAuth 客户端 | 一次 OA 登录 + 同意 | 上游 refresh 过期需要重新授权 | **推荐** |
| **2B 身份桥** | OA 不支持 OAuth，但有“服务账号 + 指定用户”的服务端 API | nginx 加一个路由 | 已登录 OA 时只需点“允许” | 服务账号权限大，必须在 OA 侧按用户鉴权 | **推荐** |
| **2A 会话桥** | OA 既无 OAuth 也无服务端 API，只能模拟浏览器 | nginx 加路由 | 同上，但会话过期要重新授权 | Cookie 过期、绑定 IP/UA、CSRF 令牌、OA 改版都会导致失败；需要安全部门批准 | 兜底 |

评估 OA 时请向厂商或运维确认以下清单：

1. OAuth：是否支持授权码模式、PKCE、refresh token；access/refresh 的有效期；token 端点认证方式（`client_secret_basic` / `client_secret_post`）；能否配置回调地址 `https://mcp.example.com/oauth/callback/oa`。
2. 会话：登录 Cookie 名称、`Domain`/`Path`/`SameSite`/`HttpOnly` 属性、空闲与绝对超时、是否绑定 IP 或 User-Agent。
3. 身份接口：有没有“返回当前登录用户”的接口（下文用 `/api/session/current` 代称），返回哪些字段（工号、邮箱、部门）。
4. 业务接口：待办、流程详情、审批、发起流程等接口的路径、参数、CSRF 机制；是否支持服务账号以指定用户身份调用（2B 的前提）。
5. 登录页：未登录时跳转的登录地址与回跳参数名（下文用 `returnUrl` 代称）。

<div class="pagebreak"></div>

<section class="wide" markdown="1">

## 5. 模式一：OA 支持标准 OAuth

<figure>
<img src="img/03-mode1-seq.png" alt="模式一时序图：参与方为员工浏览器、Amazon Quick、MCP 授权服务、MCP Server、OA 授权服务、OA API。阶段 1 发现：Quick 无令牌请求 /mcp 得到 401 和 resource_metadata，再取 PRM 与 AS 元数据。阶段 2 授权：浏览器访问 MCP 授权地址，MCP AS 保存事务后 302 到 OA 授权地址，用户登录同意后 OA 回调 MCP，MCP 经 VPN 用 PKCE 换取 OA 令牌并加密保存，再 302 回 Quick 回调，Quick 用 code_verifier 和 resource 换取 MCP 自有令牌。阶段 3 调用：Quick 带 MCP 令牌调用工具，MCP 取出用户 OA 令牌经 VPN 调 OA API">
<figcaption>图 3 模式一（1B 授权代理）时序：两段独立的 OAuth——Quick 对 MCP AS（PKCE₁），MCP AS 对 OA（PKCE₂）</figcaption>
</figure>

</section>

### 5.1 原理

MCP 授权服务同时扮演两个角色：对 Quick 它是**授权服务器**，对 OA 它是**OAuth 客户端**。两段 OAuth 各有自己的 `state`、PKCE 对和授权码，互不混用。OA 返回的令牌只保存在 DynamoDB（KMS 加密），Quick 拿到的是 MCP 自己签发的令牌。这样既满足 MCP 规范“不得透传令牌”的要求，也不要求 OA 支持 RFC 8707 或元数据发现。

用户的浏览器需要能同时访问 `mcp.example.com`（公网）和 `oa.example.com`（内网），因此**授权那一次要在办公网或 VPN 中完成**。授权之后的工具调用由 Quick 云端直接发起，不再需要浏览器，定时 Flow 在员工下班关机后也能运行。

### 5.2 OA 侧准备

1. 在 OA 的 OAuth 管理后台注册客户端 `quick-mcp`，类型为**机密客户端**，授权方式为**授权码**，开启 refresh token。
2. 回调地址填 `https://mcp.example.com/oauth/callback/oa`（精确匹配）。
3. 授权范围只勾选工具需要的最小集合，例如 `todo.read`、`flow.read`、`flow.approve`、`contact.read`。
4. 把 `client_id`、`client_secret` 写入 Secrets Manager：`oa-mcp/oa-oauth-client`。
5. 确认 OA 的 token 端点（例如 `https://oa.example.com/oauth/token`）可以从 AWS VPC 经 VPN 访问；建议在内网网关 `oa-mcp-gw` 上单独开放，不经过员工使用的 nginx。

### 5.3 授权流程（对应图 3）

| # | 方向 | 内容 | 校验 |
|---|---|---|---|
| ①–③ | Quick → MCP | 无令牌 `POST /mcp` 得 401；取 PRM 与 AS 元数据 | PRM 的 `resource` 必须等于 `https://mcp.example.com/mcp` |
| ④–⑤ | 浏览器 → MCP AS | `GET /oauth/authorize`，带 `client_id`、`redirect_uri`、`state`、`code_challenge`、`resource` | `client_id` 存在；`redirect_uri` 精确匹配；`code_challenge_method=S256`；`resource` 是本服务 |
| ⑥ | MCP AS → 浏览器 | 保存事务 `txn`（10 分钟 TTL），生成 PKCE₂，302 到 OA 授权地址，`state=txn` | — |
| ⑦–⑨ | 浏览器 ↔ OA | 用户登录（或复用已有会话）并同意，OA 回调 `/oauth/callback/oa?code=c₂&state=txn` | `txn` 存在且未用过 |
| ⑩–⑪ | MCP AS → OA | 经 VPN 用 `c₂ + verifier₂` 换 OA 令牌；调用 OA 用户接口拿 `sub`（工号） | 上游返回 200；解析出唯一用户 |
| ⑫ | MCP AS → 浏览器 | 签发授权码 `c₁`（60 秒、一次性），302 到 Quick 回调 | `state` 原样带回 |
| ⑭–⑮ | Quick → MCP AS | `POST /oauth/token`：`c₁ + code_verifier + resource` | `SHA256(code_verifier)` 等于 `code_challenge`；`redirect_uri`、`client_id`、`resource` 与授权时一致 |

### 5.4 上游令牌的保存与刷新

- 表 `oa-mcp-auth` 的 `grant#<sub>` 条目（见 7.3）保存 `oa_access_token`、`oa_refresh_token`、`oa_expires_at`，用 KMS 数据密钥 AES-256-GCM 加密后写入，加密上下文为 `{"sub": <sub>, "purpose": "oa-upstream"}`。
- 工具调用时若 OA access 剩余有效期少于 60 秒，先刷新。OA 若轮换 refresh token，**并发刷新会让其中一个失败**，因此用 DynamoDB 条件更新（`version` 字段）做每用户互斥：抢到锁的请求刷新，其他请求等待 200 毫秒后重读。
- OA 返回 `invalid_grant` 时：删除该用户的上游凭证，并吊销该用户所有 MCP refresh token；当前调用返回工具错误“OA 授权已失效，请在 Quick 连接器中重新登录”。

### 5.5 变体 1A：Quick 直连 OA 授权服务

如果 OA 的授权服务已经是标准 IdP，可以让 PRM 的 `authorization_servers` 直接指向 OA，由 Quick 与 OA 完成 OAuth。此时：

1. OA 必须发布 RFC 8414 或 OIDC Discovery 元数据，并包含 `code_challenge_methods_supported`。
2. OA 必须接受 `resource` 参数，并在令牌的 `aud` 中写入 `https://mcp.example.com/mcp`。参考：Entra ID v2.0 端点会拒绝同时带 `resource` 和 `scope` 的请求，AWS 文档建议改用 v1.0 端点并设置 `accessTokenAcceptedVersion=2`。
3. OA 的 token 端点只在内网时，在连接器上设置**授权服务器 VPC 连接**，并配置 Route 53 Resolver 入站端点让 Quick 能解析 OA 域名。浏览器访问的 authorize 端点可以是内网地址，因为它由员工浏览器打开。
4. MCP 服务校验令牌（JWKS 验签 + `aud` + `iss`）后，**仍不能把这个令牌转给 OA API**。需要 OA 支持 RFC 8693 令牌交换，或让 OA API 也接受同一 `aud`；否则请回到 1B。

<div class="pagebreak"></div>

<section class="wide" markdown="1">

## 6. 模式二：nginx + `/_/mcp/auth` Cookie 桥

<figure>
<img src="img/04-mode2-seq.png" alt="模式二时序图：参与方为员工浏览器、Amazon Quick、MCP 服务、nginx（oa.example.com 内网）、mcp-auth-bridge、OA 系统。阶段 1：浏览器访问 MCP 授权地址，被 302 到 oa.example.com/_/mcp/auth，浏览器自动带上 OA Cookie，nginx 转发到桥接服务，桥接服务用 Cookie 调 OA 当前用户接口；未登录则跳 OA 登录页；已登录则返回同意页，用户在同站页面 POST 允许，桥接服务签发 60 秒 ES256 断言，通过自动提交表单发回 MCP，MCP 验签后 302 回 Quick，Quick 换取 MCP 自有令牌。阶段 2：工具调用时 MCP 经 VPN 和 mTLS 访问 oa-mcp-gw，nginx 用 auth_request 向桥接服务解析凭证，再把 Cookie 或服务账号凭证注入后转发到 OA API">
<figcaption>图 4 模式二时序：桥接页挂在 OA 自己的域名下，所以能读到 OA 的会话 Cookie；Cookie 不离开内网</figcaption>
</figure>

</section>

### 6.1 原理与前提

OA 不支持 OAuth 时，“用户是谁”只体现在浏览器里的 OA 登录 Cookie 上。浏览器只会把 Cookie 发给设置它的域名，所以桥接页必须挂在 **`oa.example.com` 自己的路径**下。做法是在现有 nginx 中增加 `location ^~ /_/mcp/`，转发到新开发的 `mcp-auth-bridge`。OA 本身不用改代码。

桥接服务只做三件事：

1. **确认身份**：把浏览器带来的 Cookie 原样转给 OA 的“当前用户”接口。返回 200 即为已登录，拿到工号、姓名、邮箱。
2. **取得同意**：显示同意页（谁、给 Amazon Quick、能做什么），用户点“允许”。
3. **签发断言**：生成一次性断言（JWS，ES256，60 秒），通过浏览器表单提交给 MCP 授权服务。2A 模式下同时把 Cookie 加密存入内网 Redis，断言里只带一个随机的 `grant_id`。

前提条件：

| 条件 | 说明 | 不满足时 |
|---|---|---|
| 桥接页与 OA 同域名 | 主机名相同，Cookie 的 `Path` 覆盖 `/_/mcp/`（通常为 `/`） | 若 Cookie 设置了更窄的 `Path`，把桥接路径放到该路径下，例如 `/portal/_/mcp/` |
| 有“当前用户”接口 | 能用 Cookie 判断登录态并返回唯一用户标识 | 退而解析 OA 首页中的用户信息（脆弱，不推荐） |
| 浏览器能访问 OA | 授权时员工在办公网或 VPN 中 | 提示“请连接 VPN 后重试” |
| nginx 有 `auth_request` 模块 | 内网网关用它向桥接服务查凭证 | 该模块默认不编译，需要 `--with-http_auth_request_module`；用 `nginx -V` 确认 |

### 6.2 SameSite 与“同意页”的必要性

从 `mcp.example.com` 302 跳到 `oa.example.com/_/mcp/auth`，是一次**跨站的顶层 GET 导航**。按 MDN 对 `Set-Cookie` 的说明：

- `SameSite=Lax`（多数浏览器的默认值）的 Cookie 在跨站顶层导航且方法安全（GET）时**会发送**；
- `SameSite=Strict` 的 Cookie 只在同站请求中发送，**这次跳转不会带上**；
- `SameSite=None; Secure` 总会发送。

因此桥接服务在第一次 GET 时不要急于下结论：如果没读到会话 Cookie，先返回一个同站的同意页（或中间页）。用户在这个页面上点击“允许”，浏览器发出的 `POST /_/mcp/auth/approve` 是**同站请求**，`Strict` Cookie 也会带上。同意页同时满足 MCP 规范对代理型服务“必须取得用户同意”的要求，并用 CSRF 令牌防止第三方页面替用户提交。

### 6.3 nginx 配置

**员工访问的 OA 站点**（只增加 `/_/mcp/` 三段 location，其余不变）：

```nginx
upstream oa_backend   { server 10.10.1.21:8080; keepalive 32; }
upstream mcp_bridge   { server 127.0.0.1:9180;  keepalive 16; }

server {
    listen 443 ssl;
    server_name oa.example.com;
    ssl_certificate     /etc/nginx/tls/oa.example.com.crt;
    ssl_certificate_key /etc/nginx/tls/oa.example.com.key;

    # 桥接页：浏览器访问，Cookie 原样转发（nginx 默认转发全部请求头）
    location ^~ /_/mcp/ {
        proxy_pass http://mcp_bridge;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host              $host;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        add_header Cache-Control "no-store" always;
        add_header X-Frame-Options "DENY" always;
    }
    # 凭证解析和 API 转发只给内网网关用，员工入口一律 404
    location ^~ /_/mcp/api/     { return 404; }
    location =  /_/mcp/resolve  { return 404; }

    location / {
        proxy_pass http://oa_backend;
        proxy_set_header Host $host;
    }
}
```

nginx 按“最长前缀”选择 location，所以 `/_/mcp/api/` 会命中第二段，`= /_/mcp/resolve` 精确匹配优先级最高。

**给 MCP 服务用的内网网关**（单独的 server，只监听内网地址）：

```nginx
server {
    listen 10.10.0.15:8443 ssl;                 # 只绑定内网网卡
    server_name oa-mcp-gw.intra.example.com;
    ssl_certificate        /etc/nginx/tls/oa-mcp-gw.crt;
    ssl_certificate_key    /etc/nginx/tls/oa-mcp-gw.key;
    ssl_client_certificate /etc/nginx/tls/mcp-client-ca.pem;
    ssl_verify_client on;                       # mTLS：只认 MCP 服务的客户端证书

    allow 10.20.0.0/16;                         # AWS VPC 网段
    deny  all;

    # 路径白名单：只开放工具用到的 OA 接口
    location ~ ^/_/mcp/api/(api/todo|api/flow|api/contact)/ {
        auth_request /_/mcp/resolve;
        auth_request_set $oa_cookie $upstream_http_x_oa_cookie;
        auth_request_set $oa_auth   $upstream_http_x_oa_authorization;
        auth_request_set $oa_user   $upstream_http_x_oa_user;

        proxy_set_header Cookie        $oa_cookie;   # 2A：注入用户会话
        proxy_set_header Authorization $oa_auth;     # 2B：注入服务账号凭证
        proxy_set_header X-OA-User     $oa_user;     # 2B：指定用户
        proxy_set_header X-MCP-Grant   "";           # 不把内部头传给 OA
        proxy_set_header X-MCP-User    "";
        rewrite ^/_/mcp/api/(.*)$ /$1 break;
        proxy_pass http://oa_backend;
    }

    location = /_/mcp/resolve {
        internal;
        proxy_pass http://mcp_bridge/_/mcp/resolve;
        proxy_pass_request_body off;
        proxy_set_header Content-Length "";
        proxy_set_header X-MCP-Grant    $http_x_mcp_grant;
        proxy_set_header X-MCP-User     $http_x_mcp_user;
        proxy_set_header X-Original-URI $request_uri;
        proxy_set_header X-Original-Method $request_method;
    }

    location / { return 404; }
}
```

`auth_request` 子请求返回 2xx 才放行，返回 401/403 时直接拒绝；`auth_request_set` 可以读取子请求响应头（`$upstream_http_*`）。模式一（OA 支持 OAuth）同样可以使用这个网关，只是 MCP 服务直接带 `Authorization: Bearer <OA 令牌>`，不需要 `auth_request`。

### 6.4 桥接服务（mcp-auth-bridge）

部署在 nginx 同机或内网容器中，只监听 `127.0.0.1:9180`。示例使用 FastAPI，签名库为 PyJWT。

```python
"""mcp-auth-bridge: 读取 OA 会话、取得同意、签发一次性断言；2A 时托管 OA Cookie。"""
import hashlib
import hmac
import html
import os
import secrets
import time

import httpx
import jwt
import redis
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, Form, Header, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

OA_BASE = os.environ["OA_BASE"]                      # http://10.10.1.21:8080
OA_LOGIN = os.environ["OA_LOGIN_URL"]                # https://oa.example.com/login
SESSION_COOKIES = os.environ["OA_SESSION_COOKIES"].split(",")   # 例如 JSESSIONID,OA_TOKEN
AS_CALLBACK = os.environ["AS_CALLBACK"]              # https://mcp.example.com/oauth/callback/oa-bridge
AS_ISSUER = os.environ["AS_ISSUER"]                  # https://mcp.example.com
TXN_KEY = bytes.fromhex(os.environ["TXN_HMAC_KEY"])  # 与 MCP AS 共享，只用于校验 txn 未被篡改
SIGN_KEY = open(os.environ["SIGN_KEY_PEM"]).read()   # ES256 私钥，只在内网
MODE = os.environ.get("BRIDGE_MODE", "2B")           # 2B 身份桥 | 2A 会话桥
AES = AESGCM(bytes.fromhex(os.environ["COOKIE_AES_KEY"]))
rds = redis.Redis.from_url(os.environ["REDIS_URL"])
app = FastAPI()


def _txn_ok(txn: str, sig: str) -> bool:
    good = hmac.new(TXN_KEY, txn.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(good, sig)


def _session(request: Request) -> dict:
    return {k: v for k, v in request.cookies.items() if k in SESSION_COOKIES}


async def _whoami(cookies: dict) -> dict | None:
    if not cookies:
        return None
    async with httpx.AsyncClient(timeout=5) as c:
        r = await c.get(f"{OA_BASE}/api/session/current", cookies=cookies)
    return r.json() if r.status_code == 200 else None


@app.get("/_/mcp/auth")
async def auth(request: Request, txn: str, sig: str):
    if not _txn_ok(txn, sig):
        return Response("invalid request", status_code=400)
    user = await _whoami(_session(request))
    if user is None and request.query_params.get("hop") == "1":
        back = f"/_/mcp/auth?txn={txn}&sig={sig}"
        return RedirectResponse(f"{OA_LOGIN}?returnUrl={back}", status_code=302)
    csrf = secrets.token_urlsafe(24)
    rds.setex(f"csrf:{txn}", 600, csrf)
    who = html.escape(user["name"]) if user else "（确认后读取当前登录用户）"
    page = f"""<!doctype html><meta charset="utf-8"><title>授权 Amazon Quick</title>
<h2>Amazon Quick 请求以你的身份访问 OA</h2>
<p>用户：{who}</p><p>权限：查看待办与流程、提交审批意见</p>
<p>授权后回到：mcp.example.com</p>
<form method="post" action="/_/mcp/auth/approve">
<input type="hidden" name="txn" value="{html.escape(txn)}"><input type="hidden" name="sig" value="{html.escape(sig)}">
<input type="hidden" name="csrf" value="{csrf}"><button>允许</button></form>"""
    return HTMLResponse(page, headers={"Cache-Control": "no-store"})


@app.post("/_/mcp/auth/approve")
async def approve(request: Request, txn: str = Form(), sig: str = Form(), csrf: str = Form()):
    saved = rds.getdel(f"csrf:{txn}")
    if not _txn_ok(txn, sig) or saved is None or not hmac.compare_digest(saved.decode(), csrf):
        return Response("invalid request", status_code=400)
    cookies = _session(request)                      # 同站 POST：Strict Cookie 也在
    user = await _whoami(cookies)
    if user is None:
        return RedirectResponse(f"/_/mcp/auth?txn={txn}&sig={sig}&hop=1", status_code=303)
    claims = {"iss": "oa-bridge", "aud": AS_ISSUER, "sub": user["employeeId"], "email": user.get("email"),
              "name": user.get("name"), "txn": txn, "jti": secrets.token_urlsafe(16),
              "iat": int(time.time()), "exp": int(time.time()) + 60}
    if MODE == "2A":
        grant_id = secrets.token_urlsafe(32)
        nonce = os.urandom(12)
        blob = "; ".join(f"{k}={v}" for k, v in cookies.items()).encode()
        rds.setex(f"grant:{grant_id}", 8 * 3600, nonce + AES.encrypt(nonce, blob, grant_id.encode()))
        rds.setex(f"grant-user:{grant_id}", 8 * 3600, user["employeeId"])
        claims["grant_id"] = grant_id
    assertion = jwt.encode(claims, SIGN_KEY, algorithm="ES256", headers={"kid": "bridge-2026-12"})
    form = f"""<!doctype html><meta charset="utf-8"><body onload="document.forms[0].submit()">
<form method="post" action="{AS_CALLBACK}"><input type="hidden" name="assertion" value="{assertion}">
<noscript><button>继续</button></noscript></form>"""
    return HTMLResponse(form, headers={"Cache-Control": "no-store"})


@app.get("/_/mcp/resolve")
async def resolve(x_mcp_user: str = Header(), x_mcp_grant: str = Header(default="")):
    """nginx auth_request 子请求：返回要注入的上游凭证。只能经 oa-mcp-gw 的 internal location 访问。"""
    if MODE == "2B":
        return Response(status_code=204, headers={"X-OA-Authorization": os.environ["OA_SERVICE_AUTH"],
                                                  "X-OA-User": x_mcp_user})
    owner = rds.get(f"grant-user:{x_mcp_grant}")
    raw = rds.get(f"grant:{x_mcp_grant}")
    if raw is None or owner is None or owner.decode() != x_mcp_user:
        return Response(status_code=401)
    cookie = AES.decrypt(raw[:12], raw[12:], x_mcp_grant.encode()).decode()
    return Response(status_code=204, headers={"X-OA-Cookie": cookie, "X-OA-User": x_mcp_user})
```

要点：

- **HttpOnly 不影响**：HttpOnly 只阻止页面脚本读取，服务端照样能从请求头读到 Cookie。
- **只取会话 Cookie**：通过 `OA_SESSION_COOKIES` 白名单，只保存 OA 会话需要的几个 Cookie，避免把同域其他系统的 Cookie 带走。
- **断言放在 POST 表单而不是 URL**：避免出现在浏览器历史、代理日志和 Referer 中。MCP 端经 CloudFront 收到 POST 时，body 哈希由 Lambda@Edge 计算（9.1）。
- **断言只有 60 秒、一次性**：MCP AS 记录 `jti`，重复提交直接拒绝；`txn` 必须对应一条未完成的授权事务。
- 2A 下 Cookie **不出内网**：MCP 服务只拿到 `grant_id`；`resolve` 同时校验 `grant_id` 属于请求中的用户，防止串号。

### 6.5 2A 会话桥的额外问题

| 问题 | 表现 | 处理 |
|---|---|---|
| 会话超时 | OA 空闲超时（如 30 分钟）或绝对超时（如 8 小时）后接口返回 401 或跳登录页 | `resolve` 之后若 OA 返回 401/302，MCP 删除该授权并返回“请重新授权”；经 OA 安全负责人同意后，可由桥接服务每 10 分钟调用一次“当前用户”接口保活，但不得超过绝对超时 |
| 会话绑定 IP / UA | OA 发现来源 IP 变成 nginx，判定会话被盗 | 先在测试环境验证；绑定 IP 的 OA 不能用 2A |
| CSRF 令牌 | OA 写接口要求页面里的 CSRF 令牌 | OA 适配层先 GET 表单页解析令牌再提交；OA 改版时需要回归测试 |
| 单点登录互踢 | 部分 OA 同一账号只允许一个会话 | 桥接服务托管的会话会被用户下次登录踢掉，需要接受或改用 2B |
| 合规 | 托管用户会话相当于“代用户登录” | 上线前取得安全部门书面批准；在同意页写清楚 |

<div class="pagebreak"></div>

## 7. MCP 授权服务开发（两种模式共用）

### 7.1 客户端注册

不开放 DCR，由管理员预注册一个 Quick 客户端，保存在 Secrets Manager `oa-mcp/quick-client`：

```json
{
  "client_id": "quick-oa-connector",
  "client_secret_sha256": "<客户端密钥的 SHA-256 十六进制>",
  "redirect_uris": ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"],
  "token_endpoint_auth_methods": ["client_secret_basic", "client_secret_post"],
  "scopes": ["oa.read", "oa.write"]
}
```

理由：MCP 规范要求代理型服务对每个动态注册的客户端都单独取得用户同意；不开放 DCR 可以消除“任意客户端自行注册后诱导用户授权”的风险。Quick 不支持 CIMD，因此手工注册是唯一可控的方式。Quick 所在区域不是 `us-east-1` 时，把回调地址中的区域换掉。

### 7.2 元数据文档

`GET /.well-known/oauth-protected-resource/mcp`（同时在根路径 `/.well-known/oauth-protected-resource` 返回相同内容）：

```json
{
  "resource": "https://mcp.example.com/mcp",
  "authorization_servers": ["https://mcp.example.com"],
  "scopes_supported": ["oa.read", "oa.write"],
  "bearer_methods_supported": ["header"],
  "resource_name": "OA 助手"
}
```

`GET /.well-known/oauth-authorization-server`：

```json
{
  "issuer": "https://mcp.example.com",
  "authorization_endpoint": "https://mcp.example.com/oauth/authorize",
  "token_endpoint": "https://mcp.example.com/oauth/token",
  "revocation_endpoint": "https://mcp.example.com/oauth/revoke",
  "response_types_supported": ["code"],
  "grant_types_supported": ["authorization_code", "refresh_token"],
  "code_challenge_methods_supported": ["S256"],
  "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
  "scopes_supported": ["oa.read", "oa.write"]
}
```

无令牌或令牌无效时，`/mcp` 返回：

```text
HTTP/1.1 401 Unauthorized
WWW-Authenticate: Bearer realm="oa-mcp", resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource/mcp", scope="oa.read oa.write"
```

### 7.3 DynamoDB 数据模型

一张表 `oa-mcp-auth`，分区键 `pk`，所有条目带 `ttl`：

| 条目 | `pk` | 主要属性 | TTL |
|---|---|---|---|
| 授权事务 | `txn#<随机>` | `client_id`、`redirect_uri`、`state`、`code_challenge`、`resource`、`scope`、`verifier2`（模式一） | 10 分钟 |
| 授权码 | `code#<SHA256(c₁)>` | `sub`、`client_id`、`redirect_uri`、`code_challenge`、`resource`、`scope`、`used` | 60 秒 |
| access token | `at#<SHA256(token)>` | `sub`、`scope`、`resource`、`client_id`、`exp` | 1 小时 |
| refresh token | `rt#<SHA256(token)>` | `sub`、`family`、`scope`、`resource`、`rotated_at` | 30 天 |
| 上游凭证 | `grant#<sub>` | 模式一：加密的 OA 令牌；2A：`grant_id`；2B：仅 `sub` 与资料 | 与上游一致 |
| 断言防重放 | `jti#<jti>` | — | 2 分钟 |

### 7.4 授权服务代码（核心部分）

```python
"""oauth_as.py: Quick 面向的 OAuth 2.1 授权服务。上游身份由 upstream_oauth（模式一）或 upstream_bridge（模式二）提供。"""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse

import boto3
import jwt

BASE = os.environ["PUBLIC_BASE"]                       # https://mcp.example.com
RESOURCE = f"{BASE}/mcp"
MODE = os.environ["UPSTREAM_MODE"]                     # oauth | bridge
TABLE = boto3.resource("dynamodb").Table(os.environ["AUTH_TABLE"])
CLIENT = json.loads(boto3.client("secretsmanager").get_secret_value(
    SecretId=os.environ["QUICK_CLIENT_SECRET_ID"])["SecretString"])
BRIDGE_PUB = os.environ.get("BRIDGE_PUBLIC_KEY_PEM", "")
TXN_KEY = bytes.fromhex(os.environ.get("TXN_HMAC_KEY", "00"))
OA_AUTHORIZE = os.environ.get("OA_AUTHORIZE_URL", "")  # https://oa.example.com/oauth/authorize
OA_CLIENT_ID = os.environ.get("OA_CLIENT_ID", "")
ACCESS_TTL, REFRESH_TTL = 3600, 30 * 86400


def _h(v: str) -> str:
    return hashlib.sha256(v.encode()).hexdigest()


def _redirect(url: str) -> dict:
    return {"statusCode": 302, "headers": {"Location": url, "Cache-Control": "no-store"}}


def _json(status: int, body: dict) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"},
            "body": json.dumps(body)}


def _same_resource(value: str | None) -> bool:
    # Quick 发送 RFC 8707 resource；兼容大小写与末尾斜杠。缺省时按本服务处理（行为未文档化，宽容）
    return value is None or value.rstrip("/").lower() == RESOURCE.lower()


def authorize(q: dict) -> dict:
    if q.get("client_id") != CLIENT["client_id"] or q.get("redirect_uri") not in CLIENT["redirect_uris"]:
        return _json(400, {"error": "invalid_request"})      # 不跳转到未登记的地址
    if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
        return _redirect(f"{q['redirect_uri']}?error=invalid_request&state={q.get('state', '')}")
    if not _same_resource(q.get("resource")):
        return _redirect(f"{q['redirect_uri']}?error=invalid_target&state={q.get('state', '')}")
    txn = secrets.token_urlsafe(24)
    item = {"pk": f"txn#{txn}", "ttl": int(time.time()) + 600, "client_id": q["client_id"],
            "redirect_uri": q["redirect_uri"], "state": q.get("state", ""), "code_challenge": q["code_challenge"],
            "resource": RESOURCE, "scope": q.get("scope") or " ".join(CLIENT["scopes"])}
    if MODE == "oauth":                                     # 模式一：第二段 PKCE
        verifier2 = secrets.token_urlsafe(48)
        item["verifier2"] = verifier2
        challenge2 = base64.urlsafe_b64encode(hashlib.sha256(verifier2.encode()).digest()).rstrip(b"=").decode()
        TABLE.put_item(Item=item)
        up = {"response_type": "code", "client_id": OA_CLIENT_ID, "redirect_uri": f"{BASE}/oauth/callback/oa",
              "scope": os.environ["OA_SCOPES"], "state": txn, "code_challenge": challenge2,
              "code_challenge_method": "S256"}
        return _redirect(f"{OA_AUTHORIZE}?{urllib.parse.urlencode(up)}")
    TABLE.put_item(Item=item)                               # 模式二：跳到 OA 域名下的桥接页
    sig = hmac.new(TXN_KEY, txn.encode(), hashlib.sha256).hexdigest()
    return _redirect(f"https://oa.example.com/_/mcp/auth?txn={txn}&sig={sig}")


def _finish(txn_item: dict, sub: str) -> dict:
    """上游身份确认后：签发一次性授权码 c₁，跳回 Quick。"""
    TABLE.delete_item(Key={"pk": txn_item["pk"]})
    code = secrets.token_urlsafe(32)
    TABLE.put_item(Item={"pk": f"code#{_h(code)}", "ttl": int(time.time()) + 60, "sub": sub, "used": False,
                         **{k: txn_item[k] for k in ("client_id", "redirect_uri", "code_challenge", "resource",
                                                     "scope")}})
    qs = urllib.parse.urlencode({"code": code, "state": txn_item["state"]})
    return _redirect(f"{txn_item['redirect_uri']}?{qs}")


def callback_bridge(form: dict) -> dict:
    """模式二：校验桥接服务签发的断言。"""
    try:
        c = jwt.decode(form["assertion"], BRIDGE_PUB, algorithms=["ES256"], audience=BASE, issuer="oa-bridge",
                       options={"require": ["exp", "iat", "jti", "sub", "txn"]})
        TABLE.put_item(Item={"pk": f"jti#{c['jti']}", "ttl": int(time.time()) + 120},
                       ConditionExpression="attribute_not_exists(pk)")          # 一次性
    except Exception:
        return _json(400, {"error": "invalid_assertion"})
    txn_item = TABLE.get_item(Key={"pk": f"txn#{c['txn']}"}).get("Item")
    if not txn_item:
        return _json(400, {"error": "expired"})
    TABLE.put_item(Item={"pk": f"grant#{c['sub']}", "email": c.get("email"), "name": c.get("name"),
                         "grant_id": c.get("grant_id"), "updated": int(time.time())})
    return _finish(txn_item, c["sub"])


def _client_ok(headers: dict, form: dict) -> bool:
    auth = headers.get("x-mcp-authorization") or headers.get("authorization", "")   # 见 9.1
    if auth.lower().startswith("basic "):
        cid, _, sec = base64.b64decode(auth[6:]).decode().partition(":")
        cid, sec = urllib.parse.unquote(cid), urllib.parse.unquote(sec)
    else:
        cid, sec = form.get("client_id", ""), form.get("client_secret", "")
    return cid == CLIENT["client_id"] and hmac.compare_digest(_h(sec), CLIENT["client_secret_sha256"])


def _issue(sub: str, scope: str, family: str) -> dict:
    at, rt, now = secrets.token_urlsafe(32), secrets.token_urlsafe(48), int(time.time())
    TABLE.put_item(Item={"pk": f"at#{_h(at)}", "ttl": now + ACCESS_TTL, "sub": sub, "scope": scope,
                         "resource": RESOURCE, "client_id": CLIENT["client_id"]})
    TABLE.put_item(Item={"pk": f"rt#{_h(rt)}", "ttl": now + REFRESH_TTL, "sub": sub, "scope": scope,
                         "family": family, "rotated": False})
    return {"access_token": at, "token_type": "Bearer", "expires_in": ACCESS_TTL, "refresh_token": rt,
            "scope": scope}


def token(headers: dict, form: dict) -> dict:
    if not _client_ok(headers, form):
        return _json(401, {"error": "invalid_client"})
    if not _same_resource(form.get("resource")):
        return _json(400, {"error": "invalid_target"})
    if form.get("grant_type") == "authorization_code":
        key = {"pk": f"code#{_h(form.get('code', ''))}"}
        try:
            item = TABLE.update_item(Key=key, UpdateExpression="SET used = :t", ConditionExpression="used = :f",
                                     ExpressionAttributeValues={":t": True, ":f": False},
                                     ReturnValues="ALL_NEW")["Attributes"]
        except Exception:
            return _json(400, {"error": "invalid_grant"})
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
        if (item["ttl"] < time.time() or item["redirect_uri"] != form.get("redirect_uri")
                or not hmac.compare_digest(challenge, item["code_challenge"])):
            return _json(400, {"error": "invalid_grant"})
        return _json(200, _issue(item["sub"], item["scope"], secrets.token_hex(8)))
    if form.get("grant_type") == "refresh_token":
        key = {"pk": f"rt#{_h(form.get('refresh_token', ''))}"}
        item = TABLE.get_item(Key=key).get("Item")
        if not item or item["ttl"] < time.time():
            return _json(400, {"error": "invalid_grant"})
        if item["rotated"] and time.time() - item.get("rotated_at", 0) > 60:
            return _json(400, {"error": "invalid_grant"})      # 旧 refresh 超过 60 秒宽限期再用：视为泄露
        TABLE.update_item(Key=key, UpdateExpression="SET rotated = :t, rotated_at = :n",
                          ExpressionAttributeValues={":t": True, ":n": int(time.time())})
        return _json(200, _issue(item["sub"], item["scope"], item["family"]))
    return _json(400, {"error": "unsupported_grant_type"})
```

说明：

- **refresh 轮换的 60 秒宽限期**：Quick 或网络重试可能重复提交同一个 refresh token，宽限期内允许，超过宽限期再用旧 token 视为泄露并拒绝。生产实现还应在此时吊销整个 `family`。
- 模式一的 `callback_oa`（用 `code + verifier2` 换 OA 令牌、调用 OA 用户接口、加密保存、调用 `_finish`）与 `callback_bridge` 结构相同，篇幅原因不再列出。可以参考本仓库已实现的飞书 OAuth 前端 `src/feishu_inbox_mcp/oauth.py`。
- `jwt` 是 PyJWT，验证 ES256 需要 `cryptography`；打包进 Lambda 层。

<div class="pagebreak"></div>

## 8. MCP Server 与工具开发

### 8.1 工具设计

| 工具 | 类型 | 说明 | 关键参数 |
|---|---|---|---|
| `oa_list_todos` | 只读 | 我的待办（待审批、待阅） | `status`、`page_size ≤ 50`、`cursor` |
| `oa_get_flow` | 只读 | 流程详情：表单字段、审批轨迹、附件列表 | `flow_id` |
| `oa_search_flows` | 只读 | 按关键字、发起人、时间搜索我能看到的流程 | `keyword`、`from`、`to` |
| `oa_search_contacts` | 只读 | 通讯录搜索 | `query` |
| `oa_approve` | 写 | 同意 / 驳回 / 转交 | `flow_id`、`action`、`comment` |
| `oa_create_leave` | 写 | 发起请假流程 | `type`、`start`、`end`、`reason` |

设计原则：

1. **工具少而完整**：一个工具完成一个业务动作，返回结构化结果和一句中文摘要，方便 Agent 直接复述。
2. **只读工具标注 `readOnlyHint: true`**。写工具不标注，Quick 默认“每次询问”；`oa_approve` 由连接器所有者设为 **Always ask**。
3. **参数用 Draft 7 写法**：`required` 写在根级数组；避免 `"required": true` 这种 Draft 3 写法，否则发布阶段报 `Creation failed`。
4. **分页与截断**：列表默认 20 条，返回 `next_cursor`；正文超过 4000 字时截断并说明。
5. **幂等**：写工具接受可选 `idempotency_key`，服务端 10 分钟内去重，防止 Agent 重复提交。

工具定义示例：

```json
{
  "name": "oa_approve",
  "description": "对当前用户待审批的 OA 流程执行同意、驳回或转交。执行前请向用户确认流程标题和审批意见。",
  "inputSchema": {
    "type": "object",
    "properties": {
      "flow_id": {"type": "string", "description": "流程 ID，来自 oa_list_todos 或 oa_get_flow"},
      "action": {"type": "string", "enum": ["approve", "reject", "transfer"], "description": "审批动作"},
      "comment": {"type": "string", "maxLength": 500, "description": "审批意见"},
      "transfer_to": {"type": "string", "description": "转交对象工号，action=transfer 时必填"},
      "idempotency_key": {"type": "string", "description": "可选，防重复提交"}
    },
    "required": ["flow_id", "action"]
  },
  "annotations": {"title": "审批 OA 流程", "readOnlyHint": false, "destructiveHint": false, "idempotentHint": true}
}
```

### 8.2 请求处理

Lambda 以**无状态 JSON 模式**实现 Streamable HTTP：每个 POST 是一个 JSON-RPC 消息，请求返回 `Content-Type: application/json`，通知返回 202，GET 返回 405（不提供服务端推送流）。

```python
"""mcp_server.py: Streamable HTTP（无状态 JSON 响应）+ 令牌校验 + 工具分发。"""
import hashlib
import json
import os
import time

import boto3

from . import oa_client, tools

BASE = os.environ["PUBLIC_BASE"]
TABLE = boto3.resource("dynamodb").Table(os.environ["AUTH_TABLE"])
PRM = f"{BASE}/.well-known/oauth-protected-resource/mcp"
ALLOWED_ORIGINS = {None}   # Quick 从服务端调用；实际是否带 Origin 未见文档，联调时按日志补充


def _resp(status, body=None, headers=None):
    h = {"Content-Type": "application/json", **(headers or {})}
    return {"statusCode": status, "headers": h, "body": json.dumps(body, ensure_ascii=False) if body else ""}


def _unauthorized():
    return _resp(401, {"error": "invalid_token"},
                 {"WWW-Authenticate": f'Bearer realm="oa-mcp", resource_metadata="{PRM}", scope="oa.read oa.write"'})


def _principal(auth_header: str) -> dict | None:
    if not auth_header.lower().startswith("bearer "):
        return None
    digest = hashlib.sha256(auth_header[7:].strip().encode()).hexdigest()
    item = TABLE.get_item(Key={"pk": f"at#{digest}"}).get("Item")
    if not item or item["ttl"] < time.time() or item["resource"] != f"{BASE}/mcp":
        return None
    grant = TABLE.get_item(Key={"pk": f"grant#{item['sub']}"}).get("Item") or {}
    return {"sub": item["sub"], "scope": item["scope"].split(), "grant": grant}


def handle(event):
    h = {k.lower(): v for k, v in event.get("headers", {}).items()}
    if h.get("origin") not in ALLOWED_ORIGINS:
        return _resp(403, {"error": "origin not allowed"})
    if event["requestContext"]["http"]["method"] != "POST":
        return _resp(405, {"error": "method not allowed"}, {"Allow": "POST"})
    who = _principal(h.get("x-mcp-authorization") or h.get("authorization", ""))   # 见 9.1
    if who is None:
        return _unauthorized()
    msg = json.loads(event.get("body") or "{}")
    rid, method = msg.get("id"), msg.get("method")
    if rid is None:                                            # 通知
        return {"statusCode": 202, "body": ""}
    if method == "initialize":
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {"listChanged": False}},
                  "serverInfo": {"name": "oa-mcp", "version": "1.0.0"}}
    elif method == "tools/list":
        result = {"tools": tools.visible_for(who["scope"])}
    elif method == "tools/call":
        name, args = msg["params"]["name"], msg["params"].get("arguments", {})
        started = time.time()
        try:
            data = tools.call(name, args, who, oa_client)
            result = {"content": [{"type": "text", "text": data["summary"]}], "structuredContent": data,
                      "isError": False}
        except oa_client.ReauthRequired:
            result = {"content": [{"type": "text", "text": "OA 授权已失效，请在 Quick 的连接器页面重新登录。"}],
                      "isError": True}
        except oa_client.OAError as e:
            result = {"content": [{"type": "text", "text": f"OA 返回错误：{e}"}], "isError": True}
        print(json.dumps({"event": "tool_call", "sub": who["sub"], "tool": name, "ok": not result["isError"],
                          "ms": int((time.time() - started) * 1000)}, ensure_ascii=False))
    elif method == "ping":
        result = {}
    else:
        return _resp(200, {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": "method not found"}})
    return _resp(200, {"jsonrpc": "2.0", "id": rid, "result": result})
```

`Origin` 校验：MCP 规范要求校验 `Origin`，存在且不合法时返回 403。Quick 从服务端发起请求，是否带 `Origin` 未见文档说明，所以上面只允许“不带 Origin”，联调时如发现 Quick 带了固定值再加入白名单。授权服务（`/oauth/token`）的 `Authorization: Basic` 同样经 `x-mcp-authorization` 传入，`_client_ok` 读取时按同样顺序取值。

### 8.3 OA 客户端（经 VPN + mTLS）

```python
"""oa_client.py: 所有 OA 调用都经内网网关 oa-mcp-gw，带 mTLS 客户端证书。"""
import json
import os
import ssl
import urllib.error
import urllib.request

GW = os.environ["OA_GATEWAY"]                       # https://oa-mcp-gw.intra.example.com:8443/_/mcp/api
CTX = ssl.create_default_context(cafile="/opt/certs/intra-ca.pem")
CTX.load_cert_chain("/tmp/mcp-client.crt", "/tmp/mcp-client.key")   # 冷启动时从 Secrets Manager 写入


class OAError(Exception):
    pass


class ReauthRequired(OAError):
    pass


def call(method: str, path: str, who: dict, body: dict | None = None, oa_token: str | None = None) -> dict:
    headers = {"Content-Type": "application/json", "X-MCP-User": who["sub"]}
    if who["grant"].get("grant_id"):
        headers["X-MCP-Grant"] = who["grant"]["grant_id"]          # 模式 2A
    if oa_token:
        headers["Authorization"] = f"Bearer {oa_token}"            # 模式一
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{GW}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, context=CTX, timeout=20) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        if e.code in (401, 302):
            raise ReauthRequired() from e
        raise OAError(f"HTTP {e.code}") from e
```

### 8.4 不允许的做法

| 做法 | 为什么不行 |
|---|---|
| 把 OA 令牌或 Cookie 当作 MCP access token 返回给 Quick | 违反 MCP 规范（禁止令牌透传）；OA 凭证进入 Quick 令牌库，失去控制 |
| 把 Cookie 放进 URL 参数传给 MCP | 会出现在日志、历史记录和 Referer 中 |
| `/oauth/authorize` 对未登记的 `redirect_uri` 也跳转 | 开放重定向，授权码可能被窃取 |
| 用一个“万能服务账号”直接调 OA 而不带用户身份 | 所有用户获得服务账号的权限，审计无法区分 |
| 在 nginx 员工入口暴露 `/_/mcp/resolve` | 任何内网用户都能用 `grant_id` 换出别人的 Cookie |

<div class="pagebreak"></div>

## 9. 网络与部署

### 9.1 公网入口（只有 CloudFront 面向公网）

| 配置 | 值 |
|---|---|
| CloudFront 备用域名 | `mcp.example.com`，ACM 证书（us-east-1） |
| 源 | Lambda Function URL，`AuthType: AWS_IAM`，通过 **OAC** 签名访问 |
| 行为 | `/mcp`、`/oauth/*`、`/.well-known/*` 全部转发；缓存策略 `CachingDisabled`；源请求策略转发 `x-mcp-authorization`、`content-type`、`accept`、`mcp-protocol-version` 与查询字符串 |
| CloudFront Function（viewer request） | 把客户端的 `Authorization`（Bearer 令牌）复制到 `x-mcp-authorization`，见下方代码 |
| Lambda@Edge（origin request，`IncludeBody: true`） | POST 请求计算 body 的 SHA-256，写入 `x-amz-content-sha256`（Lambda 不支持未签名负载，Quick 又不能加自定义头）。本仓库 `src/edge_body_hash/` 已实现 |
| WAF | AWS 托管规则（常见规则集、已知恶意输入）；`/oauth/*` 每 IP 每 5 分钟 300 次限速 |

**为什么要改名 Authorization 头**：OAC 的默认设置“Always sign origin requests”会用 SigV4 签名覆盖发往源的 `Authorization` 头，Bearer 令牌就丢了。OAC 的 “Do not override authorization header” 选项会原样转发客户端的 `Authorization`，但 Lambda 会把它当作 SigV4 签名校验，Bearer 令牌必然失败。所以保持“Always sign”，在 viewer request 阶段把令牌搬到自定义头，函数读取 `x-mcp-authorization`：

```javascript
// CloudFront Function (cloudfront-js-2.0), viewer request
function handler(event) {
    var h = event.request.headers;
    delete h['x-mcp-authorization'];              // 不信任客户端自带的同名头
    if (h.authorization) {
        h['x-mcp-authorization'] = { value: h.authorization.value };
    }
    return event.request;
}
```

<div class="callout warn">
<b>需要实测</b>：上述行为来自 CloudFront 开发者指南对 OAC 的说明；本仓库现有飞书 MCP 使用 <code>AuthType: NONE</code>，尚未在 OAC 后面跑过 Bearer 令牌。P1 阶段先部署一个空 MCP 验证 401 → 授权 → 调用全链路。
</div>

### 9.2 VPC 内的 Lambda

- 函数放在两个可用区的**私有子网**，子网不挂 IGW、不挂 NAT。
- VPC 端点：DynamoDB（Gateway）、KMS、Secrets Manager、CloudWatch Logs（Interface）。
- 安全组出站只放行：VPC 端点 443、内网网关 `10.10.0.15/32:8443`。
- Route 53 Resolver **出站端点** + 转发规则：`intra.example.com`、`example.com` 中的内网记录转发到企业 DNS（如 `10.10.0.53`）。

### 9.3 云到内网的链路

| 选项 | 适用 | 说明 |
|---|---|---|
| **AWS Site-to-Site VPN**（推荐起步） | 无专线 | 两条 IPsec 隧道接到企业防火墙，经虚拟私有网关或 Transit Gateway；按小时与流量计费 |
| AWS Direct Connect | 已有专线或对延迟敏感 | 私有 VIF 接 DX Gateway；可在其上叠加 VPN 加密 |
| 内网主动外连的反向隧道 | 不允许改防火墙入站规则 | 需要自建或采购第三方组件，不在本文范围 |

企业防火墙规则：源 = AWS VPC 网段 `10.20.0.0/16`，目的 = `oa-mcp-gw` `10.10.0.15:8443`，其余拒绝。OA 本身和员工 nginx 都不对 VPC 开放。

### 9.4 SAM 模板要点

```yaml
Resources:
  OaMcpFunction:
    Type: AWS::Serverless::Function
    Properties:
      Runtime: python3.13
      Architectures: [arm64]
      Handler: oa_mcp.app.handler
      Timeout: 30
      MemorySize: 512
      VpcConfig:
        SubnetIds: [!Ref PrivateSubnetA, !Ref PrivateSubnetB]
        SecurityGroupIds: [!Ref OaMcpSg]
      FunctionUrlConfig:
        AuthType: AWS_IAM
      Environment:
        Variables:
          PUBLIC_BASE: https://mcp.example.com
          UPSTREAM_MODE: bridge
          AUTH_TABLE: !Ref AuthTable
          OA_GATEWAY: https://oa-mcp-gw.intra.example.com:8443/_/mcp/api
          QUICK_CLIENT_SECRET_ID: oa-mcp/quick-client
      Policies:
        - DynamoDBCrudPolicy: {TableName: !Ref AuthTable}
        - KMSDecryptPolicy: {KeyId: !Ref DataKey}
        - AWSSecretsManagerGetSecretValuePolicy: {SecretArn: !Sub "arn:aws:secretsmanager:${AWS::Region}:${AWS::AccountId}:secret:oa-mcp/*"}
  AuthTable:
    Type: AWS::DynamoDB::Table
    Properties:
      BillingMode: PAY_PER_REQUEST
      AttributeDefinitions: [{AttributeName: pk, AttributeType: S}]
      KeySchema: [{AttributeName: pk, KeyType: HASH}]
      TimeToLiveSpecification: {AttributeName: ttl, Enabled: true}
      SSESpecification: {SSEEnabled: true, SSEType: KMS, KMSMasterKeyId: !Ref DataKey}
      PointInTimeRecoverySpecification: {PointInTimeRecoveryEnabled: true}
```

CloudFront 分配、OAC、Lambda@Edge 与 Lambda 资源策略（只允许 `cloudfront.amazonaws.com` 且 `SourceArn` 为该分配）按现有 `infra/edge.yaml` 的写法添加。

### 9.5 替代方案：全私有（不暴露公网）

如果后续不要求 MCP 在公网：把 MCP 服务放在 VPC 内（例如内部 ALB + Lambda 或 ECS），在 Quick 中创建 VPC 连接，连接器的“Connection type”和“Auth server connection type”都选该 VPC 连接，并在 VPC 连接上填写 Route 53 Resolver 入站端点。代价是：使用 VPC 连接的自定义 MCP 连接器**不支持 Sync**，工具变更需要删除后重建连接器。

<div class="pagebreak"></div>

## 10. 在 Amazon Quick 中创建与使用连接器

### 10.1 创建（Enterprise 管理员）

1. Quick 控制台 → **Connectors** → **Create for your team** → **Model Context Protocol (MCP)**。
2. 填写集成信息：

| 字段 | 值 |
|---|---|
| Name | `OA 助手` |
| Description | 查询 OA 待办与流程，提交审批 |
| MCP server endpoint | `https://mcp.example.com/mcp` |
| Connection type | **Public network** |
| Auth server connection type | **Public network** |

3. **Next** → 认证方式选 **User authentication**，填写：

| 字段 | 值 |
|---|---|
| Client ID | `quick-oa-connector` |
| Public OAuth client | 不勾选 |
| Client Secret | Secrets Manager 中生成的密钥原文 |
| Token URL | `https://mcp.example.com/oauth/token` |
| Authorization URL | `https://mcp.example.com/oauth/authorize` |
| Redirect URL | `https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback`（按 Quick 所在区域） |

4. **Create and continue**：Quick 发现工具，逐个检查并启用；把 `oa_approve`、`oa_create_leave` 的权限设为 **Always ask**。
5. 共享给需要的用户或组。用户在连接器页点 **Sign in**，在办公网或 VPN 中完成一次授权。

### 10.2 使用

| 场景 | 做法 |
|---|---|
| Chat | “帮我看看今天有哪些待审批的报销，金额超过 5000 的列出来” |
| 自定义 Agent | 指令中用 `@OA 助手` 引用连接器，写清楚“审批前必须复述流程标题与意见并等待确认” |
| Flow + Routine | 每个工作日 9:00 运行：列出待办 → 按紧急程度分组 → 发到 Feed。只读步骤无需确认；审批类步骤会暂停在 **Needs input** |

<div class="callout warn">
<b>定时运行的提醒</b>：Routine 遇到需要确认的写操作会等待用户批准；Smart Approvals 只在桌面和移动端可用，且发往组织外、删除、改权限等“重要操作”仍会交给用户。所以无人值守的 Flow 只放只读工具，审批留给用户确认。
</div>

### 10.3 联调自检命令

```bash
# 1) 未带令牌应返回 401 和 resource_metadata
curl -si -X POST https://mcp.example.com/mcp -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' | grep -i -E '^HTTP|www-authenticate'

# 2) 元数据
curl -s https://mcp.example.com/.well-known/oauth-protected-resource/mcp | jq .
curl -s https://mcp.example.com/.well-known/oauth-authorization-server | jq .code_challenge_methods_supported

# 3) 从 Lambda 所在 VPC 验证内网网关（在 VPC 内的测试实例上执行）
curl -s --cert mcp-client.crt --key mcp-client.key https://oa-mcp-gw.intra.example.com:8443/_/mcp/api/api/todo/list \
  -H 'X-MCP-User: E10086' -o /dev/null -w '%{http_code}\n'
```

也可以用 MCP 官方 Inspector 或 Python SDK 客户端对 `https://mcp.example.com/mcp` 走完整的 OAuth 流程（回调地址需要临时加入白名单，测试后删除）。

<div class="pagebreak"></div>

<section class="wide" markdown="1">

## 11. 安全设计

<figure>
<img src="img/05-boundaries.png" alt="凭证边界图：Amazon Quick 列只持有凭证①MCP 自有令牌（不透明、绑定 resource、access 1 小时、refresh 30 天轮换），看不到 OA 令牌、Cookie 和密码；MCP 服务列持有凭证② OA 上游凭证（模式一 OA 令牌，2B 无，2A 为 grant_id），KMS 信封加密存 DynamoDB，看不到 OA 密码和 2A Cookie 明文；企业内网列持有凭证③通道凭证（VPN、mTLS 证书，2B 的服务账号），公网看不到任何 OA 端点；底部为吊销路径">
<figcaption>图 5 凭证边界：三类凭证分别存放在三个区域，每一类只在相邻区域之间使用</figcaption>
</figure>

</section>

| 威胁 | 控制措施 |
|---|---|
| 授权码被截获 | Quick 侧 PKCE S256；授权码 60 秒、一次性；`redirect_uri` 精确匹配 |
| 令牌被用到其他服务 | 令牌绑定 `resource`；MCP 只接受自己签发的令牌；OA 凭证从不出现在 Quick 侧 |
| 开放重定向 / 钓鱼 | 只跳转到登记的回调；同意页显示目标主机名 |
| 混淆代理（第三方客户端借用代理身份） | 不开放 DCR；同意页每次显示客户端名称与权限 |
| CSRF 让用户“被授权” | 同意页 CSRF 令牌；断言绑定 `txn`；`state` 原样往返 |
| 断言重放 | 60 秒有效、`jti` 一次性、`aud` 固定为 AS issuer；ES256 私钥只在内网 |
| Cookie 泄露（2A） | Cookie 只在内网 Redis，AES-GCM 加密且以 `grant_id` 作附加数据；`resolve` 校验 `grant_id` 与用户匹配；员工入口 404 |
| 内网网关被滥用 | 只监听内网地址；只放通 VPC 网段；mTLS；路径白名单；去掉内部头 |
| 刷新令牌泄露 | refresh 轮换；宽限期外重复使用即吊销整个 family |
| 越权调用 | OA 侧按用户鉴权（模式一、2A 天然如此；2B 必须由 OA 按 `X-OA-User` 鉴权） |
| 写操作误执行 | 写工具 Always ask；幂等键；审批前复述 |
| 拒绝服务 | WAF 限速；Lambda 预留并发（如 50）；OA 网关 `limit_req` |

**密钥与轮换**：

| 密钥 | 存放 | 轮换 |
|---|---|---|
| Quick 客户端密钥 | Secrets Manager（只存哈希）+ Quick 连接器 | 每 180 天；先在 AS 支持新旧两个哈希，再更新连接器 |
| OA OAuth 客户端密钥（模式一） | Secrets Manager | 按 OA 策略 |
| 桥接服务 ES256 私钥（模式二） | 内网，文件权限 0400 | 每 90 天；`kid` 区分，AS 同时信任新旧公钥 |
| mTLS 客户端证书 | Secrets Manager | 90 天 |
| DynamoDB/KMS 数据密钥 | KMS CMK | 开启自动年度轮换 |

<div class="pagebreak"></div>

## 12. 审计与告警

### 12.1 日志来源

| 来源 | 内容 | 存放 | 保留 |
|---|---|---|---|
| oa-mcp 函数 | 每次授权（成功/失败原因）、每次工具调用（`sub`、工具、结果、耗时）；不记录令牌、Cookie、业务正文 | CloudWatch Logs | ≥ 1 年（可导出到 S3） |
| CloudTrail | Quick 连接器的 `CreateActionConnector`、`UpdateActionConnector`、`PatchActionConnector`；KMS、Secrets Manager 调用 | CloudTrail → S3 | ≥ 1 年 |
| CloudFront / WAF | 访问日志、拦截记录 | S3 | 90 天 |
| nginx（两个 server） | `/_/mcp/*` 访问日志；`oa-mcp-gw` 的客户端证书 CN、`X-MCP-User`、上游状态码 | 企业日志平台 | 按企业规定 |
| 桥接服务 | 同意、拒绝、断言签发、`resolve` 失败 | 企业日志平台 | 按企业规定 |
| OA | 业务操作审计（审批人显示为真实用户） | OA | 按 OA 配置 |

工具调用日志格式：

```json
{"event": "tool_call", "sub": "E10086", "tool": "oa_approve", "ok": true, "ms": 842, "flow_id": "WF-2026-12-0042", "action": "approve", "request_id": "c1f0e2a4"}
```

### 12.2 告警

| 告警 | 触发方式 | 级别 |
|---|---|---|
| 授权失败激增 | 指标过滤器 `event=authorize_failed` 5 分钟 > 20 | 中 |
| refresh 重放 | `event=refresh_reuse` 出现 1 次 | 高 |
| 断言校验失败 | `event=invalid_assertion` 5 分钟 > 5 | 高 |
| OA 不可达 | 工具调用 `OAError` 比例 5 分钟 > 20% | 高 |
| 写操作量异常 | 单用户 `oa_approve` 1 小时 > 100 次 | 中 |
| 连接器配置变更 | EventBridge 匹配 CloudTrail `UpdateActionConnector` | 提示 |

告警经 CloudWatch Alarm → SNS → 企业 IM 群机器人。

<div class="pagebreak"></div>

## 13. 测试与验收

| 编号 | 用例 | 期望结果 |
|---|---|---|
| T1 | 无令牌调用 `/mcp` | 401，`WWW-Authenticate` 含 `resource_metadata` |
| T2 | `redirect_uri` 不在白名单 | 400，不发生跳转 |
| T3 | `code_verifier` 错误 | `invalid_grant` |
| T4 | 授权码使用两次 | 第二次 `invalid_grant` |
| T5 | refresh 轮换后 2 分钟再用旧 refresh | `invalid_grant`，并告警 |
| T6 | 模式二：OA 未登录访问桥接页 | 跳 OA 登录，登录后回到同意页 |
| T7 | 模式二：OA Cookie 为 `SameSite=Strict` | 首次 GET 读不到，点击“允许”后识别成功 |
| T8 | 篡改断言或超过 60 秒提交 | 400 `invalid_assertion` |
| T9 | 员工入口访问 `/_/mcp/resolve`、`/_/mcp/api/` | 404 |
| T10 | 无客户端证书或非 VPC 网段访问 `oa-mcp-gw` | TLS 握手失败或 403 |
| T11 | 用户 A 的 `grant_id` 搭配用户 B 的 `X-MCP-User` | `resolve` 401 |
| T12 | OA 停用用户后调用工具 | 返回“请重新授权”，该用户令牌全部吊销 |
| T13 | Quick 创建连接器、发现工具 | 工具全部发布成功（schema 为 Draft 7） |
| T14 | Chat 中调用 `oa_approve` | 出现确认步骤，确认后 OA 中审批人为本人 |
| T15 | Routine 定时运行只读 Flow（用户已关机） | 正常输出到 Feed |

**离线自动化**：授权服务与 MCP 处理函数用 pytest + moto（DynamoDB、Secrets Manager）测试；MCP 协议用官方 Python SDK 客户端做端到端测试；桥接服务用 FastAPI TestClient 加一个假的 OA “当前用户”接口。按本仓库约定，全部纳入 `scripts/verify.sh`。

## 14. 实施路线图

| 阶段 | 周期 | 主要工作 | 验收标准 |
|---|---|---|---|
| P0 评估 | 1 周 | 第 4 章清单；确定 1A/1B/2B/2A；确定工具清单 | 书面结论，安全部门确认授权方式 |
| P1 骨架 | 2 周 | 授权服务、元数据、令牌存储、MCP JSON-RPC；离线测试 | T1–T5 通过 |
| P2 网络与内网 | 1–2 周 | VPN、DNS 转发、`oa-mcp-gw`、mTLS；模式二部署 nginx 路由与桥接服务 | T6–T11 通过 |
| P3 工具与联调 | 2 周 | 工具开发、Quick 连接器创建、Chat/Agent/Flow 联调 | T12–T15 通过 |
| P4 上线 | 1 周 | 渗透测试、告警演练、小范围试点（≤ 50 人） | 无高危问题；告警可达 |

<div class="callout">
<b>迁移提示</b>：如果先用 2A 上线、OA 后来支持了 OAuth，只需把 <code>UPSTREAM_MODE</code> 改为 <code>oauth</code> 并让用户重新授权一次；Quick 连接器、元数据、工具都不变。
</div>

## 15. 风险与待确认事项

1. **Quick 未文档化的行为**：refresh 失败后的界面表现、刷新时是否带 `resource`、默认 scope、是否携带 `Origin`。P1 阶段用一个测试连接器实测并记录。
2. **OAC 与 Bearer 头冲突**（9.1）：上线前在实际 CloudFront 上验证头的转发与改名。
3. **2A 的稳定性与合规**：会话超时、IP/UA 绑定、CSRF、互踢都会让 2A 不稳定；托管会话需要书面批准。能用 2B 或 1B 就不要用 2A。
4. **2B 的服务账号权限**：服务账号可以代表任何用户，OA 必须按 `X-OA-User` 做与界面一致的数据权限，否则就是越权。
5. **授权时的网络要求**：员工必须在办公网或 VPN 中完成授权，否则浏览器打不开 OA 页面。在连接器描述中写明。
6. **Quick 限制**：单次操作 5 分钟超时、不重试、无 step-up；首次授权申请全部 scope。
7. **计费**：Flow 运行消耗 agent 小时；创建 MCP 集成需要 Enterprise。

<div class="pagebreak"></div>

## 16. 附录：参考资料

**Amazon Quick（AWS 官方文档，2026-12-01 查阅）**

- MCP 集成（传输、认证、VPC 连接、DCR/CIMD、限制）：<https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html>
- 连接器认证方式与令牌库：<https://docs.aws.amazon.com/quick/latest/userguide/quick-action-auth.html>
- 连接器与工具权限（`readOnlyHint`、Always ask）：<https://docs.aws.amazon.com/quick/latest/userguide/integrations-connectors.html>
- 回调地址格式（Slack 集成页）：<https://docs.aws.amazon.com/quick/latest/userguide/slack-integration.html>
- VPC 连接：<https://docs.aws.amazon.com/quick/latest/userguide/working-with-aws-vpc.html>
- Flows（以运行者身份执行）：<https://docs.aws.amazon.com/quick/latest/userguide/working-with-flows.html>
- Routines：<https://docs.aws.amazon.com/quick/latest/userguide/working-with-routines.html>
- Smart Approvals：<https://docs.aws.amazon.com/quick/latest/userguide/smart-approvals.html>
- 集成配置需要 Enterprise：<https://docs.aws.amazon.com/quick/latest/userguide/integration-console-setup-process.html>
- 博客：Implementing defense-in-depth authorization for MCP tools on Amazon Quick：<https://aws.amazon.com/blogs/machine-learning/implementing-defense-in-depth-authorization-for-mcp-tools-on-amazon-quick/>

**MCP 与 OAuth 规范**

- MCP Authorization（2025-11-25）：<https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization>
- MCP Security Best Practices：<https://modelcontextprotocol.io/specification/2025-11-25/basic/security_best_practices>
- MCP Transports（Streamable HTTP、Origin 校验）：<https://modelcontextprotocol.io/specification/2025-11-25/basic/transports>
- RFC 9728 OAuth 2.0 Protected Resource Metadata：<https://datatracker.ietf.org/doc/html/rfc9728>
- RFC 8414 OAuth 2.0 Authorization Server Metadata：<https://datatracker.ietf.org/doc/html/rfc8414>
- RFC 8707 Resource Indicators：<https://www.rfc-editor.org/rfc/rfc8707.html>
- RFC 7636 PKCE：<https://datatracker.ietf.org/doc/html/rfc7636>
- OAuth 2.1（draft-ietf-oauth-v2-1-13）：<https://datatracker.ietf.org/doc/html/draft-ietf-oauth-v2-1-13>
- RFC 8693 Token Exchange：<https://datatracker.ietf.org/doc/html/rfc8693>

**nginx 与浏览器**

- `ngx_http_auth_request_module`：<https://nginx.org/en/docs/http/ngx_http_auth_request_module.html>
- `ngx_http_proxy_module`：<https://nginx.org/en/docs/http/ngx_http_proxy_module.html>
- MDN `Set-Cookie`（SameSite）：<https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie>

**AWS 网络与部署**

- CloudFront OAC 限制访问 Lambda Function URL：<https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-lambda.html>
- AWS Site-to-Site VPN：<https://docs.aws.amazon.com/vpn/latest/s2svpn/VPC_VPN.html>
- Lambda 访问 VPC 资源：<https://docs.aws.amazon.com/lambda/latest/dg/configuration-vpc.html>
- Route 53 Resolver 出站转发：<https://docs.aws.amazon.com/Route53/latest/DeveloperGuide/resolver-forwarding-outbound-queries.html>

**本仓库**

- 飞书 OAuth 前端与 MCP 实现（同类模式的已验证代码）：`src/feishu_inbox_mcp/oauth.py`、`src/feishu_inbox_mcp/server.py`
- Lambda@Edge body 哈希：`src/edge_body_hash/handler.py`
- 调研记录：`docs/research/quick-flows-mcp.md`
