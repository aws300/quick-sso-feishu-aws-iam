package app_test

// End-to-end tests of the connector as Amazon Quick and a browser use it:
// discovery (401 + RFC 9728), the two OAuth exchanges against a fake OIDC
// provider, consent, tokens, refresh rotation and reuse, and MCP calls made
// with the official Go SDK client. Acceptance cases T1-T5, T12, T13 of the
// design document are covered here.

import (
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"html"
	"io"
	"log/slog"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/app"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

const (
	quickCB     = "https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"
	quickSecret = "quick-secret-for-tests"
)

// ---------------------------------------------------------------- fake upstream IdP

type fakeIdP struct {
	srv          *httptest.Server
	mu           sync.Mutex
	challenges   map[string]string // code -> challenge
	refreshFails bool
	refreshes    int
	expiresIn    int
}

func newIdP(t *testing.T) *fakeIdP {
	f := &fakeIdP{challenges: map[string]string{}, expiresIn: 3600}
	mux := http.NewServeMux()
	f.srv = httptest.NewServer(mux)
	t.Cleanup(f.srv.Close)
	mux.HandleFunc("GET /.well-known/openid-configuration", func(w http.ResponseWriter, _ *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]string{"issuer": f.srv.URL,
			"authorization_endpoint": f.srv.URL + "/authorize", "token_endpoint": f.srv.URL + "/token",
			"userinfo_endpoint": f.srv.URL + "/userinfo"})
	})
	// The user "signs in" at once: back to the connector with a code.
	mux.HandleFunc("GET /authorize", func(w http.ResponseWriter, r *http.Request) {
		q := r.URL.Query()
		if q.Get("code_challenge_method") != "S256" || q.Get("access_type") != "offline" {
			http.Error(w, "bad authorize", 400)
			return
		}
		code := upstream.Random(8)
		f.mu.Lock()
		f.challenges[code] = q.Get("code_challenge")
		f.mu.Unlock()
		http.Redirect(w, r, q.Get("redirect_uri")+"?code="+code+"&state="+url.QueryEscape(q.Get("state")), http.StatusFound)
	})
	mux.HandleFunc("POST /token", func(w http.ResponseWriter, r *http.Request) {
		_ = r.ParseForm()
		f.mu.Lock()
		defer f.mu.Unlock()
		w.Header().Set("Content-Type", "application/json")
		switch r.PostForm.Get("grant_type") {
		case "authorization_code":
			ch, ok := f.challenges[r.PostForm.Get("code")]
			delete(f.challenges, r.PostForm.Get("code"))
			if !ok || upstream.S256(r.PostForm.Get("code_verifier")) != ch || r.PostForm.Get("client_secret") != "up-secret" {
				w.WriteHeader(400)
				_, _ = io.WriteString(w, `{"error":"invalid_grant"}`)
				return
			}
		case "refresh_token":
			f.refreshes++
			if f.refreshFails {
				w.WriteHeader(400)
				_, _ = io.WriteString(w, `{"error":"invalid_grant"}`)
				return
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"access_token": "up-at-" + upstream.Random(6),
			"refresh_token": "up-rt", "expires_in": f.expiresIn, "token_type": "Bearer"})
	})
	mux.HandleFunc("GET /userinfo", func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasPrefix(r.Header.Get("Authorization"), "Bearer up-at-") {
			w.WriteHeader(401)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"sub": "1001", "email": "alice@example.com",
			"email_verified": true, "name": "Alice Example"})
	})
	return f
}

// ---------------------------------------------------------------- connector under test

type env struct {
	t   *testing.T
	idp *fakeIdP
	srv *httptest.Server
	app *app.App
	now time.Time
}

func newEnv(t *testing.T, extra string) *env { return newEnvServer(t, "", extra) }

