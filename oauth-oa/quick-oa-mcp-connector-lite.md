<div class="hero">
<div class="hero-tag">简化版 · 6 页</div>
<h1>Amazon Quick 通过 OAuth 接入内网 OA 的 MCP 连接器（简化版）</h1>
<div class="hero-sub">MCP 在公网 · OA 留在内网 · 标准 OAuth 与 Cookie 桥两种授权　｜　完整版：quick-oa-mcp-connector.pdf</div>
</div>

<figure class="chain">
<img src="img/00-chain.png" alt="端到端链路图：A 授权（一次）：Quick 连接器 Sign in → MCP 授权服务 → 模式一 OA OAuth 或模式二 Cookie 桥 → MCP 自有令牌 → Quick 令牌库；B 调用（每次）：Chat/Flow/Agent → CloudFront → Lambda MCP Server（VPC）→ Site-to-Site VPN → 内网 nginx 网关 → OA；C 审计：CloudTrail、CloudWatch Logs、内网日志 → 告警">
</figure>

<div class="cards">
<div class="card"><b>A 怎么授权</b><br>MCP 服务自建 OAuth 2.1 授权服务。OA 支持 OAuth 时，它做 OA 的 OAuth 客户端；不支持时，经 <code>oa.example.com/_/mcp/auth</code> 读取 OA 登录会话。Quick 只拿 MCP 自签的令牌。</div>
<div class="card"><b>B 怎么调用</b><br>Quick 带 Bearer 令牌调用 <code>https://mcp.example.com/mcp</code>。Lambda 查出该用户的 OA 凭证，经 VPN 和 mTLS 进入内网网关，再访问 OA。OA 没有任何公网端口。</div>
<div class="card"><b>C 怎么追溯</b><br>每次授权、每次工具调用都记录用户、工具和结果（不记令牌与正文）；连接器变更有 CloudTrail；异常经 CloudWatch 告警推送到 IM 群。</div>
</div>

<div class="pagebreak"></div>

## 1. Quick 的约束与核心决策

<div class="cols" markdown="1">
<div markdown="1">

### 1.1 Quick MCP 连接器的硬性要求（官方文档）

| 项目 | 要求 |
|---|---|
| 传输 | 远程 Streamable HTTP（或 SSE）；需要 Enterprise |
| 发现 | 401 + `WWW-Authenticate: resource_metadata`，取 RFC 9728 PRM |
| 授权 | PKCE S256 + RFC 8707 `resource`；scope 只从 PRM 读取 |
| 注册 | 支持 DCR 或手工 Client ID；**不支持 CIMD** |
| 回调 | `https://{region}.quicksight.aws.amazon.com/sn/oauthcallback` |
| 网络 | 公网，或经 Quick VPC 连接；授权服务器可单独走 VPC 连接 |
| 限制 | 5 分钟超时；不支持自定义头；不重试；≤ 100 工具；无 step-up |
| 工具 | `inputSchema` 为 Draft 7；只有 `readOnlyHint` 的工具算只读 |

</div>
<div markdown="1">

### 1.2 核心决策

| 维度 | 选择 |
|---|---|
| 认证方式 | **User authentication**，每人用自己的 OA 身份 |
| 授权服务 | **MCP 自建 AS**；不开放 DCR，手工注册 Quick 客户端 |
| 令牌 | **不透明**，access 1 h，refresh 30 天轮换，服务端只存哈希 |
| 公网入口 | **CloudFront + WAF → Lambda URL（OAC）** |
| 云到内网 | **Site-to-Site VPN + nginx mTLS 网关**，路径白名单 |
| 写操作 | 审批类工具设为 **Always ask** |

<div class="callout">
<b>原理</b>：MCP 规范禁止把上游令牌透传给客户端。所以无论 OA 用什么方式认证，都由 MCP 服务在服务端换成 OA 凭证。对 Quick 来说，四条路线是同一个端点、同一套元数据、同一个 Client ID。
</div>

</div>
</div>

<div class="pagebreak"></div>

## 2. 授权模式选择

<figure class="full">
<img src="img/02-decision.png" alt="授权模式决策树：OA 支持 OAuth 授权码时，若同时满足 PKCE、元数据和按 resource 签发 aud 走 1A 直连，否则走 1B 授权代理（推荐）；OA 不支持 OAuth 时，有可指定用户的服务端 API 走 2B 身份桥（推荐），否则走 2A 会话桥（兜底）">
</figure>

<div class="pagebreak"></div>

## 3. 模式二：nginx + `/_/mcp/auth` Cookie 桥

<div class="cols" markdown="1">
<div markdown="1">

### 3.1 流程（模式一结构相同，只是第 ② 步换成 OA OAuth）

1. Quick 打开 `mcp.example.com/oauth/authorize`（PKCE、`resource`）。
2. MCP 保存事务 `txn`，302 到 `oa.example.com/_/mcp/auth?txn=…`。
3. 浏览器自动带上 **OA 域 Cookie**；nginx 转发给 `mcp-auth-bridge`。
4. 桥接服务用 Cookie 调 OA“当前用户”接口；未登录则跳 OA 登录页。
5. 显示**同意页**；用户点“允许”（同站 POST，`SameSite=Strict` 的 Cookie 也会带上）。
6. 桥接服务签发 **ES256 断言**（60 秒、一次性），以表单 POST 交给 MCP。
7. MCP 验签、核对 `txn`/`jti`，签发授权码，跳回 Quick；Quick 换取 MCP 令牌。
8. 调用时 MCP 经 VPN + mTLS 访问 `oa-mcp-gw`，nginx `auth_request` 向桥接服务取凭证后转发给 OA。

