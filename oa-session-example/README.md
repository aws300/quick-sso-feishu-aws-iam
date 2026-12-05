# oa-session-example：验证连接器不让会话过期

一个很小的网页应用（`app.py`，只用 Python 标准库），它的登录状态在普通浏览器里很快就会丢；外加一个脚本（`verify.py`），检查 OA MCP 连接器能把这样的登录一直保持住。部署在 <https://oa-session-example.nx.run>。

## 这个应用的登录由什么组成

| 部件 | 是什么 | 在普通浏览器里什么时候没 |
|---|---|---|
| `sid` | Cookie，HttpOnly，没有过期时间（会话 Cookie） | 关浏览器 |
| `short` | Cookie，HttpOnly，`Max-Age=45`；已登录用户每打开一次首页就重新发一次（滑动过期） | 最后一次打开首页的 45 秒后 |
| `csrf` | Cookie，脚本可读，没有过期时间 | 关浏览器 |
| `jsflag` | 脚本用 `document.cookie` 写的 Cookie，没有过期时间 | 关浏览器 |
| `token` | sessionStorage | 关标签页；新开的标签页里也没有 |
| `profile` | localStorage | 不会没 |

登录要密码：`APP_PASSWORD`（部署里是 `open-sesame`，写在公开的 `kubernetes.yaml` 里，不是秘密），不设就不查。

服务端要 `sid` 和 `short`，页面要 `token` 和 `jsflag`。缺任何一个都回到 `/login`，而且只有重新登录（`POST /login`）才会再发一遍。服务端的会话本身永不过期：登录丢了，一定是浏览器这边丢的。`short` 的 45 秒故意比连接器两次保活之间的一分钟短：连接器要是照应用给的时间保存这个 Cookie，下一次保活时它已经过期。

首页把它看到的情况列成一张表（`window.report`），应用的日志每个请求一行（收到了哪些 Cookie、这次登录多久了）。

## 部署

```bash
./deploy.sh            # 建命名空间 oa-session-example、应用、一个独立的连接器（镜像 oa-mcp-v2）和 Redis、路由
./deploy.sh delete     # 全部删掉
```

同一个应用还挂在第二个域名 <https://oa-remote-example.nx.run> 上，对应连接器里**没有 `redirect_uri`** 的产品 `remote`（客户端地址 `https://oa-session-example.nx.run/_/connector/remote`）：未登录的用户在授权页里、连接器的浏览器中登录。

第三个域名 `oa-iframe-example.nx.run` 对应 `redirect_uri: "<iframe>"`（加 `remoteLogin: true`）的产品 `iframe`：未登录的用户在授权页的 iframe 里、用自己的浏览器登录。2026-12-04 这个域名从 `app.py` 换成了 JeeSite 4.1.8（命名空间 `oa-example`，见 `jeesite/README.md`）。**2026-12-05 JeeSite 的部署和产品 `iframe` 都删除了**：这个域名现在没有应用，下面 `--iframe` 的检查和结果是历史记录，现在跑不了（要先按 `jeesite/README.md` 的"重新部署"恢复，再用 `jeesite/verify.py iframe`）。产品 `remote` 显式写的是 `redirect_uri: "<cdp>"`。

同一个域名上：`/` 是应用，`/_/mcp/` 是连接器的授权页，`/_/connector/example/` 是连接器给客户端的地址。这里的连接器和 `oa-mcp` 命名空间里那个互不相干；它的 Redis 没有数据卷（测试用）。Pod 只有 IPv6 地址，所以 `app.py` 用一个套接字同时监听 IPv6 和 IPv4（最初只监听 IPv4，就绪探针一直失败）。

## 验证

```bash
python3 verify.py                 # 等 420 秒；--wait 20 可以先快速走一遍流程
```

需要 Python 的 `playwright` 包和本机的 Chromium（`--chrome`，默认 `/usr/bin/chromium`）。脚本扮演用户（无头 Chromium）和 MCP 客户端（连接器的 REST 接口）：

1. 用户在一个标签页里登录应用。
2. 客户端发起 OAuth，授权页在**新标签页**里打开（模拟客户端自己开的窗口）。新标签页没有 sessionStorage，连接器判定"尚未登录"；用户点 **去登录**，**在同一个标签页里**登录，应用登录后跳回授权页，用户点 **允许**，客户端拿到令牌。脚本检查整个过程没有多出标签页。
3. 客户端经连接器打开应用，读页面上的表，然后关掉页面。
4. 对照：一分钟后用户自己的浏览器再打开应用，已经被退出（45 秒的 Cookie 没了）。
5. 等够时间后（期间连接器每分钟起一个新浏览器做保活），客户端再打开应用：必须还是同一次登录，登录时长和等待时间一致，四个 Cookie 和 sessionStorage 里的 `token` 都在。

