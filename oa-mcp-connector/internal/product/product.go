// Package product is one OA system of the browser mode (w3, fol...): its
// OAuth issuer, its cookie pool with the keeper, and the operations that run
// in a headless Chrome as the signed-in user.
//
// Three services share a product:
//
//	the auth page   on the OA host (auth port): captures the user's OA
//	                cookies and storage and identifies the user
//	the API         behind the proxy route (main port): OAuth for Quick,
//	                MCP and REST; each call runs steps in a new Chrome
//	the keeper      refreshes every session each minute, except while a
//	                Chrome is using it
package product

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"slices"
	"strings"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/browser"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/session"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

// Errors of the operations.
var (
	// ErrReauth: there is no usable OA session. The user opens the link of
	// ReauthLink to sign in at the OA and share the new session; the tokens
	// Quick holds stay valid.
	ErrReauth = errors.New("the OA session has ended: authorize again")
	// ErrNotSignedIn: the browser that opened the auth page has no OA session.
	ErrNotSignedIn = errors.New("not signed in to the OA")
	// ErrOtherUser: a re-authorization was done with another OA account than
	// the one the tokens belong to.
	ErrOtherUser = errors.New("signed in to the OA as another user")
	// ErrBusy: the session stayed in use by another operation.
	ErrBusy = errors.New("another operation of this user is still running; try again")
)

// Product is one OA system.
type Product struct {
	Cfg    config.Product
	OAuth  *oauth.Service
	Pool   *session.Pool
	Rules  *session.Rules
	Keeper *session.Keeper

	origin    *url.URL
	kv        store.KV
	seal      *seal.Sealer
	runner    *browser.Runner
	refresher session.Refresher
	opTimeout time.Duration
	log       *slog.Logger
}

// New wires a product on the shared store (kv is not yet prefixed).
func New(cfg *config.Config, pc config.Product, kv store.KV, s *seal.Sealer, runner *browser.Runner, log *slog.Logger) (*Product, error) {
	origin, err := url.Parse(pc.Origin)
	if err != nil {
		return nil, err
	}
	rules, err := session.NewRules(pc)
	if err != nil {
		return nil, fmt.Errorf("product %s: %w", pc.Name, err)
	}
	p := &Product{Cfg: pc, Rules: rules, origin: origin,
		kv: store.WithPrefix(kv, "p|"+pc.Name+"|"), seal: s, runner: runner,
		opTimeout: cfg.Chrome.OpTimeout.Duration, log: log.With("product", pc.Name)}
	p.Pool = session.NewPool(p.kv, s, pc.Name, pc.Session.MaxAge.Duration)
	p.OAuth = oauth.NewBridged(cfg, pc.Title, p.kv, s, p, p.log)
	if pc.Session.RefreshMode == "browser" {
		p.refresher = browserRefresher{p}
	} else {
		p.refresher = &session.HTTPRefresher{Rules: rules}
	}
	// Refreshing through Chrome shares the browser slots with the tool calls:
	// leave half of them free.
	parallel := 8
	if pc.Session.RefreshMode == "browser" {
		parallel = max(1, cfg.Chrome.MaxConcurrent/2)
	}
	p.Keeper = &session.Keeper{Product: pc.Name, Pool: p.Pool, Rules: rules, Refresher: p.refresher,
		Interval: pc.Session.RefreshInterval.Duration, Hold: p.opTimeout + 30*time.Second,
		Parallel: parallel, Log: p.log}
	return p, nil
}

func (p *Product) options() browser.Options {
	return browser.Options{Origin: p.origin, AllowedHosts: p.Cfg.AllowedHosts, LoginURL: p.Rules.LoginURL,
		LoginPage: p.Rules.LoginPage, MaxText: p.Cfg.Browser.MaxTextChars}
}

// browserRefresher opens the check page in Chrome, for OAs whose pages keep
// the session alive from JavaScript.
type browserRefresher struct{ p *Product }

