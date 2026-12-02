"""Lambda handler (Function URL / API Gateway HTTP API payload v2).

Routes
  GET       /saml/metadata   IdP metadata to upload into IAM Identity Center
  GET|POST  /saml/sso        SP-initiated: IAM Identity Center sends the AuthnRequest here
  GET       /login           IdP-initiated: start a sign-in without an AuthnRequest
  GET       /callback        Feishu OAuth redirect URI
"""
import base64
import json
import logging
import os
import urllib.parse
from functools import lru_cache

from . import saml, state
from .feishu import FeishuError, FeishuOAuth
from .provision import Provisioner, UserDisabled, split_name

log = logging.getLogger()
log.setLevel(logging.INFO)
COOKIE = "fsb_nonce"


class Config:
    def __init__(self, env=os.environ, secrets: dict | None = None):
        s = secrets if secrets is not None else _load_secret(env.get("SECRET_ARN", ""))
        # BASE_URL is the public origin (custom domain); empty = use the Function URL of the request.
        self.base_url = env.get("BASE_URL", "").rstrip("/")
        # Path prefix the CDN routes to this function (e.g. "/quick-sso"); stripped before routing.
        self.path_prefix = "/" + env.get("PATH_PREFIX", "").strip("/") if env.get("PATH_PREFIX", "").strip("/") else ""
        # SingleSignOnService bindings published in the metadata. IAM Identity Center requires an
        # HTTP-POST one ("No loginURL with POST binding found in metadata" otherwise).
        self.sso_bindings = [b for b in env.get("SSO_BINDINGS", "redirect,post").split(",") if b]
        self._entity_id = env.get("IDP_ENTITY_ID", "")
        # Comma list: IdC shows one ACS URL for dual-stack and one for IPv4-only endpoints.
        # The one-click stack writes them into the secret (idc_acs_urls, idc_issuer) after it has
        # switched the IdC identity source; the env vars win when set.
        acs = env.get("IDC_ACS_URL") or ",".join(s.get("idc_acs_urls") or [])
        self.idc_acs_urls = [u.strip() for u in acs.split(",") if u.strip()]
        self.idc_acs_url = self.idc_acs_urls[0] if self.idc_acs_urls else ""
        self.idc_issuer = env.get("IDC_ISSUER_URL") or s.get("idc_issuer", "")
        if not self.idc_acs_urls or not self.idc_issuer:
            raise KeyError("IDC_ACS_URL / IDC_ISSUER_URL (or idc_acs_urls / idc_issuer in the secret)")
        self.identity_store_id = env["IDENTITY_STORE_ID"]
        self.identity_store_region = env.get("IDENTITY_STORE_REGION") or env.get("AWS_REGION")
        self.default_groups = [g for g in env.get("DEFAULT_GROUPS", "").split(",") if g]
        self.allowed_tenants = {t for t in env.get("ALLOWED_TENANT_KEYS", "").split(",") if t}
        self.allowed_domains = {d.lower() for d in env.get("ALLOWED_EMAIL_DOMAINS", "").split(",") if d}
        self.email_fields = env.get("EMAIL_FIELDS", "enterprise_email,email").split(",")
        self.app_start_url = env.get("APP_START_URL", "")  # Quick URL to land on after IdP-initiated login
        # Kiro plan for users the bridge creates ("pro", or a raw subscriptionType); empty = off.
        self.kiro_plan = env.get("KIRO_SUBSCRIPTION", "")
        self.kiro_region = env.get("KIRO_REGION") or self.identity_store_region
        self.feishu = FeishuOAuth(
            app_id=env["FEISHU_APP_ID"],
            app_secret=s["feishu_app_secret"],
            redirect_uri="",  # set by bind()
            accounts_base=env.get("FEISHU_ACCOUNTS_BASE", "https://accounts.feishu.cn"),
            open_base=env.get("FEISHU_OPEN_BASE", "https://open.feishu.cn"),
        )
        self.scope = env.get("FEISHU_SCOPE", "")
        # Observed 2026-12-02: codes from /open-apis/authen/v1/authorize are not bound to the
        # code_challenge, and oauth/v3/token then rejects any code_verifier (20049 "PKCE code
        # challenge failed"); exchanging without a verifier succeeds. The browser-bound state
        # (HMAC + nonce cookie) and client_secret still protect the code. Set "true" to send PKCE.
        self.pkce = env.get("FEISHU_PKCE", "true") == "true"
        self.state_key = s["state_key"].encode()
        self.key_pem = s["saml_private_key_pem"].encode()
        self.cert_pem = s["saml_cert_pem"].encode()
        if self.base_url:
            self.bind({})

    def bind(self, event: dict) -> "Config":
        if not self.base_url:
            # Behind CloudFront the Lambda sees its own Function URL host; the edge function passes the
            # distribution domain in X-Forwarded-Host (overwritten at the edge, not viewer-controlled).
            headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
            host = headers.get("x-forwarded-host") or event["requestContext"]["domainName"]
            self.base_url = "https://" + host + self.path_prefix
        self.idp_entity_id = self._entity_id or f"{self.base_url}/saml/metadata"
        self.feishu.redirect_uri = f"{self.base_url}/callback"
        return self


