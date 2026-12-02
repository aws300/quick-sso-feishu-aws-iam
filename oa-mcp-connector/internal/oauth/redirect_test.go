package oauth

import (
	"testing"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

// Exact match, except the port of a loopback redirect of a public client.
func TestRedirectAllowed(t *testing.T) {
	cli := config.Client{Public: true, RedirectURIs: []string{"http://localhost/callback", "https://app.example.com/cb"}}
	web := config.Client{RedirectURIs: []string{"http://localhost/callback", "https://quick.example.com/cb"}}
	for _, tc := range []struct {
		cl   config.Client
		uri  string
		want bool
	}{
		{cli, "http://localhost/callback", true},
		{cli, "http://localhost:53998/callback", true},
		{cli, "http://localhost:53998/other", false},
		{cli, "http://localhost:53998/callback?x=1", false},
		{cli, "http://127.0.0.1:53998/callback", false}, // another host than the registered one
		{cli, "https://localhost:53998/callback", false},
		{cli, "http://localhost.evil.example:53998/callback", false},
		{cli, "http://user@localhost:53998/callback", false},
		{cli, "https://app.example.com:8443/cb", false}, // not loopback: exact only
		{cli, "https://app.example.com/cb", true},
		{web, "http://localhost:53998/callback", false}, // confidential client: exact only
		{web, "https://quick.example.com/cb", true},
	} {
		if got := redirectAllowed(tc.cl, tc.uri); got != tc.want {
			t.Errorf("%s: %v, want %v", tc.uri, got, tc.want)
		}
	}
}
