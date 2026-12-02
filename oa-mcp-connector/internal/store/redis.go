package store

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/redis/go-redis/v9"
)

// Redis is a KV on Redis (6.2+ for GETDEL). Several replicas of the
// connector can share it.
type Redis struct {
	c *redis.Client
}

var _ KV = (*Redis)(nil)

// NewRedis connects and pings; an unreachable Redis fails the start.
func NewRedis(ctx context.Context, dsn string) (*Redis, error) {
	opt, err := redis.ParseURL(dsn)
	if err != nil {
		return nil, fmt.Errorf("store.redis: %w", err)
	}
	r := &Redis{c: redis.NewClient(opt)}
	if err := r.Ping(ctx); err != nil {
		_ = r.c.Close()
		return nil, err
	}
	return r, nil
}

func miss(err error) error {
	if errors.Is(err, redis.Nil) {
		return ErrNotFound
	}
	return err
}

// Set implements KV.
func (r *Redis) Set(ctx context.Context, key string, value []byte, ttl time.Duration) error {
	return r.c.Set(ctx, key, value, ttl).Err()
}

// Get implements KV.
func (r *Redis) Get(ctx context.Context, key string) ([]byte, error) {
	v, err := r.c.Get(ctx, key).Bytes()
	return v, miss(err)
}

// Take implements KV.
func (r *Redis) Take(ctx context.Context, key string) ([]byte, error) {
	v, err := r.c.GetDel(ctx, key).Bytes()
	return v, miss(err)
}

// SetNX implements KV.
func (r *Redis) SetNX(ctx context.Context, key string, value []byte, ttl time.Duration) (bool, error) {
	err := r.c.SetArgs(ctx, key, value, redis.SetArgs{Mode: "NX", TTL: ttl}).Err()
	if errors.Is(err, redis.Nil) {
		return false, nil
	}
	return err == nil, err
}

// Delete implements KV.
func (r *Redis) Delete(ctx context.Context, key string) error {
	return r.c.Del(ctx, key).Err()
}

// Keys implements KV with SCAN (does not block Redis the way KEYS does).
func (r *Redis) Keys(ctx context.Context, prefix string) ([]string, error) {
	var out []string
	it := r.c.Scan(ctx, 0, globEscape.Replace(prefix)+"*", 500).Iterator()
	for it.Next(ctx) {
		out = append(out, it.Val())
	}
	return out, it.Err()
}

var globEscape = strings.NewReplacer(`\`, `\\`, `*`, `\*`, `?`, `\?`, `[`, `\[`, `]`, `\]`)

// Ping implements KV.
func (r *Redis) Ping(ctx context.Context) error {
	if err := r.c.Ping(ctx).Err(); err != nil {
		return fmt.Errorf("store.redis: %w", err)
	}
	return nil
}

// Close implements KV.
func (r *Redis) Close() error { return r.c.Close() }
