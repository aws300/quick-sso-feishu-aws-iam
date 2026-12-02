package app_test

// End-to-end tests of the browser mode: an OA without OAuth and without an
// API (a fake JSP-style application), the sign-in page on the OA host, the
// product routes below /_/connector/<product>/ and behind a proxy that strips
// /_/proxy/<customer>, tool calls that run
// in a real headless Chrome, and the session keeper. The tests that need
// Chrome are skipped when no Chrome or Chromium is installed.

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"log/slog"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/http/httputil"
	"net/url"
	"os/exec"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/app"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

// ---------------------------------------------------------------- fake OA

// fakeOA is a JSP-style application: a session cookie, a login redirect, a
// ticket cookie that it rotates on every page and insists on (a client that
// does not keep its cookies in sync is thrown out), pages with forms, and
// alert() for results.
type fakeOA struct {
	srv       *httptest.Server
	mu        sync.Mutex
	sessions  map[string]*oaSession // JSESSIONID -> session
	decisions []string
	hits      map[string]int // path -> authenticated requests
	agents    map[string]bool
	authBase  string
}

type oaSession struct {
	id, name string
	ticket   int
}

func newOA(t *testing.T) *fakeOA {
	o := &fakeOA{sessions: map[string]*oaSession{}, hits: map[string]int{}, agents: map[string]bool{}}
	mux := http.NewServeMux()
	o.srv = httptest.NewServer(mux)
	t.Cleanup(o.srv.Close)
	page := func(w http.ResponseWriter, body string) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		fmt.Fprintf(w, `<!doctype html><html><head><title>OA</title></head><body>%s</body></html>`, body)
	}
	// auth returns the session, or redirects to the login page.
	auth := func(w http.ResponseWriter, r *http.Request) *oaSession {
		o.mu.Lock()
		defer o.mu.Unlock()
		var s *oaSession
		if c, err := r.Cookie("JSESSIONID"); err == nil {
			s = o.sessions[c.Value]
		}
		tk, _ := r.Cookie("OATICKET")
		if s == nil || tk == nil || tk.Value != fmt.Sprint(s.ticket) {
			http.Redirect(w, r, "/login.jsp?returnUrl="+url.QueryEscape(r.URL.Path), http.StatusFound)
			return nil
		}
		s.ticket++
		http.SetCookie(w, &http.Cookie{Name: "OATICKET", Value: fmt.Sprint(s.ticket), Path: "/", HttpOnly: true})
		o.hits[r.URL.Path]++
		o.agents[r.UserAgent()] = true
		return s
	}
	mux.HandleFunc("GET /login.jsp", func(w http.ResponseWriter, r *http.Request) {
		if id := r.URL.Query().Get("as"); id != "" { // the test's stand-in for typing a password
			sid := upstream.Random(12)
			o.mu.Lock()
			o.sessions[sid] = &oaSession{id: id, name: r.URL.Query().Get("name"), ticket: 1}
			o.mu.Unlock()
			http.SetCookie(w, &http.Cookie{Name: "JSESSIONID", Value: sid, Path: "/", HttpOnly: true})
			http.SetCookie(w, &http.Cookie{Name: "OATICKET", Value: "1", Path: "/", HttpOnly: true})
		}
		page(w, `<form><input name="username"><input type="password" name="password"><button>登录</button></form>`)
	})
	// The OA's login entry with a return address, as an OIDC front has: a
	// signed-in browser is sent straight back, another one sees the login.
	// (The auth page shares the OA's host in production; here it listens on
	// another port, so the return address is resolved against o.authBase.)
	mux.HandleFunc("GET /sso/login", func(w http.ResponseWriter, r *http.Request) {
		o.mu.Lock()
		var s *oaSession
		if c, err := r.Cookie("JSESSIONID"); err == nil {
			s = o.sessions[c.Value]
		}
		base := o.authBase
		o.mu.Unlock()
		if s == nil {
			page(w, `<form><input name="username"><input type="password" name="password"><button>登录</button></form>`)
			return
		}
		http.Redirect(w, r, base+r.URL.Query().Get("redirect_uri"), http.StatusFound)
	})
	mux.HandleFunc("GET /portal/index.jsp", func(w http.ResponseWriter, r *http.Request) {
		s := auth(w, r)
		if s == nil {
			return
		}
		page(w, fmt.Sprintf(`<h1>门户</h1><span id="u" data-id="%s">%s</span>
<p id="ls"></p><a href="/todo/list.jsp">我的待办</a><iframe src="/portal/news.jsp"></iframe>
<script>
document.getElementById('ls').textContent = 'theme=' + localStorage.getItem('theme') + ' tab=' + sessionStorage.getItem('tab');
localStorage.setItem('visits', String(Number(localStorage.getItem('visits') || 0) + 1));
</script>`, html.EscapeString(s.id), html.EscapeString(s.name)))
	})
	mux.HandleFunc("GET /portal/news.jsp", func(w http.ResponseWriter, _ *http.Request) { page(w, "公告") })
	mux.HandleFunc("GET /todo/list.jsp", func(w http.ResponseWriter, r *http.Request) {
		if auth(w, r) == nil {
			return
		}
		page(w, `<table><tr><td><a href="/todo/view.jsp?id=T1">T1 差旅报销 ¥3,200</a></td></tr>
<tr><td><a href="/todo/view.jsp?id=T2">T2 采购申请 ¥18,000</a></td></tr></table>`)
	})
	mux.HandleFunc("GET /todo/view.jsp", func(w http.ResponseWriter, r *http.Request) {
		if auth(w, r) == nil {
			return
		}
		id := html.EscapeString(r.URL.Query().Get("id"))
		page(w, fmt.Sprintf(`<h2 id="title">流程 %s</h2><form method="post" action="/todo/submit.jsp">
<input type="hidden" name="id" value="%s"><textarea name="comment" id="comment"></textarea>
<select name="action"><option value="approve">同意</option><option value="reject">驳回</option></select>
<button type="submit" id="go">提交</button></form>`, id, id))
	})
	mux.HandleFunc("POST /todo/submit.jsp", func(w http.ResponseWriter, r *http.Request) {
		s := auth(w, r)
		if s == nil {
			return
		}
		_ = r.ParseForm()
		d := fmt.Sprintf("%s %s %s by %s: %s", r.PostForm.Get("id"), r.PostForm.Get("action"), "ok", s.id, r.PostForm.Get("comment"))
		o.mu.Lock()
		o.decisions = append(o.decisions, d)
		o.mu.Unlock()
		page(w, `<div id="result">`+html.EscapeString(d)+`</div><script>alert('审批成功')</script>`)
	})
	return o
}

