# Usage

Three AWS Lambda functions (Python 3.13, arm64) that connect Feishu (Lark) with Amazon Quick
Enterprise through IAM Identity Center. The design, the API evidence and the verification record
are in [`solution.md`](solution.md) (Chinese).

## Commands

| Command | What it does |
|---|---|
| `scripts/verify.sh` | Offline tests (creates `.venv` from `requirements-dev.txt` on first run) |
| `scripts/build.sh` | Builds the shared arm64 bundle `build/lambda` used by all templates |
| `python scripts/make_secret.py <name> <region>` | Creates the bridge secret: SAML key + self-signed cert, state key, `FEISHU_APP_SECRET` from env |
| `aws cloudformation package` + `deploy` on `infra/*.yaml` | Deploys a component (SAM transform; needs `CAPABILITY_IAM CAPABILITY_AUTO_EXPAND`) |
| `python scripts/verify_idc_jit.py <identity-store-id> <region>` | Live JIT check with a temporary user and group, deleted afterwards |
| `python scripts/e2e_deployed.py <bridge-url> <acs> <issuer>` | Drives a deployed bridge end to end and validates the SAML response |
| `python scripts/mcp_probe.py <mcp-url>/mcp <bearer>` | Calls a deployed MCP server with the official MCP SDK client |

## Single-file deployment (`cloudformation/feishu-sso.yaml`)

Upload the file in the CloudFormation console (us-east-1); only `FeishuAppId` and
`FeishuAppSecret` are required. The Feishu-side setup (before and after deploying) and
troubleshooting are in the README; the Chinese guide is `docs/solution.md` section 6.0. Custom resources (`src/deploy_custom/`):
`IdentityCenter` (find or create the instance, check Quick and Kiro), `IdentityStoreGroup`,
`QuickRoleMembership`, `SigningMaterial`, `DistributionRoute`, `IdentitySource` (switch IdC to the
bridge, replacing other external IdPs; stores IdC ACS URLs and issuer in the bridge secret). Rebuild
the zips with `scripts/build.sh && .venv/bin/python scripts/package_oneclick.py vX.Y.Z`.

## One-click deployment from a checkout (`infra/stack.yaml`, `scripts/deploy.sh`)

Feishu sign-in for Amazon Quick and Kiro in one stack (us-east-1, because of Lambda@Edge):
bridge Lambda (Function URL `AWS_IAM`, reachable only through CloudFront OAC), Lambda@Edge
origin-request function that adds `x-amz-content-sha256` for POST bodies, OAC, a new CloudFront
distribution or a `<PathPrefix>/*` route on an existing one, signing key/cert and state key in
Secrets Manager, the IdC group for new users with its Quick role, and a Kiro plan per new user.

```bash
FEISHU_APP_ID=cli_xxx FEISHU_APP_SECRET=... IDENTITY_STORE_ID=d-xxxxxxxxxx \
IDC_ACS_URLS="<dual-stack ACS>,<IPv4 ACS>" IDC_ISSUER_URL=<issuer> \
[EXISTING_DISTRIBUTION_ID=E... PUBLIC_HOST=sso.example.com] STACK=feishu-sso scripts/deploy.sh
```

Optional env: `PATH_PREFIX` (`/quick-sso`), `QUICK_GROUP` (`quick-feishu-users`), `QUICK_ROLE`
(`READER_PRO`, `NONE` = no mapping), `KIRO_SUBSCRIPTION` (`pro`, empty = none),
`ALLOWED_TENANT_KEYS`, `ALLOWED_EMAIL_DOMAINS`, `APP_START_URL`, `IDENTITY_STORE_REGION`,
`ARTIFACT_BUCKET` (default: a private `<account>-<stack>-artifacts` bucket).

Manual steps (no API for them):
1. Feishu app: follow "Step 1: Feishu app" in the README (scopes `contact:user.email:readonly`,
   `contact:user.employee:readonly`, availability, version approval, App ID / App Secret).
2. IdC > Settings > Change identity source > External identity provider: copy both ACS URLs and
   the issuer, keep the wizard open.
