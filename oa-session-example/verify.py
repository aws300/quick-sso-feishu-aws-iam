#!/usr/bin/env python3
"""Checks, against the deployed session example, that the connector keeps a sign-in which an
ordinary browser loses: a session cookie, an HttpOnly cookie of 45 seconds, a cookie written by
a script, and a token in sessionStorage (app.py).

It plays the user with a headless Chromium (Playwright) and an MCP client over the connector's
REST interface:

  1. The user signs in to the application in one tab.
  2. A client starts the OAuth flow; the sign-in page opens in a new tab (as a client's own window
     would). That tab has no sessionStorage, so the connector finds no sign-in; the user follows
     "去登录", signs in in the same tab, and the login returns to the sign-in page. No other tab
     opens. The client gets its tokens.
  3. The client opens the application through the connector and closes the page.
  4. Control: after a minute the user's own browser is signed out (the 45-second cookie is gone).
  5. After --wait seconds (default 420: the keeper has started a new browser every minute) the
     client opens the application again. It must be the same sign-in, as old as the wait.

With session.cookieMinLifetime: -1 in the connector's configuration step 5 fails: the connector
then keeps the 45-second cookie as the application set it, and its refresh a minute later finds
the session signed out.

    python3 verify.py [--base https://oa-session-example.nx.run] [--wait 420] [--chrome /usr/bin/chromium]
"""
import argparse
import base64
import hashlib
import json
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from playwright.sync_api import sync_playwright

CLIENT = "session-example-verify"
REDIRECT = "http://127.0.0.1:53999/callback"
T0 = time.time()
FAILED = []


def say(msg):
    print(f"[{time.time() - T0:6.1f}s] {msg}", flush=True)


def check(ok, what):
    say(("PASS  " if ok else "FAIL  ") + what)
    if not ok:
        FAILED.append(what)
    return ok


def call(method, url, token=None, form=None, body=None):
    data, headers = None, {"User-Agent": "session-example-verify/1"}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw.decode(errors="replace")[:300]}


def wait_until(page, done, seconds=60):
    """Lets the page run until done() holds."""
    end = time.time() + seconds
    while not done():
        if time.time() > end:
            raise TimeoutError("the page did not get there: " + page.url.split("?")[0])
        page.wait_for_timeout(200)


def outputs(result):
    return {o["name"]: o["value"] for o in (result or {}).get("outputs") or []}


