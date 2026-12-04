#!/usr/bin/env python3
"""Live checks of JeeSite behind https://oa-iframe-example.nx.run (namespace oa-example).

  python3 verify.py login              step 2: log in with the mock account and log out again
  python3 verify.py iframe [--mcp]     step 3: authorize through the connector, login in the frame
  python3 verify.py cdp [--mcp]        step 4: the same with the login in a browser of the connector

The password of the mock account is read from the Secret jeesite-login and only typed into
the page: this script never prints it. Playwright with Chromium (conda python3).
"""
import argparse, base64, hashlib, json, os, secrets, subprocess, sys, time, urllib.parse, urllib.request, urllib.error

APP = "https://oa-iframe-example.nx.run"
CONNECTOR = "https://dga7hxx09ji7k.cloudfront.net/_/proxy/oa-example/_/connector/iframe"  # as Quick reaches it
CLIENT, REDIRECT = "session-example-verify", "http://127.0.0.1/callback"
HERE = os.path.dirname(os.path.abspath(__file__))
START, FAILED = time.time(), []


def say(msg):
    print(f"[{time.time() - START:6.1f}s] {msg}", flush=True)


def check(ok, what):
    say(("PASS  " if ok else "FAIL  ") + what)
    if not ok:
        FAILED.append(what)
    return ok


def account():
    out = subprocess.run(["kubectl", "-n", "oa-example", "get", "secret", "jeesite-login", "-o", "json"],
                         capture_output=True, text=True, check=True).stdout
    d = json.loads(out)["data"]
    return base64.b64decode(d["username"]).decode(), base64.b64decode(d["password"]).decode()


def call(method, url, token=None, form=None):
    data, headers = None, {"User-Agent": "jeesite-verify/1"}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers), timeout=90) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw.decode(errors="replace")[:300]}


def cookies(ctx):
    """The cookies the browser sends to JeeSite (its context path is /js)."""
    return {c["name"]: c for c in ctx.cookies(APP + "/js/")}


def describe(c):
    return f"{c['name']} (path {c['path']}{', HttpOnly' if c['httpOnly'] else ''}{', Secure' if c['secure'] else ''}" \
           f"{', session' if c['expires'] < 0 else ''})"


def wait_until(page, done, seconds=60):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if done():
                return True
        except Exception:
            pass
        page.wait_for_timeout(300)
    return False


def jeesite_login(frame, user, password):
    """Fills JeeSite's login form (a page or a frame) and submits it."""
    frame.locator("#username").wait_for(timeout=30000)
    frame.locator("#username").fill(user)
    frame.locator("#password").fill(password)
    frame.locator("#btnSubmit").click()


def signed_in_page(page_or_frame):
    """JeeSite's index shows the user's name in the header."""
    return "Mock 用户" in page_or_frame.locator("body").inner_text()


