// Package config loads configs/config.yaml. Values may reference environment
// variables as ${NAME}; secrets are meant to arrive that way, never in the file.
//
// The file is chosen by -c, else CONFIG_PATH, else configs/config.yaml.
package config

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"errors"
	"fmt"
	"net/url"
	"os"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

// Config is the whole file.
type Config struct {
	Server   Server   `yaml:"server"`
	Log      Log      `yaml:"log"`
	OAuth    OAuth    `yaml:"oauth"`
	Upstream Upstream `yaml:"upstream"`
	Store    Store    `yaml:"store"`
	OA       OA       `yaml:"oa"`
}

// Server is the listener and the public identity of the service.
type Server struct {
	Addr string `yaml:"addr"`
	// PublicBaseURL is how Quick and browsers reach this service, e.g.
	// https://oa-mcp.intra.example.com. It is the OAuth issuer; the MCP
	// resource is PublicBaseURL + "/mcp".
	PublicBaseURL string `yaml:"publicBaseUrl"`
	// AuthHeaders are the request headers read for the Bearer token and for
	// client_secret_basic, first match wins. Behind CloudFront with OAC the
	// Authorization header is replaced by a SigV4 signature, so a viewer
	// function copies it to x-mcp-authorization; list that header first then.
	AuthHeaders []string `yaml:"authHeaders"`
	// AllowedOrigins are the Origin values accepted on /mcp. A request
	// without Origin (server to server, as Quick calls) is always accepted;
	// one with any other Origin gets 403 (DNS-rebinding protection required
	// by the MCP transport spec).
	AllowedOrigins []string `yaml:"allowedOrigins"`
	// SecureCookies marks the browser cookie of the sign-in transaction
	// Secure. Defaults to true when PublicBaseURL is https.
	SecureCookies *bool `yaml:"secureCookies"`
	// DisableLocalhostProtection lets the MCP SDK accept requests that reach
	// a loopback address with a non-loopback Host header (needed when a local
	// reverse proxy forwards the public host name).
	DisableLocalhostProtection bool `yaml:"disableLocalhostProtection"`
}

// Log configures slog.
type Log struct {
	Level string `yaml:"level"`
}

// OAuth is the authorization server that Amazon Quick talks to.
type OAuth struct {
	AccessTokenTTL    Duration `yaml:"accessTokenTTL"`
	RefreshTokenTTL   Duration `yaml:"refreshTokenTTL"`
	CodeTTL           Duration `yaml:"codeTTL"`
	TransactionTTL    Duration `yaml:"transactionTTL"`
	RefreshReuseGrace Duration `yaml:"refreshReuseGrace"`
	// Scopes are published in the metadata (Quick reads scopes_supported
	// from the protected resource metadata, not from the 401).
	Scopes []string `yaml:"scopes"`
	// Consent shows a page naming the client and the scopes after the
	// upstream sign-in, before a code is issued.
	Consent *bool `yaml:"consent"`
	// ResourceName is shown in the metadata and on the consent page.
	ResourceName string   `yaml:"resourceName"`
	Clients      []Client `yaml:"clients"`
}

// Client is a pre-registered OAuth client. Dynamic client registration is
// not offered.
type Client struct {
	ClientID string `yaml:"clientId"`
	Name     string `yaml:"name"`
	// ClientSecretSHA256 is the hex SHA-256 of the secret; the secret itself
	// is only entered in the Quick connector. Several values allow rotation.
	ClientSecretSHA256 []string `yaml:"clientSecretSha256"`
	// Public clients have no secret and must use PKCE (always required here).
	Public       bool     `yaml:"public"`
	RedirectURIs []string `yaml:"redirectUris"`
}