func (b browserRefresher) Refresh(ctx context.Context, st *session.State) (session.Check, error) {
	opt := b.p.options()
	opt.LoginURL, opt.LoginPage, opt.MaxText = nil, nil, 1<<20 // the rules judge the result
	opt.AllowedHosts = append([]string{b.p.Rules.CheckURL.Host}, opt.AllowedHosts...)
	res, err := b.p.runner.Run(ctx, st, []config.Step{{Action: "goto", URL: b.p.Rules.CheckURL.String()},
		{Action: "wait", Ms: max(1, int(b.p.Cfg.Session.Settle.Milliseconds()))}, {Action: "html"}}, opt)
	if err != nil {
		return session.Check{}, err
	}
	chk := session.Check{URL: res.URL, Status: res.Status}
	if len(res.Outputs) > 0 {
		chk.Body, _ = res.Outputs[0].Value.(string)
	}
	return chk, nil
}

// ---------------------------------------------------------------- sign-in

// Capture is what the auth page collected from the user's browser.
type Capture struct {
	CookieHeader string
	UserAgent    string
	Local        map[string]string
	Session      map[string]string
}

// SignIn turns a capture into a pooled session: it opens the check page with
// the captured cookies and storage, and only a session the OA accepts is
// kept. A user who signs in again replaces their earlier session. as, when
// set, is the subject the session belongs to (a re-authorization); it must
// agree with the user ID the identity rule finds, when there is such a rule.
func (p *Product) SignIn(ctx context.Context, c Capture, as string) (*session.State, error) {
	now := time.Now()
	st := &session.State{UserAgent: c.UserAgent, Created: now, Refreshed: now,
		Cookies: session.FromHeader(c.CookieHeader, p.origin, p.Cfg.Session.CookieDomain, p.Cfg.Session.CookieNames)}
	// The connector's own cookie on the OA host is not part of the OA session.
	st.Cookies = slices.DeleteFunc(st.Cookies, func(k session.Cookie) bool { return k.Name == txnCookie })
	if *p.Cfg.Session.CaptureStorage {
		st.Local, st.Session = c.Local, c.Session
	}
	// Nothing to try with. (A single-page application may keep its session
	// in localStorage only, so cookies alone do not decide.)
	if len(st.Cookies) == 0 && len(st.Local) == 0 && len(st.Session) == 0 {
		return nil, ErrNotSignedIn
	}
	ctx, cancel := context.WithTimeout(ctx, p.opTimeout)
	defer cancel()
	chk, err := p.refresher.Refresh(ctx, st)
	if err != nil {
		return nil, fmt.Errorf("cannot reach the OA: %w", err)
	}
	in, err := p.Rules.SignedIn(chk)
	if err != nil {
		return nil, fmt.Errorf("cannot check the OA session: %w", err)
	}
	if !in {
		return nil, ErrNotSignedIn
	}
	st.Subject, st.Name = p.Rules.Identity(st, chk)
	if st.Subject == "" {
		return nil, errors.New("signed in, but the user ID was not found on the check page (session.identity)")
	}
	if as != "" {
		ruled := p.Cfg.Session.Identity.Configured()
		if ruled && st.Subject != as {
			return nil, ErrOtherUser
		}
		st.Subject = as
	}
	unlock, ok := p.Pool.Lock(ctx, st.Subject, true, p.opTimeout+30*time.Second)
	if !ok {
		return nil, ErrBusy
	}
	defer unlock()
	if err := p.Pool.Save(ctx, st); err != nil {
		return nil, err
	}
	p.log.Info("session captured", "event", "session_captured", "sub", st.Subject, "cookies", len(st.Cookies),
		"local", len(st.Local), "session", len(st.Session))
	return st, nil
}

type bridgeCode struct {
	Txn  string `json:"txn"`
	Sub  string `json:"sub"`
	Name string `json:"name,omitempty"`
}