### 页面内登录（`--remote`）

```bash
python3 verify.py --remote --shot /tmp/remote-login.png     # 等 150 秒
```

用户自己的浏览器全程不登录应用：

1. 客户端发起 OAuth，授权页点 **允许**。没有登录状态，产品也没有 `redirect_uri`，页面直接变成应用登录页的实时画面（连接器里的无头 Chrome）。
2. 还没登录就点 **完成授权**：页面提示"还没有登录成功"，点 **继续登录** 回到同一个浏览器。
3. 脚本像人一样操作：在画面里点用户名框、键盘输入、点密码框、键盘输入密码、回车。画面变成应用的已登录页面后点 **完成授权**，客户端拿到令牌。字段在画面里的位置，是脚本把同一个登录页按画面的尺寸在本地排一遍量出来的。
4. 之后和上面的第 3、5 步一样：客户端经连接器打开应用，等够时间后再打开，必须还是那一次登录。

### iframe 里登录（`--iframe`）

```bash
python3 verify.py --iframe --shot /tmp/iframe-login.png     # 等 150 秒
```

点 **允许** 后授权页用 iframe 显示应用的登录页；提前点 **完成授权** 得到"还没有登录成功"；在 iframe 里填用户名密码登录，框里出现已登录页面后点 **完成授权**，客户端拿到令牌。之后同样检查连接器保持住这次登录。

### 只经 CloudFront 客户前缀，按 MCP 客户端的方式调用工具（`--mcp`）

示例的连接器开了 `server.proxyOnly: true`：客户端只能经客户前缀 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/…` 连接（Amazon Quick 走的就是这条路），直接访问 `https://oa-session-example.nx.run/_/connector/…` 是 404。所以 `verify.py` 默认的连接器地址就是这个前缀（`--address` 可改）；前缀由 `scripts/proxy_route.py apply --customer oa-example --upstream https://oa-session-example.nx.run/` 建立，删掉它这些检查就都连不上了。

```bash
python3 verify.py --iframe --mcp --wait 75    # 同样可配 --remote，或都不带（产品 example）
```

每次运行都检查：拿到令牌后绕过代理直接访问（MCP 带和不带令牌、REST、元数据、域名根上的元数据）全部 404；结束时核对脚本作为客户端发出的每个请求（OAuth、REST、MCP）都发往客户前缀。授权页 `/_/mcp/auth` 是用户的浏览器在应用域名上打开的，不经代理，这是设计如此。

`--mcp` 在拿到令牌后用官方 MCP Python SDK 的客户端（`mcp_check.py`，自称 `Amazon Quick Suite MCP Client`，默认用仓库 `.venv` 里的 Python，`--mcp-python` 可改）连接 `<地址>/mcp`：检查四个工具都在、`oa_session`、`oa_open`、`oa_browser`（跳转、取文字、等待、执行脚本、截图、拒绝别的站点、关闭页面），再用 `oa_signin` 让会话失效，打开它给的链接重新授权，确认同一个令牌又能用；还检查客户端看到的元数据（含域名根上的 `/.well-known/…`）写的都是客户前缀下的地址。

三种方式不要同时跑：示例的 `chrome.maxConcurrent` 是 2，同时跑时保持打开的页面会被回收（日志 `page_closed`，`reason: cap`），"页面仍然开着"那一项会失败。

要看反面：在 `kubernetes.yaml` 的产品配置里打开 `cookieMinLifetime: -1` 那一行再 `./deploy.sh`，第 5 步失败。

## 实际跑出来的结果（2026-12-03，镜像 `oa-mcp-v2` = `sha256:62f56b77…`）

| 运行 | 结果 |
|---|---|
| 默认配置，等 420 秒（`short` 当时是登录时发一次、120 秒） | 全部通过：登录 426 秒后仍是同一次登录，四个 Cookie 和 sessionStorage 的 `token` 都在；期间连接器每分钟起一个新浏览器 |
| 默认配置，等 200 秒（`short` 改成现在的 45 秒滑动过期之后） | 全部通过；连接器的浏览器里 `csrf`、`jsflag` 是 400 天，`sid`、`short` 脚本读不到（HttpOnly 保住了） |
| `cookieMinLifetime: -1`，等 200 秒 | 失败，符合预期：约 150 秒时保活发现会话已退出（日志 `session_signed_out`），客户端的调用得到 `409 session_expired` |
| 对照（每次运行都有） | 用户自己的浏览器一分钟后被退出 |

