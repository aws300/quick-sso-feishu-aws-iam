package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"time"

	"golang.org/x/net/html/charset"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

// Check is what opening the check page showed.
type Check struct {
	URL    string // after redirects
	Status int
	Body   string // the page, decoded to UTF-8, at most 1 MiB
}

// Refresher opens the product's check page as the user and merges the
// cookies the OA sets into st.
type Refresher interface {
	Refresh(ctx context.Context, st *State) (Check, error)
}

// Rules decide from a Check whether the session is signed in, and who it is.
type Rules struct {
	CheckURL *url.URL
	// hosts are the OA's own hosts and loginPath the path of its login
	// entry: the default test for "this is the login page".
	hosts     map[string]bool
	loginPath string
	login     *regexp.Regexp
	loggedIn  *regexp.Regexp
	idCookie  string
	idStorage string // localStorage key holding the user ID
	idField   string // path inside its JSON
	idRegex   *regexp.Regexp
}

// NewRules compiles the session options of a product (validated by config).
func NewRules(p config.Product) (*Rules, error) {
	origin, err := url.Parse(p.Origin)
	if err != nil {
		return nil, err
	}
	ref, err := url.Parse(p.Session.CheckURL)
	if err != nil {
		return nil, fmt.Errorf("session.checkUrl: %w", err)
	}
	r := &Rules{CheckURL: origin.ResolveReference(ref), idCookie: p.Session.Identity.Cookie,
		idStorage: p.Session.Identity.LocalStorage, idField: p.Session.Identity.Field,
		hosts: map[string]bool{strings.ToLower(origin.Host): true}}
	for _, h := range p.AllowedHosts {
		r.hosts[strings.ToLower(h)] = true
	}
	if lu, err := url.Parse(p.LoginURL); err == nil && p.LoginURL != "" {
		r.loginPath = lu.Path
	}
	for pat, dst := range map[string]**regexp.Regexp{p.Session.LoginURLPattern: &r.login,
		p.Session.LoggedInPattern: &r.loggedIn, p.Session.Identity.Regex: &r.idRegex} {
		if pat != "" {
			if *dst, err = regexp.Compile(pat); err != nil {
				return nil, err
			}
		}
	}
	return r, nil
}

// LoginURL reports whether u is the OA's login page: the configured
// pattern, or by default a page on a host that is not the OA's (it sent the
// browser to its identity provider) or on the path of the OA's login entry.
func (r *Rules) LoginURL(u string) bool {
	if r.login != nil {
		return r.login.MatchString(u)
	}
	p, err := url.Parse(u)
	if err != nil || (p.Scheme != "http" && p.Scheme != "https") { // about:blank, chrome-error: no verdict
		return false
	}
	return !r.hosts[strings.ToLower(p.Host)] || (r.loginPath != "" && p.Path == r.loginPath)
}

// LoginPage is the narrow form of LoginURL, for pages reached by a click:
// only the configured pattern or the login path count, because a link may
// lead to another site without the session being over.
func (r *Rules) LoginPage(u string) bool {
	if r.login != nil {
		return r.login.MatchString(u)
	}
	p, err := url.Parse(u)
	return err == nil && r.loginPath != "" && p.Path == r.loginPath && r.hosts[strings.ToLower(p.Host)]
}

// SignedIn judges a check. An error means the check says nothing (the OA
// answered with a server error): the session is kept and tried again.
func (r *Rules) SignedIn(c Check) (bool, error) {
	switch {
	case c.Status == http.StatusUnauthorized || c.Status == http.StatusForbidden:
		return false, nil
	case r.LoginURL(c.URL):
		return false, nil
	case c.Status >= 400:
		return false, fmt.Errorf("check page answered HTTP %d", c.Status)
	case r.loggedIn != nil && !r.loggedIn.MatchString(c.Body):
		return false, nil
	}
	return true, nil
}

