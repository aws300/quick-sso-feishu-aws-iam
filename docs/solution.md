# Amazon Quick × 飞书：IAM Identity Center + Lambda 登录与自动注册，Quick 读取飞书待办/未读消息，Quick Flows 自动处理

> 版本：2026-12-01 · 适用：Amazon Quick **Enterprise**（身份方式 = IAM Identity Center）
> 写法约定：每条能力都给出官方文档链接；标 **【已验证】** 的是本仓库实际跑通过的（记录见第 7 章）；标 **【文档未找到】** 的是查不到官方说明、不能当成事实用的；标 **【推断】** 的是作者的判断。逐条原文引用见 `docs/research/` 下三份调研记录。

---

## 0. 结论速览

| 问题 | 结论 | 依据 |
|---|---|---|
| IAM Identity Center（IdC）能直接接飞书 OAuth/OIDC 吗？ | **不能**。IdC 外部身份源登录只接受 **SAML 2.0**（OIDC 只出现在 Trusted Token Issuer，那是令牌交换，不是登录源）。 | [manage-your-identity-source-idp](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html)、[using-apps-with-trusted-token-issuer](https://docs.aws.amazon.com/singlesignon/latest/userguide/using-apps-with-trusted-token-issuer.html) |
| 飞书能当 SAML IdP 吗？ | **能，但在「飞书集成平台 AnyCross → 应用单点登录」里**，并且有官方「AWS 国际站」模板专门对接 IAM Identity Center；开放平台自建应用本身没有 SAML IdP 能力【文档未找到】。AnyCross 单点登录应用数量跟随飞书套件版本：基础版、商业标准版 ❌，商业专业版/企业标准版 20 个，更高版本不限。 | [AnyCross SAML](https://anycross.feishu.cn/documentation/sso/protocol/SAML)、[AWS 国际站模板](https://anycross.feishu.cn/documentation/sso/third-party/aws_user_intl_sso)、[权益表](https://anycross.feishu.cn/documentation/platform/overview) |
| IdC 会在 SAML 登录时自动建用户（JIT）吗？ | **不会**："IAM Identity Center does not perform 'just in time' creation of users"。用户必须先存在，且 SAML `NameID`（格式必须是 `emailAddress`）**必须与 IdC 用户的 UserName 完全一致**。 | [other-idps](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html)、[troubleshooting](https://docs.aws.amazon.com/singlesignon/latest/userguide/troubleshooting.html) |
| 飞书支持 SCIM 吗？ | 不支持【文档未找到】，所以"自动注册"必须由 Lambda 调 IdC Identity Store API 实现。 | [AWS 中国博客](https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/) |
| Quick 用户怎么"自动注册"？ | IdC 组 → Quick 角色映射（Admin/Author/Reader 及 Pro），组里的人即可登录 Quick；改动最多 5 分钟生效；**计费从 Quick 通过组同步发现该用户开始**，不是首次登录。 | [managing-user-access-idc](https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html)、[understanding-quick-user-billing](https://docs.aws.amazon.com/quick/latest/userguide/understanding-quick-user-billing.html) |
| 飞书有"未读消息"API 吗？ | **没有**列出未读消息或返回未读数的官方 API【文档未找到】。可行做法：用户身份**搜索消息**得到候选 → `POST /open-apis/im/v1/messages/read_status` 批量判断当前用户是否已读（该接口在开放平台没有独立文档页，但它是飞书官方远程 MCP 工具 `get-read-status` 和官方 `lark-cli +messages-read-status` 背后的接口）。 | [官方 MCP 工具列表](https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools)、[lark-cli 源码](https://github.com/larksuite/cli/blob/main/shortcuts/im/im_messages_read_status.go) |
| 飞书待办能读吗？ | 能。Task v2 `GET /open-apis/task/v2/tasks?type=my_tasks` 只返回"我负责的"，**只能用 user_access_token**。 | [任务列表](https://open.feishu.cn/document/task-v2/task/list) |
| Quick Flows 能调用自建 MCP、能定时跑吗？ | 能。Flow 的能力包括 "Connectors, including cloud and local MCP connectors"；Flow 可以挂到 **Routine** 上定时运行（最短每 15 分钟），云端运行、电脑关机也跑；**没有外部 webhook/API 触发 Flow**【文档未找到】；写操作默认要审批，审批时 Routine 会停在 "Needs input"。 | [working-with-flows](https://docs.aws.amazon.com/quick/latest/userguide/working-with-flows.html)、[working-with-routines](https://docs.aws.amazon.com/quick/latest/userguide/working-with-routines.html) |
| 本次测试账号能端到端验证飞书登录吗？ | **不能**。账号 131166810173 的 Quick 账号 `xbase` 绑定的是 IdC **account instance**（`ListPermissionSets` 返回 "not supported for account instances"）；官方文档写明更换身份源需要 **organization instance**；Quick 的身份方式创建后也不能改。生产请把 Quick 账号建在 organization instance 上。 | [manage-your-identity-source-change](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html)、[setting-up-sso](https://docs.aws.amazon.com/quick/latest/userguide/setting-up-sso.html) |

**推荐组合**：登录用 **方案 A（AnyCross SAML + Lambda 通讯录同步）**；飞书套件版本不够或希望"谁登录才开通、才计费"时用 **方案 B（Lambda 自建 SAML IdP 桥 + JIT）**。读取待办/未读与自动处理用 **本仓库的 feishu-inbox MCP（Lambda）+ Quick Flow + Routine**；需要飞书全量能力时叠加 [aws-samples/sample-lark-mcp-on-agentcore](https://github.com/aws-samples/sample-lark-mcp-on-agentcore)。

---

## 1. 总体架构

```mermaid
flowchart LR
  subgraph Feishu[飞书]
    AC[集成平台 AnyCross<br/>SAML 应用 方案A]
    OP[开放平台自建应用<br/>OAuth / 通讯录事件 / IM / Task API]
  end
  subgraph AWS
    IDC[IAM Identity Center<br/>organization instance<br/>外部身份源 = SAML]
    IS[(Identity Store<br/>用户 / 组)]
    SYNC[Lambda feishu_idc_sync<br/>通讯录事件 + 定时对账]
    BR[Lambda feishu_idc_bridge<br/>SAML IdP 桥 + JIT 方案B]
    MCP[Lambda feishu_inbox_mcp<br/>MCP Streamable HTTP + OAuth 前置]
    DDB[(DynamoDB<br/>已处理消息)]
  end
  subgraph Quick[Amazon Quick Enterprise]
    QW[Quick Web / Desktop]
    CON[MCP connector<br/>用户级 OAuth]
    FLOW[Flow + Routine<br/>每 30 分钟]
  end
  AC -- SAML 断言 --> IDC
  BR -- SAML 断言 --> IDC
  OP -- OAuth code --> BR
  OP -- contact.user.*_v3 --> SYNC
  SYNC -- CreateUser / CreateGroupMembership --> IS
  BR -- JIT CreateUser --> IS
  IDC --- IS
  IDC -- 组→角色映射 --> QW
  QW --> CON --> MCP -- user_access_token --> OP
  FLOW --> CON
  MCP --> DDB
```

| 组件 | 方案 A | 方案 B | 代码 / 模板 |
|---|---|---|---|
| 飞书登录 → SAML | AnyCross「AWS 国际站」应用 | Lambda `feishu_idc_bridge` | `src/feishu_idc_bridge/`、`infra/template.yaml` |
| 自动注册到 IdC | Lambda `feishu_idc_sync`（事件 + 定时对账） | 登录时 JIT（也可再叠加 sync 做预开通） | `src/feishu_idc_sync/`、`infra/sync.yaml` |
| Quick 角色 | IdC 组 `quick-readers` 等映射到 Quick 角色 | 同左 | Quick 控制台 / `CreateRoleMembership` |
| 读待办 / 未读 / 回复 | MCP `feishu_inbox_mcp` | 同左 | `src/feishu_inbox_mcp/`、`infra/inbox-mcp.yaml` |
| 自动处理 | Quick Flow + Routine | 同左 | 第 5 章 |

---

## 2. 前提条件与硬约束（先确认，否则后面都白做）

| # | 约束 | 官方依据 |
|---|---|---|
| C1 | Quick 账号的身份方式（IdC / IAM 联合 / AD）创建后**不能修改** | [setting-up-sso](https://docs.aws.amazon.com/quick/latest/userguide/setting-up-sso.html) "Identity methods can't be changed after your account is created." |
| C2 | IdC 更换身份源到外部 IdP 的流程要求 **organization instance**。account instance 是否支持外部 IdP：【文档未找到】，请在 IdC 控制台确认 "Change identity source" 是否可用 | [manage-your-identity-source-change](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html) "To complete this procedure, you'll need an Organization instance of IAM Identity Center." |
| C3 | 更换身份源后，该 IdC 实例上**所有应用**（例如 Kiro / Q Developer）都改为走新 IdP；已有用户、组、分配在 NameID = UserName 时保留 | [manage-your-identity-source-considerations](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html) |
| C4 | SAML NameID 格式必须是 `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress`，值必须等于 IdC UserName；断言最大 50,000 字符；IdP 证书文件最大 2,500 字符；不支持加密断言 | [other-idps](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html)、[limits](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) |
| C5 | IdC 不做 JIT，用户要预先存在 | [other-idps](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html) |
| C6 | Identity Store API 每个 API 每个实例 20 TPS | [limits](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) |
| C7 | MCP connector 需要 Enterprise 订阅创建；Professional 用户可使用别人分享的 connector | [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)、[integration-console-setup-process](https://docs.aws.amazon.com/quick/latest/userguide/integration-console-setup-process.html) |
| C8 | 飞书侧：方案 A 需要 AnyCross 单点登录权益（商业专业版 / 企业标准版及以上）且管理员有「身份集成」权限 | [AnyCross 权益](https://anycross.feishu.cn/documentation/platform/overview)、[AnyCross SAML](https://anycross.feishu.cn/documentation/sso/protocol/SAML) |
| C9 | Quick Desktop：2026-11 起管理员在 Inbound connectors 加一次 **desktop connector**，Desktop 沿用 Web 的 SSO，不再需要 Keycloak/OIDC 中转 | [desktop-enterprise-setup](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)、参考手册《AWS Quick 企业端到端落地实践手册》 |

---

## 3. 第一部分：飞书账号登录 Quick + 自动注册 Quick 用户

### 3.1 Quick 用户是怎么来的（两种方案共用）

1. 在 IdC 建组，例如 `quick-readers`、`quick-authors`、`quick-admins`。
2. 在 Quick 管理台 **Manage users → Manage role groups** 把组映射到角色，或调用 API：
   `aws quicksight create-role-membership --aws-account-id <id> --namespace default --role READER_PRO --member-name quick-readers`
   （[CreateRoleMembership](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateRoleMembership.html)，角色取值 `ADMIN | AUTHOR | READER | ADMIN_PRO | AUTHOR_PRO | READER_PRO`）。
3. 组里的用户即可登录 Quick；同一用户在多个组里取最高角色；用户/组变更**最多 5 分钟**生效（[managing-user-access-idc](https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html)）。
4. 计费：**"billing begins when AWS Quick detects the user through group synchronization"**；月中移除按整月计（[understanding-quick-user-billing](https://docs.aws.amazon.com/quick/latest/userguide/understanding-quick-user-billing.html)）。所以"同步进映射组的人"会被计费，同步范围要收紧。
5. 离职：从组里移除 → 用户进入 Quick **Inactive users**，资产保留（[user-lifecycle-data-handling](https://docs.aws.amazon.com/quick/latest/userguide/user-lifecycle-data-handling.html)）。
6. 角色调整：IdC 模式下改组即可升降级。参考手册的踩坑：IAM 联合模式下 `UpdateUser` 不能降级，所以本方案坚持 IdC + 组。
7. `RegisterUser` 对 IdC 账号是否可用：【文档未找到】，不要依赖。

**【已验证】** 在测试账号里读到：`list-role-memberships` 显示 ADMIN / ADMIN_PRO → 组 `pro`；Quick 里 3 个用户 `IdentityType = IAM_IDENTITY_CENTER`；IdC 中 Quick 应用 `AssignmentRequired = true`，分配给组 `pro`。

### 3.2 方案 A（推荐）：飞书 AnyCross SAML + Lambda 通讯录同步

```mermaid
sequenceDiagram
  participant U as 员工浏览器
  participant Q as Amazon Quick
  participant I as IAM Identity Center
  participant F as 飞书 AnyCross（AWS 国际站应用）
  participant L as Lambda feishu_idc_sync
  participant S as Identity Store
  Note over L,S: 入职 / 加入"Quick 用户"部门时
  F-->>L: contact.user.created_v3 / updated_v3（加密 + 签名）
  L->>S: GetUserId(userName=email) → CreateUser → CreateGroupMembership(quick-readers)
  Note over U,I: 登录
  U->>Q: 打开 Quick
  Q->>I: SP-initiated
  I->>F: SAML AuthnRequest（HTTP-Redirect）
  F->>U: 飞书登录 / 免登
  F->>I: SAML Response（NameID = 企业邮箱，emailAddress 格式）
  I->>Q: 会话（按组映射角色）
```

**飞书侧（AnyCross）**
1. 飞书集成平台 → 身份集成 → 应用单点登录 → 新建 → 选模板「AWS 国际站」（[文档](https://anycross.feishu.cn/documentation/sso/third-party/aws_user_intl_sso)）。
2. 填 IdC 的 **ACS URL**、**Issuer URL**、**AWS access portal URL**（在 IdC 更换身份源向导的 *Service provider metadata* 里）。
3. 「帐号关联标识」选 **企业邮箱**（或邮箱）——它要等于 IdC UserName（文档原文："飞书用通讯录的「邮箱」…和 AWS 的 IAM 用户信息里的「Username」字段的值进行匹配关联"）。
4. **Name ID Format 改成 `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress`**：AnyCross 默认是 `unspecified`（文档："Name ID Format 预设值为 …unspecified，也支持用户自定义"），而 IdC 要求 emailAddress（C4）。
5. 「访问授权 → 应用访问控制」只放开需要用 Quick 的成员。
6. 下载飞书 SAML 元数据。

**AWS 侧**
1. IdC → Settings → Identity source → Actions → Change identity source → External identity provider → 上传飞书元数据（[how-to-connect-idp](https://docs.aws.amazon.com/singlesignon/latest/userguide/how-to-connect-idp.html)）。Provisioning 保持 **Manual**（不开 SCIM）。
2. 建组并做角色映射（3.1）。
3. 部署同步 Lambda（`infra/sync.yaml`，见第 6 章），飞书开放平台自建应用配置：
   - 事件与回调 → 请求地址 = 输出 `EventRequestUrl`；订阅 `contact.user.created_v3`、`contact.user.updated_v3`、`contact.user.deleted_v3`（[created](https://open.feishu.cn/document/server-docs/contact-v3/user/events/created)、[updated](https://open.feishu.cn/document/server-docs/contact-v3/user/events/updated)、[deleted](https://open.feishu.cn/document/server-docs/contact-v3/user/events/deleted)）；
   - 配置 **Encrypt Key** 与 **Verification Token**，存入 Secrets Manager（键 `feishu_encrypt_key`、`feishu_verification_token`、`feishu_app_secret`）；
   - 权限：`contact:contact.base:readonly`（订阅事件、按部门列用户）、`contact:user.email:readonly`（`email` 字段）、企业邮箱字段按事件文档要求开 `contact:contact:readonly_as_app` 或 `contact:user.base:readonly`；
   - **通讯录权限范围**只包含 Quick 用户所在部门（事件只推送范围内用户："用户必须在应用的通讯录权限范围内，应用才可以发送该用户的信息变更事件"）。
4. 首次全量导入：`aws lambda invoke --function-name <SyncFunction> --payload '{"action":"reconcile"}' out.json`；之后 EventBridge 每 6 小时对账一次。
5. Quick Desktop：Web SSO 通了以后在 Quick 管理台 Inbound connectors 加 desktop connector（C9）。

**同步 Lambda 用到的 API（全部有官方文档）**

| 用途 | API | Token / 权限 | 文档 |
|---|---|---|---|
| 事件解密 | AES-256-CBC，key = SHA256(Encrypt Key)，密文 = base64(iv+data) | — | [将事件发送至开发者服务器](https://open.feishu.cn/document/event-subscription-guide/event-subscriptions/event-subscription-configure-/choose-a-subscription-mode/send-notifications-to-developers-server) |
| 签名校验 | `sha256(timestamp + nonce + encrypt_key + body)` 对比 `X-Lark-Signature` | — | [Encrypt Key 加密配置示例](https://open.feishu.cn/document/server-docs/event-subscription-guide/event-subscription-configure-/encrypt-key-encryption-configuration-case) |
| 地址校验 | `type=url_verification`，1 秒内原样返回 `challenge` | — | 同上第一篇 |
| 定时对账：应用凭证 | `POST /open-apis/auth/v3/tenant_access_token/internal` | app_id + app_secret | [tenant_access_token_internal](https://open.feishu.cn/document/server-docs/authentication-management/access-token/tenant_access_token_internal) |
| 定时对账：列部门直属用户 | `GET /open-apis/contact/v3/users/find_by_department`（page_size ≤ 50，按应用通讯录范围过滤） | tenant_access_token | [find_by_department](https://open.feishu.cn/document/server-docs/contact-v3/user/find_by_department) |
| 查用户 | `identitystore:GetUserId`（`userName`） | IAM | [GetUserId](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_GetUserId.html) |
| 建用户 | `identitystore:CreateUser`（`UserName`=邮箱、`DisplayName`、`Name`、一个 `Emails`；在 IdC 中 DisplayName/Name 必填） | IAM | [CreateUser](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_CreateUser.html) |
| 加组 | `identitystore:CreateGroupMembership`、`IsMemberInGroups`、`GetGroupId` | IAM | [CreateGroupMembership](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_CreateGroupMembership.html) |
| 离职 | `ListGroupMembershipsForMember` + `DeleteGroupMembership`（可选 `DeleteUser`）；注意删除/禁用不会结束已有会话 | IAM | [DeleteUser](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/API_DeleteUser.html)、[end-active-sessions](https://docs.aws.amazon.com/singlesignon/latest/userguide/end-active-sessions.html) |

逻辑（`src/feishu_idc_sync/handler.py`）：`created/updated` 且在 `SYNC_DEPARTMENT_IDS` 内 → 建用户 + 加 `DEFAULT_GROUPS`；`status.is_resigned / is_frozen / is_exited` 或 `deleted` → 移出全部组（Quick 变 Inactive），`DELETE_ON_REMOVE=true` 时再删用户。邮箱变更不会自动改 UserName（IdC 以 UserName 匹配 NameID），需要人工处理。

> 社区参考实现：[hhhsummer6967/feishu-idp-sync-to-aws](https://github.com/hhhsummer6967/feishu-idp-sync-to-aws)（定时拉飞书通讯录，写 IdC 的 SCIM 端点）。本仓库改为事件驱动 + Identity Store API，离职能在分钟级生效。

### 3.3 方案 B：Lambda 自建 SAML IdP 桥（飞书 OAuth + 登录时 JIT 注册）

适用：飞书套件版本没有 AnyCross 单点登录权益；或希望"员工第一次登录 Quick 时才开通"（只有真正登录的人才进映射组、才计费）。

```mermaid
sequenceDiagram
  participant U as 员工浏览器
  participant I as IAM Identity Center
  participant B as Lambda feishu_idc_bridge（Function URL）
  participant F as 飞书 OAuth
  participant S as Identity Store
  U->>I: 打开 Quick / access portal
  I->>B: GET /saml/sso?SAMLRequest=…（HTTP-Redirect）
  B->>B: 校验 ACS / Issuer 是本 IdC；生成 PKCE + 签名 state + 浏览器 nonce cookie
  B->>U: 302 accounts.feishu.cn/open-apis/authen/v1/authorize
  U->>F: 飞书登录（客户端内免确认）
  F->>B: GET /callback?code&state
  B->>F: POST accounts.feishu.cn/oauth/v3/token（code + code_verifier）
  B->>F: GET open.feishu.cn/open-apis/authen/v1/user_info
  B->>B: 校验 tenant_key / 邮箱域
  B->>S: GetUserId → 不存在则 CreateUser + CreateGroupMembership
  B->>U: 自动 POST SAMLResponse（RSA-SHA256 签名断言，NameID=企业邮箱）
  U->>I: ACS
```

**飞书开放平台（自建应用 → 网页应用）**
- 安全设置 → 重定向 URL：`https://<bridge>/callback`（最多 300 个，不支持通配）。
- 权限：`contact:user.employee:readonly`（`enterprise_email`）和/或 `contact:user.email:readonly`（`email`）——[user_info 字段权限](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)。
- 可用范围：只放 Quick 用户（范围外的人授权时报 20010）；改权限/范围需发版并由管理员审核。

**用到的 API**

| 步骤 | API | 说明 | 文档 |
|---|---|---|---|
| 授权码 | `GET https://accounts.feishu.cn/open-apis/authen/v1/authorize` | 参数 `client_id`、`redirect_uri`、`state`、`code_challenge`、`code_challenge_method=S256`；授权码 5 分钟有效、一次性 | [obtain-oauth-code](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code) |
| 换 token | `POST https://accounts.feishu.cn/oauth/v3/token`（form 编码，`client_secret` 放 body） | v2 `open-apis/authen/v2/oauth/token` 已是「历史版本」；v3 遵循 RFC 6749，且严格校验 PKCE | [v3](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3)、[v2 历史版本](https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token) |
| 用户信息 | `GET https://open.feishu.cn/open-apis/authen/v1/user_info` | `open_id`、`union_id`、`tenant_key`、`email`、`enterprise_email`、`name` | [user_info](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) |
| JIT | `identitystore:GetUserId / DescribeUser / CreateUser / GetGroupId / IsMemberInGroups / CreateGroupMembership` | 只在**新建用户时**加默认组，管理员之后调组不会被覆盖 | 3.2 表 |
| SAML | 自签名证书，断言签名 RSA-SHA256 + exclusive C14N；HTTP-POST 绑定 | IdC 文档未写签名算法【文档未找到】，RSA-SHA256 是通用要求；IdC 支持同时导入两张证书轮换 | [rotatesamlcert](https://docs.aws.amazon.com/singlesignon/latest/userguide/rotatesamlcert.html) |

**安全设计（均有测试覆盖）**：只向配置的 IdC ACS 发断言（外来 AuthnRequest → 400）；state 用 HMAC 签名、10 分钟过期，并绑定浏览器 HttpOnly cookie，防登录 CSRF；PKCE S256；`ALLOWED_TENANT_KEYS` 限制只接受本企业；`EMAIL_FIELDS` 默认优先 `enterprise_email`（管理员分配），避免个人邮箱冒用；`DescribeUser` 为 `DISABLED` 时拒绝。

**已知限制**
1. Quick 组变更最多 5 分钟生效：全新用户第一次登录时 IdC 已放行，但 Quick 可能还没同步到角色【推断】。缓解：同时部署 3.2 的 sync Lambda 做预开通，JIT 只兜底；或首登提示"账号开通中，请 5 分钟后重试"。
2. 本仓库未在真实 IdC 外部身份源上跑通（C2），上线前必须在 organization instance 上做 PoC。
3. 单点登出不支持（飞书 AnyCross 也不支持 SLO）。

### 3.4 方案选型

| 维度 | 方案 A：AnyCross SAML + sync | 方案 B：Lambda SAML 桥 + JIT |
|---|---|---|
| 飞书版本要求 | 商业专业版 / 企业标准版及以上 | 任意（只要能建自建应用） |
| 需维护的 IdP 代码 | 无（飞书托管） | 有（Lambda + 签名证书轮换） |
| 自动注册 | 事件/定时同步，**提前**建好 | 首次登录 JIT |
| Quick 计费范围 | 同步进映射组的人都计费 | 只有登录过的人计费 |
| 首登体验 | 好（已预开通） | 可能遇到 5 分钟延迟（见限制 1） |
| 离职收回 | 事件驱动，分钟级 | 需要叠加 sync 或定时清理 |
| 推荐 | **默认** | 无 AnyCross 权益 / 需要按登录计费 |

---

## 4. 第二部分：Quick 读取飞书待办、未读消息

### 4.1 飞书能力核对

| 能力 | API | Token | 权限 scope | 限制 | 文档 |
|---|---|---|---|---|---|
| 我负责的任务 | `GET /open-apis/task/v2/tasks?type=my_tasks&completed=false` | 仅 user | `task:task:read` | 只支持 `my_tasks`；page_size 1–100；1000 次/分 | [task list](https://open.feishu.cn/document/task-v2/task/list) |
| 创建任务 | `POST /open-apis/task/v2/tasks`（`members[].role=assignee`，`due.timestamp` 毫秒） | user / tenant | `task:task:write` | 10 次/秒 | [task create](https://open.feishu.cn/document/task-v2/task/create) |
| 完成任务 | `PATCH /open-apis/task/v2/tasks/:guid`，`update_fields=["completed_at"]` | user / tenant | `task:task:write` | 只能整体完成 | [task patch](https://open.feishu.cn/document/task-v2/task/patch) |
| 搜索消息（候选） | `POST /open-apis/im/v1/messages/search`，filter：`time_range`、`chat_type=p2p/group`、`is_at_me` | 仅 user | `search:message` | **100 次/分钟**；page_size ≤ 30 | [messages/search](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search) |
| 是否已读 | `POST /open-apis/im/v1/messages/read_status`，body `{"message_ids": [...≤50]}` → `items[].is_read` | 仅 user | `im:message:readonly` / `im:message` / `im:message:get_as_user` | 开放平台无独立文档页【文档未找到】；接口路由真实存在【已验证：无效 token 返回 99991668，而虚构路径返回 404】 | [官方 MCP get-read-status](https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools)、[lark-cli 说明](https://github.com/larksuite/cli/blob/main/skills/lark-im/references/lark-im-message-read-status.md) |
| 读消息内容 | `GET /open-apis/im/v1/messages/:message_id` | user / tenant | `im:message:readonly` + `im:message.p2p_msg:get_as_user` / `im:message.group_msg:get_as_user` | 不含已读字段 | [message get](https://open.feishu.cn/document/server-docs/im-v1/message/get)、[message list](https://open.feishu.cn/document/server-docs/im-v1/message/list) |
| 以用户身份回复 | `POST /open-apis/im/v1/messages/:message_id/reply` | user / tenant | `im:message` + `im:message.send_as_user` | 同一用户/群 5 QPS | [reply](https://open.feishu.cn/document/server-docs/im-v1/message/reply) |

为什么不用事件：`im.message.receive_v1` 只推给**机器人**（发给机器人的单聊、@机器人、机器人所在群的消息），收不到员工与他人的私聊；`im.message.message_read_v1` 只针对机器人自己发的单聊（[receive](https://open.feishu.cn/document/server-docs/im-v1/message/events/receive)、[message_read](https://open.feishu.cn/document/server-docs/im-v1/message/events/message_read)）。所以"某员工的未读"只能以该员工的 user_access_token 主动查询。

**"未读消息"推导算法**（`src/feishu_inbox_mcp/tools.py::list_unread`）：
1. `user_info` 取自己的 `open_id`；
2. 在时间窗内（默认 24h，最长 7 天）搜索 `chat_type=p2p` 和 `chat_type=group + is_at_me=true`；
3. 去掉自己发的；
4. 每 50 条调一次 `read_status`，保留 `is_read=false`；
5. 去掉已被 Flow 标记处理的（DynamoDB，14 天 TTL）；
6. 按时间倒序取前 N 条，逐条 `GET message` 取正文（text/post 转纯文本）。

覆盖范围说明：只覆盖"单聊 + 群里 @我"，不扫描群里未 @ 我的全部消息（飞书客户端的"未读"更宽，这里是刻意收窄以控制调用量）；`scope=all` 可放宽。

### 4.2 接入方式对比

| 方式 | 待办 | 未读 | 回复 | 认证 | 结论 |
|---|---|---|---|---|---|
| 飞书官方远程 MCP `https://mcp.feishu.cn/mcp` | ❌ 无 task 工具 | ✅ `search-messages` + `get-read-status` | ❌ 无发送 | 文档写的是 `X-Lark-MCP-UAT/TAT` 请求头（Quick 云端 connector **不支持自定义请求头**）；实测服务端也支持 MCP OAuth（发布了 `oauth-protected-resource`，授权服务器 `accounts.feishu.cn/mcp`），该方式【文档未找到】 | 只读场景可以试，缺待办和回复 |
| [aws-samples/sample-lark-mcp-on-agentcore](https://github.com/aws-samples/sample-lark-mcp-on-agentcore)（[博客](https://aws.amazon.com/cn/blogs/china/amazon-quick-build-mcp-service-design-practice/)） | ✅ | 通过 Tier2 `lark_invoke` 间接 | ✅ | 自带 OAuth 层 + Secrets Manager 存 token + 定时刷新 | 全量飞书能力的生产方案 |
| **本仓库 `feishu_inbox_mcp`（Lambda）** | ✅ | ✅ 一次调用直接返回未读 | ✅ | Quick 持有飞书 token；Lambda 只做 OAuth 发现/转发，无状态 | **本场景（收件箱分拣）推荐** |
| OpenAPI connector 直连 open.feishu.cn | ✅ | 需多步编排 | ✅ | 飞书 OAuth 无 RFC 8414 元数据【已验证 404】 | 不推荐 |

Quick 侧 MCP 约束（[mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)）：只支持远程服务器（Streamable HTTP 优先）；每个服务器最多 100 个工具；单次调用固定 5 分钟超时（超时报 424）；不支持自定义 HTTP 头；不重试；工具 `inputSchema` 必须是 JSON Schema Draft 7+；工具改动后需手动 Sync；OAuth 用 PKCE S256 + RFC 8707 resource，并通过 RFC 9728 元数据自动发现，**scope 取自元数据而不是 401 挑战**。

### 4.3 本仓库 MCP 工具清单

| 工具 | 只读 | 调用的飞书 API | 说明 |
|---|---|---|---|
| `feishu_list_my_tasks` | ✅ `readOnlyHint` | Task v2 list | 默认只列未完成 |
| `feishu_list_unread_messages` | ✅ `readOnlyHint` | user_info → messages/search ×N → read_status → message get | 返回 message_id、chat_id、发送者、时间、正文 |
| `feishu_get_chat_history` | ✅ `readOnlyHint` | search/v1/user → messages/search（p2p + from_ids）或 chat_p2p/batch_query → im/v1/messages | 我和某人（姓名或 open_id）或某个 chat_id 在某天（默认今天）的聊天记录，按时间升序；重名时返回候选人，详见 4.5 |
| `feishu_reply_message` | ✍️ | messages/:id/reply（用户身份，text） | |
| `feishu_create_task` | ✍️ | Task v2 create（负责人 = 自己） | 例如"回复张三的报价问题" |
| `feishu_complete_task` | ✍️ | Task v2 patch completed_at | |
| `feishu_mark_messages_handled` | ✍️（不改飞书） | DynamoDB | 让下一次 Routine 跳过已处理消息（Flow 之间没有记忆："Flow runs do not use memory"） |

只读工具带 `readOnlyHint`：Quick 把带该标注的工具视为读任务，不弹确认；写任务默认 "Ask each time"，用户可自行调整（[integrations-connectors](https://docs.aws.amazon.com/quick/latest/userguide/integrations-connectors.html)）。

### 4.4 OAuth：为什么 MCP Lambda 前面加了一层"OAuth 前置"

飞书自建应用 OAuth 没有 RFC 8414 / OIDC 元数据（`accounts.feishu.cn/.well-known/oauth-authorization-server` 和 `/.well-known/openid-configuration` 都返回 404【已验证】），而 Quick 从 MCP 服务器的 RFC 9728 元数据里取 scope、会带 RFC 8707 `resource` 参数。为此 MCP Lambda 额外提供：

| 路径 | 作用 |
|---|---|
| `GET /.well-known/oauth-protected-resource` | `resource=<base>/mcp`，`authorization_servers=[<base>]`，`scopes_supported`=工具需要的飞书 scope |
| `GET /.well-known/oauth-authorization-server` | 声明 `/oauth/authorize`、`/oauth/token`、S256、`client_secret_post/basic` |
| `GET /oauth/authorize` | 302 到飞书 authorize，**强制带上所需 scope**，透传 PKCE，丢弃 `resource` |
| `POST /oauth/token` | 转发到 `accounts.feishu.cn/oauth/v3/token`（form，`client_secret` 放 body；Basic 认证会被改写，避免飞书 20070 "Basic 与 client_secret 同时使用"） |
| `POST /mcp` | MCP JSON-RPC；无 token 返回 401 + `WWW-Authenticate: Bearer resource_metadata=…` |

这一层**不存 token**：Quick 保存飞书 access/refresh token，每次调用带 `Authorization: Bearer <飞书 user_access_token>`，Lambda 直接用它调飞书。飞书 refresh_token 一次性使用（"仅能使用一次"），标准 OAuth 客户端刷新后会保存新 refresh_token。Quick 的刷新实现细节【文档未找到】，PoC 时要观察 7 天以上。

**Quick 中的配置**（Integrations → Actions → MCP，[mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)）
- MCP server endpoint：`https://<McpUrl>/mcp`
- Authentication：**User authentication**
- Client ID / Client Secret：飞书自建应用 App ID / App Secret
- Authorization URL：`https://<McpUrl>/oauth/authorize`
- Token URL：`https://<McpUrl>/oauth/token`
- Redirect URL：`https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback`（按 Quick 区域替换；**要加到飞书应用「安全设置 → 重定向 URL」**，见 [slack-integration](https://docs.aws.amazon.com/quick/latest/userguide/slack-integration.html) 给出的回调格式）
- 飞书应用开通 scope：`offline_access task:task:read task:task:write im:message im:message:readonly im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user im:message.send_as_user search:message contact:user:search`，发版并由管理员审批。

### 4.5 获取"我和某个人今天的聊天记录"（2026-12-01 补充调研）

**有官方接口**：`GET /open-apis/im/v1/messages`「获取会话历史消息」，文档原文"获取指定会话（包括单聊、群组）内的历史消息（即聊天记录）"，**支持 user_access_token**（[message list](https://open.feishu.cn/document/server-docs/im-v1/message/list)）。

| 步骤 | API | Token / 权限 | 文档状态 |
|---|---|---|---|
| ① 找到对方 open_id（按姓名） | `GET /open-apis/search/v1/user?query=张三` | 仅 user；`contact:user:search` | 有文档：[搜索用户](https://open.feishu.cn/document/server-docs/contact-v3/user/search-users) |
| ①' 或按邮箱/手机号 | `POST /open-apis/contact/v3/users/batch_get_id` | 仅 tenant | 有文档：[batch_get_id](https://open.feishu.cn/document/server-docs/contact-v3/user/batch_get_id) |
| ② 拿到"我和他"的单聊 chat_id（写法 A） | `POST /open-apis/im/v1/messages/search`，filter `chat_type=p2p` + `from_ids=[对方]`（或 `chat_ids`），从结果 `meta_data.chat_id` 取 | 仅 user；`search:message` | 有文档；前提是两人之间有可搜到的消息 |
| ② 写法 B | `POST /open-apis/im/v1/chat_p2p/batch_query?chatter_id_type=open_id`，body `{"chatter_ids":["ou_…"]}` → `p2p_chats[].chat_id` | user | **开放平台无文档页**【文档未找到】；官方 lark-cli `im +chat-messages-list --user-id` 内部就调用它（[源码](https://github.com/larksuite/cli/blob/main/shortcuts/im/helpers.go)）；无效 token 调用返回 99991668，虚构路径返回 404【已验证：路由存在】 |
| ③ 拉今天的记录 | `GET /open-apis/im/v1/messages?container_id_type=chat&container_id=<chat_id>&start_time=<今天0点秒级>&end_time=<现在>&sort_type=ByCreateTimeAsc&page_size=50` | user：`im:message` 或 `im:message:readonly`，**另需** `im:message.p2p_msg:get_as_user`（群聊则 `im:message.group_msg:get_as_user`） | 有文档；1000 次/分、50 次/秒 |

注意：
- 文档里"单聊 chat_id 需以机器人身份获取"那段说的是**机器人与用户**的单聊（[chat-id 说明](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/chat-id-description)）；员工与员工的单聊只能用该员工本人的 user_access_token 读，也就是只能读"我自己参与的"会话。
- 开启保密模式（禁止复制）的会话、密聊不能获取（错误码 231203；官方远程 MCP 的 `get-messages` 也写明"不支持获取密聊、保密模式消息"）。
- `thread` 容器不支持时间范围；话题群里用 `chat` 只拿到话题根消息，回复要再按 `thread_id` 拉。
- 返回体没有已读标记，要判断已读，见 4.1 的 `read_status`。

**飞书 CLI 能不能"通过本地飞书客户端"拿？不能，它也不读本地客户端。** 官方 [larksuite/cli](https://github.com/larksuite/cli) README 原文："When running, it calls Lark/Feishu Open Platform APIs"。登录方式是 OAuth（`auth login`，支持 device code），凭证放在操作系统 keychain。`im +chat-messages-list --user-id ou_xxx --start 2026-12-01 --as user` 能一条命令拿到"我和某人今天的聊天"，但底层就是上面的 ②B + ③。所以权限、可见范围和保密会话的限制跟直接调 API 完全一样；它还要一个开了上述 scope 的飞书应用，并由本人授权。直接读飞书桌面客户端本地数据（本地缓存/数据库）没有任何官方接口或文档【文档未找到】，不建议做：不受支持，也绕开了企业的权限与审计。

**已实现为 MCP 工具 `feishu_get_chat_history`**（`src/feishu_inbox_mcp/tools.py::chat_history`）：

| 参数 | 说明 |
|---|---|
| `person` | 姓名（走 ① 搜索用户，精确同名唯一时直接用；多人匹配返回 `status=ambiguous` + 候选 open_id 列表，再用 open_id 调一次）或 `ou_…` open_id |
| `chat_id` | 直接给 `oc_…`（群聊或单聊），与 `person` 二选一 |
| `date` | `YYYY-MM-DD`，默认今天（Asia/Shanghai）；今天的窗口是 00:00 到现在 |
| `start` / `end` | ISO 8601，覆盖 `date` |
| `limit` | 默认 200，最大 500；超过时 `truncated=true` |

返回 `chat_id`、`resolved_by`（`messages/search` 或 `chat_p2p/batch_query`，便于审计用了哪条路）、`window`，以及每条消息的 `time`、`from`（`me` 或对方姓名）、`msg_type`、`text`（text/post 转纯文本，撤回的显示 `[recalled]`）、`thread_id`。会话 ID 先走有文档的 ②A，搜不到再走 ②B。

在 Quick 里可以直接问："总结一下我今天和张三聊了什么，有没有我答应要做的事"；也可以在 5.2 的 Flow 里加一步：对 B 类消息先调 `feishu_get_chat_history(person=发送人 open_id)` 拿上下文再起草待办。所需 scope `contact:user:search`、`im:message.p2p_msg:get_as_user` 已加入 4.4 列表与 `oauth.py` 默认 scope。

---

## 5. 第三部分：用 Quick Flow 自动处理一部分飞书未读消息

### 5.1 Quick Flows / Routines 能力核对

| 能力 | 结论 | 文档原文 |
|---|---|---|
| Flow 调 MCP | ✅ | "Connectors, including cloud and local MCP connectors." / "Each step has its own access to capabilities." |
| 步骤类型 | Agent 步骤 + 确定性步骤；逻辑 Condition / Match / Loop / While / Parallel | [working-with-flows](https://docs.aws.amazon.com/quick/latest/userguide/working-with-flows.html) |
| 以谁的身份 | "A flow runs as the user who runs it, and it uses that user's access." → 用户级飞书 OAuth 在定时运行中可用 | 同上 |
| 定时 | 挂到 Routine；"A schedule can run as often as every 15 minutes"；可选星期几，不能选每月某日；可设"有新内容才运行" | [working-with-routines](https://docs.aws.amazon.com/quick/latest/userguide/working-with-routines.html) |
| 无人值守 | "Routines run in the cloud, so they run at their configured time even when your computer is off." | 同上 |
| 触发器 | 只有 schedule、入站邮件、Quick 事件（文件上传到 Space、Flow 执行完成）；**外部 webhook / 启动 Flow 的 API：【文档未找到】** | 同上 |
| 审批 | "When a step needs your approval, the run shows Needs input and pauses"；Smart Approvals 只在 Desktop / 移动端，对"发到组织外、删除"等关键操作仍转人工 | [smart-approvals](https://docs.aws.amazon.com/quick/latest/userguide/smart-approvals.html) |
| 记忆 | "Flow runs do not use memory, so each run starts fresh." → 用 `feishu_mark_messages_handled` 做跨次去重 | working-with-flows |
| 限额 | 每人最多 100 个 Flow、20 个定时任务；Flow 运行消耗 agent hours（Essentials 1 / Professional 8 / Enterprise 18 小时/人/月，Enterprise 超额 $3/小时） | [usage-limits](https://docs.aws.amazon.com/quick/latest/userguide/usage-limits.html)、[pricing](https://aws.amazon.com/quick/pricing/) |
| 必须发布 | "You must publish a flow before you can share it or run it on a routine." | working-with-flows |

Quick Automate（企业级集中自动化，支持 cron 与 `StartAutomationJob` API）可以用 Custom MCP connector，但凭证是自动化组级别的服务凭证，**按用户 OAuth 在 Automate 中是否可用【文档未找到】**，因此"处理每个员工自己的未读"用 Flows；"处理发给某个飞书机器人的消息"这类组织级场景才考虑 Automate（[deploying-automations](https://docs.aws.amazon.com/quick/latest/userguide/deploying-automations.html)）。

### 5.2 Flow 设计：「飞书未读分拣」

在 Quick 里用对话创建 Flow（"Describe a process in chat … and Quick builds the flow"），可直接粘贴下面的描述：

```text
建一个 flow「飞书未读分拣」，每一步只能使用 Feishu inbox 连接器：
1. 调用 feishu_list_unread_messages(hours=2, scope="p2p_and_at_me", limit=30)。没有消息就结束。
2. 对每条消息分类，输出 JSON：{message_id, category, reason, reply_text?, task_summary?}
   A 可直接答复：只是确认收到、约时间确认、可以用一句话回答且不涉及承诺/金额/审批/人事/外部客户；
   B 需要我处理：需要我做事或给出决定 → 生成一条待办标题（含发送人和要点）；
   C 仅通知：系统/机器人通知、群公告类 @所有人；
   D 敏感：涉及合同、价格、薪酬、人事、法务、外部客户，或你没把握 → 不做任何动作。
3. 循环 A：调用 feishu_reply_message 回复 reply_text（以"[自动回复]"开头）。
4. 循环 B：调用 feishu_create_task(summary=task_summary, due=今天 18:00)。
5. 对 A、B、C 的 message_id 调用 feishu_mark_messages_handled(note=category)。
6. 输出汇总：每类数量；D 类逐条列出发送人、时间、摘要和建议回复，交给我人工处理。
```

挂到 Routine：工作日、每 30 分钟；结果发到 Feed。

**审批策略（分阶段）**
- 第 1 阶段：`feishu_create_task`、`feishu_mark_messages_handled` 在连接器里设为不必每次询问（写任务默认 "Ask each time (can be changed by the user)"）；`feishu_reply_message` 保持询问 → A 类回复会让运行停在 "Needs input"，在 Feed 里批准即可。
- 第 2 阶段：观察分类准确率后，再放开 `feishu_reply_message`，或在 Desktop / 移动端开启 Smart Approvals。
- 安全文档提醒：逐次确认 "available but not universal"，网页端按需动作可能立即执行（[sec-agentic-security](https://docs.aws.amazon.com/quick/latest/userguide/sec-agentic-security.html)）——所以 D 类"不做任何动作"写在指令里，而不是只靠审批。

**容量估算**【推断】：每次运行至少 2 次搜索（每页 30 条，多页更多）+ ⌈候选/50⌉ 次 read_status + 每条未读 1 次 message get。消息搜索 100 次/分钟是应用级限额，几百人同时在整点/半点运行可能触发 99991400 限流：Routine 时间要错开，或把窗口从 2 小时缩到 1 小时。agent hours 消耗与步骤数、模型推理时长有关，按文档没法事先算准，PoC 时用 Quick 管理台用量数据测。

---

## 6. 部署（本仓库）

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
scripts/build.sh                     # arm64 Lambda 包：build/lambda
# 签名证书 + state key + 飞书 secret（方案 B）
FEISHU_APP_SECRET=*** .venv/bin/python scripts/make_secret.py feishu-idc-bridge us-east-1
aws cloudformation package --template-file infra/template.yaml --s3-bucket <bucket> --output-template-file build/bridge.yaml
aws cloudformation deploy --template-file build/bridge.yaml --stack-name feishu-idc-bridge \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND --parameter-overrides \
  IdentityStoreId=d-xxxxxxxxxx IdcAcsUrl=<ACS> IdcIssuerUrl=<Issuer> FeishuAppId=cli_xxx \
  SecretArn=<arn> DefaultGroups=quick-readers AllowedTenantKeys=<tenant_key>
# 方案 A 的同步：infra/sync.yaml；MCP：infra/inbox-mcp.yaml（同样 package + deploy）
```

- 方案 B：把 `https://<BridgeUrl>/saml/metadata` 下载后上传到 IdC 外部身份源；IdC 给出的 ACS/Issuer 回填到栈参数。
- 生产建议在 Function URL 前加 CloudFront + 自定义域名（设置 `BASE_URL` / `PUBLIC_BASE_URL`），IdP entityID 才不会随函数重建而变化。

---

## 7. 验证记录（2026-12-01，账号 131166810173 / us-east-1）

| # | 验证项 | 方法 | 结果 |
|---|---|---|---|
| V1 | SAML 响应能被独立 SP 实现接受 | `tests/test_saml.py`：python3-saml（OneLogin，libxmlsec1）校验签名、Destination、Audience、InResponseTo、NameID 格式 | ✅；篡改 NameID、错 Audience、错 InResponseTo 均被拒 |
| V2 | 桥的完整流程 | `tests/test_flow.py`：IdC 形态 AuthnRequest → 飞书（本地仿真，v3 form 编码）→ JIT → 自动 POST | ✅；state 跨浏览器、坏 code、外企业 tenant、外来 ACS 全部拒绝 |
| V3 | JIT 代码打真实 Identity Store | `scripts/verify_idc_jit.py`：临时组 + 临时用户，两次调用验证幂等，随后删除（`docs/verify-idc-jit.log`） | ✅ 第 1 次 created=True，第 2 次 False；成员关系只加一次 |
| V4 | 部署到真实 Lambda（arm64，lxml/signxml）端到端 | 临时栈 + 临时"飞书仿真" Lambda；桥用**自己的 IAM 角色**在真实 IdC 建用户；SAML 响应用 `/saml/metadata` 里的证书校验（`docs/verify-e2e-deployed.log`） | ✅ `CreatedBy` = 桥的角色；之后栈、密钥、S3、日志、临时用户/组全部删除。注：这次部署时换 token 还走 v2 端点，之后才改为 v3；v3 由 V2（本地）和 V5（真实端点）覆盖 |
| V5 | 飞书端点真实存在、错误形态与代码一致 | 无凭证调用：authorize 200；v2/v3 token → `20003 invalid_grant`；user_info → `20005`；read_status → `99991668`（虚构路径 404）；OIDC/RFC 8414 元数据 404 | ✅ |
| V6 | MCP 协议兼容 | `tests/test_mcp.py`：**官方 MCP Python SDK** 客户端经 Streamable HTTP 调用全部 7 个工具；未读推导（过滤已读、本人消息、已处理）；聊天记录（按姓名解析、重名候选、②A→②B 回退、指定日期窗口、post 转文本、撤回） | ✅ 协商协议 2025-06-18 |
| V7 | MCP OAuth 发现与令牌转发 | `tests/test_mcp_oauth.py`：SDK `OAuthClientProvider` 走 RFC 9728 → RFC 8414 → `/oauth/authorize`（PKCE S256）→ `/oauth/token`（post 与 basic 两种）→ 带 token 调工具 | ✅ |
| V8 | MCP 部署到真实 Lambda 并访问真实飞书 | 临时栈；SDK 客户端 initialize / tools/list / tools/call，飞书返回的无效 token 错误被映射为工具错误；无 token 401（`docs/verify-mcp-deployed.log`；当时是 6 个工具，`feishu_get_chat_history` 加入后未重新部署） | ✅ 之后删除 |
| V11 | 聊天记录相关端点真实存在 | 无效 token 调 `search/v1/user`、`GET im/v1/messages`、`chat_p2p/batch_query` 均返回 99991668（鉴权错误），虚构路径返回 404 | ✅ |
| V9 | 通讯录事件处理 | `tests/test_sync.py`：真实 AES-256-CBC 加密、`X-Lark-Signature`、url_verification、入职建号、离职移组、部门范围外跳过、伪造签名/token 拒绝 | ✅ |
| V10 | 测试账号现状 | 只读调用：Quick ENTERPRISE / IAM_IDENTITY_CENTER；角色映射；IdC 为 account instance | ✅（见 0 章最后一行） |

**未验证（需要的条件）**
- 真实 IdC 接受本桥/AnyCross 的断言：需要 organization instance 上可更换身份源的 IdC + Quick 账号（C1、C2）。
- 真实飞书 OAuth 登录、Task/IM 接口返回真实数据：需要飞书自建应用（App ID/Secret、已审批的 scope）和测试员工账号。
- Quick MCP connector 与本 OAuth 前置握手、定时 Routine 中的 token 刷新：需要在 Quick 控制台创建 connector。
- AnyCross「AWS 国际站」模板：需要飞书管理员账号与相应套件版本。

建议 PoC 顺序：①在 organization instance 建 Quick 测试账号 → ②方案 A 或 B 接通 5–10 人 → ③部署 MCP，Quick 中创建 connector 并让 1 个用户授权 → ④跑 Flow 一周，观察分类质量、agent hours、限流、refresh token。

---

## 8. 风险与待确认

| 风险 | 影响 | 处理 |
|---|---|---|
| `read_status` 在开放平台没有独立文档 | 飞书改动可能让"未读"失效 | 官方 MCP 与 CLI 都依赖它；失败时退化为"时间窗内 @我/单聊"并在结果里标注 |
| 搜索接口 100 次/分钟 | 大规模定时运行被限流 | 错开 Routine；缩短窗口；限流 99991400 时提示稍后 |
| Quick 组同步延迟 5 分钟 | 方案 B 首登失败 | 叠加 sync 预开通 |
| 同步范围过大 | 计费人数超预期 | 只同步"Quick 用户"部门；方案 B 天然按登录 |
| 飞书 refresh_token 一次性 | 刷新失败需重新授权 | PoC 观察；必要时换 sample-lark-mcp-on-agentcore 的服务端刷新模式 |
| 更换 IdC 身份源影响同实例其他应用 | Kiro 等同时切到飞书登录 | Quick 单独用一个 IdC organization instance 规划，或评估影响后切换 |
| SAML 签名证书过期 | 全员无法登录 | 证书 3 年；IdC 支持两张证书并存轮换（[rotatesamlcert](https://docs.aws.amazon.com/singlesignon/latest/userguide/rotatesamlcert.html)） |

---

## 9. 参考

**AWS**：[IdC 外部 IdP](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html) · [other-idps（NameID 要求）](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html) · [更换身份源](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html) · [实例类型对比](https://docs.aws.amazon.com/singlesignon/latest/userguide/identity-center-instances.html) · [SCIM](https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html) · [Identity Store API](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/welcome.html) · [IdC 限额](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) · [Quick + IdC 用户管理](https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html) · [Quick 计费](https://docs.aws.amazon.com/quick/latest/userguide/understanding-quick-user-billing.html) · [CreateRoleMembership](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateRoleMembership.html) · [Quick MCP](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html) · [Flows](https://docs.aws.amazon.com/quick/latest/userguide/working-with-flows.html) · [Routines](https://docs.aws.amazon.com/quick/latest/userguide/working-with-routines.html) · [Smart Approvals](https://docs.aws.amazon.com/quick/latest/userguide/smart-approvals.html) · [Quick Automate](https://docs.aws.amazon.com/quick/latest/userguide/using-amazon-quick-automate.html) · [Desktop 企业登录](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)

**飞书**：[AnyCross SAML](https://anycross.feishu.cn/documentation/sso/protocol/SAML) · [AnyCross AWS 国际站](https://anycross.feishu.cn/documentation/sso/third-party/aws_user_intl_sso) · [授权码](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code) · [token v3](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3) · [user_info](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) · [Task v2](https://open.feishu.cn/document/task-v2/overview) · [消息搜索](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search) · [消息回复](https://open.feishu.cn/document/server-docs/im-v1/message/reply) · [事件订阅](https://open.feishu.cn/document/server-docs/event-subscription-guide/overview) · [官方远程 MCP 工具](https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools) · [larksuite/cli](https://github.com/larksuite/cli) · [lark-openapi-mcp](https://github.com/larksuite/lark-openapi-mcp)

**AWS 中国博客 / 样例**：[Quick SSO 与飞书集成指南](https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/) · [基于 AgentCore 的飞书 MCP](https://aws.amazon.com/cn/blogs/china/amazon-quick-build-mcp-service-design-practice/) · [Quick 接入飞书远程 MCP](https://aws.amazon.com/cn/blogs/china/quick-amazon-quick-lark/) · [aws-samples/sample-lark-mcp-on-agentcore](https://github.com/aws-samples/sample-lark-mcp-on-agentcore) · [aws-samples/sample-for-amazon-quick-sso-with-feishu](https://github.com/aws-samples/sample-for-amazon-quick-sso-with-feishu)（Cognito，面向 IAM 联合账号，不适用 IdC 账号）

**内部参考**：[AWS Quick 企业端到端落地实践手册](https://amzn-chn.feishu.cn/docx/Q9AId0pD9oY7Fjxt340cz15znOf) · [飞书 × AWS Quick 集成方案对比与选型建议](https://amzn-chn.feishu.cn/docx/SHyXdcgXsoJth7xfXWxcXe4jnKr) · [AWS Quick 身份体系选型与 SSO 集成完整指南](https://amzn-chn.feishu.cn/docx/ChBUdoenDoKVEvxJ5tZccaOinNd)