def step_login(browser, user, password):
    ctx = browser.new_context()
    page = ctx.new_page()
    page.goto(APP + "/")
    check("/js/a/login" in page.url, f"not signed in: {APP}/ leads to the login page ({urllib.parse.urlsplit(page.url).path})")
    before = cookies(ctx).get("jeesite.session.id")
    say("before the login the browser holds: " + ", ".join(describe(c) for c in cookies(ctx).values()))
    jeesite_login(page, user, password)
    ok = wait_until(page, lambda: "/js/a/index" in page.url and signed_in_page(page), 40)
    check(ok, f"logged in as {user}: the index shows Mock 用户 ({urllib.parse.urlsplit(page.url).path})")
    after = cookies(ctx)
    say("after the login the browser holds: " + ", ".join(describe(c) for c in after.values()))
    sid = after.get("jeesite.session.id")
    check(sid is not None and sid["httpOnly"] and sid["path"] == "/js", "the session is the HttpOnly cookie jeesite.session.id of path /js")
    check(before is not None and sid is not None and before["value"] == sid["value"],
          "the login keeps the session ID of the login page (isGenerateNewSessionAfterLogin: false)")
    page.goto(APP + "/js/a/logout")
    wait_until(page, lambda: "/js/a/login" in page.url, 20)
    check("/js/a/login" in page.url, f"logout leads to the login page ({urllib.parse.urlsplit(page.url).path})")
    page.goto(APP + "/js/a/index")
    check("/js/a/login" in page.url, "after the logout the index asks for the login again")
    ctx.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("step", choices=["login", "iframe", "cdp"])
    ap.add_argument("--mcp", action="store_true", help="also call the tools over MCP (../mcp_check.py)")
    ap.add_argument("--chrome", default="/usr/bin/chromium")
    ap.add_argument("--shot", help="a screenshot of the sign-in page with the login")
    a = ap.parse_args()
    from playwright.sync_api import sync_playwright
    user, password = account()
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=a.chrome, args=["--no-sandbox"])
        if a.step == "login":
            step_login(browser, user, password)
        else:
            step_authorize(browser, a, user, password)
        browser.close()
    say("verify: " + ("OK" if not FAILED else f"{len(FAILED)} FAILED: " + "; ".join(FAILED)))
    return 1 if FAILED else 0


def iframe_login(auth, user, password, shot, callback):
    """The user logs in to JeeSite in the frame of the sign-in page. JeeSite's index reloads
    the top window when it is in a frame; the connector's page takes that reload as 完成授权."""
    if not check(wait_until(auth, lambda: "/_/mcp/auth/login" in auth.url, 30),
                 "after 允许 the sign-in page shows the login in a frame"):
        say("the page is " + auth.url.split("?")[0] + ": " + auth.inner_text("body")[:300].replace("\n", " | "))
        return False
    check(auth.locator("#app").get_attribute("sandbox") is not None, "the frame is sandboxed (no navigation of the top window)")
    frame = auth.frame_locator("#app")
    frame.locator("#username").wait_for(timeout=30000)
    check(wait_until(auth, lambda: "/js/a/login" in auth.inner_text("#addr"), 10), "the frame shows JeeSite's login: " + auth.inner_text("#addr"))
    jeesite_login(frame, user, password)
    if shot:
        auth.wait_for_timeout(600)
        auth.screenshot(path=shot)
        say("screenshot: " + shot)
    # Either the reload by JeeSite's index finished the authorization, or the user clicks 完成授权.
    wait_until(auth, lambda: "url" in callback or "Mock 用户" in frame.locator("body").inner_text(timeout=1000), 40)
    if "url" in callback:
        say("JeeSite's index reloaded the sign-in page, which finished the authorization by itself")
    else:
        say("the frame shows JeeSite signed in (" + auth.inner_text("#addr") + "): 完成授权")
        auth.click("#finish")
    return True


def cdp_login(browser, auth, user, password, shot):
    """The user logs in to JeeSite inside the picture of the connector's browser."""
    shows = "document.getElementById('veil').hidden && document.getElementById('addr').textContent === %s"
    if not check(wait_until(auth, lambda: auth.evaluate(shows % json.dumps(APP + "/js/a/login")), 60),
                 "the sign-in page shows JeeSite's login in the connector's browser"):
        say("the page is " + auth.url.split("?")[0] + ": " + auth.inner_text("body")[:300].replace("\n", " | "))
        return False
    box = auth.locator("#kb").bounding_box()
    # Where the fields are in the picture: the same page, laid out at the size of the picture.
    probe = browser.new_context(viewport={"width": round(box["width"]), "height": round(box["height"])}).new_page()
    probe.goto(APP + "/js/a/login")
    at = {n: probe.locator(n).bounding_box() for n in ("#username", "#password", "#btnSubmit")}
    probe.context.close()

    def click(name):
        b = at[name]
        auth.mouse.click(box["x"] + b["x"] + b["width"] / 2, box["y"] + b["y"] + b["height"] / 2)

    click("#username")
    auth.keyboard.press("Control+a")
    auth.keyboard.type(user, delay=30)
    click("#password")
    auth.keyboard.type(password, delay=30)   # keys of the user's keyboard; never printed
    auth.wait_for_timeout(1000)
    if shot:
        auth.screenshot(path=shot)
        say("screenshot: " + shot)
    click("#btnSubmit")
    ok = wait_until(auth, lambda: auth.evaluate(shows % json.dumps(APP + "/js/a/index")), 60)
    check(ok, "the picture shows JeeSite signed in: " + auth.inner_text("#addr"))
    auth.click("#finish")
    return True


