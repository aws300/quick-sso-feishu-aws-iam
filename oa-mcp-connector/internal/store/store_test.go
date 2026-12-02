package store

import (
	"context"
	"errors"
	"sort"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/alicebob/miniredis/v2"
)

// The same contract for both stores; Redis runs against miniredis.
func backends(t *testing.T) map[string]KV {
	mr := miniredis.RunT(t)
	r, err := Open(context.Background(), "redis://"+mr.Addr()+"/0")
	if err != nil {
		t.Fatal(err)
	}
	m, _ := Open(context.Background(), "")
	t.Cleanup(func() { _ = r.Close(); _ = m.Close() })
	return map[string]KV{"memory": m, "redis": r}
}

func TestContract(t *testing.T) {
	ctx := context.Background()
	for name, kv := range backends(t) {
		t.Run(name, func(t *testing.T) {
			if _, err := kv.Get(ctx, "nope"); !errors.Is(err, ErrNotFound) {
				t.Fatalf("missing key: %v", err)
			}
			if err := kv.Set(ctx, "a", []byte("1"), time.Minute); err != nil {
				t.Fatal(err)
			}
			if v, err := kv.Get(ctx, "a"); err != nil || string(v) != "1" {
				t.Fatalf("get: %q %v", v, err)
			}
			if v, err := kv.Take(ctx, "a"); err != nil || string(v) != "1" {
				t.Fatalf("take: %q %v", v, err)
			}
			if _, err := kv.Take(ctx, "a"); !errors.Is(err, ErrNotFound) {
				t.Fatalf("take twice: %v", err)
			}
			if ok, _ := kv.SetNX(ctx, "n", []byte("x"), time.Minute); !ok {
				t.Fatal("setnx first")
			}
			if ok, _ := kv.SetNX(ctx, "n", []byte("y"), time.Minute); ok {
				t.Fatal("setnx second")
			}
			_ = kv.Delete(ctx, "n")
			if ok, _ := kv.SetNX(ctx, "n", []byte("z"), time.Minute); !ok {
				t.Fatal("setnx after delete")
			}
			if err := kv.Ping(ctx); err != nil {
				t.Fatal(err)
			}
		})
	}
}

// Only one of many concurrent Takes gets the value (single-use codes).
func TestTakeIsAtomic(t *testing.T) {
	ctx := context.Background()
	for name, kv := range backends(t) {
		t.Run(name, func(t *testing.T) {
			_ = kv.Set(ctx, "code", []byte("c"), time.Minute)
			var got atomic.Int32
			var wg sync.WaitGroup
			for range 32 {
				wg.Add(1)
				go func() {
					defer wg.Done()
					if _, err := kv.Take(ctx, "code"); err == nil {
						got.Add(1)
					}
				}()
			}
			wg.Wait()
			if got.Load() != 1 {
				t.Fatalf("%d takers", got.Load())
			}
		})
	}
}

func TestMemoryExpiry(t *testing.T) {
	m := NewMemory()
	defer m.Close()
	ctx := context.Background()
	_ = m.Set(ctx, "k", []byte("v"), 20*time.Millisecond)
	time.Sleep(40 * time.Millisecond)
	if _, err := m.Get(ctx, "k"); !errors.Is(err, ErrNotFound) {
		t.Fatalf("expired key: %v", err)
	}
	if ok, _ := m.SetNX(ctx, "k", []byte("v"), time.Minute); !ok {
		t.Fatal("setnx over an expired key")
	}
}

func TestRedactAndBadDSN(t *testing.T) {
	if r := redact("redis://:s3cret@redis.intra:6379/0"); r == "" || contains(r, "s3cret") {
		t.Fatalf("redact: %q", r)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if _, err := Open(ctx, "redis://127.0.0.1:1/0"); err == nil {
		t.Fatal("unreachable redis accepted")
	} else if contains(err.Error(), "s3cret") {
		t.Fatal("secret in error")
	}
}

func contains(s, sub string) bool {
	for i := 0; i+len(sub) <= len(s); i++ {
		if s[i:i+len(sub)] == sub {
			return true
		}
	}
	return false
}

func TestKeysAndPrefix(t *testing.T) {
	ctx := context.Background()
	mr := miniredis.RunT(t)
	rd, err := NewRedis(ctx, "redis://"+mr.Addr())
	if err != nil {
		t.Fatal(err)
	}
	for name, kv := range map[string]KV{"memory": NewMemory(), "redis": rd} {
		t.Run(name, func(t *testing.T) {
			defer kv.Close()
			a, b := WithPrefix(kv, "p|a|"), WithPrefix(kv, "p|b|")
			_ = a.Set(ctx, "sess#u1", []byte("1"), time.Minute)
			_ = a.Set(ctx, "sess#u*2", []byte("2"), time.Minute)
			_ = a.Set(ctx, "at#x", []byte("3"), time.Minute)
			_ = b.Set(ctx, "sess#u9", []byte("4"), time.Minute)
			keys, err := a.Keys(ctx, "sess#")
			sort.Strings(keys)
			if err != nil || len(keys) != 2 || keys[0] != "sess#u*2" || keys[1] != "sess#u1" {
				t.Fatalf("%v %v", keys, err)
			}
			if keys, _ := a.Keys(ctx, "sess#u*"); len(keys) != 1 { // the prefix is literal, not a pattern
				t.Fatalf("glob in prefix: %v", keys)
			}
			if _, err := b.Get(ctx, "sess#u1"); !errors.Is(err, ErrNotFound) {
				t.Fatal("namespaces overlap")
			}
			if v, err := a.Take(ctx, "at#x"); err != nil || string(v) != "3" {
				t.Fatal(err)
			}
			if ok, _ := b.SetNX(ctx, "sess#u9", []byte("x"), time.Minute); ok {
				t.Fatal("SetNX overwrote")
			}
			_ = b.Delete(ctx, "sess#u9")
			if keys, _ := b.Keys(ctx, ""); len(keys) != 0 {
				t.Fatalf("%v", keys)
			}
		})
	}
}