| 同标签页登录（镜像 `sha256:d7fb4c7a…`），等 75 秒 | 全部通过：去登录在授权页所在的标签页里打开，登录后回到授权页，没有多出标签页，该标签页里有登录写入的 sessionStorage |

| 页面内登录（`--remote`，镜像 `oa-mcp-remote-login` = `sha256:209b40fd…`，由未提交的工作区构建），等 150 秒 | 全部通过：提前点完成授权得到"还没有登录成功"，继续登录后还是同一个浏览器；键盘输入用户名和密码后画面进入应用，完成授权后客户端拿到令牌；用户自己的浏览器里没有应用的 `sid` / `short`；153 秒后仍是同一次登录。连接器日志里搜不到输入的密码（0 行） |
| 同一镜像下原流程（不带 `--remote`），等 75 秒 | 全部通过 |

| `--iframe`（镜像 `oa-mcp-remote-login` = `sha256:24c46931…`，未提交的工作区构建），等 75 秒 | 全部通过：iframe 里登录后完成授权，78 秒后仍是同一次登录，iframe 里写的 sessionStorage `token` 被抓到；连接器没有为这次登录启动浏览器（日志里没有 `login_browser_opened`） |
| 同一镜像下 `--remote`（等 20 秒）和原流程（等 75 秒） | 全部通过 |

过程中发现并改掉的两件事：

- **登录时抓到的 Cookie 丢了 HttpOnly。** 第一次运行时 `sid` 和 `short` 在连接器的浏览器里能被脚本读到。授权页只从请求头拿到名字和值；现在授权页把脚本看得见的 Cookie（及其域、路径、过期时间、`Secure`、`SameSite`）一并交上来，脚本看不见的按 HttpOnly 保存。
- **最初的对照没有区分度。** `short` 只在登录时发一次（120 秒）的时候，关掉延期也不会失败：请求头不带过期时间，连接器本来就把它当会话 Cookie 存着。改成滑动过期后，连接器的浏览器里它才真的带着 45 秒的过期时间，关掉延期就会丢。

没有覆盖的：别的站点的 frame 里的 Cookie（这个例子只有一个域名）、IndexedDB、连接器重启和 Redis 重启。

### 2026-12-03：经 CloudFront 客户前缀、按 MCP 客户端调用（镜像 `oa-mcp-v2` = `sha256:3b6c4eb0…`，未提交的工作区构建）

| 运行（都带 `--mcp --wait 75 --address https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/<产品>`） | 结果 |
|---|---|
| `--iframe` | 全部通过（37 项） |
| `--remote` | 全部通过（40 项） |
| 原流程（产品 `example`） | 全部通过（34 项） |

这一轮发现并改掉的：上一版镜像（`sha256:24c46931…`）下 `--iframe --mcp` 失败——用 `oa_signin` 的链接重新授权时，用户浏览器里应用的 Cookie 还有效，但新标签页没有 sessionStorage 的 `token`，应用跳到自己的 `/login`，连接器却当作已登录、显示"授权已更新"，之后的调用全落在登录页上。原因是没有登录地址的产品（`"<iframe>"` / `"<cdp>"`）认不出应用自己域名上的登录页。现在连接器先不带登录状态看一次 `checkUrl` 停在哪里（日志 `login_page_learned`，这里学到 `/login`），重新授权时就会显示登录页。

### 2026-12-04：只经代理（镜像 `oa-mcp-v2` = `sha256:dddde01a…`，未提交的工作区构建，`server.proxyOnly: true`）

| 运行（`--mcp --wait 75`，默认地址即客户前缀） | 结果 |
|---|---|
| `--iframe` | 全部通过（43 项） |
| `--remote` | 全部通过（46 项） |
| 原流程（产品 `example`） | 全部通过（40 项） |

连接器日志里的旁证：28 次 `tool_call` 的 `at` 全是 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/<产品>`；`/_/connector/`、`/.well-known/` 的请求里经代理的 87 次都被应答，直连的 15 次（就是脚本故意绕过代理的那些）全是 404；授权页 `/_/mcp/` 的 164 次是浏览器直连应用域名。
