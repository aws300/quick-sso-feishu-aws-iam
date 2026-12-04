"""A small web application whose sign-in ends quickly in an ordinary browser, for checking that the
OA MCP connector keeps such a session. Python standard library only.

What a sign-in consists of, and how each part ends in an ordinary browser:

    sid     cookie, HttpOnly, no expiry (a session cookie)         with the browser
    short   cookie, HttpOnly, Max-Age=45, set again by every page   45 seconds after the last page
    csrf    cookie, readable by scripts, no expiry                  with the browser
    jsflag  cookie written by a script (document.cookie), no expiry with the browser
    token   sessionStorage                                          with the tab
    profile localStorage                                            stays

A sign-in needs the password of APP_PASSWORD when that is set (the deployment sets one, so that
a login typed into the connector's browser has something secret in it).

The server needs sid and short; the page needs token and jsflag. Whatever is missing sends the
browser to /login, and only a new sign-in (POST /login) gives the parts out again. The session
itself never ends on the server: when a sign-in is lost, the browser lost it.

short is a sliding cookie: every page of a signed-in user sets it again for 45 seconds. That is
shorter than the minute between two refreshes of the connector, so a connector that keeps the
cookie as the application set it finds it expired at its next refresh.

    python3 app.py            # PORT (default 8000)
"""
import html
import json
import os
import secrets
import socket
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

SHORT_MAX_AGE = 45
PASSWORD = os.environ.get("APP_PASSWORD", "")
SESSIONS = {}  # sid -> {"user", "short", "token", "login", "requests", "last"}
LOCK = threading.Lock()

STYLE = """<style>body{font:15px/1.5 system-ui,sans-serif;max-width:46rem;margin:3rem auto;padding:0 1rem}
table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.25rem .6rem;text-align:left}
code{background:#f2f2f2;padding:0 .25rem}.ok{color:#0a7a35}.bad{color:#b3261e}</style>"""