func (o *fakeOA) count(path string) int {
	o.mu.Lock()
	defer o.mu.Unlock()
	return o.hits[path]
}

func (o *fakeOA) signOutAll() {
	o.mu.Lock()
	defer o.mu.Unlock()
	o.sessions = map[string]*oaSession{}
}

// ---------------------------------------------------------------- environment

type benv struct {
	t          *testing.T
	oa         *fakeOA
	app        *app.App
	api        *httptest.Server // main port
	w3, fol    *httptest.Server // auth port, as each OA host's /_/mcp/ sees it
	w3b, folb  string           // public bases of the products
	hasChrome  bool
	userAgent  string
	keeperStop context.CancelFunc
}

func chromePath() string {
	for _, n := range []string{"chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "headless-shell"} {
		if p, err := exec.LookPath(n); err == nil {
			return p
		}
	}
	return ""
}

func newBrowserEnv(t *testing.T) *benv {
	t.Helper()
	e := &benv{t: t, oa: newOA(t), userAgent: "Mozilla/5.0 (TestBrowser) Chrome/140.0.0.0"}
	var main, auth http.Handler
	e.api = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { main.ServeHTTP(w, r) }))
	authSrv := func() *httptest.Server {
		s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { auth.ServeHTTP(w, r) }))
		t.Cleanup(s.Close)
		return s
	}
	e.w3, e.fol = authSrv(), authSrv()
	t.Cleanup(e.api.Close)
	chrome := chromePath()
	e.hasChrome = chrome != ""
	folMode := "browser"
	if !e.hasChrome {
		folMode = "http"
	}
	key := base64.StdEncoding.EncodeToString([]byte("0123456789abcdef0123456789abcdef"))
	yml := fmt.Sprintf(`
oauth:
  clients:
    - {clientId: quick-oa-connector, name: Amazon Quick, clientSecretSha256: [%q], redirectUris: [%q]}
    - {clientId: claude-code, name: Claude Code, public: true, redirectUris: [%q]}
    - {clientId: kiro-cli, public: true, redirectUris: [%q]}
    - {clientId: guarded, name: Guarded, public: true, redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"], mcpClients: ["claude-code", "Q DEV*"]}
    - {clientId: guarded-ua, public: true, redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"], userAgents: ["claude-code/*"]}
store: {encryptionKey: %q}
server: {trustedBases: ["http://127.0.0.1:*/_/proxy/*"]}
chrome: {path: %q, noSandbox: true, opTimeout: 30s, stepTimeout: 5s}
products:
  - name: w3
    toolPrefix: w3
    title: W3 门户
    origin: %q
    authUrl: %s/_/mcp/auth
    redirect_uri: "%s/sso/login?redirect_uri=/_/mcp/auth"
    session:
      checkUrl: /portal/index.jsp
      loginUrlPattern: '/login\.jsp(\?|$)'
      maxAge: -1
      identity: {regex: 'data-id="([^"]+)">([^<]*)<'}
      refreshInterval: 5s
    tools:
      - name: approve
        title: 审批流程
        description: Approves or rejects a process.
        params:
          - {name: id, required: true, maxLength: 20}
          - {name: action, required: true, enum: [approve, reject]}
          - {name: comment, maxLength: 200}
        steps:
          - {action: goto, url: "/todo/view.jsp?id={{query .id}}"}
          - {action: fill, selector: "#comment", value: "{{.comment}}"}
          - {action: fill, selector: "select[name=action]", value: "{{.action}}"}
          - {action: click, selector: "#go"}
          - {action: text, selector: "#result", name: result}
          - {action: eval, script: "return {id: {{js .id}}, where: location.pathname}", name: check}
  - name: fol
    origin: %q
    authUrl: %s/portal/_/mcp/auth
    browser: {genericTools: false}
    session:
      checkUrl: /portal/index.jsp
      loginUrlPattern: '/login\.jsp'
      refreshMode: %s
      refreshInterval: 5s
`, sha(quickSecret), quickCB, quickCB, quickCB, key, chrome, e.oa.srv.URL, e.w3.URL, e.oa.srv.URL, e.oa.srv.URL, e.fol.URL, folMode)
	e.oa.authBase = e.w3.URL
	cfg, err := config.Parse([]byte(yml))
	if err != nil {
		t.Fatal(err)
	}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	a, err := app.New(context.Background(), cfg, log, app.Options{})
	if err != nil {
		t.Fatal(err)
	}
	e.app, main, auth = a, a.Handler, a.AuthHandler
	e.w3b, e.folb = e.api.URL+"/_/connector/w3", e.api.URL+"/_/connector/fol"
	for _, p := range a.Products {
		p.Keeper.NoJitter = true
	}
	return e
}

type uaRT struct{ ua string }

func (u uaRT) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("User-Agent", u.ua)
	return http.DefaultTransport.RoundTrip(r)
}

// employee is the browser of an employee: one cookie jar for the OA and the
// connector pages, stopping at the Quick callback.
func (e *benv) employee() *http.Client {
	jar, _ := cookiejar.New(nil)
	return &http.Client{Jar: jar, Transport: uaRT{e.userAgent}, CheckRedirect: func(req *http.Request, _ []*http.Request) error {
		if strings.HasPrefix(req.URL.String(), quickCB) {
			return http.ErrUseLastResponse
		}
		return nil
	}}
}

