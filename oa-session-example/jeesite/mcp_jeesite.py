"""Calls the tools of the connector's product as an MCP client does (official MCP Python SDK).
Usage: mcp_jeesite.py <connector address> <token>; prints one JSON line."""
import asyncio, json, sys
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.types import Implementation


def text(r):
    return "\n".join(c.text for c in r.content if getattr(c, "type", "") == "text")


async def main(address, token):
    out = {}
    http = create_mcp_http_client(headers={"Authorization": "Bearer " + token})
    async with http, streamable_http_client(address + "/mcp", http_client=http, terminate_on_close=False) as st:
        if True:
            async with ClientSession(st[0], st[1], client_info=Implementation(name="Amazon Quick Suite MCP Client", version="1.0")) as s:
                await s.initialize()
                async def call(name, args):
                    res = await s.call_tool(name, args)
                    return {"error": res.is_error, "text": text(res)[:4000]}
                out["session"] = await call("oa_session", {})
                out["open"] = await call("oa_open", {"url": "/js/a/index"})
                out["browser"] = await call("oa_browser", {"steps": [
                    {"action": "goto", "url": "/js/a/sys/empUser/list"}, {"action": "wait", "ms": 1500},
                    {"action": "text", "name": "list"}]})
    print(json.dumps(out, ensure_ascii=False))

asyncio.run(main(sys.argv[1].rstrip("/"), sys.argv[2]))