def step_authorize(browser, a, user, password):
    ctx = browser.new_context()
    callback = {}
    ctx.on("request", lambda r: callback.setdefault("url", r.url) if r.url.startswith(REDIRECT) else None)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(12)
    auth = ctx.new_page()
    auth.goto(CONNECTOR + "/oauth/authorize?" + urllib.parse.urlencode({
        "response_type": "code", "client_id": CLIENT, "redirect_uri": REDIRECT, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "scope": "oa.read oa.write"}))
    check("/js/_/mcp/auth" in auth.url, "the sign-in page is below JeeSite's context path: " + auth.url.split("?")[0])
    auth.click("button[value=allow]")
    if a.step == "cdp":
        wait_until(auth, lambda: "/_/mcp/auth/login" in auth.url, 30)
        if "via=cdp" not in auth.url and "/_/mcp/auth/login" in auth.url:
            auth.goto(auth.url + "&via=cdp")   # the link 改用连接器里的浏览器登录
        went = cdp_login(browser, auth, user, password, a.shot)
    else:
        went = iframe_login(auth, user, password, a.shot, callback)
    if not went:
        return None
    wait_until(auth, lambda: "url" in callback or auth.locator("#ask:not([hidden])").count() > 0, 90)
    if not check("url" in callback, "完成授权: the client got its authorization code"):
        if auth.locator("#ask:not([hidden])").count():
            say("the sign-in page says: " + auth.inner_text("#ask").replace("\n", " | ")[:300])
        else:
            say("the page is " + auth.url.split("?")[0] + ": " + auth.inner_text("body")[:300].replace("\n", " | "))
        return None
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(callback["url"]).query)
    status, tok = call("POST", CONNECTOR + "/oauth/token", form={
        "grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
        "client_id": CLIENT, "code_verifier": verifier})
    if not check(status == 200 and "access_token" in tok, f"token endpoint: {status}"):
        return None
    token = tok["access_token"]
    status, sess = call("GET", CONNECTOR + "/api/session", token)
    check(status == 200 and sess.get("signed_in"), f"the connector holds a session: {status} {json.dumps(sess)[:160]}")
    if a.mcp:
        r = subprocess.run([os.path.join(HERE, "..", "..", ".venv", "bin", "python"), os.path.join(HERE, "mcp_jeesite.py"),
                            CONNECTOR, token], capture_output=True, text=True, timeout=300)
        if not check(r.returncode == 0, "the MCP client ran"):
            say(r.stderr[-600:])
        else:
            m = json.loads(r.stdout.strip().splitlines()[-1])
            say("MCP: " + json.dumps({k: (v["text"][:120] if isinstance(v, dict) else v) for k, v in m.items()}, ensure_ascii=False))
            check(not m["session"]["error"], "oa_session: " + m["session"]["text"][:100])
            check(not m["open"]["error"] and "Mock 用户" in m["open"]["text"], "oa_open /js/a/index: JeeSite's index of Mock 用户")
            b = m["browser"]["text"]
            if not check(not m["browser"]["error"] and "Page: 用户管理" in b and "用户01" in b,
                         "oa_browser: JeeSite's user list (用户管理) with the demo employees"):
                say("oa_browser answered: " + b[:800].replace("\n", " | "))
    ctx.close()
    return token


if __name__ == "__main__":
    sys.exit(main())
