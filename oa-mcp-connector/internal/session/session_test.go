package session

import (
	"context"
	"net/http"
	"net/http/httptest"
	"net/url"
	"testing"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

func mustURL(s string) *url.URL {
	u, err := url.Parse(s)
	if err != nil {
		panic(err)
	}
	return u
}

func TestFromHeaderScopeAndAllowlist(t *testing.T) {
	origin := mustURL("https://w3.example.com")
	got := FromHeader("JSESSIONID=abc; theme=dark; SSO=xyz", origin, "", []string{"JSESSIONID", "SSO"})
	if len(got) != 2 || got[0].Domain != "w3.example.com" || got[0].Path != "/" || !got[0].Secure || !got[0].Guessed || got[1].Name != "SSO" {
		t.Fatalf("%+v", got)
	}
	if got := FromHeader("SSO=xyz", origin, ".example.com", nil); got[0].Domain != ".example.com" {
		t.Fatalf("%+v", got)
	}
}

func TestMergeAndHeader(t *testing.T) {
	now := time.Now()
	pool := []Cookie{
		{Name: "JSESSIONID", Value: "old", Domain: "w3.example.com", Path: "/", Expires: -1, Guessed: true},
		{Name: "SSO", Value: "s1", Domain: ".example.com", Path: "/", Expires: -1},
		{Name: "gone", Value: "x", Domain: "w3.example.com", Path: "/", Expires: -1},
	}
	pool = Merge(pool, []Cookie{
		// The real cookie has a narrower path: it replaces the guessed one.
		{Name: "JSESSIONID", Value: "new", Domain: "w3.example.com", Path: "/portal", Expires: -1, HTTPOnly: true},
		{Name: "SSO", Value: "s2", Domain: ".example.com", Path: "/", Expires: float64(now.Add(time.Hour).Unix())},
		{Name: "gone", Value: "", Domain: "w3.example.com", Path: "/", Expires: 0}, // deleted by the server
	}, now)
	if len(pool) != 2 {
		t.Fatalf("%+v", pool)
	}
	for u, want := range map[string]string{
		"https://w3.example.com/portal/index.jsp": "JSESSIONID=new; SSO=s2", // longer path first
		"https://w3.example.com/other":            "SSO=s2",
		"https://w3.example.com/portalx":          "SSO=s2", // /portal does not cover /portalx
		"https://fol.example.com/":                "SSO=s2", // domain cookie
		"https://example.org/":                    "",
		"https://evilexample.com/":                "",
	} {
		if got := Header(pool, mustURL(u), now); got != want {
			t.Errorf("%s: %q, want %q", u, got, want)
		}
	}
	// Expired cookies leave on their own.
	if left := Merge(pool, nil, now.Add(2*time.Hour)); len(left) != 1 || left[0].Name != "JSESSIONID" {
		t.Fatalf("%+v", left)
	}
	// Secure cookies are not sent over plain http, except to loopback.
	sec := []Cookie{{Name: "a", Value: "1", Domain: "w3.example.com", Path: "/", Expires: -1, Secure: true}}
	if Header(sec, mustURL("http://w3.example.com/"), now) != "" {
		t.Fatal("secure cookie sent over http")
	}
}

func TestFromResponseScoping(t *testing.T) {
	h := http.Header{}
	h.Add("Set-Cookie", "a=1") // host-only, default path
	h.Add("Set-Cookie", "b=2; Domain=example.com; Path=/; HttpOnly; Secure; SameSite=Lax")
	h.Add("Set-Cookie", "c=3; Domain=other.com") // not allowed for this host
	h.Add("Set-Cookie", "d=4; Max-Age=0")        // a deletion
	got := FromResponse(mustURL("https://w3.example.com/app/login.jsp"), &http.Response{Header: h})
	if len(got) != 3 {
		t.Fatalf("%+v", got)
	}
	if a := got[0]; a.Domain != "w3.example.com" || a.Path != "/app" || a.Expires != -1 {
		t.Fatalf("a: %+v", a)
	}
	if b := got[1]; b.Domain != ".example.com" || !b.HTTPOnly || !b.Secure || b.SameSite != "Lax" {
		t.Fatalf("b: %+v", b)
	}
	if d := got[2]; d.Name != "d" || d.Expires != 0 {
		t.Fatalf("d: %+v", d)
	}
}

func product(origin string) config.Product {
	return config.Product{Name: "w3", Origin: origin, Session: config.SessionOptions{CheckURL: "/home.jsp",
		LoginURLPattern: `/login\.jsp`, LoggedInPattern: "欢迎", Identity: config.Identity{Regex: `工号：(\w+)\s+姓名：(\S+)<`}}}
}

// The HTTP refresher follows redirects itself, sends the right cookies on
// each hop, keeps what the OA sets, and reads GBK pages.
func TestHTTPRefresher(t *testing.T) {
	gbk := []byte{0xbb, 0xb6, 0xd3, 0xad} // 欢迎
	mux := http.NewServeMux()
	srv := httptest.NewServer(mux)
	defer srv.Close()
	mux.HandleFunc("/home.jsp", func(w http.ResponseWriter, r *http.Request) {
		if c, err := r.Cookie("JSESSIONID"); err != nil || c.Value != "s1" {
			http.Redirect(w, r, "/login.jsp", http.StatusFound)
			return
		}
		if _, err := r.Cookie("hop"); err != nil {
			http.SetCookie(w, &http.Cookie{Name: "hop", Value: "1", Path: "/"})
			http.Redirect(w, r, "/home.jsp", http.StatusFound) // a cookie check, as SSO filters do
			return
		}
		http.SetCookie(w, &http.Cookie{Name: "JSESSIONID", Value: "s1", Path: "/", HttpOnly: true})
		w.Header().Set("Content-Type", "text/html; charset=GBK")
		_, _ = w.Write(append(append([]byte("<p>"), gbk...), []byte{0xa3, 0xac, 0xb9, 0xa4, 0xba, 0xc5, 0xa3, 0xba, 'E', '7', ' ',
			0xd0, 0xd5, 0xc3, 0xfb, 0xa3, 0xba, 0xd5, 0xc5, 0xc8, 0xfd, '<', '/', 'p', '>'}...)) // ，工号：E7 姓名：张三
	})
	rules, err := NewRules(product(srv.URL))
	if err != nil {
		t.Fatal(err)
	}
	ref := &HTTPRefresher{Rules: rules}
	st := &State{Cookies: FromHeader("JSESSIONID=s1", mustURL(srv.URL), "", nil), UserAgent: "UA/1"}
	chk, err := ref.Refresh(context.Background(), st)
	if err != nil {
		t.Fatal(err)
	}
	if in, err := rules.SignedIn(chk); !in || err != nil {
		t.Fatalf("signed in: %v %v %+v", in, err, chk)
	}
	if sub, name := rules.Identity(st, chk); sub != "E7" || name != "张三" {
		t.Fatalf("identity %q %q", sub, name)
	}
	if len(st.Cookies) != 2 || st.Cookies[1].Guessed || !st.Cookies[1].HTTPOnly { // hop + the real JSESSIONID
		t.Fatalf("cookies %+v", st.Cookies)
	}
	// A dead session ends at the login page, which is not even loaded.
	dead := &State{Cookies: FromHeader("JSESSIONID=nope", mustURL(srv.URL), "", nil)}
	chk, err = ref.Refresh(context.Background(), dead)
	if in, _ := rules.SignedIn(chk); err != nil || in {
		t.Fatalf("dead session: %v %+v", err, chk)
	}
	// A server error is no verdict.
	if _, err := rules.SignedIn(Check{URL: srv.URL + "/home.jsp", Status: 503}); err == nil {
		t.Fatal("503 judged")
	}
}

func TestPoolSealLockAndExpiry(t *testing.T) {
	ctx := context.Background()
	kv := store.NewMemory()
	defer kv.Close()
	s, _ := seal.New([]byte("0123456789abcdef0123456789abcdef"))
	w3 := NewPool(store.WithPrefix(kv, "p|w3|"), s, "w3", time.Hour)
	fol := NewPool(store.WithPrefix(kv, "p|fol|"), s, "fol", time.Hour)
	st := &State{Subject: "E1", Created: time.Now(), Cookies: []Cookie{{Name: "JSESSIONID", Value: "secret-value"}}}
	if err := w3.Save(ctx, st); err != nil {
		t.Fatal(err)
	}
	raw, _ := kv.Get(ctx, "p|w3|sess#E1")
	if len(raw) == 0 || string(raw) == "" || containsBytes(raw, "secret-value") {
		t.Fatal("session stored in clear")
	}
	if got, err := w3.Load(ctx, "E1"); err != nil || got.Cookies[0].Value != "secret-value" {
		t.Fatalf("%v %+v", err, got)
	}
	// A record copied to another product or user does not open.
	_ = kv.Set(ctx, "p|fol|sess#E1", raw, time.Hour)
	_ = kv.Set(ctx, "p|w3|sess#E2", raw, time.Hour)
	if _, err := fol.Load(ctx, "E1"); err == nil {
		t.Fatal("opened under another product")
	}
	if _, err := w3.Load(ctx, "E2"); err == nil {
		t.Fatal("opened under another subject")
	}
	if subs, _ := w3.Subjects(ctx); len(subs) != 2 {
		t.Fatalf("subjects %v", subs)
	}
	unlock, ok := w3.Lock(ctx, "E1", false, time.Minute)
	if !ok {
		t.Fatal("lock")
	}
	if _, ok := w3.Lock(ctx, "E1", false, time.Minute); ok {
		t.Fatal("locked twice")
	}
	if u2, ok := fol.Lock(ctx, "E1", false, time.Minute); !ok { // per product
		t.Fatal("lock shared between products")
	} else {
		u2()
	}
	wctx, cancel := context.WithTimeout(ctx, 150*time.Millisecond)
	defer cancel()
	if _, ok := w3.Lock(wctx, "E1", true, time.Minute); ok {
		t.Fatal("waiting lock got through")
	}
	unlock()
	if u3, ok := w3.Lock(ctx, "E1", true, time.Minute); !ok {
		t.Fatal("lock after unlock")
	} else {
		u3()
	}
	st.Created = time.Now().Add(-2 * time.Hour)
	if err := w3.Save(ctx, st); err != ErrExpired {
		t.Fatalf("expired session saved: %v", err)
	}
	if _, err := w3.Load(ctx, "E1"); err == nil {
		t.Fatal("expired session kept")
	}
}

func containsBytes(b []byte, s string) bool {
	for i := 0; i+len(s) <= len(b); i++ {
		if string(b[i:i+len(s)]) == s {
			return true
		}
	}
	return false
}

// The user ID of a single-page application: a field of a localStorage entry.
func TestIdentityFromLocalStorage(t *testing.T) {
	p := config.Product{Name: "nx", Origin: "https://app.example.com", Hosts: []string{"app.example.com"}}
	p.Session.CheckURL = "/"
	p.Session.Identity.LocalStorage, p.Session.Identity.Field = "app-credentials", "user.sub"
	r, err := NewRules(p)
	if err != nil {
		t.Fatal(err)
	}
	for raw, want := range map[string]string{
		`{"user":{"sub":" u-123 "},"access_token":"x"}`: "u-123",
		`{"user":{"sub":42}}`:                           "42",
		`{"user":{"sub":{"a":1}}}`:                      "",
		`{"user":"x"}`:                                  "",
		`not json`:                                      "",
		``:                                              "",
	} {
		st := &State{Local: map[string]string{"app-credentials": raw}}
		if got, _ := r.Identity(st, Check{}); got != want {
			t.Errorf("%s: %q, want %q", raw, got, want)
		}
	}
	p.Session.Identity.Field = ""
	r, _ = NewRules(p)
	if got, _ := r.Identity(&State{Local: map[string]string{"app-credentials": "E1001"}}, Check{}); got != "E1001" {
		t.Errorf("plain entry: %q", got)
	}
}
