"""MCP tools exposed to Amazon Quick. Read tools carry readOnlyHint so Quick runs them without asking."""
import datetime as dt
import json
import os
import time

from .feishu_api import Feishu, FeishuApiError

CST = dt.timezone(dt.timedelta(hours=8))
MAX_CANDIDATES = 300  # per call; message search is limited to 100 requests/minute per app


class HandledStore:
    """Message ids a flow already processed, so the next scheduled run skips them (DynamoDB, TTL 14 days)."""

    def __init__(self, table: str | None = None, client=None):
        self.table = table or os.environ.get("HANDLED_TABLE", "")
        self._mem: set[tuple[str, str]] = set()
        self._ddb = client
        if self.table and client is None:
            import boto3

            self._ddb = boto3.client("dynamodb")

    def mark(self, user: str, ids: list[str], note: str = "") -> int:
        exp = str(int(time.time()) + 14 * 86400)
        for mid in ids:
            if self._ddb:
                self._ddb.put_item(TableName=self.table, Item={
                    "pk": {"S": f"{user}#{mid}"}, "note": {"S": note[:200]}, "expires_at": {"N": exp}})
            else:
                self._mem.add((user, mid))
        return len(ids)

    def handled(self, user: str, ids: list[str]) -> set[str]:
        if not ids:
            return set()
        if not self._ddb:
            return {m for m in ids if (user, m) in self._mem}
        out = set()
        for i in range(0, len(ids), 100):
            keys = [{"pk": {"S": f"{user}#{m}"}} for m in ids[i:i + 100]]
            r = self._ddb.batch_get_item(RequestItems={self.table: {"Keys": keys, "ProjectionExpression": "pk"}})
            out |= {it["pk"]["S"].split("#", 1)[1] for it in r["Responses"].get(self.table, [])}
        return out


def _text_of(msg: dict) -> str:
    body = (msg.get("body") or {}).get("content") or ""
    try:
        c = json.loads(body)
    except ValueError:
        return body[:500]
    if msg.get("msg_type") == "text":
        return c.get("text", "")[:2000]
    if msg.get("msg_type") == "post" and isinstance(c, dict):  # rich text, possibly keyed by language
        if "content" not in c and c:
            c = next(iter(c.values()))
        parts = [c.get("title", "")]
        for line in c.get("content") or []:
            parts.append("".join(e.get("text", "") for e in line if isinstance(e, dict)))
        return "\n".join(p for p in parts if p)[:2000]
    return f"[{msg.get('msg_type')}]"


def list_unread(fs: Feishu, store: HandledStore, hours: int = 24, scope: str = "p2p_and_at_me",
                limit: int = 30, include_handled: bool = False) -> dict:
    """Unread = messages from others in the window, found via search, filtered by read_status."""
    me = fs.me()
    my_id = me.get("open_id")
    start = dt.datetime.now(CST) - dt.timedelta(hours=max(1, min(hours, 24 * 7)))
    queries = []
    if scope in ("p2p_and_at_me", "p2p"):
        queries.append({"chat_type": "p2p"})
    if scope in ("p2p_and_at_me", "at_me"):
        queries.append({"chat_type": "group", "is_at_me": True})
    if scope == "all":
        queries.append({})

    cand: dict[str, dict] = {}
    for q in queries:
        token = None
        while len(cand) < MAX_CANDIDATES:
            page = fs.search_messages(start=start, page_token=token, **q)
            for it in page.get("items") or []:
                md = it.get("meta_data") or {}
                mid = md.get("message_id") or it.get("id")
                if mid and md.get("from_id") != my_id:
                    cand.setdefault(mid, md)
            if not page.get("has_more"):
                break
            token = page.get("page_token")

    ids = list(cand)
    unread = []
    for i in range(0, len(ids), 50):  # read_status accepts up to 50 ids
        rs = fs.read_status(ids[i:i + 50])
        unread += [x["message_id"] for x in rs.get("items") or [] if x.get("is_read") is False]
    skipped = set() if include_handled else store.handled(my_id, unread)
    unread = [m for m in unread if m not in skipped]
    unread.sort(key=lambda m: cand[m].get("create_time", ""), reverse=True)

    out = []
    for mid in unread[:limit]:
        items = fs.get_message(mid).get("items") or [{}]
        msg = items[0]
        out.append({
            "message_id": mid,
            "chat_id": cand[mid].get("chat_id"),
            "is_p2p": cand[mid].get("is_p2p_chat"),
            "thread_id": cand[mid].get("thread_id") or None,
            "sender_id": cand[mid].get("from_id"),
            "sender_type": (msg.get("sender") or {}).get("sender_type"),
            "create_time": cand[mid].get("create_time"),
            "msg_type": msg.get("msg_type") or cand[mid].get("type"),
            "text": _text_of(msg),
        })
    return {"me": {"open_id": my_id, "name": me.get("name")}, "window_start": start.isoformat(timespec="seconds"),
            "scanned": len(ids), "unread_total": len(unread), "already_handled_skipped": len(skipped),
            "messages": out}