func (e *benv) oaLogin(b *http.Client, id, name string) {
	e.t.Helper()
	resp, err := b.Get(e.oa.srv.URL + "/login.jsp?as=" + id + "&name=" + url.QueryEscape(name))
	if err != nil {
		e.t.Fatal(err)
	}
	resp.Body.Close()
}

// authPage starts the OAuth flow as Quick does and returns the sign-in page
// on the OA host with its form fields.
func (e *benv) authPage(b *http.Client, base string, p pkce) (*http.Response, string, url.Values) {
	e.t.Helper()
	q := url.Values{"response_type": {"code"}, "client_id": {"quick-oa-connector"}, "redirect_uri": {quickCB},
		"state": {"st-9"}, "code_challenge": {p.challenge}, "code_challenge_method": {"S256"},
		"resource": {base + "/mcp"}, "scope": {"oa.read oa.write"}}
	resp, err := b.Get(base + "/oauth/authorize?" + q.Encode())
	if err != nil {
		e.t.Fatal(err)
	}
	return e.page(b, resp)
}

// page reads a response of the sign-in flow. When the flow stopped at the
// OA's login (the browser has no OA session), it goes on to the auth page as
// the OA would after a login, without logging in.
func (e *benv) page(b *http.Client, resp *http.Response) (*http.Response, string, url.Values) {
	e.t.Helper()
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.Request.URL.Path == "/sso/login" {
		next, err := b.Get(e.oa.authBase + resp.Request.URL.Query().Get("redirect_uri"))
		if err != nil {
			e.t.Fatal(err)
		}
		return e.page(b, next)
	}
	form := url.Values{}
	for _, m := range hiddenRe.FindAllStringSubmatch(string(body), -1) {
		form.Set(m[1], html.UnescapeString(m[2]))
	}
	return resp, string(body), form
}

