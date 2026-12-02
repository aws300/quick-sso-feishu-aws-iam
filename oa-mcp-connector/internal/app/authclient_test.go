package app_test

import (
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"testing"
)

// authPageFor is authPage for any registered client.
func (e *benv) authPageFor(b *http.Client, base, clientID string, p pkce) (*http.Response, string, url.Values) {
	e.t.Helper()
	q := url.Values{"response_type": {"code"}, "client_id": {clientID}, "redirect_uri": {quickCB},
		"state": {"st-9"}, "code_challenge": {p.challenge}, "code_challenge_method": {"S256"},
		"resource": {base + "/mcp"}, "scope": {"oa.read oa.write"}}
	resp, err := b.Get(base + "/oauth/authorize?" + q.Encode())
	if err != nil {
		e.t.Fatal(err)
	}
	return e.page(b, resp)
}

// loginPublic signs the employee in through a public client and returns its
// access token. (The fake OA rotates its ticket at every check, so the
// browser signs in to the OA anew before each capture.)
func (e *benv) loginPublic(b *http.Client, base, clientID string) string {
	e.t.Helper()
	e.oaLogin(b, "E1001", "Alice Zhang")
	p := newPKCE()
	page, _, form := e.authPageFor(b, base, clientID, p)
	form.Set("action", "allow")
	resp := e.approve(b, page, form, "http://"+page.Request.URL.Host)
	resp.Body.Close()
	loc, _ := url.Parse(resp.Header.Get("Location"))
	if resp.StatusCode != http.StatusFound || loc.Query().Get("code") == "" {
		e.t.Fatalf("%s: after approve: %d %s", clientID, resp.StatusCode, resp.Header.Get("Location"))
	}
	r, err := http.PostForm(base+"/oauth/token", url.Values{"grant_type": {"authorization_code"}, "client_id": {clientID},
		"code": {loc.Query().Get("code")}, "redirect_uri": {quickCB}, "code_verifier": {p.verifier}, "resource": {base + "/mcp"}})
	if err != nil {
		e.t.Fatal(err)
	}
	defer r.Body.Close()
	body, _ := io.ReadAll(r.Body)
	_, rest, ok := strings.Cut(string(body), `"access_token":"`)
	if r.StatusCode != 200 || !ok {
		e.t.Fatalf("%s: token: %d %s", clientID, r.StatusCode, body)
	}
	tok, _, _ := strings.Cut(rest, `"`)
	return tok
}

func getBody(t *testing.T, b *http.Client, u string) (int, string) {
	t.Helper()
	r, err := b.Get(u)
	if err != nil {
		t.Fatal(err)
	}
	defer r.Body.Close()
	body, _ := io.ReadAll(r.Body)
	return r.StatusCode, string(body)
}

func only(t *testing.T, what, body, want string, not ...string) {
	t.Helper()
	if !strings.Contains(body, want) {
		t.Errorf("%s: does not name %q:\n%s", what, want, body)
	}
	for _, n := range not {
		if strings.Contains(body, n) {
			t.Errorf("%s: names %q, want only %q", what, n, want)
		}
	}
}

