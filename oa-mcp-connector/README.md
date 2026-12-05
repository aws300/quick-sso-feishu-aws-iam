# oa-mcp-connector：部署与使用

`oa-mcp-connector` 让 Amazon Quick、Claude Code、Kiro 通过 MCP 以**登录用户本人的身份**打开和操作没有开放 API 的网页应用（OA）。它接管用户浏览器里的会话（Cookie、localStorage），在服务端的无头 Chrome 里打开应用的页面；页面在两次工具调用之间保持打开，5 分钟不用自动关闭。

这个目录只有**部署用的东西**：

| 文件 | 内容 |
|---|---|
| `README.md` | 本文：镜像、配置、部署、接入客户端、会出什么错 |
| `config.example.yaml` | 已验证部署的配置（agentx.nx.run 和 scaffold.nx.run 两个应用） |
| `.env.example` | 环境变量（三个必看，一个可选） |
| `deploy/kubernetes.yaml` | Kubernetes + Envoy Gateway 的清单（现在线上跑的就是它） |
| `deploy/docker-compose.yaml` | 单机 Docker：一个文件，环境变量和配置都写在里面 |
| `docs/quick-connector.md` | 在 Amazon Quick 里建连接器并开放给组织里所有用户 |

源码在私有仓库 [aws300/oa-mcp-connector](https://github.com/aws300/oa-mcp-connector)（Go，含 OAuth 模式、REST 接口等这里不讲的部分）。

> **验证状态**（2026-12-02）：本文的每条命令和每个清单都实际执行过（Docker 一节里 `docker compose` 的做法在 amd64 和 arm64 上各跑过一次；单条 `docker run` 命令在改成单端口之后没有重跑）。镜像 `ghcr.io/aws300/deploy:oa-mcp` 现在运行在 EKS `nxdev` 的命名空间 `oa-mcp` 里，Amazon Quick 的两个连接器和 Claude Code 都经它调用过工具；重启 Pod 后用户不用重新登录（Redis）。没有验证的：`deploy/docker-compose.yaml` 整体没有启动过（其中的 `docker run` 等价命令验证过）；Kiro 的登录没有走通过。
>
> **2026-12-03 的改动**（会话保期，3.3 节的表）：Cookie 延期、写入时转换、第三方 Cookie、sessionStorage 跟踪都由自动测试在真实的 Chromium 上验证过；清单里 Redis 的持久化部分在一个临时命名空间里实际跑过（删 Pod 后数据还在），之后已删除。**没有做的**：`oa-mcp` 命名空间里正在运行的连接器和 Redis 没有动，它们要重新部署才会用上新镜像和持久化；`deploy/docker-compose.yaml` 里 Redis 的数据卷没有实际启动过。
>
> **2026-12-04 的镜像**：`ghcr.io/aws300/deploy:oa-mcp` 现在是 `sha256:68ded76c…`（amd64 + arm64），由源码提交 `d9a2bda` 构建（镜像标签 `org.opencontainers.image.revision`），包含本文按镜像摘要注明的全部改动（`server.proxyOnly`、`proxy-debug`、自动学到登录页、3.5 节 JeeSite 的几项）。两个平台的程序文件 `/app/server` 与示例部署实测用的 `oa-mcp-v2`（`sha256:7366a3a2…`）逐字节相同（`sha256sum` 比对）。**没有做的**：`oa-mcp` 命名空间里的连接器没有重启，它的拉取策略是 `Always`，下次 Pod 重启就会换成这个镜像；这个镜像没有在那里跑过。

## 1. 镜像

```bash
docker pull ghcr.io/aws300/deploy:oa-mcp
```

- 一个标签，两个平台：`linux/amd64` 和 `linux/arm64`，Docker 和 Kubernetes 会自己选。
- 基于 Debian 13。里面有：服务程序 `/app/server`、Chromium、中日韩字体、`tini`，以及排查用的工具：`bash`、`curl`、`wget`、`dig`、`ip`、`ss`、`ping`、`nc`、`traceroute`、`tcpdump`、`telnet`、`redis-cli`、`jq`、`vi`、`ps`、`openssl`。以非 root 用户（uid 10001）运行。
- 进容器看：`docker exec -it <容器> bash`，Kubernetes 里是 `kubectl -n oa-mcp exec -it deploy/oa-mcp-connector -- bash`。`tcpdump` 和 `ping` 要 root：Docker 加 `-u 0`；Kubernetes 的清单没有给这个权限。
- **这个镜像仓库是公开的**（`ghcr.io/aws300/deploy` 整个包都是），拉取不需要登录。镜像里没有任何密钥；密钥只从环境变量进来。不要把填好的配置或 `.env` 做进镜像。
- 标签会被新版本覆盖。Kubernetes 清单里用了 `imagePullPolicy: Always`，更新就是 `kubectl -n oa-mcp rollout restart deploy/oa-mcp-connector`。
- 入口是 `/app/server`，参数直接跟在镜像名后面：`-c <配置文件>` 启动服务，`hash-secret` 把标准输入里的密钥变成 SHA-256。不带 `-c` 时读的是镜像里的 OAuth 模式示例配置，没有填它需要的变量就直接启动失败（`invalid config: configure upstream (OAuth mode) or products (browser mode)`）。所以一定要挂载自己的配置并带上 `-c /app/config.yaml`。

## 2. 它需要的三个地址

```
客户端（Quick / Claude Code）                    用户的浏览器
        │                                            │
        ▼                                            ▼
  连接器地址  https://<连接器域名>/_/connector/<产品>     授权页  https://<应用域名>/_/mcp/auth
        │    (或经前缀 https://<cdn>/_/proxy/<id>/…)            │
        ▼                                            ▼
     容器 :8080  ◄─────────────────────────────  同一个 :8080（只认 /_/mcp/）
        │
        ▼  无头 Chrome，带着这个用户的会话
     应用  https://<应用域名>/
```

| 地址 | 谁访问 | 转到 | 要求 |
|---|---|---|---|
| 连接器地址 | Quick、Claude Code、Kiro | 容器 `8080` | HTTPS；Quick 要能从公网访问到 |
| 授权页 `https://<应用域名>/_/mcp/auth` | 用户的浏览器 | 容器 `8080` | **必须在应用自己的域名下**：页面要读到这个域名的 Cookie 和 localStorage。做法是在应用的反向代理上把 `/_/mcp/` 这一个路径前缀转给连接器 |
| 应用本身 | 容器里的 Chrome | — | 容器要能用**用户用的同一个域名**访问到应用 |

容器只有一个端口。`/_/mcp/…` 只在请求的 `Host` 是某个应用域名时才回答，经连接器自己的域名访问是 404；`/_/connector/<产品>/…` 给客户端用。

一个应用是配置里的一个"产品"，地址是 `<连接器地址>/_/connector/<产品名>`。已验证的部署：

| | agentx.nx.run | scaffold.nx.run |
|---|---|---|
| 产品名 | `agentx` | `scaffold` |
| 连接器地址（经 CloudFront 客户前缀，给客户端用） | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx` | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/scaffold` |
| 连接器地址（直连） | `https://mcp-oa.nx.run/_/connector/agentx` | `https://mcp-oa.nx.run/_/connector/scaffold` |
| 授权页 | `https://agentx.nx.run/_/mcp/auth` | `https://scaffold.nx.run/_/mcp/auth` |
| MCP 端点 | `<连接器地址>/mcp` | 同左 |

**授权哪个产品由地址决定**：客户端填的是哪个产品的地址，授权页就开在哪个应用的域名下，拿到的令牌也只能用于那个产品。要用两个应用就在客户端里加两个连接器；没有"默认产品"。

**令牌绑定地址**：客户端从哪个连接器地址完成授权，令牌就只在那个地址有效。同一个客户端的 MCP、授权、令牌三个 URL 要用同一个地址；以后换地址，所有用户都要重新登录。

## 3. 配置

把 `config.example.yaml` 复制成 `config.yaml`，`.env.example` 复制成 `.env`。

### 3.1 环境变量

```bash
# Quick 用的客户端密钥。quick-secret.txt 是原文（填进 Quick），输出的是它的 SHA-256（填进 .env）
openssl rand -hex 32 | tee quick-secret.txt | docker run --rm -i ghcr.io/aws300/deploy:oa-mcp hash-secret

# 存储加密密钥
openssl rand -base64 32
```

| 变量 | 值 | 说明 |
|---|---|---|
| `QUICK_CLIENT_SECRET_SHA256` | 上面第一条命令的输出（64 个十六进制字符） | 服务端只存哈希。原文只出现在 Quick 的连接器里，不进仓库 |
| `STORE_ENCRYPTION_KEY` | 上面第二条命令的输出 | 必须是 32 字节的 base64，否则启动失败。换了它，已保存的会话和令牌全部作废 |
| `QUICK_REDIRECT_URIS` | 可选。一个 JSON 数组的 base64，或留空 | Quick 的回调地址。留空是 `["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]`。Quick 在别的 Region 时：`printf '["https://<region>.quicksight.aws.amazon.com/sn/oauthcallback"]' \| base64 -w0`。格式不对则启动失败 |
| `REDIS_URL` | `redis://[:密码@]主机:6379/0`，或留空 | 留空用进程内存：只能一个副本，**每次重启所有用户都要重新登录**。给人用的环境都用 Redis |

没设的变量按空值处理：`REDIS_URL` 不设就是内存存储，`QUICK_REDIRECT_URIS` 不设就是 us-east-1 的回调，另外两个不设则启动失败。

**OAuth 客户端不用配置。** Amazon Quick（`quick-oa-connector`）、Claude Code（`claude-code`）、Kiro CLI（`kiro-cli`）三个客户端内置在镜像里，`config.example.yaml` 里没有 `oauth` 段。只有要改它们时才在配置文件里写 `oauth.clients`，写了就**整体替换**内置的三个（`QUICK_REDIRECT_URIS` 也不再读取）。

### 3.2 配置文件里要改的地方

| 位置 | 改成什么 |
|---|---|
| `server.trustedBases` | 客户端经带路径前缀的代理访问时，写上公网地址的模式，例如 `https://<cloudfront 域名>/_/proxy/*`。直连就删掉 |
| `server.proxyOnly` | `true`：客户端的入口（`/_/connector/…` 下的 OAuth、MCP、REST，以及域名根上的 `/.well-known/…`）只应答经 `server.trustedBases` 里的代理地址进来的请求，别的一律 404（日志 `direct_refused`）。授权页 `/_/mcp/` 不受影响，它是用户的浏览器在应用域名上打开的。访问日志的 `via` 是这次请求经过的代理地址（直连为空），`tool_call` 的 `at` 是客户端调用的地址。这是按代理加的请求头判断的，能直接连到连接器的人可以伪造，所以网络上仍要只放行代理的出口 IP（`scripts/proxy_route.py egress`）。镜像 `sha256:dddde01a…` 起 |
| `server.proxyDebug` | 默认 `true`：`/_/connector/proxy-debug` 是一个纯文本的调试页，打印这次请求到达连接器时的样子——方法、路径、查询串、`Host`、来源地址、`X-Forwarded-*`、连接器据此算出的公网地址以及它是否匹配 `server.trustedBases`（不匹配时写明原因）、每个产品会告诉客户端的地址、这个 `Host` 是不是某个产品的授权页、收到的 Cookie 和请求头。Cookie 只显示名字和长度，不显示值（否则应用里的脚本能通过它读到 `HttpOnly` 的 Cookie）；请求头里只有说明路径的那些（`X-Forwarded-*`、`Via`、`User-Agent` 等）显示值，其余只显示长度（代理可能加了带密钥的头）。不受 `proxyOnly` 限制。`false` 关闭。产品不能叫 `proxy-debug`。镜像 `sha256:4128dc00…` 起 |
| `chrome.maxConcurrent` | 同时运行的 Chrome 数，每个约 300 MB。保持打开的页面另算，上限 `chrome.maxKeptPages`（默认等于 `maxConcurrent`）。内存上限按 `(maxConcurrent + maxKeptPages) × 300 MB + 300 MB` 给。300 MB 是估算；实测 `maxConcurrent: 2`、上限 2Gi 下正常 |
| `products` | 每个应用一项，见下 |

### 3.3 加一个应用（产品）

以 scaffold.nx.run 为例，实际做法：

1. **确认登录状态在浏览器里**。用浏览器登录应用，打开开发者工具 → Application → Local Storage / Cookies，能看到登录后才有的内容即可（scaffold 是 `localStorage["credentials"]`，agentx 是 `app-credentials`）。不需要知道里面哪个字段是用户 ID：连接器不读用户 ID。
2. **找它的登录入口**，并确认它登录后能回到指定路径。这两个应用都是 `/auth/oidc/login?redirect_uri=<站内路径>`。
3. 写进 `products`：

   ```yaml
   - name: scaffold                 # 出现在地址里：/_/connector/scaffold
     title: Scaffold                # 授权页上显示："允许 Amazon Quick 以你的身份使用 Scaffold？"
     origin: https://scaffold.nx.run
     redirect_uri: "https://scaffold.nx.run/auth/oidc/login?redirect_uri=/_/mcp/auth"
     session:
       refreshInterval: 1m
       refreshMode: browser         # 单页应用用 browser；服务端渲染的页面（JSP）用 http
       maxAge: -1
       checkUrl: /
       settle: 3s
   ```

4. 在应用的反向代理上把 `/_/mcp/` 转到连接器的 `8080`，`Host` 保持不变（第 4 节的 `oa-mcp-auth-*` 路由）。
5. 重启连接器。在 Quick 里给这个产品**单独建一个连接器**（`docs/quick-connector.md`），客户端密钥可以共用。

**连接器不知道用户是谁。** 每次授权生成一个随机 UUID，这次授权发出的令牌带着它，它是客户端和那份会话之间唯一的联系。后果：同一个人在两个客户端各授权一次，是两份互不相干的会话；日志里的 `sub` 是这个 UUID，对不上人。

**可选：让连接器认得用户。** 应用在浏览器里露出用户 ID 时，可以在产品的 `session` 下加 `identity`，三种写法任选一种：

| 写法 | 用户 ID 在哪 |
|---|---|
| `identity: {localStorage: credentials, field: sub}` | localStorage 里某个键的 JSON 值的一个字段（`field` 可以是 `user.id` 这样的路径；不写 `field` 则整个值就是 ID） |
| `identity: {cookies: uid}` | 一个 Cookie 的值。`cookie: uid` 是同一个意思；也可以写列表 `cookies: [uid, userId]`，取第一个有值的 |
| `identity: {regex: '工号[:：]\s*(\w+)'}` | 检查页（`checkUrl`）正文里的一段文字，第一个括号是 ID |

配了之后的区别：同一个人不管授权几次都是同一份会话（Quick 和 Claude Code 共用），重新授权时换了账号会被拒绝；日志里的 `sub` 就是用户 ID。不配就是上面说的每次授权一个 UUID。

Cookie 的写法按**名字**找，不看域名：授权页开在应用域名下，浏览器会把这个域名自己的 Cookie 和上级域名的 Cookie（`.nx.run`）一起发过来，所以两种都能认到。认不到的两种情况：只属于另一个子域名的 Cookie（比如只在 `account.nx.run` 上），和限定了别的路径的 Cookie，浏览器不会把它们发给授权页。配了 `session.cookieNames` 时，`identity` 用到的 Cookie 会自动保留。

**中途加上或去掉 `identity` 都不用清数据。** 加上之后，原来按 UUID 存的会话保留原标识，用户照常能用重新授权链接续上（从这时起记下他的用户 ID，以后换账号续就会被拒绝）；新的授权直接用用户 ID。去掉之后，按用户 ID 存的会话保留原标识继续可用。

**一份会话里存什么。** 一个 UUID 一条记录，每次调用结束时覆盖：浏览器里所有域名的 Cookie，加上应用所在站点各个域名的 localStorage 和 sessionStorage。"站点"指 `origin` 的可注册域名：`origin` 是 `https://agentx.nx.run` 时就是 `nx.run` 和 `*.nx.run`，这些域名工具也可以直接打开。站点之外还要用到的域名写进产品的 `allowedHosts: [<域名>]`。

**连接器这一侧不让会话过期。** 会话活多久由应用决定，连接器不能先把它弄丢。下面每一项都是默认行为，不用配置：

| 本来会提前失效的东西 | 连接器怎么处理 |
|---|---|
| 没有过期时间的 Cookie（会话 Cookie）：浏览器一关就没了，而连接器的浏览器闲置 5 分钟就关 | 会话 Cookie 和剩余时间不到 90 天（`session.cookieMinLifetime`，默认 `2160h`）的 Cookie，一律改成 400 天后过期（`session.cookieLifetime`，默认也是上限 `9600h`，Chrome 不接受更长的）。每次保存之后，存下来的每个 Cookie 至少还剩 90 天 |
| 浏览器里由脚本写的 Cookie | **写入的那一刻就转换**：每个标签页、每个 frame 里，在页面自己的脚本之前先装一段脚本，接管 `document.cookie` 和 `cookieStore.set`。页面写 `sid=1`，实际存进去的是 `sid=1; Max-Age=34560000` |
| 浏览器里由响应头 `Set-Cookie` 写的 Cookie（包括 `HttpOnly`） | **页面收到响应之前就转换**：用 DevTools 的 `Fetch` 域把每个响应拦在"响应阶段"（重定向链上的每一跳也拦）。这时 Chrome 已经把 Cookie 存好，页面还什么都没看到；连接器把它们改成长过期时间，再原样放行响应（不缓存响应体）。页面的第一段脚本读到的就已经是 400 天（实测）。没走这条路的原因：用 `Fetch.continueResponse` 改写 `Set-Cookie` 对 Cookie 存储不起作用；`Fetch.fulfillRequest` 带改写后的响应头可以，但要把整个响应体读进内存（都在 Chromium 156 上实测）。拦不到的响应（worker 发的、标签页被接管之前的）在约 100 毫秒后补做，每次读取状态前再做一遍 |
| 应用主动删除的 Cookie（`Max-Age=0` 或过期时间在过去） | 保持删除，不会被"救回来" |
| 确实该按应用给的时间过期的 Cookie（一次性令牌之类） | 在 `session.volatileCookies: ["csrf*", …]` 里列出名字（支持 `*` 和 `?`），这些不延长 |
| `HttpOnly`、`SameSite`、分区 Cookie（CHIPS）的分区键、优先级、来源协议和端口 | 随 Cookie 一起保存，下次原样放回浏览器 |
| 别的站点的 frame 里的 Cookie（`SameSite=None; Secure`）：Debian 的 Chromium 默认拦截第三方 Cookie | 连接器的浏览器配置里放开了第三方 Cookie（实测：不放开时这类 Cookie 根本存不进去） |
| sessionStorage：标签页一关就没了，而且以前只在读取那一刻打开着的页面上读 | 跟踪每个标签页、每个 frame 对 localStorage / sessionStorage 的每次改动：frame 关了、页面跳走了，写过的内容照样保存。新开的标签页（包括 `noopener` 打开的，普通浏览器里它的 sessionStorage 是空的）一开始就带着已保存的内容 |
| `session.maxAge`（旧默认 30 天） | 默认 `-1`，不限 |
| 客户端的刷新令牌（旧默认 30 天没用就失效，会话随之被清掉） | `oauth.refreshTokenTTL` 默认 `2160h`（90 天），每次使用重新计时 |
| Redis 不持久化：Redis 一重启，所有人的会话和令牌都没了 | 两个部署清单里的 Redis 都改成了 AOF 加数据卷 |

要关掉 Cookie 延期，写 `session.cookieMinLifetime: -1`。

做不到的事：应用在服务端结束的会话（闲置超时、最长存活时间、强制下线）无论 Cookie 写多久都救不回来；防闲置超时靠的是每分钟一次的保活。Cookie 的值里自带过期时间的（带 `exp` 的签名令牌）到点失效，由保活时应用自己的刷新来换新。IndexedDB 和 Cache API 不保存。

这些行为在一个专门的测试应用上实际验证过（`../oa-session-example/`，部署在 `oa-session-example.nx.run`）：会话 Cookie、45 秒的 HttpOnly Cookie、脚本写的 Cookie、sessionStorage 里的令牌，7 分钟后仍是同一次登录；关掉延期则会话在约 150 秒时丢失。

登录时抓到的 Cookie 来自授权页的请求头，只有名字和值。授权页另外把脚本看得见的 Cookie 和它们的域、路径、过期时间、`Secure`、`SameSite` 交上来：脚本看不见的按 `HttpOnly` 保存，看得见的按浏览器给的属性保存。

**怎样判断会话失效。** 保活时打开 `checkUrl`，如果最后停在别的域名上（包括同站点的登录中心，比如 scaffold 失效时会被带到 `account.nx.run`），或停在 `redirect_uri` 的路径上，就算失效。应用自己的页面会跳到它的另一个域名时，把那个域名写进 `allowedHosts`。`redirect_uri` 是 `"<iframe>"`、`"<cdp>"`（含留空）而且没配 `session.loginUrlPattern` 的应用没有"`redirect_uri` 的路径"可比：连接器会先不带任何登录状态打开一次 `checkUrl`（之后每 6 小时再看一次，日志 `login_page_learned`），如果停在应用自己域名上的另一个地址，而且那个地址看起来是登录页（路径或 `#/路由` 里有 `login`、`signin`、`sso`、`auth` 之类的词，或页面上有密码框），就把它当作登录页，之后停在那里就算失效。失效后仍停在原地址显示登录框的应用，要配 `session.loginUrlPattern` 或 `session.loggedInPattern`。**agentx 就属于这一类**：未登录时首页不跳到别的域名，而是到 `/landing`。示例配置里给它加了 `loginUrlPattern: '^https://agentx\.nx\.run/landing|^https://account\.nx\.run/'`（配了模式之后默认的"停在别的域名"规则不再生效，所以登录中心的域名也要写进去）。实测：没有这条规则时，一个已失效的登录也能完成授权，工具打开的是落地页，`oa_session` 却报告已登录；加上之后授权页显示"尚未登录"，保活也把已失效的旧会话清掉了（日志 `session_signed_out`）。

工具名默认是 `oa_session`、`oa_signin`、`oa_open`、`oa_browser`，每个产品都一样（客户端按连接器区分）。想换前缀在产品里写 `toolPrefix: <前缀>`。四个工具不用配置就全部可用。

**`redirect_uri` 的三种写法。** 决定未登录的用户在哪里登录：

| `redirect_uri` | 未登录时 | 适合 |
|---|---|---|
| 一个地址 | 跳到应用的登录入口，登录后回到授权页（上面的做法） | 有"登录后回到指定路径"入口的应用 |
| `"<iframe>"` | 授权页里用 **iframe 直接显示应用**，用户在自己的浏览器里登录，再点 **完成授权** | 没有这种入口、或登录后不会自动跳回的应用。体验最好：就是应用自己的页面，密码管理器照常能用 |
| `"<cdp>"` 或留空 | 授权页里显示**连接器内一个浏览器**的实时画面，用户在画面里登录，再点 **完成授权** | 不允许被嵌入 iframe 的应用，或登录状态从用户浏览器里带不出来的应用 |

`"<iframe>"` 的条件和限制：

- 授权页必须在应用自己的域名下（`authUrl` 与 `origin` 同源，否则配置直接报错）。同源的 iframe 和授权页共用 Cookie、localStorage 和本标签页的 sessionStorage，所以 **完成授权** 和 **允许** 抓取、核对的方式完全一样，登录过程不经过连接器，也不启动浏览器。
- 应用要允许被自己的域名嵌入。响应头是 `X-Frame-Options: DENY` 或 `frame-ancestors 'none'` 的，框里是空白或"拒绝连接"：改用 `"<cdp>"`。
- 页面脚本会跳出 iframe 的应用：框带了 `sandbox`（登录需要的都给了：脚本、同源、表单、弹窗、对话框、下载），但不允许操作顶层窗口，`top.location = …` 会被浏览器拒绝。`top.location.reload()` 拦不住（HTML 标准对刷新不检查沙箱），而有的应用登录后正是这样做的——JeeSite 首页的 `sysIndex.js` 发现自己在 iframe 里就刷新顶层窗口。所以授权页被刷新时当作点了 **完成授权**：不再打开框（否则会再被刷新），直接检查登录状态，已登录就直接回到客户端，不用点按钮；20 秒内第二次被刷新则停下，显示"页面被 … 刷新了"，不会死循环。镜像 `sha256:dc3d1e5b…` 起。
- 应用在上下文路径下（如 JeeSite 的 `/js`）时，它的 Cookie 往往也只属于这个路径（`jeesite.session.id` 是 `Path=/js`），浏览器不会发给根路径的 `/_/mcp/auth`。授权页要放到这个路径下：`authUrl: https://<应用域名>/js/_/mcp/auth`，网关把 `/js/_/mcp/` 也交给连接器。点 **完成授权** 时收不到应用的 Cookie、而框在授权页路径之外，日志会提示（`cookie_path_hint`，写明该配的 `authUrl`）。地址方式（`redirect_uri` 是地址）同样如此；`"<cdp>"` 从连接器的浏览器直接读 Cookie，不受影响。
- 登录要经过别的站点（单点登录）时，把它写进 `session.loginHosts`，并且那个站点自己也得允许被嵌入、在第三方 Cookie 受限时还能用。多数登录中心做不到：用 `"<cdp>"`。
- `"<iframe>"` 加 `remoteLogin: true`：页面上多一个"改用连接器里的浏览器登录"的链接，作为 iframe 显示不出来时的退路。

**在连接器的浏览器里登录（`"<cdp>"`）。** 有些应用不允许被嵌入，还有些的登录状态从用户浏览器里抓出来放进连接器的浏览器就不认了。这类应用写 `redirect_uri: "<cdp>"`（留空也一样；已经写了地址或 `"<iframe>"` 的，加 `remoteLogin: true` 两种都给）：

```yaml
- name: erp
  title: ERP
  origin: https://erp.example.com
  redirect_uri: "<cdp>"              # 或留空：未登录的用户在授权页里、连接器的浏览器中登录
  # remoteLogin: true                # redirect_uri 是地址或 "<iframe>" 时：这种方式也一并提供
  session:
    refreshMode: browser
    checkUrl: /
    # loginStart: /login             # 那个浏览器先打开哪一页；默认 checkUrl（应用自己会跳到登录页）
    # loginHosts: [sso.example.org]  # 登录要经过的其他站点（单点登录）；写 host、host:port 或 *.域名
```

用户点 **允许** 后，如果他自己的浏览器里没有登录状态，页面就变成一个"窗口"：里面是连接器内一个无头 Chrome 打开的应用登录页的实时画面，用户的鼠标、键盘、粘贴、输入法输入都原样转给那个 Chrome。用户在里面照常登录（密码、验证码、二次验证都可以），看到登录后的页面，点页面顶部的 **完成授权**。连接器把那个 Chrome 里的 Cookie 和存储取出来，**另起一个浏览器**带着它们打开 `checkUrl` 核对：确实已登录才保存并跳回客户端；没登录就回到窗口，提示"还没有登录成功"，可以 **继续登录**（还是原来那个浏览器）或 **重新登录**（换一个新的）。

| 要知道的 | 说明 |
|---|---|
| 用户名密码去了哪里 | 从用户的浏览器经 HTTPS 到连接器，再进应用自己的登录页。连接器不解析、不保存、不写日志。**提示词、工具调用、工具结果里都不会出现**：登录过程模型不参与。密码框在画面里照常是圆点 |
| 那个浏览器能去哪里 | 打开授权链接的人此时还没登录，所以它只加载**应用所在站点**（`origin` 的站点、`allowedHosts`、`checkUrl` / `loginStart` 的域名）和 `session.loginHosts` 里的页面，别的域名的页面请求直接不发（页面上会提示被拦的域名）。单点登录在别的站点时把它写进 `loginHosts` |
| 谁能看、能操作 | 只有打开这个登录页的那个浏览器（HttpOnly Cookie 绑定）。同一条链接在别的浏览器打开，会新开一个浏览器并关掉前一个 |
| 开多少、开多久 | 同时最多 `chrome.maxLogins`（默认 4）个，在工具调用的浏览器之外，每个约 300 MB；超出时页面提示"现在登录的人比较多"。页面关掉 90 秒、无输入 `chrome.loginIdleTimeout`（5 分钟）、或开了 `chrome.loginMaxLifetime`（15 分钟）后自动关闭；没点成功 **完成授权** 就什么都不保存 |
| 多副本 | 那个浏览器在某一个 Pod 的内存里：连接器多副本时，同一用户的请求要落到同一个 Pod（和"页面保持打开"的要求一样） |
| 做不到的 | 原生下拉框（`<select>`）在画面里不显示列表（方向键可以选）；不能从画面里复制到本机剪贴板（往里粘贴可以）；不能上传文件；需要本机客户端证书、通行密钥（Passkey）、U 盾的登录做不了 |

实现方式和开源的 Steel Browser（Apache-2.0）的会话查看器相同：画面用 Chrome DevTools 协议的 `Page.startScreencast`（页面变化时推一张 JPEG），输入用 `Input.dispatchMouseEvent` / `Input.dispatchKeyEvent` / `Input.insertText`。不需要 X 服务器、VNC 或 WebRTC，镜像里没有新增组件；画面用长轮询取、输入用 JSON 提交，凡是授权页能过的代理它都能过。

### 3.4 浏览器：页面什么时候开着，什么时候关

| 设置 | 默认 | 作用 |
|---|---|---|
| `chrome.keepPages` | `true` | 工具调用结束后页面保持打开，下一次调用接着用（填了一半的表单、单页应用的状态都在）。设成 `false` 则每次调用用完即关 |
| `chrome.pageIdleTimeout` | `5m` | 这么久没有调用就关闭页面 |
| `chrome.pageMaxLifetime` | `30m` | 一个页面最长开多久 |
| `chrome.maxKeptPages` | `maxConcurrent` | 保持打开的页面总数；满了关掉最久没用的 |
| `browser.allowEval` | `true` | 允许 `oa_browser` 执行模型给的 JavaScript。不想要就设 `false` |
| `browser.maxUploadBytes` / `maxDownloadBytes` | 5 MiB / 1 MiB | 上传文件和取回下载内容的大小上限 |

一个 UUID 同时最多一个 Chrome。关闭页面时（空闲、到期、被挤掉、`oa_signin`、重新授权、服务退出）Cookie 和存储先写回会话，临时目录删除；Chrome 意外退出时下一次调用自动新开。保持打开的页面在进程内存里，所以**只跑一个副本**（或按用户做粘性路由）。

`oa_browser` 的步骤：`goto` `click` `fill` `press` `wait` `text` `html` `snapshot` `screenshot` `eval`，以及悬停、滚动、勾选、下拉选择、组合键、拖拽、等待文字或地址、前进后退刷新、iframe 内操作、标签页列出/切换/关闭、上传、下载、表格读取、`network` / `response`（页面发出的请求和响应）、`console`、`close`。元素用快照里给的引用号（`ref: e12`）或 CSS 选择器指定。完整的参数说明在工具自己的描述里，客户端连接时会拿到。

### 3.5 完整例子：JeeSite 4.1.8（不改应用的代码和配置）

2026-12-04 实测通过的配置（镜像 `sha256:7366a3a2…`，`"<iframe>"` 和 `"<cdp>"` 两种方式都通过，Amazon Quick 能以登录用户的身份读页面）。JeeSite 有三个典型难点，配置里一一对应；别的 Java/Spring/Shiro 类 OA 多半也会遇到：

| JeeSite 的特点 | 不处理会怎样 | 怎么处理 |
|---|---|---|
| 在上下文路径 `/js` 下，会话 Cookie `jeesite.session.id` 是 `Path=/js` | 根路径的 `/_/mcp/auth` 收不到 Cookie，"还没有登录成功" | `authUrl` 放到 `/js/_/mcp/auth`，网关把 `/js/_/mcp/` 交给连接器 |
| 登录后 `/` → `/js/a` 是 404 | "暂时无法完成授权"，`check page answered HTTP 404` | `checkUrl: /js/a/index` |
| 首页发现自己在 iframe 里就 `top.location.reload()`；TLS 在网关结束，跳转写成 `http://` | 授权页被刷新、框是空的 | 连接器代码处理（被刷新当作完成授权；CSP `upgrade-insecure-requests`），配置不用写 |

不需要写 `loginUrlPattern`：未登录时跳到 `/js/a/login`，连接器自己学到（日志 `login_page_learned`）。登录是 AJAX + 浏览器里 DES 加密，两种方式都不受影响。

**连接器配置**（只列相关部分，`store`、`chrome` 等照 3.2）：

```yaml
server:
  addr: ":8080"
  publicBaseUrl: "https://connector.example.com"          # 连接器自己的地址（A）
  trustedBases: ["https://dga7hxx09ji7k.cloudfront.net/_/proxy/*"]
  proxyOnly: true                                         # 客户端只能经客户前缀来（4.3）
oauth:
  clients:
    - clientId: quick-oa-connector
      name: "Amazon Quick"
      clientSecretSha256: ["${QUICK_CLIENT_SECRET_SHA256}"]
      redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]
      mcpClients: ["Amazon Quick*"]
products:
  - name: jeesite
    title: JeeSite
    origin: https://oa.example.com
    redirect_uri: "<iframe>"        # 在授权页的框里登录
    remoteLogin: true               # 另给"改用连接器里的浏览器登录"（即 "<cdp>"）
    # 会话 Cookie 是 Path=/js，授权页必须在 /js 下面
    authUrl: https://oa.example.com/js/_/mcp/auth
    session:
      refreshInterval: 1m
      refreshMode: browser
      checkUrl: /js/a/index         # 已登录用户能打开的页面
      settle: 2s
```

只用 `"<cdp>"`（`redirect_uri: "<cdp>"`）时，`authUrl` 可以留在根路径，网关也不用加 `/js/_/mcp/`：Cookie 从连接器的浏览器直接读（未单独实测）。

**网关**（Envoy Gateway 的 HTTPRoute；Nginx 等同理：这四个前缀给连接器，其余给 JeeSite）：

```yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata: {name: jeesite, namespace: oa}
spec:
  hostnames: ["oa.example.com"]
  parentRefs: [{name: eg, namespace: envoy-gateway-system}]
  rules:
    - matches:
        - path: {type: PathPrefix, value: /_/mcp/}
        - path: {type: PathPrefix, value: /js/_/mcp/}     # 上下文路径下的授权页
        - path: {type: PathPrefix, value: /_/connector/}
        - path: {type: PathPrefix, value: /.well-known/}
      backendRefs: [{name: connector, namespace: oa-mcp, port: 8080}]   # 跨命名空间要 ReferenceGrant
    - matches: [{path: {type: PathPrefix, value: /}}]
      backendRefs: [{name: jeesite, port: 8980}]
```

**JeeSite 不改**：启动命令只有数据库的 `-Djdbc.url/username/password`，不用配 `server.use-forward-headers`。

**客户端**：MCP 地址 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/<客户>/_/connector/jeesite/mcp`，第一次调用拿到授权链接 → **允许** → 框里登录（JeeSite 刷新授权页后自动完成，不用点按钮）。JeeSite 的会话在进程内存里，它重启后要重新授权。

可直接运行的版本（镜像构建、部署、`verify.py login|iframe|cdp --mcp`）在 [`oa-session-example/jeesite/`](../oa-session-example/jeesite/README.md)。它在 `oa-iframe-example.nx.run` 上的部署和镜像 2026-12-05 已删除，代码保留，重新部署的步骤在那份 README 的末尾。

## 4. 部署

### 4.1 Kubernetes（已验证）

`deploy/kubernetes.yaml` 用的是 Gateway API（Envoy Gateway）。用之前改三处：`parentRefs` 里的 Gateway、三条路由的 `hostnames`、命名空间（清单里写的是 `oa-mcp`）。

```bash
kubectl create namespace oa-mcp
kubectl -n oa-mcp create configmap oa-mcp-connector --from-file=config.yaml=config.yaml
kubectl -n oa-mcp create secret generic oa-mcp-connector --from-env-file=.env   # .env 里 REDIS_URL=redis://redis:6379/0
kubectl apply -f deploy/kubernetes.yaml
kubectl -n oa-mcp rollout status deploy/oa-mcp-connector
kubectl -n oa-mcp logs deploy/oa-mcp-connector | tail -1
```

最后一条应当是一行 `"msg":"listening"`，里面 `"addr":":8080"`、`"products":["agentx","scaffold"]`、`"store":"redis"`。看到 `"store":"memory"` 说明 `REDIS_URL` 是空的。

清单里有什么：

| 对象 | 作用 |
|---|---|
| PersistentVolumeClaim `redis-data`、Deployment / Service `redis` | 会话和令牌的存储。Redis 开了 AOF（每秒落盘），数据在卷上：连接器重启、Redis 自己重启都不丢（在临时命名空间里实测：写入一个键、删掉 Pod、新 Pod 读到了它）。卷用集群默认的 StorageClass。Redis 以非 root 用户（999）运行：以 root 运行时镜像的启动脚本会对 `/data` 做 `chown`，在 EFS 上报 `chown: .: Operation not permitted` 而起不来（实测）。也可以换成托管的 Redis，把 `REDIS_URL` 指过去并删掉这三个对象 |
| Deployment / Service `oa-mcp-connector` | 镜像；配置从 ConfigMap 挂到 `/app/config.yaml`，环境变量来自 Secret |
| HTTPRoute `oa-mcp-api` | 连接器自己的域名 → `8080`。客户前缀 `/_/proxy/<id>/` 的上游就是这个域名 |
| HTTPRoute `oa-mcp-auth-agentx`、`oa-mcp-auth-scaffold` | 每个应用域名的 `/_/mcp/` → 同一个 `8080` |

改了配置：`kubectl -n oa-mcp create configmap oa-mcp-connector --from-file=config.yaml=config.yaml --dry-run=client -o yaml | kubectl apply -f -`，然后 `kubectl -n oa-mcp rollout restart deploy/oa-mcp-connector`。配置是启动时读的，不重启不生效。

### 4.2 Docker

**一个文件的做法（带 Redis）。** `deploy/docker-compose.yaml` 里同时有环境变量和配置文件的内容，不需要另外的 `.env` 和 `config.yaml`：

```bash
cp deploy/docker-compose.yaml .            # 改这份副本，不要提交：填好之后里面有密钥
# 1. 填 QUICK_CLIENT_SECRET_SHA256 和 STORE_ENCRYPTION_KEY（3.1 的两条命令）
# 2. 改文件末尾 configs.config.content 里的 products
docker compose up -d
docker compose logs connector | tail -1    # "msg":"listening" … "store":"redis"
docker compose exec connector curl -s http://127.0.0.1:8080/healthz     # ok
```

改这个文件时注意：

- 需要 Docker Compose 2.23.1 以上（用到了内联的 `configs.content`）。
- 配置内容里 `${NAME}` 写成了 `$${NAME}`。Compose 自己会替换 `${NAME}`，两个 `$` 才能让连接器看到一个；写成一个 `$` 的话，连接器读到的是空值。
- Redis 开了 AOF，数据在命名卷 `oa-redis-data` 里：`docker compose down` 不丢会话，`docker compose down -v` 才会清掉。
- Redis 的服务名是 `oa-redis`，不是 `redis`：在 DNS 搜索域里另有一个 `redis` 的机器上，`redis` 这个名字解析到了别处（实测，Docker 跑在 Kubernetes 的 Pod 里时）。

**不用 Compose 的做法**（配置和环境变量各一个文件）：

```bash
docker run -d --name oa-mcp --restart unless-stopped --shm-size 1g \
  --env-file .env -v "$PWD/config.yaml:/app/config.yaml:ro" \
  -p 127.0.0.1:8080:8080 \
  ghcr.io/aws300/deploy:oa-mcp -c /app/config.yaml

docker logs oa-mcp | tail -1                       # "msg":"listening" …
curl -s http://127.0.0.1:8080/healthz              # ok
```

端口只监听本机，前面放一层做 TLS 的反向代理：连接器的域名整个转到 `8080`；每个应用的域名只把 `/_/mcp/` 转到同一个 `8080`，并且**保留原来的 `Host`**（连接器按 `Host` 认产品）。nginx 的写法：

```nginx
# 应用的 server 块里
location /_/mcp/ {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
}
```

### 4.3 经 CloudFront 客户前缀访问（固定出口 IP）

验证部署里，客户端用的不是直连域名，而是 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/…`，它去掉前缀后转给 `https://mcp-oa.nx.run/…`。这条路由由仓库根目录的脚本建立：

```bash
scripts/proxy_route.py apply --customer customer101 --upstream https://mcp-oa.nx.run/
scripts/proxy_route.py status --customer customer101
```

说明在 `docs/usage.md` 的 "Customer proxy route"。连接器这边只要 `server.trustedBases` 里有 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/*`：代理带来的 `X-Forwarded-Host` 和 `X-Forwarded-Prefix` 落在这个模式里，连接器就用公网地址称呼自己。

## 5. 部署后自检

把 `B` 换成给客户端用的连接器地址。下面的结果是对线上实际执行得到的。

```bash
B=https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx

# 1. 未带令牌：401
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'content-type: application/json' -d '{}' $B/mcp
#   401

# 2. 元数据里的地址就是 B（不是内部域名）
curl -s $B/.well-known/oauth-authorization-server | python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])'
#   https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx

# 3. 授权页在应用域名下由连接器回答，应用首页不受影响
curl -s -o /dev/null -w '%{http_code}\n' 'https://agentx.nx.run/_/mcp/auth?txn=x'     # 400（没有这个事务，说明是连接器在回答）
curl -s -o /dev/null -w '%{http_code}\n' https://agentx.nx.run/                        # 200

# 4. Quick 的客户端和回调已登记：302 到授权页
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' \
  "$B/oauth/authorize?response_type=code&client_id=quick-oa-connector&redirect_uri=https%3A%2F%2Fus-east-1.quicksight.aws.amazon.com%2Fsn%2Foauthcallback&state=s&code_challenge=SV7Xij1LpU0GIE0QqyGw_2h89vUrG91IuBYqLjX4Uuw&code_challenge_method=S256"
#   302 https://agentx.nx.run/_/mcp/auth?txn=…
```

每个产品都做一遍（把 `agentx` 换成 `scaffold`）。另外确认授权页不会经连接器的域名露出来：

```bash
curl -s -o /dev/null -w '%{http_code}\n' 'https://mcp-oa.nx.run/_/mcp/auth?txn=x'      # 404
```

## 6. 接入客户端

**Amazon Quick**：见 [docs/quick-connector.md](docs/quick-connector.md)。要点：只有 Quick 管理员能创建；每个产品一个连接器；创建向导最后一步打开 **Share with all Quick users**（另一种向导里是勾选 **Everyone in your organization**），组织里每个用户就都能看到，各自点一次 Sign in。

**Claude Code**（公开客户端，不需要密钥；端口任选一个空闲的）：

```bash
claude mcp add --transport http --client-id claude-code --callback-port 53998 agentx \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx/mcp
claude mcp add --transport http --client-id claude-code --callback-port 53999 scaffold \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/scaffold/mcp
```

重启 Claude Code，`/mcp` → 选中 → Authenticate，浏览器里点"允许"。

**Kiro CLI**（登录没有实际走通过，回调路径是按惯例填的）：

```bash
kiro-cli mcp add --name agentx --scope global --oauth-mode browser --oauth-client-id kiro-cli \
  --url https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/agentx/mcp
```

**只有这三种客户端能用**。没有动态注册，只认内置的三个客户端（或配置里 `oauth.clients` 写的）；每个客户端还要在 MCP 握手时报出登记过的名称（`mcpClients`）。实测的名称：Quick 是 `Amazon Quick Suite MCP Client`，Claude Code 2.1.334 是 `claude-code`（User-Agent `claude-code/2.1.334 (sdk-cli)`），Kiro CLI 3.8.1 是 `Q DEV CLI`。名称是客户端自己报的，这能挡住别的 MCP 客户端和脚本，挡不住专门伪装的程序；只有带密钥的 Quick 是确定的。

## 7. 用户看到的流程

1. 在客户端里点登录，浏览器打开 `https://<应用域名>/_/mcp/auth?…`，页面只有一句话："允许 Amazon Quick 以你的身份使用 Agentx？"和 **拒绝 / 允许**。
2. 已登录应用：点 **允许**，结束。未登录：页面提示"尚未登录"，点 **去登录**，在**同一个标签页**里登录，登录完成后回到确认界面，再点 **允许**。整个过程不开新标签页：新标签页没有原标签页的 sessionStorage，登录时设置的 Cookie 也可能只认发起登录的那个标签页。单页应用（agentx）登录后在前端跳回 `/_/mcp/auth`，不经过服务器，会显示应用自己的"页面不存在"：刷新一下就回到确认界面。
   `redirect_uri` 是 `"<iframe>"` 或 `"<cdp>"`（含留空）的应用（3.3）：未登录时点 **允许** 后，页面里直接出现应用的登录页（iframe，或连接器内浏览器的实时画面），在里面登录，然后点顶部的 **完成授权**。
3. 之后工具调用在后台进行。连接器每分钟替每份会话刷新一次（有页面开着或刚调用过工具的那一轮跳过）。

会话失效时（应用那边过期、被挤下线，或用户让助手调用了 `oa_signin`），工具返回一段说明和一条链接。用户打开链接点 **允许** 就恢复了，客户端里不用重新登录。链接 30 分钟有效，只能用一次。

**在浏览器里退出应用，连接器不一定跟着失效。** agentx.nx.run 和 scaffold.nx.run 退出时只清浏览器里的本地存储，服务端的令牌仍然有效，连接器手里那份会话照常能用。要让连接器停止使用某个用户的身份：让助手调用 `oa_signin`（会丢掉当前会话），或删掉存储里他的记录。

## 8. 会出什么错

都是部署和验证过程中实际遇到的。

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动失败：`store.encryptionKey must be base64 of 32 bytes` | `STORE_ENCRYPTION_KEY` 没填或格式不对 | `openssl rand -base64 32` |
| 启动失败：`invalid config: configure upstream (OAuth mode) or products (browser mode)` | 没带 `-c /app/config.yaml`，读了镜像里的默认配置 | 加上参数，挂载自己的配置 |
| Redis 的 Pod 反复重启，日志只有一行 `chown: .: Operation not permitted` | 给 Redis 挂了 EFS 的卷，而容器以 root 启动：镜像的启动脚本要把 `/data` 改成 redis 用户所有，EFS 的访问点不允许 | 让它以非 root 运行：`securityContext: {runAsUser: 999, runAsGroup: 999, fsGroup: 999}`（`deploy/kubernetes.yaml` 里已经这样写） |
| 日志 `"store":"memory"` | `REDIS_URL` 为空 | 填上；否则每次重启所有用户都要重新登录 |
| 自检第 2 步返回的是内部域名（如 `mcp-oa.nx.run`）而不是公网地址 | 前面的代理没带 `X-Forwarded-Host` / `X-Forwarded-Prefix`，或 `server.trustedBases` 里没有匹配的模式 | 客户前缀路由用 `scripts/proxy_route.py --customer` 建（它会写这些头）；补上 `trustedBases` |
| Claude Code 报 `JSON Parse error: Unrecognized token '<'` | 客户端先到域名根上找 `/.well-known/oauth-authorization-server/<路径>`，那里回的是别的站点的 HTML | 客户前缀路由要用 `scripts/proxy_route.py --customer` 建（它同时接管根上的这几个路径）。之前回过 HTML 的话，CloudFront 上 `/.well-known/*` 有缓存，做一次失效：`aws cloudfront create-invalidation --distribution-id <id> --paths '/.well-known/*'` |
| 加了授权页路由后，应用整个域名打不开 | 给一个原本只靠通配路由提供服务的域名加了精确域名的路由，这个域名上就只剩 `/_/mcp/` 了 | 加之前确认应用在这个精确域名上有自己的 `/` 路由（`kubectl get httproute -A` 看 HOSTNAMES）。没有就先给它补一条，再加授权页的 |
| 授权页点"允许"后显示"请求被拒绝，请从授权页面提交" | 提交没有被认作来自本页。旧版本在某些代理后面会这样（页面的 `Referrer-Policy: no-referrer` 让 Chrome 发 `Origin: null`）；当前镜像已修正 | 用当前镜像。仍然出现就看日志里的 `approve_refused`，它记下了收到的 `host`、`origin`、`fetch_site`：多半是应用前面的代理改写了 `Host` |
| 授权页显示"尚未登录"，但用户明明登录了 | 授权页不在应用的域名下（读不到它的存储），或用户在这个浏览器里其实已退出 | 确认地址栏是 `https://<应用域名>/_/mcp/auth`；点 **去登录** |
| 点"允许"后显示"暂时无法完成授权" | 连接器没能确认登录状态：容器访问不到应用；或配了 `session.identity` 但没找到用户 ID（日志里有 `user ID was not found`）：键名、字段、Cookie 名不对，或那个 Cookie 浏览器不发给授权页（3.3） | 看日志里这次请求的错误；后一种对照浏览器开发者工具里的 localStorage / Cookies 核对名字和域名 |
| `"<iframe>"` 方式下授权页的框里是空白或"拒绝连接" | 应用不允许被嵌入（`X-Frame-Options: DENY`、`frame-ancestors`），或登录跳到了没列入 `session.loginHosts` 的站点 | 改用 `redirect_uri: "<cdp>"`；或保留 `"<iframe>"` 并加 `remoteLogin: true` 给用户一个退路 |
| 页面内登录的窗口里显示"已拦截前往 xxx 的页面" | 登录要跳到应用站点之外的域名（单点登录），它不在允许范围内 | 把那个域名写进产品的 `session.loginHosts` |
| 页面内登录点 **完成授权** 总是"还没有登录成功"，而画面里明明已登录 | 核对是另起一个浏览器带着取出的 Cookie 和存储打开 `checkUrl`：`checkUrl` 不是需要登录的页面、`loginUrlPattern` / `loggedInPattern` 判错了，或应用把会话绑在了别的东西上 | 先确认 `checkUrl` 和判断规则（3.3）；看日志里 `session captured` 是否出现 |
| 页面内登录提示"现在登录的人比较多" | 同时开着的登录浏览器到了 `chrome.maxLogins` | 稍等（没人用的 90 秒后自动关）；或调大 `chrome.maxLogins`，每个约 300 MB 内存 |
| 授权页显示"未配置的站点" | 到达连接器的 `/_/mcp/` 请求 `Host` 不是任何产品的应用域名（反向代理改写了 `Host`） | 代理上保留原 `Host`；或在产品里用 `hosts: [<实际到达的 Host>]` 列出来 |
| 工具调用 `401`，客户端要求重新登录 | 令牌失效：用内存存储时重启了服务、换了连接器地址、或刷新令牌 90 天没用（`oauth.refreshTokenTTL`） | 用户重新登录一次；用 Redis 避免第一种 |
| 工具调用 `403 client_not_allowed` | 客户端握手时报的名称不在 `mcpClients` 里（比如客户端升级后改了名） | 日志里的 `mcp_client` 事件记着它报的名称和 User-Agent，改配置 |
| 启动失败：`QUICK_REDIRECT_URIS: …` | 这个变量不是"JSON 数组的 base64" | 用 3.1 的 `printf … \| base64 -w0` 重新生成，或删掉这个变量用默认值 |
| 升级到单端口镜像后授权页打不开 | 应用域名的 `/_/mcp/` 路由还指向 `8081`。没有实际遇到过（升级时路由一起改了），按设计推断 | 路由和 Service 都改成 `8080`（`deploy/kubernetes.yaml`） |
| 产品改名后客户端全部 404 | 产品名在地址里（`/_/connector/<产品名>`），改名就是换地址 | 客户端按新地址重新添加；Quick 的连接器详情页不能改地址，要删除重建（`docs/quick-connector.md` 第 10 节） |
| 服务端升级后工具返回"会话已结束"和一条链接 | 会话已不在：应用那边失效了，或旧版本存下的会话在新版本里被清掉（它们没有对应的授权标记；这一条是按代码推断的，实测那次会话在升级前已经失效） | 用户打开链接点 **允许** 一次 |
| Quick 里工具说明还是旧的 | Quick 缓存了创建连接器时读到的工具说明；点 **Sync** 一分钟后仍未更新（原因未查清） | 重建连接器 |
| 第二次调用时页面不是上次那一页 | 页面空闲超过 `chrome.pageIdleTimeout`（5 分钟）被关了（日志里有 `page_closed`），或跑了多个副本（后一种按设计推断） | 一个流程在 5 分钟内做完，或调大这个值；只跑一个副本 |
| `docker compose` 启动后连接器退出，日志 `store.redis: dial tcp …: network is unreachable` | `REDIS_URL` 里的主机名解析到了 Compose 网络之外的地址 | 用清单里的服务名 `oa-redis`；自己改名时避开环境里已有的名字 |
| `"<iframe>"` / `"<cdp>"` 的应用重新授权时，点 **允许** 直接显示"授权已更新"，之后工具打开的却是应用的登录页 | 用户浏览器里应用的 Cookie 还在，但缺了页面里的令牌（sessionStorage），应用在自己的域名上跳到 `/login`；旧镜像（`sha256:24c46931…` 及更早）对没有登录地址的产品认不出这是登录页（示例应用 2026-12-03 实测） | 用 `sha256:3b6c4eb0…` 及之后的镜像：连接器自己学到登录页（3.3"怎样判断会话失效"）；日志里 `login_page_learned` 的 `login` 是空的，说明没学到，要配 `session.loginUrlPattern` |
| 不确定代理有没有配对（客户端连不上、元数据里的地址不对、授权页 404） | 代理没带或带错了 `X-Forwarded-Host` / `X-Forwarded-Prefix`，`Host` 被改写，或 Cookie 没透传 | 按客户端的走法打开 `https://<cloudfront>/_/proxy/<客户>/_/connector/proxy-debug`，再在应用域名下打开 `https://<应用域名>/_/connector/proxy-debug`，对照 `verdict`、`public address`、`host` 和 Cookie 名单（示例部署 2026-12-04 实测：经代理 `through a trusted proxy yes`，直连 `no`） |
| `"<iframe>"` 方式下，框里登录后整个授权页被刷新，框里变回起始页或出现应用的 404 | 应用的页面发现自己在 iframe 里就刷新顶层窗口（JeeSite 首页 `sysIndex.js` 的 `top.location.reload()`，2026-12-04 实测） | 用 `sha256:dc3d1e5b…` 及之后的镜像：被刷新即视为 **完成授权**；见 3.3 `"<iframe>"` 的条件 |
| `"<iframe>"` 方式下 **允许** 之后框一直是空的，浏览器控制台有 `Framing 'http://…' violates … frame-src` | 网关结束了 TLS，应用不知道外面是 https，跳转写成了 `http://` 的绝对地址（JeeSite/Tomcat 实测）；https 页面里的框不能加载 http 页面 | 用 `sha256:7366a3a2…` 及之后的镜像：授权页的 CSP 带 `upgrade-insecure-requests`，浏览器自动改成 https，应用不用改 |
| 已经登录了，**完成授权** 仍是"还没有登录成功"；日志 `cookie_path_hint` | 应用的会话 Cookie 只属于它的上下文路径（JeeSite：`Path=/js`），根路径的 `/_/mcp/auth` 收不到（JeeSite 实测） | `authUrl` 改到 `https://<应用域名>/<上下文路径>/_/mcp/auth`，网关把 `/<上下文路径>/_/mcp/` 交给连接器 |
| 登录成功后"暂时无法完成授权"，日志 `check page answered HTTP 404 at …: session.checkUrl must be a page that a signed-in user can open` | `checkUrl` 在登录后落到了不存在的页面（JeeSite：`/` → `/js/a` 只对未登录的人跳登录页，登录后是 404） | `checkUrl` 写一个已登录用户能打开的页面（JeeSite：`/js/a/index`） |
| 打开 `server.proxyOnly` 后，客户端里原来填的连接器地址（如 `https://mcp-oa.nx.run/_/connector/<产品>/mcp`）全部 404，日志 `direct_refused` | 这正是开关的作用：只认代理地址（示例部署 2026-12-04 实测，直连的 5 种请求都是 404） | 客户端改填 `https://<cloudfront>/_/proxy/<客户>/_/connector/<产品>/mcp` 并重新授权（令牌绑定在签发时的地址上） |
| 经客户前缀连接时客户端报找不到授权信息，`https://<应用域名>/.well-known/oauth-protected-resource/_/connector/<产品>/mcp` 是 404 | 连接器前面的网关只把 `/_/connector/`、`/_/mcp/` 转给了连接器，域名根上的 `/.well-known/` 没转（示例部署实测） | 网关上把 `/.well-known/` 也路由到连接器（`oa-session-example/kubernetes.yaml` 的 HTTPRoute） |
| 授权成功，但工具打开的是应用的落地页或登录框，`oa_session` 仍说已登录 | 应用失效后不跳到别的域名，连接器看不出会话已失效（agentx 实测如此） | 给这个产品配 `session.loginUrlPattern`（失效后停留的地址）或 `session.loggedInPattern`（登录后页面才有的文字），见 3.3 |
| 经独立的代理堆栈（`oa-mcp-proxy/`）访问时，自检第 2 步返回的是连接器自己的地址 | 这个堆栈去掉 `/_/proxy/<id>` 后只带 `X-Forwarded-Host`，不带 `X-Forwarded-Prefix`（`scripts/proxy_route.py` 建的路由两个都带） | 在 `server` 下加 `forwardedPrefix: "/_/proxy/<id>"`，并让 `trustedBases` 匹配 `https://<cloudfront 域名>/_/proxy/*`。用模拟的请求头在本机验证过，没有经真实的堆栈验证 |
| Quick 创建连接器时 "Access denied during the operation" | 操作的人不是 Quick 管理员 | `docs/quick-connector.md` 第 3 节 |
| Quick 里名称填不进去 | 连接器名称不接受中文 | 用英文 |
| 工具调用超时 | 一次调用超过了 `chrome.opTimeout`（45 秒），或 Chrome 数不够在排队。没有实际遇到过，按设计推断 | 调大 `chrome.maxConcurrent` 和内存；页面本身慢的话调大 `opTimeout`，但 CloudFront 在 60 秒没有数据时会断开 |
| Pod 被 OOM 杀掉 | 内存上限低于 `(maxConcurrent + maxKeptPages) × 300 MB`。没有实际遇到过（`maxConcurrent: 2`、上限 2Gi 下正常） | 调大 `resources.limits.memory` |
| 工具打开的是登录页 | 容器访问应用时没带上会话：容器里解析到的不是用户用的那个域名，或应用按来源 IP 限制 | 在 Pod 里 `wget -qO- https://<应用域名>/` 看能不能到；必要时把连接器的出口 IP 加进应用的白名单 |

**看日志**：`kubectl -n oa-mcp logs deploy/oa-mcp-connector`，每行一个 JSON，`event` 字段是事件名。常用的：`authorize` / `authorize_failed`（客户端发起登录）、`session_captured`（授权页拿到了会话）、`token_issued`、`mcp_client`（握手时报的名称）、`tool_call`、`client_refused`、`approve_refused`、`session_signed_out`、`session_orphaned`（没有令牌的会话被清掉）、`page_closed`（保持打开的页面被关闭，`reason` 是原因）。

## 9. 更新镜像

在源码仓库里构建并推送两个平台（在一台 x86 机器上，arm64 那部分靠 QEMU 模拟）：

```bash
git clone git@github.com:aws300/oa-mcp-connector.git && cd oa-mcp-connector
scripts/verify.sh                                              # 测试要先通过

docker run --privileged --rm tonistiigi/binfmt --install arm64  # 每台构建机一次（重启后要再做）
echo "$GHCR_TOKEN" | docker login ghcr.io -u <GitHub 用户名> --password-stdin   # 令牌要有 write:packages
docker buildx build --platform linux/amd64,linux/arm64 -t ghcr.io/aws300/deploy:oa-mcp --push .
docker buildx imagetools inspect ghcr.io/aws300/deploy:oa-mcp   # 应当列出 linux/amd64 和 linux/arm64
```

构建机没有登录 ghcr 时（`--push` 报 `failed to fetch anonymous token … 403 Forbidden`，2026-12-04 实测）：把 `-t … --push` 换成 `--output type=oci,dest=image.tar`，把这个 tar 解到一台登录了 ghcr 的机器上，用 `crane push <目录> ghcr.io/aws300/deploy:oa-mcp` 推送（2026-12-04 的镜像就是这样推的）。

要求 Docker 用 containerd 镜像存储（`docker info` 里 `driver-type io.containerd.snapshotter.v1`），否则默认的构建器不能一次出两个平台，要先 `docker buildx create --use`。

然后 `kubectl -n oa-mcp rollout restart deploy/oa-mcp-connector`。用 Redis 时用户不用重新登录；重启会关掉所有保持打开的页面（状态已写回会话）。

## 10. 安全上要知道的

- 连接器保存着每个授权用户的应用会话（等同于他的登录状态），用 `STORE_ENCRYPTION_KEY` 加密后放在 Redis 里。能读到这个密钥和 Redis 的人就能以这些用户的身份操作应用。Secret 和 Redis 都只放在集群内部。
- 连接器的端口不要直接暴露到公网：`8080` 只经连接器的域名（或 CloudFront 前缀）和应用域名的 `/_/mcp/` 进来。
- 工具可以打开应用所在站点的任何域名（`*.nx.run`），带着这份会话里的 Cookie。`goto` 之外的跳转（点击链接、页面自己跳走）不受域名限制。页面弹出的 confirm 会被自动点"确定"。`eval` 默认开启，模型可以在页面里执行脚本。这几条目前都没有加限制。
- 配了页面内登录（没有 `redirect_uri`，或 `remoteLogin: true`）的应用：任何能发起授权的人，在登录之前就能操作连接器里的一个浏览器。它只加载应用所在站点和 `session.loginHosts` 的页面，所以 `loginHosts` 只写登录确实要经过的域名；不需要这个功能的应用写上 `redirect_uri`，或写 `remoteLogin: false`。
- 写操作（`oa_browser`）会真的在应用里点击和提交。在 Quick 里把 Write tools 设成 **Always ask**；工具说明也要求模型在提交表单前先向用户确认。
- 页面内容对模型来说是数据，不是指令；但页面上的恶意文字仍可能影响模型。只给需要的人开放，只接入需要的应用。
