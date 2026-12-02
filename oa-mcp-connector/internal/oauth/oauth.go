// Package oauth is the OAuth 2.1 authorization server Amazon Quick talks to,
// and the custody of the upstream (OA / Google) tokens behind it.
//
// Two OAuth exchanges, never mixed (design document section 5, mode 1B):
//
//	Quick  --PKCE1, resource-->  this AS  --PKCE2-->  upstream IdP
//
// Quick only ever receives tokens this server issued: opaque, bound to the
// MCP resource, access 1 h, refresh 30 days and rotated. The upstream tokens
// stay here, sealed with AES-GCM, and are used by the tools on the user's
// behalf. This is what the MCP authorization spec requires ("MUST NOT pass
// through" tokens of another audience).
//
// Records (keys in the store, tokens and codes under their SHA-256):
//
//	txn#<id>       sign-in transaction, from /oauth/authorize to the upstream callback
//	consent#<id>   the same after the upstream sign-in, until the user allows or denies
//	code#<h>       authorization code, single use, 60 s
//	at#<h>         access token
//	rt#<h>         refresh token; rot#<h> marks it rotated (reuse detection)
//	fam#<family>   a revoked refresh family (reuse after the grace period)
//	rev#<sub>      every token of the subject issued before this time is revoked
//	grant#<sub>    sealed upstream tokens and profile of the subject
package oauth

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

// ErrReauth means the user's upstream authorization is gone; the user has
// to sign in again from the Quick connector page.
var ErrReauth = errors.New("authorization expired: sign in again from the connector")

// Upstream is what the service needs from the identity provider client.
type Upstream interface {
	NewVerifier() (verifier, challenge string)
	AuthURL(state, challenge string) string
	Exchange(ctx context.Context, code, verifier string) (*upstream.Token, error)
	Refresh(ctx context.Context, refreshToken string) (*upstream.Token, error)
	UserInfo(ctx context.Context, accessToken string) (map[string]any, error)
}

// Service is the authorization server.
type Service struct {
	cfg  *config.Config
	kv   store.KV
	seal *seal.Sealer
	up   Upstream
	log  *slog.Logger
	now  func() time.Time
}

// New builds the service.
func New(cfg *config.Config, kv store.KV, s *seal.Sealer, up Upstream, log *slog.Logger) *Service {
	return &Service{cfg: cfg, kv: kv, seal: s, up: up, log: log, now: time.Now}
}

// Principal is the caller of an MCP request.
type Principal struct {
	Subject  string   `json:"sub"`
	Email    string   `json:"email,omitempty"`
	Name     string   `json:"name,omitempty"`
	ClientID string   `json:"client_id"`
	Scopes   []string `json:"scopes"`
}

// HasScope reports whether the token carries scope.
func (p *Principal) HasScope(scope string) bool {
	for _, s := range p.Scopes {
		if s == scope {
			return true
		}
	}
	return false
}

// ---------------------------------------------------------------- records

type txn struct {
	ClientID    string `json:"client_id"`
	RedirectURI string `json:"redirect_uri"`
	State       string `json:"state"`
	Challenge   string `json:"code_challenge"`
	Scope       string `json:"scope"`
	UpVerifier  string `json:"up_verifier,omitempty"`
	// Filled in by the upstream callback (consent# record).
	Subject string `json:"sub,omitempty"`
	Email   string `json:"email,omitempty"`
	Name    string `json:"name,omitempty"`
}

type code struct {
	ClientID    string `json:"client_id"`
	RedirectURI string `json:"redirect_uri"`
	Challenge   string `json:"code_challenge"`
	Scope       string `json:"scope"`
	Subject     string `json:"sub"`
	Email       string `json:"email,omitempty"`
	Name        string `json:"name,omitempty"`
}

type token struct {
	Subject  string `json:"sub"`
	Email    string `json:"email,omitempty"`
	Name     string `json:"name,omitempty"`
	ClientID string `json:"client_id"`
	Scope    string `json:"scope"`
	Resource string `json:"resource"`
	Family   string `json:"family"`
	IssuedAt int64  `json:"iat"` // unix nanoseconds
	Expires  int64  `json:"exp"` // unix nanoseconds
}

// grant is sealed before it is stored.
type grant struct {
	Token   upstream.Token `json:"token"`
	Email   string         `json:"email,omitempty"`
	Name    string         `json:"name,omitempty"`
	Updated time.Time      `json:"updated"`
}

