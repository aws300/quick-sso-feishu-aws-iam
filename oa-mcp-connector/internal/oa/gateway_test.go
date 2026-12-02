package oa

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"encoding/json"
	"encoding/pem"
	"errors"
	"math/big"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/config"
)

type pki struct {
	ca     *x509.Certificate
	caKey  *ecdsa.PrivateKey
	caPool *x509.CertPool
	dir    string
}

func newPKI(t *testing.T) *pki {
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(1), Subject: pkix.Name{CommonName: "intra test CA"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), IsCA: true,
		KeyUsage: x509.KeyUsageCertSign, BasicConstraintsValid: true}
	der, _ := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	ca, _ := x509.ParseCertificate(der)
	p := &pki{ca: ca, caKey: key, caPool: x509.NewCertPool(), dir: t.TempDir()}
	p.caPool.AddCert(ca)
	p.write("ca.pem", "CERTIFICATE", der)
	return p
}

func (p *pki) write(name, typ string, der []byte) string {
	f := filepath.Join(p.dir, name)
	_ = os.WriteFile(f, pem.EncodeToMemory(&pem.Block{Type: typ, Bytes: der}), 0o600)
	return f
}

// issue returns a leaf certificate signed by the CA (and writes it as files).
func (p *pki) issue(name string, usage x509.ExtKeyUsage) (tls.Certificate, string, string) {
	key, _ := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(time.Now().UnixNano()), Subject: pkix.Name{CommonName: name},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		ExtKeyUsage: []x509.ExtKeyUsage{usage}, KeyUsage: x509.KeyUsageDigitalSignature,
		IPAddresses: []net.IP{net.ParseIP("127.0.0.1")}}
	der, _ := x509.CreateCertificate(rand.Reader, tmpl, p.ca, &key.PublicKey, p.caKey)
	kd, _ := x509.MarshalECPrivateKey(key)
	cf, kf := p.write(name+".crt", "CERTIFICATE", der), p.write(name+".key", "EC PRIVATE KEY", kd)
	c, _ := tls.LoadX509KeyPair(cf, kf)
	return c, cf, kf
}

func TestGatewayMTLS(t *testing.T) {
	p := newPKI(t)
	serverCert, _, _ := p.issue("gw", x509.ExtKeyUsageServerAuth)
	_, clientCrt, clientKey := p.issue("connector", x509.ExtKeyUsageClientAuth)

	type seen struct{ user, auth, path, query, body string }
	var last seen
	mux := http.NewServeMux()
	mux.HandleFunc("GET /api/todo/list", func(w http.ResponseWriter, r *http.Request) {
		last = seen{user: r.Header.Get("X-MCP-User"), auth: r.Header.Get("Authorization"), query: r.URL.RawQuery}
		_ = json.NewEncoder(w).Encode(TodoPage{Items: []Todo{{FlowID: "WF-9", Title: "t"}}, NextCursor: "n"})
	})
	mux.HandleFunc("GET /api/flow/{id}", func(w http.ResponseWriter, r *http.Request) {
		switch r.PathValue("id") {
		case "gone":
			http.NotFound(w, r)
		case "sso":
			http.Redirect(w, r, "/login", http.StatusFound)
		case "boom":
			http.Error(w, "db down", 503)
		default:
			_ = json.NewEncoder(w).Encode(Flow{FlowID: r.PathValue("id")})
		}
	})
	mux.HandleFunc("GET /login", func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("<html>")) })
	mux.HandleFunc("POST /api/flow/{id}/approve", func(w http.ResponseWriter, r *http.Request) {
		var b map[string]string
		_ = json.NewDecoder(r.Body).Decode(&b)
		if b["action"] != "approve" {
			http.Error(w, "flow is not pending\nstack...", 409)
			return
		}
		_ = json.NewEncoder(w).Encode(Decision{FlowID: r.PathValue("id"), Status: "approved"})
	})
	srv := httptest.NewUnstartedServer(mux)
	srv.TLS = &tls.Config{Certificates: []tls.Certificate{serverCert}, ClientCAs: p.caPool, ClientAuth: tls.RequireAndVerifyClientCert}
	srv.StartTLS()
	defer srv.Close()

	cfg := config.Gateway{BaseURL: srv.URL, CAFile: filepath.Join(p.dir, "ca.pem"), CertFile: clientCrt, KeyFile: clientKey,
		UserHeader: "X-MCP-User", ForwardUpstreamToken: true, Timeout: config.Duration{Duration: 5 * time.Second}}
	g, err := NewGateway(cfg)
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	u := User{Subject: "1001", UpstreamToken: func(context.Context) (string, error) { return "up-at", nil }}

	pg, err := g.ListTodos(ctx, u, "pending", 5, "c1")
	if err != nil || len(pg.Items) != 1 || pg.NextCursor != "n" {
		t.Fatalf("list: %v %+v", err, pg)
	}
	if last.user != "1001" || last.auth != "Bearer up-at" || last.query != "cursor=c1&page_size=5&status=pending" {
		t.Fatalf("request: %+v", last)
	}
	if f, err := g.GetFlow(ctx, u, "WF-1"); err != nil || f.FlowID != "WF-1" {
		t.Fatalf("get: %v", err)
	}
	for id, want := range map[string]error{"gone": ErrNotFound, "sso": ErrReauth} {
		if _, err := g.GetFlow(ctx, u, id); !errors.Is(err, want) {
			t.Fatalf("%s: want %v, got %v", id, want, err)
		}
	}
	var oe *Error
	if _, err := g.GetFlow(ctx, u, "boom"); !errors.As(err, &oe) || oe.Status != 503 {
		t.Fatalf("503: %v", err)
	}
	if d, err := g.Approve(ctx, u, "WF-1", "approve", "", ""); err != nil || d.Status != "approved" {
		t.Fatalf("approve: %v", err)
	}
	if _, err := g.Approve(ctx, u, "WF-1", "reject", "", ""); !errors.Is(err, ErrInvalid) || len(err.Error()) > 80 {
		t.Fatalf("409: %v", err)
	}
	// The upstream token is gone: no call, reauth.
	u.UpstreamToken = func(context.Context) (string, error) { return "", ErrReauth }
	if _, err := g.GetFlow(ctx, u, "WF-1"); !errors.Is(err, ErrReauth) {
		t.Fatalf("no upstream token: %v", err)
	}

	// Without the client certificate the gateway refuses the TLS handshake.
	cfg.CertFile, cfg.KeyFile = "", ""
	g2, _ := NewGateway(cfg)
	if _, err := g2.GetFlow(ctx, User{Subject: "1001"}, "WF-1"); err == nil {
		t.Fatal("call without client certificate succeeded")
	}
	// A server certificate from another CA is refused.
	cfg.CAFile = ""
	g3, _ := NewGateway(cfg)
	if _, err := g3.GetFlow(ctx, User{Subject: "1001"}, "WF-1"); err == nil {
		t.Fatal("unknown server CA accepted")
	}
}