// Identity returns the user ID and display name of a signed-in session:
// from the configured cookie or pattern, else a fingerprint of the session. An
// empty ID means the configured rule found nothing.
func (r *Rules) Identity(st *State, c Check) (sub, name string) {
	switch {
	case r.idCookie != "":
		for _, k := range st.Cookies {
			if k.Name == r.idCookie {
				if v, err := url.QueryUnescape(k.Value); err == nil {
					return strings.TrimSpace(v), ""
				}
				return k.Value, ""
			}
		}
		return "", ""
	case r.idStorage != "":
		return storageID(st.Local[r.idStorage], r.idField), ""
	case r.idRegex != nil:
		m := r.idRegex.FindStringSubmatch(c.Body)
		if m == nil {
			return "", ""
		}
		if len(m) > 2 {
			name = strings.TrimSpace(m[2])
		}
		if id := strings.TrimSpace(m[1]); len(id) <= 200 {
			return id, name
		}
		return "", ""
	}
	return Fingerprint(st), ""
}

// storageID reads the user ID from a storage entry: the entry itself, or
// the value at a dot-separated path inside its JSON. Strings and numbers
// count; anything else, or an ID that is too long, is "not found".
func storageID(raw, field string) string {
	if raw == "" {
		return ""
	}
	var v any = raw
	if field != "" {
		if json.Unmarshal([]byte(raw), &v) != nil {
			return ""
		}
		for _, k := range strings.Split(field, ".") {
			m, ok := v.(map[string]any)
			if !ok {
				return ""
			}
			v = m[k]
		}
	}
	var id string
	switch x := v.(type) {
	case string:
		id = strings.TrimSpace(x)
	case float64:
		id = strconv.FormatFloat(x, 'f', -1, 64)
	}
	if len(id) > 200 {
		return ""
	}
	return id
}

// HTTPRefresher refreshes with plain requests: it follows redirects itself,
// sends on each hop the cookies a browser would send, and merges every
// Set-Cookie on the way. No JavaScript runs; use the browser refresher for
// pages that need it.
type HTTPRefresher struct {
	Rules  *Rules
	Client *http.Client // must not follow redirects; nil: a default one
}

var noRedirect = &http.Client{Timeout: 20 * time.Second,
	CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

// Refresh implements Refresher.
func (h *HTTPRefresher) Refresh(ctx context.Context, st *State) (Check, error) {
	client := h.Client
	if client == nil {
		client = noRedirect
	}
	u := h.Rules.CheckURL
	for hop := 0; hop < 10; hop++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u.String(), nil)
		if err != nil {
			return Check{}, err
		}
		if c := Header(st.Cookies, u, time.Now()); c != "" {
			req.Header.Set("Cookie", c)
		}
		if st.UserAgent != "" {
			req.Header.Set("User-Agent", st.UserAgent)
		}
		req.Header.Set("Accept", "text/html,application/xhtml+xml,*/*;q=0.8")
		resp, err := client.Do(req)
		if err != nil {
			return Check{}, err
		}
		st.Cookies = Merge(st.Cookies, FromResponse(u, resp), time.Now())
		if loc := resp.Header.Get("Location"); resp.StatusCode >= 300 && resp.StatusCode < 400 && loc != "" {
			_ = resp.Body.Close()
			next, err := u.Parse(loc)
			if err != nil {
				return Check{}, fmt.Errorf("redirect to %q: %w", loc, err)
			}
			u = next
			if h.Rules.LoginURL(u.String()) { // no need to load the login page
				return Check{URL: u.String(), Status: resp.StatusCode}, nil
			}
			continue
		}
		body := io.Reader(resp.Body)
		if r, err := charset.NewReader(resp.Body, resp.Header.Get("Content-Type")); err == nil {
			body = r // JSP pages are often GBK
		}
		b, _ := io.ReadAll(io.LimitReader(body, 1<<20))
		_ = resp.Body.Close()
		return Check{URL: u.String(), Status: resp.StatusCode, Body: string(b)}, nil
	}
	return Check{}, errors.New("too many redirects")
}