// newEnvServer adds serverExtra (YAML flow-map entries) to the server section.
func newEnvServer(t *testing.T, serverExtra, extra string) *env {
	t.Helper()
	e := &env{t: t, idp: newIdP(t), now: time.Now()}
	var h http.Handler
	e.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { h.ServeHTTP(w, r) }))
	t.Cleanup(e.srv.Close)
	key := base64.StdEncoding.EncodeToString([]byte("0123456789abcdef0123456789abcdef"))
	yml := fmt.Sprintf(`
server: {publicBaseUrl: %q%s}
oauth:
  clients:
    - {clientId: quick-oa-connector, name: Amazon Quick, clientSecretSha256: [%q], redirectUris: [%q]}
    - {clientId: read-only, name: Reader, public: true, redirectUris: [%q]}
upstream: {issuer: %q, clientId: up-client, clientSecret: up-secret, authParams: {access_type: offline}}
store: {encryptionKey: %q}
%s`, e.srv.URL, serverExtra, sha(quickSecret), quickCB, quickCB, e.idp.srv.URL, key, extra)
	cfg, err := config.Parse([]byte(yml))
	if err != nil {
		t.Fatal(err)
	}
	log := slog.New(slog.NewTextHandler(io.Discard, nil))
	a, err := app.New(context.Background(), cfg, log, app.Options{})
	if err != nil {
		t.Fatal(err)
	}
	a.OAuth.SetClock(func() time.Time { return e.now })
	e.app, h = a, a.Handler
	return e
}

func sha(s string) string {
	h := sha256.Sum256([]byte(s))
	return hex.EncodeToString(h[:])
}

// browser follows redirects inside the connector and the IdP, and stops at
// the Quick callback (which a real browser would open in Quick).
func (e *env) browser() *http.Client {
	jar, _ := cookiejar.New(nil)
	return &http.Client{Jar: jar, CheckRedirect: func(req *http.Request, _ []*http.Request) error {
		if strings.HasPrefix(req.URL.String(), quickCB) {
			return http.ErrUseLastResponse
		}
		return nil
	}}
}

type pkce struct{ verifier, challenge string }

func newPKCE() pkce {
	v := upstream.Random(40)
	return pkce{v, upstream.S256(v)}
}

func (e *env) authorizeURL(client string, p pkce, scope string) string {
	q := url.Values{"response_type": {"code"}, "client_id": {client}, "redirect_uri": {quickCB},
		"state": {"st-123"}, "code_challenge": {p.challenge}, "code_challenge_method": {"S256"},
		"resource": {e.srv.URL + "/mcp"}, "scope": {scope}}
	return e.srv.URL + "/oauth/authorize?" + q.Encode()
}

var hiddenRe = regexp.MustCompile(`name="(txn|reauth|csrf)" value="([^"]+)"`)

// signIn runs authorize -> IdP -> callback -> consent and returns the code.
func (e *env) signIn(b *http.Client, client string, p pkce, scope, action string) url.Values {
	e.t.Helper()
	resp, err := b.Get(e.authorizeURL(client, p, scope))
	if err != nil {
		e.t.Fatal(err)
	}
	body, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if resp.StatusCode != 200 || !strings.Contains(string(body), "Allow") {
		e.t.Fatalf("consent page expected, got %d %s", resp.StatusCode, body)
	}
	// CSP form-action covers the redirect after the form: Chrome blocks the
	// 302 to Quick unless its origin is listed (found in a real browser).
	if csp := resp.Header.Get("Content-Security-Policy"); !strings.Contains(csp, "form-action 'self' https://us-east-1.quicksight.aws.amazon.com") {
		e.t.Fatalf("consent CSP: %q", csp)
	}
	form := url.Values{"action": {action}}
	for _, m := range hiddenRe.FindAllStringSubmatch(string(body), -1) {
		form.Set(m[1], html.UnescapeString(m[2]))
	}
	resp, err = b.PostForm(e.srv.URL+"/oauth/consent", form)
	if err != nil {
		e.t.Fatal(err)
	}
	resp.Body.Close()
	if resp.StatusCode != http.StatusFound {
		e.t.Fatalf("consent: want 302, got %d", resp.StatusCode)
	}
	loc, _ := url.Parse(resp.Header.Get("Location"))
	if !strings.HasPrefix(loc.String(), quickCB) {
		e.t.Fatalf("redirect to %s", loc)
	}
	return loc.Query()
}