// Upstream is the identity provider the user signs in with: an OpenID
// Connect provider (Google for now, the OA's OAuth server later).
type Upstream struct {
	// Issuer is used for discovery (/.well-known/openid-configuration) when
	// the endpoints below are empty.
	Issuer           string            `yaml:"issuer"`
	AuthorizationURL string            `yaml:"authorizationUrl"`
	TokenURL         string            `yaml:"tokenUrl"`
	UserinfoURL      string            `yaml:"userinfoUrl"`
	ClientID         string            `yaml:"clientId"`
	ClientSecret     string            `yaml:"clientSecret"`
	Scopes           []string          `yaml:"scopes"`
	AuthParams       map[string]string `yaml:"authParams"`
	// PKCE sends an S256 challenge to the upstream too.
	PKCE *bool `yaml:"pkce"`
	// SubjectClaim names the userinfo claim that identifies the user towards
	// the OA (sub, email, or e.g. employee_id).
	SubjectClaim string `yaml:"subjectClaim"`
	// AllowedEmailDomains, when set, limits sign-in to verified emails of
	// these domains.
	AllowedEmailDomains []string `yaml:"allowedEmailDomains"`
	Timeout             Duration `yaml:"timeout"`
}

// Store is where transactions, codes, tokens and upstream grants live.
type Store struct {
	// Redis DSN, e.g. redis://:pass@redis.intra:6379/0. Empty: process
	// memory (one replica only, lost on restart).
	Redis string `yaml:"redis"`
	// EncryptionKey is a base64 32-byte key (AES-256-GCM) that seals the
	// upstream tokens at rest. Also keys the CSRF tokens.
	EncryptionKey string `yaml:"encryptionKey"`
}

// OA selects the backend of the oa_* tools.
type OA struct {
	// Backend is "demo" (sample data per user, for trying the connector) or
	// "gateway" (the intranet OA gateway over HTTPS + mTLS).
	Backend string  `yaml:"backend"`
	Gateway Gateway `yaml:"gateway"`
}

// Gateway is the intranet OA gateway (oa-mcp-gw in the design document).
type Gateway struct {
	BaseURL  string `yaml:"baseUrl"`
	CAFile   string `yaml:"caFile"`
	CertFile string `yaml:"certFile"`
	KeyFile  string `yaml:"keyFile"`
	// UserHeader carries the subject (the gateway or the OA authorizes per
	// user with it).
	UserHeader string `yaml:"userHeader"`
	// ForwardUpstreamToken sends the user's upstream access token as Bearer
	// (OA accepts the tokens of its own OAuth server, mode 1B).
	ForwardUpstreamToken bool     `yaml:"forwardUpstreamToken"`
	Timeout              Duration `yaml:"timeout"`
	// Endpoints maps an operation to "METHOD /path"; {id} is replaced.
	Endpoints map[string]string `yaml:"endpoints"`
}

// Duration reads "1h", "60s".
type Duration struct{ time.Duration }

// UnmarshalYAML implements yaml.Unmarshaler.
func (d *Duration) UnmarshalYAML(n *yaml.Node) error {
	v, err := time.ParseDuration(n.Value)
	if err != nil {
		return fmt.Errorf("duration %q: %w", n.Value, err)
	}
	d.Duration = v
	return nil
}

// Load reads and validates the file at path.
func Load(path string) (*Config, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read config: %w", err)
	}
	return Parse(raw)
}

// Parse expands ${ENV} references, applies defaults and validates.
func Parse(raw []byte) (*Config, error) {
	var c Config
	if err := yaml.Unmarshal([]byte(os.ExpandEnv(string(raw))), &c); err != nil {
		return nil, fmt.Errorf("parse config: %w", err)
	}
	c.defaults()
	if err := c.validate(); err != nil {
		return nil, err
	}
	return &c, nil
}

