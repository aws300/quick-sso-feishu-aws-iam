"""MCP compliance (official MCP Python SDK client over Streamable HTTP) + tool logic against a fake Feishu."""
import asyncio
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from feishu_inbox_mcp import server, tools

ME = "ou_me"
# chat messages in the fake tenant: (id, chat_type, from, at_me, read)
MSGS = [
    ("om_1", "p2p", "ou_boss", False, False),   # unread DM          -> returned
    ("om_2", "p2p", "ou_peer", False, True),    # read DM            -> filtered by read_status
    ("om_3", "p2p", ME, False, False),          # my own message     -> filtered by sender
    ("om_4", "group", "ou_peer", True, False),  # unread @me         -> returned
    ("om_5", "group", "ou_bot", True, False),   # unread @me, will be marked handled
]
CALLS = []
HIST = {}


class FakeFeishu(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, data, code=0, status=200):
        b = json.dumps({"code": code, "msg": "success" if code == 0 else "err", "data": data}).encode()
        self.send_response(status); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(b)

    def _route(self, method):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")
        CALLS.append((method, u.path, q, body))
        if self.headers.get("Authorization") != "Bearer u-test":
            return self._json(None, 99991668, 400)
        if u.path == "/open-apis/authen/v1/user_info":
            return self._json({"open_id": ME, "name": "我"})
        if u.path == "/open-apis/task/v2/tasks" and method == "GET":
            assert q["type"] == "my_tasks"
            items = [{"guid": "t1", "summary": "写周报", "completed_at": "0", "due": {"timestamp": "1796000000000"}}]
            return self._json({"items": items, "has_more": False})
        if u.path == "/open-apis/task/v2/tasks" and method == "POST":
            return self._json({"task": {"guid": "t2", "summary": body["summary"], "completed_at": "0",
                                        "members": body.get("members")}})
        if u.path.startswith("/open-apis/task/v2/tasks/") and method == "PATCH":
            assert body["update_fields"] == ["completed_at"] and int(body["task"]["completed_at"]) > 0
            return self._json({"task": {"guid": u.path.rsplit("/", 1)[1], "completed_at": body["task"]["completed_at"]}})
        if u.path == "/open-apis/search/v1/user":
            people = [{"open_id": "ou_zhang", "name": "张三"}, {"open_id": "ou_li1", "name": "李雷"},
                      {"open_id": "ou_li2", "name": "李娜"}, {"open_id": "ou_wang", "name": "王五"}]
            return self._json({"users": [x for x in people if q["query"] in x["name"]], "has_more": False})
        if u.path == "/open-apis/im/v1/chat_p2p/batch_query":
            assert q["chatter_id_type"] == "open_id"
            return self._json({"p2p_chats": [{"chat_id": f"oc_p2p_{i[3:]}", "chatter_id": i} for i in body["chatter_ids"]]})
        if u.path == "/open-apis/im/v1/messages" and method == "GET":
            assert q["container_id_type"] == "chat" and q["sort_type"] == "ByCreateTimeAsc"
            HIST["query"] = q
            s0 = int(q["start_time"]) * 1000
            items = [{"message_id": "om_h1", "msg_type": "text", "create_time": str(s0 + 3600_000),
                      "sender": {"id": "ou_zhang", "id_type": "open_id", "sender_type": "user"},
                      "body": {"content": json.dumps({"text": "下午三点评审还开吗？"})}},
                     {"message_id": "om_h2", "msg_type": "post", "create_time": str(s0 + 3700_000),
                      "sender": {"id": ME, "id_type": "open_id", "sender_type": "user"},
                      "body": {"content": json.dumps({"title": "", "content": [[{"tag": "text", "text": "开，"},
                                                                                {"tag": "text", "text": "302 会议室"}]]})}},
                     {"message_id": "om_h3", "msg_type": "text", "create_time": str(s0 + 3800_000), "deleted": True,
                      "sender": {"id": "ou_zhang", "id_type": "open_id", "sender_type": "user"},
                      "body": {"content": "This message was recalled"}}]
            return self._json({"items": items, "has_more": False})
        if u.path == "/open-apis/im/v1/messages/search":
            f = body["filter"]
            if f.get("from_ids"):  # p2p chat lookup: only 张三 has searchable messages
                hits = [{"id": "om_z", "meta_data": {"message_id": "om_z", "chat_id": "oc_with_zhang",
                         "is_p2p_chat": True}}] if f["from_ids"] == ["ou_zhang"] else []
                return self._json({"items": hits, "has_more": False})
            assert body["query"] == "" and "start_time" in f["time_range"]
            hits = [m for m in MSGS if m[1] == f.get("chat_type") and (not f.get("is_at_me") or m[3])]
            items = [{"id": m[0], "meta_data": {"message_id": m[0], "chat_id": f"oc_{m[1]}", "from_id": m[2],
                      "is_p2p_chat": m[1] == "p2p", "create_time": f"2026-12-01T10:0{m[0][-1]}:00+08:00"}} for m in hits]
            return self._json({"items": items, "has_more": False})
        if u.path == "/open-apis/im/v1/messages/read_status":
            assert len(body["message_ids"]) <= 50
            st = {m[0]: m[4] for m in MSGS}
            return self._json({"items": [{"message_id": i, "is_read": st[i]} for i in body["message_ids"]],
                               "invalid_message_ids": []})
        if u.path.startswith("/open-apis/im/v1/messages/") and u.path.endswith("/reply"):
            assert body["msg_type"] == "text" and json.loads(body["content"])["text"]
            return self._json({"message_id": "om_reply", "chat_id": "oc_p2p"})
        if u.path.startswith("/open-apis/im/v1/messages/"):
            mid = u.path.rsplit("/", 1)[1]
            return self._json({"items": [{"message_id": mid, "msg_type": "text", "sender": {"sender_type": "user"},
                                          "body": {"content": json.dumps({"text": f"hello from {mid}"})}}]})
        self._json(None, 404, 404)

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")

    def do_PATCH(self):
        self._route("PATCH")