func (e *env) token(form url.Values, basic bool) (int, map[string]any) {
	e.t.Helper()
	req, _ := http.NewRequest("POST", e.srv.URL+"/oauth/token", strings.NewReader(form.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	if basic {
		req.SetBasicAuth("quick-oa-connector", quickSecret)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		e.t.Fatal(err)
	}
	defer resp.Body.Close()
	var m map[string]any
	_ = json.NewDecoder(resp.Body).Decode(&m)
	return resp.StatusCode, m
}

func (e *env) codeGrant(code string, p pkce) (int, map[string]any) {
	return e.token(url.Values{"grant_type": {"authorization_code"}, "code": {code}, "redirect_uri": {quickCB},
		"code_verifier": {p.verifier}, "resource": {e.srv.URL + "/mcp"}}, true)
}

// fullLogin returns access and refresh tokens for alice with all scopes.
func (e *env) fullLogin() (string, string) {
	p := newPKCE()
	q := e.signIn(e.browser(), "quick-oa-connector", p, "oa.read oa.write", "allow")
	st, tok := e.codeGrant(q.Get("code"), p)
	if st != 200 {
		e.t.Fatalf("token: %d %v", st, tok)
	}
	return tok["access_token"].(string), tok["refresh_token"].(string)
}

type bearerRT struct{ tok string }

func (b bearerRT) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+b.tok)
	return http.DefaultTransport.RoundTrip(r)
}

func (e *env) mcp(tok string) *mcp.ClientSession {
	e.t.Helper()
	c := mcp.NewClient(&mcp.Implementation{Name: "test-quick", Version: "1"}, nil)
	s, err := c.Connect(context.Background(), &mcp.StreamableClientTransport{Endpoint: e.srv.URL + "/mcp",
		HTTPClient: &http.Client{Transport: bearerRT{tok}}, MaxRetries: -1}, nil)
	if err != nil {
		e.t.Fatal(err)
	}
	e.t.Cleanup(func() { _ = s.Close() })
	return s
}

func call(t *testing.T, s *mcp.ClientSession, name string, args map[string]any) (*mcp.CallToolResult, string) {
	t.Helper()
	r, err := s.CallTool(context.Background(), &mcp.CallToolParams{Name: name, Arguments: args})
	if err != nil {
		t.Fatal(err)
	}
	var b strings.Builder
	for _, c := range r.Content {
		if tc, ok := c.(*mcp.TextContent); ok {
			b.WriteString(tc.Text)
		}
	}
	return r, b.String()
}

// ---------------------------------------------------------------- tests

