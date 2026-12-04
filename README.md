# quick-sso-feishu-aws-iam

Research and reference implementation: Feishu (Lark) sign-in to Amazon Quick through AWS IAM
Identity Center, automatic registration of Quick users, and Quick reading and auto-handling a
user's Feishu tasks and unread messages through an MCP server and Quick Flows.

## One-click deployment (Feishu sign-in for Amazon Quick and Kiro)

Four steps: set up a Feishu app (about 15 minutes, needs a Feishu tenant admin for the approval),
deploy one CloudFormation file, add one redirect URL in Feishu, sign in. A step-by-step guide in
Chinese with the same content is in [`docs/solution.md`](docs/solution.md) section 6.0.

### What you need

| Who / what | Why |
|---|---|
| A Feishu account that can create apps in the Feishu developer console | Creates the self-built app |
| A Feishu tenant administrator | Approves the app version (self-built apps go live after admin approval) |
| An AWS account with an Amazon Quick account that signs in through **IAM Identity Center** (and, for Kiro, Kiro on the same IdC instance), admin rights, region us-east-1 | The stack creates IAM roles, Lambda, CloudFront, and changes the IdC identity source |
| An email address on every Feishu user who should sign in | The email becomes the IdC user name and the Quick / Kiro identity |

### Step 1: Feishu app (before you deploy)

1. **Create the app.** Open the developer console <https://open.feishu.cn/app> > **Create Custom
   App** (企业自建应用). Enter a name (for example `Amazon Quick SSO`), a description and an icon,
   then **Create**.
2. **Add two user scopes.** **Permissions & Scopes** (权限管理) > **Batch import/export scopes**
   > **Import**, paste the JSON below, then **Next, Review New Scopes** > **Add**:

   ```json
   {"scopes": {"tenant": [], "user": ["contact:user.email:readonly", "contact:user.employee:readonly"]}}
   ```

   `contact:user.email:readonly` returns the user's `email`, `contact:user.employee:readonly` the
   `enterprise_email` (Feishu Mail). The bridge uses `enterprise_email` first, then `email`. Nothing
   else is needed: no tenant scopes, no bot, no events.
