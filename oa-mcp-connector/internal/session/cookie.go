// Package session is the cookie pool of the browser mode: the OA session of
// each signed-in user (cookies, localStorage, sessionStorage, user agent),
// sealed in the store, refreshed every minute by the Keeper and handed to a
// headless Chrome for each operation.
//
// The cookie and storage shapes follow Playwright's storage state, so a
// session can be compared with what `playwright-cli state-save` writes.
package session

import (
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Cookie is one cookie of a session. Domain follows the browser convention:
// a leading dot for a cookie set with a Domain attribute (sent to
// subdomains), the bare host for a host-only cookie.
type Cookie struct {
	Name     string  `json:"name"`
	Value    string  `json:"value"`
	Domain   string  `json:"domain"`
	Path     string  `json:"path"`
	Expires  float64 `json:"expires"` // unix seconds; -1 for a session cookie
	HTTPOnly bool    `json:"httpOnly"`
	Secure   bool    `json:"secure"`
	SameSite string  `json:"sameSite,omitempty"` // Strict, Lax, None
	// Guessed marks a cookie captured from a Cookie request header, which
	// carries neither scope nor flags. The first Set-Cookie of the same name
	// replaces it.
	Guessed bool `json:"guessed,omitempty"`
}

// FromHeader turns the Cookie header the sign-in page received into pool
// cookies. domain is the configured scope (".example.com") or "" for the
// host of origin only. names, when not empty, is the allowlist.
func FromHeader(header string, origin *url.URL, domain string, names []string) []Cookie {
	allow := map[string]bool{}
	for _, n := range names {
		allow[n] = true
	}
	if domain == "" {
		domain = origin.Hostname()
	}
	parsed, _ := http.ParseCookie(header)
	var out []Cookie
	for _, c := range parsed {
		if len(allow) > 0 && !allow[c.Name] {
			continue
		}
		out = append(out, Cookie{Name: c.Name, Value: c.Value, Domain: domain, Path: "/", Expires: -1,
			Secure: origin.Scheme == "https", Guessed: true})
	}
	return out
}

// FromResponse returns the cookies a response set, scoped as a browser
// would scope them for the request URL (RFC 6265 5.3).
func FromResponse(u *url.URL, resp *http.Response) []Cookie {
	var out []Cookie
	for _, c := range resp.Cookies() {
		k := Cookie{Name: c.Name, Value: c.Value, Path: c.Path, Expires: -1, HTTPOnly: c.HttpOnly, Secure: c.Secure}
		if d := strings.ToLower(strings.TrimPrefix(c.Domain, ".")); d != "" {
			if !domainMatch(u.Hostname(), "."+d) {
				continue // a server may not set cookies for another domain
			}
			k.Domain = "." + d
		} else {
			k.Domain = u.Hostname()
		}
		if !strings.HasPrefix(k.Path, "/") {
			k.Path = defaultPath(u.Path)
		}
		switch {
		case c.MaxAge < 0:
			k.Expires = 0 // delete
		case c.MaxAge > 0:
			k.Expires = float64(time.Now().Add(time.Duration(c.MaxAge) * time.Second).Unix())
		case !c.Expires.IsZero():
			k.Expires = float64(c.Expires.Unix())
		}
		switch c.SameSite {
		case http.SameSiteStrictMode:
			k.SameSite = "Strict"
		case http.SameSiteLaxMode:
			k.SameSite = "Lax"
		case http.SameSiteNoneMode:
			k.SameSite = "None"
		}
		out = append(out, k)
	}
	return out
}

func defaultPath(p string) string {
	i := strings.LastIndex(p, "/")
	if i <= 0 {
		return "/"
	}
	return p[:i]
}

// domainMatch reports whether host is covered by a cookie domain (".x.com"
// covers x.com and its subdomains; "x.com" only itself).
func domainMatch(host, domain string) bool {
	host = strings.ToLower(host)
	if d, ok := strings.CutPrefix(domain, "."); ok {
		return host == d || strings.HasSuffix(host, "."+d)
	}
	return host == strings.ToLower(domain)
}

func pathMatch(reqPath, cookiePath string) bool {
	if reqPath == "" {
		reqPath = "/"
	}
	if reqPath == cookiePath {
		return true
	}
	return strings.HasPrefix(reqPath, cookiePath) &&
		(strings.HasSuffix(cookiePath, "/") || reqPath[len(cookiePath)] == '/')
}

func (c Cookie) expired(now time.Time) bool {
	return c.Expires >= 0 && c.Expires <= float64(now.Unix())
}

// Merge applies newer cookies to the pool: same name, domain and path
// replaces; an expired one deletes; a guessed cookie gives way to the first
// real one of its name on a domain that covers it.
func Merge(pool, newer []Cookie, now time.Time) []Cookie {
	out := append([]Cookie(nil), pool...)
	for _, n := range newer {
		kept := out[:0]
		for _, o := range out {
			same := o.Name == n.Name && strings.EqualFold(o.Domain, n.Domain) && o.Path == n.Path
			superseded := o.Guessed && !n.Guessed && o.Name == n.Name &&
				(domainMatch(strings.TrimPrefix(o.Domain, "."), n.Domain) || domainMatch(strings.TrimPrefix(n.Domain, "."), o.Domain))
			if !same && !superseded {
				kept = append(kept, o)
			}
		}
		out = kept
		if !n.expired(now) {
			out = append(out, n)
		}
	}
	kept := out[:0]
	for _, o := range out {
		if !o.expired(now) {
			kept = append(kept, o)
		}
	}
	return kept
}

// Header is the Cookie request header a browser would send to u: matching
// cookies, longer paths first.
func Header(pool []Cookie, u *url.URL, now time.Time) string {
	var match []Cookie
	for _, c := range pool {
		if c.expired(now) || !domainMatch(u.Hostname(), c.Domain) || !pathMatch(u.Path, c.Path) ||
			(c.Secure && u.Scheme != "https" && !loopback(u)) {
			continue
		}
		match = append(match, c)
	}
	for i := 1; i < len(match); i++ { // stable insertion sort by path length
		for j := i; j > 0 && len(match[j].Path) > len(match[j-1].Path); j-- {
			match[j], match[j-1] = match[j-1], match[j]
		}
	}
	parts := make([]string, len(match))
	for i, c := range match {
		parts[i] = c.Name + "=" + c.Value
	}
	return strings.Join(parts, "; ")
}

// loopback: browsers treat http://localhost as a secure context.
func loopback(u *url.URL) bool {
	h := u.Hostname()
	return h == "localhost" || h == "127.0.0.1" || h == "::1"
}
