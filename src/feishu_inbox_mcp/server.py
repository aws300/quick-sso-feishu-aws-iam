"""Stateless MCP server (Streamable HTTP transport, JSON responses) as an AWS Lambda handler.

Amazon Quick's MCP connector ("User authentication") runs the Feishu OAuth flow and sends the
user's Feishu user_access_token as `Authorization: Bearer ...` on every request.
"""
import base64
import json
import logging
import os

from . import oauth
from .feishu_api import Feishu, FeishuApiError
from .tools import TOOLS, HandledStore, call_tool

log = logging.getLogger()
log.setLevel(logging.INFO)
SUPPORTED = ["2025-06-18", "2025-03-26", "2024-11-05"]
SERVER_INFO = {"name": "feishu-inbox", "title": "Feishu inbox (tasks and unread messages)", "version": "0.1.0"}
_store = None


def _http(status, body=None, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    return {"statusCode": status, "headers": h, "body": "" if body is None else json.dumps(body, ensure_ascii=False)}


def _result(rid, result):
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _dispatch(msg: dict, token: str, feishu_base: str):
    global _store
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if rid is None:  # notification (e.g. notifications/initialized): no response
        return None
    if method == "initialize":
        v = params.get("protocolVersion")
        return _result(rid, {"protocolVersion": v if v in SUPPORTED else SUPPORTED[0],
                             "capabilities": {"tools": {"listChanged": False}}, "serverInfo": SERVER_INFO,
                             "instructions": "Feishu tools act as the signed-in user. Times are Asia/Shanghai."})
    if method == "ping":
        return _result(rid, {})
    if method == "tools/list":
        return _result(rid, {"tools": TOOLS})
    if method == "tools/call":
        _store = _store or HandledStore()
        name, args = params.get("name"), params.get("arguments") or {}
        if name not in {t["name"] for t in TOOLS}:
            return _error(rid, -32602, f"unknown tool {name}")
        try:
            out = call_tool(name, args, Feishu(token, feishu_base), _store)
            return _result(rid, {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                                 "structuredContent": out, "isError": False})
        except FeishuApiError as e:
            hint = " (missing Feishu permission: ask the admin to enable the scope and re-authorize)" \
                if e.code in (99991672, 99991679) else ""
            return _result(rid, {"content": [{"type": "text", "text": f"Feishu API error {e.code}: {e.msg}{hint}"}],
                                 "isError": True})
        except (KeyError, ValueError, TypeError) as e:
            return _result(rid, {"content": [{"type": "text", "text": f"bad arguments: {e}"}], "isError": True})
    return _error(rid, -32601, f"method not found: {method}")


def handler(event, context=None):
    http = event.get("requestContext", {}).get("http", {})
    method, path = http.get("method", "GET"), event.get("rawPath", "/")
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    base = os.environ.get("PUBLIC_BASE_URL") or "https://" + event.get("requestContext", {}).get(
        "domainName", headers.get("host", "localhost"))
    raw = event.get("body") or ""
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode()
    if path.startswith("/.well-known/oauth-protected-resource"):
        return _http(200, oauth.protected_resource(base))
    if path == "/.well-known/oauth-authorization-server":
        return _http(200, oauth.authorization_server(base))
    if path == "/oauth/authorize" and method == "GET":
        return {"statusCode": 302, "headers": {"Location": oauth.authorize_redirect(
            event.get("queryStringParameters") or {}), "Cache-Control": "no-store"}, "body": ""}
    if path == "/oauth/token" and method == "POST":
        status, out = oauth.token(headers, raw)
        return _http(status, out, {"Cache-Control": "no-store"})
    if path not in ("/mcp", "/"):
        return _http(404, {"error": "not found"})
    if method == "GET":  # no server-initiated SSE stream in this stateless server
        return _http(405, {"error": "use POST"}, {"Allow": "POST"})
    if method == "DELETE":
        return _http(405, {"error": "stateless server"}, {"Allow": "POST"})
    auth = headers.get("authorization", "")
    if not auth.lower().startswith("bearer ") or len(auth) < 12:
        return _http(401, {"error": "missing bearer token"}, {"WWW-Authenticate":
                     f'Bearer realm="feishu-inbox", resource_metadata="{base}/.well-known/oauth-protected-resource"'})
    token = auth.split(" ", 1)[1].strip()
    try:
        msg = json.loads(raw)
    except ValueError:
        return _http(400, _error(None, -32700, "parse error"))
    api_base = os.environ.get("FEISHU_OPEN_BASE", "https://open.feishu.cn")
    if isinstance(msg, list):  # JSON-RPC batch (protocol 2025-03-26)
        out = [r for r in (_dispatch(m, token, api_base) for m in msg) if r]
        return _http(200, out) if out else _http(202)
    out = _dispatch(msg, token, api_base)
    return _http(200, out) if out else _http(202)
