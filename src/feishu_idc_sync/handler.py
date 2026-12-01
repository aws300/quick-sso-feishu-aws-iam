"""Feishu contact -> IAM Identity Center user sync (the "auto registration" half of option A).

Two entry points in one Lambda:
  * Function URL  - Feishu event subscription webhook (contact.user.created_v3 / updated_v3 / deleted_v3)
  * EventBridge   - scheduled reconciliation over SYNC_DEPARTMENT_IDS (direct members of each department)

Users are created with UserName = email (the SAML NameID the Feishu SSO app must send) and added to
DEFAULT_GROUPS, which Amazon Quick maps to a role. Resigned / frozen users lose those memberships,
which removes their Quick access (Quick lists them as inactive).
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import urllib.parse
import urllib.request

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from feishu_idc_bridge.provision import Provisioner, split_name

log = logging.getLogger()
log.setLevel(logging.INFO)
OPEN = os.environ.get("FEISHU_OPEN_BASE", "https://open.feishu.cn")


def decrypt(encrypt_key: str, encrypted_b64: str) -> dict:
    """AES-256-CBC, key = SHA256(Encrypt Key), payload = base64(iv + ciphertext), PKCS7 padding."""
    raw = base64.b64decode(encrypted_b64)
    key = hashlib.sha256(encrypt_key.encode()).digest()
    dec = Cipher(algorithms.AES(key), modes.CBC(raw[:16])).decryptor()
    padded = dec.update(raw[16:]) + dec.finalize()
    unpad = padding.PKCS7(128).unpadder()
    return json.loads(unpad.update(padded) + unpad.finalize())


def signature_ok(headers: dict, body: str, encrypt_key: str) -> bool:
    ts, nonce, sig = (headers.get(h) for h in
                      ("x-lark-request-timestamp", "x-lark-request-nonce", "x-lark-signature"))
    if not (ts and nonce and sig):
        return False
    calc = hashlib.sha256((ts + nonce + encrypt_key).encode() + body.encode()).hexdigest()
    return hmac.compare_digest(calc, sig)


class Settings:
    def __init__(self, env=os.environ, secrets: dict | None = None):
        s = secrets if secrets is not None else _secret(env.get("SECRET_ARN", ""))
        self.app_id = env.get("FEISHU_APP_ID", "")
        self.app_secret = s.get("feishu_app_secret", "")
        self.encrypt_key = s.get("feishu_encrypt_key", "")
        self.verification_token = s.get("feishu_verification_token", "")
        self.groups = [g for g in env.get("DEFAULT_GROUPS", "").split(",") if g]
        self.departments = [d for d in env.get("SYNC_DEPARTMENT_IDS", "").split(",") if d]
        self.email_fields = env.get("EMAIL_FIELDS", "enterprise_email,email").split(",")
        self.delete_on_remove = env.get("DELETE_ON_REMOVE", "false") == "true"
        self.store = env["IDENTITY_STORE_ID"]
        self.region = env.get("IDENTITY_STORE_REGION") or env.get("AWS_REGION")


def _secret(arn: str) -> dict:
    if not arn:
        return {}
    import boto3

    return json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=arn)["SecretString"])


def _email(cfg: Settings, user: dict) -> str | None:
    for f in cfg.email_fields:
        if (user.get(f) or "").strip():
            return user[f].strip().lower()
    return None


def _in_scope(cfg: Settings, user: dict) -> bool:
    if not cfg.departments:
        return True
    return bool(set(user.get("department_ids") or []) & set(cfg.departments))


def upsert(cfg: Settings, prov: Provisioner, user: dict) -> str:
    email = _email(cfg, user)
    if not email:
        return "skipped:no-email"
    st = user.get("status") or {}
    if st.get("is_resigned") or st.get("is_frozen") or st.get("is_exited"):
        return offboard(cfg, prov, email)
    if not _in_scope(cfg, user):
        return "skipped:out-of-scope"
    given, family = split_name(user.get("name", ""), user.get("en_name"))
    uid, created = prov.ensure_user(email=email, display_name=user.get("name") or email, given=given, family=family)
    added = [g for g in cfg.groups if prov.ensure_membership(uid, g)]
    return f"{'created' if created else 'exists'}:{uid}:groups+{len(added)}"


def offboard(cfg: Settings, prov: Provisioner, email: str) -> str:
    uid = prov.find_user(email)
    if not uid:
        return "offboard:not-found"
    ids = prov.ids
    removed = 0
    for m in ids.list_group_memberships_for_member(IdentityStoreId=prov.store, MemberId={"UserId": uid})["GroupMemberships"]:
        ids.delete_group_membership(IdentityStoreId=prov.store, MembershipId=m["MembershipId"])
        removed += 1
    if cfg.delete_on_remove:
        ids.delete_user(IdentityStoreId=prov.store, UserId=uid)
        return f"offboard:deleted:{uid}:groups-{removed}"
    return f"offboard:{uid}:groups-{removed}"


def handle_event(cfg: Settings, prov: Provisioner, payload: dict) -> dict:
    if payload.get("type") == "url_verification":  # address check when saving the request URL
        if cfg.verification_token and payload.get("token") != cfg.verification_token:
            raise PermissionError("verification token mismatch")
        return {"challenge": payload["challenge"]}
    header, event = payload.get("header") or {}, payload.get("event") or {}
    if cfg.verification_token and header.get("token") != cfg.verification_token:
        raise PermissionError("verification token mismatch")
    et, user = header.get("event_type"), event.get("object") or {}
    if et in ("contact.user.created_v3", "contact.user.updated_v3"):
        result = upsert(cfg, prov, user)
    elif et == "contact.user.deleted_v3":
        email = _email(cfg, user)
        result = offboard(cfg, prov, email) if email else "skipped:no-email"
    else:
        result = f"ignored:{et}"
    log.info(json.dumps({"event_id": header.get("event_id"), "type": et, "result": result}))
    return {"result": result}


def _feishu(method: str, path: str, token: str | None = None, query=None, body=None) -> dict:
    url = OPEN + path + ("?" + urllib.parse.urlencode(query) if query else "")
    h = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method=method, headers=h, data=json.dumps(body).encode() if body else None)
    with urllib.request.urlopen(req, timeout=10) as r:
        out = json.loads(r.read())
    if out.get("code", 0) != 0:
        raise RuntimeError(f"feishu {path}: {out.get('code')} {out.get('msg')}")
    return out


def reconcile(cfg: Settings, prov: Provisioner) -> dict:
    tat = _feishu("POST", "/open-apis/auth/v3/tenant_access_token/internal",
                  body={"app_id": cfg.app_id, "app_secret": cfg.app_secret})["tenant_access_token"]
    counts: dict[str, int] = {}
    for dep in cfg.departments or ["0"]:
        token = None
        while True:
            q = {"department_id": dep, "department_id_type": "open_department_id", "page_size": 50,
                 "user_id_type": "open_id"}
            if token:
                q["page_token"] = token
            data = _feishu("GET", "/open-apis/contact/v3/users/find_by_department", tat, q)["data"]
            for u in data.get("items") or []:
                u.setdefault("department_ids", [dep])
                r = upsert(cfg, prov, u).split(":")[0]
                counts[r] = counts.get(r, 0) + 1
            if not data.get("has_more"):
                break
            token = data.get("page_token")
    log.info(json.dumps({"reconcile": counts}))
    return counts


_cfg = _prov = None


def handler(event, context=None, cfg: Settings | None = None, prov: Provisioner | None = None):
    global _cfg, _prov
    cfg = cfg or _cfg or Settings()
    prov = prov or _prov or Provisioner(cfg.store, cfg.region)
    _cfg, _prov = cfg, prov
    if event.get("source") == "aws.events" or event.get("action") == "reconcile":
        return reconcile(cfg, prov)
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    body = event.get("body") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode()
    try:
        payload = json.loads(body)
        if cfg.encrypt_key:
            if "x-lark-signature" in headers and not signature_ok(headers, body, cfg.encrypt_key):
                raise PermissionError("bad signature")
            if "encrypt" in payload:
                payload = decrypt(cfg.encrypt_key, payload["encrypt"])
        out = handle_event(cfg, prov, payload)
        return {"statusCode": 200, "headers": {"Content-Type": "application/json"}, "body": json.dumps(out)}
    except PermissionError as e:
        log.warning("rejected: %s", e)
        return {"statusCode": 403, "body": "{}"}
