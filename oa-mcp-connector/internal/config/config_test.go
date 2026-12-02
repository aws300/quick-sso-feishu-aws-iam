package config

import (
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

const minimal = `
server: {publicBaseUrl: "${T_BASE}"}
oauth:
  clients:
    - {clientId: q, clientSecretSha256: ["${T_HASH}"], redirectUris: ["https://us-east-1.quicksight.aws.amazon.com/sn/oauthcallback"]}
upstream: {issuer: https://accounts.google.com, clientId: c}
store: {encryptionKey: "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY="}
`

func TestParseDefaultsAndEnv(t *testing.T) {
	t.Setenv("T_BASE", "https://oa-mcp.example.com")
	t.Setenv("T_HASH", strings.Repeat("ab", 32))
	c, err := Parse([]byte(minimal))
	if err != nil {
		t.Fatal(err)
	}
	if c.Resource() != "https://oa-mcp.example.com/mcp" || len(c.EncryptionKey()) != 32 {
		t.Fatalf("resource %q", c.Resource())
	}
	if c.OAuth.AccessTokenTTL.Duration != time.Hour || c.OAuth.RefreshTokenTTL.Duration != 720*time.Hour ||
		c.OAuth.CodeTTL.Duration != time.Minute || c.OA.Backend != "demo" || c.Server.Addr == "" ||
		len(c.Server.AuthHeaders) != 1 || strings.Join(c.OAuth.Scopes, " ") != "oa.read oa.write" {
		t.Fatalf("defaults: %+v", c)
	}
	if _, ok := c.Client("q"); !ok {
		t.Fatal("client")
	}
	if _, ok := c.Client("x"); ok {
		t.Fatal("unknown client")
	}
}

func TestValidate(t *testing.T) {
	t.Setenv("T_HASH", strings.Repeat("ab", 32))
	for name, tc := range map[string]struct{ env, edit, want string }{
		"no base":     {"", "", "publicBaseUrl"},
		"relative":    {"oa-mcp.example.com", "", "publicBaseUrl"},
		"bad hash":    {"https://x", `${T_HASH}->zz`, "not a hex SHA-256"},
		"bad key":     {"https://x", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=->c2hvcnQ=", "encryptionKey"},
		"no upstream": {"https://x", "clientId: c}->clientId: \"\"}", "configure upstream"},
		"backend":     {"https://x", "store:->oa: {backend: soap}\nstore:", "oa.backend"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv("T_BASE", tc.env)
			raw := minimal
			if tc.edit != "" {
				p := strings.SplitN(tc.edit, "->", 2)
				raw = strings.Replace(raw, p[0], p[1], 1)
			}
			if _, err := Parse([]byte(raw)); err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("want %q, got %v", tc.want, err)
			}
		})
	}
}

