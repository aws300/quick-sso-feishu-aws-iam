// Package app wires the connector. A service is one issuer with
//
//	/.well-known/oauth-protected-resource[/mcp]   RFC 9728 metadata (Quick's discovery)
//	/.well-known/oauth-authorization-server       RFC 8414 metadata
//	/oauth/authorize, /oauth/callback, /oauth/consent, /oauth/token, /oauth/revoke
//	/mcp                                          MCP Streamable HTTP (stateless, JSON)
//
// Handler (the main port) serves:
//
//	/…                                   the OAuth mode, when upstream is configured; also below
//	                                     the path of server.publicBaseUrl
//	/_/connector/<product>/…             one service per product of the browser mode, plus /api/…;
//	                                     its public address follows the request (config.PublicBase)
//	/healthz, /readyz                    probes
//
// AuthHandler (the auth port) serves the sign-in page of the products on the
// OA hosts, and Run keeps their sessions alive. cmd/server runs all three;
// the tests drive the same handlers.
package app

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"net/url"
	"runtime/debug"
	"strings"
	"sync"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/browser"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/mcpserver"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oa"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/product"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

// App is the assembled service.
type App struct {
	Handler http.Handler
	// AuthHandler is nil without products.
	AuthHandler http.Handler
	// OAuth is the service of the OAuth mode; nil when only products are
	// configured.
	OAuth    *oauth.Service
	Products []*product.Product
	Store    store.KV
}

// Run keeps the sessions of all products alive until ctx ends.
func (a *App) Run(ctx context.Context) {
	var wg sync.WaitGroup
	for _, p := range a.Products {
		wg.Add(1)
		go func() {
			defer wg.Done()
			p.Keeper.Run(ctx)
		}()
	}
	wg.Wait()
}

// Options let tests replace the parts that talk to the outside.
type Options struct {
	Upstream   oauth.Upstream // default: OIDC client from cfg.Upstream
	Backend    oa.Backend     // default: from cfg.OA
	Store      store.KV       // default: from cfg.Store
	HTTPClient *http.Client   // for the upstream client
	Runner     *browser.Runner
}

