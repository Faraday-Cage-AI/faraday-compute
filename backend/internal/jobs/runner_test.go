package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

func newRunner(s *Store, worker string, handlers map[string]Handler) *Runner {
	return &Runner{
		Store: s, Worker: worker, Handlers: handlers,
		Lease: 300 * time.Millisecond, Poll: 20 * time.Millisecond,
		DrainTimeout: 2 * time.Second, StopTimeout: 2 * time.Second,
		Backoff: func(int) time.Duration { return 0 },
		Log:     slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
}

// start runs the runner and returns a function that drains it and reports what
// Run returned.
func start(t *testing.T, r *Runner) (drain func() error) {
	t.Helper()
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan error, 1)
	go func() { done <- r.Run(ctx) }()
	var once atomic.Bool
	var err error
	drain = func() error {
		if once.CompareAndSwap(false, true) {
			cancel()
			select {
			case err = <-done:
			case <-time.After(10 * time.Second):
				t.Error("runner did not return")
			}
		}
		return err
	}
	t.Cleanup(func() { drain() })
	return drain
}

func waitFor(t *testing.T, s *Store, id string, ok func(Job) bool) Job {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for {
		j, err := s.Get(t.Context(), id)
		must(t, err)
		if ok(j) {
			return j
		}
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting; job is %+v", j)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func state(want State) func(Job) bool { return func(j Job) bool { return j.State == want } }

func TestRunnerCompletesAndRetries(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	var calls atomic.Int32
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		if calls.Add(1) == 1 {
			return Outcome{}, errors.New("temporary")
		}
		return Outcome{Result: json.RawMessage(`{"ok":true}`), Commit: publish(c)}, nil
	}})
	start(t, r)
	job := enqueue(t, s, "train", 3)
	got := waitFor(t, s, job.ID, state(Succeeded))
	if got.Attempts != 2 || got.Generation != 2 || string(got.Result) != `{"ok": true}` {
		t.Fatalf("%+v", got)
	}
	if rows := published(t, db, job.ID); len(rows) != 1 || rows[0] != "w/2" {
		t.Fatal(rows)
	}
}

func TestRunnerPermanentErrorsAndPanicsDoNotRetryForever(t *testing.T) {
	s, _, _ := newStore(t)
	r := newRunner(s, "w", map[string]Handler{
		"bad": func(context.Context, Claim) (Outcome, error) {
			return Outcome{}, Permanent(errors.New("invalid input"))
		},
		"panic": func(context.Context, Claim) (Outcome, error) { panic("oops") },
	})
	start(t, r)
	bad := enqueue(t, s, "bad", 5)
	boom := enqueue(t, s, "panic", 2)
	got := waitFor(t, s, bad.ID, state(Failed))
	if got.Attempts != 1 || *got.LastError != "invalid input" {
		t.Fatalf("%+v", got)
	}
	got = waitFor(t, s, boom.ID, state(Failed))
	if got.Attempts != 2 || *got.LastError != "panic: oops" {
		t.Fatalf("%+v", got)
	}
}

// Worker A hangs and loses its job to worker B. When A finally returns a
// result, it must be discarded, and A's handler must have been told to stop.
func TestRunnerRecoversFromDeadWorkerAndDiscardsStaleResult(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	started := make(chan Claim, 1)
	release := make(chan struct{})
	stopped := make(chan error, 1)
	a := newRunner(s, "worker-a", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		started <- c
		<-ctx.Done() // Hung until it learns it lost the job.
		stopped <- StopCause(ctx)
		<-release
		return Outcome{Result: json.RawMessage(`{"by":"a"}`), Commit: publish(c)}, nil
	}})
	drainA := start(t, a)
	job := enqueue(t, s, "train", 3)
	first := <-started

	// Take the job away the way a crashed worker would lose it: its lease ran
	// out and the job was recovered. Both happen in one transaction so that
	// worker A's heartbeat cannot slip in between and renew the lease.
	must(t, db.Write(t.Context(), "home", func(q database.Queries) error {
		if _, err := q.Exec(t.Context(), `UPDATE jobs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE id = $1`, job.ID); err != nil {
			return err
		}
		_, err := recoverExpired(t.Context(), q)
		return err
	}))
	b := newRunner(s, "worker-b", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		return Outcome{Result: json.RawMessage(`{"by":"b"}`), Commit: publish(c)}, nil
	}})
	start(t, b)
	got := waitFor(t, s, job.ID, state(Succeeded))
	if first.Generation != 1 || got.Generation != 2 || string(got.Result) != `{"by": "b"}` {
		t.Fatalf("first %+v, job %+v", first, got)
	}
	select {
	case cause := <-stopped:
		if !errors.Is(cause, errLeaseLost) {
			t.Fatalf("handler stopped for %v", cause)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("worker A was never told it lost the job")
	}
	close(release)
	if err := drainA(); err != nil {
		t.Fatal(err)
	}
	if rows := published(t, db, job.ID); len(rows) != 1 || rows[0] != "worker-b/2" {
		t.Fatalf("published %v", rows)
	}
	if got, _ := s.Get(t.Context(), job.ID); string(got.Result) != `{"by": "b"}` {
		t.Fatalf("%+v", got)
	}
}