def _ms(iso_or_ms) -> int | None:
    if iso_or_ms in (None, ""):
        return None
    if str(iso_or_ms).isdigit():
        return int(iso_or_ms)
    t = dt.datetime.fromisoformat(str(iso_or_ms))
    if t.tzinfo is None:
        t = t.replace(tzinfo=CST)
    return int(t.timestamp() * 1000)


def _slim_task(t: dict) -> dict:
    due = (t.get("due") or {}).get("timestamp")
    return {"guid": t.get("guid"), "summary": t.get("summary"), "status": t.get("status"),
            "completed": t.get("completed_at", "0") not in ("0", "", None),
            "due": dt.datetime.fromtimestamp(int(due) / 1000, CST).isoformat(timespec="minutes") if due else None,
            "url": t.get("url")}


def _day_window(date: str | None, start: str | None, end: str | None) -> tuple[int, int]:
    """Seconds window. Default = today 00:00 (Asia/Shanghai) .. now."""
    now = dt.datetime.now(CST)
    if start or end:
        s = _ms(start) // 1000 if start else int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        e = _ms(end) // 1000 if end else int(now.timestamp())
        return s, e
    day = dt.date.fromisoformat(date) if date else now.date()
    s = dt.datetime.combine(day, dt.time(0), CST)
    e = min(s + dt.timedelta(days=1), now) if day == now.date() else s + dt.timedelta(days=1)
    return int(s.timestamp()), int(e.timestamp())


def resolve_p2p_chat(fs: Feishu, open_id: str) -> tuple[str | None, str]:
    """(chat_id, how). Documented message search first, then the CLI's chat_p2p lookup."""
    page = fs.search_messages(chat_type="p2p", from_ids=[open_id], page_size=1)
    for it in page.get("items") or []:
        cid = (it.get("meta_data") or {}).get("chat_id")
        if cid:
            return cid, "messages/search"
    try:
        for c in fs.p2p_chat_ids([open_id]).get("p2p_chats") or []:
            if c.get("chat_id"):
                return c["chat_id"], "chat_p2p/batch_query"
    except FeishuApiError:
        pass
    return None, "not-found"


def chat_history(fs: Feishu, person: str | None = None, chat_id: str | None = None, date: str | None = None,
                 start: str | None = None, end: str | None = None, limit: int = 200) -> dict:
    me = fs.me()
    my_id = me.get("open_id")
    peer = None
    if not chat_id:
        if not person:
            raise ValueError("give person (name or open_id) or chat_id")
        if person.startswith("ou_"):
            peer = {"open_id": person, "name": None}
        else:
            users = [u for u in fs.search_users(person).get("users") or [] if u.get("open_id") != my_id]
            exact = [u for u in users if u.get("name") == person]
            pick = exact if len(exact) == 1 else users
            if not pick:
                return {"status": "person_not_found", "query": person}
            if len(pick) > 1:
                return {"status": "ambiguous", "query": person, "candidates": [
                    {"open_id": u.get("open_id"), "name": u.get("name"), "department_ids": u.get("department_ids")}
                    for u in pick[:10]], "hint": "call again with person=<open_id>"}
            peer = {"open_id": pick[0]["open_id"], "name": pick[0].get("name")}
        chat_id, how = resolve_p2p_chat(fs, peer["open_id"])
        if not chat_id:
            return {"status": "no_p2p_chat", "person": peer}
    else:
        how = "given"
    s, e = _day_window(date, start, end)
    msgs, token, more = [], None, False
    while True:
        page = fs.list_chat_messages(chat_id, s, e, page_token=token, page_size=50)
        for m in page.get("items") or []:
            snd = m.get("sender") or {}
            msgs.append({
                "message_id": m.get("message_id"),
                "time": dt.datetime.fromtimestamp(int(m.get("create_time", "0")) / 1000, CST).isoformat(timespec="seconds"),
                "from": "me" if snd.get("id") == my_id else (peer or {}).get("name") or snd.get("id"),
                "sender_id": snd.get("id"), "sender_type": snd.get("sender_type"),
                "msg_type": m.get("msg_type"), "deleted": m.get("deleted", False),
                "thread_id": m.get("thread_id") or None,
                "text": "[recalled]" if m.get("deleted") else _text_of(m),
            })
        if not page.get("has_more"):
            break
        if len(msgs) >= limit:
            more = True
            break
        token = page.get("page_token")
    return {"status": "ok", "chat_id": chat_id, "resolved_by": how, "person": peer,
            "window": [dt.datetime.fromtimestamp(s, CST).isoformat(timespec="seconds"),
                       dt.datetime.fromtimestamp(e, CST).isoformat(timespec="seconds")],
            "count": len(msgs[:limit]), "truncated": more or len(msgs) > limit,
            "messages": msgs[:limit]}


