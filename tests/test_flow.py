"""End-to-end through the Lambda handler: IdC AuthnRequest -> Feishu OAuth (local fake) -> JIT -> SAML POST."""
import base64
import json
import re
import threading
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import ACS, BASE, SP_ISSUER, sp_request_data, sp_settings
from onelogin.saml2.response import OneLogin_Saml2_Response
from onelogin.saml2.settings import OneLogin_Saml2_Settings

from feishu_idc_bridge import app
from feishu_idc_bridge.provision import Provisioner

USER = {"name": "张三", "en_name": "", "open_id": "ou_x", "union_id": "on_x", "user_id": "u1",
        "email": "zhangsan@personal.example.org", "enterprise_email": "zhang.san@example.com", "tenant_key": "t_ok"}
SEEN = {}


class FakeFeishu(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, status=200):
        b = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):
        assert self.path == "/oauth/v3/token", self.path
        assert self.headers["Content-Type"] == "application/x-www-form-urlencoded"
        body = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        SEEN["token_req"] = body
        if body.get("code") != "good-code":
            return self._json({"code": 20003, "error": "invalid_grant", "error_description": "bad code"}, 400)
        self._json({"code": 0, "access_token": "u-token", "expires_in": 7200, "token_type": "Bearer", "scope": ""})

    def do_GET(self):
        assert self.path == "/open-apis/authen/v1/user_info", self.path
        SEEN["auth_header"] = self.headers.get("Authorization")
        self._json({"code": 0, "msg": "success", "data": SEEN.get("user", USER)})


class FakeIdentityStore:
    def __init__(self):
        self.users, self.groups, self.members = {}, {"quick-readers": "g-readers"}, set()
        from botocore.exceptions import ClientError
        self.ClientError = ClientError

    def _nf(self):
        raise self.ClientError({"Error": {"Code": "ResourceNotFoundException", "Message": "nf"}}, "op")

    def get_user_id(self, IdentityStoreId, AlternateIdentifier):
        v = AlternateIdentifier["UniqueAttribute"]["AttributeValue"]
        for uid, u in self.users.items():
            if u["UserName"] == v:
                return {"UserId": uid}
        self._nf()

    def describe_user(self, IdentityStoreId, UserId):
        return self.users[UserId]

    def create_user(self, IdentityStoreId, **kw):
        uid = f"uid-{len(self.users) + 1}"
        self.users[uid] = dict(kw, UserStatus="ENABLED")
        return {"UserId": uid}

    def get_group_id(self, IdentityStoreId, AlternateIdentifier):
        return {"GroupId": self.groups[AlternateIdentifier["UniqueAttribute"]["AttributeValue"]]}

    def is_member_in_groups(self, IdentityStoreId, MemberId, GroupIds):
        return {"Results": [{"GroupId": g, "MembershipExists": (MemberId["UserId"], g) in self.members} for g in GroupIds]}

    def create_group_membership(self, IdentityStoreId, GroupId, MemberId):
        self.members.add((MemberId["UserId"], GroupId))
        return {"MembershipId": "m"}


@pytest.fixture()
def env(keypair, monkeypatch):
    srv = HTTPServer(("127.0.0.1", 0), FakeFeishu)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"
    cfg = app.Config(env={
        "BASE_URL": BASE, "IDC_ACS_URL": ACS, "IDC_ISSUER_URL": SP_ISSUER,
        "IDENTITY_STORE_ID": "d-906671638d", "IDENTITY_STORE_REGION": "us-east-1",
        "DEFAULT_GROUPS": "quick-readers", "ALLOWED_TENANT_KEYS": "t_ok",
        "FEISHU_APP_ID": "cli_test", "FEISHU_ACCOUNTS_BASE": base, "FEISHU_OPEN_BASE": base,
    }, secrets={"feishu_app_secret": "s3cret", "state_key": "k" * 32,
                "saml_private_key_pem": keypair[0].decode(), "saml_cert_pem": keypair[1].decode()})
    store = FakeIdentityStore()
    monkeypatch.setattr(app, "_provisioner", lambda: Provisioner("d-906671638d", client=store))
    SEEN.clear()
    yield cfg, store, keypair
    srv.shutdown()


