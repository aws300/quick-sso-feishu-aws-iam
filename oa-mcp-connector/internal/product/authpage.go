package product

import (
	"context"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"errors"
	"html/template"
	"log/slog"
	"net/http"
	"net/url"
	"strings"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
)

// AuthHandler serves the auth port. The reverse proxy of each OA host
// forwards /_/mcp/ to it (any path prefix before /_/mcp/ is accepted), so
// the pages are same-origin with the OA: the browser sends the OA cookies,
// HttpOnly ones included, and the page script can read the OA's
// localStorage and sessionStorage.
//
//	GET  …/_/mcp/auth?txn=…      a sign-in started by an MCP client (OAuth): Allow / Deny
//	GET  …/_/mcp/auth?reauth=…   renewing the session of a user who already has tokens
//	GET  …/_/mcp/auth            the OA's login came back without the parameter: the
//	                             cookie set on the first visit says what was pending
//	POST …/_/mcp/auth/approve    capture, check against the OA, store; then back to the
//	                             OAuth callback (txn) or a confirmation (reauth)
//	GET  …/_/mcp/healthz
//
// The product is chosen by the Host header.
func AuthHandler(products []*Product, s *seal.Sealer, log *slog.Logger) http.Handler {
	byHost := map[string]*Product{}
	for _, p := range products {
		for _, h := range p.Cfg.Hosts {
			byHost[strings.ToLower(h)] = p
		}
	}
	a := &authPages{byHost: byHost, seal: s, log: log}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, rest, ok := strings.Cut(r.URL.Path, "/_/mcp/")
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Cache-Control", "no-store")
		w.Header().Set("X-Frame-Options", "DENY")
		// same-origin, not no-referrer: under no-referrer the browser sends
		// "Origin: null" with the form, even to its own origin, and approve
		// could not tell the page's form from a foreign one. The address
		// (with the transaction in it) still goes to no other origin.
		w.Header().Set("Referrer-Policy", "same-origin")
		switch {
		case rest == "healthz" && r.Method == http.MethodGet:
			_, _ = w.Write([]byte("ok"))
		case rest == "auth" && r.Method == http.MethodGet:
			a.show(w, r)
		case rest == "auth/approve" && r.Method == http.MethodPost:
			a.approve(w, r)
		default:
			http.NotFound(w, r)
		}
	})
}

type authPages struct {
	byHost map[string]*Product
	seal   *seal.Sealer
	log    *slog.Logger
}

func (a *authPages) product(r *http.Request) *Product {
	host := strings.ToLower(r.Host)
	if p := a.byHost[host]; p != nil {
		return p
	}
	if h, _, ok := strings.Cut(host, ":"); ok { // configured without the port
		return a.byHost[h]
	}
	return nil
}

// pending is what the auth page was opened for.
type pending struct {
	kind string // "txn" (sign-in from an MCP client) or "reauth" (renew a session)
	id   string
	// client is the name the pages show for the OAuth client: the one that
	// started the transaction, or the one whose token asked for the reauth
	// link. It is always looked up from the client ID in the stored record
	// (oauth.clients: name, else the ID), never taken from the request.
	client string
	scopes []string
	sub    string // reauth: whose session
}

// anyClient names the client where none is known: a link that expired, or a
// reauth record without a registered client.
const anyClient = "发起授权的应用"

// find resolves the request to something pending: from the query, else from
// the cookie of an earlier visit.
func (a *authPages) find(ctx context.Context, p *Product, kind, id string) (pending, bool) {
	switch kind {
	case "txn":
		if client, scopes, ok := p.OAuth.Pending(ctx, id); ok {
			return pending{kind: kind, id: id, client: client, scopes: scopes}, true
		}
	case "reauth":
		if r, ok := p.reauthRecord(ctx, id, false); ok {
			client := p.OAuth.ClientName(r.ClientID)
			if client == "" {
				client = anyClient
			}
			return pending{kind: kind, id: id, client: client, sub: r.Subject}, true
		}
	}
	return pending{}, false
}

