// Package browser runs one operation in a headless Chrome as a signed-in OA
// user. The OA systems behind the browser mode are JSP applications without
// an API, so a tool call is a list of steps on their pages.
//
// Each Run starts its own Chrome process with a temporary profile, loads the
// user's cookies and storage into it, runs the steps, reads the cookies and
// storage back into the session, and ends the process. Nothing of one user
// is left for the next.
package browser

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/chromedp/cdproto/cdp"
	"github.com/chromedp/cdproto/network"
	"github.com/chromedp/cdproto/page"
	"github.com/chromedp/cdproto/storage"
	"github.com/chromedp/chromedp"
	"github.com/chromedp/chromedp/kb"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/session"
)

// ErrLoggedOut: the OA sent the browser to its login page.
var ErrLoggedOut = errors.New("the OA session is signed out")

// StepError is a step that could not be done (element missing, URL not
// allowed, page error). The message is safe to show to the model.
type StepError struct {
	Index int
	Step  config.Step
	Msg   string
}

func (e *StepError) Error() string {
	return fmt.Sprintf("step %d (%s): %s", e.Index+1, e.Step.Action, e.Msg)
}

// Options are the limits of one run, from the product configuration.
type Options struct {
	Origin *url.URL
	// AllowedHosts are the hosts (host[:port]) a goto step may open.
	AllowedHosts []string
	// LoginURL reports whether the URL a goto ended at is the OA's login
	// page. May be nil.
	LoginURL func(string) bool
	// LoginPage is the same for a page reached by a click or a key, and for
	// where the run ends. May be nil.
	LoginPage func(string) bool
	MaxText   int
}

// Output is what a text, html, snapshot or eval step produced.
type Output struct {
	Name  string `json:"name"`
	Value any    `json:"value"`
}

// Result is the outcome of a run.
type Result struct {
	URL   string `json:"url"`
	Title string `json:"title"`
	// Status is the HTTP status of the last goto.
	Status  int      `json:"status,omitempty"`
	Outputs []Output `json:"outputs,omitempty"`
	// Dialogs are the alert / confirm / prompt messages the pages showed;
	// each was accepted.
	Dialogs []string `json:"dialogs,omitempty"`
	// Images are the screenshots (JPEG), in step order.
	Images [][]byte `json:"-"`
}

// Runner starts the Chrome processes.
type Runner struct {
	cfg config.Chrome
	sem chan struct{}
	log *slog.Logger
}

// New builds a runner. It does not start Chrome.
func New(cfg config.Chrome, log *slog.Logger) *Runner {
	return &Runner{cfg: cfg, sem: make(chan struct{}, cfg.MaxConcurrent), log: log}
}

func (r *Runner) allocator() []chromedp.ExecAllocatorOption {
	opts := slices.Clone(chromedp.DefaultExecAllocatorOptions[:])
	opts = append(opts, chromedp.WindowSize(1366, 900), chromedp.Flag("disable-dev-shm-usage", true),
		chromedp.Flag("disable-gpu", true))
	if r.cfg.Path != "" {
		opts = append(opts, chromedp.ExecPath(r.cfg.Path))
	}
	if r.cfg.NoSandbox {
		opts = append(opts, chromedp.NoSandbox)
	}
	for _, a := range r.cfg.ExtraArgs {
		k, v, has := strings.Cut(strings.TrimLeft(a, "-"), "=")
		if has {
			opts = append(opts, chromedp.Flag(k, v))
		} else {
			opts = append(opts, chromedp.Flag(k, true))
		}
	}
	return opts
}

const seedFlag = "__mcp_seeded"

// run is the state of one operation.
type run struct {
	r    *Runner
	opt  Options
	res  *Result
	mu   sync.Mutex // guards seen
	seen []string   // dialog messages, written by the dialog goroutine
	step time.Duration
}

