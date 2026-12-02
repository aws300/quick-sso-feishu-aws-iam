// Package config loads configs/config.yaml. Values may reference environment
// variables as ${NAME}; secrets are meant to arrive that way, never in the file.
//
// The file is chosen by -c, else CONFIG_PATH, else configs/config.yaml.
package config

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"os"
	"path"
	"regexp"
	"strings"
	"text/template"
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
	// Products and Chrome are the browser mode: OA systems without OAuth and
	// without an API, driven as the user through headless Chrome.
	Products []Product `yaml:"products"`
	Chrome   Chrome    `yaml:"chrome"`
}

// Product is one OA system (w3, fol...). It is its own OAuth issuer and MCP
// server; sign-in happens on the OA's own host, where the browser sends the
// OA cookies.
type Product struct {
	// Name is the path segment (/_/connector/<name>): lower case letters,
	// digits and "-".
	Name  string `yaml:"name"`
	Title string `yaml:"title"`
	// ToolPrefix starts the name of every MCP tool of the product:
	// <prefix>_open, <prefix>_browser, <prefix>_<configured tool>. Default
	// "oa". Each product is its own MCP server, so two products may share a
	// prefix; give them different ones when one assistant uses both, so that
	// it can tell the tools apart.
	ToolPrefix string `yaml:"toolPrefix"`
	// Origin is how browsers (the employees' and the headless one) reach the
	// OA: scheme://host[:port].
	Origin string `yaml:"origin"`
	// AuthURL is the sign-in page on the OA host that the OA's reverse proxy
	// forwards to Server.AuthAddr. Default Origin + "/_/mcp/auth". Put it
	// below the path of the session cookie when that is not "/" (Tomcat
	// scopes JSESSIONID to the context path), e.g. .../portal/_/mcp/auth.
	AuthURL string `yaml:"authUrl"`
	// LoginURL is the OA's own login entry that returns to the auth page,
	// e.g. https://oa.example.com/auth/login?redirect_uri=/_/mcp/auth. When
	// set, every sign-in starts there: a user without an OA session logs in
	// first, one with a session passes straight through. The connector adds
	// its transaction to the return address (…/_/mcp/auth?txn=…) and also
	// keeps it in a cookie, for an OA that drops the query.
	LoginURL string `yaml:"redirect_uri"`
	// Hosts are the Host header values that select this product on the auth
	// port. Default: the host of AuthURL.
	Hosts []string `yaml:"hosts"`
	// AllowedHosts are further hosts the tools may open (Origin's host
	// always is). Redirects made by the OA itself are not limited.
	AllowedHosts []string       `yaml:"allowedHosts"`
	Session      SessionOptions `yaml:"session"`
	Browser      BrowserOptions `yaml:"browser"`
	// Tools are business actions written as browser steps.
	Tools []Tool `yaml:"tools"`
}

