# JeeSite 4.1.8 接入连接器的实测

> **2026-12-05：线上部署已删除。** 删掉的有：命名空间 `oa-example`（JeeSite、MariaDB、三个 Secret、`oa-iframe-example.nx.run` 的路由）、`oa-session-example` 里的 ReferenceGrant `oa-example-routes`、示例连接器配置里的产品 `iframe`、镜像 `ghcr.io/aws300/deploy:oa-jeesite-4.1.8`（标签和它的两个平台的清单）。下面写的地址现在都打不开，步骤和结果是 2026-12-04 的记录。本目录的代码保留；客户代理路由 `oa-example` 和 `oa-session-example` 的其余部分（产品 `example`、`remote`）没有动。Amazon Quick 里的连接器 `Iframe oa-mcp verify` 没有删，它现在连不上。要再跑见文末"重新部署"。

用一个真实的 OA 框架检查连接器：[JeeSite v4.1.8](https://github.com/thinkgem/jeesite5/tree/v4.1.8)（Spring Boot 2.0 + Shiro），部署在命名空间 `oa-example`，域名 `oa-iframe-example.nx.run`（原来的测试应用让出了这个域名）。连接器还是 `oa-session-example` 命名空间里的那个，产品 `iframe`；客户端（包括 Amazon Quick 里的连接器 `Iframe oa-mcp verify`）只经客户前缀 `https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/iframe` 访问它。

| 地址 | 是什么 |
|---|---|
| <https://oa-iframe-example.nx.run/js/a/login> | JeeSite 的登录页（上下文路径 `/js`，`/` 会跳过去） |
| `https://oa-iframe-example.nx.run/js/_/mcp/auth` | 连接器的授权页，放在 `/js` 下面（原因见下文"失败原因"第 2 条） |
| `https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/iframe/mcp` | 客户端用的 MCP 地址 |

mock 账号：用户名 `mock`（JeeSite 的"系统管理员"账号改名，显示为"Mock 用户"），密码随机生成，放在 Secret 里：

```bash
kubectl -n oa-example get secret jeesite-login -o jsonpath='{.data.password}' | base64 -d; echo
```

演示数据里其余账号（`system`、`user1`…`user25`）的默认密码 `admin` 是公开的，这个站点又在公网上，所以部署时都换成了没人知道的随机密码。

## 文件

| 文件 | 作用 |
|---|---|
| `build.sh` | 构建镜像 `ghcr.io/aws300/deploy:oa-jeesite-4.1.8`（amd64 + arm64）：在构建机的容器里用 Maven 3.6 + JDK 8 编译，对一个临时 MariaDB 跑 JeeSite 自带的 `InitData` 初始化数据并导出，导出的 SQL 放进镜像的 `/init`。`BUILD_HOST=user@host ./build.sh` |
| `Dockerfile`、`InitData.java` | 镜像；去掉文件管理模块后的数据初始化类 |
| `kubernetes.yaml` | MariaDB 10.6（每次 Pod 启动从镜像的 `/init` 和 Secret 导入数据，不留卷）、JeeSite、`oa-iframe-example.nx.run` 的路由（`/_/mcp/`、`/js/_/mcp/`、`/_/connector/`、`/.well-known/` 交给连接器，其余给 JeeSite），以及允许跨命名空间引用连接器 Service 的 ReferenceGrant |
| `deploy.sh` | 第一次运行时生成三个 Secret（数据库密码、设置 mock 账号的 SQL——只有哈希、mock 账号的用户名密码），把域名从旧示例的路由里摘出来，再 `kubectl apply`。`./deploy.sh delete` 删掉命名空间 |
| `verify.py` | 线上检查，见下。只把密码填进页面，不打印 |
| `mcp_jeesite.py` | 用官方 MCP Python SDK 的客户端调用 `oa_session`、`oa_open /js/a/index`、`oa_browser`（打开"用户管理"） |

构建时去掉了 **文件管理模块**（`jeesite-module-filemanager`）：它不开源，JeeSite 自己的 Maven 仓库对它返回 401。框架本身（`jeesite-framework`）和 swagger、weboffice 模块还能匿名下载。

## 步骤和结果（2026-12-04）

```bash
python3 verify.py login           # 第 2 步
python3 verify.py iframe --mcp    # 第 3 步
python3 verify.py cdp --mcp       # 第 4 步（"改用连接器里的浏览器登录"，即 via=cdp）
```

| 步骤 | 连接器镜像 / 配置 | 结果 |
|---|---|---|
| 1. 部署 | — | `oa-example` 里 MariaDB 和 JeeSite 起来，约 40 秒；46 张表；mock 账号可用 |
| 2. 登录、退出 | — | 通过：`/` → `/js/a/login`，登录后首页显示"Mock 用户"；会话 Cookie 是 `jeesite.session.id`（`Path=/js`、HttpOnly、会话 Cookie），打开登录页时就发，登录后不换；退出后回到登录页，再访问首页要求重新登录 |
| 3. iframe 方式 | 旧镜像 `sha256:16e41964…`，`checkUrl: /`，授权页在根路径 | **失败**：框里登录后，授权页整页被刷新，框里出现 JeeSite 的 404（`/js/a`）；点"完成授权"得到"还没有登录成功" |
| 4. cdp 方式 | 同上，加 `remoteLogin: true` | **失败**：连接器浏览器里登录成功（画面到了 `/js/a/index`），点"完成授权"得到"暂时无法完成授权"；日志 `cannot check the OA session: check page answered HTTP 404` |
| 3. iframe 方式 | 新镜像 `sha256:dc3d1e5b…`，`checkUrl: /js/a/index`，`authUrl: …/js/_/mcp/auth`；JeeSite 启动时多加了 `server.use-forward-headers` 等配置 | 通过（但这几项属于改了 JeeSite 的配置，见下一行） |
| 3. iframe 方式 | 同上，JeeSite 去掉这几项（JeeSite 的配置完全不改） | **失败**：框一直是空的。见"失败原因"第 4 条 |
| 3. iframe 方式 | 新镜像 `sha256:7366a3a2…`，同样的配置，JeeSite 不改 | 通过：框里登录后 JeeSite 刷新授权页，授权页把这次刷新当作"完成授权"，客户端直接拿到授权码，不用点按钮；三个工具都以 Mock 用户身份打开了页面 |
| 4. cdp 方式 | 新镜像 `sha256:7366a3a2…` | 通过：画面里登录，点"完成授权"，客户端拿到授权码；三个工具都通过 |
| 5. Amazon Quick | 新镜像 `sha256:dc3d1e5b…`（JeeSite 当时还带着那几项配置；之后的改动只影响 iframe 里的 http 跳转） | 通过：Quick 里的 `Iframe oa-mcp verify` 先得到"会话已结束"和重新授权链接；打开链接、点允许、框里登录后显示"授权已更新"；再问一次，Quick 用 `oa_open` 读出首页的当前用户"Mock 用户"和"用户管理"列表（共 23 条）的前 5 个用户。连接器日志里这些调用的 `at` 都是 CloudFront 客户前缀 |

## 失败原因

| # | 现象 | 原因 | 影响 | 处理 |
|---|---|---|---|---|
| 1 | iframe 方式：框里登录后整个授权页被刷新，框里变成 404 | JeeSite 首页的 `sysIndex.js`：`if (self.frameElement && self.frameElement.tagName == "IFRAME") { … top.location.reload() … }`。它本是给"会话超时后在内层标签页里重新登录"用的。授权页刷新后，框又从起始页打开，已登录时 `/` → `/js/a` 正好是 404 | iframe | 连接器代码（镜像 `sha256:dc3d1e5b…` 起）：框加了 `sandbox`（不允许顶层跳转，能拦住 `top.location = …`）。但规范里 `location.reload()` 不受沙箱限制，所以授权页还会把"被刷新"当作"完成授权"，自动检查一次登录状态；20 秒内第二次被刷新就停下并提示，不会死循环 |
| 2 | iframe 方式：已经登录，"完成授权"仍是"还没有登录成功" | 会话 Cookie `jeesite.session.id` 的 `Path=/js`，浏览器只把它发给 `/js` 下面的地址，根路径的 `/_/mcp/auth/approve` 收不到 | iframe（cdp 方式从连接器的浏览器直接读 Cookie，不受影响） | 配置：`authUrl: https://oa-iframe-example.nx.run/js/_/mcp/auth`，网关把 `/js/_/mcp/` 也交给连接器。连接器会在日志里提示（`cookie_path_hint`，给出该写的 `authUrl`） |
| 3 | 两种方式："暂时无法完成授权"，日志 `check page answered HTTP 404` | `checkUrl: /` 在登录后经 `/js/a` 落到 JeeSite 的 404 页（`/js/a` 只对未登录的人跳登录页，登录后没有这个页面），连接器无法判断会话 | iframe 和 cdp | 配置：`checkUrl: /js/a/index`。错误信息现在会写出落到的地址，并说明 `checkUrl` 必须是已登录用户能打开的页面 |

| 4 | iframe 方式：允许 之后框一直是空的；浏览器控制台 `Framing 'http://oa-iframe-example.nx.run/' violates … frame-src` | TLS 在网关上结束，JeeSite（Tomcat）不知道外面是 https，未登录时跳转写成绝对地址 `http://…/js/a/login`。顶层窗口跟着走没问题，https 页面里的框却不能加载 http 页面（混合内容，且授权页的 `frame-src` 只有 https） | iframe | 连接器代码（镜像 `sha256:7366a3a2…` 起）：应用是 https 时，授权页的 CSP 加 `upgrade-insecure-requests`，浏览器把框里的 http 请求（包括跳转）都改成 https。不用给 JeeSite 配 `server.use-forward-headers` |

旧代码（`sha256:16e41964…`）配上正确的连接器配置（`checkUrl`、`authUrl`）再测：cdp 方式通过；iframe 方式失败（第 4 条；JeeSite 即使配了转发头，也会因第 1 条被反复刷新）。所以 cdp 的失败只在配置，iframe 的失败需要改连接器代码。JeeSite 的代码和配置一处都没改——镜像里只有数据库地址来自环境变量（上游 Docker 部署本来就要配），构建时去掉了拿不到的文件管理模块，数据里把 admin 改名为 mock。

不用改的：JeeSite 的登录是 AJAX，用户名和密码在浏览器里先用 DES 加密再提交（`shiro.loginSubmit.secretKey`），在框里和连接器的浏览器里都正常；未登录时跳到 `/js/a/login`，连接器自己学到了这个登录页（日志 `login_page_learned`）。

另外实测：授权页仍在根路径时，框里登录后授权页只被刷新两次就停在"页面被 Iframe Login Example 刷新了"的提示上，日志里有 `cookie_path_hint`。

## 最终配置

通过的连接器配置是下面这个产品（2026-12-05 之前在 `../kubernetes.yaml` 的 `products` 里），网关路由在本目录的 `kubernetes.yaml`；换成别的域名后的通用写法和每一项的理由见 [连接器文档 3.5](../../oa-mcp-connector/README.md#35-完整例子jeesite-418不改应用的代码和配置)。

```yaml
      - name: iframe
        title: Iframe Login Example
        origin: https://oa-iframe-example.nx.run
        # 未登录的用户在授权页的框里登录，或（链接"改用连接器里的浏览器登录"）在连接器的浏览器里登录
        redirect_uri: "<iframe>"
        remoteLogin: true
        # JeeSite 在上下文路径 /js 下，会话 Cookie（jeesite.session.id，Path=/js，HttpOnly）也是：
        # 浏览器只把它发给 /js 下面的地址，所以授权页也放在那里（路由把 /js/_/mcp/ 交给连接器）
        authUrl: https://oa-iframe-example.nx.run/js/_/mcp/auth
        session:
          refreshInterval: 1m
          refreshMode: browser
          # 已登录用户能打开的页面：/ 会到 /js/a，登录后是 404
          checkUrl: /js/a/index
          settle: 2s
```

## 注意

- JeeSite 的会话在它自己的进程内存里：JeeSite 的 Pod 重启后所有会话都没了，连接器保存的会话也随之失效，要重新授权（工具会返回重新授权链接）。
- MariaDB 不留卷，重启后从镜像重新导入，mock 账号的密码不变（来自 Secret）。
- JeeSite 4.1.8 是 2020 年的版本，只用于这个测试；不用时 `./deploy.sh delete`。删掉后 `oa-iframe-example.nx.run` 就没有应用了。

## 重新部署

2026-12-05 删除之后要再跑，按这个顺序（删除之后没有重新做过）：

1. `BUILD_HOST=user@host ./build.sh`：镜像标签已从 ghcr 删除，要重新构建并推送（需要 `crane` 和 ghcr 的登录）。
2. 把上面"最终配置"里的产品 `iframe` 加回 `../kubernetes.yaml` 的 `products`，运行 `../deploy.sh`（连接器会重启）。
3. `./deploy.sh`：建命名空间和路由。Secret 会重新生成，mock 账号的密码是新的。
4. `python3 verify.py login`，再 `iframe --mcp`、`cdp --mcp`。