def _load_secret(arn: str) -> dict:
    import boto3

    return json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"])


@lru_cache(maxsize=1)
def _config() -> Config:
    return Config()


@lru_cache(maxsize=1)
def _kiro():
    from .kiro import KiroSubscriber

    c = _config()
    return KiroSubscriber(c.kiro_region, c.kiro_plan) if c.kiro_plan else None


@lru_cache(maxsize=1)
def _provisioner() -> Provisioner:
    c = _config()
    return Provisioner(c.identity_store_id, c.identity_store_region)


def _resp(status: int, body: str, ctype="text/html; charset=utf-8", headers=None, cookies=None):
    h = {"Content-Type": ctype, "Cache-Control": "no-store", "X-Frame-Options": "DENY"}
    h.update(headers or {})
    out = {"statusCode": status, "headers": h, "body": body}
    if cookies:
        out["cookies"] = cookies
    return out


def _params(event) -> dict:
    p = dict(event.get("queryStringParameters") or {})
    if event.get("requestContext", {}).get("http", {}).get("method") == "POST" and event.get("body"):
        body = event["body"]
        if event.get("isBase64Encoded"):
            body = base64.b64decode(body).decode()
        p.update({k: v[0] for k, v in urllib.parse.parse_qs(body).items()})
    return p


def _cookie(event, name) -> str | None:
    for c in event.get("cookies") or []:
        k, _, v = c.partition("=")
        if k.strip() == name:
            return v.strip()
    return None


def _start(cfg: Config, request_id: str | None, relay_state: str | None, acs: str | None = None):
    nonce = state.new_nonce()
    verifier, challenge = state.pkce_pair() if cfg.pkce else (None, None)
    st = state.pack({"rid": request_id, "rs": relay_state, "n": nonce, "v": verifier, "acs": acs}, cfg.state_key)
    cookie = f"{COOKIE}={nonce}; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=600"
    return _resp(302, "", headers={"Location": cfg.feishu.authorize_url(st, challenge, cfg.scope)}, cookies=[cookie])


def _pick_email(cfg: Config, info: dict) -> str | None:
    for field in cfg.email_fields:
        v = (info.get(field) or "").strip()
        if v:
            return v.lower()
    return None