// IssueCode records that the user of txn signed in as st and returns the
// single-use code for the OAuth callback (60 s).
func (p *Product) IssueCode(ctx context.Context, txn string, st *session.State) (string, error) {
	code := upstream.Random(32)
	b, _ := json.Marshal(bridgeCode{Txn: txn, Sub: st.Subject, Name: st.Name})
	return code, p.kv.Set(ctx, "bridge#"+code, b, time.Minute)
}

// AuthURL implements oauth.Bridge: where the browser goes to continue
// sign-in transaction txn.
func (p *Product) AuthURL(txn string) string { return p.entry("txn", txn) }

const authSuffix = "/_/mcp/auth"

// entry is the address a user opens to reach the auth page with a parameter
// (txn or reauth): the auth page itself. It is not the application's login
// with a return address, because the return is in the application's hands: a
// single-page application "returns" by changing the address bar from its
// router, without loading the page from the server, and the user ends up in
// the application instead of on the auth page. The auth page is loaded
// first and sends the user to the login only when it finds no session.
func (p *Product) entry(param, value string) string {
	return p.Cfg.AuthURL + "?" + param + "=" + url.QueryEscape(value)
}

// loginEntry is the application's login (redirect_uri of the product) with
// the parameter added to the return address inside it:
// …/login?redirect_uri=/_/mcp/auth%3Ftxn%3D…. The auth page opens it in a
// new tab for a user who is not signed in. Empty without a login URL.
func (p *Product) loginEntry(param, value string) string {
	login := p.Cfg.LoginURL
	if login == "" {
		return ""
	}
	add := url.QueryEscape("?" + param + "=" + value)
	for _, mark := range []string{authSuffix, url.QueryEscape(authSuffix)} {
		if i := strings.LastIndex(login, mark); i >= 0 {
			return login[:i+len(mark)] + add + login[i+len(mark):]
		}
	}
	return login // the login URL does not name the auth page
}

// reauth is the record behind a link of ReauthLink.
type reauth struct {
	Subject string `json:"sub"`
	// ClientID is the client whose token asked for the link; the auth page
	// names it. Empty in a record written before the field existed.
	ClientID string `json:"client_id,omitempty"`
}

// ReauthLink returns a link for the user of sub to renew the OA session: it
// leads to the auth page, which then stores the new session under the same
// subject, so the tokens the client holds keep working. clientID is the
// OAuth client the caller's token was issued to. The link is good for 30
// minutes and one use.
func (p *Product) ReauthLink(ctx context.Context, sub, clientID string) (string, error) {
	handle := upstream.Random(24)
	b, _ := json.Marshal(reauth{Subject: sub, ClientID: clientID})
	if err := p.kv.Set(ctx, "reauth#"+handle, b, 30*time.Minute); err != nil {
		return "", err
	}
	return p.entry("reauth", handle), nil
}

// reauthRecord resolves a handle of ReauthLink; take consumes it.
func (p *Product) reauthRecord(ctx context.Context, handle string, take bool) (reauth, bool) {
	if handle == "" {
		return reauth{}, false
	}
	get := p.kv.Get
	if take {
		get = p.kv.Take
	}
	b, err := get(ctx, "reauth#"+handle)
	if err != nil || len(b) == 0 {
		return reauth{}, false
	}
	var r reauth
	if json.Unmarshal(b, &r) != nil || r.Subject == "" {
		r = reauth{Subject: string(b)} // the earlier format: the subject alone
	}
	return r, true
}

// Redeem implements oauth.Bridge.
func (p *Product) Redeem(ctx context.Context, txn, code string) (string, string, error) {
	b, err := p.kv.Take(ctx, "bridge#"+code)
	if err != nil {
		return "", "", errors.New("unknown, used or expired bridge code")
	}
	var c bridgeCode
	if err := json.Unmarshal(b, &c); err != nil || c.Txn != txn {
		return "", "", errors.New("bridge code belongs to another sign-in")
	}
	return c.Sub, c.Name, nil
}

