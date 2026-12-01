# Feishu / Lark Open Platform research for Quick + IAM Identity Center + Lambda bridge

Research date: 2026-12-01. Every claim carries the official URL and a verbatim quote. "文档未找到" means
I searched and found no official statement. "Observed" means a live, unauthenticated test call I made
on 2026-12-01 (no login).

How the docs were read: `https://open.feishu.cn/llms.txt` lists per-domain indexes
(`https://open.feishu.cn/llms-docs/zh-CN/llms-<domain>.txt`). Appending `.md` to any
`open.feishu.cn/document/...` URL returns the page as raw Markdown (lark-cli README confirms this: "append `.md`
to any Open Platform doc URL to fetch it as raw Markdown"). The JSON API
`https://open.feishu.cn/document_portal/v1/document/get_detail?fullPath=/uAjLw4CM/ukTMukTMukTM/task-v2/task/list`
works only with the legacy `uAjLw4CM/...` path and returns metadata only. AnyCross (飞书集成平台) docs
(`anycross.feishu.cn/documentation/...`) are JS-rendered and were read through the shared Chrome over CDP.
Raw downloads were temporary and have been deleted; every item carries its source URL.

---

## 1. Login / identity

### 1.1 Feishu as a SAML 2.0 IdP: YES, through 飞书集成平台 (AnyCross) 应用单点登录, not through the open platform developer console

| Claim | URL | Quote |
|---|---|---|
| AnyCross 应用单点登录 supports OIDC (default), OAuth 2.0 and SAML 2.0 for 自建 SSO apps | https://anycross.feishu.cn/documentation/platform/configure-sso | "以自建应用为例，需要根据接入应用所使用的协议，填写对应的参数，默认使用 OIDC 协议对接。如需使用 OAuth 2.0 或 SAML 2.0 协议，可在左侧表单点击 更多配置 > OAuth2.0 协议/SAML 2.0，将协议开关打开并完成配置" |
| Only admins with 身份集成 rights can configure it | https://anycross.feishu.cn/documentation/sso/protocol/SAML | "只有拥有“身份集成”管理权限的管理员可配置 SSO。" / "飞书集成平台支持用户使用 SAML 2.0 协议为企业自建应用启用单点登录 (SSO)" |
| ACS / SP metadata import / IdP-initiated / Audience-Recipient-Destination / AuthnRequest signature check | same | "填写 ACS 地址 (Assertion consumer service URL)，由 SP 侧提供" ; "支持快捷导入 SP 侧的元数据文件" ; "支持 IdP 侧发起登录" ; "默认情况下，Audience、Recipient 和 Destination 的值与 ACS 地址一致，也支持用户自定义值" ; "支持对 AuthnRequest 请求验签。开启后用户需要上传 SP 侧的可信证书以验证请求中的签名" |
| NameID choices and format | same | "Name ID 的预设值为邮箱，支持用户将其指定为以下飞书管理后台提供的特定值之一，也支持用户自定义。邮箱 / 邮箱名（不含 @ 及后缀）/ 手机号（含国际区号…）/ 手机号（不含国际区号）/ 企业邮箱 / 企业邮箱名… / 姓名 / 别名 / 工号 / 用户 ID （User ID）/ 用户 Union ID" ; "Name ID Format 预设值为 urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified，也支持用户自定义" |
| Custom SAML attributes | same | "自定义 SAML Response 属性 最多支持指定 20 个。name：用户自定义值 formt：支持 basic、uri、unspecified 三种格式 value：预设值同 Name ID 的预设值" |
| Access control / roles | same | "管理员在 访问授权 > 应用访问控制 页面，可以设置应用的可访问成员和禁止访问成员" ; "可以创建角色并为不同的角色添加授权主体，成员在通过 SSO 登录应用时会携带相关角色信息" |
| SP-initiated binding detail | same | "注意使用 SP 方式对接时，需要先对 SAML Request 进行 XML 压缩（Deflate），再进行 Base64 编码。并使用 URLEncode 的方式放在 HTTP 请求中。" |
| IdP-initiated discouraged | same | "作为身份提供商，我们支持这种方式但不建议以这种方式接入！" |
| Assertion/response signing algorithm, signing certificate rotation | — | 文档未找到 (the IdP metadata XML downloaded from the app page carries the cert; algorithm not documented) |
| No single logout | https://anycross.feishu.cn/documentation/platform/configure-sso | "由于 SSO 应用的登录态是从飞书登录态派生出的，因此不支持单点登出…地址本身并不生效。" |
| **Official template for AWS IAM Identity Center ("AWS 国际站")** | https://anycross.feishu.cn/documentation/sso/third-party/aws_user_intl_sso | "用户访问 AWS IAM 的登陆页后，自动跳转至飞书，并通过飞书认证后进入 AWS。" ; "IAM Identity Center ACS地址：请填入步骤2中 Service provider metadata 配置里的 IAM Identity Center Assertion Consumer Service (ACS) URL。IAM Identity Center issuer地址：…AWS access portal URL：…帐号关联标识：请根据您的 AWS IAM 帐号 username 情况选择，如邮箱。" ; "在页面右侧点击下载 SAML 元数据文档按钮…在步骤2中的 AWS IAM Settings页面里，找到 Identity provider metadata的配置表单…上传" |
| Matching key for AWS | same | "飞书用通讯录的「邮箱」、「邮箱前缀」、「手机号」或「工号」字段和 AWS 的 IAM 用户信息里的「Username」字段的值进行匹配关联…如果上述字段的值不匹配，将导致该员工无法免登跳转 AWS" |
| Also an "AWS 国内站" template | https://anycross.feishu.cn/documentation/sso/third-party | list contains "AWS 国内站" and "AWS 国际站" |
| Edition requirement (Feishu suite plan) | https://anycross.feishu.cn/documentation/platform/overview | "产品权益 跟随飞书套件版本" ; table row "单点登录应用数量": 基础版 ❌ / 商业版 标准 ❌ / 商业版 专业 20 个 / 商业版 旗舰 无限制 / 企业版 标准 20 个 / 企业版 专业 无限制 / 企业版 旗舰 无限制 |
| No public API for AnyCross config | (AWS blog, not Feishu) https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/ | "飞书集成平台暂无公开 API，无法自动化。" |
| SAML IdP in the open platform developer console (open.feishu.cn 自建应用) | — | 文档未找到. The llms indexes of open.feishu.cn contain no "SAML" page; the only SAML pages on feishu.cn are Feishu-as-SP (e.g. https://www.feishu.cn/hc/zh-CN/articles/360049067599 "可让成员在不注册飞书账号的情况下使用内部已有账号登录飞书"). The AWS blog's wording "在飞书开放平台创建企业自建应用，配置为 SAML 应用" is not backed by an open.feishu.cn page; the operative product is AnyCross. |
| SCIM provisioning from Feishu | — | 文档未找到 (AWS blog states "飞书目前不支持 SCIM 协议"). |

Implication for (a): IAM Identity Center can take the AnyCross "AWS 国际站" app's SAML metadata directly; a
Lambda SAML bridge is needed only if the tenant lacks a 商业专业版+ plan, or if custom assertion logic is
required. A Lambda is still needed for user provisioning (no SCIM).

### 1.2 OIDC

| Claim | URL | Quote / result |
|---|---|---|
| AnyCross OIDC: code flow and code+PKCE | https://anycross.feishu.cn/documentation/sso/protocol/OIDC | "目前，OIDC协议 支持更为安全的授权码流程，包括授权码流+PKCE。" |
| AnyCross OIDC scopes | same | "openid：默认勾选且不可取消…token 端点会默认返回包含用户信息 jwt 格式的 id_token / profile… / email：access_token 访问用户信息端点可获取用户的邮箱 / phone… / offline_access：token 端点会返回 refresh_token" |
| AnyCross OIDC lifetimes | same | "授权码有效期：默认为 600 秒…Access Token 有效期：默认为 7200 秒…Refresh Token 有效期：默认为 2592000 秒，即 30 天" |
| AnyCross OIDC endpoints | same | "GET /sso/xxx/oidc/auth?client_id=acxxx&response_type=code&scope=openid+profile+email" ; "POST /sso/xxx/oidc/token … client_secret=xxx" (client_secret in form body) ; "可以从 jwks 公钥端点获取验签公钥并验证签名" ; "将飞书集成平台提供的 Issuer 和 端点信息（见页面右侧 ）配置到…" |
| AnyCross HTTPS-only callbacks | same | "“登录回调地址”仅支持使用 HTTPS 协议，不支持使用 HTTP" |
| AnyCross discovery URL | AWS blog (not Feishu): "记录 App ID、App Secret 和 Well-Known URL" | the AnyCross page itself shows endpoints "见页面右侧"; exact `.well-known` path: 文档未找到 |
| Native open platform discovery | — | 文档未找到. Observed: `https://accounts.feishu.cn/.well-known/openid-configuration` -> `404 page not found`; `https://passport.feishu.cn/.well-known/openid-configuration` -> 404; `https://open.feishu.cn/.well-known/openid-configuration` -> HTML portal page (no JSON). |

### 1.3 Native web-app OAuth (open.feishu.cn 自建应用)

**Authorize** - https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code
- "HTTP URL | https://accounts.feishu.cn/open-apis/authen/v1/authorize" ; "接口频率限制 | 1000 次/分钟、50 次/秒"
- "请注意授权码的有效期为 5 分钟，且只能被使用一次。"
- redirect_uri: "调用本接口前，你需要在开发者后台应用的**安全设置**页面，将用于接受 OAuth 回调的 HTTP GET 请求接口地址配置为应用的重定向 URL"
- scope: "`scope` 参数为空格分隔…应用最多一次可以请求用户授予 200 个 `scope`" ; "如果后续需要获取 `refresh_token`，此处需要添加 `offline_access` 权限"
- "用户授予应用的权限是累积的，最新生成的 `user_access_token` 将包含用户历史上已授予的所有权限。"
- PKCE: "code_challenge | string | 否 | 用于通过 PKCE（Proof Key for Code Exchange）流程增强授权码的安全性" ; "code_challenge_method…**`S256`**（推荐）…**`plain`**（默认值）"
- prompt: "`consent`：当 `prompt=consent` 时，用户侧显式可见授权页并完成确认"
- In-client: "在飞书客户端内打开网页应用时可免确认直接跳转"
- Error on unopened scope: "打开授权页时拼接的 scope 参数中包含当前应用未开通的权限" -> 20027
- Observed: `GET https://accounts.feishu.cn/open-apis/authen/v1/authorize?client_id=cli_test&...` -> HTTP 200 (HTML page).

**Token v2 (now "历史版本")** - https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token
- "**注意事项**：本接口已成为历史版本，不推荐使用。请使用最新版本" ; "令牌端点由 `https://open.feishu.cn/open-apis/authen/v2/oauth/token` 变更为 `https://accounts.feishu.cn/oauth/v3/token`。"
- "新增 v3 的一个重要原因，是修正 v2 在 PKCE 校验上的兼容性问题：如果授权阶段未传递 `code_challenge`，但换取 token 时传递了 `code_verifier`，v2 不会拒绝该请求；v3 会按 PKCE 语义拒绝这类请求。"
- "本接口实现遵循 RFC 6749 - The OAuth 2.0 Authorization Framework ，你可以使用标准的 OAuth 客户端库进行接入（**推荐**）"
- v2 Content-Type: "**固定值：**`application/json; charset=utf-8`"; body has `client_id`, `client_secret` (必填), `code`, `redirect_uri`, `code_verifier`, `scope` (to narrow).
- Observed: `POST /open-apis/authen/v2/oauth/token` (fake code) -> `{"error":"invalid_grant","error_description":"The authorization code is not found. Please note that an authorization code can only be used once.","code":20003}`

**Token v3 (current)** - https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3
- "HTTP URL | https://accounts.feishu.cn/oauth/v3/token" ; "接口频率限制 | 1000 次/分钟、50 次/秒"
- "**固定值：**`application/x-www-form-urlencoded`…本接口也兼容支持 <code>application/json</code> 格式"
- client_secret: "Public Client 属性的应用无需填入，但必须使用 PKCE…Confidential Client 属性的应用必填" ; "通过飞书开放平台创建的应用均属于 Confidential Client，需要填写 `client_secret`。" ; "Public Client 未开放注册，仅飞书官方 MCP 应用是 Public Client"
- Client auth method: client_secret in body (client_secret_post). Error 20070: "请求时同时使用了 `Basic Authentication` 和 `client_secret` 两种身份验证方式。请仅使用 `client_id`、`client_secret` 身份验证方式调用本接口。" Whether Basic alone works: 文档未找到 (the AWS blog states native supports "仅 post").
- refresh_token: "该字段仅在请求成功且用户授予 `offline_access` 权限时返回。**注意事项**：`refresh_token` 仅能被使用一次。"
- Lifetimes: "expires_in…建议使用该字段以确定 `user_access_token` 的过期时间，不要硬编码有效期"; example `"expires_in": 7200, // 非固定值` and `"refresh_token_expires_in": 604800, // 非固定值` (i.e. ~2 h / ~7 d, not guaranteed).
- Token size: "一般在 1~2KB 之间…建议预留 4KB 的存储容量"
- Observed: `POST https://accounts.feishu.cn/oauth/v3/token` (form, fake code) -> same 20003 invalid_grant JSON.

**Refresh** - https://open.feishu.cn/document/authentication-management/access-token/refresh-user-access-token
- "本接口已成为历史版本…请使用最新版本：refresh-user-access-token-v3"
- "`refresh_token`…仅能使用一次。在获取新的 `user_access_token` 时会返回新的 `refresh_token`，原 `refresh_token` 立即失效。"
- "获取 `refresh_token` 需前往开放平台应用后台的**权限管理**模块开通 `offline_access` 权限，并在发起授权时在 `scope` 参数中声明该权限。"

**User info** - https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get
- "HTTP URL | https://open.feishu.cn/open-apis/authen/v1/user_info" ; "接口频率限制 | 特殊频控" ; "权限要求 … | 无"
- Fields and scopes:
  - "open_id | string | 用户在应用内的唯一标识" ; "union_id | …对于同一个ISV，用户在其名下所有应用的union_id相同" ; "tenant_key | 当前企业标识"
  - "email | string | 用户邮箱…**字段权限要求**：获取用户邮箱信息(contact:user.email:readonly)"
  - "enterprise_email | string | 企业邮箱，请先确保已在管理后台启用飞书邮箱服务 **字段权限要求**：获取用户受雇信息(contact:user.employee:readonly)"
  - "user_id | string | 用户 user_id **字段权限要求**：获取用户 user ID(contact:user.employee_id:readonly)"
  - "mobile … 获取用户手机号(contact:user.phone:readonly)" ; "employee_no | 用户工号"
- Warning: "手机号和邮箱信息为管理员导入的用户联系方式，未经过用户本人实时验证，不建议开发者直接将其作为业务系统的登录凭证。如使用，务必自行认证。"
- Response is wrapped: `{"code":0,"msg":"success","data":{...}}` (non-standard OIDC userinfo).
- Observed: `GET /open-apis/authen/v1/user_info` (no token) -> `{"code":20005,"msg":"user_access_token is empty"}`

### 1.4 Contact API and contact change events

**Get user** - https://open.feishu.cn/document/server-docs/contact-v3/user/get
- "HTTP URL | https://open.feishu.cn/open-apis/contact/v3/users/:user_id" ; "1000 次/分钟、50 次/秒" ; Authorization "`tenant_access_token` 或 `user_access_token`"
- 权限要求 (any): "获取通讯录基本信息(contact:contact.base:readonly) 以应用身份访问通讯录(contact:contact:access_as_app) 读取通讯录(contact:contact:readonly) 以应用身份读取通讯录(contact:contact:readonly_as_app)"
- "email | string | 邮箱。**字段权限要求（满足任一）**：查看员工工作邮箱(directory:employee.base.email:read) 获取用户邮箱信息(contact:user.email:readonly)"
- "enterprise_email | string | 企业邮箱。**注意事项**：企业管理员在管理后台启用飞书邮箱服务后，才会生效该参数。**字段权限要求（满足任一）**：获取用户受雇信息(contact:user.employee:readonly) 以应用身份访问通讯录…"
- `user_id_type` = open_id (default) / union_id / user_id; "当值为 `user_id`，字段权限要求：获取用户 user ID(contact:user.employee_id:readonly)"
- Related: 通过手机号或邮箱获取用户 ID https://open.feishu.cn/document/server-docs/contact-v3/user/batch_get_id (index line).
- Observed: `GET /open-apis/contact/v3/users/ou_x` with bad token -> `{"code":99991668,"msg":"Invalid access token for authorization..."}` HTTP 400.

**Events** (all three pages show "推送方式 | Webhook" and the same subscribe scopes
"获取通讯录基本信息(contact:contact.base:readonly) 以应用身份读取通讯录(contact:contact:readonly_as_app) 以应用身份访问通讯录(contact:contact:access_as_app)"):
- https://open.feishu.cn/document/server-docs/contact-v3/user/events/created - "事件类型 | contact.user.created_v3" ; "如果有新员工入职（例如，通过管理后台添加成员、调用创建用户 API），则会触发该事件。"
- https://open.feishu.cn/document/server-docs/contact-v3/user/events/updated - "事件类型 | contact.user.updated_v3" ; "你可以在事件的 old_object 字段中查看修改前的用户信息" ; "用户手机号和邮箱的变更会发送一条独立的事件。" ; "用户必须在应用的通讯录权限范围内，应用才可以发送该用户的信息变更事件。"
- https://open.feishu.cn/document/server-docs/contact-v3/user/events/deleted - "事件类型 | contact.user.deleted_v3" ; "如果有员工离职（例如，通过管理后台离职成员、调用删除用户 API），则会触发该事件。"

**Delivery modes**
- Webhook - https://open.feishu.cn/document/event-subscription-guide/event-subscriptions/event-subscription-configure-/choose-a-subscription-mode/send-notifications-to-developers-server
  - "加密策略内包含 **Encrypt Key**、**Verification Token** 两个参数" ; "如果配置 Encrypt Key，飞书开放平台向请求地址推送事件数据时会进行加密" ; "使用 SHA256 对 `Encrypt Key`进行哈希得到密钥`key`" (AES decryption) ; "配置 Encrypt Key 后，你本地的服务器可以基于 Encrypt Key 进行签名校验"
  - "每个应用只能配置一个请求地址，该应用订阅的所有事件都会发送到该请求地址。" ; "该请求地址必须是 IPv4 公网地址。"
  - URL check: "该 POST 请求中会携带一个 `challenge` 字段，应用需要在 1 秒内，将接收到的 `challenge` 值原样返回给飞书开放平台"
- Retry - https://open.feishu.cn/document/server-docs/event-subscription-guide/overview : "需要在 3 秒内（TCP 建联的超时时间为 2 秒，回调整体的超时时间为 3 秒）以 HTTP 200 状态码响应…并以 15秒、5分钟、1小时、6小时 的间隔重新推送事件，**最多重试 4 次**。"
- Long connection - https://open.feishu.cn/document/server-docs/event-subscription-guide/event-subscription-configure-/request-url-configuration-case
  - "与开放平台建立一条 WebSocket 全双工通道（你的服务器需要能够访问公网）" ; "长连接模式仅支持企业自建应用。" ; "需要在 3 秒内处理完成且不抛出异常" ; "每个应用最多建立 50 个连接" ; "消息推送为 **集群模式**，不支持广播…只有 **其中随机一个** 客户端会收到消息。"
  - (Design inference, not from docs: a Lambda fits the Webhook mode; long connection needs a persistent process.)

---

## 2. Tasks (待办), Task v2

| Item | URL | Quote |
|---|---|---|
| List tasks | https://open.feishu.cn/document/task-v2/task/list | "HTTP URL | https://open.feishu.cn/open-apis/task/v2/tasks" GET ; "目前只支持列取任务界面上“我负责的”任务。返回的任务数据按照任务在”我负责的“界面中”自定义拖拽“的顺序排序。" |
| List: token | same | Authorization: "`user_access_token`" (only) |
| List: params | same | "page_size…**默认值**：`50`…取值范围：`1` ～ `100`" ; "completed | boolean | 否 | …填写true表示只列出已完成任务；填写false表示只列出未完成任务。不填写表示不过滤。" ; "type | string | 否 | 列取任务的类型，目前只支持"my_tasks"，即“我负责的”。" ; page_token |
| List: scopes / rate | same | "查看任务信息(task:task:read) 查看、创建、更新、删除任务(task:task:write)" ; "1000 次/分钟、50 次/秒" |
| Get task | https://open.feishu.cn/document/task-v2/task/get | "GET https://open.feishu.cn/open-apis/task/v2/tasks/:task_guid" ; "接口频率限制 | 10 次/秒" ; "`tenant_access_token` 或 `user_access_token`" ; scopes task:task:read / task:task:write |
| Create task | https://open.feishu.cn/document/task-v2/task/create | "POST https://open.feishu.cn/open-apis/task/v2/tasks" ; "10 次/秒" ; "查看、创建、更新、删除任务(task:task:write) 创建、更新任务(task:task:writeonly)" ; TAT or UAT |
| Complete / patch | https://open.feishu.cn/document/task-v2/task/patch | "PATCH …/open-apis/task/v2/tasks/:task_guid" ; "该接口可以用于完成任务和将任务恢复至未完成，只需要修改`completed_at`字段即可…OpenAPI对任务进行完成只能实现“整体完成”，不支持个人单独完成…可以将其恢复到未完成的状态(设置`completed_at`为"0")" ; "update_fields | string[] | 是 | 设置需要修改的字段 - summary…- completed_at…" |
| Tasklists | https://open.feishu.cn/document/task-v2/tasklist/list | "GET https://open.feishu.cn/open-apis/task/v2/tasklists" ; "查看任务清单(task:tasklist:read) 查看、创建、更新、删除任务清单(task:tasklist:write)" ; TAT or UAT |
| Tasks in a tasklist | https://open.feishu.cn/document/task-v2/tasklist/tasks | "GET …/open-apis/task/v2/tasklists/:tasklist_guid/tasks" ; same scopes |
| TAT has no privilege | https://open.feishu.cn/document/task-v2/faq | "`tenant_access_token`**没有任何特权**，不能访问其他普通用户或者其他应用的任务数据，更不能作为“租户管理员”角色来使用。" |
| UAT = acting as user | https://open.feishu.cn/document/task-v2/overview | "以用户身份调用任务接口，等价于用户直接操作飞书任务中心。" ; "不论`tenant_access_token`还是`user_access_token`都有过期时间。目前为约为2小时。" |
| Non-member access | same | "另外一个用户授权的`user_access_token`调用该接口查看同一个任务的详情，会得到1470403的错误码，因为另外的用户并非该任务的成员" |
| Task change events in Task v2 | — | 文档未找到 in the Task llms index (only tasklist "动态订阅" APIs exist: https://open.feishu.cn/document/task-v2/tasklist-activity_subscription/create) |
| Tasks I follow/created, search | — | No open.feishu.cn page found in the Task index; lark-cli has `+get-related-tasks` and `+search` ("This API must be called with a user identity", https://github.com/larksuite/cli/tree/main/skills/lark-task/references) - endpoint 文档未找到 |

Observed: `GET /open-apis/task/v2/tasks?type=my_tasks` without token -> `{"code":99991661,"msg":"Missing access token for authorization..."}` HTTP 400; with bad token -> 99991668.
Scope-missing error shape (from the authorize doc): `"code": 99991679 … "permission_violations":[{"subject":"task:task:read","type":"action_privilege_required"}…]`.

---

## 3. Unread messages

### 3.1 Is there an official API returning a user's unread messages or unread counts? NO unread-list or unread-count API. There is a per-message "has the current user read it" check.

- Searched every llms index (messaging, group chat, feed, search, developer guides) for 未读/unread: the only hits are the buzz-message quota ("未读加急消息超过200条时…"), the app-badge guide (the app sets its own badge: https://open.feishu.cn/document/develop-web-apps/development-guide-for-using-the-application-badge "应用角标功能为飞书应用提供未读消息提醒，支持1至999的数字显示"), and read_users. **An API that lists a user's unread messages or returns per-chat unread counts: 文档未找到.**
- **Per-message read status for the current user (user_access_token only):**
  - Official remote MCP tool (Feishu doc) - https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools : "<code>get-read-status</code> | 获取当前用户消息已读状态。根据批量消息 ID，获取当前用户的已读未读状态。 | / | **个人待办与遗漏检查**：用于区分消息是否已处理（已读/未读），帮助用户筛选出被遗漏的、需要关注的未读消息或待办事项。 | - "最近一周 at 我的所有消息中，我未读的消息有哪些""
  - Underlying OpenAPI as used by the official CLI - https://github.com/larksuite/cli/blob/main/shortcuts/im/im_messages_read_status.go : `POST("/open-apis/im/v1/messages/read_status")`, "Batch query whether the current user has read up to 50 messages; returns readable items and invalid message IDs"; https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-message-read-status.md : "`+messages-read-status` | user only | `im:message:readonly` (recommended), `im:message`, or `im:message:get_as_user`" ; "`items[].message_id` and `items[].is_read` contain statuses the server could determine." ; "`invalid_message_ids` contains messages that do not exist, are not visible to the current user, or do not support this query."
  - open.feishu.cn API reference page for `messages/read_status`: 文档未找到 (tried `.../reference/im-v1/message/read_status.md` and variants -> "This document is not found").
  - Observed: `POST https://open.feishu.cn/open-apis/im/v1/messages/read_status` (bad token) -> `{"code":99991668,…"method_id=7660825845960068305"}` (the gateway knows the route; a made-up `/messages/unread_status` returns `404 page not found`).
- So "unread" must be derived: list or search the user's messages (3.2), then batch-check `is_read` (<=50 ids/call).

### 3.2 Reading messages as the user

| Item | URL | Quote |
|---|---|---|
| History list supports UAT | https://open.feishu.cn/document/server-docs/im-v1/message/list | "GET https://open.feishu.cn/open-apis/im/v1/messages" ; Authorization "`tenant_access_token` 或 `user_access_token`" |
| UAT scopes | same | "2. **用户身份**获取消息 1. 所有群类型都需要先 开启…**获取与发送单聊、群组消息**（im:message）**获取单聊、群组消息**（im:message:readonly） 2. 根据群类型额外开启补充权限：获取单聊消息 需要开启**以用户身份获取单聊消息**（im:message.p2p_msg:get_as_user）权限 获取群聊消息 需要开启**以用户身份获取群聊消息**（im:message.group_msg:get_as_user）权限" |
| TAT scopes | same | "**应用身份**获取消息…获取群聊消息 需先申请单聊场景的任一权限，此外应用还必须开启 **获取群组中所有消息**（im:message.group_msg） 权限。" ; prerequisite "获取消息时，机器人必须在被查询的群组中。" (bot identity) |
| Params | same | "container_id_type…`chat`：包含单聊（p2p）和群聊（group）- `thread`：话题" ; start_time/end_time "秒级时间戳" ; "sort_type…ByCreateTimeAsc / ByCreateTimeDesc" ; "page_size…**默认值**：`20`…`1` ～ `50`" ; "1000 次/分钟、50 次/秒" |
| No read flag in message objects | same + https://open.feishu.cn/document/server-docs/im-v1/message/get | no unread/is_read field (grep) |
| Chats list | https://open.feishu.cn/document/server-docs/group/chat/list | "获取 access_token 所代表的用户或者机器人所在的群列表" ; "获取到的群列表中，不包含单聊（群模式为 `p2p`）。" ; "sort_type…ByActiveTimeDesc：按群组活跃时间降序排列" ; scopes "im:chat / im:chat:readonly / im:chat:read / im:chat.group_info:readonly" ; no unread field. (lark-cli `+chat-list --types p2p` claims p2p listing for user identity: https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-chat-list.md "`tenant_access_token` cannot list p2p chats" ; the open.feishu.cn page still says p2p is excluded.) |
| Message search (v2, legacy) | https://open.feishu.cn/document/server-docs/search-v2/suite-search/create | "POST https://open.feishu.cn/open-apis/search/v2/message" ; "`user_access_token`" only ; "获取消息搜索结果(search:message)" ; "建议切换至新接口" |
| Message search (new) | https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search | "POST https://open.feishu.cn/open-apis/im/v1/messages/search" ; UAT only ; "search:message" ; filters incl. "is_at_me | boolean | 否 | 是否at过我，默认否 (包含at all)" , "chat_type…group / p2p", "time_range", "from_types" ; "page_size…(默认15，最大30)" ; response has no read flag |
| read_users (sender side only) | https://open.feishu.cn/document/server-docs/im-v1/message/read_users | "作为消息发送者，查询指定消息是否已读。接口只返回已读用户的信息，不返回未读用户的信息。" ; "只能查询由当前机器人自己发送的、发送时间不超过 7 天的消息已读信息。" ; Authorization "`tenant_access_token`" (doc). lark-cli says UAT also works for messages the user sent: "A user can query only messages they sent within the last seven days" (CLI reference above). |
| Feed (消息流) | https://open.feishu.cn/document/im-v2/overview | only app feed cards ("飞书消息流开放通过自定义消息流卡片提升信息触达效率"); reading the user's feed/unread: 文档未找到 |

### 3.3 Events

- im.message.receive_v1 - https://open.feishu.cn/document/server-docs/im-v1/message/events/receive
  - "机器人接收到用户/机器人发送的消息后触发此事件" ; "推送方式 | Webhook"
  - "接收用户发给机器人的单聊消息：需具备 获取用户发给机器人的单聊消息（im:message.p2p_msg） 或 读取用户发给机器人的单聊消息（im:message.p2p_msg:readonly）"
  - "接收群聊中 @ 当前机器人的消息…（im:message.group_at_msg.include_bot:readonly）…（im:message.group_at_msg）或…（im:message.group_at_msg:readonly）"
  - "接收群聊中的所有消息…获取群组中用户和机器人消息（im:message.group_msg.include_bot:read）…仅接收群聊中所有用户消息，不包含机器人消息：需具备 获取群组中所有消息（im:message.group_msg） 权限"
  - "特殊情况下可能会收到重复的推送，如有幂等需求请使用 message_id去重，不要依赖event_id"
  - Consequence: the bot sees only p2p-to-bot and chats it is a member of; a user's p2p chats with other people are never delivered as events (no user-scoped message event: 文档未找到).
- im.message.message_read_v1 - https://open.feishu.cn/document/server-docs/im-v1/message/events/message_read : "用户阅读机器人发送的单聊消息后触发此事件。" (bot's own p2p messages only)

### 3.4 Sending / replying

| Item | URL | Quote |
|---|---|---|
| Send | https://open.feishu.cn/document/server-docs/im-v1/message/create | "POST https://open.feishu.cn/open-apis/im/v1/messages" ; Authorization "`tenant_access_token` 或 `user_access_token`" |
| Send as user | same | "2. **用户身份**发消息 * 需同时申请以下两个权限： **获取与发送单聊、群组消息**（im:message）、 **以用户身份发送消息**（im:message.send_as_user）" |
| Send as bot | same | "需申请下面三个权限之一： （im:message）（im:message:send_as_bot）（im:message:send）" ; "给群组发送消息时，机器人需要在该群组中，且在群组内拥有发言权限。" |
| Reply | https://open.feishu.cn/document/server-docs/im-v1/message/reply | "POST https://open.feishu.cn/open-apis/im/v1/messages/:message_id/reply" ; same TAT/UAT rules and scopes |
| Rate limits | both | "向同一用户发送消息的限频为 5 QPS、向同一群组发送消息的限频为群内机器人共享 5 QPS" ; "接口频率限制 | 1000 次/分钟、50 次/秒" |
| 429 handling | https://open.feishu.cn/document/ukTMukTMukTM/uUzN04SN3QjL1cDN | "超过限制阈值时，飞书会返回 HTTP 状态码 429…`"code": 99991400, "msg": "request trigger frequency limit"`" ; headers `x-ogw-ratelimit-limit`, `x-ogw-ratelimit-reset` |

Observed (bad token, all HTTP 400 code 99991668): `GET /open-apis/im/v1/messages?container_id_type=chat&container_id=oc_x`, `GET /open-apis/im/v1/chats`, `POST /open-apis/im/v1/messages/search`, `GET /open-apis/im/v1/messages/om_x/read_users`.

---

## 4. Official MCP and CLI

### 4.1 Feishu remote MCP (飞书官方托管) - `https://mcp.feishu.cn/mcp`

| Claim | URL | Quote / result |
|---|---|---|
| Overview | https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/mcp_integration/mcp_introduction | "**远程调用模式（推荐）**：以应用或个人身份，在自己开发的程序或服务中集成和调用飞书 MCP 能力。" ; "**本地调用模式（不推荐）**…支持全部飞书服务端 OpenAPI 能力…需开发者自行部署飞书 MCP 服务。" |
| Tool sets now: docs + IM | https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools | "飞书 MCP 目前仅支持云文档、消息及群组场景。" ; changelog "2026.03.31 - **新增**：消息与群组工具全量发布。" |
| IM tools | same | `get-messages` "获取飞书群组或单聊消息…不支持获取密聊、保密模式消息" ; `get-thread-messages` ; `search-messages` "匹配范围：@我；不看机器人、只看机器人" ; `search-groups` "当搜索关键词为空时，可列出我所在的群聊" ; `get-group-members` ; `get-read-status` (quoted in 3.1) |
| No send / reply / task tools in remote MCP | same | the page lists only 通用 (search-user, get-user, fetch-file), 云文档 (search/create/fetch/update/list-docs, get/add-comments) and the 消息与群组 read tools above. Task tools in remote MCP: 文档未找到. |
| Developer call: endpoint and header auth | https://open.feishu.cn/document/mcp_open_tools/developers-call-remote-mcp-server | "**HTTP URL**：https://mcp.feishu.cn/mcp" ; "<code>X-Lark-MCP-UAT</code> 或 <code>X-Lark-MCP-TAT</code> | 是 | 认证凭证，两者任选其一" ; "<code>X-Lark-MCP-Allowed-Tools</code>…**如果未提供此头， AI 将无法发现和调用任何工具。**" ; JSON-RPC 2.0, methods initialize / tools/list / tools/call. (This page still says "当前支持「**云文档**」场景".) |
| Personal URL mode (being retired) | https://open.feishu.cn/document/mcp_open_tools/end-user-call-remote-mcp-server | "MCP Token（个人托管链路）后续将逐步下线，飞书 CLI 功能更全面…推荐使用飞书 CLI" ; "登录飞书 MCP 配置平台(https://open.feishu.cn/page/mcp)" ; "服务器 URL 代表以当前登录用户身份去调用飞书工具，相当于个人密钥" ; "自2026年2月24日起，新创建的飞书 MCP 服务有效期缩短为 7 天" ; "传输方式 保持默认 Streamable HTTP" |
| MCP-spec OAuth (observed, undocumented) | — (文档未找到 on doc pages) | Observed `POST https://mcp.feishu.cn/mcp` no auth -> HTTP 401 `{"jsonrpc":"2.0","id":1,"error":{"code":-32010,"message":"oauth required"}}` with `www-authenticate: Bearer realm="mcp", resource_metadata="https://mcp.feishu.cn/.well-known/oauth-protected-resource/mcp", scope="mcp-tool:common:fetch-file-v2 … mcp-tool:im:search-groups mcp-tool:im:get-group-members mcp-tool:im:get-messages mcp-tool:im:get-thread-messages mcp-tool:im:search-messages mcp-tool:im:get-read-status offline_access"`. `GET https://mcp.feishu.cn/.well-known/oauth-protected-resource/mcp` -> `"authorization_servers":["https://accounts.feishu.cn/mcp"]`. `GET https://accounts.feishu.cn/.well-known/oauth-authorization-server/mcp` -> `{"issuer":"https://accounts.feishu.cn/mcp","authorization_endpoint":"https://accounts.feishu.cn/oauth/v2/mcp/authorize","token_endpoint":"https://accounts.feishu.cn/oauth/v3/token","registration_endpoint":"https://open.feishu.cn/open-apis/app/v1/dcr","response_types_supported":["code"],"grant_types_supported":["authorization_code","refresh_token"],"token_endpoint_auth_methods_supported":["none"],"code_challenge_methods_supported":["S256"]}`. `POST /open-apis/app/v1/dcr {}` -> `{"error_description":"redirect_uri is invalid","error":"invalid_redirect_uri"}`. With a bad UAT header -> `-32011 "user access token is invalid or expired"`. Consistent with the v3 token doc "仅飞书官方 MCP 应用是 Public Client". Whether Amazon Quick's MCP connector can complete this DCR + PKCE flow, and which redirect URIs DCR accepts: 文档未找到 / untested. |

### 4.2 larksuite/lark-openapi-mcp (self-hosted, "本地调用模式")

- Repo: https://github.com/larksuite/lark-openapi-mcp ("飞书/Lark官方 OpenAPI MCP"), latest release v0.5.1 (2025-08-06), README: "**⚠️ Beta Version Notice**: This tool is currently in Beta stage."
- Overview doc https://open.feishu.cn/document/mcp_open_tools/mcp-overview : "同时支持应用访问凭证（tenant_access_token）和用户访问凭证（user_access_token）" ; "MCP 工具按照 `biz.version.resource.method` 模式命名" ; "灰度中的 API…在 MCP 工具内暂不支持使用。图片或文件上传/下载相关的 API 在 MCP 工具内暂不支持使用。"
- Transport: https://github.com/larksuite/lark-openapi-mcp/blob/main/docs/reference/cli/cli-zh.md "`--mode` | `-m` | 传输模式，可选值为stdio、streamable或sse，默认为stdio" ; "`--oauth` | 开启 MCP Auth Server 获取user_access_token，且当Token失效时自动要求用户重新登录(Beta)" ; "`--token-mode` | auto、tenant_access_token或user_access_token"
- README: "If you need to call APIs as a user, set the OAuth 2.0 redirect URL to http://localhost:3000/callback" ; "When enabling `--oauth`, it's recommended to explicitly set `--token-mode` to `user_access_token`"
- Presets (https://github.com/larksuite/lark-openapi-mcp/blob/main/docs/reference/tool-presets/presets-zh.md): `preset.im.default` = im.v1.chat.create, im.v1.chat.list, im.v1.chatMembers.get, im.v1.message.create, im.v1.message.list ; `preset.task.default` = task.v2.task.create, task.v2.task.patch, task.v2.task.addMembers, task.v2.task.addReminders. Full list (tools-zh.md) also includes task.v2.task.list / get, im.v1.message.reply, im.v1.message.readUsers. No unread tool.

### 4.3 Official CLI: the repo is `larksuite/cli` (binary `lark-cli`, npm `@larksuite/cli`)

- https://github.com/larksuite/cli README: "The official Lark/Feishu CLI tool, maintained by the larksuite team — built for humans and AI Agents… 200+ commands and 26 AI Agent Skills" ; latest release v1.0.100 (2026-11-10).
- Tasks: "✅ Tasks | Create, query, update, and complete tasks; manage task lists, subtasks, comments & reminders" ; lark-task skill shortcuts `+create`, `+update`, `+complete`, `+reopen`, `+get-my-tasks` ("List tasks assigned to me"), `+get-related-tasks` ("list tasks related to me"), `+search`, `+tasklist-*` (https://github.com/larksuite/cli/blob/main/skills/lark-task/SKILL.md).
- Messages: "💬 Messenger | Send/reply messages, create and manage group chats, view chat history & threads, search messages, download media" ; lark-im shortcuts include `+chat-list`, `+chat-messages-list`, `+messages-search`, `+messages-send`, `+messages-reply`, `+messages-read-status` ("Batch query whether the current user read 1–50 messages; user-only"), `+message-read-users`, feed groups/shortcuts (https://github.com/larksuite/cli/blob/main/skills/lark-im/SKILL.md). An "unread messages" command: none (repo code search for "unread" hits only mail/sheets).
- Auth: "`auth login` | OAuth login…" ; "lark-cli auth login --domain calendar --no-wait / --device-code <DEVICE_CODE>" ; "DPoP (Demonstrating Proof of Possession) is enabled in preferred mode by default".
- Events: "`lark-event` | Real-time event subscriptions (WebSocket)".
- Embedding guide: https://open.feishu.cn/document/mcp_open_tools/feishu-cli/embed-feishu-cli-in-agent (fetched; enterprise embedding with centralized credentials).

### 4.4 Other

- AnyCross also offers "MCP 服务" that wraps connectors/workflows as MCP tools: https://anycross.feishu.cn/documentation/platform/mcp-server-devkit "集成平台的 MCP 服务可以将连接器、工作流配置为工具" ; "支持多种认证方式：凭证配置灵活，适配市场主流认证机制（API Key、OAuth、签名等）".
- AWS (not Feishu) blogs on exactly this topic: https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/ and https://aws.amazon.com/cn/blogs/china/amazon-quick-build-mcp-service-design-practice/ ("基于 AWS Bedrock AgentCore 构建一套托管 MCP 服务，让 Quick 用户直接通过对话完成飞书日程安排"). Note: the SSO blog says native Feishu OAuth "不支持 Public Client、PKCE、offline_access"; the official authorize/token docs above document PKCE (`code_challenge`, S256) and `offline_access`, so that statement is outdated. Its other points (no discovery endpoint, nested `data` userinfo, secret only in body) match the docs/tests.

---

## 5. App setup

| Item | URL | Quote |
|---|---|---|
| 企业自建应用 | https://open.feishu.cn/document/home/introduction-to-custom-app-development/self-built-application-development-process | "该类应用无需飞书团队审核，由企业管理员审核通过后即可使用。" ; "在飞书开发者后台(https://open.feishu.cn/app)，创建与配置应用，包括为应用开通权限、能力、添加事件与回调等。" |
| Publishing | same | "当应用的 **基本信息**、**权限范围**、**应用功能** 和 **事件订阅** 等信息发生变更时，都需要发布新的应用版本，并且通过企业管理员的审核后才能生效。" |
| Redirect URL whitelist | https://open.feishu.cn/document/uYjL24iN/uYjN3QjL2YzN04iN2cDN | "在左侧导航栏点击 **安全设置**。在 **重定向 URL** 区域，输入 URL 并点击 **添加**。" ; "一个应用内，最多可以添加 300 个重定向 URL。" ; "`?` 或 `#` 后缀不会生效" ; "是否支持配置动态路由下的 URL？ 不支持。" |
| Scope types and review | https://open.feishu.cn/document/ukTMukTMukTM/uQjN3QjL0YzN04CN2cDN | "开发者申请权限时需要区分用户身份、应用身份" ; "需审核权限 | 对于涉及敏感数据的权限…申请后，需要创建版本并提交审核，由应用管理员审核通过后才可生效。" ; "**企业自建应用**：应用开发者申请的权限需要通过 **租户管理员** 的审核。" ; test-phase "直接使用应用开发者的用户访问凭证（user_access_token）即可调试 API" |
| 可用范围 | https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/availability | "应用可用范围定义了哪些用户群体（组织、用户组、个人）可以使用该应用" ; "每次修改可用范围后都需要提交版本审核" ; "企业管理员…无需发布新版本，可直接修改应用的可用范围。" |
| Availability vs OAuth | https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token | "用户授权时，用户必须拥有应用的使用权限，否则调用本接口将会报错误码 20010。" |
| Bot capability needed for IM | https://open.feishu.cn/document/server-docs/im-v1/message/create | "应用需要开启机器人能力。开启能力后需要发布版本才能生效" |
| Contact data scope | https://open.feishu.cn/document/server-docs/contact-v3/user/events/updated | "用户必须在应用的通讯录权限范围内…" ; data permissions for TAT: https://open.feishu.cn/document/api-call-guide/calling-process/configure-app-data-permissions ("当应用申请了应用身份权限（例如，通讯录…）后，还需要配置相应的数据权限并提交审核" - from llms.txt) |
| tenant_access_token | llms.txt -> https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal | "自建应用通过接口获取tenant_access_token，有效期为2小时。请求时需提供app_id和app_secret" |

### Suggested minimum scope set (derived from the pages above; user identity)
`offline_access`, `contact:user.email:readonly` and/or `contact:user.employee:readonly` (enterprise_email),
`task:task:read` (+ `task:task:write` to complete/create), `task:tasklist:read`, `im:message:readonly` +
`im:message.p2p_msg:get_as_user` + `im:message.group_msg:get_as_user` (history), `search:message` (search),
`im:chat:read` (chats), `im:message` + `im:message.send_as_user` (reply as the user). Which of these are
"需审核" in a given tenant depends on the admin's review rules (文档未找到 for a fixed list).

---

## 6. Chat history between me and one person (added 2026-12-01)

| Claim | URL | Quote / observation |
|---|---|---|
| History API exists and takes a user token | https://open.feishu.cn/document/server-docs/im-v1/message/list | "获取指定会话（包括单聊、群组）内的历史消息（即聊天记录）" ; Authorization "`tenant_access_token` 或 `user_access_token`" ; "**用户身份**获取消息 … 获取单聊消息 需要开启**以用户身份获取单聊消息**（im:message.p2p_msg:get_as_user）权限" ; start_time/end_time "秒级时间戳" ; "`thread` 容器类型暂不支持获取指定时间范围内的消息" ; 231203 "群类型不支持获取消息，比如群设置中如果开启了保密模式禁止复制消息，则无法获取消息" |
| Doc's p2p chat_id note is about bot-user chats | https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/chat-id-description | "单聊是指机器人与用户单独聊天的窗口" |
| Name -> open_id (user token) | https://open.feishu.cn/document/server-docs/contact-v3/user/search-users | "GET https://open.feishu.cn/open-apis/search/v1/user" ; "搜索用户(contact:user:search)" ; Authorization "`user_access_token`" |
| Email/mobile -> id (tenant token) | https://open.feishu.cn/document/server-docs/contact-v3/user/batch_get_id | "POST https://open.feishu.cn/open-apis/contact/v3/users/batch_get_id" ; Authorization "`tenant_access_token`" |
| p2p chat_id lookup used by lark-cli | https://github.com/larksuite/cli/blob/main/shortcuts/im/helpers.go | `ApiPath: "/open-apis/im/v1/chat_p2p/batch_query"`, `"chatter_id_type": "open_id"`, body `{"chatter_ids": [openID]}`, reads `p2p_chats[].chat_id`; open.feishu.cn page: 文档未找到 (3 path variants "This document is not found"). Observed: bad token -> 99991668 with method_id; `/chat_p2p/made_up` -> 404 page not found |
| lark-cli shortcut | https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-chat-messages-list.md | "internally calls `GET /open-apis/im/v1/messages`, and automatically resolves the p2p chat_id when needed" ; "`--user-id` … Requires user identity (`--as user`); not supported with bot identity" |
| lark-cli does not use the local client | https://github.com/larksuite/cli (README) | "When running, it calls Lark/Feishu Open Platform APIs." ; "OS-native keychain credential storage" ; `auth login` = OAuth (device code supported) |
| Reading the desktop client's local data | — | 文档未找到 (no official interface) |