// The pages name the client that asked: the registered client of the
// transaction, or the one whose token requested the re-authorization link.
// The name comes from oauth.clients, never from the address of the page.
func TestAuthPagesNameTheClient(t *testing.T) {
	e := newBrowserEnv(t)
	b := e.employee()
	e.oaLogin(b, "E1001", "Alice Zhang")

	// (a) A sign-in started by a second registered client shows that client.
	page, body, form := e.authPageFor(b, e.w3b, "claude-code", newPKCE())
	if page.StatusCode != 200 || form.Get("txn") == "" {
		t.Fatalf("auth page: %d %s", page.StatusCode, body)
	}
	only(t, "consent of claude-code", body, "Claude Code", "Amazon Quick", "kiro-cli")
	// Parameters on the address change nothing.
	forged := page.Request.URL.String() + "&client=Evil+Corp&name=Evil+Corp&client_id=quick-oa-connector"
	st, body := getBody(t, b, forged)
	if st != 200 {
		t.Fatalf("auth page with extra parameters: %d", st)
	}
	only(t, "consent with client/name parameters", body, "Claude Code", "Evil", "Amazon Quick")
	// A client without a name is shown by its ID.
	_, body, _ = e.authPageFor(e.employee(), e.w3b, "kiro-cli", newPKCE())
	only(t, "consent of a client without a name", body, "kiro-cli", "Amazon Quick", "Claude Code")
	// And Quick's own sign-in still says Quick.
	_, body, _ = e.authPageFor(e.employee(), e.w3b, "quick-oa-connector", newPKCE())
	only(t, "consent of Quick", body, "Amazon Quick", "Claude Code", "kiro-cli")

	// (b) The re-authorization link remembers the client whose token asked
	// for it; the page and the confirmation name it.
	tokens := map[string]string{"Claude Code": e.loginPublic(b, e.w3b, "claude-code"), "kiro-cli": e.loginPublic(b, e.w3b, "kiro-cli")}
	e.oaLogin(b, "E1001", "Alice Zhang")
	tokens["Amazon Quick"], _ = e.login(b, e.w3b)
	names := []string{"Claude Code", "kiro-cli", "Amazon Quick"}
	for i, name := range names {
		others := []string{names[(i+1)%3], names[(i+2)%3], "Evil"}
		_, text := call(t, mcpAt(t, e.w3b+"/mcp", tokens[name]), "w3_signin", nil)
		if strings.Contains(text, "Amazon Quick") {
			t.Errorf("%s: the tool text names Quick: %s", name, text)
		}
		i := strings.LastIndex(text, "http")
		if i < 0 || !strings.Contains(text[i:], "/_/mcp/auth?reauth=") {
			t.Fatalf("%s: no link: %s", name, text)
		}
		link := text[i:]
		e.oaLogin(b, "E1001", "Alice Zhang")
		resp, err := b.Get(link + "&client=Evil+Corp&name=Evil+Corp")
		if err != nil {
			t.Fatal(err)
		}
		page, body, form := e.page(b, resp)
		if page.StatusCode != 200 || form.Get("reauth") == "" {
			t.Fatalf("%s: reauth page: %d %s", name, page.StatusCode, body)
		}
		only(t, "reauth page of "+name, body, name, others...)
		form.Set("action", "allow")
		form.Set("client", "Evil Corp")
		form.Set("name", "Evil Corp")
		out := e.approve(b, page, form, e.w3.URL)
		ob, _ := io.ReadAll(out.Body)
		out.Body.Close()
		if out.StatusCode != 200 || !strings.Contains(string(ob), "授权已更新") {
			t.Fatalf("%s: reauth: %d %s", name, out.StatusCode, ob)
		}
		only(t, "confirmation for "+name, string(ob), name, others...)
	}

	// A link nobody knows names no product.
	_, body = getBody(t, e.employee(), e.w3.URL+"/_/mcp/auth?reauth=nope&client=Evil+Corp")
	only(t, "expired link", body, "发起授权的应用", "Amazon Quick", "Claude Code", "Evil")
}