3. **Create a version, set the availability.** **Version Management & Release** (版本管理与发布) >
   **Create Version**: version `1.0.0`, **Update notes** and a reason (for example "Amazon Quick and
   Kiro single sign-on; reads the signed-in user's email only"). Under **Availability** (可用范围)
   choose everyone who should sign in: all staff, departments or members. Users outside the
   availability cannot sign in (Feishu error 20010). Save and submit; the version shows
   **Under Review**.
4. **Approve it as admin.** Feishu admin console (管理后台) > **工作台** > **应用审核** > open the
   app > **通过** (Approve). The app is now live.
5. **Copy the credentials.** **Credentials & Basic Info** (凭证与基础信息): copy the **App ID**
   (`cli_...`) and the **App Secret**. The App Secret goes only into the stack parameter (hidden,
   stored in AWS Secrets Manager). Do not put it in files or chat.
6. **Check user emails.** Feishu admin console > **组织架构** (members): each user who should
   sign in needs an email (or Feishu Mail enabled for the tenant). Users without one are refused
   with "Your Feishu account has no email".

If you attach the stack to an existing CloudFront distribution (`ExistingDistributionId` +
`PublicHost`), you already know the redirect URL, `https://<PublicHost><PathPrefix>/callback`
(default path `/quick-sso`). Add it now (step 3 below) so that sign-in works as soon as the stack
switches IAM Identity Center.

### Step 2: deploy the stack

1. Download [`cloudformation/feishu-sso.yaml`](cloudformation/feishu-sso.yaml) (**Raw** > Save as).
2. AWS console, region **us-east-1** > CloudFormation > **Create stack** > **With new resources** >
   **Upload a template file**.
3. Enter **Feishu App ID** and **Feishu App Secret**. The other parameters have defaults:

   | Parameter | Default | Meaning |
   |---|---|---|
   | `QuickRole` | `READER_PRO` | Quick role of new users (`NONE` = no Quick access) |
   | `KiroSubscription` | `pro` | Kiro plan of new users (empty = none) |
   | `AllowedEmailDomains`, `AllowedTenantKeys` | empty | Optional extra limits on who may sign in |
   | `IdentityCenterRegion` | `us-east-1` | Region of IAM Identity Center (= Quick identity region) |
   | `ExistingDistributionId`, `PublicHost`, `PathPrefix` | empty, empty, `/quick-sso` | Use an existing CloudFront distribution instead of a new one |

4. Tick the IAM acknowledgement > **Submit**. It takes about 5 minutes (a new distribution can take
   up to 15).

CLI instead of the console:

```bash
aws cloudformation create-stack --region us-east-1 --stack-name feishu-sso \
  --template-body file://feishu-sso.yaml --capabilities CAPABILITY_IAM \
  --parameters ParameterKey=FeishuAppId,ParameterValue=cli_xxx ParameterKey=FeishuAppSecret,ParameterValue='***'
```

### Step 3: redirect URL in Feishu

Copy the stack output **FeishuRedirectUrl**. In the Feishu developer console > your app >
**Security Settings** (安全设置) > **Redirect URLs** (重定向 URL): paste it > **Add**. In our test it
took effect at once, without a new version. Until it is added, Feishu sign-in fails, because the stack
has already switched IAM Identity Center to Feishu.

### Step 4: sign in

- **Quick:** open the Quick sign-in page (or the stack output **AccessPortalUrl**). You are sent to
  Feishu, approve the consent page, and land in Quick. On the first sign-in the user is created in
  IAM Identity Center and joins the group `quick-feishu-users`, which has the Quick role. Right
  after the first deployment Quick can show "You don't have permission" for a few minutes while it
  syncs the group; try again.
- **Quick Desktop:** an administrator adds the desktop connector once (below), then users enter
  the Quick account name in the desktop app (1.1.4053 or later), choose **Sign In**, and finish the
  same Feishu sign-in in the browser.
- **Kiro:** run the stack output **KiroLogin**
  (`kiro-cli login --license pro --identity-provider <AccessPortalUrl> --region us-east-1`,
  add `--use-device-flow` on a remote machine). The Kiro IDE signs in through IAM Identity Center
  with the same start URL and region (tested here with kiro-cli only). New users get Kiro Pro on
  the first sign-in.

Feishu shows its consent page on every sign-in (observed; not configurable from this side).

**Turning on Quick Desktop (once per account).** Users created by the bridge are not Quick
administrators, so Quick shows them no **Manage account** and no **Inbound connectors**. For an
account on IAM Identity Center the admin console is opened from AWS instead
([Administrator configuration](https://docs.aws.amazon.com/quick/latest/userguide/administrator-configuration.html)):

1. Sign in to the AWS console with an IAM identity that may administer Quick, search for
   **Amazon Quick** and open it. This opens
   `https://<identity-region>.quicksight.aws.amazon.com/sn/console/account/<account-id>/admin`.
2. **Inbound connectors** > **Quick Desktop** tab > **Add desktop connector** > **Use Quick's
   existing configured sign-in method** > **Confirm**. The card shows **Quick Desktop**, type
   **Quick desktop**, **Enabled**. Desktop access is on for all users at once
   ([desktop-enterprise-setup](https://docs.aws.amazon.com/quick/latest/userguide/desktop-enterprise-setup.html)).
3. Check: `aws quicksight list-inbound-connectors --aws-account-id <account-id> --region <identity-region>`
   lists `ibc-desktop-<account-id>-<region>`, status `ENABLED`.

In the desktop app, use the account-name sign-in, not **Continue with single sign-on (SSO)**
(that is for a separate IdP configuration). Details and what the console creates: `docs/solution.md` 3.6.

### What the stack changes in your AWS account

- It finds the IAM Identity Center instance that Quick and Kiro use, or creates one if there is none.
- It **replaces the identity source with Feishu**. A previous external IdP (Okta, Entra ID, ...) is
  disabled and deleted. Users, groups and assignments are kept, but existing users can still sign
  in only if their IdC user name equals their Feishu email.
- It stops with an explanation instead when:
  - Quick does not sign in through IAM Identity Center. Quick cannot change this after the account
    is created; the Quick account would have to be deleted and recreated.
  - IdC uses Active Directory.
- New users get Quick `READER_PRO` and Kiro Pro. Both are billed per user. Deleting an IdC user does
  not end those subscriptions; cancel them first.
- Deleting the stack leaves IdC pointing at the removed bridge. Change the identity source in the
  IdC console afterwards.
- Nothing is public except CloudFront: the Lambda Function URL accepts only CloudFront (OAC).

### Troubleshooting

| Symptom | Fix |
|---|---|
| Feishu says the redirect URL is not allowed | Step 3: the Feishu redirect URL must equal `FeishuRedirectUrl` exactly |
| Feishu error 20010 / "no permission to use the app" | Add the user to the app's availability (admin console > 应用管理 > app > 可用范围) |
| "Your Feishu account has no email" | Give the user an email in the Feishu admin console |
| "Sign-in request rejected. Start again from Amazon Quick." | The sign-in took longer than 10 minutes or cookies were blocked; start again |
| Quick: "You don't have permission" right after the first sign-in | Wait a few minutes (group sync) and sign in again |
| No **Manage account** / **Inbound connectors** in Quick | Feishu users are not Quick admins; open the admin console from the AWS console (search **Amazon Quick**), see "Turning on Quick Desktop" |
| Quick Desktop: "Enterprise sign-in for Quick Desktop has not been configured for this account" | Update the app to 1.1.4053 or later (older versions only know the earlier desktop extension) and check that the desktop connector exists |
| kiro-cli: "No profiles available" | `KiroSubscription` must be `pro`; check the bridge log (stack output `BridgeFunctionName`) for `kiro_subscribe_failed` |
| Stack fails at `IdentityCenter` | Read the message: Quick not on IAM Identity Center, Active Directory source, or IdC in another region (`IdentityCenterRegion`) |

Changing scopes or the availability later needs a new app version and admin approval. Admins can
change the availability directly in the admin console without a new version.

### For maintainers

The Lambda code is downloaded from this repository (`dist/`, tag in `CodeBaseUrl`) and checked
against the SHA-256 values in the template. To release: `scripts/build.sh && .venv/bin/python
scripts/package_oneclick.py vX.Y.Z`, commit, tag `vX.Y.Z`, push the tag.

## Fixed-egress proxy for customer services

Two ways to give a customer service behind an IP allowlist a public entry through CloudFront:

- **[`oa-mcp-proxy/`](oa-mcp-proxy/README.md)** (recommended for new deployments): one
  CloudFormation template with its own VPC, Envoy on ECS Fargate in IPv6-only subnets, an internal
  dual-stack ALB and a dual-stack CloudFront VPC origin. Egress: the NAT gateways' Elastic IPs
  (IPv4, via NAT64) and each proxy subnet's /64 (IPv6). The stack outputs list them.
- The route below, on the shared EKS cluster of stack `nx` (already running on nxdev).

## Customer proxy route (`/_/proxy/*`) and its fixed egress IPs

`https://<CloudFront domain>/_/proxy/<customer_id>/...` is forwarded to the same path on a customer
HTTPS endpoint, through Envoy Gateway on the EKS cluster. Nothing on the way caches, and the
customer sees every request come from a small fixed set of IP addresses, so the endpoint can stay
closed to everyone else (for example an `oa-mcp-connector` inside the customer network).

Set it up on an existing environment with
`.venv/bin/python scripts/proxy_route.py apply [--upstream https://host/]` (default upstream
`https://www.example.com/`; run it again with `--upstream` to change it). A new environment gets
the same objects from the stack template `CloudNativeFormation.yaml` (parameters
`ProxyUpstreamHost`, `ProxyUpstreamPort`).

### Getting the fixed egress IPs after deployment

The addresses are the Elastic IPs of the NAT gateways in the cluster's VPC, one per Availability
Zone. Give **all of them** to the customer: a request leaves through the zone its Envoy pod runs in.

| You have | Command |
|---|---|
| This repository | `.venv/bin/python scripts/proxy_route.py egress` prints one address per line. Other environments: `--cluster <name> --region <region>`. Needs only `eks:DescribeCluster` and `ec2:DescribeNatGateways`; `apply` and `status` print the same list |
| A stack created from `CloudNativeFormation.yaml` with the `ProxyRoute` resource | Output `ProxyEgressIps`: `aws cloudformation describe-stacks --stack-name <stack> --query "Stacks[0].Outputs[?OutputKey=='ProxyEgressIps'].OutputValue" --output text` |
| Only the AWS CLI | `aws ec2 describe-nat-gateways --filter Name=vpc-id,Values=<cluster VPC> Name=state,Values=available --query "NatGateways[?ConnectivityType=='public'].NatGatewayAddresses[].PublicIp" --output text` (the VPC: `aws eks describe-cluster --name <cluster> --query cluster.resourcesVpcConfig.vpcId --output text`) |

To see the address the upstream really receives, run
`.venv/bin/python scripts/proxy_route.py verify`: it sends 30 requests through CloudFront to an
AWS IP echo service over a temporary route and fails if any of them leaves from another address.

The addresses stay the same until the NAT gateways or their Elastic IPs are replaced (for example
when the stack that owns the VPC is rebuilt); get the list again after such a change. They are
shared with every other workload in that VPC. Details: [`docs/usage.md`](docs/usage.md)
"Customer proxy route", [`docs/solution.md`](docs/solution.md) section 9.

## Documents

The solution document (Chinese, customer-facing) is [`docs/solution.md`](docs/solution.md).
Evidence with verbatim quotes from the official docs is in [`docs/research/`](docs/research/).

| Path | What |
|---|---|
| `src/feishu_idc_bridge/` | Lambda: SAML 2.0 IdP for IAM Identity Center, backed by Feishu OAuth (v3 token), JIT user creation in the identity store (option B) |
| `src/feishu_idc_sync/` | Lambda: Feishu contact events (AES + signature) and scheduled reconcile, creating/offboarding identity-store users (option A, with Feishu AnyCross as SAML IdP) |
| `src/feishu_inbox_mcp/` | Lambda: stateless MCP server (Streamable HTTP) with 7 Feishu tools (my tasks, unread messages, chat history with a person for a day, reply, create/complete task, mark handled) and a thin OAuth front (RFC 9728/8414 metadata, token proxy to Feishu v3) |
| `cloudformation/feishu-sso.yaml`, `dist/` | Single-file one-click stack and its pinned Lambda zips |
| `oa-mcp-proxy/` | Standalone fixed-egress proxy stack (CloudFront VPC origin, ALB, Envoy on Fargate, IPv6-only subnets, NAT64, no caching) |
| `src/deploy_custom/` | Custom resources: IdC discovery and identity-source switch (`idc.py`), signing material, CloudFront route, Quick role mapping |
| `src/edge_body_hash/` | Lambda@Edge: `x-amz-content-sha256` for POST bodies (CloudFront OAC to Lambda) |
| `infra/*.yaml` | SAM templates: `stack.yaml` (same one-click stack, `scripts/deploy.sh`), `template.yaml` (bridge), `sync.yaml`, `inbox-mcp.yaml` |
| `scripts/` | `build.sh` (arm64 bundle), `make_secret.py`, `verify.sh`, live checks `verify_idc_jit.py`, `e2e_deployed.py`, `mcp_probe.py`; `proxy_route.py` (customer proxy route `/_/proxy/*` and its fixed egress IPs) |
| `tests/` | python3-saml SP validation, handler flows, MCP SDK client (incl. OAuth), Feishu event crypto |

Verify: `scripts/verify.sh`.