func (a *authPages) fromRequest(r *http.Request, p *Product) (pending, bool) {
	q := r.URL.Query()
	for _, kind := range []string{"txn", "reauth"} {
		if id := q.Get(kind); id != "" {
			return a.find(r.Context(), p, kind, id)
		}
	}
	if c, err := r.Cookie(pendingCookie); err == nil {
		if kind, id, ok := strings.Cut(c.Value, "."); ok {
			return a.find(r.Context(), p, kind, id)
		}
	}
	return pending{}, false
}

func (a *authPages) csrf(p *Product, pd pending) string {
	return a.seal.Tag("bridge|" + p.Cfg.Name + "|" + pd.kind + "|" + pd.id)
}

func nonce() string {
	b := make([]byte, 16)
	_, _ = rand.Read(b)
	return base64.RawURLEncoding.EncodeToString(b)
}

// Tones of a message page: its icon.
const (
	toneOK    = "ok"
	toneLogin = "login"
	toneWarn  = "warn"
	toneErr   = "err"
	toneQuiet = "quiet"
)

// message shows a result page. retry is a link back to the auth page. login
// is the application's login: it opens in a new tab, and this page goes back
// to the auth page by itself once the user has signed in there (the storage
// of the origin changes, or the user returns to this tab).
func (a *authPages) message(w http.ResponseWriter, status int, tone, title, msg, retry, login string) {
	n := nonce()
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-"+n+"'")
	w.WriteHeader(status)
	_ = msgTmpl.Execute(w, map[string]string{"Tone": tone, "Title": title, "Msg": msg, "Retry": retry, "Login": login, "Nonce": n})
}

// pendingCookie remembers what the auth page was opened for while the user
// is away at the OA's login, for an OA that returns to the auth page without
// the query. txnCookie is its name as seen among the captured cookies.
const pendingCookie = "mcp_bridge_pending"
const txnCookie = pendingCookie

func setPendingCookie(w http.ResponseWriter, r *http.Request, value string, maxAge int) {
	prefix, _, _ := strings.Cut(r.URL.Path, "/_/mcp/")
	http.SetCookie(w, &http.Cookie{Name: pendingCookie, Value: value, Path: prefix + "/_/mcp/", MaxAge: maxAge, HttpOnly: true,
		Secure: r.TLS != nil || strings.EqualFold(r.Header.Get("X-Forwarded-Proto"), "https"), SameSite: http.SameSiteLaxMode})
}

func (a *authPages) expired(w http.ResponseWriter) {
	// Which client it was is no longer known here.
	a.message(w, http.StatusBadRequest, toneWarn, "授权链接已失效",
		"请回到"+anyClient+"重新连接，或让助手重新给出授权链接。", "", "")
}

func (a *authPages) show(w http.ResponseWriter, r *http.Request) {
	p := a.product(r)
	if p == nil {
		a.log.Warn("auth page: unknown host", "host", r.Host)
		a.message(w, http.StatusNotFound, toneErr, "未配置的站点", "此站点尚未开通授权。", "", "")
		return
	}
	pd, ok := a.fromRequest(r, p)
	if !ok {
		a.expired(w)
		return
	}
	setPendingCookie(w, r, pd.kind+"."+pd.id, 1800)
	n := nonce()
	// form-action also governs the redirect that answers the form: it ends at
	// the OAuth callback on the connector's public address, then at the client.
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-"+n+
		"'; form-action 'self' https: http:")
	_ = authTmpl.Execute(w, map[string]any{
		"Product": p.Cfg.Title, "Origin": p.Cfg.Origin, "Client": pd.client, "Scopes": pd.scopes, "Kind": pd.kind,
		"ID": pd.id, "CSRF": a.csrf(p, pd), "Nonce": n, "Storage": *p.Cfg.Session.CaptureStorage,
		"Reauth": pd.kind == "reauth",
		// Relative, so that it also works below a context path.
		"Action": "auth/approve",
	})
}