// Run performs steps as the user of st. ctx must carry a deadline. The
// cookies and the storage of the product origin are written back to st when
// Chrome ran, also when a step failed; the caller saves st.
func (r *Runner) Run(ctx context.Context, st *session.State, steps []config.Step, opt Options) (*Result, error) {
	select {
	case r.sem <- struct{}{}:
		defer func() { <-r.sem }()
	case <-ctx.Done():
		return nil, fmt.Errorf("waiting for a free browser: %w", ctx.Err())
	}
	deadline, ok := ctx.Deadline()
	if !ok {
		deadline = time.Now().Add(r.cfg.OpTimeout.Duration)
	}
	// The browser outlives the steps by a few seconds, so that the cookies
	// can still be read back after a step timed out.
	life, cancelLife := context.WithDeadline(context.WithoutCancel(ctx), deadline.Add(5*time.Second))
	defer cancelLife()
	opts := r.allocator()
	if st.UserAgent != "" { // the OA may bind the session to it
		opts = append(opts, chromedp.UserAgent(st.UserAgent))
	}
	actx, cancelAlloc := chromedp.NewExecAllocator(life, opts...)
	defer cancelAlloc()
	bctx, cancelBrowser := chromedp.NewContext(actx)
	defer cancelBrowser()

	o := &run{r: r, opt: opt, res: &Result{}, step: r.cfg.StepTimeout.Duration}
	if err := chromedp.Do(bctx, o.setup(st)); err != nil {
		return nil, fmt.Errorf("start chrome: %w", err)
	}
	defer func() { _ = chromedp.Cancel(bctx) }() // close Chrome, remove the profile
	go o.dialogs(bctx)

	sctx, cancelSteps := context.WithDeadline(bctx, deadline)
	defer cancelSteps()
	defer context.AfterFunc(ctx, cancelSteps)() // the caller went away

	var err error
	for i, s := range steps {
		if err = o.do(sctx, s); err != nil {
			if !errors.Is(err, ErrLoggedOut) {
				if sctx.Err() != nil {
					err = errors.New("timed out")
				}
				err = &StepError{Index: i, Step: redact(s), Msg: err.Error()}
			}
			break
		}
	}
	// Read the browser state back with the time that is left.
	fctx, cancelFinal := context.WithTimeout(bctx, 4*time.Second)
	defer cancelFinal()
	o.finish(fctx, st)
	if err == nil && opt.LoginPage != nil && opt.LoginPage(o.res.URL) {
		err = ErrLoggedOut
	}
	return o.res, err
}

// redact drops the typed value from a step kept in an error.
func redact(s config.Step) config.Step {
	s.Value, s.Script = "", ""
	return s
}

// setup loads the session into the fresh browser: cookies, then a script
// that restores localStorage and sessionStorage on the first document of
// the product origin (sessionStorage lives as long as the tab, so the flag
// stops later pages from being reset to the captured values).
func (o *run) setup(st *session.State) chromedp.Action[chromedp.Void] {
	return chromedp.Func(func(ctx context.Context, t *chromedp.Target) error {
		var params []*network.CookieParam
		for _, c := range st.Cookies {
			p := &network.CookieParam{Name: c.Name, Value: c.Value, Path: c.Path, Secure: c.Secure, HTTPOnly: c.HTTPOnly}
			if strings.HasPrefix(c.Domain, ".") {
				p.Domain = c.Domain
			} else { // host-only: give the URL instead of a domain
				scheme := "http"
				if c.Secure {
					scheme = "https"
				}
				p.URL = scheme + "://" + c.Domain + c.Path
			}
			switch c.SameSite {
			case "Strict":
				p.SameSite = network.CookieSameSiteStrict
			case "Lax":
				p.SameSite = network.CookieSameSiteLax
			case "None":
				p.SameSite = network.CookieSameSiteNone
			}
			if c.Expires > 0 {
				p.Expires = cdp.TimeSinceEpoch(c.Expires)
			}
			params = append(params, p)
		}
		if len(params) > 0 {
			if _, err := cdp.Call(ctx, t, network.SetCookies, network.SetCookiesParams{Cookies: params}); err != nil {
				// One bad cookie fails the batch: set them one by one.
				for _, p := range params {
					if _, err := cdp.Call(ctx, t, network.SetCookies,
						network.SetCookiesParams{Cookies: []*network.CookieParam{p}}); err != nil {
						o.r.log.Warn("browser: cookie not accepted by chrome", "name", p.Name, "err", err.Error())
					}
				}
			}
		}
		if len(st.Local) == 0 && len(st.Session) == 0 {
			return nil
		}
		seed, err := json.Marshal(map[string]any{"origin": o.opt.Origin.Scheme + "://" + o.opt.Origin.Host,
			"local": st.Local, "session": st.Session, "flag": seedFlag})
		if err != nil {
			return err
		}
		src := `(() => { const s = ` + string(seed) + `;
try {
  if (location.origin !== s.origin || window.top !== window || sessionStorage.getItem(s.flag)) return;
  for (const [k, v] of Object.entries(s.local || {})) localStorage.setItem(k, v);
  for (const [k, v] of Object.entries(s.session || {})) sessionStorage.setItem(k, v);
  sessionStorage.setItem(s.flag, '1');
} catch (e) {} })();`
		_, err = cdp.Call(ctx, t, page.AddScriptToEvaluateOnNewDocument,
			page.AddScriptToEvaluateOnNewDocumentParams{Source: src})
		return err
	})
}

