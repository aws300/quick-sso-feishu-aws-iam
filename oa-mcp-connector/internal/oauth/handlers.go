package oauth

import (
	"context"
	"crypto/subtle"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html/template"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

const txnCookie = "mcp_oauth_txn"

// Routes registers the OAuth and metadata endpoints on mux.
func (s *Service) Routes(mux *http.ServeMux) {
	mux.HandleFunc("GET /.well-known/oauth-protected-resource", s.protectedResource)
	mux.HandleFunc("GET /.well-known/oauth-protected-resource/mcp", s.protectedResource)
	mux.HandleFunc("GET /.well-known/oauth-authorization-server", s.authorizationServer)
	// MCP clients (Claude Code, Kiro) look for the metadata of an issuer with
	// a path at the host root first, which a path-prefixed deployment cannot
	// serve, and then here.
	mux.HandleFunc("GET /.well-known/openid-configuration", s.authorizationServer)
	mux.HandleFunc("GET /oauth/authorize", s.authorize)
	mux.HandleFunc("GET /oauth/callback", s.callback)
	mux.HandleFunc("POST /oauth/consent", s.consent)
	mux.HandleFunc("POST /oauth/token", s.token)
	mux.HandleFunc("POST /oauth/revoke", s.revoke)
}

// PRMURL is the protected resource metadata URL named in the 401 challenge.
func (s *Service) PRMURL(ctx context.Context) string {
	return s.Base(ctx) + "/.well-known/oauth-protected-resource/mcp"
}

// Challenge is the WWW-Authenticate value of a 401 from /mcp (RFC 9728 5.1).
func (s *Service) Challenge(ctx context.Context, errCode string) string {
	v := fmt.Sprintf(`Bearer realm="oa-mcp", resource_metadata=%q, scope=%q`, s.PRMURL(ctx),
		strings.Join(s.cfg.OAuth.Scopes, " "))
	if errCode != "" {
		v += fmt.Sprintf(`, error=%q`, errCode)
	}
	return v
}

type principalKey struct{}

// Caller returns the principal that Bearer put into the request context.
func Caller(ctx context.Context) *Principal {
	p, _ := ctx.Value(principalKey{}).(*Principal)
	return p
}

// Bearer admits requests with a valid token of this server; anything else
// gets 401 with the resource metadata URL (RFC 9728), which is how Quick
// discovers the authorization server.
func (s *Service) Bearer(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var tok string
		for _, name := range s.cfg.Server.AuthHeaders {
			v := r.Header.Get(name)
			if len(v) > 7 && strings.EqualFold(v[:7], "bearer ") {
				tok = strings.TrimSpace(v[7:])
				break
			}
		}
		if tok == "" {
			w.Header().Set("WWW-Authenticate", s.Challenge(r.Context(), ""))
			http.Error(w, `{"error":"invalid_token","error_description":"Bearer token required"}`, http.StatusUnauthorized)
			return
		}
		p := s.Verify(r.Context(), tok)
		if p == nil {
			s.log.Info("token rejected", "event", "invalid_token")
			w.Header().Set("WWW-Authenticate", s.Challenge(r.Context(), "invalid_token"))
			http.Error(w, `{"error":"invalid_token","error_description":"token unknown, expired or revoked"}`,
				http.StatusUnauthorized)
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), principalKey{}, p)))
	})
}

// ---------------------------------------------------------------- metadata

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func oauthError(w http.ResponseWriter, status int, code, desc string) {
	writeJSON(w, status, map[string]string{"error": code, "error_description": desc})
}

func (s *Service) protectedResource(w http.ResponseWriter, r *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"resource":                 s.Resource(r.Context()),
		"authorization_servers":    []string{s.Base(r.Context())},
		"scopes_supported":         s.cfg.OAuth.Scopes,
		"bearer_methods_supported": []string{"header"},
		"resource_name":            s.name,
	})
}

func (s *Service) authorizationServer(w http.ResponseWriter, r *http.Request) {
	b := s.Base(r.Context())
	writeJSON(w, http.StatusOK, map[string]any{
		"issuer":                                     b,
		"authorization_endpoint":                     b + "/oauth/authorize",
		"token_endpoint":                             b + "/oauth/token",
		"revocation_endpoint":                        b + "/oauth/revoke",
		"response_types_supported":                   []string{"code"},
		"grant_types_supported":                      []string{"authorization_code", "refresh_token"},
		"code_challenge_methods_supported":           []string{"S256"},
		"token_endpoint_auth_methods_supported":      []string{"client_secret_basic", "client_secret_post", "none"},
		"revocation_endpoint_auth_methods_supported": []string{"client_secret_basic", "client_secret_post", "none"},
		"scopes_supported":                           s.cfg.OAuth.Scopes,
	})
}

