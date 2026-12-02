package session

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"sync/atomic"
	"testing"
	"time"

	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/seal"
	"github.com/aws300/quick-sso-feishu-aws-iam/oa-mcp-connector/internal/store"
)

type countRefresher struct{ n atomic.Int64 }

func (c *countRefresher) Refresh(context.Context, *State) (Check, error) {
	c.n.Add(1)
	return Check{}, fmt.Errorf("not reached the OA") // keeps the session, needs no rules
}

// Many sessions met at once (a restart) do not refresh together: each gets
// its own start within the interval and keeps that phase.
func TestKeeperSpreadsTheFirstRefresh(t *testing.T) {
	ctx := context.Background()
	kv := store.NewMemory()
	defer kv.Close()
	s, _ := seal.New([]byte("0123456789abcdef0123456789abcdef"))
	pool := NewPool(kv, s, "nx", -1)
	const users = 200
	for i := range users {
		if err := pool.Save(ctx, &State{Subject: fmt.Sprintf("u%03d", i), Created: time.Now()}); err != nil {
			t.Fatal(err)
		}
	}
	r := &countRefresher{}
	k := &Keeper{Product: "nx", Pool: pool, Refresher: r, Interval: time.Hour, Hold: time.Minute,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	start := time.Now()
	k.Tick(ctx)
	if n := r.n.Load(); n > 2 { // each start falls into this instant with probability ~0
		t.Fatalf("%d of %d sessions refreshed at once", n, users)
	}
	quarters := [4]int{}
	first := map[string]time.Time{}
	for sub, at := range k.due {
		d := at.Sub(start)
		if d < 0 || d > 2*time.Hour {
			t.Fatalf("%s due in %v", sub, d)
		}
		quarters[int(d%time.Hour/(15*time.Minute))]++
		first[sub] = at
	}
	for q, n := range quarters {
		if n < users/10 { // expected users/4 in each quarter of the interval
			t.Fatalf("starts are not spread: %v (quarter %d)", quarters, q)
		}
	}
	// The phase is kept, and a session that is gone is forgotten.
	_ = pool.Delete(ctx, "u000")
	k.Tick(ctx)
	if _, ok := k.due["u000"]; ok || len(k.due) != users-1 {
		t.Fatalf("schedule has %d entries", len(k.due))
	}
	for sub, at := range k.due {
		if !at.Equal(first[sub]) {
			t.Fatalf("%s moved from %v to %v", sub, first[sub], at)
		}
	}
	// Without jitter (tests of the refresh itself) every session is due at once.
	r2 := &countRefresher{}
	k2 := &Keeper{Product: "nx", Pool: pool, Refresher: r2, Interval: time.Hour, Hold: time.Minute, NoJitter: true,
		Log: slog.New(slog.NewTextHandler(io.Discard, nil))}
	// Sessions refreshed never (zero time) are not "fresh".
	k2.Tick(ctx)
	if n := r2.n.Load(); n != users-1 {
		t.Fatalf("%d refreshed without jitter", n)
	}
}