// dialogs accepts alert, confirm, prompt and beforeunload dialogs and keeps
// their messages: a JSP page reports "saved" or an error this way, and an
// open dialog would block every later step.
func (o *run) dialogs(ctx context.Context) {
	for ev, err := range chromedp.Events(ctx, page.JavascriptDialogOpening) {
		if err != nil {
			return
		}
		o.mu.Lock()
		if len(o.seen) < 20 {
			o.seen = append(o.seen, clip(ev.Message, 500))
		}
		o.mu.Unlock()
		_, _ = chromedp.Call(ctx, page.HandleJavaScriptDialog,
			page.HandleJavaScriptDialogParams{Accept: true, PromptText: ev.DefaultPrompt})
	}
}

func clip(s string, max int) string {
	if max > 0 && len(s) > max {
		cut := max
		for cut > 0 && s[cut]&0xC0 == 0x80 { // not inside a UTF-8 sequence
			cut--
		}
		return s[:cut] + fmt.Sprintf("\n… (%d more bytes)", len(s)-cut)
	}
	return s
}

// js evaluates an expression that yields a JSON string and decodes it.
func js[T any](ctx context.Context, expr string) (T, error) {
	var out T
	s, err := chromedp.Run(ctx, chromedp.Evaluate[string](expr, chromedp.EvalAwaitPromise))
	if err != nil {
		return out, err
	}
	return out, json.Unmarshal([]byte(s), &out)
}

func lit(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

// target resolves the URL of a goto step and checks it against the hosts
// the product allows.
func (o *run) target(raw string) (string, error) {
	ref, err := url.Parse(strings.TrimSpace(raw))
	if err != nil {
		return "", fmt.Errorf("bad url: %v", err)
	}
	u := o.opt.Origin.ResolveReference(ref)
	if u.Scheme != "http" && u.Scheme != "https" {
		return "", fmt.Errorf("only http and https URLs can be opened, not %q", u.Scheme)
	}
	if !strings.EqualFold(u.Host, o.opt.Origin.Host) && !slices.ContainsFunc(o.opt.AllowedHosts,
		func(h string) bool { return strings.EqualFold(h, u.Host) }) {
		return "", fmt.Errorf("host %q is not allowed; this connector opens %s only", u.Host, o.opt.Origin.Host)
	}
	u.User = nil
	return u.String(), nil
}

// waitFor blocks until selector matches an element. Evaluation errors while
// the page navigates are retried.
func (o *run) waitFor(ctx context.Context, sel string) error {
	ctx, cancel := context.WithTimeout(ctx, o.step)
	defer cancel()
	expr := `JSON.stringify(document.querySelector(` + lit(sel) + `) !== null)`
	var last error
	for {
		found, err := js[bool](ctx, expr)
		if err == nil && found {
			return nil
		}
		if err != nil {
			last = err
		}
		select {
		case <-ctx.Done():
			var ex *chromedp.ExceptionError
			if errors.As(last, &ex) {
				return fmt.Errorf("selector %q is not valid CSS", sel)
			}
			return fmt.Errorf("no element matches %q", sel)
		case <-time.After(100 * time.Millisecond):
		}
	}
}

// settle waits for a navigation that a click or a key may have started.
func (o *run) settle(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, o.step)
	defer cancel()
	wait := 250 * time.Millisecond
	for {
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		wait = 100 * time.Millisecond
		if done, err := js[bool](ctx, `JSON.stringify(document.readyState === 'complete')`); err == nil && done {
			return
		}
	}
}

