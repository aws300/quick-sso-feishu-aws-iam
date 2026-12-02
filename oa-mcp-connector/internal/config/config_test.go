package config

import (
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
		"no upstream": {"https://x", "clientId: c}->clientId: \"\"}", "upstream.clientId"},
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
