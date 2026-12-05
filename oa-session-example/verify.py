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

With --remote it checks the remote login instead, against the same application under its second
name (a product without redirect_uri): the user's own browser never signs in to the application.
Steps 1, 2 and 4 are then:

  2. A client starts the OAuth flow. After "允许" the sign-in page shows the application's login
     as a picture of a browser of the connector. "完成授权" at once tells that the login is not
     done. The user then clicks into the picture and types the name and the password on the
     keyboard, sees the application signed in, and "完成授权" gives the client its tokens.

    python3 verify.py --remote [--wait 150] [--shot login.png]

With --iframe the same for the product with redirect_uri "<iframe>" (the application under its
third name): after "允许" the sign-in page shows the application's login in a frame, the user
logs in there, in their own browser, and "完成授权" gives the client its tokens.

    python3 verify.py --iframe [--wait 150] [--shot login.png]
"""
import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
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


CALLED = []   # every address this script and its MCP client called as a client


def call(method, url, token=None, form=None, body=None):
    CALLED.append(url)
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


def remote_login(browser, auth, base, password, shot):
    """The user logs in to the application inside the picture of the connector's browser."""
    wait_until(auth, lambda: "/_/mcp/auth/login" in auth.url)
    check(True, "not signed in, and no login to go to: the sign-in page shows the login itself")
    shows = "document.getElementById('veil').hidden && document.getElementById('addr').textContent === %s"
    wait_until(auth, lambda: auth.evaluate(shows % json.dumps(base + "/login")), 60)
    say("the picture shows: " + auth.inner_text("#addr"))
    box = auth.locator("#kb").bounding_box()
    # Where the fields are in the picture: the same page, laid out at the size of the picture.
    probe = browser.new_context(viewport={"width": round(box["width"]), "height": round(box["height"])}).new_page()
    probe.goto(base + "/login")
    at = {n: probe.locator(n).bounding_box() for n in ("#user", "#password", "#submit")}
    probe.context.close()

    def click(name):
        b = at[name]
        auth.mouse.click(box["x"] + b["x"] + b["width"] / 2, box["y"] + b["y"] + b["height"] / 2)

    # Too early: the connector's browser is not signed in.
    auth.click("#finish")
    auth.wait_for_selector("#ask:not([hidden])", timeout=60000)
    check("e=" not in auth.url, "完成授权 before the login: the page says 还没有登录成功 (" + auth.inner_text("#askt") + ")")
    auth.click("#askgo")
    wait_until(auth, lambda: auth.evaluate(shows % json.dumps(base + "/login")), 60)
    check(True, "继续登录: the same browser is still at the login")

    click("#user")
    auth.keyboard.press("Control+a")
    auth.keyboard.type("alice", delay=30)
    click("#password")
    auth.keyboard.type(password, delay=30)   # keys of the user's keyboard; never part of a prompt
    auth.wait_for_timeout(1500)
    if shot:
        auth.screenshot(path=shot)
        say("screenshot of the sign-in page with the typed login: " + shot)
    auth.keyboard.press("Enter")
    wait_until(auth, lambda: auth.evaluate(shows % json.dumps(base + "/")), 60)
    check(True, "the picture shows the application signed in: " + auth.inner_text("#addr"))
    auth.click("#finish")


def iframe_login(auth, base, password, shot):
    """The user logs in to the application in the frame of the sign-in page."""
    wait_until(auth, lambda: "/_/mcp/auth/login" in auth.url)
    frame = auth.frame_locator("#app")
    frame.locator("#user").wait_for(timeout=30000)
    check(True, "not signed in: the sign-in page shows the application's login in a frame")
    auth.click("#finish")   # too early
    auth.wait_for_selector("#ask:not([hidden])", timeout=60000)
    check("e=" not in auth.url, "完成授权 before the login: the page says 还没有登录成功")
    auth.click("#askgo")
    frame = auth.frame_locator("#app")
    frame.locator("#user").fill("alice")
    frame.locator("#password").fill(password)
    if shot:
        auth.screenshot(path=shot)
        say("screenshot of the sign-in page with the login in the frame: " + shot)
    frame.locator("#submit").click()
    frame.locator("#status.ok").wait_for(timeout=30000)
    wait_until(auth, lambda: auth.inner_text("#addr") == base + "/")
    check(True, "the frame shows the application signed in: " + auth.inner_text("#addr"))
    auth.click("#finish")


