package app_test

import (
	"context"
	"net/http"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type guardRT struct{ tok, ua string }

func (b guardRT) RoundTrip(r *http.Request) (*http.Response, error) {
	r = r.Clone(r.Context())
	r.Header.Set("Authorization", "Bearer "+b.tok)
	r.Header.Set("User-Agent", b.ua)
	return http.DefaultTransport.RoundTrip(r)
}

func connectAs(endpoint, tok, name, ua string) (*mcp.ClientSession, error) {
	c := mcp.NewClient(&mcp.Implementation{Name: name, Version: "1"}, nil)
	return c.Connect(context.Background(), &mcp.StreamableClientTransport{Endpoint: endpoint,
		HTTPClient: &http.Client{Transport: guardRT{tok, ua}}, MaxRetries: -1}, nil)
}

// works reports whether an MCP client with this name and User-Agent gets the
// tool list. (The SDK client reports a refused initialize only on first use.)
func works(endpoint, tok, name, ua string) bool {
	s, err := connectAs(endpoint, tok, name, ua)
	if err != nil {
		return false
	}
	defer s.Close()
	lt, err := s.ListTools(context.Background(), nil)
	return err == nil && len(lt.Tools) > 0
}

func rawMCP(t *testing.T, endpoint, tok, body string) (int, string) {
	t.Helper()
	req, _ := http.NewRequest("POST", endpoint, strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+tok)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	b := make([]byte, 2000)
	n, _ := resp.Body.Read(b)
	return resp.StatusCode, string(b[:n])
}

// A token of an OAuth client limited to named MCP clients serves only a
// client that introduced itself with an allowed name; the REST API is not a
// way around it. Unrestricted clients are untouched.
func TestOnlyAllowedMCPClients(t *testing.T) {
	e := newBrowserEnv(t)
	b := e.employee()
	tok := e.loginPublic(b, e.w3b, "guarded")
	ep := e.w3b + "/mcp"
	list := `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`

	// Before any handshake: no tools, no REST.
	if st, body := rawMCP(t, ep, tok, list); st != 403 || !strings.Contains(body, "client_not_allowed") {
		t.Fatalf("tools/list without initialize: %d %s", st, body)
	}
	if st, body := rawMCP(t, ep, tok, `[{"jsonrpc":"2.0","method":"notifications/initialized"},`+list+`]`); st != 403 {
		t.Fatalf("batch without initialize: %d %s", st, body)
	}
	if st, _ := apiCall(t, "GET", e.w3b+"/api/session", tok, ""); st != 403 {
		t.Fatalf("REST without initialize: %d", st)
	}
	// Another MCP client is refused at initialize, and that leaves no mark.
	const initCursor = `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"cursor","version":"1"}}}`
	if st, body := rawMCP(t, ep, tok, initCursor); st != 403 || !strings.Contains(body, "client_not_allowed") {
		t.Fatalf("initialize of another MCP client: %d %s", st, body)
	}
	if works(ep, tok, "cursor", "x") {
		t.Fatal("another MCP client got the tools")
	}
	if st, _ := rawMCP(t, ep, tok, list); st != 403 {
		t.Fatalf("after a refused initialize: %d", st)
	}
	// An allowed one (patterns are case-insensitive) works, and from then on the grant does.
	if !works(ep, tok, "q dev cli", "") {
		t.Fatal("allowed client refused")
	}
	if st, _ := apiCall(t, "GET", e.w3b+"/api/session", tok, ""); st != 200 {
		t.Fatalf("REST after initialize: %d", st)
	}
	// The stateless protocol names the client in every request: a wrong name is
	// refused even after the grant was admitted.
	if st, _ := rawMCP(t, ep, tok, `{"jsonrpc":"2.0","id":3,"method":"tools/list","params":{"_meta":{"io.modelcontextprotocol/clientInfo":{"name":"cursor","version":"1"}}}}`); st != 403 {
		t.Fatalf("named request of another client: %d", st)
	}
	// The mark belongs to this grant only.
	tok2 := e.loginPublic(e.employee(), e.w3b, "guarded")
	if st, _ := rawMCP(t, ep, tok2, list); st != 403 {
		t.Fatalf("second grant without initialize: %d", st)
	}

	// User-Agent patterns apply to every request.
	ua := e.loginPublic(e.employee(), e.w3b, "guarded-ua")
	if works(ep, ua, "anything", "curl/8") {
		t.Fatal("wrong User-Agent got the tools")
	}
	if !works(ep, ua, "anything", "claude-code/2.1.334 (sdk-cli)") {
		t.Fatal("allowed User-Agent refused")
	}

	// A client without restrictions is served as before, without initialize too.
	free := e.loginPublic(e.employee(), e.w3b, "claude-code")
	if st, body := rawMCP(t, ep, free, list); st != 200 {
		t.Fatalf("unrestricted client: %d %s", st, body)
	}
}