def _authn_request(req_id="_idc-req-1", acs=ACS, issuer=SP_ISSUER):
    xml = (f'<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
           f'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="{req_id}" Version="2.0" '
           f'IssueInstant="2026-12-01T00:00:00Z" AssertionConsumerServiceURL="{acs}">'
           f'<saml:Issuer>{issuer}</saml:Issuer></samlp:AuthnRequest>').encode()
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    return base64.b64encode(c.compress(xml) + c.flush()).decode()


def _event(path, method="GET", qs=None, cookies=None):
    return {"rawPath": path, "queryStringParameters": qs or {}, "cookies": cookies or [],
            "requestContext": {"http": {"method": method}}}


def _sign_in(cfg, code="good-code", tamper_cookie=False):
    r = app.handler(_event("/saml/sso", qs={"SAMLRequest": _authn_request(), "RelayState": "rs-1"}), cfg=cfg)
    assert r["statusCode"] == 302
    loc = urllib.parse.urlparse(r["headers"]["Location"])
    q = dict(urllib.parse.parse_qsl(loc.query))
    assert loc.path == "/open-apis/authen/v1/authorize"
    assert q["client_id"] == "cli_test" and q["response_type"] == "code"
    assert q["redirect_uri"] == f"{BASE}/callback" and q["code_challenge_method"] == "S256"
    cookie = r["cookies"][0].split(";")[0]
    if tamper_cookie:
        cookie = "fsb_nonce=someone-else"
    return app.handler(_event("/callback", qs={"code": code, "state": q["state"]}, cookies=[cookie]), cfg=cfg)


def _saml_from_form(html):
    b64 = re.search(r'name="SAMLResponse" value="([^"]+)"', html).group(1)
    relay = re.search(r'name="RelayState" value="([^"]*)"', html)
    action = re.search(r'action="([^"]+)"', html).group(1)
    return b64, relay and relay.group(1), action


def test_sp_initiated_first_login_creates_user_and_posts_valid_assertion(env):
    cfg, store, keypair = env
    r = _sign_in(cfg)
    assert r["statusCode"] == 200, r["body"]
    b64, relay, action = _saml_from_form(r["body"])
    assert action == ACS and relay == "rs-1"
    settings = OneLogin_Saml2_Settings(sp_settings(keypair[1], cfg.idp_entity_id), sp_validation_only=True)
    resp = OneLogin_Saml2_Response(settings, b64)
    assert resp.is_valid(sp_request_data(), request_id="_idc-req-1", raise_exceptions=True)
    assert resp.get_nameid() == "zhang.san@example.com"  # enterprise_email wins over personal email
    # JIT: user created with the email as UserName and put in the default group exactly once
    (uid, user), = store.users.items()
    assert user["UserName"] == "zhang.san@example.com" and user["Name"]["FamilyName"] == "张"
    assert store.members == {(uid, "g-readers")}
    # PKCE verifier and secret went to the token endpoint; user token used for user_info
    assert SEEN["token_req"]["code_verifier"] and SEEN["token_req"]["client_secret"] == "s3cret"
    assert SEEN["auth_header"] == "Bearer u-token"
    # second login: no new user
    assert _sign_in(cfg)["statusCode"] == 200 and len(store.users) == 1


def test_state_bound_to_browser(env):
    assert _sign_in(env[0], tamper_cookie=True)["statusCode"] == 400


def test_bad_code_rejected(env):
    assert _sign_in(env[0], code="stolen")["statusCode"] == 400


def test_foreign_tenant_rejected(env):
    SEEN["user"] = dict(USER, tenant_key="t_other")
    r = _sign_in(env[0])
    assert r["statusCode"] == 403 and not env[1].users


def test_unknown_acs_rejected(env):
    r = app.handler(_event("/saml/sso", qs={"SAMLRequest": _authn_request(acs="https://evil.example/acs")}), cfg=env[0])
    assert r["statusCode"] == 400


def test_metadata_route(env):
    r = app.handler(_event("/saml/metadata"), cfg=env[0])
    assert r["statusCode"] == 200 and "IDPSSODescriptor" in r["body"]
