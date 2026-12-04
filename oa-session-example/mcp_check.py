#!/usr/bin/env python3
"""The MCP side of verify.py: talks to a product of the connector as an MCP client does, with the
official MCP Python SDK (Streamable HTTP), and prints one JSON object.

    mcp_check.py <address> <token> tools     lists the tools and calls each one
    mcp_check.py <address> <token> signin    calls oa_signin (drops the session) and oa_session
    mcp_check.py <address> <token> session   calls oa_session and oa_open

<address> is the product's address as the client knows it, for example behind the customer
proxy route: https://<distribution>/_/proxy/<customer>/_/connector/<product>. The client names
itself like Amazon Quick does. Needs the package mcp (the repository's .venv has it).
"""
import asyncio
import json
import sys

from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.types import Implementation


def text(result):
    return "\n".join(c.text for c in result.content if getattr(c, "type", "") == "text")


async def main(address, token, what):
    out = {}
    http = create_mcp_http_client(headers={"Authorization": "Bearer " + token})
    async with http, streamable_http_client(address + "/mcp", http_client=http, terminate_on_close=False) as st:
        async with ClientSession(st[0], st[1], client_info=Implementation(name="Amazon Quick Suite MCP Client", version="1")) as s:
            init = await s.initialize()
            out["server"] = init.server_info.name
            call = s.call_tool
            if what == "tools":
                tools = (await s.list_tools()).tools
                out["tools"] = {t.name: {"readOnly": bool(t.annotations and t.annotations.read_only_hint)} for t in tools}
                r = await call("oa_session", {})
                out["session"] = {"error": r.is_error, "text": text(r)[:300], "data": r.structured_content}
                r = await call("oa_open", {"url": "/"})
                out["open"] = {"error": r.is_error, "text": text(r)[:600]}
                r = await call("oa_browser", {"steps": [
                    {"action": "goto", "url": "/about"}, {"action": "text", "selector": "pre", "name": "about"},
                    {"action": "goto", "url": "/"}, {"action": "wait", "text": "signed in as"},
                    {"action": "text", "selector": "#status", "name": "status"},
                    {"action": "eval", "name": "age", "script": "return window.report['age of the sign-in (s)']"},
                    {"action": "screenshot", "viewport": True}]})
                out["browser"] = {"error": r.is_error, "text": text(r)[:6000],
                                  "images": sum(1 for c in r.content if getattr(c, "type", "") == "image")}
                r = await call("oa_browser", {"steps": [{"action": "goto", "url": "https://example.com/"}]})
                out["other_site"] = {"error": r.is_error, "text": text(r)[:200]}
                r = await call("oa_session", {})
                out["page"] = {"error": r.is_error, "text": text(r)[:300]}
                r = await call("oa_browser", {"steps": [{"action": "close"}]})
                out["close"] = {"error": r.is_error, "text": text(r)[:200]}
            elif what == "signin":
                r = await call("oa_signin", {})
                out["signin"] = {"error": r.is_error, "text": text(r)[:400], "data": r.structured_content}
                r = await call("oa_session", {})
                out["session"] = {"error": r.is_error, "text": text(r)[:200], "data": r.structured_content}
                r = await call("oa_open", {"url": "/"})
                out["open"] = {"error": r.is_error, "text": text(r)[:200]}
            else:
                r = await call("oa_session", {})
                out["session"] = {"error": r.is_error, "text": text(r)[:300], "data": r.structured_content}
                r = await call("oa_open", {"url": "/"})
                out["open"] = {"error": r.is_error, "text": text(r)[:600]}
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2], sys.argv[3]))