// ---------------------------------------------------------------- operations

// Do runs steps in a new headless Chrome as sub. It holds the session for
// the whole operation, which pauses the keeper for it, and writes the
// cookies and storage Chrome ends with back to the pool. ErrReauth when the
// user has no session or the OA showed its login page; the session is then
// removed and the user is sent to ReauthLink.
func (p *Product) Do(ctx context.Context, sub string, steps []config.Step) (*browser.Result, error) {
	ctx, cancel := context.WithTimeout(ctx, p.opTimeout)
	defer cancel()
	unlock, ok := p.Pool.Lock(ctx, sub, true, p.opTimeout+30*time.Second)
	if !ok {
		return nil, ErrBusy
	}
	defer unlock()
	st, err := p.Pool.Load(ctx, sub)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return nil, ErrReauth
		}
		return nil, err
	}
	res, err := p.runner.Run(ctx, st, steps, p.options())
	// The caller's context may be over; the sync must still happen.
	sctx, cancelSave := context.WithTimeout(context.WithoutCancel(ctx), 5*time.Second)
	defer cancelSave()
	if errors.Is(err, browser.ErrLoggedOut) {
		_ = p.Pool.Delete(sctx, sub)
		p.log.Warn("session signed out at the OA", "event", "session_signed_out", "sub", sub)
		return res, ErrReauth
	}
	if res != nil { // Chrome ran: its cookies are the newest
		st.Refreshed, st.Failures = time.Now(), 0
		if serr := p.Pool.Save(sctx, st); serr != nil {
			p.log.Error("cannot sync the session after the operation", "sub", sub, "err", serr.Error())
		}
	}
	return res, err
}

// Status is the state of a user's session, without any secret.
type Status struct {
	SignedIn  bool       `json:"signed_in"`
	User      string     `json:"user,omitempty"`
	Name      string     `json:"name,omitempty"`
	Product   string     `json:"product"`
	Origin    string     `json:"origin"`
	Cookies   int        `json:"cookies,omitempty"`
	Since     *time.Time `json:"signed_in_at,omitempty"`
	Refreshed *time.Time `json:"refreshed_at,omitempty"`
	Expires   *time.Time `json:"expires_at,omitempty"`
}

// Status reports on the session of sub.
func (p *Product) Status(ctx context.Context, sub string) Status {
	s := Status{Product: p.Cfg.Name, Origin: p.Cfg.Origin}
	st, err := p.Pool.Load(ctx, sub)
	if err != nil {
		return s
	}
	s.SignedIn, s.User, s.Name, s.Cookies = true, st.Subject, st.Name, len(st.Cookies)
	s.Since, s.Refreshed = &st.Created, &st.Refreshed
	if d := p.Cfg.Session.MaxAge.Duration; d > 0 { // unlimited otherwise
		exp := st.Created.Add(d)
		s.Expires = &exp
	}
	return s
}

// Invalidate drops the session of sub; its tokens stay. For when the model
// sees that the pages no longer show the user as signed in.
func (p *Product) Invalidate(ctx context.Context, sub string) {
	unlock, ok := p.Pool.Lock(ctx, sub, true, p.opTimeout+30*time.Second)
	if ok {
		defer unlock()
	}
	_ = p.Pool.Delete(ctx, sub)
	p.log.Info("session invalidated on request", "event", "session_invalidated", "sub", sub)
}

// Forget drops the session of sub and revokes its tokens.
func (p *Product) Forget(ctx context.Context, sub string) {
	unlock, ok := p.Pool.Lock(ctx, sub, true, p.opTimeout+30*time.Second)
	if ok {
		defer unlock()
	}
	_ = p.Pool.Delete(ctx, sub)
	p.OAuth.RevokeSubject(ctx, sub)
}