// quiet waits until the page stops changing: the same address and the same
// amount of text three times in a row. A single-page application renders,
// and redirects to its login, from JavaScript after the load event; a plain
// page passes after a few hundred milliseconds.
func (o *run) quiet(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, o.step)
	defer cancel()
	last, same := "", 0
	for same < 3 {
		select {
		case <-ctx.Done():
			return
		case <-time.After(200 * time.Millisecond):
		}
		cur, err := js[string](ctx, `JSON.stringify(location.href + '|' + document.readyState + '|' + (document.body ? document.body.innerText.length : 0))`)
		if err != nil || !strings.Contains(cur, "|complete|") {
			same = 0
			continue
		}
		if cur == last {
			same++
		} else {
			last, same = cur, 0
		}
	}
}

func (o *run) loggedOut(ctx context.Context, test func(string) bool) error {
	if test == nil {
		return nil
	}
	if loc, err := chromedp.Run(ctx, chromedp.Location()); err == nil && test(loc) {
		return ErrLoggedOut
	}
	return nil
}

var keys = map[string]string{"enter": kb.Enter, "tab": kb.Tab, "escape": kb.Escape, "esc": kb.Escape,
	"backspace": kb.Backspace, "delete": kb.Delete, "arrowdown": kb.ArrowDown, "arrowup": kb.ArrowUp,
	"arrowleft": kb.ArrowLeft, "arrowright": kb.ArrowRight, "pagedown": kb.PageDown, "pageup": kb.PageUp,
	"home": kb.Home, "end": kb.End, "space": " "}

func (o *run) add(s config.Step, v any) {
	name := s.Name
	if name == "" {
		name = s.Action
	}
	o.res.Outputs = append(o.res.Outputs, Output{Name: name, Value: v})
}