func (a *authPages) approve(w http.ResponseWriter, r *http.Request) {
	p := a.product(r)
	if p == nil {
		http.NotFound(w, r)
		return
	}
	// Same-origin only: the form is ours. (A cross-site POST would not carry
	// SameSite cookies anyway; this also covers cookies without the attribute.)
	if !sameOrigin(r) {
		a.log.Warn("auth page: form from another origin", "event", "approve_refused", "host", r.Host,
			"origin", r.Header.Get("Origin"), "fetch_site", r.Header.Get("Sec-Fetch-Site"))
		a.message(w, http.StatusForbidden, toneErr, "请求被拒绝", "请从授权页面提交。", "", "")
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 4<<20)
	if err := r.ParseForm(); err != nil {
		a.message(w, http.StatusBadRequest, toneErr, "请求无效", "提交的数据过大或格式不正确。", "", "")
		return
	}
	ctx := r.Context()
	kind, id := "txn", r.PostForm.Get("txn")
	if v := r.PostForm.Get("reauth"); v != "" {
		kind, id = "reauth", v
	}
	pd, ok := a.find(ctx, p, kind, id)
	if !ok {
		a.expired(w)
		return
	}
	if !a.seal.Check("bridge|"+p.Cfg.Name+"|"+pd.kind+"|"+pd.id, r.PostForm.Get("csrf")) {
		a.message(w, http.StatusBadRequest, toneErr, "请求无效", "请重新打开授权链接。", "", "")
		return
	}
	allow := r.PostForm.Get("action") == "allow"
	// back ends a sign-in from a client at the OAuth callback it started under.
	back := func(q url.Values) {
		cb, ok := p.OAuth.CallbackURL(ctx, pd.id)
		if !ok {
			a.expired(w)
			return
		}
		setPendingCookie(w, r, "", -1)
		q.Set("state", pd.id)
		http.Redirect(w, r, cb+"?"+q.Encode(), http.StatusSeeOther)
	}
	if !allow {
		if pd.kind == "txn" {
			back(url.Values{"error": {"access_denied"}})
			return
		}
		setPendingCookie(w, r, "", -1)
		a.message(w, http.StatusOK, toneQuiet, "已取消", "没有保存任何内容。可以关闭此页面，回到 "+pd.client+"。", "", "")
		return
	}
	c := Capture{CookieHeader: r.Header.Get("Cookie"), UserAgent: r.UserAgent()}
	if raw := r.PostForm.Get("storage"); raw != "" {
		var s struct {
			Local   map[string]string `json:"local"`
			Session map[string]string `json:"session"`
		}
		if json.Unmarshal([]byte(raw), &s) == nil {
			c.Local, c.Session = s.Local, s.Session
		}
	}
	st, err := p.SignIn(ctx, c, pd.sub)
	retry := "../auth?" + pd.kind + "=" + url.QueryEscape(pd.id) // relative to …/auth/approve
	login := p.loginEntry(pd.kind, pd.id)
	switch {
	case errors.Is(err, ErrNotSignedIn):
		a.message(w, http.StatusOK, toneLogin, "尚未登录 "+p.Cfg.Title,
			"没有检测到你在 "+p.Cfg.Origin+" 的登录状态。请点“去登录”在新标签页里登录，完成后回到本页，授权会自动继续。", retry, login)
		return
	case errors.Is(err, ErrOtherUser):
		a.message(w, http.StatusForbidden, toneWarn, "账号不一致",
			"你当前登录 "+p.Cfg.Title+" 的账号，与 "+pd.client+" 中已授权的账号不是同一个。请换回原账号，或在 "+pd.client+" 中重新连接。", retry, login)
		return
	case err != nil:
		a.log.Error("auth page: sign-in failed", "product", p.Cfg.Name, "err", err.Error())
		a.message(w, http.StatusBadGateway, toneErr, "暂时无法完成授权", "暂时无法确认你的登录状态，请稍后重试。", retry, "")
		return
	}
	if pd.kind == "reauth" {
		p.reauthRecord(context.WithoutCancel(ctx), pd.id, true) // single use
		setPendingCookie(w, r, "", -1)
		a.message(w, http.StatusOK, toneOK, "授权已更新", "现在可以关闭此页面，回到 "+pd.client+" 继续刚才的操作。", "", "")
		return
	}
	code, err := p.IssueCode(context.WithoutCancel(ctx), pd.id, st)
	if err != nil {
		a.message(w, http.StatusInternalServerError, toneErr, "暂时无法完成授权", "请稍后重试。", retry, "")
		return
	}
	back(url.Values{"code": {code}})
}

