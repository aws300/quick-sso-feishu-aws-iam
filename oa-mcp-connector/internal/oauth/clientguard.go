package oauth

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"path"
	"strings"
)

// Which application is behind a token.
//
// The OAuth client says who may get tokens at all: only the clients in the
// configuration, there is no dynamic registration. A confidential client
// (Amazon Quick) proves itself with its secret. A public client (Claude
// Code, Kiro: a program on the user's machine) cannot keep a secret, so any
// program could present its client_id and a loopback redirect. For those the
// connector also looks at what the program says it is when it speaks MCP:
// its clientInfo.name, and optionally the User-Agent. The name comes with
// initialize (protocol versions up to 2025-11-25) or in _meta of every
// request (the stateless protocol, SEP-2575). A program can lie about both, so this keeps other MCP clients and scripts out, not
// a program written to imitate an allowed one.

const maxGuardBody = 4 << 20

// freeMethods need no handshake: they come before it or carry nothing.
var freeMethods = map[string]bool{"initialize": true, "ping": true, "server/discover": true}

type rpcClient struct {
	Name string `json:"name"`
}

type rpcPeek struct {
	Method string `json:"method"`
	Params struct {
		ClientInfo *rpcClient `json:"clientInfo"` // initialize
		Meta       struct {
			ClientInfo *rpcClient `json:"io.modelcontextprotocol/clientInfo"` // every request, SEP-2575
		} `json:"_meta"`
	} `json:"params"`
}

// client is the name the request gives for its sender, if it gives one.
func (m rpcPeek) client() (string, bool) {
	if c := m.Params.Meta.ClientInfo; c != nil {
		return c.Name, true
	}
	if c := m.Params.ClientInfo; c != nil && m.Method == "initialize" {
		return c.Name, true
	}
	return "", false
}

func matchAny(patterns []string, v string) bool {
	v = strings.ToLower(v)
	for _, p := range patterns {
		if ok, _ := path.Match(strings.ToLower(p), v); ok {
			return true
		}
	}
	return false
}

func (s *Service) handshakeKey(p *Principal) string { return "mcpok#" + p.family }

func (s *Service) refuse(w http.ResponseWriter, p *Principal, reason, msg string) {
	s.log.Warn("client refused", "event", "client_refused", "client_id", p.ClientID, "sub", p.Subject, "reason", reason)
	writeJSON(w, http.StatusForbidden, map[string]string{"error": "client_not_allowed", "error_description": msg})
}

// MCPGuard goes between Bearer and the MCP handler. For a token of a
// restricted OAuth client, a request that names its MCP client must name an
// allowed one, and a request that names none is served only for a grant
// whose client has named itself before.
func (s *Service) MCPGuard(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := Caller(r.Context())
		cl, ok := s.cfg.Client(p.ClientID)
		if !ok {
			next.ServeHTTP(w, r)
			return
		}
		if len(cl.UserAgents) > 0 && !matchAny(cl.UserAgents, r.UserAgent()) {
			s.refuse(w, p, "user_agent", "this connector is not available to this application")
			return
		}
		if r.Method != http.MethodPost {
			next.ServeHTTP(w, r)
			return
		}
		body, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxGuardBody))
		if err != nil {
			http.Error(w, "request too large", http.StatusRequestEntityTooLarge)
			return
		}
		r.Body = io.NopCloser(bytes.NewReader(body))
		var msgs []rpcPeek
		if t := bytes.TrimSpace(body); len(t) > 0 && t[0] == '[' {
			_ = json.Unmarshal(t, &msgs)
		} else {
			var one rpcPeek
			if json.Unmarshal(t, &one) == nil {
				msgs = []rpcPeek{one}
			}
		}
		// What the application says it is, once per handshake: the values to
		// put in mcpClients and userAgents of its OAuth client.
		for _, m := range msgs {
			if m.Method == "initialize" || m.Method == "server/discover" {
				name, _ := m.client()
				s.log.Info("mcp client", "event", "mcp_client", "client_id", p.ClientID, "sub", p.Subject,
					"method", m.Method, "name", truncate(name, 80), "user_agent", truncate(r.UserAgent(), 120))
			}
		}
		if len(cl.MCPClients) == 0 {
			next.ServeHTTP(w, r)
			return
		}
		needs, named := false, false
		for _, m := range msgs {
			if name, ok := m.client(); ok {
				if !matchAny(cl.MCPClients, name) {
					s.log.Warn("client refused", "event", "client_refused", "client_id", p.ClientID, "sub", p.Subject,
						"reason", "client_info", "name", truncate(name, 80))
					writeJSON(w, http.StatusForbidden, map[string]string{"error": "client_not_allowed",
						"error_description": "this connector is not available to this MCP client"})
					return
				}
				named = true
				continue
			}
			if m.Method == "initialize" { // without clientInfo
				s.refuse(w, p, "client_info", "this connector is not available to this MCP client")
				return
			}
			if m.Method != "" && !freeMethods[m.Method] && !strings.HasPrefix(m.Method, "notifications/") {
				needs = true
			}
		}
		if named {
			// Remembered for the grant: requests that carry no name (after
			// initialize, in the older protocol versions) are served from now on.
			if err := s.kv.Set(r.Context(), s.handshakeKey(p), []byte("1"), s.cfg.OAuth.RefreshTokenTTL.Duration); err != nil {
				http.Error(w, "store unavailable", http.StatusServiceUnavailable)
				return
			}
			needs = false
		}
		if needs && !s.handshaken(r, p) {
			s.refuse(w, p, "no_initialize", "this connector is only available to its registered MCP clients")
			return
		}
		next.ServeHTTP(w, r)
	})
}

func (s *Service) handshaken(r *http.Request, p *Principal) bool {
	v, err := s.kv.Get(r.Context(), s.handshakeKey(p))
	return err == nil && len(v) > 0
}

// RESTGuard is MCPGuard for the REST endpoints: a restricted client's grant
// may use them only after its MCP client passed initialize, so the REST API
// is not a way around the restriction.
func (s *Service) RESTGuard(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		p := Caller(r.Context())
		cl, ok := s.cfg.Client(p.ClientID)
		if ok && cl.Restricted() {
			if len(cl.UserAgents) > 0 && !matchAny(cl.UserAgents, r.UserAgent()) {
				s.refuse(w, p, "user_agent", "this connector is not available to this application")
				return
			}
			if len(cl.MCPClients) > 0 && !s.handshaken(r, p) {
				s.refuse(w, p, "no_initialize", "this connector is only available to its registered MCP clients")
				return
			}
		}
		next.ServeHTTP(w, r)
	})
}

func truncate(v string, n int) string {
	if len(v) > n {
		return v[:n]
	}
	return v
}
