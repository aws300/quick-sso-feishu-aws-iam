"""Thin, stateless OAuth 2.0 front for Feishu, so Amazon Quick's MCP connector can use standard discovery.

Why: Feishu's self-built-app OAuth publishes no RFC 8414 metadata, and Quick takes scopes from the
MCP server's RFC 9728 metadata and sends RFC 8707 `resource`. This front
  * publishes /.well-known/oauth-protected-resource and /.well-known/oauth-authorization-server,
  * /oauth/authorize -> 302 to Feishu authorize with the Feishu scopes this server needs (PKCE passed through),
  * /oauth/token     -> forwards to https://accounts.feishu.cn/oauth/v3/token as client_secret_post.
No token is stored here; Quick keeps the Feishu tokens and sends the access token as Bearer.
"""
import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request

ACCOUNTS = os.environ.get("FEISHU_ACCOUNTS_BASE", "https://accounts.feishu.cn")
# Feishu scopes needed by the tools (offline_access -> refresh_token).
DEFAULT_SCOPES = ("offline_access task:task:read task:task:write im:message im:message:readonly "
                  "im:message.p2p_msg:get_as_user im:message.group_msg:get_as_user im:message.send_as_user "
                  "search:message contact:user:search")


def _scopes() -> str:
    return os.environ.get("FEISHU_SCOPES", DEFAULT_SCOPES)


def protected_resource(base: str) -> dict:
    return {"resource": f"{base}/mcp", "authorization_servers": [base], "scopes_supported": _scopes().split(),
            "bearer_methods_supported": ["header"], "resource_name": "Feishu inbox"}


def authorization_server(base: str) -> dict:
    return {"issuer": base, "authorization_endpoint": f"{base}/oauth/authorize",
            "token_endpoint": f"{base}/oauth/token", "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"], "scopes_supported": _scopes().split(),
            "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"]}


def authorize_redirect(query: dict) -> str:
    keep = {k: query[k] for k in ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method")
            if query.get(k)}
    keep["response_type"] = "code"
    keep["scope"] = _scopes()  # whatever the client asked for, Feishu gets the scopes the tools need
    return f"{ACCOUNTS}/open-apis/authen/v1/authorize?{urllib.parse.urlencode(keep)}"


def token(headers: dict, body: str) -> tuple[int, dict]:
    ctype = headers.get("content-type", "")
    form = json.loads(body) if "json" in ctype else dict(urllib.parse.parse_qsl(body))
    auth = headers.get("authorization", "")
    if auth.lower().startswith("basic "):  # Feishu rejects Basic + body secret together (20070)
        cid, _, secret = base64.b64decode(auth.split(" ", 1)[1]).decode().partition(":")
        form["client_id"], form["client_secret"] = urllib.parse.unquote(cid), urllib.parse.unquote(secret)
    allowed = ("grant_type", "code", "redirect_uri", "code_verifier", "refresh_token", "client_id", "client_secret")
    fwd = {k: form[k] for k in allowed if form.get(k)}
    req = urllib.request.Request(f"{ACCOUNTS}/oauth/v3/token", data=urllib.parse.urlencode(fwd).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except ValueError:
            return 502, {"error": "server_error", "error_description": "bad response from Feishu"}