class LambdaUrl(BaseHTTPRequestHandler):
    """Turns an HTTP request into a Lambda Function URL event for server.handler."""
    def log_message(self, *a):
        pass

    def _go(self):
        n = int(self.headers.get("Content-Length") or 0)
        u = urllib.parse.urlparse(self.path)
        ev = {"rawPath": u.path, "queryStringParameters": dict(urllib.parse.parse_qsl(u.query)) or None,
              "headers": dict(self.headers.items()),
              "body": self.rfile.read(n).decode() if n else "", "isBase64Encoded": False,
              "requestContext": {"http": {"method": self.command}}}
        ev["requestContext"]["domainName"] = self.headers.get("Host")
        r = server.handler(ev)
        self.send_response(r["statusCode"])
        for k, v in r["headers"].items():
            self.send_header(k, v)
        b = r["body"].encode()
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    do_GET = do_POST = do_DELETE = _go


def _serve(handler):
    s = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s


@pytest.fixture(scope="module")
def urls():
    fs, mcp = _serve(FakeFeishu), _serve(LambdaUrl)
    mp = pytest.MonkeyPatch()
    mp.setenv("FEISHU_OPEN_BASE", f"http://127.0.0.1:{fs.server_port}")
    server._store = tools.HandledStore(table="")
    yield f"http://127.0.0.1:{mcp.server_port}/mcp"
    mp.undo(); fs.shutdown(); mcp.shutdown()


async def _session(url, token="u-test"):
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    client = create_mcp_http_client(headers={"Authorization": f"Bearer {token}"})
    results = {}
    async with streamable_http_client(url, http_client=client, terminate_on_close=False) as streams:
        read, write = streams[0], streams[1]
        async with ClientSession(read, write) as s:
            init = await s.initialize()
            results["init"] = init
            results["tools"] = (await s.list_tools()).tools
            r = await s.call_tool("feishu_list_unread_messages", {"hours": 24})
            results["unread1"] = json.loads(r.content[0].text)
            r = await s.call_tool("feishu_mark_messages_handled", {"message_ids": ["om_5"], "note": "auto-ack"})
            results["mark"] = json.loads(r.content[0].text)
            r = await s.call_tool("feishu_list_unread_messages", {"hours": 24})
            results["unread2"] = json.loads(r.content[0].text)
            results["tasks"] = json.loads((await s.call_tool("feishu_list_my_tasks", {})).content[0].text)
            results["create"] = json.loads((await s.call_tool("feishu_create_task", {
                "summary": "跟进老板的问题", "due": "2026-12-02T18:00:00"})).content[0].text)
            results["complete"] = json.loads((await s.call_tool("feishu_complete_task", {"task_guid": "t1"})).content[0].text)
            results["reply"] = json.loads((await s.call_tool("feishu_reply_message", {
                "message_id": "om_1", "text": "收到，今天下班前回复您"})).content[0].text)
            results["bad"] = await s.call_tool("feishu_reply_message", {"message_id": "om_1"})
            for key, args in [("hist", {"person": "张三"}), ("hist_ambiguous", {"person": "李"}),
                              ("hist_fallback", {"person": "ou_wang", "date": "2026-11-30"}),
                              ("hist_none", {"person": "赵六"})]:
                results[key] = json.loads((await s.call_tool("feishu_get_chat_history", args)).content[0].text)
                if key == "hist_fallback":
                    results["hist_fallback_query"] = dict(HIST["query"])
    return results


