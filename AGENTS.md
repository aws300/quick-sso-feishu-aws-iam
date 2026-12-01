# quick-sso-feishu-aws-iam

Feishu sign-in to Amazon Quick via IAM Identity Center + Lambda, auto registration of Quick users,
and a Feishu inbox MCP server for Quick Flows. Python 3.13 Lambdas (arm64), SAM templates.

## Verify

`scripts/verify.sh` — offline; runs all tests (SAML checked by python3-saml/libxmlsec1, MCP checked
by the official MCP Python SDK client, Feishu event AES/signature). Must pass before a change is done.

## Layout

- `src/feishu_idc_bridge/` SAML IdP bridge + JIT (`app.py` routes, `saml.py`, `feishu.py`, `provision.py`)
- `src/feishu_idc_sync/` contact-event and reconcile sync into the identity store
- `src/feishu_inbox_mcp/` MCP server (`server.py`), tools (`tools.py`), Feishu calls (`feishu_api.py`), OAuth front (`oauth.py`)
- `infra/` SAM templates; build the shared bundle with `scripts/build.sh` first
- `docs/solution.md` the customer document (Chinese by request); `docs/usage.md` endpoints, config, commands; `docs/research/` cited evidence

## Rules

- Every Feishu/AWS behaviour the code relies on must be cited in `docs/solution.md` with an official
  URL; mark anything not documented as such. Do not add endpoints from memory.
- Feishu token exchange uses `https://accounts.feishu.cn/oauth/v3/token` (v2 is legacy).
- IdC needs NameID format `emailAddress` equal to the IdC UserName; the bridge uses the email as both.
- Live checks against AWS (`scripts/verify_idc_jit.py`, self-test stacks) must create only
  temporary, clearly named resources and delete them in the same run. Never add test users to
  groups mapped to Quick roles (that bills them).
- The test account 131166810173 uses an IdC account instance; do not try to change its identity
  source (it would also move the Kiro apps on that instance).

## When X, read Y

- Changing sign-in or provisioning: `docs/solution.md` sections 2–3, `docs/research/aws-identity.md`
- Changing MCP tools or Feishu calls: section 4, `docs/research/feishu-open-platform.md`
- Changing the Flow design: section 5, `docs/research/quick-flows-mcp.md`