| 子模式 | 调 OA 用什么 | Cookie 是否保存 |
|---|---|---|
| **2B 身份桥** | 服务账号 + `X-OA-User` | 不保存 |
| 2A 会话桥 | 用户会话 Cookie | 内网 Redis 加密，MCP 只拿 `grant_id` |

</div>
<div markdown="1">

### 3.2 nginx 关键配置

```nginx
# 员工入口 oa.example.com：只增加这三段
location ^~ /_/mcp/        { proxy_pass http://mcp_bridge; }
location ^~ /_/mcp/api/    { return 404; }
location =  /_/mcp/resolve { return 404; }

# 内网网关 oa-mcp-gw：只监听内网、只放通 VPC、要求 mTLS
location ~ ^/_/mcp/api/(api/todo|api/flow)/ {
    auth_request /_/mcp/resolve;
    auth_request_set $oa_cookie $upstream_http_x_oa_cookie;
    proxy_set_header Cookie $oa_cookie;
    rewrite ^/_/mcp/api/(.*)$ /$1 break;
    proxy_pass http://oa_backend;
}
```

<div class="callout warn">
<b>2A 的风险</b>：OA 会话超时、绑定 IP/UA、写接口的 CSRF 令牌、单账号互踢都会让 2A 失效；托管会话需要安全部门书面批准。能用 1B 或 2B 就不用 2A。
</div>

</div>
</div>

<div class="pagebreak"></div>

## 4. 安全与审计

<div class="cols" markdown="1">
<div markdown="1">

### 4.1 安全基线

| 威胁 | 控制 |
|---|---|
| 授权码截获 | PKCE S256；授权码 60 秒一次性；回调精确匹配 |
| 令牌滥用 | 令牌绑定 `resource`；OA 凭证不出服务端 |
| 混淆代理 | 不开放 DCR；每次显示同意页 |
| 断言重放 | 60 秒、`jti` 一次性、私钥只在内网 |
| Cookie 泄露 | 只在内网 Redis，AES-GCM；员工入口 404 |
| 网关滥用 | 内网监听 + VPC 网段 + mTLS + 路径白名单 |
| refresh 泄露 | 轮换；宽限期外重用即吊销整个链 |
| OAC 冲突 | CloudFront Function 把 Bearer 复制到 `x-mcp-authorization` |

</div>
<div markdown="1">

### 4.2 审计与告警

| 来源 | 内容 | 保留 |
|---|---|---|
| Lambda 日志 | 授权结果、工具调用（用户、工具、耗时） | ≥ 1 年 |
| CloudTrail | 连接器创建 / 修改；KMS、Secrets | ≥ 1 年 |
| nginx / 桥接 | 证书 CN、用户、上游状态、同意记录 | 按企业规定 |

| 告警 | 触发 |
|---|---|
| refresh 重放 | 出现 1 次 |
| 断言校验失败 | 5 分钟 > 5 次 |
| OA 不可达 | 错误率 5 分钟 > 20% |
| 审批量异常 | 单用户 1 小时 > 100 次 |

</div>
</div>

<div class="pagebreak"></div>

## 5. 实施路线与风险

<div class="cols" markdown="1">
<div markdown="1">

### 5.1 路线图

| 阶段 | 周期 | 内容 | 验收 |
|---|---|---|---|
| P0 评估 | 1 周 | OA 能力清单，选定 1A/1B/2B/2A | 安全部门确认 |
| P1 骨架 | 2 周 | 授权服务、元数据、令牌、MCP 协议 | 401/PKCE/轮换用例通过 |
| P2 网络 | 1–2 周 | VPN、DNS 转发、mTLS 网关、桥接服务 | 桥接与网关用例通过 |
| P3 联调 | 2 周 | 工具开发，Quick 连接器，Chat/Agent/Flow | 审批人显示为本人 |
| P4 上线 | 1 周 | 渗透测试、告警演练、≤ 50 人试点 | 无高危问题 |

### 5.2 待确认

1. Quick refresh 失败后的提示、刷新时是否带 `resource`、是否带 `Origin`（文档未说明）。
2. OAC 后面 Bearer 头的改名转发需实测。
3. 授权时员工必须在办公网或 VPN 中。

</div>
<div markdown="1">

### 5.3 完整版包含的内容

完整版 `quick-oa-mcp-connector.pdf` 另外包含：

- 总体架构图、模式一与模式二的完整时序图、凭证边界图；
- Quick 约束逐条对照表（附官方出处）与 MCP 授权规范要求；
- OA 能力评估清单；1A 直连的条件；
- 两段完整 nginx 配置、桥接服务代码（FastAPI）；
- 授权服务代码（authorize / 断言回调 / token / refresh 轮换）、DynamoDB 数据模型；
- MCP Server 与 OA 客户端代码、工具定义示例；
- CloudFront Function、SAM 模板片段、VPC 与 DNS 配置；
- Quick 连接器逐项填写说明、联调命令、15 条验收用例、密钥轮换表、参考资料。

</div>
</div>