// ---------------------------------------------------------------- authorize

func page(w http.ResponseWriter, status int, title, msg string) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Frame-Options", "DENY")
	w.WriteHeader(status)
	_ = pageTmpl.Execute(w, map[string]string{"Title": title, "Msg": msg})
}

func redirectError(w http.ResponseWriter, r *http.Request, redirectURI, state, code, desc string) {
	q := url.Values{"error": {code}, "error_description": {desc}}
	if state != "" {
		q.Set("state", state)
	}
	http.Redirect(w, r, appendQuery(redirectURI, q), http.StatusFound)
}

func appendQuery(u string, q url.Values) string {
	if strings.Contains(u, "?") {
		return u + "&" + q.Encode()
	}
	return u + "?" + q.Encode()
}

func (s *Service) authorize(w http.ResponseWriter, r *http.Request) {
	q := r.URL.Query()
	cl, ok := s.cfg.Client(q.Get("client_id"))
	redirectURI := q.Get("redirect_uri")
	// Never redirect to an unregistered address (open redirect / code theft).
	if !ok || !redirectAllowed(cl, redirectURI) {
		s.log.Warn("authorize rejected", "event", "authorize_failed", "reason", "unknown client or redirect_uri",
			"client_id", q.Get("client_id"), "redirect_uri", redirectURI)
		page(w, http.StatusBadRequest, "Sign-in request rejected", "Unknown client or redirect address.")
		return
	}
	state := q.Get("state")
	ch := q.Get("code_challenge")
	switch {
	case q.Get("response_type") != "code":
		redirectError(w, r, redirectURI, state, "unsupported_response_type", "only code is supported")
		return
	case q.Get("code_challenge_method") != "S256" || len(ch) < 43 || len(ch) > 128:
		redirectError(w, r, redirectURI, state, "invalid_request", "PKCE with S256 is required")
		return
	case !s.sameResource(r.Context(), q.Get("resource")):
		redirectError(w, r, redirectURI, state, "invalid_target", "unknown resource")
		return
	}
	var verifier, upChallenge string
	if s.bridge == nil {
		verifier, upChallenge = s.up.NewVerifier()
	}
	id := upstream.Random(24)
	t := txn{ClientID: cl.ClientID, RedirectURI: redirectURI, State: state, Challenge: ch,
		Scope: s.grantScope(q.Get("scope")), UpVerifier: verifier, Base: s.Base(r.Context())}
	if err := s.put(r.Context(), "txn#"+id, t, s.cfg.OAuth.TransactionTTL.Duration); err != nil {
		page(w, http.StatusInternalServerError, "Error", "Please try again.")
		return
	}
	// Bind the transaction to this browser (login CSRF): the upstream callback
	// and the consent POST must come with the same cookie.
	http.SetCookie(w, &http.Cookie{Name: txnCookie, Value: id, Path: cookiePath(t.Base), HttpOnly: true,
		Secure: *s.cfg.Server.SecureCookies || strings.HasPrefix(t.Base, "https://"), SameSite: http.SameSiteLaxMode,
		MaxAge: int(s.cfg.OAuth.TransactionTTL.Seconds())})
	s.log.Info("authorize", "event", "authorize", "client_id", cl.ClientID, "scope", t.Scope)
	if s.bridge != nil {
		http.Redirect(w, r, s.bridge.AuthURL(id), http.StatusFound)
		return
	}
	http.Redirect(w, r, s.up.AuthURL(id, upChallenge), http.StatusFound)
}

// cookiePath is /oauth under the public base path (a reverse proxy may mount
// the service below a prefix).
func cookiePath(base string) string {
	u, err := url.Parse(base)
	if err != nil {
		return "/oauth"
	}
	return strings.TrimRight(u.Path, "/") + "/oauth"
}

