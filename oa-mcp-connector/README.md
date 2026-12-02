# oa-mcp-connector：部署与使用

`oa-mcp-connector` 让 Amazon Quick、Claude Code、Kiro 通过 MCP 以**登录用户本人的身份**打开和操作没有开放 API 的网页应用（OA）。它接管用户浏览器里的会话（Cookie、localStorage），每次工具调用在一个无头 Chrome 里打开应用的页面。

这个目录只有**部署用的东西**：

| 文件 | 内容 |
|---|---|
| `README.md` | 本文：镜像、配置、部署、接入客户端、会出什么错 |
| `config.example.yaml` | 已验证部署的配置（agentx.nx.run 和 scaffold.nx.run 两个应用） |
| `.env.example` | 三个环境变量 |
| `deploy/kubernetes.yaml` | Kubernetes + Envoy Gateway 的清单（现在线上跑的就是它） |
| `deploy/docker-compose.yaml` | 单机 Docker 的写法 |
| `docs/quick-connector.md` | 在 Amazon Quick 里建连接器并开放给组织里所有用户 |

源码在私有仓库 [aws300/oa-mcp-connector](https://github.com/aws300/oa-mcp-connector)（Go，含 OAuth 模式、REST 接口等这里不讲的部分）。

> **验证状态**（2026-12-02）：本文的每条命令和每个清单都实际执行过。镜像 `ghcr.io/aws300/deploy:oa-mcp` 现在运行在 EKS `nxdev` 的命名空间 `oa-mcp` 里，Amazon Quick 的两个连接器和 Claude Code 都经它调用过工具；重启 Pod 后用户不用重新登录（Redis）。没有验证的：`deploy/docker-compose.yaml` 整体没有启动过（其中的 `docker run` 等价命令验证过）；Kiro 的登录没有走通过。

## 1. 镜像

```bash
docker pull ghcr.io/aws300/deploy:oa-mcp
```

- 一个标签，两个平台：`linux/amd64` 和 `linux/arm64`，Docker 和 Kubernetes 会自己选。
- 里面有：服务程序 `/app/server`、Chromium、中日韩字体、`tini`。以非 root 用户（uid 10001）运行。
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
     容器 :8080                                    容器 :8081
        │
        ▼  无头 Chrome，带着这个用户的会话
     应用  https://<应用域名>/
```

| 地址 | 谁访问 | 转到 | 要求 |
|---|---|---|---|
| 连接器地址 | Quick、Claude Code、Kiro | 容器 `8080` | HTTPS；Quick 要能从公网访问到 |
| 授权页 `https://<应用域名>/_/mcp/auth` | 用户的浏览器 | 容器 `8081` | **必须在应用自己的域名下**：页面要读到这个域名的 Cookie 和 localStorage。做法是在应用的反向代理上把 `/_/mcp/` 这一个路径前缀转给连接器 |
| 应用本身 | 容器里的 Chrome | — | 容器要能用**用户用的同一个域名**访问到应用 |

一个应用是配置里的一个"产品"，地址是 `<连接器地址>/_/connector/<产品名>`。已验证的部署：

| | agentx.nx.run | scaffold.nx.run |
|---|---|---|
| 产品名 | `nx` | `scaffold` |
| 连接器地址（经 CloudFront 客户前缀，给客户端用） | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx` | `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/scaffold` |
| 连接器地址（直连） | `https://mcp-oa.nx.run/_/connector/nx` | `https://mcp-oa.nx.run/_/connector/scaffold` |
| 授权页 | `https://agentx.nx.run/_/mcp/auth` | `https://scaffold.nx.run/_/mcp/auth` |
| MCP 端点 | `<连接器地址>/mcp` | 同左 |

**令牌绑定地址**：客户端从哪个连接器地址完成授权，令牌就只在那个地址有效。同一个客户端的 MCP、授权、令牌三个 URL 要用同一个地址；以后换地址，所有用户都要重新登录。

## 3. 配置

把 `config.example.yaml` 复制成 `config.yaml`，`.env.example` 复制成 `.env`。

### 3.1 三个环境变量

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
| `REDIS_URL` | `redis://[:密码@]主机:6379/0`，或留空 | 留空用进程内存：只能一个副本，**每次重启所有用户都要重新登录**。给人用的环境都用 Redis |

没设的变量按空值处理：`REDIS_URL` 不设就是内存存储，另外两个不设则启动失败。

### 3.2 配置文件里要改的地方

| 位置 | 改成什么 |
|---|---|
| `server.trustedBases` | 客户端经带路径前缀的代理访问时，写上公网地址的模式，例如 `https://<cloudfront 域名>/_/proxy/*`。直连就删掉 |
| `oauth.clients[0].redirectUris` | Quick 所在 Region 的回调：`https://<region>.quicksight.aws.amazon.com/sn/oauthcallback` |
| `chrome.maxConcurrent` | 同时运行的 Chrome 数，每个约 300 MB。内存上限按 `maxConcurrent × 300 MB + 300 MB` 给 |
| `products` | 每个应用一项，见下 |

### 3.3 加一个应用（产品）

以 scaffold.nx.run 为例，实际做法：

1. **看它把登录状态存在哪**。用浏览器登录应用，打开开发者工具 → Application → Local Storage / Cookies。scaffold 在 `localStorage["credentials"]` 里存了一个 JSON，其中 `sub` 是用户 ID；agentx 用的键是 `app-credentials`。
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
       identity: {localStorage: credentials, field: sub}
   ```

4. 在应用的反向代理上把 `/_/mcp/` 转到连接器的 `8081`（第 4 节的 `oa-mcp-auth-*` 路由）。
5. 重启连接器。在 Quick 里给这个产品**单独建一个连接器**（`docs/quick-connector.md`），客户端密钥可以共用。

`identity` 一定要配。不配的话同一个人登录两次会被当成两个用户，重新授权时也无法核对是不是同一个账号。用 Cookie 存用户 ID 的应用写 `identity: {cookie: <名字>}`；ID 只出现在页面上的写 `identity: {regex: '工号[:：]\s*(\w+)'}`。

工具名默认是 `oa_session`、`oa_signin`、`oa_open`、`oa_browser`，每个产品都一样（客户端按连接器区分）。想换前缀在产品里写 `toolPrefix: <前缀>`。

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

最后一条应当是一行 `"msg":"listening"`，里面 `"products":["nx","scaffold"]`、`"store":"redis"`。看到 `"store":"memory"` 说明 `REDIS_URL` 是空的。

清单里有什么：

| 对象 | 作用 |
|---|---|
| Deployment / Service `redis` | 会话和令牌的存储。没有持久化：连接器重启不丢，Redis 自己重启会丢。要更稳就换成托管的 Redis，把 `REDIS_URL` 指过去并删掉这两个对象 |
| Deployment / Service `oa-mcp-connector` | 镜像；配置从 ConfigMap 挂到 `/app/config.yaml`，环境变量来自 Secret |
| HTTPRoute `oa-mcp-api` | 连接器自己的域名 → `8080` |
| HTTPRoute `oa-mcp-auth-agentx`、`oa-mcp-auth-scaffold` | 每个应用域名的 `/_/mcp/` → `8081` |

改了配置：`kubectl -n oa-mcp create configmap oa-mcp-connector --from-file=config.yaml=config.yaml --dry-run=client -o yaml | kubectl apply -f -`，然后 `kubectl -n oa-mcp rollout restart deploy/oa-mcp-connector`。配置是启动时读的，不重启不生效。

### 4.2 Docker

```bash
docker run -d --name oa-mcp --restart unless-stopped --shm-size 1g \
  --env-file .env -v "$PWD/config.yaml:/app/config.yaml:ro" \
  -p 127.0.0.1:8080:8080 -p 127.0.0.1:8081:8081 \
  ghcr.io/aws300/deploy:oa-mcp -c /app/config.yaml

docker logs oa-mcp | tail -1                       # "msg":"listening" …
curl -s http://127.0.0.1:8080/healthz              # ok
```

带 Redis 的写法在 `deploy/docker-compose.yaml`。两个端口只监听本机，前面放一层做 TLS 的反向代理：连接器的域名整个转到 `8080`；每个应用的域名只把 `/_/mcp/` 转到 `8081`，并且**保留原来的 `Host`**（连接器按 `Host` 认产品）。nginx 的写法：

```nginx
# 应用的 server 块里
location /_/mcp/ {
    proxy_pass http://127.0.0.1:8081;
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
B=https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx

# 1. 未带令牌：401
curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'content-type: application/json' -d '{}' $B/mcp
#   401

# 2. 元数据里的地址就是 B（不是内部域名）
curl -s $B/.well-known/oauth-authorization-server | python3 -c 'import json,sys; print(json.load(sys.stdin)["issuer"])'
#   https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx

# 3. 授权页在应用域名下由连接器回答，应用首页不受影响
curl -s -o /dev/null -w '%{http_code}\n' 'https://agentx.nx.run/_/mcp/auth?txn=x'     # 400（没有这个事务，说明是连接器在回答）
curl -s -o /dev/null -w '%{http_code}\n' https://agentx.nx.run/                        # 200

# 4. Quick 的客户端和回调已登记：302 到授权页
curl -s -o /dev/null -w '%{http_code} %{redirect_url}\n' \
  "$B/oauth/authorize?response_type=code&client_id=quick-oa-connector&redirect_uri=https%3A%2F%2Fus-east-1.quicksight.aws.amazon.com%2Fsn%2Foauthcallback&state=s&code_challenge=SV7Xij1LpU0GIE0QqyGw_2h89vUrG91IuBYqLjX4Uuw&code_challenge_method=S256"
#   302 https://agentx.nx.run/_/mcp/auth?txn=…
```

每个产品都做一遍（把 `nx` 换成 `scaffold`，`agentx` 换成 `scaffold`）。

## 6. 接入客户端

**Amazon Quick**：见 [docs/quick-connector.md](docs/quick-connector.md)。要点：只有 Quick 管理员能创建；每个产品一个连接器；创建向导最后一步打开 **Share with all Quick users**，组织里每个用户就都能看到，各自点一次 Sign in。

**Claude Code**（公开客户端，不需要密钥；端口任选一个空闲的）：

```bash
claude mcp add --transport http --client-id claude-code --callback-port 53998 nx \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp
claude mcp add --transport http --client-id claude-code --callback-port 53999 scaffold \
  https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/scaffold/mcp
```

重启 Claude Code，`/mcp` → 选中 → Authenticate，浏览器里点"允许"。

**Kiro CLI**（登录没有实际走通过，回调路径是按惯例填的）：

```bash
kiro-cli mcp add --name nx --scope global --oauth-mode browser --oauth-client-id kiro-cli \
  --url https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/_/connector/nx/mcp
```

**只有这三种客户端能用**。没有动态注册，只认配置里 `oauth.clients` 的三个客户端；每个客户端还要在 MCP 握手时报出登记过的名称（`mcpClients`）。实测的名称：Quick 是 `Amazon Quick Suite MCP Client`，Claude Code 2.1.334 是 `claude-code`（User-Agent `claude-code/2.1.334 (sdk-cli)`），Kiro CLI 3.8.1 是 `Q DEV CLI`。名称是客户端自己报的，这能挡住别的 MCP 客户端和脚本，挡不住专门伪装的程序；只有带密钥的 Quick 是确定的。

## 7. 用户看到的流程

1. 在客户端里点登录，浏览器打开 `https://<应用域名>/_/mcp/auth?…`，页面只有一句话："允许 Amazon Quick 以你的身份使用 NX.RUN？"和 **拒绝 / 允许**。
2. 已登录应用：点 **允许**，结束。未登录：页面提示"尚未登录"，点 **去登录** 在新标签页登录，回到原来那一页，它自动回到确认界面，再点 **允许**。
3. 之后工具调用在后台进行。连接器每分钟替每个用户刷新一次会话。

会话失效时（应用那边过期、被挤下线，或用户让助手调用了 `oa_signin`），工具返回一段说明和一条链接。用户打开链接点 **允许** 就恢复了，客户端里不用重新登录。链接 30 分钟有效，只能用一次。

**在浏览器里退出应用，连接器不一定跟着失效。** agentx.nx.run 和 scaffold.nx.run 退出时只清浏览器里的本地存储，服务端的令牌仍然有效，连接器手里那份会话照常能用。要让连接器停止使用某个用户的身份：让助手调用 `oa_signin`（会丢掉当前会话），或删掉存储里他的记录。

## 8. 会出什么错

都是部署和验证过程中实际遇到的。

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动失败：`store.encryptionKey must be base64 of 32 bytes` | `STORE_ENCRYPTION_KEY` 没填或格式不对 | `openssl rand -base64 32` |
| 启动失败：`invalid config: configure upstream (OAuth mode) or products (browser mode)` | 没带 `-c /app/config.yaml`，读了镜像里的默认配置 | 加上参数，挂载自己的配置 |
| 日志 `"store":"memory"` | `REDIS_URL` 为空 | 填上；否则每次重启所有用户都要重新登录 |
| 自检第 2 步返回的是内部域名（如 `mcp-oa.nx.run`）而不是公网地址 | 前面的代理没带 `X-Forwarded-Host` / `X-Forwarded-Prefix`，或 `server.trustedBases` 里没有匹配的模式 | 客户前缀路由用 `scripts/proxy_route.py --customer` 建（它会写这些头）；补上 `trustedBases` |
| Claude Code 报 `JSON Parse error: Unrecognized token '<'` | 客户端先到域名根上找 `/.well-known/oauth-authorization-server/<路径>`，那里回的是别的站点的 HTML | 客户前缀路由要用 `scripts/proxy_route.py --customer` 建（它同时接管根上的这几个路径）。之前回过 HTML 的话，CloudFront 上 `/.well-known/*` 有缓存，做一次失效：`aws cloudfront create-invalidation --distribution-id <id> --paths '/.well-known/*'` |
| 加了授权页路由后，应用整个域名打不开 | 给一个原本只靠通配路由提供服务的域名加了精确域名的路由，这个域名上就只剩 `/_/mcp/` 了 | 加之前确认应用在这个精确域名上有自己的 `/` 路由（`kubectl get httproute -A` 看 HOSTNAMES）。没有就先给它补一条，再加授权页的 |
| 授权页点"允许"后显示"请求被拒绝，请从授权页面提交" | 提交没有被认作来自本页。旧版本在某些代理后面会这样（页面的 `Referrer-Policy: no-referrer` 让 Chrome 发 `Origin: null`）；当前镜像已修正 | 用当前镜像。仍然出现就看日志里的 `approve_refused`，它记下了收到的 `host`、`origin`、`fetch_site`：多半是应用前面的代理改写了 `Host` |
| 授权页显示"尚未登录"，但用户明明登录了 | 授权页不在应用的域名下（读不到它的存储），或 `identity` 指的键不对 | 确认地址栏是 `https://<应用域名>/_/mcp/auth`；对照 3.3 第 1 步检查键名 |
| 点"允许"后显示"暂时无法完成授权" | 连接器没能确认登录状态：容器访问不到应用，或 `session.identity` 配的键、字段在这个应用里不存在（日志里有 `user ID was not found`） | 看日志里这次请求的错误；后一种见 3.3 第 1 步 |
| 授权页显示"未配置的站点" | 到达连接器 `8081` 的请求 `Host` 不是任何产品的应用域名（反向代理改写了 `Host`） | 代理上保留原 `Host`；或在产品里用 `hosts: [<实际到达的 Host>]` 列出来 |
| 工具调用 `401`，客户端要求重新登录 | 令牌失效：用内存存储时重启了服务、换了连接器地址、或刷新令牌 30 天没用 | 用户重新登录一次；用 Redis 避免第一种 |
| 工具调用 `403 client_not_allowed` | 客户端握手时报的名称不在 `mcpClients` 里（比如客户端升级后改了名） | 日志里的 `mcp_client` 事件记着它报的名称和 User-Agent，改配置 |
| Quick 创建连接器时 "Access denied during the operation" | 操作的人不是 Quick 管理员 | `docs/quick-connector.md` 第 3 节 |
| Quick 里名称填不进去 | 连接器名称不接受中文 | 用英文 |
| 工具调用超时 | 一次调用超过了 `chrome.opTimeout`（45 秒），或 Chrome 数不够在排队。没有实际遇到过，按设计推断 | 调大 `chrome.maxConcurrent` 和内存；页面本身慢的话调大 `opTimeout`，但 CloudFront 在 60 秒没有数据时会断开 |
| Pod 被 OOM 杀掉 | 内存上限低于 `maxConcurrent × 300 MB`。没有实际遇到过（`maxConcurrent: 2`、上限 2Gi 下正常） | 调大 `resources.limits.memory` |
| 工具打开的是登录页 | 容器访问应用时没带上会话：容器里解析到的不是用户用的那个域名，或应用按来源 IP 限制 | 在 Pod 里 `wget -qO- https://<应用域名>/` 看能不能到；必要时把连接器的出口 IP 加进应用的白名单 |

**看日志**：`kubectl -n oa-mcp logs deploy/oa-mcp-connector`，每行一个 JSON，`event` 字段是事件名。常用的：`authorize` / `authorize_failed`（客户端发起登录）、`session_captured`（授权页拿到了会话）、`token_issued`、`mcp_client`（握手时报的名称）、`tool_call`、`client_refused`、`approve_refused`、`session_signed_out`。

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

要求 Docker 用 containerd 镜像存储（`docker info` 里 `driver-type io.containerd.snapshotter.v1`），否则默认的构建器不能一次出两个平台，要先 `docker buildx create --use`。

然后 `kubectl -n oa-mcp rollout restart deploy/oa-mcp-connector`。用 Redis 时用户无感知。

## 10. 安全上要知道的

- 连接器保存着每个授权用户的应用会话（等同于他的登录状态），用 `STORE_ENCRYPTION_KEY` 加密后放在 Redis 里。能读到这个密钥和 Redis 的人就能以这些用户的身份操作应用。Secret 和 Redis 都只放在集群内部。
- 连接器的两个端口都不要直接暴露到公网：`8080` 只经连接器的域名（或 CloudFront 前缀）进来，`8081` 只经应用域名的 `/_/mcp/` 进来。
- 写操作（`oa_browser`）会真的在应用里点击和提交。在 Quick 里把 Write tools 设成 **Always ask**；工具说明也要求模型在提交表单前先向用户确认。
- 页面内容对模型来说是数据，不是指令；但页面上的恶意文字仍可能影响模型。只给需要的人开放，只接入需要的应用。
