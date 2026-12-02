// Package app wires the connector: one HTTP server with
//
//	/.well-known/oauth-protected-resource[/mcp]   RFC 9728 metadata (Quick's discovery)
//	/.well-known/oauth-authorization-server       RFC 8414 metadata
//	/oauth/authorize, /oauth/callback, /oauth/consent, /oauth/token, /oauth/revoke
//	/mcp                                          MCP Streamable HTTP (stateless, JSON)
//	/healthz, /readyz                             probes
//
// cmd/server runs it; the tests drive the same handler.
package app

import (
	"context"
	"fmt"
	"log/slog"
	"net/http"
	"runtime/debug"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/mcpserver"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oa"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/upstream"
)

// App is the assembled service.
type App struct {
	Handler http.Handler
	OAuth   *oauth.Service
	Store   store.KV
}

// Options let tests replace the parts that talk to the outside.
type Options struct {
	Upstream   oauth.Upstream // default: OIDC client from cfg.Upstream
	Backend    oa.Backend     // default: from cfg.OA
	Store      store.KV       // default: from cfg.Store
	HTTPClient *http.Client   // for the upstream client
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

	mux := http.NewServeMux()
	as.Routes(mux)
	mux.Handle("/mcp", mcpserver.Handler(cfg, as, backend, kv, log))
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
	return &App{Handler: recoverer(log, accessLog(log, mux)), OAuth: as, Store: kv}, nil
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
		if r.URL.Path == "/healthz" || r.URL.Path == "/readyz" {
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
