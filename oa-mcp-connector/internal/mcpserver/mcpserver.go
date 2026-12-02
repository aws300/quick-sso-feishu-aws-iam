// Package mcpserver is the MCP endpoint (/mcp): Streamable HTTP in stateless
// JSON mode (official Go SDK), behind a Bearer check against tokens issued by
// the oauth package. Each request gets a server whose tool list is filtered
// by the token's scopes (oa.read: read tools, oa.write: write tools).
package mcpserver

import (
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

// Handler builds the /mcp handler.
func Handler(cfg *config.Config, as *oauth.Service, backend oa.Backend, kv store.KV, log *slog.Logger) http.Handler {
	t := &tools{as: as, oa: backend, kv: kv, log: log}
	h := mcp.NewStreamableHTTPHandler(func(r *http.Request) *mcp.Server {
		p := oauth.Caller(r.Context())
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
	return originCheck(cfg.Server.AllowedOrigins, as.Bearer(as.MCPGuard(h)))
}

const instructions = "Tools for the company OA: the user's to-do approvals, process details, search, " +
	"directory, approving or rejecting, and leave requests. Before oa_approve or oa_create_leave, repeat the " +
	"process title and the comment to the user and wait for confirmation."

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