// pageCSS is the one stylesheet of the consent page and the message pages.
// Everything is inline: the pages load nothing (CSP default-src 'none'), so
// there are no fonts or images, only CSS shapes and inline SVG.
const pageCSS = `
:root{color-scheme:light dark;
--bg:#f2f2f7;--b1:rgba(10,132,255,.22);--b2:rgba(191,90,242,.16);--b3:rgba(52,199,89,.13);
--card:rgba(255,255,255,.68);--solid:#fff;--edge:rgba(255,255,255,.75);--hair:rgba(60,60,67,.13);
--shadow:0 1px 2px rgba(0,0,0,.04),0 24px 64px -16px rgba(0,0,0,.2);
--text:#1d1d1f;--muted:#6e6e73;--accent:#0071e3;--on:#fff;
--fill:rgba(118,118,128,.12);--fill2:rgba(118,118,128,.2);
--ok:#248a3d;--warn:#b25000;--err:#d70015;--note:rgba(255,149,0,.13);--noteb:rgba(255,149,0,.3)}
@media (prefers-color-scheme:dark){:root{
--bg:#0b0b0d;--b1:rgba(10,132,255,.28);--b2:rgba(191,90,242,.2);--b3:rgba(48,209,88,.12);
--card:rgba(36,36,40,.62);--solid:#1c1c1e;--edge:rgba(255,255,255,.14);--hair:rgba(0,0,0,.5);
--shadow:0 1px 2px rgba(0,0,0,.3),0 24px 64px -16px rgba(0,0,0,.7);
--text:#f5f5f7;--muted:#a1a1a6;--accent:#0a84ff;
--fill:rgba(118,118,128,.24);--fill2:rgba(118,118,128,.36);
--ok:#30d158;--warn:#ff9f0a;--err:#ff453a;--note:rgba(255,159,10,.16);--noteb:rgba(255,159,10,.34)}}
*,*::before,*::after{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:24px 16px;
font:16px/1.55 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Helvetica Neue","Hiragino Sans GB","Microsoft YaHei",system-ui,sans-serif;
color:var(--text);-webkit-font-smoothing:antialiased;
background:radial-gradient(60rem 40rem at 8% -10%,var(--b1),transparent 60%),radial-gradient(50rem 36rem at 105% 10%,var(--b2),transparent 60%),radial-gradient(48rem 36rem at 50% 115%,var(--b3),transparent 60%),var(--bg);
background-attachment:fixed}
.card{width:100%;max-width:440px;padding:32px 28px 28px;border-radius:28px;background:var(--card);
border:1px solid var(--edge);box-shadow:0 0 0 .5px var(--hair),var(--shadow);
-webkit-backdrop-filter:blur(28px) saturate(180%);backdrop-filter:blur(28px) saturate(180%);
animation:rise .45s cubic-bezier(.2,.8,.2,1) both}
@supports not ((-webkit-backdrop-filter:blur(1px)) or (backdrop-filter:blur(1px))){.card{background:var(--solid)}}
@media (prefers-reduced-transparency:reduce){.card{background:var(--solid);-webkit-backdrop-filter:none;backdrop-filter:none}}
@keyframes rise{from{opacity:0;transform:translateY(10px) scale(.985)}to{opacity:1;transform:none}}
.mark{width:56px;height:56px;border-radius:16px;display:grid;place-items:center;margin:0 0 18px;color:#fff;
background:linear-gradient(145deg,#41a5ff,#0064d9);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 20px -8px rgba(0,100,217,.7)}
.mark svg{width:28px;height:28px;fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.mark.ok{background:linear-gradient(145deg,#4cd964,#1f9d3f);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 20px -8px rgba(31,157,63,.7)}
.mark.warn{background:linear-gradient(145deg,#ffb340,#f08a00);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 20px -8px rgba(240,138,0,.7)}
.mark.err{background:linear-gradient(145deg,#ff6961,#e0241b);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 20px -8px rgba(224,36,27,.7)}
.mark.quiet{background:linear-gradient(145deg,#aeaeb2,#7c7c80);box-shadow:inset 0 1px 0 rgba(255,255,255,.35),0 8px 20px -8px rgba(60,60,67,.6)}
h1{margin:0 0 14px;font-size:22px;line-height:1.3;font-weight:600;letter-spacing:-.01em;overflow-wrap:anywhere}
h1 b{font-weight:700}
h2{margin:20px 0 8px;font-size:13px;line-height:1.3;font-weight:600;color:var(--muted)}
p{margin:0 0 12px;overflow-wrap:anywhere}
.lead{color:var(--muted);font-size:15px}
.origin{display:flex;align-items:center;gap:10px;margin:0;padding:12px 14px;border-radius:14px;background:var(--fill);
font-size:16px;font-weight:600;line-height:1.35;overflow-wrap:anywhere;word-break:break-all}
.origin svg{flex:none;width:18px;height:18px;fill:none;stroke:var(--ok);stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.share{list-style:none;margin:0;padding:0;font-size:15px}
.share li{position:relative;padding:3px 0 3px 22px}
.share li::before{content:"";position:absolute;left:4px;top:.72em;width:8px;height:8px;border-radius:50%;background:var(--accent)}
.share li.no::before{background:none;box-shadow:inset 0 0 0 1.5px var(--muted)}
.share li.no{color:var(--muted)}
.pills{list-style:none;display:flex;flex-wrap:wrap;gap:6px;margin:0;padding:0}
.pills li{padding:3px 10px;border-radius:999px;background:var(--fill);
font:500 13px/1.5 ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,monospace;overflow-wrap:anywhere}
.note{margin:20px 0 0;padding:12px 14px;border-radius:14px;background:var(--note);box-shadow:inset 0 0 0 .5px var(--noteb);font-size:14px;line-height:1.5}
.note b{font-weight:600}
form{margin:0}
.actions{display:flex;gap:12px;margin:24px 0 0}
.actions.col{flex-direction:column}
.btn{flex:1 1 0;display:inline-flex;align-items:center;justify-content:center;min-height:48px;margin:0;padding:10px 18px;
border:0;border-radius:14px;font:inherit;font-size:17px;font-weight:600;line-height:1.2;text-align:center;text-decoration:none;
color:var(--text);background:var(--fill);cursor:pointer;-webkit-appearance:none;appearance:none;
-webkit-tap-highlight-color:transparent;touch-action:manipulation;transition:background-color .15s,filter .15s,transform .15s,opacity .15s}
.actions.col .btn{flex:none;width:100%}
.btn:hover{background:var(--fill2)}
.btn.primary{color:var(--on);background:var(--accent);box-shadow:inset 0 1px 0 rgba(255,255,255,.22),0 6px 16px -8px var(--accent)}
.btn.primary:hover{background:var(--accent);filter:brightness(1.08)}
.btn:active{transform:scale(.98)}
.btn:focus-visible,a:focus-visible{outline:3px solid var(--accent);outline-offset:3px}
.btn[disabled]{opacity:.55;cursor:default;transform:none;filter:none}
.msg{text-align:center}
.msg .mark{margin-left:auto;margin-right:auto}
.msg p{color:var(--muted);font-size:15px;margin-bottom:0}
@media (max-width:420px){body{padding:16px 12px}.card{padding:26px 20px 20px;border-radius:24px}h1{font-size:20px}}
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}.btn:active{transform:none}}
`

