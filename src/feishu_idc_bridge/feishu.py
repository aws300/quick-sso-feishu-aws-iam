"""Feishu (Lark) OAuth 2.0 web-app login: authorize URL, code -> user_access_token, user info.

Endpoints (see docs/solution.md for the official pages):
  authorize  GET  https://accounts.feishu.cn/open-apis/authen/v1/authorize
  token      POST https://accounts.feishu.cn/oauth/v3/token   (v3, RFC 6749; v2 is 历史版本)
  user info  GET  https://open.feishu.cn/open-apis/authen/v1/user_info
For Lark (international) use accounts.larksuite.com / open.larksuite.com.
"""
import json
import urllib.parse
import urllib.request


class FeishuError(Exception):
    pass


class FeishuOAuth:
    def __init__(
        self,
        app_id: str,
        app_secret: str,
        redirect_uri: str,
        accounts_base: str = "https://accounts.feishu.cn",
        open_base: str = "https://open.feishu.cn",
        timeout: float = 8.0,
    ):
        self.app_id = app_id
        self.app_secret = app_secret
        self.redirect_uri = redirect_uri
        self.accounts_base = accounts_base.rstrip("/")
        self.open_base = open_base.rstrip("/")
        self.timeout = timeout

    def authorize_url(self, state: str, code_challenge: str | None, scope: str = "") -> str:
        q = {
            "client_id": self.app_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "state": state,
        }
        if code_challenge:
            q.update(code_challenge=code_challenge, code_challenge_method="S256")
        if scope:
            q["scope"] = scope
        return f"{self.accounts_base}/open-apis/authen/v1/authorize?{urllib.parse.urlencode(q)}"

    def _call(self, req: urllib.request.Request) -> dict:
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = json.loads(e.read() or b"{}")
        if body.get("code", 0) != 0:
            raise FeishuError(f"{body.get('code')}: {body.get('msg') or body.get('error_description')}")
        return body

    def exchange_code(self, code: str, code_verifier: str | None) -> dict:
        payload = {
            "grant_type": "authorization_code",
            "client_id": self.app_id,
            "client_secret": self.app_secret,
            "code": code,
            "redirect_uri": self.redirect_uri,
        }
        if code_verifier:
            payload["code_verifier"] = code_verifier
        req = urllib.request.Request(
            f"{self.accounts_base}/oauth/v3/token",
            data=urllib.parse.urlencode(payload).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        return self._call(req)  # {code:0, access_token, expires_in, refresh_token?, scope, token_type}

    def user_info(self, user_access_token: str) -> dict:
        req = urllib.request.Request(
            f"{self.open_base}/open-apis/authen/v1/user_info",
            headers={"Authorization": f"Bearer {user_access_token}"},
        )
        return self._call(req)["data"]  # name, en_name, open_id, union_id, user_id, email, enterprise_email, tenant_key, ...