func (e *benv) approve(b *http.Client, page *http.Response, form url.Values, origin string) *http.Response {
	e.t.Helper()
	u := *page.Request.URL
	u.RawQuery = ""
	req, _ := http.NewRequest("POST", u.String()+"/approve", strings.NewReader(form.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	if origin != "" {
		req.Header.Set("Origin", origin)
	}
	resp, err := b.Do(req)
	if err != nil {
		e.t.Fatal(err)
	}
	return resp
}

// login signs the employee in to the product and returns Quick's tokens.
func (e *benv) login(b *http.Client, base string) (access, refresh string) {
	e.t.Helper()
	p := newPKCE()
	page, body, form := e.authPage(b, base, p)
	if page.StatusCode != 200 || !strings.Contains(body, "允许") {
		e.t.Fatalf("auth page: %d %s", page.StatusCode, body)
	}
	form.Set("action", "allow")
	form.Set("storage", `{"local":{"theme":"dark"},"session":{"tab":"7"}}`)
	resp := e.approve(b, page, form, "http://"+page.Request.URL.Host)
	rb, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	loc, _ := url.Parse(resp.Header.Get("Location"))
	if resp.StatusCode != http.StatusFound || !strings.HasPrefix(loc.String(), quickCB) || loc.Query().Get("state") != "st-9" {
		e.t.Fatalf("after approve: %d %s %s", resp.StatusCode, resp.Header.Get("Location"), rb)
	}
	st, tok := e.tokenAt(base, url.Values{"grant_type": {"authorization_code"}, "code": {loc.Query().Get("code")},
		"redirect_uri": {quickCB}, "code_verifier": {p.verifier}, "resource": {base + "/mcp"}})
	if st != 200 {
		e.t.Fatalf("token: %d %v", st, tok)
	}
	return tok["access_token"].(string), tok["refresh_token"].(string)
}

func (e *benv) tokenAt(base string, form url.Values) (int, map[string]any) {
	req, _ := http.NewRequest("POST", base+"/oauth/token", strings.NewReader(form.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.SetBasicAuth("quick-oa-connector", quickSecret)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		e.t.Fatal(err)
	}
	defer resp.Body.Close()
	var m map[string]any
	_ = json.NewDecoder(resp.Body).Decode(&m)
	return resp.StatusCode, m
}

func mcpAt(t *testing.T, endpoint, tok string) *mcp.ClientSession {
	t.Helper()
	c := mcp.NewClient(&mcp.Implementation{Name: "test-quick", Version: "1"}, nil)
	s, err := c.Connect(context.Background(), &mcp.StreamableClientTransport{Endpoint: endpoint,
		HTTPClient: &http.Client{Transport: bearerRT{tok}}, MaxRetries: -1}, nil)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = s.Close() })
	return s
}

func apiCall(t *testing.T, method, u, tok, body string) (int, map[string]any) {
	t.Helper()
	req, _ := http.NewRequest(method, u, strings.NewReader(body))
	if tok != "" {
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var m map[string]any
	_ = json.NewDecoder(resp.Body).Decode(&m)
	return resp.StatusCode, m
}

// ---------------------------------------------------------------- tests

// Routing below /_/connector/<product>/ and what Quick discovers there.
func TestConnectorRoutingAndDiscovery(t *testing.T) {
	e := newBrowserEnv(t)
	resp, _ := http.Post(e.w3b+"/mcp", "application/json", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`))
	resp.Body.Close()
	ch := resp.Header.Get("WWW-Authenticate")
	if resp.StatusCode != 401 || !strings.Contains(ch, `resource_metadata="`+e.w3b+`/.well-known/oauth-protected-resource/mcp"`) {
		t.Fatalf("401 challenge: %d %q", resp.StatusCode, ch)
	}
	var prm, as map[string]any
	getJSON(t, e.w3b+"/.well-known/oauth-protected-resource/mcp", &prm)
	getJSON(t, e.w3b+"/.well-known/oauth-authorization-server", &as)
	if prm["resource"] != e.w3b+"/mcp" || fmt.Sprint(prm["authorization_servers"]) != "["+e.w3b+"]" || prm["resource_name"] != "W3 门户" {
		t.Fatalf("PRM %v", prm)
	}
	if as["issuer"] != e.w3b || as["token_endpoint"] != e.w3b+"/oauth/token" || as["authorization_endpoint"] != e.w3b+"/oauth/authorize" {
		t.Fatalf("AS metadata %v", as)
	}
	for u, want := range map[string]int{
		e.w3b + "/healthz":  200,
		e.folb + "/healthz": 200,
		e.api.URL + "/.well-known/oauth-authorization-server/_/connector/w3":     200, // RFC 8414 location
		e.api.URL + "/.well-known/openid-configuration/_/connector/w3":           200,
		e.api.URL + "/.well-known/oauth-protected-resource/_/connector/w3/mcp":   200, // RFC 9728 location
		e.api.URL + "/.well-known/oauth-authorization-server/_/connector/hr":     404,
		e.api.URL + "/.well-known/oauth-authorization-server/_/connector/w3/mcp": 404,
		e.api.URL + "/_/connector/hr/healthz":                                    404, // unknown product
		e.api.URL + "/_/connector/healthz":                                       404,
		e.api.URL + "/_/proxy/c1/_/connector/w3/healthz":                         404, // the proxy strips its prefix; the connector does not know it
		e.api.URL + "/mcp": 404, // the OAuth mode is not configured
		e.api.URL + "/.well-known/oauth-authorization-server": 404,
		e.api.URL + "/healthz":                                200,
		e.w3b + "/api/session":                                401,
	} {
		r, err := http.Get(u)
		if err != nil {
			t.Fatal(err)
		}
		r.Body.Close()
		if r.StatusCode != want {
			t.Errorf("GET %s: %d, want %d", u, r.StatusCode, want)
		}
	}
}

// The auth port: only the sign-in page, chosen by Host, refusing what does
// not come from its own form or from a signed-in browser.
func TestAuthPageRefusals(t *testing.T) {
	e := newBrowserEnv(t)
	get := func(u string) (int, string) {
		r, err := http.Get(u)
		if err != nil {
			t.Fatal(err)
		}
		defer r.Body.Close()
		b, _ := io.ReadAll(r.Body)
		return r.StatusCode, string(b)
	}
	if st, _ := get(e.w3.URL + "/_/mcp/healthz"); st != 200 {
		t.Fatalf("healthz %d", st)
	}
	for _, p := range []string{"/", "/_/mcp/", "/_/mcp/api/x", "/_/mcp/resolve", "/oauth/token", "/_/connector/w3/mcp"} {
		if st, _ := get(e.w3.URL + p); st != 404 {
			t.Errorf("auth port serves %s: %d", p, st)
		}
	}
	if st, body := get(e.w3.URL + "/_/mcp/auth?txn=nope"); st != 400 || !strings.Contains(body, "失效") {
		t.Fatalf("unknown txn: %d %s", st, body)
	}
	// A host that is not a product's.
	req, _ := http.NewRequest("GET", e.w3.URL+"/_/mcp/auth?txn=x", nil)
	req.Host = "intranet.example.com"
	if r, _ := http.DefaultClient.Do(req); r.StatusCode != 404 {
		t.Fatalf("unknown host: %d", r.StatusCode)
	}

	// Not signed in to the OA: no session is stored, no code is issued.
	b := e.employee()
	page, body, form := e.authPage(b, e.w3b, newPKCE())
	if page.StatusCode != 200 || !strings.Contains(body, "W3 门户") || !strings.Contains(body, "Amazon Quick") {
		t.Fatalf("auth page: %d %s", page.StatusCode, body)
	}
	if csp := page.Header.Get("Content-Security-Policy"); !strings.Contains(csp, "script-src 'nonce-") || !strings.Contains(csp, "form-action 'self'") {
		t.Fatalf("CSP %q", csp)
	}
	form.Set("action", "allow")
	resp := e.approve(b, page, form, e.w3.URL)
	rb, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 200 || !strings.Contains(string(rb), "尚未登录") || !strings.Contains(string(rb), "../auth?txn=") ||
		!strings.Contains(string(rb), "/sso/login?redirect_uri=/_/mcp/auth%3Ftxn%3D"+form.Get("txn")) ||
		!strings.Contains(string(rb), `target="_blank"`) || !strings.Contains(string(rb), "visibilitychange") {
		t.Fatalf("not signed in: %d %s", resp.StatusCode, rb)
	}
	// The OA's login returns to the auth page without parameters: the pending
	// sign-in comes from the cookie. Another browser has no such cookie.
	if r, _ := b.Get(e.w3.URL + "/_/mcp/auth"); r.StatusCode != 200 {
		t.Fatalf("return from the OA login: %d", r.StatusCode)
	}
	if r, _ := e.employee().Get(e.w3.URL + "/_/mcp/auth"); r.StatusCode != 400 {
		t.Fatalf("auth page without txn in a fresh browser: %d", r.StatusCode)
	}
	// The same transaction can be retried after signing in; a wrong CSRF
	// value, a foreign Origin and the other product's host cannot approve it.
	e.oaLogin(b, "E1001", "Alice Zhang")
	bad := url.Values{"txn": {form.Get("txn")}, "csrf": {"x"}, "action": {"allow"}}
	if r := e.approve(b, page, bad, e.w3.URL); r.StatusCode != 400 {
		t.Fatalf("bad csrf: %d", r.StatusCode)
	}
	if r := e.approve(b, page, form, "https://evil.example"); r.StatusCode != 403 {
		t.Fatalf("foreign origin: %d", r.StatusCode)
	}
	other := *page
	other.Request = &http.Request{URL: &url.URL{Scheme: "http", Host: strings.TrimPrefix(e.fol.URL, "http://"), Path: "/portal/_/mcp/auth"}}
	if r := e.approve(b, &other, form, e.fol.URL); r.StatusCode != 400 {
		t.Fatalf("txn of w3 on fol's host: %d", r.StatusCode)
	}
	// Deny goes back to Quick with access_denied.
	deny := url.Values{"txn": {form.Get("txn")}, "csrf": {form.Get("csrf")}, "action": {"deny"}}
	r := e.approve(b, page, deny, e.w3.URL)
	if loc := r.Header.Get("Location"); r.StatusCode != 302 || !strings.Contains(loc, "error=access_denied") || !strings.Contains(loc, "state=st-9") {
		t.Fatalf("deny: %d %s", r.StatusCode, loc)
	}
	if subs, _ := e.app.Products[0].Pool.Subjects(context.Background()); len(subs) != 0 {
		t.Fatalf("sessions stored: %v", subs)
	}
}

// A sign-in started in one browser cannot be finished by another (login
// CSRF): the callback wants the cookie of the browser that began.
func TestSignInBoundToBrowser(t *testing.T) {
	e := newBrowserEnv(t)
	attacker, victim := e.employee(), e.employee()
	e.oaLogin(victim, "E2002", "Victim")
	page, _, form := e.authPage(attacker, e.w3b, newPKCE())
	form.Set("action", "allow")
	resp := e.approve(victim, page, form, e.w3.URL) // the victim was sent the attacker's link
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 400 || strings.Contains(resp.Header.Get("Location"), "code=") {
		t.Fatalf("victim finished the attacker's sign-in: %d %s", resp.StatusCode, body)
	}
}

// Sign-in with the OA cookies, tokens for Quick, the keeper, sign-out.
// No Chrome is needed: w3 refreshes over plain HTTP.
func TestSessionCaptureKeeperAndSignOut(t *testing.T) {
	e := newBrowserEnv(t)
	ctx := context.Background()
	b := e.employee()
	e.oaLogin(b, "E1001", "Alice Zhang")
	access, refresh := e.login(b, e.w3b)
	w3 := e.app.Products[0]

	st, body := apiCall(t, "GET", e.w3b+"/api/session", access, "")
	if st != 200 || body["signed_in"] != true || body["user"] != "E1001" || body["name"] != "Alice Zhang" {
		t.Fatalf("session: %d %v", st, body)
	}
	if raw, _ := json.Marshal(body); strings.Contains(string(raw), "JSESSIONID") {
		t.Fatalf("session status leaks cookies: %s", raw)
	}
	// The pool holds what the browser sent, and the storage the page posted.
	sess, err := w3.Pool.Load(ctx, "E1001")
	if err != nil || len(sess.Cookies) != 2 /* not the connector's own cookie */ || sess.Local["theme"] != "dark" || sess.Session["tab"] != "7" || sess.UserAgent != e.userAgent {
		t.Fatalf("pooled session: %v %+v", err, sess)
	}
	// The token of w3 is no token of fol, and not of another customer's path.
	if st, _ := apiCall(t, "GET", e.folb+"/api/session", access, ""); st != 401 {
		t.Fatalf("w3 token accepted by fol: %d", st)
	}
	// Refresh works below the prefix too.
	if st, tok := e.tokenAt(e.w3b, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {refresh}}); st != 200 {
		t.Fatalf("refresh: %d %v", st, tok)
	}

	// The keeper: each tick opens the check page once and keeps the rotated
	// ticket; the OA would reject a stale one.
	w3.Keeper.Interval = time.Nanosecond
	before := e.oa.count("/portal/index.jsp")
	for i := 0; i < 3; i++ {
		w3.Keeper.Tick(ctx)
	}
	if got := e.oa.count("/portal/index.jsp") - before; got != 3 {
		t.Fatalf("keeper refreshes: %d, want 3", got)
	}
	if !e.oa.agents[e.userAgent] || len(e.oa.agents) != 1 {
		t.Fatalf("refresh did not use the employee's user agent: %v", e.oa.agents)
	}
	// A session in use is left alone: this is how a running Chrome pauses the keeper.
	unlock, ok := w3.Pool.Lock(ctx, "E1001", false, time.Minute)
	if !ok {
		t.Fatal("lock")
	}
	w3.Keeper.Tick(ctx)
	if got := e.oa.count("/portal/index.jsp") - before; got != 3 {
		t.Fatalf("keeper refreshed a session in use (%d)", got)
	}
	unlock()
	w3.Keeper.Tick(ctx)
	if got := e.oa.count("/portal/index.jsp") - before; got != 4 {
		t.Fatalf("keeper did not resume: %d", got)
	}

	// The OA ends the session: the keeper drops it. Quick's token stays, and
	// the session is renewed through the link the tools hand out.
	e.oa.signOutAll()
	w3.Keeper.Tick(ctx)
	if _, err := w3.Pool.Load(ctx, "E1001"); err == nil {
		t.Fatal("signed-out session kept")
	}
	if st, body := apiCall(t, "GET", e.w3b+"/api/session", access, ""); st != 200 || body["signed_in"] != false {
		t.Fatalf("after sign-out: %d %v", st, body)
	}
	s := mcpAt(t, e.w3b+"/mcp", access)
	r, text := call(t, s, "w3_session", nil)
	link := text[strings.LastIndex(text, "http"):]
	if !r.IsError || !strings.Contains(link, "/_/mcp/auth?reauth=") || strings.Contains(link, "/sso/login") {
		t.Fatalf("no authorization link: %s", text)
	}
	renew := func(b *http.Client, link string) (int, string) {
		resp, err := b.Get(link) // through the OA's login to the auth page
		if err != nil {
			t.Fatal(err)
		}
		page, body, form := e.page(b, resp)
		if page.StatusCode != 200 || !strings.Contains(body, "更新") || form.Get("reauth") == "" {
			t.Fatalf("reauth page: %d %s", page.StatusCode, body)
		}
		form.Set("action", "allow")
		out := e.approve(b, page, form, e.w3.URL)
		ob, _ := io.ReadAll(out.Body)
		out.Body.Close()
		return out.StatusCode, string(ob)
	}
	// Another OA account cannot be put behind this user's token.
	mallory := e.employee()
	e.oaLogin(mallory, "E6666", "Mallory")
	if st, body := renew(mallory, link); st != 403 || !strings.Contains(body, "账号不一致") {
		t.Fatalf("reauth as another user: %d %s", st, body)
	}
	e.oaLogin(b, "E1001", "Alice Zhang")
	if st, body := renew(b, link); st != 200 || !strings.Contains(body, "授权已更新") {
		t.Fatalf("reauth: %d %s", st, body)
	}
	if st, body := apiCall(t, "GET", e.w3b+"/api/session", access, ""); st != 200 || body["signed_in"] != true || body["user"] != "E1001" {
		t.Fatalf("after reauth: %d %v", st, body)
	}
	// The link worked once.
	if resp, _ := b.Get(link); resp != nil {
		if page, _, _ := e.page(b, resp); page.StatusCode != 400 {
			t.Fatalf("reauth link reused: %d", page.StatusCode)
		}
	}
	// DELETE is the full sign-out: session and tokens.
	if st, _ := apiCall(t, "DELETE", e.w3b+"/api/session", access, ""); st != 204 {
		t.Fatalf("forget: %d", st)
	}
	if st, _ := apiCall(t, "GET", e.w3b+"/api/session", access, ""); st != 401 {
		t.Fatalf("token alive after DELETE: %d", st)
	}
}

// Tool calls through a real headless Chrome.
func TestBrowserTools(t *testing.T) {
	e := newBrowserEnv(t)
	if !e.hasChrome {
		t.Skip("no Chrome or Chromium installed")
	}
	ctx := context.Background()
	b := e.employee()
	e.oaLogin(b, "E1001", "Alice Zhang")
	access, _ := e.login(b, e.w3b)
	w3 := e.app.Products[0]
	s := mcpAt(t, e.w3b+"/mcp", access)

	lt, err := s.ListTools(ctx, nil)
	if err != nil {
		t.Fatal(err)
	}
	var names []string
	for _, tl := range lt.Tools {
		names = append(names, tl.Name)
		raw, _ := json.Marshal(tl.InputSchema)
		if !strings.Contains(string(raw), `"type":"object"`) {
			t.Errorf("%s schema: %s", tl.Name, raw)
		}
		if ro := tl.Annotations.ReadOnlyHint; ro != (tl.Name == "w3_session" || tl.Name == "w3_open" || tl.Name == "w3_signin") {
			t.Errorf("%s readOnlyHint %v", tl.Name, ro)
		}
	}
	if got := strings.Join(names, ","); got != "w3_approve,w3_browser,w3_open,w3_session,w3_signin" {
		t.Fatalf("tools: %s", got)
	}

	// Open a page: the user's cookies, storage and user agent are in the browser.
	r, text := call(t, s, "w3_open", map[string]any{"url": "/portal/index.jsp"})
	if r.IsError || !strings.Contains(text, "Alice Zhang") || !strings.Contains(text, "theme=dark tab=7") ||
		!strings.Contains(text, "我的待办: "+e.oa.srv.URL+"/todo/list.jsp") || !strings.Contains(text, "/portal/news.jsp") {
		t.Fatalf("open: %v %s", r.IsError, text)
	}
	if len(e.oa.agents) != 1 {
		t.Fatalf("user agents seen by the OA: %v", e.oa.agents)
	}
	// What the page wrote to localStorage came back to the pool, with the rotated ticket.
	sess, _ := w3.Pool.Load(ctx, "E1001")
	if sess.Local["visits"] != "1" || sess.Local["theme"] != "dark" {
		t.Fatalf("storage not synced: %v", sess.Local)
	}
	for _, c := range sess.Cookies {
		if c.Name == "OATICKET" && (c.Value == "1" || c.Guessed || !c.HTTPOnly) {
			t.Fatalf("cookie not synced from chrome: %+v", c)
		}
	}

	// Free steps: fill a JSP form and submit it; the alert is accepted and reported.
	r, text = call(t, s, "w3_browser", map[string]any{"steps": []map[string]any{
		{"action": "goto", "url": "/todo/view.jsp?id=T1"},
		{"action": "fill", "selector": "#comment", "value": "金额超标，请拆分"},
		{"action": "fill", "selector": "select[name=action]", "value": "reject"},
		{"action": "click", "selector": "#go"},
		{"action": "text", "selector": "#result", "name": "result"},
	}})
	if r.IsError || !strings.Contains(text, "T1 reject ok by E1001: 金额超标，请拆分") || !strings.Contains(text, "审批成功") {
		t.Fatalf("browser: %v %s", r.IsError, text)
	}
	// A configured tool, with its arguments escaped into the steps.
	r, text = call(t, s, "w3_approve", map[string]any{"id": "T2", "action": "approve", "comment": `同意 "加急"`})
	if r.IsError || !strings.Contains(text, `T2 approve ok by E1001: 同意 "加急"`) || !strings.Contains(text, `"where":"/todo/submit.jsp"`) {
		t.Fatalf("configured tool: %v %s", r.IsError, text)
	}
	if r, text = call(t, s, "w3_approve", map[string]any{"id": "T2", "action": "delete"}); !r.IsError || !strings.Contains(text, "one of approve, reject") {
		t.Fatalf("enum not enforced: %s", text)
	}
	if len(e.oa.decisions) != 2 {
		t.Fatalf("decisions: %v", e.oa.decisions)
	}

	// Limits: other hosts, other schemes, scripts from the model, missing elements.
	for name, tc := range map[string]struct {
		steps []map[string]any
		want  string
	}{
		"host":     {[]map[string]any{{"action": "goto", "url": "http://169.254.169.254/latest/meta-data/"}}, "is not allowed"},
		"scheme":   {[]map[string]any{{"action": "goto", "url": "file:///etc/passwd"}}, "only http and https"},
		"eval":     {[]map[string]any{{"action": "goto", "url": "/"}, {"action": "eval", "script": "return document.cookie"}}, "eval steps are not allowed"},
		"selector": {[]map[string]any{{"action": "goto", "url": "/todo/list.jsp"}, {"action": "click", "selector": "#nope"}}, `no element matches "#nope"`},
	} {
		r, text := call(t, s, "w3_browser", map[string]any{"steps": tc.steps})
		if !r.IsError || !strings.Contains(text, tc.want) {
			t.Errorf("%s: %v %s", name, r.IsError, text)
		}
	}
	// A failed step still synced the cookies: the next call works.
	if r, text = call(t, s, "w3_open", map[string]any{"url": "/todo/list.jsp"}); r.IsError || !strings.Contains(text, "T2 采购申请") {
		t.Fatalf("after failed steps: %s", text)
	}

	// While a Chrome holds the session the keeper stays away; afterwards it
	// refreshes with the cookies that Chrome left.
	w3.Keeper.Interval = time.Nanosecond
	before, listed := e.oa.count("/portal/index.jsp"), e.oa.count("/todo/list.jsp")
	done := make(chan string)
	go func() {
		_, text := call(t, s, "w3_browser", map[string]any{"steps": []map[string]any{
			{"action": "goto", "url": "/todo/list.jsp"}, {"action": "wait", "ms": 1500}, {"action": "text"}}})
		done <- text
	}()
	deadline := time.Now().Add(10 * time.Second)
	for e.oa.count("/todo/list.jsp") == listed && time.Now().Before(deadline) { // the operation is on the page
		time.Sleep(20 * time.Millisecond)
	}
	w3.Keeper.Tick(ctx)
	if got := e.oa.count("/portal/index.jsp") - before; got != 0 {
		t.Fatalf("keeper refreshed while chrome was open (%d)", got)
	}
	if text := <-done; !strings.Contains(text, "T1 差旅报销") {
		t.Fatalf("long operation: %s", text)
	}
	w3.Keeper.Tick(ctx)
	if got := e.oa.count("/portal/index.jsp") - before; got != 1 {
		t.Fatalf("keeper after chrome: %d refreshes", got)
	}

	// REST: the same operation without MCP.
	st, body := apiCall(t, "POST", e.w3b+"/api/browser", access,
		`{"steps":[{"action":"goto","url":"/todo/list.jsp"},{"action":"text","selector":"table","name":"todos"}]}`)
	if st != 200 || !strings.Contains(fmt.Sprint(body["outputs"]), "T1 差旅报销") {
		t.Fatalf("REST browser: %d %v", st, body)
	}

	// Signed out at the OA: the tool sees the login page, drops the session
	// and hands out the link to authorize again. The token stays.
	e.oa.signOutAll()
	if r, text = call(t, s, "w3_open", map[string]any{"url": "/todo/list.jsp"}); !r.IsError ||
		!strings.Contains(text, "session has ended") || !strings.Contains(text, "/_/mcp/auth?reauth=") {
		t.Fatalf("signed out: %s", text)
	}
	if _, err := w3.Pool.Load(ctx, "E1001"); err == nil {
		t.Fatal("signed-out session kept")
	}
	st, body = apiCall(t, "POST", e.w3b+"/api/browser", access, `{"steps":[{"action":"goto","url":"/"}]}`)
	if st != 409 || body["error"] != "session_expired" || !strings.Contains(fmt.Sprint(body["authorize_url"]), "reauth") {
		t.Fatalf("REST without session: %d %v", st, body)
	}
	// The model can also ask for the link itself, when a page looks signed out.
	if r, text = call(t, s, "w3_signin", nil); r.IsError || !strings.Contains(text, "/_/mcp/auth?reauth=") {
		t.Fatalf("signin tool: %s", text)
	}
}

// Behind a proxy that strips /_/proxy/<customer> and says so in
// X-Forwarded-Host and X-Forwarded-Prefix, the connector presents itself
// under the proxy's address; the whole sign-in works there and its token is
// bound to that address.
func TestBehindPrefixStrippingProxy(t *testing.T) {
	e := newBrowserEnv(t)
	const prefix = "/_/proxy/customer101"
	target, _ := url.Parse(e.api.URL)
	var proxy *httptest.Server
	proxy = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasPrefix(r.URL.Path, prefix+"/") {
			http.NotFound(w, r)
			return
		}
		rp := httputil.NewSingleHostReverseProxy(target)
		r2 := r.Clone(r.Context())
		r2.URL.Path = strings.TrimPrefix(r.URL.Path, prefix)
		r2.Header.Set("X-Forwarded-Host", strings.TrimPrefix(proxy.URL, "http://"))
		r2.Header.Set("X-Forwarded-Prefix", prefix)
		r2.Host = target.Host
		rp.ServeHTTP(w, r2)
	}))
	t.Cleanup(proxy.Close)
	pub := proxy.URL + prefix + "/_/connector/w3"

	resp, _ := http.Post(pub+"/mcp", "application/json", strings.NewReader(`{}`))
	resp.Body.Close()
	if ch := resp.Header.Get("WWW-Authenticate"); resp.StatusCode != 401 ||
		!strings.Contains(ch, `resource_metadata="`+pub+`/.well-known/oauth-protected-resource/mcp"`) {
		t.Fatalf("challenge behind the proxy: %d %q", resp.StatusCode, ch)
	}
	var as, prm map[string]any
	getJSON(t, pub+"/.well-known/oauth-authorization-server", &as)
	getJSON(t, pub+"/.well-known/oauth-protected-resource/mcp", &prm)
	if as["issuer"] != pub || as["authorization_endpoint"] != pub+"/oauth/authorize" || prm["resource"] != pub+"/mcp" {
		t.Fatalf("metadata behind the proxy: %v %v", as, prm)
	}
	var oidc map[string]any
	getJSON(t, pub+"/.well-known/openid-configuration", &oidc)
	if oidc["issuer"] != pub || oidc["token_endpoint"] != pub+"/oauth/token" {
		t.Fatalf("metadata at the openid-configuration path: %v", oidc)
	}
	// Forwarded headers that match no trusted pattern do not move the address.
	req, _ := http.NewRequest("GET", e.w3b+"/.well-known/oauth-authorization-server", nil)
	req.Header.Set("X-Forwarded-Host", "evil.example")
	req.Header.Set("X-Forwarded-Prefix", "/_/proxy/x")
	r, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	as = nil
	_ = json.NewDecoder(r.Body).Decode(&as)
	r.Body.Close()
	if as["issuer"] != e.w3b {
		t.Fatalf("untrusted forwarded host accepted: %v", as["issuer"])
	}

	b := e.employee()
	e.oaLogin(b, "E1001", "Alice Zhang")
	access, refresh := e.login(b, pub)
	if st, body := apiCall(t, "GET", pub+"/api/session", access, ""); st != 200 || body["user"] != "E1001" {
		t.Fatalf("session through the proxy: %d %v", st, body)
	}
	if st, _ := apiCall(t, "GET", e.w3b+"/api/session", access, ""); st != 401 {
		t.Fatalf("token of the proxy address accepted at the direct address: %d", st)
	}
	if st, tok := e.tokenAt(pub, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {refresh}}); st != 200 {
		t.Fatalf("refresh through the proxy: %d %v", st, tok)
	}
	if st, _ := e.tokenAt(e.w3b, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {refresh}}); st == 200 {
		t.Fatal("refresh token of the proxy address accepted at the direct address")
	}
}

// The second product: sign-in page below a context path, refresh through
// Chrome, only configured tools, no user ID rule.
func TestSecondProductBrowserRefresh(t *testing.T) {
	e := newBrowserEnv(t)
	if !e.hasChrome {
		t.Skip("no Chrome or Chromium installed")
	}
	ctx := context.Background()
	b := e.employee()
	e.oaLogin(b, "E3003", "Carol")
	access, _ := e.login(b, e.folb)
	fol := e.app.Products[1]
	subs, _ := fol.Pool.Subjects(ctx)
	if len(subs) != 1 || !strings.HasPrefix(subs[0], "session-") {
		t.Fatalf("subjects: %v", subs)
	}
	s := mcpAt(t, e.folb+"/mcp", access)
	lt, _ := s.ListTools(ctx, nil)
	if len(lt.Tools) != 2 || lt.Tools[0].Name != "oa_session" || lt.Tools[1].Name != "oa_signin" {
		t.Fatalf("fol tools: %+v", lt.Tools)
	}
	if st, _ := apiCall(t, "POST", e.folb+"/api/browser", access, `{"steps":[{"action":"goto","url":"/"}]}`); st != 403 {
		t.Fatalf("free steps on fol: %d", st)
	}
	fol.Keeper.Interval = time.Nanosecond
	before := e.oa.count("/portal/index.jsp")
	fol.Keeper.Tick(ctx)
	fol.Keeper.Tick(ctx)
	if got := e.oa.count("/portal/index.jsp") - before; got != 2 {
		t.Fatalf("browser refreshes: %d", got)
	}
	if st, body := apiCall(t, "DELETE", e.folb+"/api/session", access, ""); st != 204 {
		t.Fatalf("forget: %d %v", st, body)
	}
	if subs, _ := fol.Pool.Subjects(ctx); len(subs) != 0 {
		t.Fatalf("session kept after DELETE: %v", subs)
	}
}

// The OAuth mode behind the proxy route: with a path in server.publicBaseUrl
// the same routes answer below that path (the proxy forwards it unchanged).
func TestOAuthModeBelowPublicPath(t *testing.T) {
	idp := newIdP(t)
	var h http.Handler
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { h.ServeHTTP(w, r) }))
	t.Cleanup(srv.Close)
	base := srv.URL + "/_/proxy/acme"
	key := base64.StdEncoding.EncodeToString([]byte("0123456789abcdef0123456789abcdef"))
	cfg, err := config.Parse([]byte(fmt.Sprintf(`
server: {publicBaseUrl: %q}
oauth: {clients: [{clientId: q, public: true, redirectUris: [%q]}]}
upstream: {issuer: %q, clientId: up-client, clientSecret: up-secret}
store: {encryptionKey: %q}`, base, quickCB, idp.srv.URL, key)))
	if err != nil {
		t.Fatal(err)
	}
	a, err := app.New(context.Background(), cfg, slog.New(slog.NewTextHandler(io.Discard, nil)), app.Options{})
	if err != nil {
		t.Fatal(err)
	}
	h = a.Handler
	resp, _ := http.Post(base+"/mcp", "application/json", strings.NewReader(`{}`))
	resp.Body.Close()
	if ch := resp.Header.Get("WWW-Authenticate"); resp.StatusCode != 401 ||
		!strings.Contains(ch, `resource_metadata="`+base+`/.well-known/oauth-protected-resource/mcp"`) {
		t.Fatalf("challenge below the prefix: %d %q", resp.StatusCode, ch)
	}
	var as map[string]any
	getJSON(t, base+"/.well-known/oauth-authorization-server", &as)
	if as["issuer"] != base || as["token_endpoint"] != base+"/oauth/token" {
		t.Fatalf("metadata %v", as)
	}
	getJSON(t, srv.URL+"/.well-known/oauth-authorization-server", &as) // the root still answers (a proxy that strips the path)
}
