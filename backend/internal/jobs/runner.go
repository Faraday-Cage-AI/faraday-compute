package jobs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// Outcome is what a handler produces. Commit runs in the transaction that
// finishes the job (see Store.Complete), so side effects that publish the
// result belong there, not in the handler body.
type Outcome struct {
	Result json.RawMessage
	Commit func(context.Context, database.Queries) error
}

// Handler does one job. Its context ends when the lease is lost, the job is
// canceled or the runner drains; it should then return promptly. An error
// retries the job while attempts remain, unless it is wrapped by Permanent.
type Handler func(ctx context.Context, c Claim) (Outcome, error)

type permanent struct{ error }

func (p permanent) Unwrap() error { return p.error }

// Permanent marks an error that retrying cannot fix.
func Permanent(err error) error {
	if err == nil {
		return nil
	}
	return permanent{err}
}

var (
	errLeaseLost = errors.New("job lease lost")
	errCanceled  = errors.New("job canceled")
	errDrain     = errors.New("worker draining")
)

// StopCause says why a handler's context ended, or nil when it did not.
func StopCause(ctx context.Context) error {
	if ctx.Err() == nil {
		return nil
	}
	return context.Cause(ctx)
}

// Runner claims jobs of the kinds it has handlers for and runs them. Run
// returns only after every claim it took has been finished, released or lost.
type Runner struct {
	Store    *Store
	Worker   string
	Handlers map[string]Handler
	// Lease is how long a claim lasts without a heartbeat. Heartbeats run at a
	// third of it. Default 30s.
	Lease time.Duration
	// Poll is the wait between claim attempts when there is no work. Default 1s.
	Poll time.Duration
	// Concurrency is the most jobs in flight at once. Default 1.
	Concurrency int
	// DrainTimeout is how long running jobs get to finish once Run's context is
	// done, before they are asked to stop and released. Default 30s.
	DrainTimeout time.Duration
	// StopTimeout is how long jobs then get to return after being asked to
	// stop. Default 15s.
	StopTimeout time.Duration
	// Backoff is the wait before a failed job is tried again. Default doubles
	// from one second, to at most five minutes.
	Backoff func(attempt int) time.Duration
	Log     *slog.Logger
}

func (r *Runner) defaults() {
	if r.Lease <= 0 {
		r.Lease = 30 * time.Second
	}
	if r.Poll <= 0 {
		r.Poll = time.Second
	}
	if r.Concurrency <= 0 {
		r.Concurrency = 1
	}
	if r.DrainTimeout <= 0 {
		r.DrainTimeout = 30 * time.Second
	}
	if r.StopTimeout <= 0 {
		r.StopTimeout = 15 * time.Second
	}
	if r.Backoff == nil {
		r.Backoff = func(attempt int) time.Duration {
			d := time.Second << min(max(attempt-1, 0), 9)
			return min(d, 5*time.Minute)
		}
	}
	if r.Log == nil {
		r.Log = slog.Default()
	}
}

// Run works until ctx is done. That starts the drain: no new jobs are claimed,
// running jobs get DrainTimeout to finish, and the rest are asked to stop and
// given back for another worker. A job that still ignores its context after
// that keeps its claim until the lease runs out, and Run reports it.
func (r *Runner) Run(ctx context.Context) error {
	r.defaults()
	kinds := make([]string, 0, len(r.Handlers))
	for k := range r.Handlers {
		kinds = append(kinds, k)
	}
	// Handlers outlive ctx so a drain can let them finish.
	work, stopWork := context.WithCancelCause(context.WithoutCancel(ctx))
	defer stopWork(nil)
	slots := make(chan struct{}, r.Concurrency)
	var running sync.WaitGroup
	for ctx.Err() == nil {
		wait := r.Poll
		select {
		case slots <- struct{}{}:
			// A claim that commits while the drain starts must not be lost, so
			// the call is not tied to ctx. A late claim is released below.
			cl, stopClaim := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
			claim, err := r.Store.Claim(cl, r.Worker, kinds, r.Lease)
			stopClaim()
			if claim != nil && ctx.Err() != nil {
				rel, stopRel := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
				if _, err := r.Store.Release(rel, *claim); err != nil {
					r.Log.Error("job release failed; its lease will expire", "job", claim.JobID, "error", err)
				}
				stopRel()
				claim = nil
			}
			switch {
			case err != nil:
				<-slots
				if ctx.Err() == nil {
					r.Log.Error("job claim failed", "worker", r.Worker, "error", err)
				}
			case claim == nil:
				<-slots
			default:
				wait = 0
				running.Add(1)
				go func() {
					defer running.Done()
					defer func() { <-slots }()
					r.work(work, *claim)
				}()
			}
		case <-ctx.Done():
		}
		if wait > 0 {
			select {
			case <-ctx.Done():
			case <-time.After(wait):
			}
		}
	}

	done := make(chan struct{})
	go func() { running.Wait(); close(done) }()
	select {
	case <-done:
		return nil
	case <-time.After(r.DrainTimeout):
	}
	stopWork(errDrain)
	select {
	case <-done:
		return nil
	case <-time.After(r.StopTimeout):
		return errors.New("jobs ignored the drain; their leases will expire")
	}
}

