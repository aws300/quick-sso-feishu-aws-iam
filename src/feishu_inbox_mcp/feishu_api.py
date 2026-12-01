"""Feishu Open API calls made with the *user's* user_access_token (Quick passes it as Bearer).

Every endpoint here is documented on open.feishu.cn except messages/read_status, which is the call
behind the official remote-MCP tool `get-read-status` and lark-cli `+messages-read-status`
(see docs/solution.md, section "未读消息").
"""
import datetime as dt
import json
import time
import urllib.parse
import urllib.request

OPEN = "https://open.feishu.cn"


class FeishuApiError(Exception):
    def __init__(self, code, msg, http_status=None):
        super().__init__(f"{code}: {msg}")
        self.code, self.msg, self.http_status = code, msg, http_status


class Feishu:
    def __init__(self, user_token: str, base: str = OPEN, timeout: float = 10.0):
        self.token, self.base, self.timeout = user_token, base.rstrip("/"), timeout

    def call(self, method: str, path: str, query: dict | None = None, body: dict | None = None) -> dict:
        url = f"{self.base}{path}"
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json; charset=utf-8"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                out = json.loads(raw)
            except ValueError:
                raise FeishuApiError(e.code, raw[:200].decode(errors="replace"), e.code) from e
            out.setdefault("_http", e.code)
        if out.get("code", 0) != 0:
            raise FeishuApiError(out.get("code"), out.get("msg"), out.get("_http"))
        return out.get("data") or {}

    # --- identity -------------------------------------------------------------------------
    def me(self) -> dict:
        return self.call("GET", "/open-apis/authen/v1/user_info")

    # --- tasks (Task v2; list = "我负责的" only) ------------------------------------------------
    def list_my_tasks(self, completed: bool | None, page_size: int = 50, page_token: str | None = None) -> dict:
        q = {"type": "my_tasks", "page_size": page_size, "page_token": page_token, "user_id_type": "open_id"}
        if completed is not None:
            q["completed"] = "true" if completed else "false"
        return self.call("GET", "/open-apis/task/v2/tasks", q)

    def create_task(self, summary: str, description: str = "", due_ms: int | None = None,
                    assignee_open_id: str | None = None) -> dict:
        task = {"summary": summary}
        if description:
            task["description"] = description
        if due_ms:
            task["due"] = {"timestamp": str(due_ms), "is_all_day": False}
        if assignee_open_id:
            task["members"] = [{"id": assignee_open_id, "type": "user", "role": "assignee"}]
        return self.call("POST", "/open-apis/task/v2/tasks", {"user_id_type": "open_id"}, task)

    def complete_task(self, task_guid: str) -> dict:
        body = {"task": {"completed_at": str(int(time.time() * 1000))}, "update_fields": ["completed_at"]}
        return self.call("PATCH", f"/open-apis/task/v2/tasks/{urllib.parse.quote(task_guid)}",
                         {"user_id_type": "open_id"}, body)

    # --- messages ---------------------------------------------------------------------------
    def search_messages(self, *, start: dt.datetime | None = None, chat_type: str | None = None,
                        is_at_me: bool | None = None, from_ids: list[str] | None = None,
                        page_size: int = 30, page_token: str | None = None) -> dict:
        f = {"from_types": ["user", "bot"]}
        if start:
            f["time_range"] = {"start_time": start.isoformat(timespec="seconds")}
        if from_ids:
            f["from_ids"] = from_ids
        if chat_type:
            f["chat_type"] = chat_type
        if is_at_me:
            f["is_at_me"] = True
        return self.call("POST", "/open-apis/im/v1/messages/search",
                         {"page_size": page_size, "page_token": page_token, "user_id_type": "open_id"},
                         {"query": "", "filter": f})

    def read_status(self, message_ids: list[str]) -> dict:
        return self.call("POST", "/open-apis/im/v1/messages/read_status", None, {"message_ids": message_ids})

    def search_users(self, query: str, page_size: int = 20) -> dict:
        """GET /open-apis/search/v1/user (user token, contact:user:search): name keyword -> users[]."""
        return self.call("GET", "/open-apis/search/v1/user", {"query": query, "page_size": page_size})

    def p2p_chat_ids(self, open_ids: list[str]) -> dict:
        """POST /open-apis/im/v1/chat_p2p/batch_query -> p2p_chats[].chat_id.
        Not documented on open.feishu.cn; it is what lark-cli `im +chat-messages-list --user-id` calls."""
        return self.call("POST", "/open-apis/im/v1/chat_p2p/batch_query", {"chatter_id_type": "open_id"},
                         {"chatter_ids": open_ids})

    def list_chat_messages(self, chat_id: str, start_s: int, end_s: int, page_token: str | None = None,
                           page_size: int = 50) -> dict:
        """GET /open-apis/im/v1/messages (获取会话历史消息), oldest first, seconds-precision window."""
        return self.call("GET", "/open-apis/im/v1/messages", {
            "container_id_type": "chat", "container_id": chat_id, "start_time": str(start_s),
            "end_time": str(end_s), "sort_type": "ByCreateTimeAsc", "page_size": page_size,
            "page_token": page_token, "user_id_type": "open_id"})

    def get_message(self, message_id: str) -> dict:
        return self.call("GET", f"/open-apis/im/v1/messages/{urllib.parse.quote(message_id)}",
                         {"user_id_type": "open_id"})

    def reply_text(self, message_id: str, text: str, in_thread: bool = False) -> dict:
        body = {"msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False),
                "reply_in_thread": in_thread}
        return self.call("POST", f"/open-apis/im/v1/messages/{urllib.parse.quote(message_id)}/reply", None, body)
