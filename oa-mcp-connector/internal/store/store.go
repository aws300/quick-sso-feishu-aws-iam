// Package store is the persistence of the connector: a key-value store with
// expiry and the two atomic operations the OAuth flows need (take a value
// exactly once, set a key only if it is absent). Memory is for one replica
// and development; Redis is for production (several replicas share state).
//
// Keys are namespaced by the oauth package (txn#, code#, at#, rt#, grant#...);
// tokens and codes are stored under their SHA-256, never in clear.
package store

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"
)

// ErrNotFound is returned for a key that is absent or expired.
var ErrNotFound = errors.New("not found")

// KV is the storage contract.
type KV interface {
	// Set stores value under key for ttl (> 0).
	Set(ctx context.Context, key string, value []byte, ttl time.Duration) error
	// Get returns the value or ErrNotFound.
	Get(ctx context.Context, key string) ([]byte, error)
	// Take returns the value and deletes it atomically (single use).
	Take(ctx context.Context, key string) ([]byte, error)
	// SetNX stores value only if key is absent; reports whether it did.
	SetNX(ctx context.Context, key string, value []byte, ttl time.Duration) (bool, error)
	// Delete removes key (absent is not an error).
	Delete(ctx context.Context, key string) error
	// Keys lists the live keys that start with prefix (the session keeper
	// walks the cookie pool with it). Order is not defined.
	Keys(ctx context.Context, prefix string) ([]string, error)
	// Ping reports whether the store is usable (readiness).
	Ping(ctx context.Context) error
	Close() error
}

// Open returns Redis for a redis:// or rediss:// DSN, memory for "".
//
//nolint:ireturn // the implementation depends on the configuration
func Open(ctx context.Context, dsn string) (KV, error) {
	switch {
	case dsn == "":
		return NewMemory(), nil
	case strings.HasPrefix(dsn, "redis://"), strings.HasPrefix(dsn, "rediss://"):
		return NewRedis(ctx, dsn)
	default:
		return nil, fmt.Errorf("store.redis: unsupported DSN scheme in %q", redact(dsn))
	}
}

func redact(dsn string) string {
	if i := strings.Index(dsn, "@"); i > 0 {
		if j := strings.Index(dsn, "://"); j > 0 && j < i {
			return dsn[:j+3] + "***" + dsn[i:]
		}
	}
	return dsn
}

// WithPrefix returns a view of kv whose keys all carry prefix: each product
// gets its own namespace for transactions, tokens and sessions. Close on the
// view does nothing; close kv itself.
//
//nolint:ireturn // a view of the same contract
func WithPrefix(kv KV, prefix string) KV { return &prefixed{kv: kv, p: prefix} }

type prefixed struct {
	kv KV
	p  string
}

func (v *prefixed) Set(ctx context.Context, key string, value []byte, ttl time.Duration) error {
	return v.kv.Set(ctx, v.p+key, value, ttl)
}
func (v *prefixed) Get(ctx context.Context, key string) ([]byte, error) {
	return v.kv.Get(ctx, v.p+key)
}
func (v *prefixed) Take(ctx context.Context, key string) ([]byte, error) {
	return v.kv.Take(ctx, v.p+key)
}
func (v *prefixed) SetNX(ctx context.Context, key string, value []byte, ttl time.Duration) (bool, error) {
	return v.kv.SetNX(ctx, v.p+key, value, ttl)
}
func (v *prefixed) Delete(ctx context.Context, key string) error { return v.kv.Delete(ctx, v.p+key) }
func (v *prefixed) Keys(ctx context.Context, prefix string) ([]string, error) {
	keys, err := v.kv.Keys(ctx, v.p+prefix)
	for i := range keys {
		keys[i] = strings.TrimPrefix(keys[i], v.p)
	}
	return keys, err
}
func (v *prefixed) Ping(ctx context.Context) error { return v.kv.Ping(ctx) }
func (v *prefixed) Close() error                   { return nil }