func (o *run) do(ctx context.Context, s config.Step) error {
	switch s.Action {
	case "goto":
		u, err := o.target(s.URL)
		if err != nil {
			return err
		}
		resp, err := chromedp.Run(ctx, chromedp.NavigateResponse(u))
		if err != nil {
			return fmt.Errorf("cannot open %s: %v", u, err)
		}
		if resp != nil {
			o.res.Status = int(resp.Status)
		}
		o.quiet(ctx)
		return o.loggedOut(ctx, o.opt.LoginURL)

	case "click":
		if err := o.waitFor(ctx, s.Selector); err != nil {
			return err
		}
		cctx, cancel := context.WithTimeout(ctx, o.step)
		defer cancel()
		if err := chromedp.Do(cctx, chromedp.Click(chromedp.CSS(s.Selector))); err != nil {
			return fmt.Errorf("cannot click %q (is it visible?): %v", s.Selector, err)
		}
		o.settle(ctx)
		o.quiet(ctx)
		return o.loggedOut(ctx, o.opt.LoginPage)

	case "fill":
		if err := o.waitFor(ctx, s.Selector); err != nil {
			return err
		}
		// Set the value the way typing does: through the native setter, then
		// input and change, which is what form scripts listen to.
		ok, err := js[bool](ctx, `(() => { const e = document.querySelector(`+lit(s.Selector)+`), v = `+lit(s.Value)+`;
if (!e || !('value' in e)) return 'false';
e.focus();
const p = e instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype
  : e instanceof HTMLSelectElement ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
const d = Object.getOwnPropertyDescriptor(p, 'value');
if (d && d.set) d.set.call(e, v); else e.value = v;
e.dispatchEvent(new Event('input', {bubbles: true}));
e.dispatchEvent(new Event('change', {bubbles: true}));
return JSON.stringify(e.value === v); })()`)
		if err != nil {
			return err
		}
		if !ok {
			return fmt.Errorf("%q did not take the value (not a form field, or a select without that option)", s.Selector)
		}
		return nil

	case "press":
		if s.Selector != "" {
			if err := o.waitFor(ctx, s.Selector); err != nil {
				return err
			}
			if _, err := js[bool](ctx, `(document.querySelector(`+lit(s.Selector)+`).focus(), 'true')`); err != nil {
				return err
			}
		}
		k, ok := keys[strings.ToLower(s.Key)]
		if !ok {
			if len([]rune(s.Key)) != 1 {
				return fmt.Errorf("unknown key %q", s.Key)
			}
			k = s.Key
		}
		if err := chromedp.Do(ctx, chromedp.KeyEvent(k)); err != nil {
			return err
		}
		o.settle(ctx)
		o.quiet(ctx)
		return o.loggedOut(ctx, o.opt.LoginPage)

	case "wait":
		if s.Selector != "" {
			return o.waitFor(ctx, s.Selector)
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(time.Duration(s.Ms) * time.Millisecond):
			return nil
		}

	case "text", "html":
		sel, prop := s.Selector, "innerText"
		if sel == "" {
			sel = "html"
		} else if err := o.waitFor(ctx, sel); err != nil {
			return err
		}
		if s.Action == "html" {
			prop = "outerHTML"
		}
		v, err := js[string](ctx, `JSON.stringify((e => e ? (e.`+prop+` || e.textContent || '') : '')(document.querySelector(`+lit(sel)+`)))`)
		if err != nil {
			return err
		}
		o.add(s, clip(strings.TrimSpace(v), o.opt.MaxText))
		return nil

	case "snapshot":
		snap, err := js[Snapshot](ctx, snapshotJS)
		if err != nil {
			return err
		}
		snap.Text = clip(snap.Text, o.opt.MaxText)
		o.add(s, snap)
		return nil

	case "eval":
		v, err := js[any](ctx, `(async () => { `+s.Script+`
})().then(v => JSON.stringify(v === undefined ? null : v))`)
		if err != nil {
			var ex *chromedp.ExceptionError
			if errors.As(err, &ex) {
				return fmt.Errorf("script failed: %s", clip(ex.Error(), 300))
			}
			return err
		}
		o.add(s, v)
		return nil

	case "screenshot":
		img, err := chromedp.Run(ctx, chromedp.FullScreenshot(70))
		if err != nil {
			return err
		}
		if len(o.res.Images) < 3 {
			o.res.Images = append(o.res.Images, img)
		}
		return nil
	}
	return fmt.Errorf("unknown action %q", s.Action)
}

// Snapshot describes a page to the model: what it says and what can be
// done on it.
type Snapshot struct {
	Title  string  `json:"title"`
	URL    string  `json:"url"`
	Text   string  `json:"text"`
	Links  []Link  `json:"links,omitempty"`
	Fields []Field `json:"fields,omitempty"`
	// Frames are the documents shown in frames and iframes. The steps work on
	// the top document: open a frame's URL with goto to work inside it.
	Frames []string `json:"frames,omitempty"`
}

// Link is an anchor of the page.
type Link struct {
	Text string `json:"text"`
	Href string `json:"href"`
}

// Field is a form control, with a selector the fill and click steps accept.
type Field struct {
	Selector string   `json:"selector"`
	Type     string   `json:"type"`
	Label    string   `json:"label,omitempty"`
	Value    string   `json:"value,omitempty"`
	Options  []string `json:"options,omitempty"`
}