def open_app(address, token):
    """Opens the application through the connector; returns (status, result, report or None)."""
    steps = [{"action": "goto", "url": "/"}, {"action": "wait", "text": "signed in as"},
             {"action": "eval", "name": "report", "script": "return window.report"},
             {"action": "eval", "name": "cookies", "script":
              "const o = {}; for (const c of await cookieStore.getAll()) "
              "o[c.name] = c.expires === null ? -1 : Math.round((c.expires - Date.now()) / 864e5); return o;"},
             {"action": "close"}]
    status, result = call("POST", address + "/api/browser", token, body={"steps": steps})
    return status, result, outputs(result).get("report") if status == 200 else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default="https://oa-session-example.nx.run")
    ap.add_argument("--wait", type=int, default=420)
    ap.add_argument("--chrome", default="/usr/bin/chromium")
    a = ap.parse_args()
    base = a.base.rstrip("/")
    address = base + "/_/connector/example"

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=a.chrome, args=["--no-sandbox"])
        ctx = browser.new_context()
        callback = {}

        # The redirect back to the client: nothing listens there, the address is all that is needed.
        def on_request(request):
            if request.url.startswith(REDIRECT):
                callback["url"] = request.url
        ctx.on("request", on_request)

        # 1. The user signs in to the application.
        app = ctx.new_page()
        app.goto(base + "/")
        check("/login" in app.url, f"not signed in at first: {app.url}")
        app.fill("#user", "alice")
        app.click("#submit")
        app.wait_for_selector("#status.ok")
        mine = {c["name"]: c for c in ctx.cookies(base)}
        say("the user's browser holds: " + ", ".join(
            f"{n} ({'session' if c['expires'] < 0 else str(round(c['expires'] - time.time())) + ' s'}"
            f"{', HttpOnly' if c['httpOnly'] else ''})" for n, c in sorted(mine.items())))
        check(mine["sid"]["expires"] < 0 and mine["sid"]["httpOnly"], "sid is an HttpOnly session cookie")
        check(0 < mine["short"]["expires"] - time.time() <= 46 and mine["short"]["httpOnly"],
              "short is an HttpOnly cookie of 45 seconds")
        check(mine["jsflag"]["expires"] < 0 and mine["csrf"]["expires"] < 0, "jsflag and csrf are session cookies")

        # 2. A client starts the OAuth flow: the sign-in page, in a new tab.
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(12)
        auth = ctx.new_page()
        auth.goto(address + "/oauth/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": CLIENT, "redirect_uri": REDIRECT, "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256", "scope": "oa.read oa.write"}))
        check("/_/mcp/auth" in auth.url, f"the sign-in page is on the application host: {auth.url.split('?')[0]}")
        auth.click("button[value=allow]")
        wait_until(auth, lambda: "url" in callback or auth.locator("#login").count() > 0)
        if "url" not in callback:
            say("the connector found no sign-in with this tab's (empty) sessionStorage: " + auth.inner_text("h1"))
            tabs = len(ctx.pages)
            auth.click("#login")             # the application's login, in this same tab
            auth.wait_for_selector("#user")
            check("/login" in auth.url and "redirect_uri=" in auth.url, "the login opened in the tab of the sign-in page")
            auth.fill("#user", "alice")
            auth.click("#submit")            # a new sign-in; its token is in the sessionStorage of this tab
            auth.wait_for_selector("button[value=allow]", timeout=30000)   # the login returned to the sign-in page
            check("/_/mcp/auth" in auth.url, "the login returned to the sign-in page in the same tab")
            check(len(ctx.pages) == tabs, f"no other tab was opened ({len(ctx.pages)} tabs, {tabs} before)")
            check(auth.evaluate("sessionStorage.getItem('token')") is not None,
                  "the sign-in page's tab has the token the login wrote into sessionStorage")
            auth.click("button[value=allow]")
            wait_until(auth, lambda: "url" in callback)
        else:
            say("the connector accepted the sign-in at once")
        signed_in = time.time()
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(callback["url"]).query)
        check(q.get("state") == [state] and "code" in q, "the client got an authorization code")
        status, tok = call("POST", address + "/oauth/token", form={
            "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
            "client_id": CLIENT, "code_verifier": verifier})
        if not check(status == 200 and "access_token" in tok, f"token endpoint: {status}"):
            say(json.dumps(tok)[:300])
            return 1
        token = tok["access_token"]

        # 3. The client uses the application through the connector.
        status, result, first = open_app(address, token)
        if not check(status == 200 and first is not None, f"first call through the connector: {status}"):
            say(json.dumps(result, ensure_ascii=False)[:600])
            return 1
        say("the connector's browser shows: " + json.dumps(first, ensure_ascii=False))
        days = outputs(result).get("cookies") or {}
        say("cookie lifetimes in the connector's browser (days, -1 = session): " + json.dumps(days))
        check(all(days.get(n, -1) >= 399 for n in ("csrf", "jsflag")),
              "csrf and jsflag are persistent in the connector's browser")
        check("sid" not in days and "short" not in days,
              "sid and short are HttpOnly in the connector's browser too (its scripts do not see them)")

        # 4. and 5. Time passes.
        control_done = False
        end = signed_in + a.wait
        while time.time() < end:
            time.sleep(min(30, max(1, end - time.time())))
            status, sess = call("GET", address + "/api/session", token)
            say(f"session: {status} " + json.dumps(sess, ensure_ascii=False)[:240])
            if not control_done and time.time() - signed_in > 60:
                control_done = True
                app.goto(base + "/")
                check("/login" in app.url, f"control: the user's own browser is signed out after a minute: {app.url}")

        status, result, last = open_app(address, token)
        if check(status == 200 and last is not None, f"call through the connector after {a.wait} s: {status}"):
            say("the connector's browser shows: " + json.dumps(last, ensure_ascii=False))
            check(last["user"] == "alice" and last["signed in"] == first["signed in"], "it is the same sign-in")
            check(int(last["age of the sign-in (s)"]) >= a.wait - 5, f"the sign-in is {last['age of the sign-in (s)']} s old")
            check({"sid", "short", "csrf", "jsflag"} <= set(last["cookies the server received"].split(", ")),
                  "the server received sid, short, csrf and jsflag")
            check("token" in last["sessionStorage"].split(", "), "the token is in sessionStorage")
            check(last["tab since"] == first["tab since"], "sessionStorage is the one of the sign-in")
        else:
            say(json.dumps(result, ensure_ascii=False)[:600])
        browser.close()

    say("verify: " + ("OK" if not FAILED else f"{len(FAILED)} FAILED: " + "; ".join(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
