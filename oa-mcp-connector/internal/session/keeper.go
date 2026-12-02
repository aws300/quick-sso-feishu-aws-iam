package session

import (
	"context"
	"errors"
	"log/slog"
	"math/rand/v2"
	"sync"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

// Keeper refreshes every session of a product on an interval, so that the OA
// does not time the sessions out, and writes the cookies the OA rotates back
// to the pool. A session that a browser operation holds is skipped: the
// operation syncs the cookies itself when its Chrome ends.
type Keeper struct {
	Product   string
	Pool      *Pool
	Rules     *Rules
	Refresher Refresher
	Interval  time.Duration
	// Hold is how long a refresh may keep the session locked.
	Hold time.Duration
	// Parallel caps the refreshes running at once. Default 4.
	Parallel int
	// SignedOut is called after a session was found signed out and removed
	// (revoke the user's tokens).
	SignedOut func(ctx context.Context, sub string)
	Log       *slog.Logger
	// NoJitter starts every session at once (tests).
	NoJitter bool

	mu  sync.Mutex
	due map[string]time.Time // next refresh of each session
}

// Run keeps the sessions refreshed until ctx ends. It looks at the pool
// several times per interval and refreshes the sessions that are due.
func (k *Keeper) Run(ctx context.Context) {
	step := k.Interval / 12
	if step > 5*time.Second {
		step = 5 * time.Second
	}
	if step < 200*time.Millisecond {
		step = 200 * time.Millisecond
	}
	t := time.NewTicker(step)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			k.Tick(ctx)
		}
	}
}

// Tick refreshes the sessions that are due. A session met for the first time
// (a new sign-in, or all of them after a restart) is given a random start
// within the interval and keeps that phase afterwards, so the refreshes of
// many users are spread over the interval instead of starting together; with
// the browser refresher each one is a Chrome process.
func (k *Keeper) Tick(ctx context.Context) {
	subs, err := k.Pool.Subjects(ctx)
	if err != nil {
		k.Log.Error("keeper: cannot list sessions", "product", k.Product, "err", err.Error())
		return
	}
	now := time.Now()
	k.mu.Lock()
	if k.due == nil {
		k.due = map[string]time.Time{}
	}
	live := make(map[string]bool, len(subs))
	var ready []string
	for _, sub := range subs {
		live[sub] = true
		at, known := k.due[sub]
		if !known {
			at = now
			if !k.NoJitter && k.Interval > 0 {
				at = now.Add(time.Duration(rand.Int64N(int64(k.Interval))))
			}
			k.due[sub] = at
		}
		if !at.After(now) {
			ready = append(ready, sub)
			k.due[sub] = at.Add(k.Interval)
			if k.due[sub].Before(now) { // fell behind (the process was busy or asleep)
				k.due[sub] = now.Add(k.Interval)
			}
		}
	}
	for sub := range k.due {
		if !live[sub] {
			delete(k.due, sub)
		}
	}
	k.mu.Unlock()

	n := k.Parallel
	if n <= 0 {
		n = 4
	}
	sem := make(chan struct{}, n)
	var wg sync.WaitGroup
	for _, sub := range ready {
		sem <- struct{}{}
		wg.Add(1)
		go func() {
			defer func() { <-sem; wg.Done() }()
			k.refresh(ctx, sub)
		}()
	}
	wg.Wait()
}

func (k *Keeper) refresh(ctx context.Context, sub string) {
	unlock, ok := k.Pool.Lock(ctx, sub, false, k.Hold)
	if !ok {
		k.Log.Debug("keeper: session in use, skipped", "product", k.Product, "sub", sub)
		return
	}
	defer unlock()
	st, err := k.Pool.Load(ctx, sub)
	if err != nil {
		return // removed meanwhile
	}
	// Fresh enough: another replica or a browser operation just confirmed it.
	if time.Since(st.Refreshed) < k.Interval/2 {
		k.Log.Debug("keeper: session is fresh, skipped", "product", k.Product, "sub", sub)
		return
	}
	rctx, cancel := context.WithTimeout(ctx, k.Hold-5*time.Second)
	defer cancel()
	chk, err := k.Refresher.Refresh(rctx, st)
	var in bool
	if err == nil {
		in, err = k.Rules.SignedIn(chk)
	}
	switch {
	case err != nil:
		st.Failures++
		k.Log.Warn("keeper: refresh failed", "event", "session_refresh_failed", "product", k.Product, "sub", sub,
			"failures", st.Failures, "err", err.Error())
	case !in:
		_ = k.Pool.Delete(ctx, sub)
		k.Log.Warn("keeper: session signed out at the OA", "event", "session_signed_out", "product", k.Product,
			"sub", sub, "url", chk.URL, "status", chk.Status)
		if k.SignedOut != nil {
			k.SignedOut(ctx, sub)
		}
		return
	default:
		st.Failures, st.Refreshed = 0, time.Now()
		k.Log.Debug("keeper: refreshed", "event", "session_refreshed", "product", k.Product, "sub", sub,
			"cookies", len(st.Cookies))
	}
	if err := k.Pool.Save(ctx, st); errors.Is(err, ErrExpired) {
		k.Log.Info("keeper: session reached its maximum age", "event", "session_expired", "product", k.Product, "sub", sub)
		if k.SignedOut != nil {
			k.SignedOut(ctx, sub)
		}
	} else if err != nil && !errors.Is(err, store.ErrNotFound) {
		k.Log.Error("keeper: cannot save session", "product", k.Product, "sub", sub, "err", err.Error())
	}
}