// redirectAllowed is an exact match, with one exception: a public client
// (a native application such as a CLI) listening on a loopback address picks
// its port when it starts, so for a registered http loopback URI the port is
// not compared (RFC 8252 section 7.3). Host, path and query still are.
func redirectAllowed(cl config.Client, v string) bool {
	if exact(cl.RedirectURIs, v) {
		return true
	}
	if !cl.Public {
		return false
	}
	got, err := url.Parse(v)
	if err != nil || got.Scheme != "http" || got.User != nil || got.Fragment != "" || !loopback(got.Hostname()) {
		return false
	}
	for _, x := range cl.RedirectURIs {
		reg, err := url.Parse(x)
		if err == nil && reg.Scheme == "http" && reg.Hostname() == got.Hostname() && reg.Path == got.Path &&
			reg.RawQuery == got.RawQuery {
			return true
		}
	}
	return false
}

func loopback(host string) bool {
	return host == "127.0.0.1" || host == "::1" || host == "localhost"
}

func exact(list []string, v string) bool {
	for _, x := range list {
		if x == v {
			return true
		}
	}
	return false
}

func (s *Service) cookieTxn(r *http.Request, id string) bool {
	c, err := r.Cookie(txnCookie)
	return err == nil && id != "" && subtle.ConstantTimeCompare([]byte(c.Value), []byte(id)) == 1
}

// ---------------------------------------------------------------- upstream callback

func (s *Service) callback(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	q := r.URL.Query()
	id := q.Get("state")
	if !s.cookieTxn(r, id) {
		page(w, http.StatusBadRequest, "Sign-in request rejected",
			"This sign-in was not started in this browser, or it expired. Start again from the application that asked you to sign in.")
		return
	}
	var t txn
	if err := s.take(ctx, "txn#"+id, &t); err != nil {
		page(w, http.StatusBadRequest, "Sign-in expired", "Start again from the application that asked you to sign in.")
		return
	}
	if e := q.Get("error"); e != "" {
		s.log.Info("upstream sign-in cancelled", "event", "authorize_failed", "reason", e)
		redirectError(w, r, t.RedirectURI, t.State, "access_denied", "sign-in was cancelled")
		return
	}
	if s.bridge != nil {
		// The user was identified and gave consent on the OA host.
		sub, name, err := s.bridge.Redeem(ctx, id, q.Get("code"))
		if err != nil || sub == "" {
			s.log.Warn("bridge code refused", "event", "authorize_failed", "reason", fmt.Sprint(err))
			page(w, http.StatusBadRequest, "Sign-in failed", "The sign-in could not be completed. Start again from the application that asked you to sign in.")
			return
		}
		t.Subject, t.Name = sub, name
		s.finish(w, r, t)
		return
	}
	tok, err := s.up.Exchange(ctx, q.Get("code"), t.UpVerifier)
	if err != nil {
		s.log.Warn("upstream exchange failed", "event", "authorize_failed", "reason", err.Error())
		page(w, http.StatusBadGateway, "Sign-in failed", "The identity provider did not accept the sign-in. Start again.")
		return
	}
	info, err := s.up.UserInfo(ctx, tok.AccessToken)
	if err != nil {
		s.log.Warn("upstream userinfo failed", "event", "authorize_failed", "reason", err.Error())
		page(w, http.StatusBadGateway, "Sign-in failed", "Could not read your profile. Start again.")
		return
	}
	sub, email, name, reason := s.identity(info)
	if reason != "" {
		s.log.Warn("upstream identity refused", "event", "authorize_failed", "reason", reason, "email", email)
		redirectError(w, r, t.RedirectURI, t.State, "access_denied", reason)
		return
	}
	if err := s.saveGrant(ctx, sub, grant{Token: *tok, Email: email, Name: name, Updated: s.now()}); err != nil {
		page(w, http.StatusInternalServerError, "Error", "Please try again.")
		return
	}
	t.Subject, t.Email, t.Name = sub, email, name
	if !*s.cfg.OAuth.Consent {
		s.finish(w, r, t)
		return
	}
	if err := s.put(ctx, "consent#"+id, t, s.cfg.OAuth.TransactionTTL.Duration); err != nil {
		page(w, http.StatusInternalServerError, "Error", "Please try again.")
		return
	}
	cl, _ := s.cfg.Client(t.ClientID)
	s.consentPage(w, id, cl, t)
}