func TestShippedConfigParses(t *testing.T) {
	t.Setenv("PUBLIC_BASE_URL", "https://oa-mcp.example.com")
	t.Setenv("QUICK_CLIENT_SECRET_SHA256", strings.Repeat("ab", 32))
	t.Setenv("UPSTREAM_CLIENT_ID", "id")
	t.Setenv("STORE_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
	if _, err := Load("../../configs/config.yaml"); err != nil {
		t.Fatal(err)
	}
}

func TestShippedBrowserConfigParses(t *testing.T) {
	t.Setenv("QUICK_CLIENT_SECRET_SHA256", strings.Repeat("ab", 32))
	t.Setenv("STORE_ENCRYPTION_KEY", "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=")
	c, err := Load("../../configs/config.browser.yaml")
	if err != nil {
		t.Fatal(err)
	}
	nx := c.Products[0]
	if c.Legacy() || nx.Name != "nx" || nx.ToolPrefix != "oa" || c.ProductPath("nx") != "/_/connector/nx" ||
		nx.AuthURL != "https://agentx.nx.run/_/mcp/auth" || nx.Hosts[0] != "agentx.nx.run" ||
		nx.LoginURL != "https://agentx.nx.run/auth/oidc/login?redirect_uri=/_/mcp/auth" ||
		nx.Session.RefreshInterval.Duration != time.Minute || nx.Session.MaxAge.Duration != -1 || c.Server.AuthAddr != ":8081" {
		t.Fatalf("%+v", c)
	}
}

// The public address of a product follows the request, within the trusted patterns.
func TestPublicBase(t *testing.T) {
	c := &Config{Server: Server{TrustedBases: []string{"https://*.cloudfront.net/_/proxy/*"}}}
	for name, tc := range map[string]struct {
		host    string
		headers map[string]string
		want    string
	}{
		"direct":           {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
		"plain":            {"127.0.0.1:8080", nil, "http://127.0.0.1:8080"},
		"proxied":          {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Prefix": "/_/proxy/customer101/", "X-Forwarded-Proto": "https"}, "https://d1.cloudfront.net/_/proxy/customer101"},
		"proxied list":     {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net, inner", "X-Forwarded-Prefix": "/_/proxy/c1", "X-Forwarded-Proto": "http"}, "https://d1.cloudfront.net/_/proxy/c1"},
		"untrusted host":   {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "evil.example", "X-Forwarded-Prefix": "/_/proxy/c1", "X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
		"untrusted prefix": {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Prefix": "/other/c1", "X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
		"deeper prefix":    {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Prefix": "/_/proxy/c1/x", "X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
		"host only":        {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
		"traversal":        {"mcp-oa.nx.run", map[string]string{"X-Forwarded-Host": "d1.cloudfront.net", "X-Forwarded-Prefix": "/_/proxy/..", "X-Forwarded-Proto": "https"}, "https://mcp-oa.nx.run"},
	} {
		r := httptest.NewRequest("GET", "http://"+tc.host+"/_/connector/nx/mcp", nil)
		for k, v := range tc.headers {
			r.Header.Set(k, v)
		}
		if got := c.PublicBase(r); got != tc.want {
			t.Errorf("%s: %q, want %q", name, got, tc.want)
		}
	}
}

func TestValidateProducts(t *testing.T) {
	base := `
oauth: {clients: [{clientId: q, public: true, redirectUris: ["https://q/cb"]}]}
store: {encryptionKey: MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=}
server: {trustedBases: ["https://d1.cloudfront.net/_/proxy/*"]}
products:
  - name: w3
    origin: https://w3.example.com
    redirect_uri: "https://w3.example.com/login?redirect_uri=/_/mcp/auth"
    session: {loginUrlPattern: 'login\.jsp$'}
    tools:
      - name: find
        description: d
        params: [{name: q, required: true}]
        steps: [{action: goto, url: "/s.jsp?q={{query .q}}"}, {action: text}]
`
	if _, err := Parse([]byte(base)); err != nil {
		t.Fatal(err)
	}
	for name, tc := range map[string]struct{ from, to, want string }{
		"trusted base": {`"https://d1.cloudfront.net/_/proxy/*"`, `"d1.cloudfront.net/*"`, "server.trustedBases"},
		"login url":    {`"https://w3.example.com/login?redirect_uri=/_/mcp/auth"`, `"/login"`, "redirect_uri"},
		"max age":      {"session: {", "session: {maxAge: 5s, ", "maxAge"},
		"tool prefix":  {"  - name: w3\n", "  - name: w3\n    toolPrefix: W-3\n", "toolPrefix"},
		"name":         {"name: w3", "name: W3", "products[0].name"},
		"origin":       {"origin: https://w3.example.com", "origin: w3.example.com", "origin"},
		"regexp":       {`'login\.jsp$'`, `'login('`, "loginUrlPattern"},
		"action":       {"action: text", "action: hover", "unknown action"},
		"goto no url":  {`url: "/s.jsp?q={{query .q}}"`, `selector: a`, "goto needs url"},
		"template":     {"{{query .q}}", "{{nofunc .q}}", "template"},
		"tool name":    {"name: find", "name: browser", "tools[0].name"},
		"refresh mode": {"session: {", "session: {refreshMode: curl, ", "refreshMode"},
	} {
		t.Run(name, func(t *testing.T) {
			raw := strings.Replace(base, tc.from, tc.to, 1)
			if _, err := Parse([]byte(raw)); err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("want %q, got %v", tc.want, err)
			}
		})
	}
	// A regular expression may end in $: only ${NAME} is an environment reference.
	c, _ := Parse([]byte(base))
	if c.Products[0].Session.LoginURLPattern != `login\.jsp$` {
		t.Fatalf("pattern %q", c.Products[0].Session.LoginURLPattern)
	}
	s, err := c.Products[0].Tools[0].Steps[0].Render(map[string]any{"q": "差旅 & 报销"})
	if err != nil || s.URL != "/s.jsp?q=%E5%B7%AE%E6%97%85+%26+%E6%8A%A5%E9%94%80" {
		t.Fatalf("%v %q", err, s.URL)
	}
}