def _callback(cfg: Config, event, p: dict):
    if p.get("error"):
        return _resp(403, f"<p>Feishu sign-in was cancelled ({p['error']}).</p>")
    st = state.unpack(p.get("state", ""), cfg.state_key)
    if _cookie(event, COOKIE) != st["n"]:
        raise ValueError("state does not belong to this browser")
    token = cfg.feishu.exchange_code(p["code"], st.get("v"))
    info = cfg.feishu.user_info(token["access_token"])
    if cfg.allowed_tenants and info.get("tenant_key") not in cfg.allowed_tenants:
        return _resp(403, "<p>This Feishu organisation is not allowed.</p>")
    email = _pick_email(cfg, info)
    if not email:
        return _resp(403, "<p>Your Feishu account has no email; ask the administrator to add one.</p>")
    if cfg.allowed_domains and email.rsplit("@", 1)[-1] not in cfg.allowed_domains:
        return _resp(403, "<p>Email domain not allowed.</p>")

    given, family = split_name(info.get("name", ""), info.get("en_name"))
    prov = _provisioner()
    try:
        uid, created = prov.ensure_user(
            email=email, display_name=info.get("name") or email, given=given, family=family
        )
    except UserDisabled:
        return _resp(403, "<p>Your account is disabled.</p>")
    if created:
        for g in cfg.default_groups:
            prov.ensure_membership(uid, g)
        kiro = _kiro() if cfg.kiro_plan else None
        if kiro:
            try:
                kiro.subscribe_user(uid)
                log.info(json.dumps({"event": "kiro_subscribed", "user_id": uid, "plan": kiro.subscription_type}))
            except Exception as e:  # sign-in must not fail because of Kiro
                log.error(json.dumps({"event": "kiro_subscribe_failed", "user_id": uid, "error": str(e)[:300]}))
    log.info(json.dumps({"event": "signin", "user_id": uid, "created": created, "open_id": info.get("open_id")}))

    acs = st.get("acs") if st.get("acs") in cfg.idc_acs_urls else cfg.idc_acs_url
    xml = saml.build_response(
        idp_entity_id=cfg.idp_entity_id,
        sp_entity_id=cfg.idc_issuer,
        acs_url=acs,
        name_id=email,
        attributes={"email": email, "name": info.get("name", "")},
        in_response_to=st.get("rid"),
        key_pem=cfg.key_pem,
        cert_pem=cfg.cert_pem,
    )
    relay = st.get("rs") if st.get("rid") else (st.get("rs") or cfg.app_start_url or None)
    clear = f"{COOKIE}=; Path=/; Secure; HttpOnly; SameSite=Lax; Max-Age=0"
    return _resp(200, saml.post_form(acs, xml, relay), cookies=[clear])


def handler(event, context=None, cfg: Config | None = None):
    cfg = (cfg or _config()).bind(event)
    path = event.get("rawPath", "/")
    if cfg.path_prefix and path.startswith(cfg.path_prefix):
        path = path[len(cfg.path_prefix):] or "/"
    p = _params(event)
    try:
        if path == "/saml/metadata":
            return _resp(200, saml.metadata(cfg.idp_entity_id, f"{cfg.base_url}/saml/sso", cfg.cert_pem,
                                                  cfg.sso_bindings).decode(),
                         ctype="application/samlmetadata+xml")
        if path == "/saml/sso":
            binding = "post" if event["requestContext"]["http"]["method"] == "POST" else "redirect"
            req = saml.parse_authn_request(p["SAMLRequest"], binding)
            if req["acs_url"] and req["acs_url"] not in cfg.idc_acs_urls:
                return _resp(400, "<p>Unknown service provider.</p>")
            if req["issuer"] and req["issuer"] != cfg.idc_issuer:
                return _resp(400, "<p>Unknown service provider.</p>")
            return _start(cfg, req["id"], p.get("RelayState"), req["acs_url"])
        if path == "/login":
            return _start(cfg, None, p.get("RelayState"))
        if path == "/callback":
            return _callback(cfg, event, p)
        return _resp(404, "<p>Not found</p>")
    except (ValueError, KeyError, FeishuError) as e:
        log.warning("rejected request on %s: %s", path, e)
        return _resp(400, "<p>Sign-in request rejected. Start again from Amazon Quick.</p>")