// SessionOptions say how a captured OA session is checked and kept alive.
type SessionOptions struct {
	// CheckURL is opened to check and refresh the session: a page that needs
	// sign-in. A path is relative to Origin. Default "/".
	CheckURL string `yaml:"checkUrl"`
	// LoginURLPattern is a regular expression; a final URL matching it means
	// the session is signed out (the OA redirected to its login page).
	// Without it, a page that ends on another host than Origin and
	// AllowedHosts (the identity provider), or on the path of LoginURL,
	// counts as signed out.
	LoginURLPattern string `yaml:"loginUrlPattern"`
	// Settle is how long the browser refresh waits after the check page has
	// loaded before it judges: single-page applications redirect to their
	// login from JavaScript. Default 2s; used with refreshMode browser.
	Settle Duration `yaml:"settle"`
	// LoggedInPattern, when set, must match the page for the session to
	// count as signed in.
	LoggedInPattern string `yaml:"loggedInPattern"`
	// Identity finds the user ID. Without it the subject is a hash of the
	// session cookies.
	Identity Identity `yaml:"identity"`
	// CookieNames, when set, are the only cookies captured at sign-in.
	CookieNames []string `yaml:"cookieNames"`
	// CookieDomain scopes the captured cookies, e.g. ".example.com" for a
	// single sign-on cookie shared by several hosts. The Cookie header does
	// not carry the scope; the default is the OA host only.
	CookieDomain string `yaml:"cookieDomain"`
	// CaptureStorage also captures localStorage and sessionStorage of the
	// sign-in page's origin. Default true.
	CaptureStorage *bool `yaml:"captureStorage"`
	// RefreshInterval is how often each session is refreshed. Default 1m.
	// Each session gets its own random start within the interval, so the
	// refreshes of many users do not run at the same moment.
	RefreshInterval Duration `yaml:"refreshInterval"`
	// RefreshMode is "http" (a plain request with the cookies; cheap) or
	// "browser" (headless Chrome, for pages that keep the session alive from
	// JavaScript). Default http.
	RefreshMode string `yaml:"refreshMode"`
	// MaxAge ends a session this long after sign-in. Default 720h; -1 keeps
	// it for as long as the OA accepts it.
	MaxAge Duration `yaml:"maxAge"`
}

// Identity names the user of a session.
type Identity struct {
	// Cookie is the name of a cookie whose value is the user ID.
	Cookie string `yaml:"cookie"`
	// Regex is applied to the page at CheckURL; group 1 is the user ID and
	// group 2, when present, the display name.
	Regex string `yaml:"regex"`
	// LocalStorage is the key of a localStorage entry that holds the user
	// ID: the entry itself, or with Field a value inside its JSON, e.g.
	// {localStorage: app-credentials, field: sub} or field: user.id. For
	// single-page applications that keep the signed-in user there.
	LocalStorage string `yaml:"localStorage"`
	Field        string `yaml:"field"`
}

// Configured reports whether a rule names the user. Without one the user is
// a fingerprint of the session.
func (i Identity) Configured() bool { return i.Cookie != "" || i.Regex != "" || i.LocalStorage != "" }

// BrowserOptions limit what the tools may do in the browser.
type BrowserOptions struct {
	// GenericTools offers <name>_open and <name>_browser (free steps).
	// Default true. Set false to offer only Tools.
	GenericTools *bool `yaml:"genericTools"`
	// AllowEval lets <name>_browser run JavaScript steps given by the model.
	// Steps of configured Tools may always use eval.
	AllowEval bool `yaml:"allowEval"`
	// MaxTextChars caps the page text returned by a step. Default 20000.
	MaxTextChars int `yaml:"maxTextChars"`
}

// Tool is a configured business action: parameters and browser steps. Step
// fields are Go templates over the parameters: {{.id}}, {{query .keyword}}
// (URL query escaping), {{path .id}}, {{js .comment}} (a JavaScript literal).
type Tool struct {
	Name        string  `yaml:"name"`
	Title       string  `yaml:"title"`
	Description string  `yaml:"description"`
	ReadOnly    bool    `yaml:"readOnly"`
	Params      []Param `yaml:"params"`
	Steps       []Step  `yaml:"steps"`
}

// Param is one argument of a Tool.
type Param struct {
	Name        string   `yaml:"name"`
	Type        string   `yaml:"type"` // string (default), integer, boolean
	Description string   `yaml:"description"`
	Required    bool     `yaml:"required"`
	Enum        []string `yaml:"enum"`
	MaxLength   int      `yaml:"maxLength"`
}