// ---------------------------------------------------------------- helpers

func hash(v string) string {
	h := sha256.Sum256([]byte(v))
	return hex.EncodeToString(h[:])
}

func (s *Service) put(ctx context.Context, key string, v any, ttl time.Duration) error {
	b, err := json.Marshal(v)
	if err != nil {
		return err
	}
	return s.kv.Set(ctx, key, b, ttl)
}

func (s *Service) get(ctx context.Context, key string, v any) error {
	b, err := s.kv.Get(ctx, key)
	if err != nil {
		return err
	}
	return json.Unmarshal(b, v)
}

func (s *Service) take(ctx context.Context, key string, v any) error {
	b, err := s.kv.Take(ctx, key)
	if err != nil {
		return err
	}
	return json.Unmarshal(b, v)
}

// sameResource compares RFC 8707 resource values leniently (case of scheme
// and host, a trailing slash). An absent resource means this server; whether
// Quick sends it on refresh is not documented.
func (s *Service) sameResource(v string) bool {
	if v == "" {
		return true
	}
	norm := func(x string) string { return strings.ToLower(strings.TrimRight(x, "/")) }
	return norm(v) == norm(s.cfg.Resource()) || norm(v) == norm(s.cfg.Server.PublicBaseURL)
}

// grantScope keeps the requested scopes this server knows; unknown ones are
// dropped instead of failing (Quick may ask for a default scope). No scope
// means all.
func (s *Service) grantScope(requested string) string {
	known := map[string]bool{}
	for _, sc := range s.cfg.OAuth.Scopes {
		known[sc] = true
	}
	var out []string
	for _, sc := range strings.Fields(requested) {
		if known[sc] {
			out = append(out, sc)
			delete(known, sc)
		}
	}
	if len(out) == 0 {
		return strings.Join(s.cfg.OAuth.Scopes, " ")
	}
	return strings.Join(out, " ")
}

func (s *Service) revokedAt(ctx context.Context, sub string) int64 {
	b, err := s.kv.Get(ctx, "rev#"+sub)
	if err != nil {
		return 0
	}
	n, _ := strconv.ParseInt(string(b), 10, 64)
	return n
}

func (s *Service) familyRevoked(ctx context.Context, fam string) bool {
	_, err := s.kv.Get(ctx, "fam#"+fam)
	return err == nil
}

// ---------------------------------------------------------------- tokens

// Verify resolves a Bearer token presented to /mcp. It returns nil for any
// token that is unknown, expired, bound to another resource or revoked.
func (s *Service) Verify(ctx context.Context, bearer string) *Principal {
	if bearer == "" {
		return nil
	}
	var t token
	if err := s.get(ctx, "at#"+hash(bearer), &t); err != nil {
		return nil
	}
	now := s.now().UnixNano()
	if t.Expires <= now || !s.sameResource(t.Resource) || t.IssuedAt <= s.revokedAt(ctx, t.Subject) ||
		s.familyRevoked(ctx, t.Family) {
		return nil
	}
	return &Principal{Subject: t.Subject, Email: t.Email, Name: t.Name, ClientID: t.ClientID,
		Scopes: strings.Fields(t.Scope)}
}

type tokenResponse struct {
	AccessToken  string `json:"access_token"`
	TokenType    string `json:"token_type"`
	ExpiresIn    int64  `json:"expires_in"`
	RefreshToken string `json:"refresh_token"`
	Scope        string `json:"scope"`
}

func (s *Service) issue(ctx context.Context, base token) (*tokenResponse, error) {
	at, rt := upstream.Random(32), upstream.Random(48)
	now := s.now()
	a := base
	a.IssuedAt, a.Expires = now.UnixNano(), now.Add(s.cfg.OAuth.AccessTokenTTL.Duration).UnixNano()
	a.Resource = s.cfg.Resource()
	if err := s.put(ctx, "at#"+hash(at), a, s.cfg.OAuth.AccessTokenTTL.Duration); err != nil {
		return nil, err
	}
	r := a
	r.Expires = now.Add(s.cfg.OAuth.RefreshTokenTTL.Duration).UnixNano()
	if err := s.put(ctx, "rt#"+hash(rt), r, s.cfg.OAuth.RefreshTokenTTL.Duration); err != nil {
		return nil, err
	}
	return &tokenResponse{AccessToken: at, TokenType: "Bearer", RefreshToken: rt, Scope: a.Scope,
		ExpiresIn: int64(s.cfg.OAuth.AccessTokenTTL.Seconds())}, nil
}