LOGIN = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Sign in - Session Example</title>{style}</head>
<body><h1>Session Example</h1><p id="reason">{reason}</p>
<form method="post" action="/login"><input type="hidden" name="redirect_uri" value="{redirect}">
<p><label>User <input name="user" id="user" value="alice" required></label></p>
<p><label>Password <input name="password" id="password" type="password" autocomplete="off"></label></p>
<p><button id="submit">Sign in</button></p></form>
<p>The sign-in is a session cookie, a cookie of two minutes, a token in sessionStorage and a cookie
written by a script. See <a href="/about">/about</a>.</p></body></html>"""

# After POST /login: the parts that live in the page are written by a script, then the page goes on.
ISSUED = """<!doctype html><html><head><meta charset="utf-8"><title>Signing in</title></head><body><script>
sessionStorage.setItem('token', {token});
sessionStorage.setItem('tabSince', new Date().toISOString());
localStorage.setItem('profile', JSON.stringify({{user: {user}, since: new Date().toISOString()}}));
document.cookie = 'jsflag=1; path=/';
location.replace({redirect});
</script></body></html>"""

APP = """<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Session Example</title>{style}</head>
<body><h1>Session Example</h1><p id="status">checking…</p>
<table id="report"></table><p><a href="/logout" id="logout">Sign out</a> · <a href="/about">About</a></p>
<script>
(async () => {{
  const token = sessionStorage.getItem('token');
  const jsflag = document.cookie.split('; ').some(c => c === 'jsflag=1');
  if (!token || !jsflag) {{ location.replace('/login?reason=' + (token ? 'jsflag' : 'token')); return; }}
  const r = await fetch('/api/me', {{headers: {{'X-Token': token}}}});
  if (r.status !== 200) {{ location.replace('/login?reason=api-' + r.status); return; }}
  const me = await r.json();
  const days = t => t === null ? 'session cookie' : Math.round((t - Date.now()) / 864e5) + ' days';
  const seen = {{}};
  try {{ for (const c of await cookieStore.getAll()) seen[c.name] = days(c.expires); }} catch (e) {{}}
  const rows = [
    ['user', me.user], ['signed in', me.login], ['age of the sign-in (s)', me.age],
    ['requests of this sign-in', me.requests], ['cookies the server received', me.cookies.join(', ')],
    ['csrf (cookie, as this page sees it)', seen.csrf || 'missing'],
    ['jsflag (cookie, as this page sees it)', seen.jsflag || 'missing'],
    ['sessionStorage', Object.keys(sessionStorage).sort().join(', ')],
    ['tab since', sessionStorage.getItem('tabSince')],
    ['localStorage profile', localStorage.getItem('profile')],
  ];
  document.getElementById('report').innerHTML = rows.map(([k, v]) =>
    '<tr><th>' + k + '</th><td>' + String(v).replace(/</g, '&lt;') + '</td></tr>').join('');
  window.report = Object.fromEntries(rows);
  document.getElementById('status').textContent = 'signed in as ' + me.user;
  document.getElementById('status').className = 'ok';
}})();
</script></body></html>"""

ABOUT = __doc__.split("\n\n    python3")[0]


def valid(jar):
    """The session of the cookies, or (None, why)."""
    sid, short = jar.get("sid"), jar.get("short")
    if sid is None:
        return None, "no-sid"
    with LOCK:
        s = SESSIONS.get(sid.value)
    if s is None:
        return None, "unknown-sid"
    if short is None:
        return None, "no-short"
    if not secrets.compare_digest(short.value, s["short"]):
        return None, "wrong-short"
    return s, ""


def short_cookie(session):
    return f"short={session['short']}; Path=/; Max-Age={SHORT_MAX_AGE}; HttpOnly; Secure; SameSite=Lax"


def local_path(value):
    """A redirect target inside this application, or /."""
    return value if value.startswith("/") and not value.startswith("//") and "\\" not in value else "/"


class Handler(BaseHTTPRequestHandler):
    server_version = "session-example"

    def log_message(self, fmt, *args):
        pass

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=()):
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def redirect(self, to, headers=()):
        self.send(303 if self.command == "POST" else 302, "", headers=(("Location", to), *headers))

    def jar(self):
        jar = cookies.SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie", ""))
        except cookies.CookieError:
            pass
        return jar

    def note(self, session, why=""):
        jar = self.jar()
        if session is not None:
            with LOCK:
                session["requests"] += 1
                session["last"] = time.time()
        print(json.dumps({"t": time.strftime("%H:%M:%S"), "path": self.path.split("?")[0], "cookies": sorted(jar.keys()),
                          "user": session and session["user"], "age": session and int(time.time() - session["login"]),
                          "refused": why or None, "ua": self.headers.get("User-Agent", "")[:60]}), flush=True)

    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        session, why = valid(self.jar())
        if url.path == "/healthz":
            return self.send(200, "ok", "text/plain")
        self.note(session, why)
        if url.path == "/":
            if session is None:
                return self.redirect("/login?reason=" + why)
            return self.send(200, APP.format(style=STYLE), headers=[("Set-Cookie", short_cookie(session))])
        if url.path == "/login":
            reason = query.get("reason", [""])[0]
            text = f"Not signed in ({html.escape(reason)})." if reason else "Sign in."
            return self.send(200, LOGIN.format(style=STYLE, reason=text,
                                               redirect=html.escape(local_path(query.get("redirect_uri", ["/"])[0]), quote=True)))
        if url.path == "/api/me":
            if session is None:
                return self.send(401, json.dumps({"error": why}), "application/json")
            if not secrets.compare_digest(self.headers.get("X-Token", ""), session["token"]):
                return self.send(403, json.dumps({"error": "token"}), "application/json")
            return self.send(200, json.dumps({
                "user": session["user"], "login": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(session["login"])),
                "age": int(time.time() - session["login"]), "requests": session["requests"],
                "cookies": sorted(self.jar().keys())}), "application/json")
        if url.path == "/logout":
            sid = self.jar().get("sid")
            if sid is not None:
                with LOCK:
                    SESSIONS.pop(sid.value, None)
            gone = [("Set-Cookie", f"{n}=; Path=/; Max-Age=0") for n in ("sid", "short", "csrf", "jsflag")]
            return self.redirect("/login?reason=signed-out", gone)
        if url.path == "/about":
            return self.send(200, f"<!doctype html><meta charset=utf-8><title>About</title>{STYLE}<pre>{html.escape(ABOUT)}</pre>")
        self.send(404, "not found", "text/plain")

    do_HEAD = do_GET

    def do_POST(self):
        if urlsplit(self.path).path != "/login":
            return self.send(404, "not found", "text/plain")
        form = parse_qs(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)).decode())
        user = (form.get("user", [""])[0].strip() or "alice")[:40]
        back = local_path(form.get("redirect_uri", ["/"])[0])
        if PASSWORD and not secrets.compare_digest(form.get("password", [""])[0].encode(), PASSWORD.encode()):
            print(json.dumps({"t": time.strftime("%H:%M:%S"), "path": "/login", "user": user, "refused": "wrong-password"}), flush=True)
            return self.redirect("/login?reason=wrong-password&redirect_uri=" + quote(back, safe=""))
        sid = secrets.token_urlsafe(24)
        session = {"user": user, "short": secrets.token_urlsafe(16), "token": secrets.token_urlsafe(24),
                   "login": time.time(), "requests": 0, "last": time.time()}
        with LOCK:
            SESSIONS[sid] = session
        self.note(session)
        self.send(200, ISSUED.format(token=json.dumps(session["token"]), user=json.dumps(user),
                                     redirect=json.dumps(back)),
                  headers=[
                      ("Set-Cookie", f"sid={sid}; Path=/; HttpOnly; Secure; SameSite=Lax"),
                      ("Set-Cookie", short_cookie(session)),
                      ("Set-Cookie", f"csrf={quote(secrets.token_urlsafe(12))}; Path=/; Secure; SameSite=Lax"),
                  ])


class Server(ThreadingHTTPServer):
    """Listens on IPv6 and IPv4 with one socket (the pods of the cluster have IPv6 addresses only)."""
    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self):
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(json.dumps({"msg": "listening", "port": port}), flush=True)
    Server(("::", port), Handler).serve_forever()