// T1 + metadata: what Quick reads before it knows anything.
func TestDiscovery(t *testing.T) {
	e := newEnv(t, "")
	resp, _ := http.Post(e.srv.URL+"/mcp", "application/json", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}`))
	resp.Body.Close()
	ch := resp.Header.Get("WWW-Authenticate")
	if resp.StatusCode != 401 || !strings.Contains(ch, `resource_metadata="`+e.srv.URL+`/.well-known/oauth-protected-resource/mcp"`) ||
		!strings.Contains(ch, `scope="oa.read oa.write"`) {
		t.Fatalf("401 challenge: %d %q", resp.StatusCode, ch)
	}
	var prm, as map[string]any
	getJSON(t, e.srv.URL+"/.well-known/oauth-protected-resource/mcp", &prm)
	getJSON(t, e.srv.URL+"/.well-known/oauth-authorization-server", &as)
	if prm["resource"] != e.srv.URL+"/mcp" || fmt.Sprint(prm["authorization_servers"]) != "["+e.srv.URL+"]" ||
		fmt.Sprint(prm["scopes_supported"]) != "[oa.read oa.write]" {
		t.Fatalf("PRM %v", prm)
	}
	if as["issuer"] != e.srv.URL || fmt.Sprint(as["code_challenge_methods_supported"]) != "[S256]" ||
		as["registration_endpoint"] != nil {
		t.Fatalf("AS metadata %v", as)
	}
}

func getJSON(t *testing.T, u string, v any) {
	t.Helper()
	resp, err := http.Get(u)
	if err != nil || resp.StatusCode != 200 {
		t.Fatalf("GET %s: %v %v", u, err, resp)
	}
	defer resp.Body.Close()
	_ = json.NewDecoder(resp.Body).Decode(v)
}

// The whole Quick flow and the tools, through the official SDK client.
func TestFullFlowAndTools(t *testing.T) {
	e := newEnv(t, "")
	p := newPKCE()
	q := e.signIn(e.browser(), "quick-oa-connector", p, "oa.read oa.write", "allow")
	if q.Get("state") != "st-123" || q.Get("code") == "" || q.Get("iss") != e.srv.URL {
		t.Fatalf("callback query %v", q)
	}
	st, tok := e.codeGrant(q.Get("code"), p)
	if st != 200 || tok["token_type"] != "Bearer" || tok["scope"] != "oa.read oa.write" || tok["expires_in"].(float64) != 3600 {
		t.Fatalf("token %d %v", st, tok)
	}
	s := e.mcp(tok["access_token"].(string))
	list, err := s.ListTools(context.Background(), nil)
	if err != nil {
		t.Fatal(err)
	}
	ro := map[string]bool{}
	for _, tl := range list.Tools {
		ro[tl.Name] = tl.Annotations.ReadOnlyHint
		schema, _ := json.Marshal(tl.InputSchema)
		if strings.Contains(string(schema), `"required":true`) {
			t.Fatalf("%s: draft-3 style required", tl.Name)
		}
	}
	want := map[string]bool{"oa_whoami": true, "oa_list_todos": true, "oa_get_flow": true, "oa_search_flows": true,
		"oa_search_contacts": true, "oa_approve": false, "oa_create_leave": false}
	if fmt.Sprint(ro) != fmt.Sprint(want) {
		t.Fatalf("tools/readOnlyHint: %v", ro)
	}

	_, text := call(t, s, "oa_whoami", nil)
	if !strings.Contains(text, "Alice Example") || !strings.Contains(text, "alice@example.com") {
		t.Fatalf("whoami: %s", text)
	}
	r, text := call(t, s, "oa_list_todos", map[string]any{"page_size": 2})
	if r.IsError || !strings.Contains(text, "2 OA to-do(s)") || !strings.Contains(text, "cursor 2") {
		t.Fatalf("list: %s", text)
	}
	_, text = call(t, s, "oa_get_flow", map[string]any{"flow_id": "WF-1002"})
	if !strings.Contains(text, "laptops") {
		t.Fatalf("get: %s", text)
	}
	args := map[string]any{"flow_id": "WF-1001", "action": "approve", "comment": "OK", "idempotency_key": "k1"}
	r, text = call(t, s, "oa_approve", args)
	if r.IsError || !strings.Contains(text, "status now approved") {
		t.Fatalf("approve: %s", text)
	}
	r, text = call(t, s, "oa_approve", args) // same key: replayed, not executed again
	if r.IsError || !strings.Contains(text, "Already done") {
		t.Fatalf("idempotent replay: %s", text)
	}
	delete(args, "idempotency_key")
	r, text = call(t, s, "oa_approve", args) // without key: the OA refuses (not pending any more)
	if !r.IsError || !strings.Contains(text, "not pending") {
		t.Fatalf("second approve: %s", text)
	}
	r, text = call(t, s, "oa_create_leave", map[string]any{"type": "annual", "start": "2027-01-04", "end": "2027-01-06", "reason": "trip"})
	if r.IsError || !strings.Contains(text, "WF-1006") {
		t.Fatalf("leave: %s", text)
	}
	r, text = call(t, s, "oa_create_leave", map[string]any{"type": "annual", "start": "4 Jan", "end": "2027-01-06"})
	if !r.IsError || !strings.Contains(text, "YYYY-MM-DD") {
		t.Fatalf("leave validation: %s", text)
	}
}

// T2: an unregistered redirect_uri is refused without redirecting.
func TestAuthorizeRejectsUnknownRedirect(t *testing.T) {
	e := newEnv(t, "")
	u := strings.Replace(e.authorizeURL("quick-oa-connector", newPKCE(), ""), url.QueryEscape(quickCB), url.QueryEscape("https://evil.example/cb"), 1)
	resp, _ := e.browser().Get(u)
	resp.Body.Close()
	if resp.StatusCode != 400 || resp.Request.URL.Host != strings.TrimPrefix(e.srv.URL, "http://") {
		t.Fatalf("want 400 on the connector, got %d at %s", resp.StatusCode, resp.Request.URL)
	}
	// No PKCE: back to the client with an error.
	q := url.Values{"response_type": {"code"}, "client_id": {"quick-oa-connector"}, "redirect_uri": {quickCB}, "state": {"s"}}
	resp, _ = e.browser().Get(e.srv.URL + "/oauth/authorize?" + q.Encode())
	resp.Body.Close()
	if resp.StatusCode != 302 || !strings.Contains(resp.Header.Get("Location"), "error=invalid_request") {
		t.Fatalf("no PKCE: %d %s", resp.StatusCode, resp.Header.Get("Location"))
	}
	// Another resource: invalid_target.
	q.Set("code_challenge", newPKCE().challenge)
	q.Set("code_challenge_method", "S256")
	q.Set("resource", "https://other.example/mcp")
	resp, _ = e.browser().Get(e.srv.URL + "/oauth/authorize?" + q.Encode())
	resp.Body.Close()
	if !strings.Contains(resp.Header.Get("Location"), "error=invalid_target") {
		t.Fatalf("resource: %s", resp.Header.Get("Location"))
	}
}

// T3, T4 and client authentication.
func TestCodeExchangeRules(t *testing.T) {
	e := newEnv(t, "")
	p := newPKCE()
	code := e.signIn(e.browser(), "quick-oa-connector", p, "", "allow").Get("code")
	if st, m := e.codeGrant(code, newPKCE()); st != 400 || m["error"] != "invalid_grant" {
		t.Fatalf("wrong verifier: %d %v", st, m)
	}
	// The code was consumed by the failed attempt: single use even on failure.
	if st, _ := e.codeGrant(code, p); st != 400 {
		t.Fatalf("code reuse after failure: %d", st)
	}
	p = newPKCE()
	code = e.signIn(e.browser(), "quick-oa-connector", p, "", "allow").Get("code")
	if st, m := e.token(url.Values{"grant_type": {"authorization_code"}, "code": {code}, "redirect_uri": {quickCB},
		"code_verifier": {p.verifier}, "client_id": {"quick-oa-connector"}, "client_secret": {"wrong"}}, false); st != 401 || m["error"] != "invalid_client" {
		t.Fatalf("bad secret: %d %v", st, m)
	}
	if st, _ := e.codeGrant(code, p); st != 200 { // the failed client auth did not consume the code
		t.Fatalf("good exchange: %d", st)
	}
	if st, m := e.codeGrant(code, p); st != 400 || m["error"] != "invalid_grant" {
		t.Fatalf("T4 code used twice: %d %v", st, m)
	}
	// client_secret_post works too.
	p = newPKCE()
	code = e.signIn(e.browser(), "quick-oa-connector", p, "", "allow").Get("code")
	if st, _ := e.token(url.Values{"grant_type": {"authorization_code"}, "code": {code}, "redirect_uri": {quickCB},
		"code_verifier": {p.verifier}, "client_id": {"quick-oa-connector"}, "client_secret": {quickSecret}}, false); st != 200 {
		t.Fatalf("client_secret_post: %d", st)
	}
}

// T5: refresh rotation, a retry within the grace period, reuse after it.
func TestRefreshRotationAndReuse(t *testing.T) {
	e := newEnv(t, "")
	at, rt := e.fullLogin()
	refresh := func(r string) (int, map[string]any) {
		return e.token(url.Values{"grant_type": {"refresh_token"}, "refresh_token": {r}}, true)
	}
	st, m := refresh(rt)
	if st != 200 || m["refresh_token"] == rt {
		t.Fatalf("rotation: %d %v", st, m)
	}
	rt2 := m["refresh_token"].(string)
	if st, _ := refresh(rt); st != 200 { // retry within the grace period
		t.Fatalf("grace retry: %d", st)
	}
	e.now = e.now.Add(2 * time.Minute)
	if st, m := refresh(rt); st != 400 || m["error"] != "invalid_grant" {
		t.Fatalf("reuse after grace: %d %v", st, m)
	}
	// The whole family is revoked: the rotated token and the access tokens too.
	if st, _ := refresh(rt2); st != 400 {
		t.Fatalf("family not revoked: %d", st)
	}
	resp := mcpPost(t, e, at)
	if resp.StatusCode != 401 {
		t.Fatalf("access token of revoked family: %d", resp.StatusCode)
	}
}

func mcpPost(t *testing.T, e *env, tok string) *http.Response {
	t.Helper()
	req, _ := http.NewRequest("POST", e.srv.URL+"/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/list"}`))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("Authorization", "Bearer "+tok)
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	resp.Body.Close()
	return resp
}

