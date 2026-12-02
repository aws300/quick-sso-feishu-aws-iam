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
