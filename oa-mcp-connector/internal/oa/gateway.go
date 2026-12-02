package oa

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

// DefaultEndpoints are placeholders in the shape of the design document;
// replace them with the OA's real paths in oa.gateway.endpoints.
var DefaultEndpoints = map[string]string{
	"listTodos":      "GET /api/todo/list",
	"getFlow":        "GET /api/flow/{id}",
	"searchFlows":    "GET /api/flow/search",
	"searchContacts": "GET /api/contact/search",
	"approve":        "POST /api/flow/{id}/approve",
	"createLeave":    "POST /api/flow/leave",
}

// Gateway calls the intranet OA gateway. Every request carries the user in
// UserHeader and, when configured, the user's upstream token as Bearer; the
// gateway (or the OA) authorizes per user. The response bodies are expected
// in the JSON shapes of this package's types.
type Gateway struct {
	cfg  config.Gateway
	eps  map[string]string
	http *http.Client
}

var _ Backend = (*Gateway)(nil)

// NewGateway loads the mTLS material.
func NewGateway(cfg config.Gateway) (*Gateway, error) {
	tc := &tls.Config{MinVersion: tls.VersionTLS12}
	if cfg.CAFile != "" {
		pem, err := os.ReadFile(cfg.CAFile)
		if err != nil {
			return nil, fmt.Errorf("oa.gateway.caFile: %w", err)
		}
		pool := x509.NewCertPool()
		if !pool.AppendCertsFromPEM(pem) {
			return nil, errors.New("oa.gateway.caFile: no certificate")
		}
		tc.RootCAs = pool
	}
	if cfg.CertFile != "" || cfg.KeyFile != "" {
		cert, err := tls.LoadX509KeyPair(cfg.CertFile, cfg.KeyFile)
		if err != nil {
			return nil, fmt.Errorf("oa.gateway client certificate: %w", err)
		}
		tc.Certificates = []tls.Certificate{cert}
	}
	eps := map[string]string{}
	for k, v := range DefaultEndpoints {
		eps[k] = v
	}
	for k, v := range cfg.Endpoints {
		eps[k] = v
	}
	// Redirects are not followed: an OA that sends the user to its SSO page
	// (302) means the user's authorization is gone (ErrReauth).
	return &Gateway{cfg: cfg, eps: eps, http: &http.Client{Timeout: cfg.Timeout.Duration,
		Transport:     &http.Transport{TLSClientConfig: tc, ForceAttemptHTTP2: true},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}, nil
}

func (g *Gateway) do(ctx context.Context, u User, op, id string, query url.Values, body, out any) error {
	method, path, ok := strings.Cut(g.eps[op], " ")
	if !ok {
		return fmt.Errorf("oa.gateway.endpoints.%s: want \"METHOD /path\"", op)
	}
	path = strings.ReplaceAll(path, "{id}", url.PathEscape(id))
	full := strings.TrimRight(g.cfg.BaseURL, "/") + path
	if len(query) > 0 {
		full += "?" + query.Encode()
	}
	var rd io.Reader
	if body != nil {
		b, err := json.Marshal(body)
		if err != nil {
			return err
		}
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, full, rd)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	req.Header.Set(g.cfg.UserHeader, u.Subject)
	if g.cfg.ForwardUpstreamToken && u.UpstreamToken != nil {
		tok, err := u.UpstreamToken(ctx)
		if err != nil {
			return err
		}
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	resp, err := g.http.Do(req)
	if err != nil {
		return fmt.Errorf("OA gateway unreachable: %w", err)
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	switch {
	case resp.StatusCode == http.StatusUnauthorized || resp.StatusCode/100 == 3:
		return ErrReauth
	case resp.StatusCode == http.StatusNotFound:
		return ErrNotFound
	case resp.StatusCode == http.StatusBadRequest || resp.StatusCode == http.StatusConflict ||
		resp.StatusCode == http.StatusUnprocessableEntity:
		return fmt.Errorf("%w: %s", ErrInvalid, firstLine(data))
	case resp.StatusCode/100 != 2:
		return &Error{Status: resp.StatusCode, Msg: firstLine(data)}
	}
	if out == nil {
		return nil
	}
	if err := json.Unmarshal(data, out); err != nil {
		return fmt.Errorf("OA gateway: unexpected response: %w", err)
	}
	return nil
}

func firstLine(b []byte) string {
	s := strings.TrimSpace(string(b))
	if i := strings.IndexByte(s, '\n'); i >= 0 {
		s = s[:i]
	}
	if len(s) > 200 {
		s = s[:200]
	}
	return s
}

// ListTodos implements Backend.
func (g *Gateway) ListTodos(ctx context.Context, u User, status string, pageSize int, cursor string) (*TodoPage, error) {
	var p TodoPage
	q := url.Values{"status": {status}, "page_size": {fmt.Sprint(pageSize)}}
	if cursor != "" {
		q.Set("cursor", cursor)
	}
	return &p, g.do(ctx, u, "listTodos", "", q, nil, &p)
}

// GetFlow implements Backend.
func (g *Gateway) GetFlow(ctx context.Context, u User, id string) (*Flow, error) {
	var f Flow
	return &f, g.do(ctx, u, "getFlow", id, nil, nil, &f)
}

// SearchFlows implements Backend.
func (g *Gateway) SearchFlows(ctx context.Context, u User, keyword, from, to string) ([]Flow, error) {
	var out struct {
		Items []Flow `json:"items"`
	}
	q := url.Values{}
	for k, v := range map[string]string{"keyword": keyword, "from": from, "to": to} {
		if v != "" {
			q.Set(k, v)
		}
	}
	return out.Items, g.do(ctx, u, "searchFlows", "", q, nil, &out)
}

// SearchContacts implements Backend.
func (g *Gateway) SearchContacts(ctx context.Context, u User, query string) ([]Contact, error) {
	var out struct {
		Items []Contact `json:"items"`
	}
	return out.Items, g.do(ctx, u, "searchContacts", "", url.Values{"query": {query}}, nil, &out)
}

// Approve implements Backend.
func (g *Gateway) Approve(ctx context.Context, u User, id, action, comment, transferTo string) (*Decision, error) {
	var d Decision
	body := map[string]string{"action": action, "comment": comment, "transfer_to": transferTo}
	return &d, g.do(ctx, u, "approve", id, nil, body, &d)
}

// CreateLeave implements Backend.
func (g *Gateway) CreateLeave(ctx context.Context, u User, l Leave) (*Flow, error) {
	var f Flow
	return &f, g.do(ctx, u, "createLeave", "", nil, l, &f)
}