// Step is one browser action.
//
//	goto        url (a path is relative to the product origin)
//	click       selector
//	fill        selector, value (inputs, textareas and selects)
//	press       key (Enter, Tab, Escape...), optional selector to focus first
//	wait        selector (until present) or ms
//	text, html  optional selector (default: the page); adds an output
//	snapshot    title, text, links, form fields and frames; adds an output
//	eval        script: the body of an async function, its return value is the output
//	screenshot  adds an image
type Step struct {
	Action   string `yaml:"action" json:"action"`
	URL      string `yaml:"url" json:"url,omitempty"`
	Selector string `yaml:"selector" json:"selector,omitempty"`
	Value    string `yaml:"value" json:"value,omitempty"`
	Key      string `yaml:"key" json:"key,omitempty"`
	Script   string `yaml:"script" json:"script,omitempty"`
	Ms       int    `yaml:"ms" json:"ms,omitempty"`
	// Name labels the output of text, html, snapshot and eval.
	Name string `yaml:"name" json:"name,omitempty"`
}

// StepActions are the valid values of Step.Action.
var StepActions = []string{"goto", "click", "fill", "press", "wait", "text", "html", "snapshot", "eval", "screenshot"}

// Chrome is the headless browser. One process is started per operation and
// ends with it.
type Chrome struct {
	// Path of the executable. Empty: chromium / google-chrome from PATH.
	Path string `yaml:"path"`
	// NoSandbox passes --no-sandbox. Containers without unprivileged user
	// namespaces need it.
	NoSandbox bool `yaml:"noSandbox"`
	// MaxConcurrent caps the Chrome processes running at once. Default 4.
	MaxConcurrent int `yaml:"maxConcurrent"`
	// OpTimeout bounds one operation, including the wait for the session.
	// Default 45s: the proxy in front gives up after 60 s without data.
	OpTimeout Duration `yaml:"opTimeout"`
	// StepTimeout bounds the wait for one element or page load. Default 10s.
	StepTimeout Duration `yaml:"stepTimeout"`
	// ExtraArgs are further Chrome switches, "--name" or "--name=value".
	ExtraArgs []string `yaml:"extraArgs"`
}

// Server is the listener and the public identity of the service.
type Server struct {
	Addr string `yaml:"addr"`
	// AuthAddr is the second listener, used with Products: the OA's reverse
	// proxy forwards /_/mcp/ of each OA host to it, so that the sign-in page
	// receives the OA cookies. It must not be reachable from outside the
	// intranet. Default ":8081".
	AuthAddr string `yaml:"authAddr"`
	// TrustedBases are the public addresses a proxy in front may give the
	// products through X-Forwarded-Host and X-Forwarded-Prefix, as patterns
	// with * (not crossing "/"): "https://*.cloudfront.net/_/proxy/*". A
	// product is served at /_/connector/<name> and tells Quick its address
	// (issuer, endpoints, resource) from the request: the trusted forwarded
	// address when the headers are present, else the Host it was called
	// with. Forwarded headers that match no pattern are ignored.
	TrustedBases []string `yaml:"trustedBases"`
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
	// MCPClients limits which MCP client may use the tokens of this OAuth
	// client: patterns (path.Match, case-insensitive) for clientInfo.name of
	// the MCP initialize request, e.g. ["claude-code"]. A grant must pass
	// initialize with a matching name before any other MCP request or REST
	// call is served. Empty: not checked.
	MCPClients []string `yaml:"mcpClients"`
	// UserAgents are patterns for the User-Agent header of every request
	// made with the tokens, e.g. ["claude-code/*"]. Empty: not checked.
	UserAgents []string `yaml:"userAgents"`
}

// Restricted reports whether the client's tokens are limited to named MCP clients.
func (c Client) Restricted() bool { return len(c.MCPClients) > 0 || len(c.UserAgents) > 0 }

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
	if strings.TrimSpace(n.Value) == "-1" { // "no limit", where a field allows it
		d.Duration = -1
		return nil
	}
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

var envRef = regexp.MustCompile(`\$\{[A-Za-z_][A-Za-z0-9_]*\}`)