func (c *Config) defaults() {
	def := func(d *Duration, v time.Duration) {
		if d.Duration == 0 {
			d.Duration = v
		}
	}
	if c.Server.Addr == "" {
		c.Server.Addr = ":8080"
	}
	c.Server.PublicBaseURL = strings.TrimRight(c.Server.PublicBaseURL, "/")
	if len(c.Server.AuthHeaders) == 0 {
		c.Server.AuthHeaders = []string{"Authorization"}
	}
	if c.Server.SecureCookies == nil {
		v := strings.HasPrefix(c.Server.PublicBaseURL, "https://")
		c.Server.SecureCookies = &v
	}
	if c.Log.Level == "" {
		c.Log.Level = "info"
	}
	def(&c.OAuth.AccessTokenTTL, time.Hour)
	def(&c.OAuth.RefreshTokenTTL, 30*24*time.Hour)
	def(&c.OAuth.CodeTTL, 60*time.Second)
	def(&c.OAuth.TransactionTTL, 10*time.Minute)
	def(&c.OAuth.RefreshReuseGrace, 60*time.Second)
	if len(c.OAuth.Scopes) == 0 {
		c.OAuth.Scopes = []string{"oa.read", "oa.write"}
	}
	if c.OAuth.Consent == nil {
		v := true
		c.OAuth.Consent = &v
	}
	if c.OAuth.ResourceName == "" {
		c.OAuth.ResourceName = "OA Assistant"
	}
	if len(c.Upstream.Scopes) == 0 {
		c.Upstream.Scopes = []string{"openid", "email", "profile"}
	}
	if c.Upstream.PKCE == nil {
		v := true
		c.Upstream.PKCE = &v
	}
	if c.Upstream.SubjectClaim == "" {
		c.Upstream.SubjectClaim = "sub"
	}
	def(&c.Upstream.Timeout, 15*time.Second)
	if c.OA.Backend == "" {
		c.OA.Backend = "demo"
	}
	if c.OA.Gateway.UserHeader == "" {
		c.OA.Gateway.UserHeader = "X-MCP-User"
	}
	def(&c.OA.Gateway.Timeout, 20*time.Second)
}

var errInvalid = errors.New("invalid config")

func (c *Config) validate() error {
	var errs []error
	bad := func(f string, a ...any) {
		errs = append(errs, fmt.Errorf("%w: "+f, append([]any{errInvalid}, a...)...))
	}

	if u, err := url.Parse(c.Server.PublicBaseURL); err != nil || u.Host == "" || (u.Scheme != "https" && u.Scheme != "http") {
		bad("server.publicBaseUrl must be an absolute http(s) URL, got %q", c.Server.PublicBaseURL)
	}
	if len(c.OAuth.Clients) == 0 {
		bad("oauth.clients: register at least one client (no dynamic registration)")
	}
	seen := map[string]bool{}
	for i, cl := range c.OAuth.Clients {
		if cl.ClientID == "" || seen[cl.ClientID] {
			bad("oauth.clients[%d].clientId empty or duplicate", i)
		}
		seen[cl.ClientID] = true
		if !cl.Public && len(cl.ClientSecretSHA256) == 0 {
			bad("oauth.clients[%d].clientSecretSha256 required for a confidential client", i)
		}
		for _, h := range cl.ClientSecretSHA256 {
			if b, err := hex.DecodeString(h); err != nil || len(b) != sha256.Size {
				bad("oauth.clients[%d].clientSecretSha256: not a hex SHA-256", i)
			}
		}
		if len(cl.RedirectURIs) == 0 {
			bad("oauth.clients[%d].redirectUris required (exact match)", i)
		}
	}
	if c.Upstream.ClientID == "" {
		bad("upstream.clientId required")
	}
	if c.Upstream.Issuer == "" && (c.Upstream.AuthorizationURL == "" || c.Upstream.TokenURL == "") {
		bad("upstream.issuer or upstream.authorizationUrl + tokenUrl required")
	}
	if k, err := base64.StdEncoding.DecodeString(c.Store.EncryptionKey); err != nil || len(k) != 32 {
		bad("store.encryptionKey must be base64 of 32 bytes (openssl rand -base64 32)")
	}
	switch c.OA.Backend {
	case "demo":
	case "gateway":
		if c.OA.Gateway.BaseURL == "" {
			bad("oa.gateway.baseUrl required for backend gateway")
		}
	default:
		bad("oa.backend must be demo or gateway, got %q", c.OA.Backend)
	}
	return errors.Join(errs...)
}

// Resource is the MCP resource identifier (RFC 8707) tokens are bound to.
func (c *Config) Resource() string { return c.Server.PublicBaseURL + "/mcp" }

// EncryptionKey returns the decoded store key (validated by Parse).
func (c *Config) EncryptionKey() []byte {
	k, _ := base64.StdEncoding.DecodeString(c.Store.EncryptionKey)
	return k
}

// Client finds a registered client.
func (c *Config) Client(id string) (Client, bool) {
	for _, cl := range c.OAuth.Clients {
		if cl.ClientID == id {
			return cl, true
		}
	}
	return Client{}, false
}
