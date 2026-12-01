"""Drive a deployed MCP endpoint with the official MCP SDK client. Usage: mcp_probe.py <url> <bearer>"""
import asyncio, sys
from mcp import ClientSession
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

async def main(url, token):
    c = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    async with streamable_http_client(url, http_client=c, terminate_on_close=False) as st:
        async with ClientSession(st[0], st[1]) as s:
            i = await s.initialize()
            print("initialize ->", i.server_info.name, i.protocol_version)
            print("tools/list ->", [t.name for t in (await s.list_tools()).tools])
            for name, args in [("feishu_list_my_tasks", {}), ("feishu_list_unread_messages", {"hours": 2})]:
                r = await s.call_tool(name, args)
                print(f"tools/call {name} -> is_error={r.is_error}: {r.content[0].text}")

asyncio.run(main(sys.argv[1], sys.argv[2]))
