// Package mcpserver is the MCP endpoint (/mcp): Streamable HTTP in stateless
// JSON mode (official Go SDK), behind a Bearer check against tokens issued by
// the oauth package. Each request gets a server whose tool list is filtered
// by the token's scopes (oa.read: read tools, oa.write: write tools).
package mcpserver

import (
	"context"
	"log/slog"
	"net/http"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oa"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/oauth"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

// Version is reported in serverInfo.
var Version = "0.1.0"

type principalKey struct{}

// Handler builds the /mcp handler.
func Handler(cfg *config.Config, as *oauth.Service, backend oa.Backend, kv store.KV, log *slog.Logger) http.Handler {
	t := &tools{as: as, oa: backend, kv: kv, log: log}
	h := mcp.NewStreamableHTTPHandler(func(r *http.Request) *mcp.Server {
		p, _ := r.Context().Value(principalKey{}).(*oauth.Principal)
		srv := mcp.NewServer(&mcp.Implementation{Name: "oa-mcp", Title: cfg.OAuth.ResourceName, Version: Version},
			&mcp.ServerOptions{Instructions: instructions})
		t.register(srv, p)
		return srv
	}, &mcp.StreamableHTTPOptions{
		Stateless:                  true,
		JSONResponse:               true,
		DisableLocalhostProtection: cfg.Server.DisableLocalhostProtection,
		Logger:                     log.With("component", "mcp"),
	})
	return originCheck(cfg.Server.AllowedOrigins, bearer(cfg, as, log, h))
}

const instructions = "Tools for the company OA: the user's to-do approvals, process details, search, " +
	"directory, approving or rejecting, and leave requests. Before oa_approve or oa_create_leave, repeat the " +
	"process title and the comment to the user and wait for confirmation."

// bearer admits requests with a valid token; anything else gets 401 with the
// resource metadata URL (RFC 9728), which is how Quick discovers the
// authorization server.
func bearer(cfg *config.Config, as *oauth.Service, log *slog.Logger, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var tok string
		for _, name := range cfg.Server.AuthHeaders {
			v := r.Header.Get(name)
			if len(v) > 7 && strings.EqualFold(v[:7], "bearer ") {
				tok = strings.TrimSpace(v[7:])
				break
			}
		}
		if tok == "" {
			w.Header().Set("WWW-Authenticate", as.Challenge(""))
			http.Error(w, `{"error":"invalid_token","error_description":"Bearer token required"}`, http.StatusUnauthorized)
			return
		}
		p := as.Verify(r.Context(), tok)
		if p == nil {
			log.Info("mcp: token rejected", "event", "invalid_token")
			w.Header().Set("WWW-Authenticate", as.Challenge("invalid_token"))
			http.Error(w, `{"error":"invalid_token","error_description":"token unknown, expired or revoked"}`,
				http.StatusUnauthorized)
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), principalKey{}, p)))
	})
}

// originCheck: the Streamable HTTP spec requires servers to validate Origin
// against DNS rebinding. Server-to-server calls (Quick) send none.
func originCheck(allowed []string, next http.Handler) http.Handler {
	ok := map[string]bool{}
	for _, o := range allowed {
		ok[strings.TrimRight(o, "/")] = true
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if o := r.Header.Get("Origin"); o != "" && !ok[o] {
			http.Error(w, `{"error":"origin not allowed"}`, http.StatusForbidden)
			return
		}
		next.ServeHTTP(w, r)
	})
}