func TestRunnerKeepsLongJobsAlive(t *testing.T) {
	s, _, _ := newStore(t)
	running := make(chan struct{})
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		close(running)
		time.Sleep(1200 * time.Millisecond) // Four leases.
		return Outcome{}, ctx.Err()
	}})
	start(t, r)
	job := enqueue(t, s, "train", 3)
	<-running
	// A second worker polling the whole time must never take the job.
	other := newRunner(s, "other", map[string]Handler{"train": func(context.Context, Claim) (Outcome, error) {
		t.Error("claimed a job with a live lease")
		return Outcome{}, nil
	}})
	start(t, other)
	got := waitFor(t, s, job.ID, state(Succeeded))
	if got.Generation != 1 {
		t.Fatalf("%+v", got)
	}
}

func TestRunnerCancelStopsRunningJob(t *testing.T) {
	s, _, _ := newStore(t)
	running := make(chan struct{})
	var cause atomic.Value
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		close(running)
		<-ctx.Done()
		cause.Store(StopCause(ctx))
		return Outcome{}, ctx.Err()
	}})
	start(t, r)
	job := enqueue(t, s, "train", 3)
	<-running
	_, err := s.Cancel(t.Context(), job.ID)
	must(t, err)
	got := waitFor(t, s, job.ID, state(Canceled))
	if got.Attempts != 1 || got.ClaimedBy != nil {
		t.Fatalf("%+v", got)
	}
	if c, _ := cause.Load().(error); !errors.Is(c, errCanceled) {
		t.Fatalf("handler stopped for %v", c)
	}
}

func TestRunnerDrainLetsQuickJobsFinish(t *testing.T) {
	s, _, _ := newStore(t)
	running := make(chan struct{})
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		close(running)
		time.Sleep(300 * time.Millisecond)
		return Outcome{Result: json.RawMessage(`{"finished":true}`)}, nil
	}})
	drain := start(t, r)
	job := enqueue(t, s, "train", 3)
	<-running
	if err := drain(); err != nil {
		t.Fatal(err)
	}
	if got, _ := s.Get(t.Context(), job.ID); got.State != Succeeded {
		t.Fatalf("%+v", got)
	}
}

func TestRunnerDrainReleasesSlowJobsAndStopsClaiming(t *testing.T) {
	s, _, _ := newStore(t)
	running := make(chan struct{})
	var cause atomic.Value
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		close(running)
		<-ctx.Done()
		cause.Store(StopCause(ctx))
		return Outcome{}, ctx.Err()
	}})
	r.DrainTimeout = 100 * time.Millisecond
	drain := start(t, r)
	job := enqueue(t, s, "train", 1)
	<-running
	if err := drain(); err != nil {
		t.Fatal(err)
	}
	if c, _ := cause.Load().(error); !errors.Is(c, errDrain) {
		t.Fatalf("handler stopped for %v", c)
	}
	// Given back untouched: the attempt is not spent, even with one attempt, and
	// another worker takes it straight away.
	got, _ := s.Get(t.Context(), job.ID)
	if got.State != Queued || got.Attempts != 0 || got.ClaimedBy != nil {
		t.Fatalf("%+v", got)
	}
	late := enqueue(t, s, "train", 1)
	time.Sleep(100 * time.Millisecond)
	if got, _ := s.Get(t.Context(), late.ID); got.State != Queued || got.Generation != 0 {
		t.Fatalf("a drained runner claimed work: %+v", got)
	}
	c := claim(t, s, "next", "train")
	if c.JobID != job.ID || c.Generation != 2 || c.Attempt != 1 {
		t.Fatalf("%+v", c)
	}
}

func TestRunnerReportsJobsThatIgnoreTheDrain(t *testing.T) {
	s, db, _ := newStore(t)
	effects(t, db)
	running := make(chan struct{})
	hold := make(chan struct{})
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		close(running)
		<-hold // Deaf to its context.
		return Outcome{Commit: publish(c)}, nil
	}})
	r.DrainTimeout, r.StopTimeout = 50*time.Millisecond, 50*time.Millisecond
	drain := start(t, r)
	job := enqueue(t, s, "train", 3)
	<-running
	if err := drain(); err == nil {
		t.Fatal("Run claimed a clean drain")
	}
	// The job keeps its claim until the lease runs out, then moves on.
	expire(t, db, job.ID)
	next := claim(t, s, "next", "train")
	close(hold)
	time.Sleep(100 * time.Millisecond)
	if rows := published(t, db, job.ID); len(rows) != 0 {
		t.Fatalf("the deaf worker published %v after losing the job", rows)
	}
	must(t, s.Complete(t.Context(), next, nil, publish(next)))
}

func TestRunnerHonoursConcurrency(t *testing.T) {
	s, _, _ := newStore(t)
	var active, peak atomic.Int32
	r := newRunner(s, "w", map[string]Handler{"train": func(ctx context.Context, c Claim) (Outcome, error) {
		n := active.Add(1)
		for {
			p := peak.Load()
			if n <= p || peak.CompareAndSwap(p, n) {
				break
			}
		}
		time.Sleep(100 * time.Millisecond)
		active.Add(-1)
		return Outcome{}, nil
	}})
	r.Concurrency = 3
	start(t, r)
	var last Job
	for range 9 {
		last = enqueue(t, s, "train", 1)
	}
	for _, id := range []string{last.ID} {
		waitFor(t, s, id, state(Succeeded))
	}
	time.Sleep(200 * time.Millisecond)
	if p := peak.Load(); p != 3 {
		t.Fatalf("peak concurrency %d, want 3", p)
	}
}