// identity applies subjectClaim and the domain limit to the userinfo claims.
func (s *Service) identity(info map[string]any) (sub, email, name, reason string) {
	str := func(k string) string {
		switch v := info[k].(type) {
		case string:
			return v
		case float64:
			return fmt.Sprintf("%.0f", v)
		}
		return ""
	}
	sub, email, name = str(s.cfg.Upstream.SubjectClaim), strings.ToLower(str("email")), str("name")
	if sub == "" {
		return "", email, name, "the identity provider returned no " + s.cfg.Upstream.SubjectClaim
	}
	if d := s.cfg.Upstream.AllowedEmailDomains; len(d) > 0 {
		verified, _ := info["email_verified"].(bool)
		if v, ok := info["email_verified"].(string); ok {
			verified = v == "true"
		}
		if email == "" || !verified || !exact(d, email[strings.LastIndex(email, "@")+1:]) {
			return "", email, name, "this account is not allowed"
		}
	}
	return sub, email, name, ""
}

// finish issues the single-use code and returns to the client.
func (s *Service) finish(w http.ResponseWriter, r *http.Request, t txn) {
	c := upstream.Random(32)
	err := s.put(r.Context(), "code#"+hash(c), code{ClientID: t.ClientID, RedirectURI: t.RedirectURI,
		Challenge: t.Challenge, Scope: t.Scope, Subject: t.Subject, Email: t.Email, Name: t.Name, Base: t.Base},
		s.cfg.OAuth.CodeTTL.Duration)
	if err != nil {
		page(w, http.StatusInternalServerError, "Error", "Please try again.")
		return
	}
	http.SetCookie(w, &http.Cookie{Name: txnCookie, Path: cookiePath(t.Base), MaxAge: -1, HttpOnly: true,
		Secure: *s.cfg.Server.SecureCookies || strings.HasPrefix(t.Base, "https://"), SameSite: http.SameSiteLaxMode})
	s.log.Info("authorized", "event", "authorize_ok", "sub", t.Subject, "client_id", t.ClientID, "scope", t.Scope)
	q := url.Values{"code": {c}, "iss": {t.Base}}
	if t.State != "" {
		q.Set("state", t.State)
	}
	http.Redirect(w, r, appendQuery(t.RedirectURI, q), http.StatusFound)
}

// ---------------------------------------------------------------- consent

func (s *Service) consentPage(w http.ResponseWriter, id string, cl config.Client, t txn) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("X-Frame-Options", "DENY")
	// form-action also governs the redirect that answers the form: Allow and
	// Deny both end in a 302 to the client, so its origin must be listed
	// (Chrome blocks the redirect to Quick otherwise).
	host, target := t.RedirectURI, ""
	if u, err := url.Parse(t.RedirectURI); err == nil {
		host = u.Host
		if u.Host != "" {
			target = " " + u.Scheme + "://" + u.Host
		} else {
			target = " " + u.Scheme + ":"
		}
	}
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'"+target)
	name := cl.Name
	if name == "" {
		name = cl.ClientID
	}
	_ = consentTmpl.Execute(w, map[string]any{
		"Resource": s.name, "Client": name, "Host": host, "User": firstNonEmpty(t.Email, t.Subject),
		"Scopes": strings.Fields(t.Scope), "Txn": id, "Action": t.Base + "/oauth/consent", "CSRF": s.seal.Tag("consent|" + id),
	})
}

func firstNonEmpty(v ...string) string {
	for _, x := range v {
		if x != "" {
			return x
		}
	}
	return ""
}

func (s *Service) consent(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		page(w, http.StatusBadRequest, "Bad request", "")
		return
	}
	id := r.PostForm.Get("txn")
	if !s.cookieTxn(r, id) || !s.seal.Check("consent|"+id, r.PostForm.Get("csrf")) {
		page(w, http.StatusBadRequest, "Sign-in request rejected", "Start again from the application that asked you to sign in.")
		return
	}
	var t txn
	if err := s.take(r.Context(), "consent#"+id, &t); err != nil {
		page(w, http.StatusBadRequest, "Sign-in expired", "Start again from the application that asked you to sign in.")
		return
	}
	if r.PostForm.Get("action") != "allow" {
		s.log.Info("consent denied", "event", "consent_denied", "sub", t.Subject)
		redirectError(w, r, t.RedirectURI, t.State, "access_denied", "the user denied access")
		return
	}
	s.finish(w, r, t)
}

// ---------------------------------------------------------------- token