const pageHead = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light dark">
<style>` + pageCSS + `</style>`

var msgTmpl = template.Must(template.New("m").Parse(pageHead + `<title>{{.Title}}</title></head>
<body><main class="card msg"><div class="mark {{.Tone}}" aria-hidden="true"><svg viewBox="0 0 24 24">
{{- if eq .Tone "ok"}}<path d="M5 12.5l4.5 4.5L19 7.5"/>
{{- else if eq .Tone "warn"}}<path d="M12 5.5v8.5" stroke-width="2.6"/><path d="M12 18.4v.01" stroke-width="3"/>
{{- else if eq .Tone "err"}}<path d="M7 7l10 10M17 7L7 17"/>
{{- else if eq .Tone "quiet"}}<path d="M6 12h12"/>
{{- else}}<rect x="5" y="11" width="14" height="9" rx="2.5"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>{{end -}}
</svg></div>
<h1>{{.Title}}</h1><p>{{.Msg}}</p>
{{if or .Login .Retry}}<div class="actions col">
{{if .Login}}<a class="btn primary" href="{{.Login}}" id="login" target="_blank" rel="noopener">去登录</a>{{end}}
{{if .Retry}}<a class="btn{{if not .Login}} primary{{end}}" href="{{.Retry}}" id="retry">{{if .Login}}我已登录，继续{{else}}重试{{end}}</a>{{end}}
</div>{{end}}</main>
{{if and .Login .Retry}}<script nonce="{{.Nonce}}">
(function () {
  // After the login link was used: continue when the origin's storage changes
  // (the application signed in, in the other tab) or when this tab is shown again.
  var left = false, done = false;
  var go = function () { if (left && !done) { done = true; location.replace(document.getElementById('retry').href); } };
  document.getElementById('login').addEventListener('click', function () { left = true; });
  window.addEventListener('storage', function () { setTimeout(go, 1500); });
  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'visible') go(); });
})();
</script>{{end}}</body></html>`))

var authTmpl = template.Must(template.New("a").Parse(pageHead + `<title>授权 {{.Client}} 访问 {{.Product}}</title></head>
<body><main class="card"><div class="mark" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 3l7 3v5.5c0 4.4-3 8-7 9.5-4-1.5-7-5.1-7-9.5V6l7-3z"/><path d="M9 12l2.2 2.2L15.2 10"/></svg></div>
<h1>{{if .Reauth}}更新 <b>{{.Client}}</b> 使用的 {{.Product}} 登录会话？{{else}}允许 <b>{{.Client}}</b> 以你的身份使用 {{.Product}}？{{end}}</h1>
{{if .Reauth}}<p class="note">仅当这个链接是你自己在 {{.Client}} 里得到的，才点“允许”。</p>
{{end}}<form method="post" action="{{.Action}}" id="f">
<input type="hidden" name="{{.Kind}}" value="{{.ID}}"><input type="hidden" name="csrf" value="{{.CSRF}}">
<input type="hidden" name="storage" id="storage" value=""><input type="hidden" id="act" value="">
<div class="actions"><button class="btn" name="action" value="deny">拒绝</button>
<button class="btn primary" name="action" value="allow">允许</button></div>
</form></main>
<script nonce="{{.Nonce}}">
(function () {
  var f = document.getElementById('f'), act = document.getElementById('act'), btns = f.querySelectorAll('button');
  var clicked = null, sent = false, labels = [];
  for (var i = 0; i < btns.length; i++) {
    labels.push(btns[i].textContent);
    btns[i].addEventListener('click', function () { clicked = this; });
  }
  f.addEventListener('submit', function (e) {
    // One post per page: a second click would capture the session twice.
    if (sent) { e.preventDefault(); return; }
    var b = e.submitter || clicked;
    if (!b) return;
    sent = true;
{{if .Storage}}    try {
      var dump = function (s) { var o = {}; for (var i = 0; i < s.length; i++) { var k = s.key(i); o[k] = s.getItem(k); } return o; };
      var v = JSON.stringify({local: dump(localStorage), session: dump(sessionStorage)});
      if (v.length < 3000000) document.getElementById('storage').value = v;
    } catch (err) {}
{{end}}    // A disabled button is not submitted: its value travels in the hidden field.
    act.name = 'action'; act.value = b.value;
    b.textContent = '处理中…';
    f.setAttribute('aria-busy', 'true');
    for (var i = 0; i < btns.length; i++) btns[i].disabled = true;
  });
  // Shown again from the back/forward cache: usable again.
  window.addEventListener('pageshow', function (e) {
    if (!e.persisted) return;
    sent = false; clicked = null; act.removeAttribute('name'); f.removeAttribute('aria-busy');
    for (var i = 0; i < btns.length; i++) { btns[i].disabled = false; btns[i].textContent = labels[i]; }
  });
})();
</script></body></html>`))

// sameOrigin reports whether a form post comes from a page of this host.
// Sec-Fetch-Site is the browser's own statement and decides when present; it
// does not depend on the referrer policy, which a proxy in front of the
// application may rewrite. Without it, an Origin header must name this host
// (a request without either is not from a browser form).
func sameOrigin(r *http.Request) bool {
	if v := r.Header.Get("Sec-Fetch-Site"); v != "" {
		return v == "same-origin"
	}
	o := r.Header.Get("Origin")
	if o == "" {
		return true
	}
	u, err := url.Parse(o)
	return err == nil && u.Host != "" && strings.EqualFold(u.Host, r.Host)
}
