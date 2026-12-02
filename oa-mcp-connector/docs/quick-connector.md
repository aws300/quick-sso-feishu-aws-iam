# 把 OA MCP 服务开放给 Amazon Quick 组织里的所有用户

本文说明怎样让一个 Amazon Quick 组织里的**每个用户**都能使用 `oa-mcp-connector`（浏览器模式）：管理员创建一次连接器并打开"共享给所有 Quick 用户"，每个用户进入 Quick 就能看到它，点一次登录，之后在 Chat、Agent、Flow 里以自己的身份打开和操作 OA 页面。

读者是部署 `oa-mcp-connector` 的运维，和 Quick 的管理员。服务本身的部署见 [../README.md](../README.md)。

> **验证状态**（2026-12-02，测试账号 131166810173，us-east-1）：本文的步骤在真实的 Quick 控制台里走通过，建了两个连接器（`Agentx oa-mcp verify` → agentx.nx.run，`Scaffold oa-mcp verify` → scaffold.nx.run），并在 Quick 的对话里调用了全部四个工具。产品改名（`nx` → `agentx`）后地址变了，原来的 `NX oa-mcp verify` 已删除并按新地址重建。验证过的链路见第 9 节。**没有验证的只有一件事**：另一个非所有者的用户登录后在目录里看到连接器的样子（当时只有一个可登录的账号）；共享本身已经从 API 读回权限确认。没有官方依据的地方单独列在第 11 节。

## 1. 做法一览

```
管理员（一次）                                              每个用户（各一次）
  创建连接器 ──► 自己 Sign in ──► 设工具权限 ──► 打开          在 Connectors 里看到它 ──► Sign in ──► 允许
                                            "Share with all Quick users"
```