// client authenticates the caller of /oauth/token and /oauth/revoke:
// client_secret_basic (in any configured auth header), client_secret_post,
// or none for a public client.
func (s *Service) client(r *http.Request) (config.Client, bool) {
	id, secret, basic := "", "", false
	for _, h := range s.cfg.Server.AuthHeaders {
		v := r.Header.Get(h)
		if len(v) > 6 && strings.EqualFold(v[:6], "basic ") {
			raw, err := base64.StdEncoding.DecodeString(strings.TrimSpace(v[6:]))
			if err != nil {
				return config.Client{}, false
			}
			u, p, _ := strings.Cut(string(raw), ":")
			id, _ = url.QueryUnescape(u) // RFC 6749 2.3.1: form-urlencoded before base64
			secret, _ = url.QueryUnescape(p)
			basic = true
			break
		}
	}
	if !basic {
		id, secret = r.PostForm.Get("client_id"), r.PostForm.Get("client_secret")
	}
	cl, ok := s.cfg.Client(id)
	if !ok {
		return config.Client{}, false
	}
	if secret == "" {
		return cl, cl.Public
	}
	got := hash(secret)
	for _, want := range cl.ClientSecretSHA256 {
		wb, _ := hex.DecodeString(want)
		gb, _ := hex.DecodeString(got)
		if subtle.ConstantTimeCompare(wb, gb) == 1 {
			return cl, true
		}
	}
	return config.Client{}, false
}

func (s *Service) token(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		oauthError(w, http.StatusBadRequest, "invalid_request", "form body expected")
		return
	}
	cl, ok := s.client(r)
	if !ok {
		w.Header().Set("WWW-Authenticate", `Basic realm="oa-mcp"`)
		s.log.Warn("token: client authentication failed", "event", "invalid_client")
		oauthError(w, http.StatusUnauthorized, "invalid_client", "client authentication failed")
		return
	}
	f := r.PostForm
	if !s.sameResource(r.Context(), f.Get("resource")) {
		oauthError(w, http.StatusBadRequest, "invalid_target", "unknown resource")
		return
	}
	switch f.Get("grant_type") {
	case "authorization_code":
		s.tokenFromCode(w, r, cl)
	case "refresh_token":
		s.tokenFromRefresh(w, r, cl)
	default:
		oauthError(w, http.StatusBadRequest, "unsupported_grant_type", "")
	}
}

func (s *Service) tokenFromCode(w http.ResponseWriter, r *http.Request, cl config.Client) {
	ctx, f := r.Context(), r.PostForm
	var c code
	if err := s.take(ctx, "code#"+hash(f.Get("code")), &c); err != nil { // single use
		oauthError(w, http.StatusBadRequest, "invalid_grant", "unknown, used or expired code")
		return
	}
	verifier := f.Get("code_verifier")
	switch {
	case c.ClientID != cl.ClientID:
		oauthError(w, http.StatusBadRequest, "invalid_grant", "code was issued to another client")
	case c.RedirectURI != f.Get("redirect_uri"):
		oauthError(w, http.StatusBadRequest, "invalid_grant", "redirect_uri does not match")
	case len(verifier) < 43 || len(verifier) > 128 ||
		subtle.ConstantTimeCompare([]byte(upstream.S256(verifier)), []byte(c.Challenge)) != 1:
		oauthError(w, http.StatusBadRequest, "invalid_grant", "PKCE verification failed")
	default:
		// Bound to the address the sign-in went through; the token endpoint
		// must be called under the same one.
		if c.Base != s.Base(ctx) {
			oauthError(w, http.StatusBadRequest, "invalid_grant", "code was issued under another address")
			return
		}
		resp, err := s.issue(ctx, token{Subject: c.Subject, Email: c.Email, Name: c.Name, ClientID: cl.ClientID,
			Scope: c.Scope, Family: upstream.Random(12), Resource: c.Base + "/mcp"})
		if err != nil {
			oauthError(w, http.StatusInternalServerError, "server_error", "")
			return
		}
		s.log.Info("token issued", "event", "token_issued", "sub", c.Subject, "client_id", cl.ClientID)
		writeJSON(w, http.StatusOK, resp)
	}
}