// Parse expands ${NAME} references (only that form: a bare $ in a regular
// expression or a script stays as written), applies defaults and validates.
func Parse(raw []byte) (*Config, error) {
	var c Config
	if err := yaml.Unmarshal(envRef.ReplaceAllFunc(raw, func(m []byte) []byte {
		return []byte(os.Getenv(string(m[2 : len(m)-1])))
	}), &c); err != nil {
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

	if c.Server.AuthAddr == "" {
		c.Server.AuthAddr = ":8081"
	}
	if c.Chrome.MaxConcurrent <= 0 {
		c.Chrome.MaxConcurrent = 4
	}
	def(&c.Chrome.OpTimeout, 45*time.Second)
	def(&c.Chrome.StepTimeout, 10*time.Second)
	yes := true
	for i := range c.Products {
		p := &c.Products[i]
		p.Origin = strings.TrimRight(p.Origin, "/")
		if p.ToolPrefix == "" {
			p.ToolPrefix = "oa"
		}
		if p.Title == "" {
			p.Title = p.Name
		}
		if p.AuthURL == "" {
			p.AuthURL = p.Origin + "/_/mcp/auth"
		}
		if len(p.Hosts) == 0 {
			if u, err := url.Parse(p.AuthURL); err == nil && u.Host != "" {
				p.Hosts = []string{u.Host}
			}
		}
		if p.Session.CheckURL == "" {
			p.Session.CheckURL = "/"
		}
		if p.Session.CaptureStorage == nil {
			p.Session.CaptureStorage = &yes
		}
		def(&p.Session.RefreshInterval, time.Minute)
		if p.Session.RefreshMode == "" {
			p.Session.RefreshMode = "http"
		}
		def(&p.Session.MaxAge, 30*24*time.Hour)
		def(&p.Session.Settle, 2*time.Second)
		if p.Browser.GenericTools == nil {
			p.Browser.GenericTools = &yes
		}
		if p.Browser.MaxTextChars <= 0 {
			p.Browser.MaxTextChars = 20000
		}
	}
}

var errInvalid = errors.New("invalid config")

func (c *Config) validate() error {
	var errs []error
	bad := func(f string, a ...any) {
		errs = append(errs, fmt.Errorf("%w: "+f, append([]any{errInvalid}, a...)...))
	}

	if !c.Legacy() && len(c.Products) == 0 {
		bad("configure upstream (OAuth mode) or products (browser mode)")
	}
	if c.Legacy() && !absURL(c.Server.PublicBaseURL, true) {
		bad("server.publicBaseUrl must be an absolute http(s) URL, got %q", c.Server.PublicBaseURL)
	}
	c.validateProducts(bad)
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
		for _, pat := range append(append([]string{}, cl.MCPClients...), cl.UserAgents...) {
			if _, err := path.Match(pat, ""); err != nil || pat == "" {
				bad("oauth.clients[%d]: mcpClients / userAgents pattern %q is not valid", i, pat)
			}
		}
		if len(cl.RedirectURIs) == 0 {
			bad("oauth.clients[%d].redirectUris required (exact match)", i)
		}
	}
	if c.Legacy() && c.Upstream.Issuer == "" && (c.Upstream.AuthorizationURL == "" || c.Upstream.TokenURL == "") {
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

var (
	nameRe = regexp.MustCompile(`^[a-z][a-z0-9-]{0,30}$`)
	// MCP tool names: letters, digits and "_" keep them valid for every client.
	prefixRe = regexp.MustCompile(`^[a-z][a-z0-9_]{0,30}$`)
	toolRe   = regexp.MustCompile(`^[a-z][a-z0-9_]{0,50}$`)
)

// absURL reports whether v is scheme://host, with a path only when allowed.
func absURL(v string, path bool) bool {
	u, err := url.Parse(v)
	return err == nil && u.Host != "" && (u.Scheme == "https" || u.Scheme == "http") && u.RawQuery == "" &&
		(path || u.Path == "" || u.Path == "/")
}

func (c *Config) validateProducts(bad func(string, ...any)) {
	if len(c.Products) == 0 {
		return
	}
	for _, t := range c.Server.TrustedBases {
		if _, err := path.Match(t, ""); err != nil || !(strings.HasPrefix(t, "https://") || strings.HasPrefix(t, "http://")) {
			bad("server.trustedBases: %q must be a pattern starting with http(s)://", t)
		}
	}
	names, hosts := map[string]bool{}, map[string]string{}
	for i, p := range c.Products {
		at := fmt.Sprintf("products[%d]", i)
		if !nameRe.MatchString(p.Name) || names[p.Name] {
			bad("%s.name must match %s and be unique, got %q", at, nameRe, p.Name)
		}
		if !prefixRe.MatchString(p.ToolPrefix) {
			bad("%s.toolPrefix must match %s, got %q", at, prefixRe, p.ToolPrefix)
		}
		names[p.Name] = true
		if !absURL(p.Origin, false) {
			bad("%s.origin must be scheme://host[:port], got %q", at, p.Origin)
		}
		if !absURL(p.AuthURL, true) || !strings.HasSuffix(p.AuthURL, "/_/mcp/auth") {
			bad("%s.authUrl must be an absolute URL ending in /_/mcp/auth, got %q", at, p.AuthURL)
		}
		for _, h := range p.Hosts {
			if other, dup := hosts[strings.ToLower(h)]; dup {
				bad("%s.hosts: %q is already used by product %q", at, h, other)
			}
			hosts[strings.ToLower(h)] = p.Name
		}
		for f, re := range map[string]string{"loginUrlPattern": p.Session.LoginURLPattern,
			"loggedInPattern": p.Session.LoggedInPattern, "identity.regex": p.Session.Identity.Regex} {
			r, err := regexp.Compile(re)
			if err != nil {
				bad("%s.session.%s: %v", at, f, err)
			} else if f == "identity.regex" && re != "" && r.NumSubexp() < 1 {
				bad("%s.session.identity.regex needs a capture group for the user ID", at)
			}
		}
		if p.LoginURL != "" {
			if u, err := url.Parse(p.LoginURL); err != nil || u.Host == "" || (u.Scheme != "https" && u.Scheme != "http") {
				bad("%s.redirect_uri must be an absolute URL, got %q", at, p.LoginURL)
			}
		}
		if d := p.Session.MaxAge.Duration; d != -1 && d < time.Minute {
			bad("%s.session.maxAge must be at least 1m, or -1 for no limit", at)
		}
		if p.Session.Settle.Duration > 20*time.Second {
			bad("%s.session.settle must be at most 20s", at)
		}
		if m := p.Session.RefreshMode; m != "http" && m != "browser" {
			bad("%s.session.refreshMode must be http or browser, got %q", at, m)
		}
		if p.Session.RefreshInterval.Duration < 5*time.Second {
			bad("%s.session.refreshInterval must be at least 5s", at)
		}
		seen := map[string]bool{"session": true, "open": true, "browser": true, "signin": true}
		for j, t := range p.Tools {
			tat := fmt.Sprintf("%s.tools[%d]", at, j)
			if !toolRe.MatchString(t.Name) || seen[t.Name] {
				bad("%s.name must match %s, be unique and not session, open, browser or signin; got %q", tat, toolRe, t.Name)
			}
			seen[t.Name] = true
			if t.Description == "" || len(t.Steps) == 0 {
				bad("%s: description and steps are required", tat)
			}
			for _, pa := range t.Params {
				if !toolRe.MatchString(pa.Name) {
					bad("%s.params: name %q must match %s", tat, pa.Name, toolRe)
				}
				switch pa.Type {
				case "", "string", "integer", "boolean":
				default:
					bad("%s.params.%s: type must be string, integer or boolean", tat, pa.Name)
				}
			}
			for k, st := range t.Steps {
				if err := st.Check(true); err != nil {
					bad("%s.steps[%d]: %v", tat, k, err)
				}
				if _, err := st.Render(map[string]any{}); err != nil {
					bad("%s.steps[%d]: template: %v", tat, k, err)
				}
			}
		}
	}
}

// Check validates the shape of a step. Steps given by the model may not use
// eval unless the product allows it.
func (s Step) Check(allowEval bool) error {
	need := func(field, v string) error {
		if strings.TrimSpace(v) == "" {
			return fmt.Errorf("%s needs %s", s.Action, field)
		}
		return nil
	}
	switch s.Action {
	case "goto":
		return need("url", s.URL)
	case "click":
		return need("selector", s.Selector)
	case "fill":
		return need("selector", s.Selector)
	case "press":
		return need("key", s.Key)
	case "wait":
		if s.Selector == "" && s.Ms <= 0 {
			return errors.New("wait needs selector or ms")
		}
		if s.Ms > 30000 {
			return errors.New("wait: ms must be at most 30000")
		}
	case "text", "html", "snapshot", "screenshot":
	case "eval":
		if !allowEval {
			return errors.New("eval steps are not allowed for this product")
		}
		return need("script", s.Script)
	default:
		return fmt.Errorf("unknown action %q (one of %s)", s.Action, strings.Join(StepActions, ", "))
	}
	return nil
}

var stepFuncs = template.FuncMap{
	"query": func(v any) string { return url.QueryEscape(fmt.Sprint(v)) },
	"path":  func(v any) string { return url.PathEscape(fmt.Sprint(v)) },
	"js": func(v any) (string, error) {
		b, err := json.Marshal(v)
		return string(b), err
	},
}

// Render fills the templates of a configured step with the tool arguments.
func (s Step) Render(args map[string]any) (Step, error) {
	out := s
	for _, f := range []*string{&out.URL, &out.Selector, &out.Value, &out.Script} {
		if !strings.Contains(*f, "{{") {
			continue
		}
		t, err := template.New("step").Funcs(stepFuncs).Option("missingkey=zero").Parse(*f)
		if err != nil {
			return out, err
		}
		var b strings.Builder
		if err := t.Execute(&b, args); err != nil {
			return out, err
		}
		*f = strings.ReplaceAll(b.String(), "<no value>", "")
	}
	return out, nil
}

// Legacy reports whether the OAuth mode (an upstream identity provider and
// the oa_* tools at the root path) is configured.
func (c *Config) Legacy() bool { return c.Upstream.ClientID != "" }

// ProductPath is the path of a product on Server.Addr.
func (c *Config) ProductPath(name string) string { return "/_/connector/" + name }

// PublicBase is the address under which the request reached Server.Addr: the
// trusted address a proxy forwarded, else scheme and Host of the request.
// It has no trailing slash and no connector path.
func (c *Config) PublicBase(r *http.Request) string {
	first := func(h string) string {
		v, _, _ := strings.Cut(r.Header.Get(h), ",")
		return strings.TrimSpace(v)
	}
	scheme := "http"
	if r.TLS != nil {
		scheme = "https"
	}
	if p := strings.ToLower(first("X-Forwarded-Proto")); p == "https" || p == "http" {
		scheme = p
	}
	host, prefix := first("X-Forwarded-Host"), strings.TrimRight(first("X-Forwarded-Prefix"), "/")
	if (host != "" || prefix != "") && !strings.ContainsAny(host+prefix, " \"'<>\\?#") && !strings.Contains(prefix, "..") &&
		(prefix == "" || strings.HasPrefix(prefix, "/")) {
		if host == "" {
			host = r.Host
		}
		// A public proxy is reached over https; the request's own scheme is
		// tried second (local set-ups).
		for _, cand := range []string{"https://" + host + prefix, scheme + "://" + host + prefix} {
			for _, t := range c.Server.TrustedBases {
				if ok, _ := path.Match(t, cand); ok {
					return cand
				}
			}
		}
	}
	return scheme + "://" + r.Host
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