// Access tokens expire.
func TestAccessTokenExpiry(t *testing.T) {
	e := newEnv(t, "")
	at, _ := e.fullLogin()
	if mcpPost(t, e, at).StatusCode != 200 {
		t.Fatal("fresh token refused")
	}
	e.now = e.now.Add(61 * time.Minute)
	if mcpPost(t, e, at).StatusCode != 401 {
		t.Fatal("expired token accepted")
	}
}

// T12: the upstream refuses the refresh: the tool asks to sign in again and
// every token of the user is revoked.
func TestUpstreamInvalidGrantRevokesUser(t *testing.T) {
	e := newEnv(t, "")
	e.idp.expiresIn = 30 // already "about to expire": the next use refreshes
	at, rt := e.fullLogin()
	e.idp.refreshFails = true
	r, text := call(t, e.mcp(at), "oa_whoami", nil)
	if !r.IsError || !strings.Contains(text, "Sign in again") {
		t.Fatalf("whoami after invalid_grant: %s", text)
	}
	if e.idp.refreshes != 1 {
		t.Fatalf("refreshes %d", e.idp.refreshes)
	}
	e.now = e.now.Add(time.Millisecond)
	if mcpPost(t, e, at).StatusCode != 401 {
		t.Fatal("access token still valid after revocation")
	}
	if st, _ := e.token(url.Values{"grant_type": {"refresh_token"}, "refresh_token": {rt}}, true); st != 400 {
		t.Fatal("refresh token still valid after revocation")
	}
	// Signing in again works.
	at2, _ := e.fullLogin()
	e.idp.refreshFails = false
	if r, text := call(t, e.mcp(at2), "oa_whoami", nil); r.IsError {
		t.Fatalf("after re-login: %s", text)
	}
}