func (s *Service) tokenFromRefresh(w http.ResponseWriter, r *http.Request, cl config.Client) {
	ctx := r.Context()
	h := hash(r.PostForm.Get("refresh_token"))
	var t token
	if err := s.get(ctx, "rt#"+h, &t); err != nil {
		oauthError(w, http.StatusBadRequest, "invalid_grant", "unknown or expired refresh token")
		return
	}
	now := s.now()
	if t.ClientID != cl.ClientID || t.Expires <= now.UnixNano() || !s.sameResource(ctx, t.Resource) ||
		t.IssuedAt <= s.revokedAt(ctx, t.Subject) ||
		s.familyRevoked(ctx, t.Family) {
		oauthError(w, http.StatusBadRequest, "invalid_grant", "refresh token revoked")
		return
	}
	first, err := s.kv.SetNX(ctx, "rot#"+h, []byte(fmt.Sprint(now.UnixNano())), s.cfg.OAuth.RefreshTokenTTL.Duration)
	if err != nil {
		oauthError(w, http.StatusInternalServerError, "server_error", "")
		return
	}
	if !first {
		// Reused. Within the grace period a retry of the same request is
		// allowed; after it the token was stolen or replayed: revoke the
		// whole family (RFC 9700 4.14.2).
		var at int64
		if b, err := s.kv.Get(ctx, "rot#"+h); err == nil {
			_, _ = fmt.Sscan(string(b), &at)
		}
		if now.Sub(time.Unix(0, at)) > s.cfg.OAuth.RefreshReuseGrace.Duration {
			_ = s.kv.Set(ctx, "fam#"+t.Family, []byte("1"), s.cfg.OAuth.RefreshTokenTTL.Duration)
			s.log.Error("refresh token reused after rotation; family revoked", "event", "refresh_reuse",
				"sub", t.Subject, "client_id", cl.ClientID)
			oauthError(w, http.StatusBadRequest, "invalid_grant", "refresh token already used")
			return
		}
	}
	resp, err := s.issue(ctx, token{Subject: t.Subject, Email: t.Email, Name: t.Name, ClientID: cl.ClientID,
		Scope: t.Scope, Family: t.Family, Resource: t.Resource})
	if err != nil {
		oauthError(w, http.StatusInternalServerError, "server_error", "")
		return
	}
	s.log.Info("token refreshed", "event", "token_refreshed", "sub", t.Subject, "client_id", cl.ClientID)
	writeJSON(w, http.StatusOK, resp)
}

// revoke implements RFC 7009: always 200 for an authenticated client.
func (s *Service) revoke(w http.ResponseWriter, r *http.Request) {
	if err := r.ParseForm(); err != nil {
		oauthError(w, http.StatusBadRequest, "invalid_request", "")
		return
	}
	cl, ok := s.client(r)
	if !ok {
		oauthError(w, http.StatusUnauthorized, "invalid_client", "")
		return
	}
	ctx, h := r.Context(), hash(r.PostForm.Get("token"))
	var t token
	if err := s.get(ctx, "rt#"+h, &t); err == nil && t.ClientID == cl.ClientID {
		_ = s.kv.Set(ctx, "fam#"+t.Family, []byte("1"), s.cfg.OAuth.RefreshTokenTTL.Duration)
		_ = s.kv.Delete(ctx, "rt#"+h)
	} else if err := s.get(ctx, "at#"+h, &t); err == nil && t.ClientID == cl.ClientID {
		_ = s.kv.Delete(ctx, "at#"+h)
	} else if err != nil && !errors.Is(err, store.ErrNotFound) {
		oauthError(w, http.StatusInternalServerError, "server_error", "")
		return
	}
	s.log.Info("token revoked", "event", "token_revoked", "client_id", cl.ClientID)
	w.WriteHeader(http.StatusOK)
}

// ---------------------------------------------------------------- pages

var pageTmpl = template.Must(template.New("p").Parse(`<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{{.Title}}</title>
<body style="font:16px system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;color:#1d1d1f">
<h1 style="font-size:1.3rem">{{.Title}}</h1><p>{{.Msg}}</p></body></html>`))

var consentTmpl = template.Must(template.New("c").Parse(`<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Allow access</title>
<body style="font:16px system-ui,sans-serif;max-width:32rem;margin:4rem auto;padding:0 1rem;color:#1d1d1f">
<h1 style="font-size:1.3rem">Allow {{.Client}} to use {{.Resource}}?</h1>
<p>Signed in as <b>{{.User}}</b>. {{.Client}} ({{.Host}}) will act as you with these permissions:</p>
<ul>{{range .Scopes}}<li><code>{{.}}</code></li>{{end}}</ul>
<form method="post" action="{{.Action}}">
<input type="hidden" name="txn" value="{{.Txn}}"><input type="hidden" name="csrf" value="{{.CSRF}}">
<button name="action" value="allow" style="font-size:1rem;padding:.5rem 1.2rem">Allow</button>
<button name="action" value="deny" style="font-size:1rem;padding:.5rem 1.2rem">Deny</button>
</form></body></html>`))
