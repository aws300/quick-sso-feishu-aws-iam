package store

import (
	"context"
	"strings"
	"sync"
	"time"
)

// Memory is a KV in process memory. Expired entries are dropped on access
// and by a sweep every minute.
type Memory struct {
	mu   sync.Mutex
	m    map[string]entry
	now  func() time.Time
	stop chan struct{}
}

type entry struct {
	v   []byte
	exp time.Time
}

var _ KV = (*Memory)(nil)

// NewMemory returns an empty store with a background sweep.
func NewMemory() *Memory {
	m := &Memory{m: map[string]entry{}, now: time.Now, stop: make(chan struct{})}
	go m.sweep()
	return m
}

func (m *Memory) sweep() {
	t := time.NewTicker(time.Minute)
	defer t.Stop()
	for {
		select {
		case <-m.stop:
			return
		case <-t.C:
			m.mu.Lock()
			now := m.now()
			for k, e := range m.m {
				if !now.Before(e.exp) {
					delete(m.m, k)
				}
			}
			m.mu.Unlock()
		}
	}
}

// live returns the entry if present and not expired; caller holds mu.
func (m *Memory) live(key string) (entry, bool) {
	e, ok := m.m[key]
	if !ok {
		return entry{}, false
	}
	if !m.now().Before(e.exp) {
		delete(m.m, key)
		return entry{}, false
	}
	return e, true
}

// Set implements KV.
func (m *Memory) Set(_ context.Context, key string, value []byte, ttl time.Duration) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.m[key] = entry{v: append([]byte(nil), value...), exp: m.now().Add(ttl)}
	return nil
}

// Get implements KV.
func (m *Memory) Get(_ context.Context, key string) ([]byte, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	e, ok := m.live(key)
	if !ok {
		return nil, ErrNotFound
	}
	return append([]byte(nil), e.v...), nil
}

// Take implements KV.
func (m *Memory) Take(_ context.Context, key string) ([]byte, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	e, ok := m.live(key)
	if !ok {
		return nil, ErrNotFound
	}
	delete(m.m, key)
	return e.v, nil
}

// SetNX implements KV.
func (m *Memory) SetNX(_ context.Context, key string, value []byte, ttl time.Duration) (bool, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if _, ok := m.live(key); ok {
		return false, nil
	}
	m.m[key] = entry{v: append([]byte(nil), value...), exp: m.now().Add(ttl)}
	return true, nil
}

// Delete implements KV.
func (m *Memory) Delete(_ context.Context, key string) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	delete(m.m, key)
	return nil
}

// Keys implements KV.
func (m *Memory) Keys(_ context.Context, prefix string) ([]string, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	now := m.now()
	var out []string
	for k, e := range m.m {
		if strings.HasPrefix(k, prefix) && now.Before(e.exp) {
			out = append(out, k)
		}
	}
	return out, nil
}

// Ping implements KV.
func (m *Memory) Ping(context.Context) error { return nil }

// Close implements KV.
func (m *Memory) Close() error {
	select {
	case <-m.stop:
	default:
		close(m.stop)
	}
	return nil
}