// Upstream refresh succeeds transparently when the upstream token expires.
func TestUpstreamRefresh(t *testing.T) {
	e := newEnv(t, "")
	e.idp.expiresIn = 30
	at, _ := e.fullLogin()
	if r, text := call(t, e.mcp(at), "oa_whoami", nil); r.IsError {
		t.Fatal(text)
	}
	if e.idp.refreshes != 1 {
		t.Fatalf("refreshes %d", e.idp.refreshes)
	}
}

// Scopes limit the tool list; consent can be denied; the browser binding holds.
func TestScopesConsentAndBrowserBinding(t *testing.T) {
	e := newEnv(t, "")
	p := newPKCE()
	q := e.signIn(e.browser(), "read-only", p, "oa.read unknown.scope", "allow")
	st, tok := e.token(url.Values{"grant_type": {"authorization_code"}, "code": {q.Get("code")}, "redirect_uri": {quickCB},
		"code_verifier": {p.verifier}, "client_id": {"read-only"}}, false)
	if st != 200 || tok["scope"] != "oa.read" {
		t.Fatalf("public client token: %d %v", st, tok)
	}
	list, _ := e.mcp(tok["access_token"].(string)).ListTools(context.Background(), nil)
	for _, tl := range list.Tools {
		if !tl.Annotations.ReadOnlyHint {
			t.Fatalf("write tool %s visible with oa.read only", tl.Name)
		}
	}
	if q := e.signIn(e.browser(), "quick-oa-connector", newPKCE(), "", "deny"); q.Get("error") != "access_denied" || q.Get("state") != "st-123" {
		t.Fatalf("deny: %v", q)
	}
	// The callback in a browser that did not start the sign-in is refused.
	b1 := e.browser()
	b1.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	resp, _ := b1.Get(e.authorizeURL("quick-oa-connector", newPKCE(), ""))
	resp.Body.Close()
	resp, _ = b1.Get(resp.Header.Get("Location")) // IdP
	resp.Body.Close()
	resp, _ = http.Get(resp.Header.Get("Location")) // callback without the cookie
	resp.Body.Close()
	if resp.StatusCode != 400 {
		t.Fatalf("callback without the browser cookie: %d", resp.StatusCode)
	}
}