// The pages load nothing and can be styled and scripted only by the
// connector: one policy for both, and the form posts the clicked button's
// value through a field a script can fill in.
func TestAuthPagePolicy(t *testing.T) {
	e := newBrowserEnv(t)
	b := e.employee()
	page, body, form := e.authPageFor(b, e.w3b, "claude-code", newPKCE())
	form.Set("action", "allow")
	resp := e.approve(b, page, form, e.w3.URL) // not signed in: a message page
	mb, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	for what, p := range map[string]struct {
		h    http.Header
		body string
	}{"consent": {page.Header, body}, "message": {resp.Header, string(mb)}} {
		csp := p.h.Get("Content-Security-Policy")
		if !strings.HasPrefix(csp, "default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-") ||
			strings.Contains(csp, "data:") || strings.Contains(csp, "unsafe-eval") || strings.Contains(csp, "img-src") {
			t.Errorf("%s: CSP %q", what, csp)
		}
		if p.h.Get("X-Frame-Options") != "DENY" || p.h.Get("Cache-Control") != "no-store" {
			t.Errorf("%s: headers %v", what, p.h)
		}
		for _, bad := range []string{"url(", "@import", "src=", "<link", "<img", "data:", "http://www.w3.org"} {
			if strings.Contains(p.body, bad) {
				t.Errorf("%s: page contains %q", what, bad)
			}
		}
		if n := strings.Count(p.body, "<script"); n != strings.Count(p.body, `<script nonce="`) {
			t.Errorf("%s: a script without the nonce", what)
		}
		if !strings.Contains(p.body, "backdrop-filter") || !strings.Contains(p.body, "prefers-color-scheme:dark") ||
			!strings.Contains(p.body, "prefers-reduced-motion") {
			t.Errorf("%s: stylesheet missing", what)
		}
	}
	for _, want := range []string{`action="auth/approve"`, `name="action" value="allow"`, `name="action" value="deny"`,
		`name="storage" id="storage"`, `id="act"`, "处理中"} {
		if !strings.Contains(body, want) {
			t.Errorf("consent page: no %q", want)
		}
	}
	// The page asks one question. Scopes, storage names and the connector's
	// workings are not shown to the user. (Scripts are left out of the check.)
	visible := regexp.MustCompile(`(?s)<script.*?</script>|<style.*?</style>`).ReplaceAllString(body, "")
	for _, not := range []string{"oa.read", "oa.write", "Cookie", "localStorage", "sessionStorage", "连接器", e.oa.srv.URL} {
		if strings.Contains(visible, not) {
			t.Errorf("consent page shows %q", not)
		}
	}
	for _, want := range []string{`id="login"`, `id="retry"`, `target="_blank"`, "去登录"} {
		if !strings.Contains(string(mb), want) {
			t.Errorf("message page: no %q", want)
		}
	}
}

// The approve form is accepted from the auth page only. Chrome sends
// "Origin: null" with a form of a page under Referrer-Policy: no-referrer
// (seen live on an application whose proxy passes our headers through), so
// the page uses same-origin, and the browser's Sec-Fetch-Site decides when
// it is there.
func TestApproveSameOrigin(t *testing.T) {
	e := newBrowserEnv(t)
	b := e.employee()
	page, _, form := e.authPageFor(b, e.w3b, "claude-code", newPKCE())
	if got := page.Header.Get("Referrer-Policy"); got != "same-origin" {
		t.Errorf("Referrer-Policy %q, want same-origin", got)
	}
	form.Set("action", "deny")
	u := *page.Request.URL
	u.RawQuery = ""
	post := func(h map[string]string) int {
		req, _ := http.NewRequest("POST", u.String()+"/approve", strings.NewReader(form.Encode()))
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		for k, v := range h {
			req.Header.Set(k, v)
		}
		resp, err := b.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		resp.Body.Close()
		return resp.StatusCode
	}
	for _, c := range []struct {
		name string
		h    map[string]string
	}{
		{"another site", map[string]string{"Origin": "https://evil.example"}},
		{"opaque origin", map[string]string{"Origin": "null"}},
		{"cross-site by Sec-Fetch-Site", map[string]string{"Origin": e.w3.URL, "Sec-Fetch-Site": "cross-site"}},
		{"same-site by Sec-Fetch-Site", map[string]string{"Sec-Fetch-Site": "same-site"}},
	} {
		if st := post(c.h); st != http.StatusForbidden {
			t.Errorf("%s: %d, want 403", c.name, st)
		}
	}
	// The browser's statement wins over a null Origin: the form goes through
	// (a denial redirects back to the client).
	if st := post(map[string]string{"Origin": "null", "Sec-Fetch-Site": "same-origin"}); st == http.StatusForbidden || st >= 500 {
		t.Errorf("same-origin with a null Origin: %d", st)
	}
}
