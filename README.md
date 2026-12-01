# quick-sso-feishu-aws-iam

Research and reference implementation: Feishu (Lark) sign-in to Amazon Quick through AWS IAM
Identity Center, automatic registration of Quick users, and Quick reading and auto-handling a
user's Feishu tasks and unread messages through an MCP server and Quick Flows.

The solution document (Chinese, customer-facing) is [`docs/solution.md`](docs/solution.md).
Evidence with verbatim quotes from the official docs is in [`docs/research/`](docs/research/).

| Path | What |
|---|---|
| `src/feishu_idc_bridge/` | Lambda: SAML 2.0 IdP for IAM Identity Center, backed by Feishu OAuth (v3 token, PKCE), JIT user creation in the identity store (option B) |
| `src/feishu_idc_sync/` | Lambda: Feishu contact events (AES + signature) and scheduled reconcile, creating/offboarding identity-store users (option A, with Feishu AnyCross as SAML IdP) |
| `src/feishu_inbox_mcp/` | Lambda: stateless MCP server (Streamable HTTP) with 7 Feishu tools (my tasks, unread messages, chat history with a person for a day, reply, create/complete task, mark handled) and a thin OAuth front (RFC 9728/8414 metadata, token proxy to Feishu v3) |
| `infra/*.yaml` | SAM templates: `template.yaml` (bridge), `sync.yaml`, `inbox-mcp.yaml` |
| `scripts/` | `build.sh` (arm64 bundle), `make_secret.py`, `verify.sh`, live checks `verify_idc_jit.py`, `e2e_deployed.py`, `mcp_probe.py` |
| `tests/` | python3-saml SP validation, handler flows, MCP SDK client (incl. OAuth), Feishu event crypto |

Verify: `scripts/verify.sh`.