def test_mcp_session_with_official_sdk(urls):
    r = asyncio.run(_session(urls))
    assert r["init"].server_info.name == "feishu-inbox"
    print("negotiated protocol:", r["init"].protocol_version)
    names = {t.name: t for t in r["tools"]}
    assert set(names) == {t["name"] for t in tools.TOOLS}
    assert names["feishu_list_unread_messages"].annotations.read_only_hint is True
    assert names["feishu_reply_message"].annotations.read_only_hint is False
    u1 = r["unread1"]
    assert [m["message_id"] for m in u1["messages"]] == ["om_5", "om_4", "om_1"]  # newest first
    assert u1["scanned"] == 4 and u1["messages"][2]["text"] == "hello from om_1"   # own msg om_3 dropped
    assert r["mark"] == {"marked": 1}
    assert [m["message_id"] for m in r["unread2"]["messages"]] == ["om_4", "om_1"]
    assert r["unread2"]["already_handled_skipped"] == 1
    assert r["tasks"]["tasks"][0]["summary"] == "写周报" and r["tasks"]["tasks"][0]["completed"] is False
    created = [c for c in CALLS if c[0] == "POST" and c[1] == "/open-apis/task/v2/tasks"][-1][3]
    assert created["members"] == [{"id": ME, "type": "user", "role": "assignee"}]
    assert created["due"]["timestamp"] == "1796205600000"  # 2026-12-02 18:00 +08:00
    assert r["complete"]["task"]["completed"] is True
    assert r["reply"]["sent_message_id"] == "om_reply"
    assert r["bad"].is_error
    h = r["hist"]
    assert h["status"] == "ok" and h["chat_id"] == "oc_with_zhang" and h["resolved_by"] == "messages/search"
    assert [m["from"] for m in h["messages"]] == ["张三", "me", "张三"]
    assert h["messages"][0]["text"] == "下午三点评审还开吗？" and h["messages"][1]["text"] == "开，302 会议室"
    assert h["messages"][2]["text"] == "[recalled]" and h["window"][0].endswith("T00:00:00+08:00")
    assert r["hist_ambiguous"]["status"] == "ambiguous" and len(r["hist_ambiguous"]["candidates"]) == 2
    fb = r["hist_fallback"]
    assert fb["resolved_by"] == "chat_p2p/batch_query" and fb["chat_id"] == "oc_p2p_wang"
    import datetime as _dt
    day0 = int(_dt.datetime(2026, 11, 30, tzinfo=_dt.timezone(_dt.timedelta(hours=8))).timestamp())
    assert r["hist_fallback_query"]["start_time"] == str(day0) and r["hist_fallback_query"]["end_time"] == str(day0 + 86400)
    assert r["hist_none"]["status"] == "person_not_found"


def test_feishu_error_is_tool_error_not_crash(urls):
    r = asyncio.run(_session_bad(urls))
    assert r.is_error and "99991668" in r.content[0].text


async def _session_bad(url):
    from mcp import ClientSession
    from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
    client = create_mcp_http_client(headers={"Authorization": "Bearer u-expired"})
    async with streamable_http_client(url, http_client=client, terminate_on_close=False) as streams:
        async with ClientSession(streams[0], streams[1]) as s:
            await s.initialize()
            return await s.call_tool("feishu_list_my_tasks", {})


def test_missing_token_gets_401():
    r = server.handler({"rawPath": "/mcp", "headers": {}, "body": "{}", "requestContext": {"http": {"method": "POST"}}})
    assert r["statusCode"] == 401 and "Bearer" in r["headers"]["WWW-Authenticate"]