TOOLS = [
    {
        "name": "feishu_list_my_tasks",
        "title": "List my Feishu tasks",
        "description": "List Feishu tasks the signed-in user is responsible for (负责的任务). By default only open tasks.",
        "inputSchema": {"type": "object", "properties": {
            "completed": {"type": "boolean", "description": "true = only completed, false = only open (default)"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50}}},
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "feishu_list_unread_messages",
        "title": "List my unread Feishu messages",
        "description": ("List Feishu messages the signed-in user has NOT read yet, newest first: direct messages "
                        "and group messages that @mention them. Messages already marked handled by "
                        "feishu_mark_messages_handled are skipped."),
        "inputSchema": {"type": "object", "properties": {
            "hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24,
                      "description": "Look-back window in hours"},
            "scope": {"type": "string", "enum": ["p2p_and_at_me", "p2p", "at_me", "all"], "default": "p2p_and_at_me"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 30},
            "include_handled": {"type": "boolean", "default": False}}},
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "feishu_get_chat_history",
        "title": "Get my Feishu chat history with a person",
        "description": ("Chat history between the signed-in user and one person (direct messages), or of a chat by "
                        "chat_id, for a day (default today, Asia/Shanghai) or a start/end range, oldest first. "
                        "person can be a name (searched in contacts) or an open_id (ou_...). If several people "
                        "match the name, candidates are returned; call again with the chosen open_id."),
        "inputSchema": {"type": "object", "properties": {
            "person": {"type": "string", "description": "Name or open_id of the other person"},
            "chat_id": {"type": "string", "description": "oc_... chat id instead of person (group or p2p)"},
            "date": {"type": "string", "description": "YYYY-MM-DD, default today"},
            "start": {"type": "string", "description": "ISO 8601 start (overrides date)"},
            "end": {"type": "string", "description": "ISO 8601 end (overrides date)"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500, "default": 200}}},
        "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
    {
        "name": "feishu_reply_message",
        "title": "Reply to a Feishu message as me",
        "description": "Reply to one Feishu message as the signed-in user (plain text).",
        "inputSchema": {"type": "object", "required": ["message_id", "text"], "properties": {
            "message_id": {"type": "string"}, "text": {"type": "string", "maxLength": 4000},
            "in_thread": {"type": "boolean", "default": False}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "feishu_create_task",
        "title": "Create a Feishu task",
        "description": "Create a Feishu task assigned to the signed-in user, e.g. a follow-up for a message.",
        "inputSchema": {"type": "object", "required": ["summary"], "properties": {
            "summary": {"type": "string", "maxLength": 3000}, "description": {"type": "string"},
            "due": {"type": "string", "description": "ISO 8601 time (Asia/Shanghai if no offset) or epoch ms"}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "feishu_complete_task",
        "title": "Complete a Feishu task",
        "description": "Mark a Feishu task completed (Task v2 PATCH completed_at).",
        "inputSchema": {"type": "object", "required": ["task_guid"], "properties": {"task_guid": {"type": "string"}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True},
    },
    {
        "name": "feishu_mark_messages_handled",
        "title": "Mark messages handled",
        "description": ("Remember that these message ids were processed by an automation, so later "
                        "feishu_list_unread_messages calls skip them. Does not change anything in Feishu."),
        "inputSchema": {"type": "object", "required": ["message_ids"], "properties": {
            "message_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 100},
            "note": {"type": "string"}}},
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    },
]


def call_tool(name: str, args: dict, fs: Feishu, store: HandledStore):
    if name == "feishu_list_my_tasks":
        limit, done = int(args.get("limit", 50)), args.get("completed", False)
        tasks, token = [], None
        while len(tasks) < limit:
            page = fs.list_my_tasks(done, page_size=min(100, limit), page_token=token)
            tasks += [_slim_task(t) for t in page.get("items") or []]
            if not page.get("has_more"):
                break
            token = page.get("page_token")
        return {"tasks": tasks[:limit]}
    if name == "feishu_list_unread_messages":
        return list_unread(fs, store, int(args.get("hours", 24)), args.get("scope", "p2p_and_at_me"),
                           int(args.get("limit", 30)), bool(args.get("include_handled", False)))
    if name == "feishu_get_chat_history":
        return chat_history(fs, args.get("person"), args.get("chat_id"), args.get("date"), args.get("start"),
                            args.get("end"), int(args.get("limit", 200)))
    if name == "feishu_reply_message":
        r = fs.reply_text(args["message_id"], args["text"], bool(args.get("in_thread", False)))
        return {"sent_message_id": r.get("message_id"), "chat_id": r.get("chat_id")}
    if name == "feishu_create_task":
        me = fs.me()
        r = fs.create_task(args["summary"], args.get("description", ""), _ms(args.get("due")), me.get("open_id"))
        return {"task": _slim_task(r.get("task") or {})}
    if name == "feishu_complete_task":
        r = fs.complete_task(args["task_guid"])
        return {"task": _slim_task(r.get("task") or {})}
    if name == "feishu_mark_messages_handled":
        me = fs.me()
        return {"marked": store.mark(me["open_id"], list(args["message_ids"]), args.get("note", ""))}
    raise KeyError(name)