// New builds the service. It fails when a configured dependency cannot be
// used (Redis unreachable, upstream discovery failing, mTLS files missing).
func New(ctx context.Context, cfg *config.Config, log *slog.Logger, opt Options) (*App, error) {
	kv := opt.Store
	if kv == nil {
		var err error
		if kv, err = store.Open(ctx, cfg.Store.Redis); err != nil {
			return nil, err
		}
	}
	s, err := seal.New(cfg.EncryptionKey())
	if err != nil {
		return nil, err
	}
	mux := http.NewServeMux()
	out := &App{Store: kv}
	if cfg.Legacy() {
		up := opt.Upstream
		if up == nil {
			c, err := upstream.New(ctx, cfg.Upstream, cfg.Server.PublicBaseURL+"/oauth/callback", opt.HTTPClient)
			if err != nil {
				return nil, err
			}
			up = c
		}
		backend := opt.Backend
		if backend == nil {
			switch cfg.OA.Backend {
			case "gateway":
				g, err := oa.NewGateway(cfg.OA.Gateway)
				if err != nil {
					return nil, err
				}
				backend = g
			default:
				backend = oa.NewDemo()
			}
		}
		as := oauth.New(cfg, kv, s, up, log)
		as.Routes(mux)
		mux.Handle("/mcp", mcpserver.Handler(cfg, as, backend, kv, log))
		out.OAuth = as
		// Behind a proxy that keeps the path (the customer proxy route), the
		// same routes are also served below the path of the public URL.
		if u, err := url.Parse(cfg.Server.PublicBaseURL); err == nil && strings.Trim(u.Path, "/") != "" {
			base := "/" + strings.Trim(u.Path, "/")
			sub := http.NewServeMux()
			as.Routes(sub)
			sub.Handle("/mcp", mcpserver.Handler(cfg, as, backend, kv, log))
			mux.Handle(base+"/", http.StripPrefix(base, sub))
		}
	}
	if len(cfg.Products) > 0 {
		runner := opt.Runner
		if runner == nil {
			runner = browser.New(cfg.Chrome, log)
		}
		for _, pc := range cfg.Products {
			p, err := product.New(cfg, pc, kv, s, runner, log)
			if err != nil {
				return nil, err
			}
			out.Products = append(out.Products, p)
			sub := http.NewServeMux()
			p.OAuth.Routes(sub)
			sub.Handle("/mcp", mcpserver.ProductHandler(cfg, p, log))
			sub.Handle("/api/", p.API())
			sub.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok")) })
			// The product does not know its public address in advance: it may
			// be called directly or through a proxy that strips a prefix
			// (https://<cloudfront>/_/proxy/<customer>/…). Each request tells.
			mount := cfg.ProductPath(pc.Name)
			inner := http.StripPrefix(mount, sub)
			mux.Handle(mount+"/", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				base := cfg.PublicBase(r) + mount
				inner.ServeHTTP(w, r.WithContext(oauth.WithBase(r.Context(), base)))
			}))
		}
		out.AuthHandler = recoverer(log, accessLog(log, product.AuthHandler(out.Products, s, log)))
	}
	if len(cfg.Products) > 0 {
		// RFC 8414 and RFC 9728 put the metadata of an issuer or resource
		// with a path at the host root: /.well-known/<kind>/<path>. MCP
		// clients look there first. Served for the direct address; behind a
		// proxy prefix the root belongs to the proxy's host, and the clients
		// fall back to <issuer>/.well-known/openid-configuration.
		for _, kind := range []string{"oauth-authorization-server", "openid-configuration", "oauth-protected-resource"} {
			root := "/.well-known/" + kind
			mux.HandleFunc("GET "+root+"/_/connector/", func(w http.ResponseWriter, r *http.Request) {
				name, rest, _ := strings.Cut(strings.TrimPrefix(r.URL.Path, root+"/_/connector/"), "/")
				if (rest != "" && rest != "mcp") || (rest == "mcp") != (kind == "oauth-protected-resource") {
					http.NotFound(w, r)
					return
				}
				r2 := r.Clone(r.Context())
				r2.URL.Path = cfg.ProductPath(name) + root
				if rest != "" {
					r2.URL.Path += "/" + rest
				}
				mux.ServeHTTP(w, r2)
			})
		}
	}
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("ok")) })
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		if err := kv.Ping(ctx); err != nil {
			http.Error(w, "store not ready", http.StatusServiceUnavailable)
			return
		}
		_, _ = w.Write([]byte("ok"))
	})
	out.Handler = recoverer(log, accessLog(log, mux))
	return out, nil
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

func (w *statusWriter) Flush() {
	if f, ok := w.ResponseWriter.(http.Flusher); ok {
		f.Flush()
	}
}

func (w *statusWriter) Unwrap() http.ResponseWriter { return w.ResponseWriter }

// accessLog writes one line per request: method, path (no query: it can
// carry codes), status, duration. Probes are skipped.
func accessLog(log *slog.Logger, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/healthz") || r.URL.Path == "/readyz" {
			next.ServeHTTP(w, r)
			return
		}
		start := time.Now()
		sw := &statusWriter{ResponseWriter: w, status: http.StatusOK}
		next.ServeHTTP(sw, r)
		log.Info("http", "event", "access", "method", r.Method, "path", r.URL.Path, "status", sw.status,
			"ms", time.Since(start).Milliseconds(), "remote", r.RemoteAddr)
	})
}

func recoverer(log *slog.Logger, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			if v := recover(); v != nil {
				if v == http.ErrAbortHandler {
					panic(v)
				}
				log.Error("panic", "err", fmt.Sprint(v), "stack", string(debug.Stack()))
				http.Error(w, "internal error", http.StatusInternalServerError)
			}
		}()
		next.ServeHTTP(w, r)
	})
}
