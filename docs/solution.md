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
| 本次测试账号能端到端验证飞书登录吗？ | **能，已验证（2026-12-02）**。账号 131166810173 的 IdC 是 **account instance**，官方流程文档写的是 organization instance，但控制台在 account instance 上同样提供「Change identity source → External identity provider」，切换成功【文档未写，实测】。方案 B 已真实跑通：Quick 网页版与 kiro-cli 都用飞书登录，首登自动建 IdC 用户、自动成为 Quick `READER_PRO` 用户、自动订阅 Kiro Pro（见 3.5、第 7 章 V12–V18）。 | [manage-your-identity-source-change](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html)、截图 `docs/screenshots/01-07` |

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
| C2 | IdC 更换身份源到外部 IdP 的流程文档写的是 **organization instance**。account instance：文档未写；**实测控制台可选外部 IdP 并切换成功**（2026-12-02，`docs/screenshots/01-idc-account-instance-actions.png`、`07-idc-identity-source-changed.png`） | [manage-your-identity-source-change](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html) "To complete this procedure, you'll need an Organization instance of IAM Identity Center." |
| C3 | 更换身份源后，该 IdC 实例上**所有应用**（例如 Kiro / Q Developer）都改为走新 IdP；已有用户、组、分配在 NameID = UserName 时保留 | [manage-your-identity-source-considerations](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html) |
| C4 | SAML NameID 格式必须是 `urn:oasis:names:tc:SAML:1.1:nameid-format:emailAddress`，值必须等于 IdC UserName；断言最大 50,000 字符；IdP 证书文件最大 2,500 字符；不支持加密断言 | [other-idps](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html)、[limits](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) |
| C5 | IdC 不做 JIT，用户要预先存在 | [other-idps](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html) |
| C6 | Identity Store API 每个 API 每个实例 20 TPS | [limits](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) |
| C7 | MCP connector 需要 Enterprise 订阅创建；Professional 用户可使用别人分享的 connector | [mcp-integration](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html)、[integration-console-setup-process](https://docs.aws.amazon.com/quick/latest/userguide/integration-console-setup-process.html) |
| C8 | 飞书侧：方案 A 需要 AnyCross 单点登录权益（商业专业版 / 企业标准版及以上）且管理员有「身份集成」权限 | [AnyCross 权益](https://anycross.feishu.cn/documentation/platform/overview)、[AnyCross SAML](https://anycross.feishu.cn/documentation/sso/protocol/SAML) |
| C9 | Quick Desktop：2026-11 起管理员在 Inbound connectors 加一次 **desktop connector**，Desktop 沿用 Web 的 SSO，不再需要 Keycloak/OIDC 中转。IdC 账号的管理页从 **AWS 控制台 → Amazon Quick** 进入（见 3.6） | [desktop-enterprise-setup](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)、参考手册《AWS Quick 企业端到端落地实践手册》 |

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
5. Quick Desktop：Web SSO 通了以后在 Quick 管理台 Inbound connectors 加 desktop connector（C9）。管理台从 AWS 控制台搜索 Amazon Quick 进入，飞书用户在 Quick 里看不到这个菜单（3.6）。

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
  I->>B: POST /saml/sso（HTTP-POST，经 CloudFront → Lambda@Edge 补 body 哈希 → OAC 签名）
  B->>B: 校验 ACS / Issuer 是本 IdC；生成签名 state + 浏览器 nonce cookie
  B->>U: 302 accounts.feishu.cn/open-apis/authen/v1/authorize
  U->>F: 飞书登录（客户端内免确认）
  F->>B: GET /callback?code&state
  B->>F: POST accounts.feishu.cn/oauth/v3/token（code + client_secret）
  B->>F: GET open.feishu.cn/open-apis/authen/v1/user_info
  B->>B: 校验 tenant_key / 邮箱域
  B->>S: GetUserId → 不存在则 CreateUser + CreateGroupMembership（+ Kiro Pro 订阅，3.5）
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
| 授权码 | `GET https://accounts.feishu.cn/open-apis/authen/v1/authorize` | 参数 `client_id`、`redirect_uri`、`state`、`scope`；文档列出 `code_challenge`/`S256`，但**实测签发的 code 未绑定 challenge**：带正确 S256 verifier、plain verifier 换 token 均 `20049 PKCE code challenge failed`，不带 verifier 成功（2026-12-02，V14）。因此桥默认 `FEISHU_PKCE=false`；授权码 5 分钟有效、一次性 | [obtain-oauth-code](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code) |
| 换 token | `POST https://accounts.feishu.cn/oauth/v3/token`（form 编码，`client_secret` 放 body） | v2 `open-apis/authen/v2/oauth/token` 已是「历史版本」；v3 遵循 RFC 6749，且严格校验 PKCE | [v3](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3)、[v2 历史版本](https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token) |
| 用户信息 | `GET https://open.feishu.cn/open-apis/authen/v1/user_info` | `open_id`、`union_id`、`tenant_key`、`email`、`enterprise_email`、`name` | [user_info](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) |
| JIT | `identitystore:GetUserId / DescribeUser / CreateUser / GetGroupId / IsMemberInGroups / CreateGroupMembership` | 只在**新建用户时**加默认组，管理员之后调组不会被覆盖 | 3.2 表 |
| SAML | 自签名证书，断言签名 RSA-SHA256 + exclusive C14N；响应 HTTP-POST 绑定 | IdC 文档未写签名算法【文档未找到】，RSA-SHA256 实测被接受；IdC 支持同时导入两张证书轮换（实测：导入新证书 → 切换 → 删除旧证书） |
| IdP 元数据 | `SingleSignOnService` 必须包含 **HTTP-POST** | 只给 HTTP-Redirect 时 IdC 报 "No loginURL with POST binding found in metadata"【文档未写，实测，`docs/screenshots/07`】 |
| ACS | IdC 有两个 ACS URL：双栈 `https://<region>.sso.signin.aws/platform/saml/acs/<id>`、仅 IPv4 `https://<region>.signin.aws/platform/saml/acs/<id>` | 实测 AuthnRequest 会用其中任一个；桥两个都接受并回到请求里的那个（`IDC_ACS_URL` 逗号分隔） |
| 对外入口 | CloudFront → Lambda Function URL（`AuthType: AWS_IAM` + OAC） | Lambda 不直接对公网（直连 403）。OAC 下 POST 必须带 `x-amz-content-sha256`："Lambda doesn't support unsigned payloads"，所以加 Lambda@Edge（origin-request，`IncludeBody`）计算 body 哈希 | [restricting-access-to-lambda](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-lambda.html)、[lambda-include-body-access](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/lambda-include-body-access.html) | [rotatesamlcert](https://docs.aws.amazon.com/singlesignon/latest/userguide/rotatesamlcert.html) |

**安全设计（均有测试覆盖）**：只向配置的 IdC ACS 发断言（外来 AuthnRequest → 400）；state 用 HMAC 签名、10 分钟过期，并绑定浏览器 HttpOnly cookie，防登录 CSRF；授权码只能由持有 client_secret 的桥兑换（PKCE 因飞书实测行为默认关闭，`FEISHU_PKCE=true` 可开）；`ALLOWED_TENANT_KEYS` 限制只接受本企业；`EMAIL_FIELDS` 默认优先 `enterprise_email`（管理员分配），避免个人邮箱冒用；`DescribeUser` 为 `DISABLED` 时拒绝。

**已知限制**
1. Quick 组变更最多 5 分钟生效：全新用户第一次登录时 IdC 已放行，但 Quick 可能还没同步到角色【推断】。缓解：同时部署 3.2 的 sync Lambda 做预开通，JIT 只兜底；或首登提示"账号开通中，请 5 分钟后重试"。
2. 已在真实 IdC（account instance）上跑通，见 V12–V18。实测 Quick 组映射首登前就已生效（READER_PRO 用户在首次登录时出现）；重建组后约 5 分钟内出现过 "You don't have permission"，稍后重试成功。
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

### 3.5 Kiro：飞书登录 + 自动开通 Kiro Pro（2026-12-02 实测）

Kiro 与 Quick 用同一个 IdC 实例，切换身份源后 Kiro IDE / kiro-cli 自动改为飞书登录，无需额外配置：

```bash
kiro-cli login --license pro --identity-provider https://ssoins-<id>.portal.<region>.app.aws --region <region> [--use-device-flow]
```

| 步骤 | 做法 | 依据 |
|---|---|---|
| 订阅模型 | Kiro 控制台 Users & Groups 给用户/组分配档位（Pro / Pro+ / Pro Max / Power） | [kiro.dev subscribe](https://kiro.dev/docs/enterprise/subscribe/) |
| 自动开通 | 桥在 JIT 建用户后调用 `POST https://management.<region>.kiro.dev/`，`X-Amz-Target: KiroControlPlaneQDeveloperService.CreateAssignment`（SigV4 服务名 `q`），body `{"principalId":"<IdC userId>","principalType":"USER","subscriptionType":"Q_DEVELOPER_STANDALONE_PRO"}` | **未公开文档**：抓自 Kiro 控制台请求；CloudTrail 记为 `q.amazonaws.com CreateAssignment`，并以调用者身份触发 `user-subscriptions:CreateClaim`、`sso:CreateApplicationAssignment`（[Kiro IAM 策略](https://kiro.dev/docs/enterprise/iam/) 列出了 `user-subscriptions:CreateClaim`） |
| 为什么不用组订阅 | 实测给组 `kiro-pro` 订阅 Pro 后，组内新用户 10 分钟内仍无订阅，kiro-cli 报 "No profiles available"；按用户订阅后几秒即 `KIRO_ENTERPRISE_PRO PENDING`，首次登录后 `ACTIVE` | V16 |
| 取消订阅 | 同一接口 `DeleteAssignment`，`{"principalId","principalType":"USER","deletionMode":"IMMEDIATE"}`；控制台提示当月费用仍全额计 | 控制台抓包，未公开文档 |
| 注意 | **删除 IdC 用户不会取消其 Kiro / Quick 订阅**（实测删除后订阅仍 ACTIVE），离职流程要先取消订阅再删用户 | V18 |

### 3.6 Quick Desktop：开通桌面连接器 + 飞书登录（2026-12-02）

Quick Desktop 沿用网页版的登录方式：管理员给账号加一次**桌面连接器**（Inbound connector，类型 `QUICK_DESKTOP`），之后能用飞书登录网页版的用户就能登录桌面版，不需要另配 OIDC 应用（[desktop-enterprise-setup](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)）。

**管理页要从 AWS 控制台进入。** 飞书 JIT 建出来的用户角色是 READER_PRO，在 Quick 里看不到 **Manage account**，也就找不到 **Inbound connectors**。对接了 IAM Identity Center 的 Quick 账号，官方给的管理入口是：登录 AWS 管理控制台 → 打开 AWS Quick → Quick 管理控制台打开（[Administrator configuration](https://docs.aws.amazon.com/quick/latest/userguide/administrator-configuration.html)："Sign in to the AWS Management Console. Open AWS Quick. The AWS Quick Admin console opens."）。这一路用的是 AWS（IAM）身份，不经过飞书登录，所以不需要 Quick 里的管理员用户。

| 步骤 | 做法 |
|---|---|
| 1. 进入管理页 | 用有 Quick 管理权限的 IAM 身份登录 AWS 控制台，在顶部搜索框输入 **Amazon Quick** 并打开，进入 `https://<身份区域>.quicksight.aws.amazon.com/sn/console/account/<AWS 账号 ID>/admin`（测试账号：`https://us-east-1.quicksight.aws.amazon.com/sn/console/account/131166810173/admin`）。直接打开这个地址而没有 AWS 控制台会话时会被要求先登录 |
| 2. 加连接器 | 左侧 **Inbound connectors** → **Quick Desktop** 标签 → **Add desktop connector** → 选 **Use Quick's existing configured sign-in method** → **Confirm**。卡片显示 **Quick Desktop / Quick desktop / Enabled** 即完成。**添加后立即对账号所有用户开放桌面版**，要分批开放先用自定义权限配置文件限制 **Quick desktop** 能力 |
| 3. 检查（只读） | `aws quicksight list-inbound-connectors --aws-account-id <账号> --region <身份区域>`；`aws quicksight list-access-control-applications --aws-account-id <账号> --region <身份区域>` |
| 4. 用户登录桌面版 | 安装 1.1.4053 或更新版本（[macOS Apple Silicon](https://desktop.downloads.quick.aws.com/mac/arm64/Amazon-Quick.dmg)、[Windows x64](https://desktop.downloads.quick.aws.com/windows/x64/Amazon-Quick.exe)）→ 输入 Quick 账号名（测试账号 `xbase`）→ **Sign In** → 浏览器打开 Quick；没登录网页版的话走网页版的飞书登录（IdC → 桥 → 飞书授权）→ 回到桌面应用。登录最长保持 30 天（[getting-started-desktop](https://docs.aws.amazon.com/quick/latest/userguide/getting-started-desktop.html)）。不要选 "Continue with single sign-on (SSO)"，那是单独配置身份提供商时用的 |

控制台第 2 步实际建出的对象（2026-12-02 用 API 只读查看）：

| 对象 | 内容 |
|---|---|
| Inbound connector | ID `ibc-desktop-131166810173-us-east-1`，名称 `Quick Desktop`，类型 `QUICK_DESKTOP`，`ENABLED` |
| Access control application（桌面登录客户端） | ID `Quick-Desktop-<uuid>`，命名空间 `default`，`OIDC`；`IdpAuthorizingType: IDC_AUTH_CODE`（即经 IdC，也就是飞书桥登录）；Quick 托管的公共客户端，回调地址只有 `http://localhost:18080` |
| 关联 | 上面的客户端已关联到连接器 |

**没有控制台时**：同样的三个对象可以用 API 建（`create-access-control-application` → `create-inbound-connector` → `update-inbound-connector-application-associations`）。CLI 帮助给出的约束：连接器 ID 必须是 `ibc-desktop-<账号>-<区域>`，每个区域一个；客户端 `QuickAuthenticationType` 为 `QUICK_MANAGED_PUBLIC_AUTH_CODE`、回调地址只能是 `http://localhost:18080`，`IdpAuthorizingType` 为 `IDC_AUTH_CODE` 或 `QUICK_MANAGED_AUTH_CODE`。用户指南只写了控制台做法，API 做法**【文档未找到】**，本仓库也没有用 API 建过；撤销用 `delete-inbound-connector`、`delete-access-control-application`。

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

### 6.0 单文件一键部署（推荐）：`cloudformation/feishu-sso.yaml`

整体四步：配置飞书应用（约 15 分钟，需要飞书企业管理员审核）→ 部署一个 CloudFormation 文件 → 在飞书添加一个重定向 URL → 登录。截图见 `docs/screenshots/10-19`、`50-55`（截图不在 GitHub 上）。

**准备**

| 需要 | 用途 |
|---|---|
| 能在飞书开发者后台创建应用的账号 | 创建企业自建应用 |
| 飞书企业管理员 | 审核应用版本（自建应用"由企业管理员审核通过后即可使用"，[自建应用开发流程](https://open.feishu.cn/document/home/introduction-to-custom-app-development/self-built-application-development-process)） |
| AWS 账号管理员权限（us-east-1），Quick 账号使用 IAM Identity Center；Kiro 在同一个 IdC 实例上 | 栈会创建 IAM 角色、Lambda、CloudFront，并修改 IdC 身份源 |
| 每个要登录的飞书成员都有邮箱 | 邮箱即 IdC 用户名，也是 Quick / Kiro 中的身份 |

**第 1 步：飞书侧配置（部署之前）**

1. **创建应用**：打开开发者后台 <https://open.feishu.cn/app> →「创建企业自建应用」（英文界面 Create Custom App），填写名称（如 `Amazon Quick SSO`）、描述、图标 →「创建」（截图 11）。以下括号内为英文界面的按钮名。
2. **开通两个用户身份权限**：「权限管理」（Permissions & Scopes）→ 批量导入/导出权限（Batch import/export scopes）→「导入」（Import），粘贴下面的 JSON →（Next, Review New Scopes）→ 确认两个用户身份权限后点（Add）（截图 13–15）：

   ```json
   {"scopes": {"tenant": [], "user": ["contact:user.email:readonly", "contact:user.employee:readonly"]}}
   ```

   `contact:user.email:readonly` 对应用户信息里的 `email`，`contact:user.employee:readonly` 对应 `enterprise_email`（需企业已启用飞书邮箱），见[获取用户信息](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)。桥优先用 `enterprise_email`，其次 `email`。不需要应用身份权限、机器人或事件订阅。
3. **创建版本并设置可用范围**：「版本管理与发布」（Version Management & Release）→「创建版本」（Create Version），版本号 `1.0.0`，填写更新说明（Update notes）和申请理由（如"用于 Amazon Quick 与 Kiro 单点登录，仅读取登录用户本人的邮箱"）；在「可用范围」（Availability）里选择所有需要登录的人（全员、部门或成员）→ 保存并提交发布，版本状态变为「审核中」（Under Review）（截图 17、18）。不在可用范围内的用户登录时飞书会报错误码 20010（"用户必须拥有应用的使用权限，否则……报错误码 20010"，[获取 user_access_token](https://open.feishu.cn/document/authentication-management/access-token/get-user-access-token)）。
4. **管理员审核**：飞书管理后台 →「工作台」→「应用审核」→ 打开该应用 →「通过」（截图 19）。权限、基本信息等变更都要发布新版本并经管理员审核才生效（[自建应用开发流程](https://open.feishu.cn/document/home/introduction-to-custom-app-development/self-built-application-development-process)）；管理员可以在管理后台直接修改可用范围，无需新版本（[可用范围](https://open.feishu.cn/document/home/introduction-to-scope-and-authorization/availability)）。
5. **复制凭证**：「凭证与基础信息」（Credentials & Basic Info）→ 复制 **App ID**（`cli_` 开头）和 **App Secret**（截图 12）。App Secret 只填到栈参数里（隐藏显示，存入 AWS Secrets Manager），不要写进文件或聊天。
6. **检查成员邮箱**：管理后台「组织架构」中，确认每个要登录的成员都有邮箱（或企业已启用飞书邮箱）。没有邮箱的成员登录时会看到 "Your Feishu account has no email"。

如果挂到已有的 CloudFront 分配（参数 `ExistingDistributionId` + `PublicHost`），重定向 URL 事先就能确定：`https://<PublicHost><PathPrefix>/callback`（默认路径 `/quick-sso`）。建议部署前就按第 3 步加好，这样栈切换身份源后马上可以登录。

**第 2 步：部署**

1. 下载 `cloudformation/feishu-sso.yaml`（GitHub 页面「Raw」→ 另存为）。
2. AWS 控制台切到 **us-east-1** → CloudFormation →「创建堆栈」→「使用新资源」→「上传模板文件」。
3. 填写 **Feishu App ID**、**Feishu App Secret**；其余参数有默认值：`QuickRole`（默认 `READER_PRO`，`NONE` 表示不开通 Quick）、`KiroSubscription`（默认 `pro`，留空不开通）、`AllowedEmailDomains` / `AllowedTenantKeys`（可选，进一步限制登录者）、`IdentityCenterRegion`（默认 us-east-1）、`ExistingDistributionId` / `PublicHost` / `PathPrefix`（挂到已有 CloudFront 时填写）。
4. 勾选 IAM 确认 →「提交」。约 5 分钟完成（新建 CloudFront 分配最长约 15 分钟）。

**第 3 步：在飞书添加重定向 URL**

复制栈输出 **FeishuRedirectUrl** → 飞书开发者后台 → 应用 →「安全设置」（Security Settings）→「重定向 URL」（Redirect URLs）→ 粘贴 →「添加」（Add）（截图 50、51；"在左侧导航栏点击安全设置。在重定向 URL 区域，输入 URL 并点击添加"，[配置重定向 URL](https://open.feishu.cn/document/uYjL24iN/uYjN3QjL2YzN04iN2cDN)）。实测添加后立即生效，不需要发新版本【文档未写，实测】。在添加之前飞书登录会失败，因为栈此时已经把 IdC 切到了飞书。

**第 4 步：登录验证**

- **Quick**：打开 Quick 登录页（或栈输出 **AccessPortalUrl**）→ 跳转飞书授权 → 回到 Quick（截图 55）。首次登录自动在 IdC 创建用户并加入 `quick-feishu-users` 组。首次部署后几分钟内 Quick 可能提示 "You don't have permission"（组同步延迟），稍后重试即可。
- **Kiro**：执行栈输出 **KiroLogin**（`kiro-cli login --license pro --identity-provider <AccessPortalUrl> --region us-east-1`，远程机器加 `--use-device-flow`）→ 飞书授权 → "Confirm and continue" → "Allow access"（截图 51–54）。新用户首次登录自动开通 Kiro Pro。Kiro IDE 也走同一个 IdC 起始 URL（本次只测了 kiro-cli）。
- 飞书每次登录都会显示授权页（实测，桥这边无法关闭）。

**常见问题**

| 现象 | 处理 |
|---|---|
| 飞书提示重定向 URL 不合法 | 第 3 步添加的 URL 必须与 `FeishuRedirectUrl` 完全一致 |
| 飞书错误 20010 / 无权使用应用 | 把用户加入应用可用范围（管理后台 →「应用管理」→ 应用 →「可用范围」） |
| "Your Feishu account has no email" | 在飞书管理后台给该成员设置邮箱 |
| "Sign-in request rejected. Start again from Amazon Quick." | 登录过程超过 10 分钟或浏览器禁用了 cookie，重新开始 |
| Quick 首次登录提示 "You don't have permission" | 等几分钟（组同步）后重新登录 |
| kiro-cli 提示 "No profiles available" | 确认 `KiroSubscription=pro`；在桥的日志（输出 `BridgeFunctionName`）里查 `kiro_subscribe_failed` |
| 栈在 `IdentityCenter` 失败 | 按报错处理：Quick 未使用 IdC、IdC 是 AD 身份源，或 IdC 在其他区域（改 `IdentityCenterRegion`） |

栈自动完成：从 GitHub 下载 Lambda 代码（模板内固定 SHA-256 校验）到私有 S3 桶；找到 Quick / Kiro 使用的 IdC 实例（没有则创建）；**把 IdC 身份源切换为飞书桥，已有的其他外部 IdP（Okta、Entra ID 等）会被禁用并删除**（用户、组、分配保留，[官方说明](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-considerations.html)）；建新用户组并映射 Quick 角色；新用户自动开通 Kiro Pro。

不会自动处理、遇到时栈会报错并说明原因：
- Quick 账号的身份方式不是 IAM Identity Center（Quick 创建后不能更改，只能删除 Quick 账号重建，会丢失全部 Quick 内容）。
- IdC 身份源是 Active Directory（需先在控制台改回 IdC 目录，会删除 AD 相关分配）。

身份源切换使用的是 IdC 控制台调用的接口（`sso.<region>.amazonaws.com/control/`，`SWBService.CreateExternalIdPConfigurationForDirectory` 等），**未公开 SDK 文档**；IAM 动作名（`sso-directory:CreateExternalIdPConfigurationForDirectory` 等）在 IAM 服务授权参考中有列出。2026-12-02 实测：栈 `feishu-sso` 自动把旧外部 IdP 替换为新桥，随后 kiro-cli 与 Quick 网页版飞书登录均成功（V19）。

### 6.1 一键部署（命令行）：`infra/stack.yaml` + `scripts/deploy.sh`

一个栈包含：桥 Lambda（Function URL `AWS_IAM`）、Lambda@Edge body 哈希、OAC、CloudFront（新建，或挂到已有分配的一个路径上）、签名证书与 state key（自定义资源生成，存 Secrets Manager）、IdC 组 + Quick 角色映射、新用户的 Kiro 订阅。必须部署在 us-east-1（Lambda@Edge 要求）。

```bash
FEISHU_APP_ID=cli_xxx FEISHU_APP_SECRET=*** IDENTITY_STORE_ID=d-xxxxxxxxxx \
IDC_ACS_URLS="<双栈 ACS>,<IPv4 ACS>" IDC_ISSUER_URL=<Issuer> \
[EXISTING_DISTRIBUTION_ID=E... PUBLIC_HOST=sso.example.com] STACK=feishu-sso scripts/deploy.sh
```

顺序（截图见 `docs/screenshots/`）：
1. 飞书开放平台建自建应用：权限 `contact:user.email:readonly`、`contact:user.employee:readonly`（批量导入），发版并由管理员审核（10–19）。
2. IdC → Settings → Change identity source → External identity provider，复制两个 ACS URL 与 Issuer（03、04），**不要关闭向导**。
3. 运行 `scripts/deploy.sh`；把输出的 `FeishuRedirectUrl` 加到飞书应用「安全设置 → 重定向 URL」（16）。
4. 下载输出的 `IdpMetadataUrl`，在向导里上传并输入 ACCEPT 切换（05–07）。证书轮换：Settings → Authentication → Import certificate，再删旧证书（08、09）。
5. 若挂到已有分配：把 `PUBLIC_HOST` CNAME 到该分配域名。

注意：挂到已有分配时，栈通过 API 给它加一个 origin 和一个 behavior（删除栈时移除）；如果该分配归另一个 CloudFormation 栈管理，那个栈更新时会覆盖掉这两项，需要重新 `scripts/deploy.sh`（本账号的 `nx` 栈即如此）。

### 6.2 分组件部署（旧）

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

**2026-12-02 真实环境端到端（飞书企业 xbase，自建应用 `cli_ab853fd021b91bc3`，IdC `ssoins-72235433cec9e751`）**

| # | 验证项 | 方法 | 结果 |
|---|---|---|---|
| V12 | account instance 切换到外部 IdP | 控制台向导上传桥元数据 | ✅ 首次因元数据只有 HTTP-Redirect 被拒（"No loginURL with POST binding"），补上 HTTP-POST 后成功 |
| V13 | 对外只有 CloudFront | Function URL `AWS_IAM` + OAC；直连 Function URL | ✅ 直连 403；经 CloudFront 的 GET/POST 正常；POST 依赖 Lambda@Edge 补 `x-amz-content-sha256` |
| V14 | 飞书 OAuth 真实换 token | 拦截回调拿 code，分别用 S256 verifier / plain / 无 verifier 调 v3 token | 前两者 `20049`，无 verifier 成功（scope 含 email、employee）→ 桥关闭 PKCE |
| V15 | Quick 网页版飞书登录 | Quick Sign In → IdC → 桥 → 飞书授权 → Quick Chat | ✅（`docs/screenshots/26`、`28`） |
| V16 | kiro-cli 飞书登录 + 自动 Kiro Pro | 删除原 IdC 用户 → 隔离 HOME 下 `kiro-cli login --license pro --use-device-flow` → 飞书授权 → 桥 JIT 建用户并 `CreateAssignment` | ✅ 日志 `created: true` + `kiro_subscribed`；`kiro-cli whoami` 为 IdC、profile `KiroProfile-us-east-1`；`kiro-cli chat` 返回结果；订阅 `KIRO_ENTERPRISE_PRO ACTIVE` |
| V17 | Quick 用户自动注册 | 同一新用户登录 Quick | ✅ `list-users`：`leenanxi@gmail.com READER_PRO IAM_IDENTITY_CENTER Active` |
| V18 | 一键部署栈 | `scripts/deploy.sh` 部署 `quick-sso`（挂到已有分配 `E2V3J4KZLOTESV` 的 `/quick-sso/*`），IdC 导入新证书后删旧证书，重跑 V15、V16 | ✅ Quick 与 kiro-cli 均登录成功；删除的 IdC 用户其订阅仍存在（需单独取消，3.5） |
| V19 | 单文件模板 `cloudformation/feishu-sso.yaml` | 控制台同款 `create-stack --template-body`，只给 App ID/Secret 和挂载参数；代码从 GitHub 下载并校验 SHA-256 | ✅ 自动发现 IdC / Quick（ACCOUNT_CREATED）/ 3 个 Kiro 应用；`IdentitySourceChange = replaced`（旧 IdP 被删除）；kiro-cli 登录与对话、Quick 网页版登录均成功 |
| V20 | Quick Desktop 桌面连接器 | 飞书用户（READER_PRO）在 Quick 里找不到 Inbound connectors；改从 AWS 控制台搜索 Amazon Quick 进入 `https://us-east-1.quicksight.aws.amazon.com/sn/console/account/131166810173/admin`，按 3.6 第 2 步添加 | ✅ 用户在控制台完成；API 只读确认连接器 `ibc-desktop-131166810173-us-east-1` 为 ENABLED，关联的桌面客户端为 `IDC_AUTH_CODE`、回调 `http://localhost:18080` |

**未验证（需要的条件）**
- AnyCross 方案 A 的真实断言：需要飞书相应套件版本。
- Task/IM 接口返回真实数据（MCP 部分）：需要给自建应用加 MCP 所需 scope 并发版。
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
| 更换 IdC 身份源影响同实例其他应用 | Kiro 等同时切到飞书登录（本次即利用这一点让 Kiro 也走飞书） | 已有用户 UserName 必须等于飞书邮箱才能继续登录 |
| Kiro 订阅接口未公开 | 接口变动会让新用户拿不到 Kiro | 失败只记日志、不阻断登录；可在 Kiro 控制台手工补订阅 |
| 删除 IdC 用户不取消订阅 | 离职后继续计费 | 离职先 `DeleteAssignment`（Kiro）、移出 Quick 映射组，再删用户 |
| 飞书 PKCE 行为与文档不符 | 开 PKCE 会全部登录失败 | 默认关闭；飞书修复后可 `FEISHU_PKCE=true` |
| SAML 签名证书过期 | 全员无法登录 | 证书 3 年；IdC 支持两张证书并存轮换（[rotatesamlcert](https://docs.aws.amazon.com/singlesignon/latest/userguide/rotatesamlcert.html)） |

---

## 9. 客户内网代理路由 `/_/proxy/*`：CloudFront → Envoy Gateway → 固定出口 IP

> **新部署请用第 10 章的独立栈 `oa-mcp-proxy`。** 本章方案依赖栈 `nx` 的 EKS 集群和 Envoy Gateway，出口 IP 与集群其他工作负载共用；它仍在 nxdev 上运行，下面的内容说明的是这套已部署的配置。

> 2026-12-02 新增。用途：让 Quick（或浏览器）经公网入口访问**只对固定来源 IP 放行**的客户侧 HTTPS 服务，例如部署在客户内网的 `oa-mcp-connector`。全部复用栈 `nx` 已有的资源，没有新增对公网暴露的入口。
>
> 两种落地方式，下发的对象完全相同：已有环境用 `scripts/proxy_route.py`（命令见 `docs/usage.md`，线上 nxdev 就是这样配的）；新环境直接由 `platform/deploy/CloudFormation/CloudNativeFormation.yaml` 建出来，上游由参数 `ProxyUpstreamHost`（默认 `www.example.com`）和 `ProxyUpstreamPort` 决定，出口 IP 在输出 `ProxyEgressIps` 里。

### 9.1 链路与路径映射

```
Quick / 浏览器
  → CloudFront E2V3J4KZLOTESV（行为 /_/proxy/*，排在第一位，CachingDisabled）
  → VPC origin → 内部 ALB（私有子网）
  → Envoy Gateway（EKS Auto Mode 集群 nxdev，命名空间 quick-proxy）
  → NAT 网关（Elastic IP）→ https://<上游>
```

| 请求 | 转发到 |
|---|---|
| `https://dga7hxx09ji7k.cloudfront.net/_/proxy/<customer_id>/<路径>?<查询>` | `https://www.example.com/_/proxy/<customer_id>/<路径>?<查询>` |

路径和查询串原样转发，只把 `Host` 改成上游域名。默认上游是 `https://www.example.com/`，部署后用 `scripts/proxy_route.py apply --upstream https://oa.customer.com/` 修改：只更新 Envoy 侧的对象，几秒生效，不需要动 CloudFront。上游只接受 `https://域名[:端口]/`。

单个客户还可以有自己的路由（`scripts/proxy_route.py apply --customer customer101 --upstream https://mcp-oa.nx.run/`），这时去掉前缀再转发：

| 请求 | 转发到 |
|---|---|
| `https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer101/<路径>?<查询>` | `https://mcp-oa.nx.run/<路径>?<查询>` |

客户路由由 Envoy Gateway 的 `URLRewrite`（`ReplacePrefixMatch: /`）去掉前缀，并写入 `X-Forwarded-Host`（公网域名）、`X-Forwarded-Prefix`（`/_/proxy/customer101`）、`X-Forwarded-Proto: https`，覆盖客户端自带的同名头。上游据此得知自己的公网地址；`oa-mcp-connector` 只在该地址匹配 `server.trustedBases` 时采用。更长的前缀优先于通用路由，`PathPrefix` 按路径段匹配（`/_/proxy/a` 不匹配 `/_/proxy/ab`）。出口 IP、不缓存、空闲超时三项与通用路由相同。客户路由同时转发域名根路径上的 OAuth 元数据位置（MCP 客户端先查这里）：`/.well-known/<kind>/_/proxy/<id>/<路径>` → `<上游>/.well-known/<kind>/<路径>`，`<kind>` 为 `oauth-authorization-server`、`oauth-protected-resource`、`openid-configuration`（RFC 8414 第 3.1 节 https://www.rfc-editor.org/rfc/rfc8414#section-3.1 ，RFC 9728 第 3.1 节 https://www.rfc-editor.org/rfc/rfc9728#section-3.1 ）。这三类路径走分发上已有的 `/.well-known/*` 行为（同一源站，缓存 1 小时），不在“不缓存”的范围内；元数据是静态内容，路由建立前被缓存的旧响应需要失效或等 1 小时。实测：Claude Code 2.1 在根路径拿到 HTML 时直接报错，不回退到 `<issuer>/.well-known/...`。依据：Gateway API `HTTPURLRewriteFilter` 与 `HTTPRequestHeaderFilter`（https://gateway-api.sigs.k8s.io/reference/spec/#httpurlrewritefilter ）；实测见 `oa-mcp-connector/README.md` 的 Public address。

### 9.2 每一跳的配置与依据

| 跳 | 配置 | 依据 |
|---|---|---|
| CloudFront 行为 | `PathPattern=/_/proxy/*`，放在行为列表第一位；缓存策略 `CachingDisabled`（`4135ea2d-6df8-44a3-9df3-4b5a84be39ad`）；源请求策略 `AllViewer`（转发全部请求头、Cookie、查询串）；允许全部 7 种方法；`https-only`；不压缩；不挂函数 | 行为按列表顺序匹配，第一个匹配的生效（[Path pattern](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesCacheBehavior.html#DownloadDistValuesPathPattern)）：不排在 `/*/v1/*` 前面，`/_/proxy/x/v1/y` 会落到别的行为上。`CachingDisabled` 的三个 TTL 都是 0（[托管缓存策略](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-cache-policies.html#managed-cache-policy-caching-disabled)） |
| CloudFront → ALB | 复用已有的 VPC origin，ALB 在私有子网，不暴露公网 | [VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) |
| Envoy `HTTPRoute` | 主机名 = CloudFront 域名；`PathPrefix /_/proxy`；`URLRewrite` 只改主机名；请求头删掉 `X-CloudFront-Secret`（CloudFront 给 ALB 的共享密钥，不能带给客户）；响应头强制 `Cache-Control: no-store` | Envoy 实际生效的配置已从 admin 接口读出核对（P3） |
| Envoy `Backend` + `BackendTLSPolicy` | 上游 FQDN + 端口；用系统 CA 校验证书，并校验证书名等于上游域名 | [Envoy Gateway Backend](https://gateway.envoyproxy.io/docs/tasks/traffic/backend/)：Backend API 默认关闭，本集群已启用（`extensionApis.enableBackend: true`） |
| Envoy `BackendTrafficPolicy` | `dns.lookupFamily: IPv4`（见 9.3）；`requestTimeout: 0s`（MCP 可能是长连接流式响应）；`connectionIdleTimeout: 30s`（见 9.5） | 字段以集群里安装的 v1.10 CRD 为准（`kubectl explain backendtrafficpolicy.spec`） |
| 出网 | 私有子网默认路由指向本可用区的公有 NAT 网关 | 公有 NAT 网关创建时必须关联 Elastic IP，经互联网网关出去的流量以该 Elastic IP 为源地址（[NAT gateways](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-nat-gateway.html)） |

### 9.3 固定出口 IP

客户侧需要放行下面三个地址（每个可用区一个 NAT 网关，Envoy 的 Pod 可能在任一可用区）：

| 可用区 | NAT 网关 | Elastic IP |
|---|---|---|
| us-west-2a | `nat-0e1d0606828b381e5` | `52.10.34.97` |
| us-west-2b | `nat-0bfebb55e1a2d34e8` | `44.245.183.134` |
| us-west-2c | `nat-00f2d7216e6d925ba` | `52.13.14.73` |

**部署后怎么拿到这些地址**（地址不存放在任何配置里，都是从 AWS 实时读出来的，即集群所在 VPC 里公有 NAT 网关的 Elastic IP）：

| 方式 | 命令 | 适用 |
|---|---|---|
| 脚本 | `.venv/bin/python scripts/proxy_route.py egress`，每行一个地址；其他环境加 `--cluster <集群> --region <区域>` | 任何环境。只需要 `eks:DescribeCluster` 和 `ec2:DescribeNatGateways`，不需要 kubectl。`apply` 结束时和 `status` 也会打印同一份列表 |
| 栈输出 | `aws cloudformation describe-stacks --stack-name <栈名> --query "Stacks[0].Outputs[?OutputKey=='ProxyEgressIps'].OutputValue" --output text` | 用带 `ProxyRoute` 资源的 `CloudNativeFormation.yaml` 建的栈。线上的栈 `nx` 建得更早，没有这个输出，用脚本 |
| 只用 AWS CLI | `aws ec2 describe-nat-gateways --filter Name=vpc-id,Values=<VPC> Name=state,Values=available --query "NatGateways[?ConnectivityType=='public'].NatGatewayAddresses[].PublicIp" --output text` | `<VPC>` 用 `aws eks describe-cluster --name <集群> --query cluster.resourcesVpcConfig.vpcId --output text` 查 |

拿到的地址要**全部**交给客户放行。想确认上游实际看到的来源地址，运行 `scripts/proxy_route.py verify`：它经 CloudFront 向 AWS 的 IP 回显服务发 30 次请求，只要有一次不在列表里就报错。NAT 网关或它的 Elastic IP 被替换（例如重建 VPC 所在的栈）之后地址会变，需要重新获取并通知客户。

- **为什么只走 IPv4**：集群是 IPv6 集群。Pod 访问 VPC 外的 IPv6 目标时保留 Pod 自己的 IPv6 地址（不经过 NAT），Pod 一重建地址就变；访问 IPv4 目标时先在节点上 SNAT 成节点的主 IPv4，再经 NAT 网关出去（[EKS IPv6](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html)）。所以只有 IPv4 这条路有固定地址，路由上用 `dns.lookupFamily: IPv4` 把上游解析限定为 IPv4。实测不加这条规则时，Envoy 对同时有 A 和 AAAA 记录的上游也是走 IPv4【文档未找到，实测 P2】；这条规则的作用是去掉回退到 IPv6 的可能。
- **Envoy 的 Pod 只会落在有 NAT 的子网**：Auto Mode 的 NodeClass 只选了三个私有子网；集群里其他节点（GPU 节点、托管节点组）都带污点，Envoy 的 Pod 不会调度上去。
- **局限**：三个地址与该 VPC 内所有其他工作负载共用，客户放行它们等于放行整个集群的出网流量。需要独占地址或只要一个地址时，要给代理单独建子网和 NAT 网关（本次没有做）。Elastic IP 属于栈 `nx`，重建该栈会换地址。

### 9.4 全链路无缓存

| 环节 | 结论 | 依据 |
|---|---|---|
| CloudFront | 不缓存，包括 4xx / 5xx | 使用 `CachingDisabled` 时 CloudFront 不缓存错误状态码和自定义错误页（[HTTP 4xx/5xx 的缓存](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/HTTPStatusCodes.html#HTTPStatusCodes-cached-errors)）；实测 P4、P5 |
| ALB | 无缓存功能 | — |
| Envoy | 监听器上只有 `health_check`、`oauth2`、`router` 三个 HTTP 过滤器，没有缓存过滤器 | 实测 P3 |
| 客户端和中间代理 | 每个响应都带 `Cache-Control: no-store`（覆盖上游自己的值） | 实测 P4 |
| 上游自身 | 不在本链路控制范围内。默认上游 `www.example.com` 自己在 CDN 后面，响应里的 `age` 头来自它的 CDN | — |

### 9.5 上游空闲连接：30 秒后主动关闭

NAT 网关上空闲 350 秒的连接会被丢弃，而且不发 FIN；之后再用这条连接，NAT 网关回 RST（[Internet connection drops after 350 seconds](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateway-troubleshooting.html#nat-gateway-troubleshooting-timeout)）。Envoy 默认把空闲的上游连接留在连接池里 1 小时，上游如果也长时间不关连接，间隔超过 350 秒后的第一个请求就会拿到一条已经失效的连接。所以把上游连接的空闲超时设为 30 秒，由 Envoy 先关掉。流式响应不受影响：它们没有请求超时。

这是按文档做的预防。实测里确实出现过 1 次 503（P6），但那次连接只闲置了约 3.5 分钟，原因没有确认；对默认上游做的两次对照（闲置 2.5 分钟和 6.5 分钟）都没有复现（可能是该上游自己更早关闭了空闲连接，未验证）。没有配置重试：代理不知道上游是否已经处理了请求，重试 POST 有重复执行的风险。

### 9.6 实测记录（2026-12-02，账号 131166810173 / us-west-2）

| # | 验证项 | 方法 | 结果 |
|---|---|---|---|
| P1 | Envoy 路由生效 | 应用 Envoy 对象后、写 CloudFront 之前，经 Global Accelerator 带 CloudFront 域名的 `Host` 头访问 `/_/proxy/demo/hello` | ✅ 响应来自 `www.example.com`（404，`server: cloudflare`），带 `cache-control: no-store` |
| P2 | 出口地址 | 临时路由指向 AWS 的 IP 回显服务 `checkip.global.api.aws`（同时有 A 和 AAAA 记录），不加 IPv4 规则，15 次请求，随后删除 | ✅ 只出现 `44.245.183.134`（9 次）和 `52.13.14.73`（6 次），都是 NAT 网关的 Elastic IP。注意：该服务在请求带 `X-Forwarded-For` 时返回的是这个头里的地址，临时路由必须删掉它才能看到真实的连接地址 |
| P3 | Envoy 实际配置 | 从 Envoy admin 接口读 `config_dump` | ✅ 上游集群 `dns_lookup_family: V4_ONLY`、SNI 与证书名校验都是上游域名；路由只改主机名、删除 `X-CloudFront-Secret`、覆盖写 `Cache-Control: no-store`；HTTP 过滤器只有 `health_check`、`oauth2`、`router` |
| P4 | 经 CloudFront 访问 | `GET https://dga7hxx09ji7k.cloudfront.net/_/proxy/customer_id/hello?x=1`；同一地址用 `http://`；`POST` | ✅ GET 得到上游的 404，带 `cache-control: no-store`（第一次请求是 P6 里的那次 503）；HTTP 被拒绝（403）；POST 到达上游（405）。同一分发上的 `/feishu-sso/saml/metadata` 仍返回 200 |
| P5 | CloudFront 不缓存 | 同一路径 12 次 GET（查询串不同；`CachingDisabled` 的缓存键不含查询串，如果有缓存只会回源 1 次），再数 Envoy 访问日志 | ✅ Envoy 日志里 12 条已应答记录，分布在两个 Pod 上；上游返回的是 404，说明错误响应也没有被缓存 |
| P6 | 空闲连接 | 空闲超时还是 3600 秒时：上游连接闲置约 3.5 分钟后的第一个请求；之后对照两次（闲置 2.5 分钟、6.5 分钟，各 12 次请求）。改为 30 秒后：连续三批请求（间隔 6 秒、42 秒），看 Envoy 日志里上游连接的源端口 | ⚠️ 第一次出现 1 次 503（Envoy 标记 `UC`，`upstream_reset_before_response_started{connection_termination}`），原因未确认；两次对照都没有复现。✅ 改为 30 秒后：6 秒内复用同一条连接，停 42 秒后全部换成新连接，24 次请求无 503 |
| P7 | `scripts/proxy_route.py verify` 全量检查 | 临时路由指向 IP 回显服务，30 次出口采样；5 次相同 GET 和 3 次到默认上游的相同 GET，数 Envoy 日志；结束后删除临时路由 | ✅ 出口只有 `44.245.183.134`、`52.13.14.73`（当时 Envoy 的两个 Pod 在 2b、2c）；全部响应 `x-cache: Miss from cloudfront`、`cache-control: no-store`、无 `age`；5 次和 3 次请求分别到达 Envoy 5 次和 3 次 |
| P8 | 集群升级到 1.37 期间和之后 | 控制面 09:25–09:33 UTC 升级，Auto Mode 节点 09:34–09:43 UTC 全部换成 1.37（Envoy 的两个 Pod 也换到了新节点）；期间每 30 秒请求一次代理路径 | ✅ 09:26–09:40 UTC 共 30 次请求全部到达上游；节点换完后再请求一次正常。升级后没有重跑 `verify`，出口地址没有再采样 |
| P9 | CloudFormation 模板与线上一致 | 把 `CloudNativeFormation.yaml` 里 `ProxyRoute` 的清单解析出来，与线上对象 `kubectl diff`，并做 `kubectl apply --dry-run=server` | ✅ diff 为空，dry-run 通过。模板本身没有建栈验证，见该模板目录 README 的"验证范围" |

### 9.7 限制与注意事项

| 项 | 说明 |
|---|---|
| 没有鉴权 | 这条路由对公网开放，任何人都能经它访问上游的 `/_/proxy/*`。客户侧的 IP 白名单只能说明"请求来自这个代理"，身份校验必须由上游自己做（`oa-mcp-connector` 用 OAuth） |
| 60 秒无数据会断 | VPC origin 的源响应超时是 60 秒，上游 60 秒内没有任何数据时 CloudFront 返回 504。长时间的流式响应要定期发数据 |
| CloudFront 到 ALB 是 HTTP | 已有的 VPC origin 配置为 `http-only`。浏览器到 CloudFront、Envoy 到上游都是 TLS |
| Global Accelerator 也能到达 | 同一个 Envoy 还挂在 Global Accelerator 后面，带上 CloudFront 域名的 `Host` 头也能命中这条路由。那条路径同样没有缓存 |
| `oa-mcp-connector` 的路径前缀 | 已支持。浏览器模式下每个产品挂在 `/_/connector/<product>/`（OAuth 端点、`/mcp`、`/api/*`），公网地址不写死：经客户路由（去前缀）访问时按 `X-Forwarded-Host` + `X-Forwarded-Prefix` 得出 `https://<cloudfront>/_/proxy/<customer_id>/_/connector/<product>`，仅当匹配 `server.trustedBases` 才采用，令牌绑定签发时的地址；OAuth 模式下 `server.publicBaseUrl` 带路径时，同一组路由也在该路径下提供。元数据在 `<地址>/.well-known/...`，不在域名根路径（RFC 8414 规定的位置经这条路由到不了连接器），Quick 连接器里要直接填授权地址和令牌地址；尚未在真实 Quick 账号上验证。见 `oa-mcp-connector/README.md` 的 Browser mode |

## 10. 独立代理栈 `oa-mcp-proxy`：CloudFront → VPC origin → ALB → Fargate Envoy，IPv6 优先、出口固定、无缓存

> 2026-12-02 新增，单文件模板 `oa-mcp-proxy/template.yaml`，部署、接入已有 CloudFront、验证步骤见 `oa-mcp-proxy/README.md`。与第 9 章的区别：不依赖 EKS，自带一个 VPC，出口地址只属于这个代理。**已在 us-east-1 实际建栈验证**（2026-12-02，临时栈，验证后删除），首次建栈发现并修正了安全组规则配额问题，见 10.5 的 Q6、Q7。

### 10.1 链路与路径

```
客户端（IPv4/IPv6）→ CloudFront（IPV6Enabled，行为 /_/proxy/<CustomerId>/*，CachingDisabled）
  → VPC origin（IpAddressType dualstack）→ 内部 ALB（dualstack，双栈私有子网）
  → ECS Fargate 上的 Envoy v1.40（distroless，ARM64，纯 IPv6 子网，目标组 IPv6）
  → 目标有 AAAA：egress-only 互联网网关，源地址在代理子网的 /64 内
  → 目标只有 A：DNS64 合成 64:ff9b::/96 → NAT 网关（NAT64），源地址是 Elastic IP
  → EgressMode=ipv4-fixed：固定连 64:ff9b::<TargetIPv4>，源地址是 Elastic IP
```

两个主要参数：`CustomerId`（默认 `example`）和 `TargetUrl`（默认 `https://example.com/`）。默认把 `https://<分发>/_/proxy/example/<路径>?<查询>` 转发到 `https://example.com/<路径>?<查询>`（`StripPathPrefix=true`；设为 `false` 时路径原样转发），保留原始编码路径和查询串。`/_/proxy/example`（无斜杠）、其他客户和其他路径返回 404。每个客户一个栈，多个栈可以挂在同一个分发上（行为 `/_/proxy/<CustomerId>/*` 互不冲突）。

镜像直接用 Docker Hub 上 Envoy 官方的 distroless 版本（无 shell，非 root），不经过 ECR。Envoy 的完整配置由栈参数生成，以 `--config-yaml` 传入；上游是两个固定集群（`target_https`、`target_http`，按 `TargetUrl` 的协议选用）和写死的 Host 改写，请求无法指定其他上游。

**全链路无缓存**：CloudFront 用 CachingDisabled（错误响应也不缓存）；ALB 没有缓存；Envoy 没有缓存过滤器，并把每个代理响应的 `Cache-Control` 覆盖为 `no-store`，浏览器和中间代理也不会缓存。

### 10.2 依赖的行为与出处

| 行为 | 模板里的用法 | 出处 |
|---|---|---|
| ECS 支持在纯 IPv6 子网运行任务（2025-09 起），Fargate 平台 1.4.0+，不支持 ECS Exec，服务要用双栈负载均衡器 + IPv6 目标组 | Service 放在 `ProxySubnet1/2`，目标组 `IpAddressType: ipv6` | [What's New](https://aws.amazon.com/about-aws/whats-new/2025/09/amazon-ecs-ipv6-only-support/)、[Fargate task networking](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/fargate-task-networking.html) |
| 纯 IPv6 是否需要账户设置 `dualStackIPv6` | README 建议开启；测试账号 us-west-2 已开启 | **【文档未找到】**：文档只把它列为双栈的条件 |
| 纯 IPv6 子网：`Ipv6Native` 只能在创建时设置，不能有 IPv4 CIDR，必须有 IPv6 CIDR；主机名必须用 `resource-name` | 子网属性 + `PrivateDnsNameOptionsOnLaunch` | [CreateSubnet](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_CreateSubnet.html)、[ModifySubnetAttribute](https://docs.aws.amazon.com/AWSEC2/latest/APIReference/API_ModifySubnetAttribute.html) |
| 公有 NAT 网关出互联网时以其 Elastic IP 为源地址 | 输出 `EgressIpv4Addresses` | [NAT gateways](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-nat-gateway.html) |
| egress-only 互联网网关有状态、不做地址转换，IPv6 地址本身就是公网地址 | 输出 `EgressIpv6Prefixes`（每个代理子网的 /64） | [Egress-only internet gateway](https://docs.aws.amazon.com/vpc/latest/userguide/egress-only-internet-gateway.html)。空闲超时 **【文档未找到】** |
| VPC origin 支持 dualstack（2026-10-15 起），取值只有 `ipv4` 和 `dualstack`；VPC 必须有互联网网关；子网要有空闲 IPv4 和 IPv6 地址 | `AWS::CloudFront::VpcOrigin` | [What's New](https://aws.amazon.com/about-aws/whats-new/2026/10/cloudfront-vpc-origin-dualstack/)、[API](https://docs.aws.amazon.com/cloudfront/latest/APIReference/API_VpcOriginEndpointConfig.html)、[VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) |
| 双栈 VPC origin 的安全组：同时放行 `com.amazonaws.global.cloudfront.origin-facing` 和 `com.amazonaws.global.ipv6.cloudfront.origin-facing`，可在创建 VPC origin 之前配置 | 自定义资源按名字查出两个前缀列表 ID；ALB 挂两个安全组，各放一个前缀列表 | [VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) |
| CloudFront 托管前缀列表权重 55，安全组默认 60 条规则；配额文档说 IPv4、IPv6 规则分开计 | ALB 只开一个监听端口；两个前缀列表分放在两个安全组（`AlbSecurityGroup`、`AlbSecurityGroupIpv6`） | [托管前缀列表](https://docs.aws.amazon.com/vpc/latest/userguide/working-with-aws-managed-prefix-lists.html)、[VPC 配额](https://docs.aws.amazon.com/vpc/latest/userguide/amazon-vpc-limits.html#vpc-limits-security-groups)。**实测与文档不符**（2026-12-02，us-east-1）：引用前缀列表的规则按权重同时计入 IPv4 和 IPv6 配额，两个列表放进同一个安全组时第二条报 `RulesPerSecurityGroupLimitExceeded`，分放两个安全组则都成功（每组还剩 5 条） |
| VPC origin 的源响应超时 1–120 秒、keepalive 1–300 秒；不支持 gRPC 和源站侧 Lambda@Edge | `OriginReadTimeout` 最大 120；keepalive 60 秒，ALB 空闲超时至少 61 秒 | [配额](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/cloudfront-limits.html)、[VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) |
| 托管源请求策略：只有 AllViewerAndCloudFrontHeaders-2022-06（`33f36d7e-…`）同时转发查看者头（含 Host）和 `CloudFront-Forwarded-Proto` 等 CloudFront 头 | 代理行为用它；Envoy 据此写 `X-Forwarded-Proto` 和 `X-Forwarded-Host` | [托管源请求策略](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-origin-request-policies.html)；`get-origin-request-policy` 实测 |
| CachingDisabled 三个 TTL 都是 0，错误响应也不缓存 | 两个行为都用它 | 见 9.4 的出处 |
| `redirect-to-https`：GET 301，HTTP/1.1 的 POST 307；`https-only`：403 | 参数 `ViewerProtocolPolicy` | [查看者 HTTPS](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-https-viewers-to-cloudfront.html) |
| Secrets Manager 动态引用可用于所有资源属性（自定义资源除外），值会出现在目标服务里 | 新建分发时 `X-Origin-Verify` 头；已有分发由 Lambda 读取 | [动态引用](https://docs.aws.amazon.com/AWSCloudFormation/latest/UserGuide/dynamic-references-secretsmanager.html)；分发配置里可见明文（实测） |
| 内部 ALB 可以是 dualstack，子网必须同时有 IPv4 和 IPv6；IPv6 目标必须在 VPC 的 IPv6 CIDR 内；空闲超时 1–4000 秒 | ALB 与目标组 | [ALB](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/application-load-balancers.html)、[创建 ALB](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/create-application-load-balancer.html)、[注册目标](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/target-group-register-targets.html)、[属性](https://docs.aws.amazon.com/elasticloadbalancing/latest/APIReference/API_LoadBalancerAttribute.html)。注：CloudFormation 架构和 API 参考里仍写着"内部负载均衡器必须用 ipv4"，已过时，账号里现有的内部 dualstack ALB 可证 |
| CloudFront 到 VPC origin 用 HTTPS 时按哪个名字校验证书 | `AlbCertificateArn` 选项（默认关闭） | **【文档未找到】**；通用规则是校验源站域名（[到源站的 HTTPS](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-https-cloudfront-to-custom-origin.html)），VPC origin 未说明，所以默认 HTTP |
| DNS64：只有在没有 AAAA 记录时才合成 `64:ff9b::/96` 地址；NAT64 在 NAT 网关上自动可用，路由 `64:ff9b::/96` 指向 NAT 网关 | 代理子网路由表；Envoy 集群 `dns_lookup_family: V6_ONLY`，只查 AAAA | [DNS64 and NAT64](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateway-nat64-dns64.html) |
| Amazon DNS 的 IPv6 地址 `fd00:ec2::253`（Nitro）；安全组和 NACL 不过滤到 Amazon DNS 的流量 | Envoy 用任务 `/etc/resolv.conf` 里的 DNS 服务器（c-ares 默认），不写死地址 | [Amazon DNS server](https://docs.aws.amazon.com/vpc/latest/userguide/AmazonDNS-concepts.html)。Fargate 是否可直接访问 `fd00:ec2::253` **【文档未找到】** |
| NAT 网关空闲 350 秒丢弃连接 | 上游连接空闲 60 秒关闭；TCP keepalive 60 秒（长 WebSocket 也不会被 NAT 丢弃） | [NAT 网关排障](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateway-troubleshooting.html#nat-gateway-troubleshooting-timeout) |
| Docker Hub 匿名拉取每 6 小时 100 次，按 IPv4 地址或 IPv6 /64 计 | 默认镜像 `envoyproxy/envoy:distroless-v1.40.2`；可选 `ImageRepositoryCredentialsArn`（ECS 私有仓库认证） | [Docker Hub 限额](https://docs.docker.com/docker-hub/usage/)、[ECS 私有仓库认证](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/private-auth.html)；Docker Hub 的 registry、auth 和层 CDN 都有 AAAA（2026-12-02 实测） |
| 接口端点在纯 IPv6 子网只能用 `ipv6` 类型 | `CreateVpcEndpoints=true` 时的 CloudWatch Logs 端点 | [接口端点](https://docs.aws.amazon.com/vpc/latest/privatelink/privatelink-access-aws-services.html) |
| Fargate 的 awslogs 在纯 IPv6 任务里是否自动用 CloudWatch Logs 双栈地址 | 不依赖：没有 IPv6 时走 NAT64，或开启端点 | **【文档未找到】** |
| VPC origin 支持 WebSocket（2026-05 起）；10 分钟无数据断开；查看者不能用 HTTP/2、HTTP/3 建 WebSocket | Envoy `upgrade_configs: websocket` | [What's New](https://aws.amazon.com/about-aws/whats-new/2026/05/amazon-cloudfront-websockets-vpc-origins/)、[WebSockets](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/distribution-working-with.websockets.html) |
| `Fn::ToJsonString` 需要 `AWS::LanguageExtensions` 变换，内部可用 `Fn::If`、`Fn::Sub`、`Fn::Select`、`Fn::Split`、`Ref` 等 | Envoy 配置写成结构化 YAML，CloudFormation 转成 JSON 作为 `--config-yaml` 参数；部署需要 `CAPABILITY_AUTO_EXPAND` | [Fn::ToJsonString](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/intrinsic-function-reference-ToJsonString.html)、[LanguageExtensions](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/transform-aws-languageextensions.html)；临时变更集实测（10.5 Q2） |
| ECS 把 Secrets Manager 的值作为环境变量注入容器 | 源站秘密 `PROXY_ORIGIN_SECRET`，不出现在任务定义里 | [ECS secrets](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/secrets-envvar-secrets-manager.html) |
| Envoy：`--config-yaml` 直接给出配置；LOGICAL_DNS 集群新连接用 DNS 返回的第一个地址，适合经 DNS 访问的大型 Web 服务；`dns_lookup_family`；`prefix_rewrite`、`host_rewrite_literal`、`append_x_forwarded_host`；`use_remote_address` 时追加 XFF；Lua 过滤器（LuaJIT） | 整个 Envoy 配置 | [CLI](https://www.envoyproxy.io/docs/envoy/v1.40.2/operations/cli)、[服务发现](https://www.envoyproxy.io/docs/envoy/v1.40.2/intro/arch_overview/upstream/service_discovery)、[Cluster](https://www.envoyproxy.io/docs/envoy/v1.40.2/api-v3/config/cluster/v3/cluster.proto)、[Route](https://www.envoyproxy.io/docs/envoy/v1.40.2/api-v3/config/route/v3/route_components.proto)、[头处理](https://www.envoyproxy.io/docs/envoy/v1.40.2/configuration/http/http_conn_man/headers)、[Lua](https://www.envoyproxy.io/docs/envoy/v1.40.2/configuration/http/http_filters/lua_filter) |
| Envoy Lua 里能否用 `os.getenv` 读环境变量 | 读源站秘密；读不到或长度不足 32 时，除 `/healthz` 外一律 403 | **【文档未找到】**；`distroless-v1.40.2`（arm64）实测可用 |

### 10.3 白名单要放行什么

| EgressMode | 目标解析结果 | 目标看到的源地址 |
|---|---|---|
| `ipv6-preferred`（默认） | 有 AAAA | `EgressIpv6Prefixes` 里的某个地址（每个可用区一个 /64，任务地址会变，网段不变） |
| `ipv6-preferred` | 只有 A | `EgressIpv4Addresses`（NAT64） |
| `ipv4-fixed` | 不解析，连 `TargetIPv4` | `EgressIpv4Addresses`；只要一个地址时用 `NatGatewayCount=1` |

拿地址：`aws cloudformation describe-stacks --stack-name <栈> --query "Stacks[0].Outputs[?starts_with(OutputKey,'Egress') || OutputKey=='AllowlistOnTarget'].[OutputKey,OutputValue]" --output text`。目标有 AAAA 时不会回退到 IPv4，DNS 可能变化的话两组都放行。

### 10.4 成本（us-west-2）

NAT 网关每小时 $0.045，处理数据每 GB $0.045（NAT64 流量同样计费）；Elastic IP 每小时 $0.005；egress-only 互联网网关不收费，只有正常的数据传出费；接口端点每个可用区每小时 $0.01 加每 GB $0.01；Fargate ARM 每 vCPU 小时 $0.03238、每 GB 小时 $0.00356。默认配置（2 个 NAT、2 个任务）约 $87/月加 ALB、CloudFront 和流量。出处：[VPC 定价](https://aws.amazon.com/vpc/pricing/)、[Fargate 定价](https://aws.amazon.com/fargate/pricing/)、[PrivateLink 定价](https://aws.amazon.com/privatelink/pricing/)。

### 10.5 验证记录（2026-12-02）

| # | 验证项 | 方法 | 结果 |
|---|---|---|---|
| Q1 | 模板语法与属性 | `cfn-lint` 1.61（`scripts/verify.sh` 里运行） | ✅ 无错误；模板约 64 KB，超过 `--template-body` 的 51,200 字节，要用控制台上传或 `--s3-bucket`；需要 `CAPABILITY_IAM` 和 `CAPABILITY_AUTO_EXPAND` |
| Q2 | CloudFormation 实际展开的 Envoy 配置 | 临时栈 `oa-mcp-proxy-selftest-*` 只建变更集（ipv4-fixed、自定义端口、源站秘密），读取 Processed 模板后删除变更集、空栈和临时 S3 对象 | ✅ 变更集 CREATE_COMPLETE，53 个资源；`--config-yaml` 被展开成普通字符串，与 `oa-mcp-proxy/tests/render.py` 的结果逐字段相同 |
| Q3 | 模板与 Envoy 配置的设计约束 | `tests/test_oa_mcp_proxy.py`（用 render.py 按参数生成配置）+ 真实镜像里 `envoy --mode validate`（只读根、默认非 root 用户，3 组参数） | ✅ 38 项通过（含：每个安全组的前缀列表权重 + 其他规则 ≤ 60、`MinTasks` 默认 2）；故意改坏 8 处（解析允许 IPv4、去掉 `no-store`、秘密头转发给上游、路径改写错误、Host 取自请求头、Lua 接受空秘密、上游空闲超过 350 秒、已有分发上的行为不按客户区分），每处都有测试失败 |
| Q4 | 自定义资源 | 用假的 EC2 / CloudFront / Secrets Manager 客户端执行模板里的 Lambda 代码 | ✅ |
| Q5 | Envoy 功能 | `oa-mcp-proxy/tests/functional_test.py`：Docker 里的 IPv6 网络和 TLS 上游，按生产方式运行 Envoy（镜像自带入口、非 root、只读根）：路径映射（去前缀 / 原样，`%2F` 不变）、Host 与 `X-Forwarded-*`、经 IPv6 访问上游、SSRF（伪造 Host、绝对 URI、`@host`、`//host`）、5 MB POST 与各方法、流式、WebSocket、源站秘密（含大小写不同、缺失和过短时一律 403）、TLS（CA、SAN 不符、关闭校验）、ipv4-fixed、只有 A 记录的名字不会被访问、`Cache-Control: no-store`、访问日志不含查询串、http 目标 | ✅ 16/16。首轮发现 1 个问题：`use_remote_address` 让 Envoy 给上游加了 `x-envoy-external-address`（值是 ALB 地址），已在路由上删除；另外访问日志加了 TLS 失败原因字段 |
| Q6 | 真实部署（us-east-1，账号 131166810173） | 临时栈 `oa-mcp-proxy-selftest-1202`（`CreateDistribution=true`，区域 us-east-1a/1b，其余默认），按 README "Verify a deployment" 逐项做，依次改参数更新同一个栈 | ✅ 建栈 20 多分钟（主要是 VPC origin 和分发）。两个任务从 Docker Hub 经 IPv6 拉镜像成功，ALB 目标（IPv6）健康。`curl -4` 和 `curl -6` 都通；`TargetUrl=https://ipv4.icanhazip.com/`（只有 A 记录，DNS64/NAT64）返回的正是两个 NAT 网关 Elastic IP；`ipv6.icanhazip.com` 返回的地址在两个代理子网的 /64 内；`ipv4-fixed` 指向双栈的 `icanhazip.com` 仍只出现 Elastic IP；每次都是 `x-cache: Miss from cloudfront` + `cache-control: no-store`；前缀外 404，HTTP 301 到 HTTPS，POST 正常；`OriginSecretArn`（临时秘密）下经 CloudFront 200，即纯 IPv6 任务能取到 Secrets Manager 秘密；`echo.websocket.org` 的 WebSocket 回显正常（访问日志 101）；4 次滚动更新 Elastic IP 不变；访问日志字段齐全、无查询串。删除栈约 10 分钟，CloudFront 托管 ENI 在 VPC origin 删除后约 1 分钟内消失，没有残留；临时秘密和 S3 对象同次删除 |
| Q7 | Q6 中发现并修正的问题 | | ① **首次建栈失败**：`AlbIngressCloudFrontIpv6` 报 `The maximum number of rules per security group has been reached`。用两个临时安全组复现：同一组里先放 IPv4 列表成功、再放 IPv6 列表失败（`RulesPerSecurityGroupLimitExceeded`）；IPv6 列表单独放一组成功，且还能再加 5 条 IPv6 和 1 条 IPv4 规则。即前缀列表规则按权重 55 同时占 IPv4 和 IPv6 两边的配额，与配额文档"分开计"的说法不符（见 10.2）。修正：ALB 挂两个安全组，`AlbSecurityGroup` 放 IPv4 列表、`AlbSecurityGroupIpv6` 放 IPv6 列表，出站都只到任务 8080；测试 `test_every_security_group_fits_the_default_rule_quota` 检查每个安全组最多一个 CloudFront 列表、合计不超过 60。② **默认只剩一个任务**：`DesiredCount=2`、`MinTasks=1` 时，空闲服务在部署后几分钟就被目标跟踪缩到 1 个任务（单可用区），与"每区一个任务"和成本表不符。修正：`MinTasks` 默认改为 2 |

---

## 11. 参考

**AWS**：[IdC 外部 IdP](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-idp.html) · [other-idps（NameID 要求）](https://docs.aws.amazon.com/singlesignon/latest/userguide/other-idps.html) · [更换身份源](https://docs.aws.amazon.com/singlesignon/latest/userguide/manage-your-identity-source-change.html) · [实例类型对比](https://docs.aws.amazon.com/singlesignon/latest/userguide/identity-center-instances.html) · [SCIM](https://docs.aws.amazon.com/singlesignon/latest/userguide/provision-automatically.html) · [Identity Store API](https://docs.aws.amazon.com/singlesignon/latest/IdentityStoreAPIReference/welcome.html) · [IdC 限额](https://docs.aws.amazon.com/singlesignon/latest/userguide/limits.html) · [Quick + IdC 用户管理](https://docs.aws.amazon.com/quick/latest/userguide/managing-user-access-idc.html) · [Quick 计费](https://docs.aws.amazon.com/quick/latest/userguide/understanding-quick-user-billing.html) · [CreateRoleMembership](https://docs.aws.amazon.com/quicksight/latest/APIReference/API_CreateRoleMembership.html) · [Quick MCP](https://docs.aws.amazon.com/quick/latest/userguide/mcp-integration.html) · [Flows](https://docs.aws.amazon.com/quick/latest/userguide/working-with-flows.html) · [Routines](https://docs.aws.amazon.com/quick/latest/userguide/working-with-routines.html) · [Smart Approvals](https://docs.aws.amazon.com/quick/latest/userguide/smart-approvals.html) · [Quick Automate](https://docs.aws.amazon.com/quick/latest/userguide/using-amazon-quick-automate.html) · [Desktop 企业登录](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)

**独立代理栈（第 10 章）**：出处见 10.2 表格。

**代理路由（第 9 章）**：[CloudFront VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html) · [行为匹配顺序](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/DownloadDistValuesCacheBehavior.html#DownloadDistValuesPathPattern) · [CachingDisabled](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/using-managed-cache-policies.html#managed-cache-policy-caching-disabled) · [错误响应的缓存](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/HTTPStatusCodes.html#HTTPStatusCodes-cached-errors) · [NAT 网关](https://docs.aws.amazon.com/vpc/latest/userguide/vpc-nat-gateway.html) · [NAT 网关 350 秒空闲超时](https://docs.aws.amazon.com/vpc/latest/userguide/nat-gateway-troubleshooting.html#nat-gateway-troubleshooting-timeout) · [EKS IPv6](https://docs.aws.amazon.com/eks/latest/userguide/cni-ipv6.html) · [Envoy Gateway Backend](https://gateway.envoyproxy.io/docs/tasks/traffic/backend/) · [Envoy Gateway 兼容矩阵](https://gateway.envoyproxy.io/news/releases/matrix/)

**飞书**：[AnyCross SAML](https://anycross.feishu.cn/documentation/sso/protocol/SAML) · [AnyCross AWS 国际站](https://anycross.feishu.cn/documentation/sso/third-party/aws_user_intl_sso) · [授权码](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code) · [token v3](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/authentication-management/access-token/get-user-access-token-v3) · [user_info](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get) · [Task v2](https://open.feishu.cn/document/task-v2/overview) · [消息搜索](https://open.feishu.cn/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search) · [消息回复](https://open.feishu.cn/document/server-docs/im-v1/message/reply) · [事件订阅](https://open.feishu.cn/document/server-docs/event-subscription-guide/overview) · [官方远程 MCP 工具](https://open.feishu.cn/document/mcp_open_tools/mcp-supported-tools) · [larksuite/cli](https://github.com/larksuite/cli) · [lark-openapi-mcp](https://github.com/larksuite/lark-openapi-mcp)

**AWS 中国博客 / 样例**：[Quick SSO 与飞书集成指南](https://aws.amazon.com/cn/blogs/china/amazon-quick-sso-integration-guide/) · [基于 AgentCore 的飞书 MCP](https://aws.amazon.com/cn/blogs/china/amazon-quick-build-mcp-service-design-practice/) · [Quick 接入飞书远程 MCP](https://aws.amazon.com/cn/blogs/china/quick-amazon-quick-lark/) · [aws-samples/sample-lark-mcp-on-agentcore](https://github.com/aws-samples/sample-lark-mcp-on-agentcore) · [aws-samples/sample-for-amazon-quick-sso-with-feishu](https://github.com/aws-samples/sample-for-amazon-quick-sso-with-feishu)（Cognito，面向 IAM 联合账号，不适用 IdC 账号）

**内部参考**：[AWS Quick 企业端到端落地实践手册](https://amzn-chn.feishu.cn/docx/Q9AId0pD9oY7Fjxt340cz15znOf) · [飞书 × AWS Quick 集成方案对比与选型建议](https://amzn-chn.feishu.cn/docx/SHyXdcgXsoJth7xfXWxcXe4jnKr) · [AWS Quick 身份体系选型与 SSO 集成完整指南](https://amzn-chn.feishu.cn/docx/ChBUdoenDoKVEvxJ5tZccaOinNd)
