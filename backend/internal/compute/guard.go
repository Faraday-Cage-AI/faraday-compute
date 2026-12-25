package compute

import (
	"context"
	"errors"
	"fmt"
	"sync"
	"time"
)

// Guarded is implemented by providers whose paid resources need shutdown
// protection that works without this operator: a SageMaker stop schedule, a
// Kubernetes Job deadline enforced by the Job controller. Manager arms and
// verifies it before any paid create, checks it again while the resource runs,
// and removes it only after the resource it protects is confirmed gone.
type Guarded interface {
	// Guard returns the contract of the separate resource that protects paid,
	// or nil when paid needs no separate resource (it is free, it is itself a
	// guard, or the protection is part of the resource). It returns ErrGuard
	// when paid needs protection and the host has none configured. The contract
	// is derived from paid alone, so every retry sends the same bytes.
	Guard(paid Contract) (*Contract, error)
	// IsGuard reports whether a contract is a guard resource. Shutdown keeps a
	// guard until everything it protects is confirmed gone.
	IsGuard(c Contract) bool
	// Paid reports whether creating the contract can start billing.
	Paid(c Contract) bool
	// VerifyGuard proves the protection of paid is armed. guard and receipt are
	// the guard resource and its receipt, nil when paid has none. A nil
	// resource means a pre-dispatch check of the contract itself; otherwise the
	// live resources are read. It returns ErrGuardLost for protection that is
	// missing or changed, ErrOwnership for a resource with another identity,
	// and ErrGuard when the contract cannot be protected at all. now is the
	// database clock.
	VerifyGuard(ctx context.Context, paid Contract, guard *Contract, receipt *Receipt, live bool, now time.Time) error
}

// guardKey names the guard checks of one paid resource.
type guardKey struct{ run, kind, name string }

// guardChecks remembers when each paid resource's guard was last verified by
// this process. A restart starts empty, so a new process proves the guard again
// before trusting it.
type guardChecks struct {
	mu   sync.Mutex
	last map[guardKey]time.Time
}

func (g *guardChecks) fresh(k guardKey, interval time.Duration) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	t, ok := g.last[k]
	if ok && time.Since(t) >= interval {
		// Expired entries are dropped, not kept for a verification that may
		// never come (the run may be over).
		delete(g.last, k)
		return false
	}
	return ok
}

// forgetRun drops every entry of a run. A finished or cleaned-up run needs no
// more guard checks, and a long-lived operator must not keep one per run.
func (g *guardChecks) forgetRun(run string) {
	g.mu.Lock()
	defer g.mu.Unlock()
	for k := range g.last {
		if k.run == run {
			delete(g.last, k)
		}
	}
}

// guardFailure keeps a verdict about the guard or the resource as it is and
// turns anything else, a failed read, into "could not look". Not being able to
// read the provider says nothing about the guard: it must be retried, never
// treated as a final refusal that tears the run down.
func guardFailure(err error) error {
	if err == nil {
		return nil
	}
	for _, verdict := range []error{ErrGuard, ErrGuardLost, ErrDeadline, ErrStopped} {
		if errors.Is(err, verdict) {
			return err
		}
	}
	return readFailure(err)
}

func (g *guardChecks) mark(k guardKey) {
	g.mu.Lock()
	defer g.mu.Unlock()
	if g.last == nil {
		g.last = map[guardKey]time.Time{}
	}
	g.last[k] = time.Now()
}

func (g *guardChecks) forget(k guardKey) {
	g.mu.Lock()
	defer g.mu.Unlock()
	delete(g.last, k)
}

// arm creates the guard of a paid contract and verifies it. It is called before
// every paid create and is safe to repeat: the guard is journaled like any
// other resource, so a retry finds it instead of creating it again.
func (m *Manager) arm(ctx context.Context, g Guarded, paid Contract, now time.Time) error {
	guard, err := g.Guard(paid)
	if err != nil {
		return err
	}
	if guard == nil {
		return guardFailure(g.VerifyGuard(ctx, paid, nil, nil, false, now))
	}
	receipt, err := m.Provision(ctx, *guard)
	if err != nil {
		if errors.Is(err, ErrStopped) || Retryable(err) || ctx.Err() != nil {
			return err
		}
		return fmt.Errorf("%w: creating the guard: %w", ErrGuard, err)
	}
	if err := guardFailure(g.VerifyGuard(ctx, paid, guard, &receipt, true, now)); err != nil {
		if errors.Is(err, ErrGuardLost) {
			// Just created or found, and already wrong: never dispatch.
			return fmt.Errorf("%w: %w", ErrGuard, err)
		}
		return err
	}
	m.checks.mark(guardKey{paid.RunID, paid.Kind, paid.Name})
	return nil
}

// verifyRunning re-verifies the guard of a paid resource that is running. It
// reads the provider at most once per GuardInterval per process.
func (m *Manager) verifyRunning(ctx context.Context, op Op) error {
	g, ok := m.Providers[op.Contract.Target].(Guarded)
	if !ok || !g.Paid(op.Contract) {
		return nil
	}
	k := guardKey{op.Contract.RunID, op.Contract.Kind, op.Contract.Name}
	if m.checks.fresh(k, m.guardInterval()) {
		return nil
	}
	guard, err := g.Guard(op.Contract)
	if err != nil {
		return err
	}
	var gc *Contract
	var gr *Receipt
	if guard != nil {
		gop, err := m.Journal.Get(ctx, guard.RunID, guard.Kind, guard.Name)
		if err != nil {
			if errors.Is(err, ErrNoOperation) {
				m.checks.forget(k)
				return fmt.Errorf("%w: no guard was recorded", ErrGuardLost)
			}
			return err
		}
		if gop.Receipt == nil || gop.State == OpRemoved || gop.State == OpRemoving {
			m.checks.forget(k)
			return fmt.Errorf("%w: the guard is not armed", ErrGuardLost)
		}
		gc, gr = &gop.Contract, gop.Receipt
	}
	if err := guardFailure(g.VerifyGuard(ctx, op.Contract, gc, gr, true, op.Now)); err != nil {
		m.checks.forget(k)
		return err
	}
	m.checks.mark(k)
	return nil
}

func (m *Manager) guardInterval() time.Duration {
	if m.GuardInterval > 0 {
		return m.GuardInterval
	}
	return 30 * time.Second
}

// StagedInputs is implemented by a provider whose jobs read their inputs from
// storage the operator staged. It says where, so the orchestrator can prove the
// inputs were staged in that place before the job is created.
type StagedInputs interface {
	// StagedInputs reports the storage location (for example "s3://bucket")
	// the contract's resource reads its inputs from, and whether it reads any.
	StagedInputs(c Contract) (location string, ok bool)
}

// StagedInputs reports where a contract's resource reads its staged inputs,
// when it reads any.
func (m *Manager) StagedInputs(c Contract) (string, bool) {
	if si, ok := m.Providers[c.Target].(StagedInputs); ok {
		return si.StagedInputs(c)
	}
	return "", false
}
