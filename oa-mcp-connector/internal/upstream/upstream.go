// Package upstream is the OAuth 2.0 / OpenID Connect client of the identity
// provider the user signs in with (Google while the OA has none; the OA's
// own OAuth server later, by configuration only). It is mode 1B of the
// design: the connector is a client of the upstream and keeps the upstream
// tokens on the server side; Quick never sees them.
package upstream

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

// ErrInvalidGrant is the upstream refusing a code or refresh token: the user
// has to authorize again.
var ErrInvalidGrant = errors.New("upstream: invalid_grant")

// Token is what the upstream token endpoint returned.
type Token struct {
	AccessToken  string    `json:"access_token"`
	RefreshToken string    `json:"refresh_token,omitempty"`
	IDToken      string    `json:"id_token,omitempty"`
	Scope        string    `json:"scope,omitempty"`
	Expiry       time.Time `json:"expiry"`
}

// Client talks to one provider.
type Client struct {
	cfg          config.Upstream
	redirectURI  string
	authorizeURL string
	tokenURL     string
	userinfoURL  string
	http         *http.Client
}

// New resolves the endpoints (discovery when they are not configured).
// redirectURI is the connector's own callback.
func New(ctx context.Context, cfg config.Upstream, redirectURI string, hc *http.Client) (*Client, error) {
	if hc == nil {
		hc = &http.Client{Timeout: cfg.Timeout.Duration}
	}
	c := &Client{cfg: cfg, redirectURI: redirectURI, authorizeURL: cfg.AuthorizationURL,
		tokenURL: cfg.TokenURL, userinfoURL: cfg.UserinfoURL, http: hc}
	if c.authorizeURL == "" || c.tokenURL == "" || c.userinfoURL == "" {
		if err := c.discover(ctx); err != nil {
			return nil, err
		}
	}
	return c, nil
}

