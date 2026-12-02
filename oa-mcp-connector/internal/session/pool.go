package session

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"sort"
	"strings"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

// State is the OA session of one user.
type State struct {
	Subject string   `json:"sub"`
	Name    string   `json:"name,omitempty"`
	Cookies []Cookie `json:"cookies"`
	// Local and Session are localStorage and sessionStorage of the product
	// origin.
	Local     map[string]string `json:"localStorage,omitempty"`
	Session   map[string]string `json:"sessionStorage,omitempty"`
	UserAgent string            `json:"userAgent,omitempty"`
	Created   time.Time         `json:"created"`
	// Refreshed is the last time the cookies were confirmed against the OA,
	// by the keeper or by a browser operation.
	Refreshed time.Time `json:"refreshed"`
	// Failures counts refreshes in a row that could not reach the OA.
	Failures int `json:"failures,omitempty"`
}

// Fingerprint names a session that has no user ID: the same OA session gets
// the same subject. It is taken from the cookies, or from localStorage for
// an application that keeps its session there.
func Fingerprint(st *State) string {
	var parts []string
	for _, c := range st.Cookies {
		parts = append(parts, c.Name+"="+c.Value)
	}
	if len(parts) == 0 {
		for k, v := range st.Local {
			parts = append(parts, k+"="+v)
		}
	}
	sort.Strings(parts)
	h := sha256.Sum256([]byte(strings.Join(parts, "\n")))
	return "session-" + hex.EncodeToString(h[:8])
}

// Pool keeps the sessions of one product: sealed, one record per subject,
// with a lock that gives one user of the session at a time.
type Pool struct {
	kv     store.KV
	seal   *seal.Sealer
	aad    string
	maxAge time.Duration
	now    func() time.Time
}

// NewPool builds the pool of a product on its (prefixed) store.
func NewPool(kv store.KV, s *seal.Sealer, product string, maxAge time.Duration) *Pool {
	return &Pool{kv: kv, seal: s, aad: "session|" + product + "|", maxAge: maxAge, now: time.Now}
}

// ErrExpired: the session passed its maximum age.
var ErrExpired = errors.New("session expired")

// Save stores st until its maximum age (a negative maximum age: no limit).
func (p *Pool) Save(ctx context.Context, st *State) error {
	ttl := st.Created.Add(p.maxAge).Sub(p.now())
	if p.maxAge < 0 {
		ttl = 10 * 365 * 24 * time.Hour // the store wants an expiry; every save renews it
	}
	if ttl <= 0 {
		_ = p.Delete(ctx, st.Subject)
		return ErrExpired
	}
	b, err := json.Marshal(st)
	if err != nil {
		return err
	}
	return p.kv.Set(ctx, "sess#"+st.Subject, p.seal.Seal(b, []byte(p.aad+st.Subject)), ttl)
}

// Load returns the session of sub, or store.ErrNotFound.
func (p *Pool) Load(ctx context.Context, sub string) (*State, error) {
	b, err := p.kv.Get(ctx, "sess#"+sub)
	if err != nil {
		return nil, err
	}
	plain, err := p.seal.Open(b, []byte(p.aad+sub))
	if err != nil {
		return nil, err
	}
	var st State
	return &st, json.Unmarshal(plain, &st)
}

// Delete forgets the session of sub.
func (p *Pool) Delete(ctx context.Context, sub string) error { return p.kv.Delete(ctx, "sess#"+sub) }

// Subjects lists who has a session.
func (p *Pool) Subjects(ctx context.Context) ([]string, error) {
	keys, err := p.kv.Keys(ctx, "sess#")
	for i := range keys {
		keys[i] = strings.TrimPrefix(keys[i], "sess#")
	}
	return keys, err
}

// Lock takes the session of sub for one user at a time: a browser operation
// or one refresh. With wait it retries until ctx ends; without, it reports
// false at once when the session is in use (this is how a running Chrome
// pauses the keeper). hold must exceed the longest use; the lock is in the
// store, so it also holds across replicas.
func (p *Pool) Lock(ctx context.Context, sub string, wait bool, hold time.Duration) (unlock func(), ok bool) {
	key := "sesslock#" + sub
	for {
		got, err := p.kv.SetNX(ctx, key, []byte("1"), hold)
		if err == nil && got {
			return func() {
				c, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
				defer cancel()
				_ = p.kv.Delete(c, key)
			}, true
		}
		if !wait {
			return nil, false
		}
		select {
		case <-ctx.Done():
			return nil, false
		case <-time.After(100 * time.Millisecond):
		}
	}
}