def mcp(a, address, token, what):
    """Runs mcp_check.py (the official MCP SDK client) and returns what it printed."""
    here = os.path.dirname(os.path.abspath(__file__))
    CALLED.append(address + "/mcp")
    r = subprocess.run([a.mcp_python, os.path.join(here, "mcp_check.py"), address, token, what],
                       capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        say("mcp_check.py failed: " + r.stderr.strip()[-600:])
        return {}
    return json.loads(r.stdout.strip().splitlines()[-1])


PROXY = "https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example"   # scripts/proxy_route.py --customer oa-example
DIRECT = "https://oa-session-example.nx.run"                         # what that route forwards to


def only_through_proxy(address, token):
    """The connector answers clients under the proxy's address only (server.proxyOnly)."""
    direct = DIRECT + address[len(PROXY):]
    seen = len(CALLED)
    for what, got in (("the MCP endpoint", call("POST", direct + "/mcp", body={})),
                      ("the MCP endpoint with the token", call("POST", direct + "/mcp", token, body={})),
                      ("the REST interface with the token", call("GET", direct + "/api/session", token)),
                      ("the metadata", call("GET", direct + "/.well-known/oauth-authorization-server")),
                      ("the metadata at the root", call("GET", DIRECT + "/.well-known/oauth-protected-resource"
                                                        + urllib.parse.urlsplit(direct).path + "/mcp"))):
        check(got[0] == 404, f"not through the proxy, {what}: {got[0]} (404 expected)")
    del CALLED[seen:]   # these were the attempts past the proxy


def public_address(address):
    """What the connector tells an MCP client about itself at this address."""
    u = urllib.parse.urlsplit(address)
    status, _ = call("POST", address + "/mcp", body={})
    check(status == 401, f"without a token the MCP endpoint answers 401 ({status})")
    for where in (address + "/.well-known/oauth-protected-resource/mcp",
                  f"{u.scheme}://{u.netloc}/.well-known/oauth-protected-resource{u.path}/mcp"):
        status, meta = call("GET", where)
        check(status == 200 and meta.get("resource") == address + "/mcp",
              f"protected resource metadata names the address the client uses: {meta.get('resource') if status == 200 else status} ({where.split('/.well-known')[0] or '/'}…)")
    status, meta = call("GET", address + "/.well-known/oauth-authorization-server")
    ok = status == 200 and all(str(meta.get(k, "")).startswith(address + "/") for k in ("authorization_endpoint", "token_endpoint"))
    check(ok, f"authorization server metadata: endpoints below the address ({meta.get('token_endpoint') if status == 200 else status})")


def mcp_tools(a, address, token):
    """Every tool, called as an MCP client calls it."""
    m = mcp(a, address, token, "tools")
    if not check("session" in m, "the MCP client connected and called the tools"):
        return
    say("MCP server " + str(m.get("server")) + ", tools: " + json.dumps(m.get("tools")))
    check(set(m.get("tools", {})) == {"oa_session", "oa_signin", "oa_open", "oa_browser"}, "the four tools are listed")
    check(m.get("tools", {}).get("oa_browser", {}).get("readOnly") is False and m["tools"]["oa_open"]["readOnly"],
          "oa_open is read-only, oa_browser is not")
    check(not m["session"]["error"] and m["session"]["data"].get("signed_in") is True, "oa_session: " + m["session"]["text"][:90])
    check(not m["open"]["error"] and "signed in as alice" in m["open"]["text"], "oa_open /: the page of the signed-in user")
    b = m["browser"]
    if not check(not b["error"] and "signed in as alice" in b["text"] and b["images"] == 1,
                 "oa_browser: goto, text, wait, eval and a screenshot"):
        say("oa_browser answered: " + json.dumps(b, ensure_ascii=False)[:1500])
    check(m["other_site"]["error"] and "not allowed" in m["other_site"]["text"], "oa_browser refuses another site: " + m["other_site"]["text"][:80])
    check("A page is open" in m["page"]["text"], "oa_session tells that the page stayed open: " + m["page"]["text"][-70:])
    check(not m["close"]["error"], "oa_browser close")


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
    ap.add_argument("--base", help="the application (default https://oa-session-example.nx.run; "
                                   "with --remote https://oa-remote-example.nx.run)")
    ap.add_argument("--address", help="the connector for clients (default: through the customer proxy route, "
                                      + PROXY + "/_/connector/example; with --remote …/remote, with --iframe …/iframe)")
    ap.add_argument("--wait", type=int)
    ap.add_argument("--chrome", default="/usr/bin/chromium")
    ap.add_argument("--remote", action="store_true", help="check the remote login (redirect_uri \"<cdp>\")")
    ap.add_argument("--iframe", action="store_true", help="check the login in a frame (redirect_uri \"<iframe>\")")
    ap.add_argument("--password", default="open-sesame", help="the password of the application (APP_PASSWORD)")
    ap.add_argument("--mcp", action="store_true", help="also call the tools over MCP (mcp_check.py), and with "
                                                       "--remote / --iframe renew the session through oa_signin")
    ap.add_argument("--mcp-python", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".venv", "bin", "python"),
                    help="a Python with the package mcp")
    ap.add_argument("--shot", help="with --remote: save a screenshot of the sign-in page here")
    a = ap.parse_args()
    if a.iframe and not a.base:
        say("the product iframe and JeeSite behind oa-iframe-example.nx.run were deleted on 2026-12-05: see jeesite/README.md (or --base for another host)")
        return 2
    inpage = "remote" if a.remote else "iframe" if a.iframe else ""
    base = (a.base or (f"https://oa-{inpage}-example.nx.run" if inpage else "https://oa-session-example.nx.run")).rstrip("/")
    address = (a.address or f"{PROXY}/_/connector/{inpage or 'example'}").rstrip("/")
    a.wait = a.wait if a.wait is not None else (150 if inpage else 420)

    say(f"application {base}, connector {address}")
    if a.mcp:
        public_address(address)

    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=a.chrome, args=["--no-sandbox"])
        ctx = browser.new_context()
        callback = {}

        # The redirect back to the client: nothing listens there, the address is all that is needed.
        def on_request(request):
            if request.url.startswith(REDIRECT):
                callback["url"] = request.url
        ctx.on("request", on_request)

        # 1. The user signs in to the application (not with --remote: there the user's own browser never does).
        if not inpage:
            app = ctx.new_page()
            app.goto(base + "/")
            check("/login" in app.url, f"not signed in at first: {app.url}")
            app.fill("#user", "alice")
            app.fill("#password", a.password)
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
        if inpage:
            tabs = len(ctx.pages)
            if a.remote:
                remote_login(browser, auth, base, a.password, a.shot)
            else:
                iframe_login(auth, base, a.password, a.shot)
            wait_until(auth, lambda: "url" in callback, 90)
            check(len(ctx.pages) == tabs, "no other tab was opened")
            if a.remote:
                check(not any(c["name"] in ("sid", "short") for c in ctx.cookies(base)),
                      "the user's own browser holds no sign-in of the application")
        else:
            wait_until(auth, lambda: "url" in callback or auth.locator("#login").count() > 0)
        if inpage:
            pass
        elif "url" not in callback:
            say("the connector found no sign-in with this tab's (empty) sessionStorage: " + auth.inner_text("h1"))
            tabs = len(ctx.pages)
            auth.click("#login")             # the application's login, in this same tab
            auth.wait_for_selector("#user")
            check("/login" in auth.url and "redirect_uri=" in auth.url, "the login opened in the tab of the sign-in page")
            auth.fill("#user", "alice")
            auth.fill("#password", a.password)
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
        if address.startswith(PROXY + "/"):
            only_through_proxy(address, token)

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

        if a.mcp:
            mcp_tools(a, address, token)
            if inpage:
                # The session is dropped on request; the link renews it under the same tokens.
                m = mcp(a, address, token, "signin")
                link = (m.get("signin", {}).get("data") or {}).get("authorize_url", "")
                check(link.startswith(base + "/_/mcp/auth?reauth="), "oa_signin gives a link to the sign-in page: " + link.split("=")[0])
                check(m["session"]["error"] and m["session"]["data"].get("error") == "session_expired" and m["open"]["error"],
                      "after it oa_session and oa_open report that the session has ended")
                again = ctx.new_page()
                again.goto(link)
                again.click("button[value=allow]")
                # The user's browser may still be signed in to the application: then
                # the connector takes that session at once, without a login.
                wait_until(again, lambda: "/_/mcp/auth/login" in again.url or again.locator("text=授权已更新").count() > 0, 60)
                if "/_/mcp/auth/login" not in again.url:
                    say("the user's browser was still signed in: no login was needed")
                elif a.remote:
                    remote_login(browser, again, base, a.password, None)
                else:
                    iframe_login(again, base, a.password, None)
                again.wait_for_selector("text=授权已更新", timeout=90000)
                check(True, "the sign-in page renewed the authorization: 授权已更新")
                again.close()
                m = mcp(a, address, token, "session")
                check(not m["session"]["error"] and not m["open"]["error"] and "signed in as alice" in m["open"]["text"],
                      "the same token works again: " + m["session"]["text"][:80])
                status, result, first = open_app(address, token)   # the sign-in the rest is compared with
                signed_in = time.time()
                check(status == 200 and first is not None, "a call through the connector after the renewal")

        # 4. and 5. Time passes.
        control_done = False
        end = signed_in + a.wait
        while time.time() < end:
            time.sleep(min(30, max(1, end - time.time())))
            status, sess = call("GET", address + "/api/session", token)
            say(f"session: {status} " + json.dumps(sess, ensure_ascii=False)[:240])
            if not inpage and not control_done and time.time() - signed_in > 60:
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

    if address.startswith(PROXY + "/"):
        u = urllib.parse.urlsplit(address)
        root = f"{u.scheme}://{u.netloc}/.well-known/"
        past = sorted({c.split("?")[0] for c in CALLED if not c.startswith((address + "/", root))})
        check(not past, f"all {len(CALLED)} client calls (OAuth, REST, MCP) went to {PROXY}/…" + (": not " + ", ".join(past) if past else ""))

    say("verify: " + ("OK" if not FAILED else f"{len(FAILED)} FAILED: " + "; ".join(FAILED)))
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