func (c *Client) discover(ctx context.Context) error {
	u := strings.TrimRight(c.cfg.Issuer, "/") + "/.well-known/openid-configuration"
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	resp, err := c.http.Do(req)
	if err != nil {
		return fmt.Errorf("upstream discovery: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("upstream discovery: %s returned %d", u, resp.StatusCode)
	}
	var d struct {
		Issuer   string `json:"issuer"`
		Auth     string `json:"authorization_endpoint"`
		Token    string `json:"token_endpoint"`
		Userinfo string `json:"userinfo_endpoint"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&d); err != nil {
		return fmt.Errorf("upstream discovery: %w", err)
	}
	if d.Issuer != strings.TrimRight(c.cfg.Issuer, "/") && d.Issuer != c.cfg.Issuer {
		return fmt.Errorf("upstream discovery: issuer %q does not match %q", d.Issuer, c.cfg.Issuer)
	}
	if c.authorizeURL == "" {
		c.authorizeURL = d.Auth
	}
	if c.tokenURL == "" {
		c.tokenURL = d.Token
	}
	if c.userinfoURL == "" {
		c.userinfoURL = d.Userinfo
	}
	if c.authorizeURL == "" || c.tokenURL == "" || c.userinfoURL == "" {
		return errors.New("upstream discovery: authorization, token or userinfo endpoint missing")
	}
	return nil
}

// NewVerifier returns a PKCE verifier and its S256 challenge, or empty
// strings when upstream PKCE is off.
func (c *Client) NewVerifier() (verifier, challenge string) {
	if c.cfg.PKCE == nil || !*c.cfg.PKCE {
		return "", ""
	}
	verifier = Random(48)
	return verifier, S256(verifier)
}

// AuthURL is where the browser goes to sign in upstream.
func (c *Client) AuthURL(state, challenge string) string {
	q := url.Values{
		"response_type": {"code"},
		"client_id":     {c.cfg.ClientID},
		"redirect_uri":  {c.redirectURI},
		"scope":         {strings.Join(c.cfg.Scopes, " ")},
		"state":         {state},
	}
	if challenge != "" {
		q.Set("code_challenge", challenge)
		q.Set("code_challenge_method", "S256")
	}
	for k, v := range c.cfg.AuthParams {
		q.Set(k, v)
	}
	sep := "?"
	if strings.Contains(c.authorizeURL, "?") {
		sep = "&"
	}
	return c.authorizeURL + sep + q.Encode()
}

// Exchange trades an authorization code (and verifier) for tokens.
func (c *Client) Exchange(ctx context.Context, code, verifier string) (*Token, error) {
	f := url.Values{"grant_type": {"authorization_code"}, "code": {code}, "redirect_uri": {c.redirectURI}}
	if verifier != "" {
		f.Set("code_verifier", verifier)
	}
	return c.token(ctx, f)
}

// Refresh trades a refresh token. Providers that do not rotate it return no
// new one; the old one is kept then.
func (c *Client) Refresh(ctx context.Context, refreshToken string) (*Token, error) {
	t, err := c.token(ctx, url.Values{"grant_type": {"refresh_token"}, "refresh_token": {refreshToken}})
	if err == nil && t.RefreshToken == "" {
		t.RefreshToken = refreshToken
	}
	return t, err
}

func (c *Client) token(ctx context.Context, f url.Values) (*Token, error) {
	f.Set("client_id", c.cfg.ClientID)
	if c.cfg.ClientSecret != "" {
		f.Set("client_secret", c.cfg.ClientSecret) // client_secret_post: accepted by Google and most IdPs
	}
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, c.tokenURL, strings.NewReader(f.Encode()))
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Accept", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, fmt.Errorf("upstream token: %w", err)
	}
	defer resp.Body.Close()
	body, _ := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	var r struct {
		AccessToken  string      `json:"access_token"`
		RefreshToken string      `json:"refresh_token"`
		IDToken      string      `json:"id_token"`
		Scope        string      `json:"scope"`
		ExpiresIn    json.Number `json:"expires_in"`
		Error        string      `json:"error"`
		Description  string      `json:"error_description"`
	}
	_ = json.Unmarshal(body, &r)
	if r.Error == "invalid_grant" {
		return nil, ErrInvalidGrant
	}
	if resp.StatusCode != http.StatusOK || r.AccessToken == "" {
		return nil, fmt.Errorf("upstream token: HTTP %d %s %s", resp.StatusCode, r.Error, r.Description)
	}
	t := &Token{AccessToken: r.AccessToken, RefreshToken: r.RefreshToken, IDToken: r.IDToken, Scope: r.Scope}
	if n, err := r.ExpiresIn.Int64(); err == nil && n > 0 {
		t.Expiry = time.Now().Add(time.Duration(n) * time.Second)
	} else {
		t.Expiry = time.Now().Add(time.Hour)
	}
	return t, nil
}

// UserInfo calls the userinfo endpoint with an upstream access token.
// A 401 means the token is no longer accepted.
func (c *Client) UserInfo(ctx context.Context, accessToken string) (map[string]any, error) {
	req, _ := http.NewRequestWithContext(ctx, http.MethodGet, c.userinfoURL, nil)
	req.Header.Set("Authorization", "Bearer "+accessToken)
	req.Header.Set("Accept", "application/json")
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, fmt.Errorf("upstream userinfo: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusUnauthorized {
		return nil, ErrInvalidGrant
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("upstream userinfo: HTTP %d", resp.StatusCode)
	}
	var m map[string]any
	if err := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&m); err != nil {
		return nil, fmt.Errorf("upstream userinfo: %w", err)
	}
	return m, nil
}

// Random is a URL-safe random string of n bytes of entropy.
func Random(n int) string {
	b := make([]byte, n)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

// S256 is the PKCE S256 transform.
func S256(verifier string) string {
	h := sha256.Sum256([]byte(verifier))
	return base64.RawURLEncoding.EncodeToString(h[:])
}