// RevokeSubject invalidates every token of sub and forgets its upstream
// grant (upstream invalid_grant, offboarding).
func (s *Service) RevokeSubject(ctx context.Context, sub string) {
	ttl := s.cfg.OAuth.RefreshTokenTTL.Duration + time.Hour
	_ = s.kv.Set(ctx, "rev#"+sub, []byte(strconv.FormatInt(s.now().UnixNano(), 10)), ttl)
	_ = s.kv.Delete(ctx, "grant#"+sub)
	s.log.Warn("subject revoked", "event", "subject_revoked", "sub", sub)
}

// ---------------------------------------------------------------- upstream grant

func (s *Service) saveGrant(ctx context.Context, sub string, g grant) error {
	b, err := json.Marshal(g)
	if err != nil {
		return err
	}
	return s.kv.Set(ctx, "grant#"+sub, s.seal.Seal(b, []byte("grant|"+sub)), s.cfg.OAuth.RefreshTokenTTL.Duration)
}

func (s *Service) loadGrant(ctx context.Context, sub string) (*grant, error) {
	b, err := s.kv.Get(ctx, "grant#"+sub)
	if err != nil {
		return nil, err
	}
	plain, err := s.seal.Open(b, []byte("grant|"+sub))
	if err != nil {
		return nil, err
	}
	var g grant
	return &g, json.Unmarshal(plain, &g)
}

// UpstreamToken returns a valid upstream access token for sub, refreshing it
// when it expires within a minute. One replica refreshes at a time (the
// upstream may rotate its refresh token, and two concurrent refreshes would
// make one fail); the others wait and read the result. ErrReauth when the
// grant is gone or the upstream refused the refresh.
func (s *Service) UpstreamToken(ctx context.Context, sub string) (string, error) {
	for attempt := 0; attempt < 25; attempt++ {
		g, err := s.loadGrant(ctx, sub)
		if err != nil {
			return "", ErrReauth
		}
		if s.now().Add(time.Minute).Before(g.Token.Expiry) {
			return g.Token.AccessToken, nil
		}
		if g.Token.RefreshToken == "" {
			s.RevokeSubject(ctx, sub)
			return "", ErrReauth
		}
		ok, err := s.kv.SetNX(ctx, "lock#grant#"+sub, []byte("1"), 15*time.Second)
		if err != nil {
			return "", err
		}
		if !ok {
			select {
			case <-ctx.Done():
				return "", ctx.Err()
			case <-time.After(200 * time.Millisecond):
			}
			continue
		}
		t, err := s.up.Refresh(ctx, g.Token.RefreshToken)
		if errors.Is(err, upstream.ErrInvalidGrant) {
			_ = s.kv.Delete(ctx, "lock#grant#"+sub)
			s.RevokeSubject(ctx, sub)
			return "", ErrReauth
		}
		if err != nil {
			_ = s.kv.Delete(ctx, "lock#grant#"+sub)
			return "", err
		}
		g.Token, g.Updated = *t, s.now()
		err = s.saveGrant(ctx, sub, *g)
		_ = s.kv.Delete(ctx, "lock#grant#"+sub)
		if err != nil {
			return "", err
		}
		s.log.Info("upstream token refreshed", "event", "upstream_refreshed", "sub", sub)
		return t.AccessToken, nil
	}
	return "", errors.New("upstream refresh: timed out waiting for another refresh")
}

// UpstreamUserInfo calls the upstream userinfo endpoint as the user (used by
// the whoami tool to prove the custody of the upstream token works).
func (s *Service) UpstreamUserInfo(ctx context.Context, sub string) (map[string]any, error) {
	tok, err := s.UpstreamToken(ctx, sub)
	if err != nil {
		return nil, err
	}
	info, err := s.up.UserInfo(ctx, tok)
	if errors.Is(err, upstream.ErrInvalidGrant) {
		s.RevokeSubject(ctx, sub)
		return nil, ErrReauth
	}
	return info, err
}

// SetClock replaces the clock (tests: expiry and the refresh grace period).
func (s *Service) SetClock(now func() time.Time) { s.now = now }