func (r *Runner) work(ctx context.Context, c Claim) {
	log := r.Log.With("job", c.JobID, "kind", c.Kind, "generation", c.Generation, "attempt", c.Attempt)
	ctx, stop := context.WithCancelCause(ctx)
	defer stop(nil)
	heartbeats := make(chan struct{})
	go func() {
		defer close(heartbeats)
		r.heartbeats(ctx, stop, c, log)
	}()

	out, err := r.call(ctx, c)
	stop(nil) // No-op when a cause is already set.
	cause := context.Cause(ctx)
	<-heartbeats

	// Finishing uses its own context: the work context is already canceled when
	// the cause is a drain, and the database writes must still go out. Even a
	// job this worker believes it lost is finished the same way: the claim check
	// in the database, not this worker's guess, decides whether the write counts.
	fin, cancel := context.WithTimeout(context.WithoutCancel(ctx), 15*time.Second)
	defer cancel()
	switch {
	case err == nil:
		switch err = r.Store.Complete(fin, c, out.Result, out.Commit); {
		case err == nil:
		case errors.Is(err, ErrStaleClaim):
			log.Warn("job result discarded; claim is stale")
		default:
			log.Error("job result not committed", "error", err)
			r.fail(fin, c, err, log)
		}
	case errors.Is(cause, errDrain):
		if _, err := r.Store.Release(fin, c); err != nil && !errors.Is(err, ErrStaleClaim) {
			log.Error("job release failed; its lease will expire", "error", err)
		}
	default:
		r.fail(fin, c, err, log)
	}
}

func (r *Runner) fail(ctx context.Context, c Claim, err error, log *slog.Logger) {
	var p permanent
	retry := !errors.As(err, &p)
	state, ferr := r.Store.Fail(ctx, c, err.Error(), retry, r.Backoff(c.Attempt))
	switch {
	case ferr == nil:
		log.Warn("job failed", "state", state, "error", err)
	case errors.Is(ferr, ErrStaleClaim):
		log.Warn("job failure discarded; claim is stale", "error", err)
	default:
		log.Error("job failure not recorded; its lease will expire", "error", ferr, "job_error", err)
	}
}

// call runs the handler and turns a panic into an error.
func (r *Runner) call(ctx context.Context, c Claim) (out Outcome, err error) {
	defer func() {
		if v := recover(); v != nil {
			err = fmt.Errorf("panic: %v", v)
		}
	}()
	return r.Handlers[c.Kind](ctx, c)
}

// heartbeats keeps the lease alive until ctx ends. It stops the handler when
// the job was taken away or canceled, or when no heartbeat has reached the
// database for a whole lease, since by then another worker may own the job.
func (r *Runner) heartbeats(ctx context.Context, stop context.CancelCauseFunc, c Claim, log *slog.Logger) {
	tick := time.NewTicker(r.Lease / 3)
	defer tick.Stop()
	renewed := time.Now()
	for {
		select {
		case <-ctx.Done():
			return
		case <-tick.C:
		}
		sent := time.Now()
		hb, cancel := context.WithTimeout(ctx, r.Lease/3)
		lease, err := r.Store.Heartbeat(hb, c, r.Lease)
		cancel()
		switch {
		case err == nil:
			renewed = sent
			if lease.CancelRequested {
				stop(errCanceled)
			}
		case errors.Is(err, ErrStaleClaim):
			stop(errLeaseLost)
			return
		case ctx.Err() != nil:
			return
		default:
			log.Warn("job heartbeat failed", "error", err)
			if time.Since(renewed) >= r.Lease {
				stop(errLeaseLost)
				return
			}
		}
	}
}
