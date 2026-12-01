"""Official MCP SDK OAuth client: RFC 9728 + RFC 8414 discovery -> our /oauth front -> (fake) Feishu v3 token,
PKCE S256 end to end, then authenticated MCP tool calls."""
import asyncio
import base64
import hashlib
import json
import urllib.parse
import urllib.request

import pytest
from test_mcp import FakeFeishu, LambdaUrl, _serve

from feishu_inbox_mcp import oauth, server, tools

CODES, TOKEN_REQS = {}, []


class FeishuWithOAuth(FakeFeishu):
    def do_POST(self):
        if self.path == "/oauth/v3/token":
            assert self.headers["Content-Type"] == "application/x-www-form-urlencoded"
            assert "Authorization" not in self.headers  # secret goes in the body only (20070 otherwise)
            f = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
            TOKEN_REQS.append(f)
            ch = CODES.get(f.get("code"))
            ver = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            ok = f.get("client_id") == "cli_test" and f.get("client_secret") == "s3cret" and ch == ver
            body = ({"code": 0, "access_token": "u-test", "token_type": "Bearer", "expires_in": 7200,
                     "refresh_token": "r-1", "scope": oauth.DEFAULT_SCOPES} if ok else
                    {"code": 20049, "error": "invalid_grant", "error_description": "PKCE code challenge failed."})
            b = json.dumps(body).encode()
            self.send_response(200 if ok else 400); self.send_header("Content-Type", "application/json")
            self.end_headers(); self.wfile.write(b)
            return
        super().do_POST()


@pytest.fixture(scope="module")
def env():
    fs, mcp = _serve(FeishuWithOAuth), _serve(LambdaUrl)
    mp = pytest.MonkeyPatch()
    fake = f"http://127.0.0.1:{fs.server_port}"
    mp.setenv("FEISHU_OPEN_BASE", fake)
    mp.setattr(oauth, "ACCOUNTS", fake)
    base = f"http://127.0.0.1:{mcp.server_port}"
    mp.setenv("PUBLIC_BASE_URL", base)
    server._store = tools.HandledStore(table="")
    yield base
    mp.undo(); fs.shutdown(); mcp.shutdown()


def test_metadata_documents(env):
    prm = json.load(urllib.request.urlopen(f"{env}/.well-known/oauth-protected-resource"))
    assert prm["resource"] == f"{env}/mcp" and prm["authorization_servers"] == [env]
    asm = json.load(urllib.request.urlopen(f"{env}/.well-known/oauth-authorization-server"))
    assert asm["token_endpoint"] == f"{env}/oauth/token" and "S256" in asm["code_challenge_methods_supported"]


@pytest.mark.parametrize("auth_method", ["client_secret_post", "client_secret_basic"])
def test_sdk_oauth_flow_then_tools(env, auth_method):
    from mcp import ClientSession
    from mcp.client.auth import OAuthClientProvider
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    from mcp.shared.auth import OAuthClientInformationFull, OAuthClientMetadata

    redirect = "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"
    seen = {}

    class Mem:
        tokens = None
        info = OAuthClientInformationFull(client_id="cli_test", client_secret="s3cret", redirect_uris=[redirect],
                                          token_endpoint_auth_method=auth_method)
        async def get_tokens(self): return self.tokens
        async def set_tokens(self, t): self.tokens = t
        async def get_client_info(self): return self.info
        async def set_client_info(self, i): self.info = i

    async def on_redirect(url):  # the browser: our /oauth/authorize -> 302 -> Feishu authorize page
        class NoFollow(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k): return None
        try:
            urllib.request.build_opener(NoFollow).open(url)
        except urllib.error.HTTPError as e:
            loc = e.headers["Location"]
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(loc).query))
        seen.update(q, path=urllib.parse.urlparse(loc).path)
        CODES["code-1"] = q["code_challenge"]  # Feishu binds the code to the PKCE challenge

    async def on_callback():
        from mcp.shared.auth import AuthorizationCodeResult
        return AuthorizationCodeResult(code="code-1", state=seen["state"])

    async def run():
        prov = OAuthClientProvider(f"{env}/mcp", OAuthClientMetadata(redirect_uris=[redirect], client_name="quick"),
                                   Mem(), on_redirect, on_callback)
        client = create_mcp_http_client(auth=prov)
        async with streamable_http_client(f"{env}/mcp", http_client=client, terminate_on_close=False) as st:
            async with ClientSession(st[0], st[1]) as s:
                await s.initialize()
                return await s.call_tool("feishu_list_my_tasks", {})

    r = asyncio.run(run())
    assert not r.is_error and json.loads(r.content[0].text)["tasks"][0]["summary"] == "写周报"
    assert seen["path"] == "/open-apis/authen/v1/authorize" and seen["client_id"] == "cli_test"
    assert seen["code_challenge_method"] == "S256" and "resource" not in seen
    assert set(oauth.DEFAULT_SCOPES.split()) == set(seen["scope"].split())
    assert TOKEN_REQS[-1]["grant_type"] == "authorization_code" and TOKEN_REQS[-1]["client_secret"] == "s3cret"