const snapshotJS = `(() => {
const cut = (s, n) => { s = (s || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n) + '…' : s; };
const esc = s => (window.CSS && CSS.escape) ? CSS.escape(s) : s;
const sel = e => {
  if (e.id) return '#' + esc(e.id);
  const tag = e.tagName.toLowerCase();
  if (e.name) { const s = tag + '[name="' + e.name.replace(/"/g, '\\"') + '"]';
    if (document.querySelectorAll(s).length === 1) return s; }
  const same = Array.from(document.querySelectorAll(tag));
  return same.length === 1 ? tag : null;
};
const links = [], seen = new Set();
for (const a of document.querySelectorAll('a[href]')) {
  if (links.length >= 80) break;
  const href = a.href, text = cut(a.innerText || a.title, 80);
  if (!href || href.startsWith('javascript:') || !text || seen.has(href)) continue;
  seen.add(href); links.push({text, href});
}
const fields = [];
for (const e of document.querySelectorAll('input, textarea, select, button')) {
  if (fields.length >= 80) break;
  const type = (e.type || e.tagName).toLowerCase();
  if (type === 'hidden') continue;
  const s = sel(e); if (!s) continue;
  const lab = e.labels && e.labels[0] ? e.labels[0].innerText : (e.placeholder || e.title || e.name || '');
  const f = {selector: s, type, label: cut(type === 'button' || type === 'submit' ? (e.innerText || e.value || lab) : lab, 60)};
  if (type !== 'password' && type !== 'button' && type !== 'submit' && e.value) f.value = cut(e.value, 80);
  if (e.tagName === 'SELECT') f.options = Array.from(e.options).slice(0, 30).map(o => o.value + (o.text && o.text !== o.value ? ' (' + cut(o.text, 30) + ')' : ''));
  fields.push(f);
}
const frames = Array.from(document.querySelectorAll('iframe[src], frame[src]')).map(f => f.src).filter(Boolean).slice(0, 30);
const body = document.body && document.body.tagName !== 'FRAMESET' ? document.body.innerText : '';
return JSON.stringify({title: document.title, url: location.href, text: (body || '').trim(), links, fields, frames});
})()`

// finish reads the page identity, the cookies and the storage back.
func (o *run) finish(ctx context.Context, st *session.State) {
	o.mu.Lock()
	o.res.Dialogs = append([]string(nil), o.seen...)
	o.mu.Unlock()
	if loc, err := chromedp.Run(ctx, chromedp.Location()); err == nil {
		o.res.URL = loc
	}
	if title, err := chromedp.Run(ctx, chromedp.Title()); err == nil {
		o.res.Title = title
	}
	got, err := chromedp.Call(ctx, storage.GetCookies, storage.GetCookiesParams{})
	if err != nil {
		o.r.log.Warn("browser: cannot read cookies back", "err", err.Error())
		return
	}
	// Chrome now holds the truth: what it kept of the cookies it was given,
	// plus everything the OA set or removed during the operation.
	cookies := make([]session.Cookie, 0, len(got.Cookies))
	for _, c := range got.Cookies {
		k := session.Cookie{Name: c.Name, Value: c.Value, Domain: c.Domain, Path: c.Path, Expires: c.Expires,
			HTTPOnly: c.HTTPOnly, Secure: c.Secure, SameSite: string(c.SameSite)}
		if c.Session {
			k.Expires = -1
		}
		cookies = append(cookies, k)
	}
	if len(cookies) > 0 || len(st.Cookies) == 0 {
		st.Cookies = cookies
	}
	type stores struct {
		Local   map[string]string `json:"local"`
		Session map[string]string `json:"session"`
	}
	origin := o.opt.Origin.Scheme + "://" + o.opt.Origin.Host
	s, err := js[*stores](ctx, `(() => { if (location.origin !== `+lit(origin)+`) return 'null';
const dump = s => { const o = {}; for (let i = 0; i < s.length; i++) { const k = s.key(i); if (k !== `+lit(seedFlag)+`) o[k] = s.getItem(k); } return o; };
return JSON.stringify({local: dump(localStorage), session: dump(sessionStorage)}); })()`)
	if err == nil && s != nil {
		st.Local, st.Session = s.Local, s.Session
	}
}