// DNS-rebinding protection and non-POST methods.
func TestOriginAndMethods(t *testing.T) {
	e := newEnv(t, "")
	at, _ := e.fullLogin()
	req, _ := http.NewRequest("POST", e.srv.URL+"/mcp", strings.NewReader(`{}`))
	req.Header.Set("Origin", "https://evil.example")
	req.Header.Set("Authorization", "Bearer "+at)
	resp, _ := http.DefaultClient.Do(req)
	resp.Body.Close()
	if resp.StatusCode != 403 {
		t.Fatalf("foreign Origin: %d", resp.StatusCode)
	}
	req, _ = http.NewRequest("GET", e.srv.URL+"/mcp", nil)
	req.Header.Set("Authorization", "Bearer "+at)
	req.Header.Set("Accept", "text/event-stream")
	resp, _ = http.DefaultClient.Do(req)
	resp.Body.Close()
	if resp.StatusCode != 405 {
		t.Fatalf("GET /mcp in stateless mode: %d", resp.StatusCode)
	}
}

// Behind CloudFront + OAC the token arrives in x-mcp-authorization.
func TestAlternativeAuthHeader(t *testing.T) {
	e2 := newEnvServer(t, ", authHeaders: [x-mcp-authorization, Authorization]", "")
	at, _ := e2.fullLogin()
	req, _ := http.NewRequest("POST", e2.srv.URL+"/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/list"}`))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	req.Header.Set("X-Mcp-Authorization", "Bearer "+at)
	req.Header.Set("Authorization", "AWS4-HMAC-SHA256 Credential=...") // what OAC puts there
	resp, _ := http.DefaultClient.Do(req)
	resp.Body.Close()
	if resp.StatusCode != 200 {
		t.Fatalf("x-mcp-authorization: %d", resp.StatusCode)
	}
}