| 问题 | 回答 | 依据 |
|---|---|---|
| 每个用户都要自己创建连接器吗？ | 不用。一个 OA 系统在整个组织里只有**一个**连接器，由管理员创建。本文不介绍个人自建的方式 | 第 7 节 |
| 怎样让组织里每个人进来都能看到？ | 创建向导最后一步 **Share** 里打开 **Share with all Quick users**。只做一次，以后新加入的用户也包括在内 | 实测：开关打开后，连接器的权限里多了一条授给整个 namespace 的记录（第 7 节）。AWS 文档没有提到这个开关 |
| 能不能完全不经过 Share 这一步？ | 不能。连接器创建后默认只有创建者自己能用（向导原文："This connection is only available to you by default."），必须在 Share 这一步打开上面的开关，或者加用户、组 | 实测 |
| 谁能创建？ | **只有 Quick 管理员（ADMIN_PRO）**。普通用户（实测 READER_PRO）能打开向导，但提交时得到 "Access denied during the operation. Please check your permissions" | 实测；[integration-console-setup-process](https://docs.aws.amazon.com/quick/latest/userguide/integration-console-setup-process.html)："Configuring integrations requires an Enterprise subscription." |
| 要在管理控制台的 Inbound access → Applications 里添加吗？ | 不用。那里管的是反方向：外部客户端（例如 Quick 桌面版）登录进 Quick。本文是 Quick 去调用 OA 的 MCP 服务 | [CreateInboundConnector](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateInboundConnector.html)："An inbound connector is the endpoint that an external client, such as the Quick Sight desktop application, uses to reach Quick Sight in your account." |
| 能用 API / CLI 创建吗？ | 没有文档支持，只在控制台创建。`CreateActionConnector` 文档里 `Type` 的取值没有 MCP（控制台建出来的连接器读回来是 `MODEL_CONTEXT_PROTOCOL`）。读取和修改共享可以用 API | [CreateActionConnector](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateActionConnector.html) |
| 通过 AWS Agent Registry 登记能省掉这些吗？ | 不能。登记后只是在管理员的创建页上多一张预填好的卡片，仍然要创建并共享 | [aws-agent-registry-integration](https://docs.aws.amazon.com/quick/latest/userguide/aws-agent-registry-integration.html)："Share the connector with the appropriate user groups." |
| 用户还要做什么？ | 各自点一次 **Sign in** 并允许。这一步省不掉：每个人用的是自己的 OA 身份（向导原文："Everyone who gets access will sign in with their own credentials."） | 实测 |

## 2. 要准备什么

| 项 | 要求 | 依据 |
|---|---|---|
| Quick 管理员账号 | 创建连接器的人必须是 ADMIN_PRO，见第 3 节 | 第 1 节 |
| MCP 服务 | 远程服务，Streamable HTTP。本服务符合 | [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)："MCP integration supports remote servers only. HTTP streaming is preferred over Server-Sent Events (SSE)." |
| 连接器地址 | Quick 能访问到的 HTTPS 地址，见第 4 节 | 同上："You can connect to MCP servers that are reachable over the public internet." |
| 授权页地址 | 每个员工的浏览器都能访问 `https://<OA 域名>/_/mcp/auth`（OA 的反向代理把 `/_/mcp/` 转给连接器的认证端口） | `../README.md` 第 2、4 节 |
| 一个客户端密钥 | 整个组织共用，只填在连接器里，用户接触不到；服务端只保存它的 SHA-256 | 第 5 节 |

## 3. 必须由管理员创建

先确认要操作的人在 Quick 里的角色：

```bash
ACCOUNT=<AWS 账号 ID>; REGION=<Quick 身份区域>
aws quicksight list-users --aws-account-id $ACCOUNT --namespace default --region $REGION \
  --query 'UserList[].[UserName,Role]' --output text
```

角色不是 `ADMIN_PRO` 的用户创建不了 MCP 连接器。用 IAM Identity Center 登录的 Quick 账号里，角色来自"组 → 角色"的映射（`docs/solution.md` 第 3 节），所以把用户提升为管理员就是把他加进映射到 ADMIN_PRO 的那个组：

```bash
# 哪个组映射到 ADMIN_PRO
aws quicksight list-role-memberships --aws-account-id $ACCOUNT --namespace default \
  --role ADMIN_PRO --region $REGION --query MembersList --output text

STORE=$(aws sso-admin list-instances --region $REGION --query 'Instances[0].IdentityStoreId' --output text)
USER_ID=$(aws identitystore list-users --identity-store-id $STORE --region $REGION \
  --filters AttributePath=UserName,AttributeValue=<用户名，即邮箱> --query 'Users[0].UserId' --output text)
GROUP_ID=$(aws identitystore list-groups --identity-store-id $STORE --region $REGION \
  --filters AttributePath=DisplayName,AttributeValue=<上面查到的组名> --query 'Groups[0].GroupId' --output text)

# 加进组；输出的 MembershipId 留着，撤销时要用
aws identitystore create-group-membership --identity-store-id $STORE --region $REGION \
  --group-id $GROUP_ID --member-id UserId=$USER_ID

# 确认角色已经变了，然后在 Quick 页面上刷新
aws quicksight describe-user --aws-account-id $ACCOUNT --namespace default --region $REGION \
  --user-name <用户名> --query User.Role --output text

# 撤销
aws identitystore delete-group-membership --identity-store-id $STORE --region $REGION --membership-id <MembershipId>
```

实测（测试账号，组 `pro`）：加进组约 20 秒后 `describe-user` 返回 `ADMIN_PRO`，Quick 页面刷新后即可创建，不用重新登录。

> **计费**：角色从 Reader Pro 变成 Admin Pro 会改变这个用户的 Quick 订阅费用。只提升真正负责管理连接器的人；撤销后订阅是否自动降回去，本文没有验证。

管理员离开这个角色之后，他建的连接器还在，他仍是所有者。要换人管理，先在 Share 里把另一位管理员加成 **Owner**。

## 4. 连接器地址

下文用 `<地址>` 表示某个产品的连接器地址：

| 访问方式 | `<地址>` |
|---|---|
| 经 CloudFront 客户前缀（固定出口 IP，推荐） | `https://<cloudfront 域名>/_/proxy/<customer_id>/_/connector/<product>` |
| 直连 | `https://<连接器域名>/_/connector/<product>` |

一个产品（一个 OA 系统）一个地址，在 Quick 里各建一个连接器。验证环境有两个：`https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx`（agentx.nx.run）和 `…/_/connector/scaffold`（scaffold.nx.run）。

- **令牌绑定地址**。从哪个地址完成授权，令牌就只在那个地址有效。连接器里填的三个 URL 必须是同一个 `<地址>`；以后改地址，全员都要重新登录。
- **经客户前缀访问时**，`server.trustedBases` 里要有对应的模式（例如 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/*`），并且用 `scripts/proxy_route.py apply --customer <customer_id> --upstream https://<连接器域名>/` 建好路由。见 `docs/usage.md` 的 "Customer proxy route"。

## 5. 服务端准备

### 5.1 登记 Quick 这个客户端

本服务不开放动态客户端注册，只有登记过的客户端能拿到令牌。Quick 这个客户端（`quick-oa-connector`）已经内置在镜像里，配置文件不用写 `oauth` 段，只要给两个环境变量。Quick 在授权服务不支持动态注册时，由管理员手工填写凭据：

> "If the authorization server does not support DCR, then you must manually provide credentials." — mcp-integration

生成密钥和它的哈希：

```bash
openssl rand -hex 32 | tee quick-secret.txt | docker run --rm -i ghcr.io/aws300/deploy:oa-mcp hash-secret
```

`quick-secret.txt` 里是密钥原文，稍后填进 Quick；命令输出的是 SHA-256，放进环境变量 `QUICK_CLIENT_SECRET_SHA256`。密钥原文不要进配置文件和代码仓库。

| 环境变量 | 值 |
|---|---|
| `QUICK_CLIENT_SECRET_SHA256` | 上面命令的输出。必填 |
| `QUICK_REDIRECT_URIS` | Quick 的回调地址列表：一个 JSON 数组的 base64。不设或为空时是 `["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]` |

Quick 不在 us-east-1 时才需要第二个变量：

```bash
printf '["https://<region>.quicksight.aws.amazon.com/sn/oauthcallback"]' | base64 -w0
```

- 回调地址必须和连接器里的 Redirect URL **逐字符一致**。格式出自 AWS 文档："enter the AWS Quick callback URL: `https://{region}.quicksight.aws.amazon.com/sn/oauthcallback`"（[slack-integration](https://docs.aws.amazon.com/quick/latest/userguide/slack-integration.html)）。没登记时连接器创建会失败："Connector creation might fail if the AWS Quick callback URI is not allow-listed"（mcp-integration）。`QUICK_REDIRECT_URIS` 格式不对时服务启动失败，错误里会点名这个变量。
- 要轮换密钥、改客户端名称限制或加别的客户端时，在配置文件里写 `oauth.clients`。它会**整体替换**内置的三个客户端（Quick、Claude Code、Kiro CLI），所以要把仍然需要的都写上；这时 `QUICK_REDIRECT_URIS` 不再读取。写法见源码仓库的 README。
- `clientSecretSha256`（写在 `oauth.clients` 里时）是列表，轮换密钥时先把新哈希加进去，连接器里换完再删旧的，用户不受影响。
- 内置的 Quick 客户端带 `mcpClients: ["Amazon Quick*"]`，把它的令牌限制为只能由 Quick 使用。实测（2026-12-02）Quick 在 `initialize` 里报的名称是 `Amazon Quick Suite MCP Client`，User-Agent 是 `Java-http-client/25.0.4.1`（不带 Quick 字样，所以不按 User-Agent 限制）。名称是 Quick 自己报的，AWS 文档没有写；如果 Quick 改了名称，全员的工具调用会得到 403 `client_not_allowed`，日志里的 `mcp_client` 事件会记下新名称，这时在配置文件里写 `oauth.clients` 把模式改掉或去掉：这是带密钥的机密客户端，密钥本身就是身份证明。

### 5.2 按全员使用来配置

连接器里保存的是每个用户各自的 OA 会话，人数多了之后下面几项不能用默认值：

| 项 | 配置 | 原因 |
|---|---|---|
| 存储 | `store.redis` | 内存存储在重启后丢掉所有会话和令牌，全员都要重新登录；多副本也需要共享存储 |
| 保活间隔 | `session.refreshInterval`，按人数调大 | 见下 |
| Chrome 并发 | `chrome.maxConcurrent`，并给足内存 | 每个 Chrome 约 300 MB；工具调用和保活共用这个上限 |
| 保持打开的页面 | `chrome.maxKeptPages`（默认等于 `maxConcurrent`）、`chrome.pageIdleTimeout`（默认 5 分钟） | 工具调用之后页面保持打开，每个占一个 Chrome；到上限时关掉最久没用的那个 |
| 副本数 | 1 个，或按用户粘性路由 | 保持打开的页面在进程内存里，下一次调用落到别的副本就接不上 |

保活的容量估算（`refreshMode: browser`）：保活最多同时占用 `chrome.maxConcurrent` 的一半，每次刷新要等页面稳定（`session.settle`，验证环境 3 秒）再加启动时间，按 5 秒估：

```
每个间隔内能刷新的会话数 ≈ (maxConcurrent / 2) × refreshInterval / 5 秒
```

连接器不知道用户是谁：每次授权得到一个随机 UUID，一次授权就是一份会话。同一个人在 Quick 和 Claude Code 里各授权一次是两份。有保持打开的页面、或在一个间隔内刚调用过工具的会话，这一轮不再刷新。长期不用的会话可以用 `session.idleAfter` / `session.idleRefreshInterval` 拉长间隔（默认不开）。

`maxConcurrent: 4`、间隔 1 分钟时约 24 个会话；200 个用户、`maxConcurrent: 8` 时间隔至少要 5 分钟。这是估算，没有做过压力测试；间隔不够时保活会落后，表现为日志里 `session_refreshed` 的间隔变长。服务端渲染的 OA（JSP）用 `refreshMode: http`，不占 Chrome，没有这个限制。

改完配置重启服务。

## 6. 创建之前：自检服务端

把 `B` 换成你的 `<地址>`。下面的预期结果是对验证环境实际执行得到的。

```bash
B=https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx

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
#   400 表示 client_id 或 redirect_uri 没有登记（看服务日志的 authorize_failed，里面有收到的 redirect_uri；
#   Quick 不在 us-east-1 时检查 QUICK_REDIRECT_URIS）

# 5. 密钥校验生效：错误的密钥得到 401 invalid_client
curl -s -w ' -> %{http_code}\n' -u quick-oa-connector:wrong -d grant_type=authorization_code -d code=x \
  -d redirect_uri=https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback -d code_verifier=x $B/oauth/token
```

第 2、3 步返回的地址如果不是 `<B>`（比如变成了连接器的内部域名），说明代理没有带上 `X-Forwarded-Host` / `X-Forwarded-Prefix`，或 `server.trustedBases` 里没有匹配的模式。

## 7. 管理员：创建连接器并共享给所有用户

下面的入口、步骤和字段名是 2026-12-02 在控制台上实际操作时看到的。**同一天里控制台出现过两种向导**，字段相同，步骤的名字和顺序不同：

| | 上午看到的 | 晚些时候看到的 |
|---|---|---|
| 入口 | **Customize** → **Connectors** → **Create your own connectors** 卡片 → **Model Context Protocol** | **Customize** → **Connectors** → **Create for your team** 页签 → **Model Context Protocol** |
| 步骤 | Authenticate → Sign in → Permissions → Share (optional) | Connect → Authenticate → Manage Write Permissions → Manage Read Permissions → Publish |
| 已有 MCP 连接器时的提示 | "You already have a Model Context Protocol connector" → **Create new anyway** | "A Model Context Protocol connector is already enabled" → **No, create new** |
| 登录 | 单独一步，点 **Sign in** | 点 **Create and continue** 后直接弹出授权页 |
| 权限选项 | Let users choose / Always ask / Disabled | Let users choose / Always ask，写和读各一步 |
| 共享给所有人 | **Share with all Quick users** 开关 → **Done** | 勾选 **Everyone in your organization** → **Publish** |

两种做法写出的共享权限相同（下面"确认共享已经生效"）。下面按上午的向导写，晚些时候的差别见上表。

1. Quick 控制台 → **Customize** → **Connectors** → **Create your own connectors** 卡片上的 **Create** → 在 "Create cloud connector" 里搜索并选择 **Model Context Protocol**。

   已经有一个 MCP 连接器时（比如给第二个 OA 系统建连接器），这里会弹出 "You already have a Model Context Protocol connector"，选 **Create new anyway**。

2. 填写连接信息：

   | 字段 | 值 |
   |---|---|
   | Name | 用户在目录里看到的名字，例如 `OA Assistant`。只能用英文字母、数字、空格、连字符、下划线和 `&`，首尾是字母或数字；实测中文名（`OA 助手`）被拒绝 |
   | Description | 用户看到的说明，例如 `Open and operate OA pages as yourself.`。建议用英文：API 对这个字段的限制是 `[A-Za-z0-9 _.,!?-]*`（CreateActionConnector） |
   | MCP server endpoint | `<地址>/mcp` |
   | Connection type | **Public network** |
   | Auth connection type | **Public network** |

3. **Continue**。Quick 这时访问一次 MCP 地址，识别出它需要 OAuth，Auth configuration 显示为 **Custom OAuth app**（创建后不能改）：

   | 字段 | 值 |
   |---|---|
   | Client ID | `quick-oa-connector` |
   | Public OAuth client | 不勾选 |
   | Client secret | `quick-secret.txt` 里的原文 |
   | Token URL | `<地址>/oauth/token` |
   | Authorization URL | `<地址>/oauth/authorize` |
   | Redirect URL | 控制台已填好，只读：`https://<region>.quicksight.aws.amazon.com/sn/oauthcallback`。核对它与 5.1 登记的一致 |

   Token URL 和 Authorization URL 控制台不会自动填，要手工填上。

4. **Continue**。出现 "Quick created the connector. Sign in to the MCP server so Quick can use its tools for you."，点 **Sign in**：浏览器新开一个标签页到 `https://<OA 域名>/_/mcp/auth?...`，点 **允许**（第 8 节的流程），标签页自动关闭，向导显示 "<名称> connected"。点 **Next**。

5. **Tools & permissions**。Quick 列出读到的工具，分成 Read tools 和 Write tools 两组，每组有一个默认值，每个工具也可以单独设。可选的值是：

   | 选项 | 控制台上的说明 |
   |---|---|
   | Let users choose | "Users set their own preference per tool during first use." |
   | Always ask | "Users approve each tool before it runs every time. Recommended for high-risk connectors where oversight is critical." |
   | Disabled | "These tools will be disabled." |

   本服务的工具（`<prefix>` 默认 `oa`）和建议的设置：

   | 工具 | 作用 | Quick 归入 | 设置 |
   |---|---|---|---|
   | `<prefix>_session` | 登录状态是否有效 | Read tools | Let users choose |
   | `<prefix>_signin` | 给出重新授权的链接 | Read tools | Let users choose |
   | `<prefix>_open` | 打开一个页面，返回文字、链接、表单字段 | Read tools | Let users choose |
   | `<prefix>_browser` | 在页面上点击、填写、提交 | Write tools | **Always ask** |
   | `<prefix>_<名称>` | 配置文件里定义的业务动作 | 按 `readOnlyHint` | 写操作 **Always ask** |

   分组的依据是工具的 `readOnlyHint`："Quick treats a tool as a read task only when the server marks it as read-only with the `readOnlyHint` annotation."；所有者在这里的设置对所有使用者生效："those settings are enforced for everyone who uses the connector"（[integrations-connectors](https://docs.aws.amazon.com/quick/latest/userguide/integrations-connectors.html)）。

   实测有两种结果：第一个连接器（上午的向导）设成 Always ask 之后，所有者本人在对话里调用 `oa_browser` 时没有出现确认提示就执行了；晚些时候新建的连接器，同样的设置，对话里出现了 "Allow access to … oa browser?"，要点 **Allow once** 才执行。差别的原因没有查清；对其他用户是否提示，也还没有验证。不要把 Always ask 当成写操作的唯一保护：工具说明里已经要求模型在提交表单前先向用户确认。

6. **Continue** 到 **Share**。页面上写着 "This connection is only available to you by default. Everyone who gets access will sign in with their own credentials."。**打开最下面的 Share with all Quick users 开关**，然后 **Done**。

   这一步在向导里标成 optional，但它就是"让组织里每个人都能看到"的那一步，不能跳过。

   只想给一部分人用时，不开这个开关，在 **Add people or groups** 里搜索用户或组，角色选 **Can use**（另一个选项是 **Owner**，只给要一起管理这个连接器的管理员）。

   事后修改：连接器详情页 → 菜单（⋮）→ **Share**（[integration-workflows](https://docs.aws.amazon.com/quick/latest/userguide/integration-workflows.html#to-share-integration)）。

**确认共享已经生效**（实测的输出）：

```bash
aws quicksight list-action-connectors --aws-account-id $ACCOUNT --region $REGION \
  --query 'ActionConnectorSummaries[].[ActionConnectorId,Name,Status]' --output text
aws quicksight describe-action-connector-permissions --aws-account-id $ACCOUNT --region $REGION \
  --action-connector-id <连接器 ID> --query 'Permissions[].[Principal,join(`,`,Actions)]' --output text
```

```
arn:aws:quicksight:us-east-1:131166810173:user/default/<创建者>
    quicksight:UpdateActionConnector,quicksight:DescribeActionConnector,quicksight:DescribeActionConnectorPermissions,
    quicksight:DeleteActionConnector,quicksight:UpdateActionConnectorPermissions,quicksight:ListActionConnectors
arn:aws:quicksight:us-east-1:131166810173:namespace-internal/916dcbdd-…
    quicksight:DescribeActionConnector,quicksight:ListActionConnectors
```

第一条是所有者。第二条就是 "Share with all Quick users" 写入的：授给整个 namespace，只有查看和使用。没有第二条，说明开关没有打开。（[ResourcePermission](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_ResourcePermission.html) 文档里写着 "Namespace sharing is not supported for action connectors."，控制台用的是 `namespace-internal` 这种没有文档的主体，所以用控制台的开关来做，不要用 API 自己拼。）

验证环境的两个连接器：

| | agentx.nx.run | scaffold.nx.run |
|---|---|---|
| Name | `Agentx oa-mcp verify` | `Scaffold oa-mcp verify` |
| MCP server endpoint | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx/mcp` | `…/_/connector/scaffold/mcp` |
| Token URL | `…/_/connector/agentx/oauth/token` | `…/_/connector/scaffold/oauth/token` |
| Authorization URL | `…/_/connector/agentx/oauth/authorize` | `…/_/connector/scaffold/oauth/authorize` |
| Client ID / secret | 同一个 `quick-oa-connector` 和同一个密钥 | 同左 |
| 共享 | Everyone in your organization | Share with all Quick users |

**Quick 用到的协议行为和本服务的实现：**

| Quick 的行为（mcp-integration） | 本服务 |
|---|---|
| PKCE S256 加 RFC 8707 资源指示："using Proof Key for Code Exchange (PKCE) with the S256 challenge method and Resource Indicators (RFC 8707)" | 只接受 S256；令牌绑定 `<地址>/mcp` |
| 用 RFC 9728 发现授权服务：未带令牌访问 `/mcp` 得到 401，从 `WWW-Authenticate` 的 `resource_metadata` 取元数据 | 401 里给出完整的元数据 URL；`<地址>/.well-known/oauth-protected-resource/mcp` 返回授权服务地址 |
| 权限范围取自元数据，不取 401 里的 `scope`："AWS Quick does not extract the `scope` parameter from the server's initial 401 `WWW-Authenticate` challenge." | 元数据里有 `scopes_supported: ["oa.read","oa.write"]` |
| 不发自定义请求头："Custom HTTP headers are not supported in MCP operations." | 只用标准的 `Authorization: Bearer` |
| 工具的 `inputSchema` 要符合 JSON Schema Draft 7 及以上 | 工具的 schema 只用 Draft 7 的关键字，`required` 在根上 |
| 每个用户的令牌存在 Quick 的令牌库里，用刷新令牌续期（[quick-action-auth](https://docs.aws.amazon.com/quick/latest/userguide/quick-action-auth.html)） | 访问令牌 1 小时，刷新令牌 30 天，每次使用后轮换 |

## 8. 每个用户：看到连接器，登录一次

共享之后，连接器对组织里的每个用户可见："The **Suggested for you** area contains cloud connectors that have already been set up and shared with you"；"Some connectors are shared with you by your organization."（integrations-connectors）

1. 用户在 **Customize → Connectors** 里找到它，点 **Sign in**；或者直接在对话里用它，Quick 会在对话里显示 "Authorization required to use this connector" 和一个 **Sign in** 按钮（实测）。
2. 浏览器新开标签页到 `https://<OA 域名>/_/mcp/auth?...`，页面只问一句："允许 Amazon Quick 以你的身份使用 <OA 名称>？"
   - 已登录 OA：点 **允许**。
   - 未登录 OA：点允许后页面提示"尚未登录"，点 **去登录** 在新标签页登录，回到原来那一页，它会自动回到确认界面，再点 **允许**。登录用的那个标签页可以直接关掉（单页应用登录后会停在一个"页面不存在"的界面上，不影响结果）。
3. 标签页自动关闭，Quick 显示已连接；如果是在对话里触发的，Quick 会自动重做刚才那次调用（实测）。

用户需要在能访问 OA 的网络里完成这一步（办公网或 VPN）。之后的工具调用由连接器在后台完成，不要求用户在线。每个用户最多安装 100 个连接器（[usage-limits](https://docs.aws.amazon.com/quick/latest/userguide/usage-limits.html)）。

**连接器里的 OA 会话失效时**：工具返回一段说明和一条链接，Quick 把它显示成一个可点的链接。用户打开链接、点 **允许**（没登录就先登录），然后让助手重做刚才的请求即可，**不需要**在 Quick 里重新 Sign in。链接 30 分钟内有效，只能用一次；每次失败的调用都会给一条新链接，用最新的那条。

**在浏览器里退出 OA，不一定让连接器失效**。连接器保存的是用户授权那一刻的会话副本。实测 agentx.nx.run 和 scaffold.nx.run 这类应用，退出登录只清掉浏览器里的本地存储，服务端的令牌仍然有效，所以退出之后连接器照样能以这个用户的身份打开页面。要让连接器停止使用自己的身份，用户让助手调用 `<prefix>_signin`（它会丢掉当前会话），或者管理员按第 10 节的办法清除。服务端会话随退出一起作废的 OA（多数 JSP 系统）则是退出后下一次调用就返回重新授权的链接。

可以发给全员的说明：

> 在 Quick 的 Customize → Connectors 里找到"OA Assistant"，点 Sign in，在打开的页面上点"允许"。之后就可以在对话里让助手查看和操作 OA。如果助手回复会话已结束并给出一个链接，打开链接再点一次"允许"即可。

## 9. 已经验证过的链路

2026-12-02，测试账号，所有者用户，两个连接器。括号里是服务日志里对应的事件。

| 链路 | 结果 |
|---|---|
| 普通用户（READER_PRO）创建连接器 | 被拒绝："Access denied during the operation" |
| 管理员创建：识别 OAuth、填客户端、Sign in、读到 4 个工具、设权限、共享给所有用户 | 通过（`authorize`、`session_captured`、`token_issued`） |
| 对话里调用 `oa_session`、`oa_open`、`oa_browser` | 通过，返回的是该用户看到的页面内容（`tool_call ok=true`） |
| `oa_signin` 丢掉会话 → 下一次调用返回链接 → 打开链接点允许 → 再调用成功 | 通过，Quick 侧没有重新 Sign in |
| 连接器服务重启（内存存储，令牌全部丢失）| Quick 收到 401，用刷新令牌换新令牌失败，在对话里显示 Sign in 按钮；点完自动重做调用 |
| 浏览器里退出 OA 后调用工具 | 仍然成功（见第 8 节的说明） |
| 浏览器未登录时打开重新授权链接 | 提示去登录 → 新标签页登录 → 原页面自动回到确认 → 允许 → 成功 |
| Quick 的客户端标识 | `clientInfo.name` = `Amazon Quick Suite MCP Client`，User-Agent = `Java-http-client/25.0.4.1`（`mcp_client`）；在 `mcpClients: ["Amazon Quick*"]` 的限制下调用正常 |
| 第二个 OA 系统（scaffold.nx.run）| 第一次点允许得到"请求被拒绝"：授权页的 `Referrer-Policy: no-referrer` 让 Chrome 在提交表单时发 `Origin: null`。已修正（页面改用 `same-origin`，提交时以浏览器的 `Sec-Fetch-Site` 为准）。agentx.nx.run 前面的 CloudFront 改写了这个响应头，所以之前没有暴露 |
| 当前镜像（单端口、内置 OAuth 客户端、每次授权一个 UUID、页面保持打开） | 新建 `Agentx oa-mcp verify`：授权后会话标识是随机 UUID；`oa_open` 返回 36 个带引用号的元素；下一次调用 `oa_session` 报告页面仍开在首页，`oa_browser` 按引用号点击后到 `/agents`，`network` 列出 21 个请求，`console` 无报错；5 分钟不用后日志出现 `page_closed`（`reason: idle`） |
| 旧连接器在服务端升级后（Scaffold） | 原来的令牌仍有效，会话已不在：工具返回重新授权链接。浏览器里已退出 Scaffold，授权页显示"尚未登录"，点 **去登录** 在新标签页登录后原页面自动回到确认界面，点 **允许** 后工具恢复 |
| Sync 之后的工具说明 | 在 Scaffold 连接器详情页点 **Sync**，一分钟后页面上的工具说明仍是旧文字。没有查清是延迟还是不更新；要让 Quick 用上新的工具说明，可靠的做法是重建连接器 |

## 10. 日常维护

- **新用户**：共享给所有 Quick 用户之后，新用户不需要管理员做任何事，自己 Sign in 一次。
- **重启连接器服务**：用内存存储时，重启后每个用户都要在 Quick 里重新 Sign in 一次（对话里会出现按钮）。生产环境用 `store.redis`（5.2）。
- **改了服务端的工具**（新增业务动作、改了前缀）：所有者在连接器详情页点 **Sync**。"Custom connectors require the connector owner to trigger a sync manually."（mcp-integration）。Sync 会触发重新授权流程（"Triggering a sync initiates a re-authorization flow."）；Sync 发现的新工具默认关闭，要所有者检查后打开（"New tools that are discovered during an MCP sync are disabled by default"，integrations-connectors）。
- **共享 Agent 或 Flow**：共享 Agent 不带连接器（"Sharing an agent doesn't share its spaces or connectors."，[share-manage-agents](https://docs.aws.amazon.com/quick/latest/userguide/share-manage-agents.html)）。连接器已共享给所有用户，所以对方只需自己 Sign in。
- **轮换密钥**：5.1 的办法，用户不用重新登录。
- **有人离职**：从 Identity Center 里移除后，他进不了 Quick。连接器里保存的 OA 会话要等 OA 侧失效才会自动清除；要立即清除，用他的令牌调用 `DELETE <地址>/api/session`，或清空存储里他的记录。
- **改连接器的地址**：控制台的连接器详情页没有编辑入口（只有 Sync / Share / Sign in / Try it）。实测做法是用下面的命令删除，再按新地址创建并重新共享；每个用户要重新 Sign in。
- **停用**：在 Share 里关掉开关；彻底删除用 `aws quicksight delete-action-connector --action-connector-id <连接器 ID>`（[action-connector-apis](https://docs.aws.amazon.com/quick/latest/userguide/action-connector-apis.html)）。

## 11. 限制和未确认的事项

**Quick 的限制（官方文档）**

- 每个 MCP 服务最多 100 个工具，多出的不注册（mcp-integration）。
- 一次操作固定 5 分钟超时，超时返回 HTTP 424；连接失败不重试（mcp-integration）。实际上本服务更紧：一次工具调用要在 `chrome.opTimeout`（45 秒）内完成，CloudFront 代理路由在 60 秒没有数据时返回 504。
- 不支持 step-up 授权（mcp-integration）。本服务不使用它。
- 经 VPC 连接的自定义 MCP 连接器不支持 Sync（mcp-integration）。本文走公网入口，不受影响。

**还没有确认的**

- 非所有者的用户看到被共享的连接器时的界面（是直接可用，还是要先点一次安装），以及 Always ask 对他们是否弹出确认。需要用第二个账号登录看一次。
- "Share with all Quick users" 没有出现在 AWS 文档里；它写入的 `namespace-internal` 主体也没有文档。
- Quick 的客户端名称 `Amazon Quick Suite MCP Client` 是实测值，没有文档保证不变。
- Quick 刷新令牌时是否带 `resource` 参数。本服务在不带时按当前地址处理。
- 响应大小上限。文档里没有找到；`<prefix>_open` 返回的页面文字由 `browser.maxTextChars` 截断。
- 提升为管理员再撤销之后，订阅是否自动降级。

**出问题时看哪里**

| 现象 | 看什么 |
|---|---|
| 创建时提示 "Access denied during the operation. Please check your permissions" | 当前登录 Quick 的用户不是管理员，见第 3 节 |
| 创建连接器失败 | 第 6 节自检第 4 步；服务日志里的 `authorize_failed`（记录了收到的 `client_id` 和 `redirect_uri`） |
| 某个用户看不到连接器 | 共享开关没开：第 7 节的 `describe-action-connector-permissions` 里没有 `namespace-internal` 那一条 |
| 用户 Sign in 后回到 Quick 报错 | 服务日志里的 `invalid_client`（密钥不对）或 PKCE / `redirect_uri` 不一致 |
| 授权页点允许后显示"请求被拒绝，请从授权页面提交" | 服务日志里的 `approve_refused`，里面有收到的 `origin` 和 `fetch_site`。OA 前面的代理改写了 `Host`，或页面被嵌在别的站点里 |
| 对话里出现 "Authorization required to use this connector" | 令牌失效（服务重启、改过地址、刷新令牌 30 天没用过），点 Sign in |
| 工具返回"session has ended"和一条链接 | 正常情况，见第 8 节 |
| 工具调用 403 `client_not_allowed` | Quick 报的客户端名称和 `mcpClients` 不符：看日志里的 `mcp_client`，改配置 |
| 人多之后会话频繁失效 | 保活跟不上，见 5.2 的容量估算 |