3. Run `scripts/deploy.sh`; add output `FeishuRedirectUrl` to the Feishu app's redirect URLs.
4. Upload output `IdpMetadataUrl` in the wizard and confirm. To rotate the certificate later:
   import the new one under Authentication, then delete the old one.
5. With an existing distribution: CNAME `PUBLIC_HOST` to it. If another CloudFormation stack owns
   that distribution, its next update drops the route; run `scripts/deploy.sh` again.

Kiro: `kiro-cli login --license pro --identity-provider <IdC portal URL> --region <region>`.
Kiro plans and Quick roles are billed and survive deletion of the IdC user; unsubscribe first.

## Components

### SAML bridge (`infra/template.yaml`, option B)

Routes on the Function URL:

| Route | Purpose |
|---|---|
| `GET /saml/metadata` | IdP metadata to upload to IAM Identity Center (external identity provider) |
| `GET\|POST /saml/sso` | SP-initiated sign-in from IAM Identity Center |
| `GET /login` | IdP-initiated sign-in |
| `GET /callback` | Feishu OAuth redirect URI (add to the Feishu app's redirect URL list) |

Parameters: `IdentityStoreId`, `IdcAcsUrl`, `IdcIssuerUrl`, `FeishuAppId`, `SecretArn`,
`DefaultGroups` (IdC groups for new users, mapped to a Quick role), `AllowedTenantKeys`,
`AllowedEmailDomains`, `AppStartUrl`, `BaseUrl`, `PathPrefix`, `CloudFrontDistributionArn`
(Function URL becomes `AWS_IAM`), `SsoBindings`, `FeishuScope`, `FeishuPkce` (default `false`:
Feishu rejected every `code_verifier` in a live test), `KiroSubscription`. Secret keys: `feishu_app_secret`, `state_key`,
`saml_private_key_pem`, `saml_cert_pem`.

### Contact sync (`infra/sync.yaml`, option A)

Function URL = Feishu event request URL for `contact.user.created_v3`, `updated_v3`,
`deleted_v3`. EventBridge runs a reconcile every 6 hours; run it by hand with payload
`{"action":"reconcile"}`. Parameters: `IdentityStoreId`, `FeishuAppId`, `SecretArn`
(`feishu_app_secret`, `feishu_encrypt_key`, `feishu_verification_token`), `DefaultGroups`,
`SyncDepartmentIds`, `ReconcileSchedule`. Env `DELETE_ON_REMOVE=true` deletes offboarded users
instead of only removing their group memberships.

### Feishu inbox MCP server (`infra/inbox-mcp.yaml`)

| Route | Purpose |
|---|---|
| `POST /mcp` | MCP (Streamable HTTP, JSON responses); `Authorization: Bearer <Feishu user_access_token>` |
| `GET /.well-known/oauth-protected-resource` | RFC 9728 metadata |
| `GET /.well-known/oauth-authorization-server` | RFC 8414 metadata |
| `GET /oauth/authorize` | Redirects to Feishu authorize with the scopes the tools need |
| `POST /oauth/token` | Forwards to `https://accounts.feishu.cn/oauth/v3/token` |

Tools: `feishu_list_my_tasks`, `feishu_list_unread_messages`, `feishu_get_chat_history`,
`feishu_reply_message`, `feishu_create_task`, `feishu_complete_task`,
`feishu_mark_messages_handled`.

Amazon Quick connector: endpoint `<McpUrl>mcp`, User authentication, Client ID/Secret = Feishu
App ID/Secret, Authorization URL `<McpUrl>oauth/authorize`, Token URL `<McpUrl>oauth/token`,
Redirect URL `https://<region>.quicksight.aws.amazon.com/sn/oauthcallback` (also add it to the
Feishu app). Feishu scopes (override with env `FEISHU_SCOPES`): `offline_access task:task:read
task:task:write im:message im:message:readonly im:message.p2p_msg:get_as_user
im:message.group_msg:get_as_user im:message.send_as_user search:message contact:user:search`.

## Not on GitHub

Nothing: no media; secrets live in AWS Secrets Manager.
