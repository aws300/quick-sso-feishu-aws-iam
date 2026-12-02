# quick-sso-feishu-aws-iam

Research and reference implementation: Feishu (Lark) sign-in to Amazon Quick through AWS IAM
Identity Center, automatic registration of Quick users, and Quick reading and auto-handling a
user's Feishu tasks and unread messages through an MCP server and Quick Flows.

## One-click deployment (Feishu sign-in for Amazon Quick and Kiro)

1. **Feishu app** ([open.feishu.cn](https://open.feishu.cn/app) > Create self-built app): add user
   scopes `contact:user.email:readonly` and `contact:user.employee:readonly`, publish a version and
   approve it in the Feishu admin console. Copy the **App ID** and **App Secret** from
   "Credentials & Basic Info".
2. **Download** [`cloudformation/feishu-sso.yaml`](cloudformation/feishu-sso.yaml) (Raw > Save).
3. **CloudFormation console, us-east-1** > Create stack > Upload a template file > enter the
   App ID and App Secret (everything else has defaults) > acknowledge IAM > Submit. CLI:
   `aws cloudformation create-stack --region us-east-1 --stack-name feishu-sso --template-body file://feishu-sso.yaml --capabilities CAPABILITY_IAM --parameters ParameterKey=FeishuAppId,ParameterValue=cli_xxx ParameterKey=FeishuAppSecret,ParameterValue=xxx`
4. Add the stack output **FeishuRedirectUrl** to the Feishu app > Security Settings > Redirect URLs.

The stack finds the IAM Identity Center instance that Quick and Kiro use (creates one if the account
has none) and **replaces its identity source with Feishu**: a previous external IdP (Okta, Entra
ID, ...) is removed; users, groups and assignments are kept. It stops with a message instead when
Quick signs in without IAM Identity Center (Quick cannot change that without deleting the Quick
account) or when IdC uses Active Directory. New users get the Quick role `READER_PRO` and Kiro Pro
(both billed); set `QuickRole` / `KiroSubscription` to change that. Existing IdC users keep access
only if their user name is their Feishu email. Deleting the stack leaves IdC pointing at the
removed bridge; change the identity source in the IdC console afterwards.

The Lambda code is downloaded from this repository (`dist/`, tag in `CodeBaseUrl`) and checked
against the SHA-256 values in the template. Maintainers: `scripts/build.sh && .venv/bin/python
scripts/package_oneclick.py vX.Y.Z`, commit, tag `vX.Y.Z`, push the tag.

## Documents

The solution document (Chinese, customer-facing) is [`docs/solution.md`](docs/solution.md).
Evidence with verbatim quotes from the official docs is in [`docs/research/`](docs/research/).

| Path | What |
|---|---|
| `src/feishu_idc_bridge/` | Lambda: SAML 2.0 IdP for IAM Identity Center, backed by Feishu OAuth (v3 token), JIT user creation in the identity store (option B) |
| `src/feishu_idc_sync/` | Lambda: Feishu contact events (AES + signature) and scheduled reconcile, creating/offboarding identity-store users (option A, with Feishu AnyCross as SAML IdP) |
| `src/feishu_inbox_mcp/` | Lambda: stateless MCP server (Streamable HTTP) with 7 Feishu tools (my tasks, unread messages, chat history with a person for a day, reply, create/complete task, mark handled) and a thin OAuth front (RFC 9728/8414 metadata, token proxy to Feishu v3) |
| `cloudformation/feishu-sso.yaml`, `dist/` | Single-file one-click stack and its pinned Lambda zips |
| `src/deploy_custom/` | Custom resources: IdC discovery and identity-source switch (`idc.py`), signing material, CloudFront route, Quick role mapping |
| `src/edge_body_hash/` | Lambda@Edge: `x-amz-content-sha256` for POST bodies (CloudFront OAC to Lambda) |
| `infra/*.yaml` | SAM templates: `stack.yaml` (same one-click stack, `scripts/deploy.sh`), `template.yaml` (bridge), `sync.yaml`, `inbox-mcp.yaml` |
| `scripts/` | `build.sh` (arm64 bundle), `make_secret.py`, `verify.sh`, live checks `verify_idc_jit.py`, `e2e_deployed.py`, `mcp_probe.py` |
| `tests/` | python3-saml SP validation, handler flows, MCP SDK client (incl. OAuth), Feishu event crypto |

Verify: `scripts/verify.sh`.
