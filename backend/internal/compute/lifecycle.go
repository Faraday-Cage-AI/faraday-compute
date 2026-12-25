package compute

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sort"
	"time"
)

// Provider is one compute target's side of the lifecycle. Implementations only
// talk to the provider; whether to create, wait or give up is Manager's call.
type Provider interface {
	Target() Target
	// Verify reads the customer's account and storage. It never allocates.
	Verify(ctx context.Context) []Check
	// Find returns the receipt of the resource a contract names, nil if there
	// is none. A resource that carries another run's or contract's identity is
	// ErrOwnership. One that is owned but no longer matches the contract is
	// ErrDrift, returned together with its receipt so shutdown can remove it.
	Find(ctx context.Context, c Contract) (*Receipt, error)
	// Create submits the contract once. It returns ErrRejected when the provider
	// definitively refused before accepting work, ErrInvalid (or ErrPolicy,
	// ErrDisabled) when retrying cannot help, and any other error when the
	// outcome is unknown. Manager reads the named resource after any error but
	// the first two, so Create must not retry on its own.
	Create(ctx context.Context, c Contract) error
	// Observe reports where a resource is. The receipt's UID must match.
	Observe(ctx context.Context, c Contract, r Receipt) (State, error)
	// Remove asks the provider to delete a resource and reports whether it is
	// confirmed gone. False means call again later; only a later Remove (or
	// Find) that sees nothing confirms deletion.
	Remove(ctx context.Context, c Contract, r Receipt) (bool, error)
}

// Manager provisions and shuts down a run's provider resources through the
// journal. Several Managers (several operators, a retried job) may work on the
// same run: every transition is a conditional update, and creation is decided
// by the journal and the provider, never by in-process state.
type Manager struct {
	Journal   *Journal
	Providers map[Target]Provider
	// CleanupGrace is how long past a contract's deadline a dispatched resource
	// that cannot be found is still treated as possibly running.
	CleanupGrace time.Duration
	// Backoff is the wait before a rejected create is tried again. Default
	// doubles from five seconds to at most five minutes.
	Backoff func(attempt int) time.Duration
	// GuardInterval is how often a running resource's shutdown protection is read
	// again. Default 30 seconds. A new process always reads it first.
	GuardInterval time.Duration
	Log           *slog.Logger

	checks guardChecks
}

func (m *Manager) backoff(attempt int) time.Duration {
	if m.Backoff != nil {
		return m.Backoff(attempt)
	}
	d := 5 * time.Second
	for i := 1; i < attempt && d < 5*time.Minute; i++ {
		d *= 2
	}
	return min(d, 5*time.Minute)
}

func (m *Manager) log() *slog.Logger {
	if m.Log != nil {
		return m.Log
	}
	return slog.Default()
}

// readFailure says a failed lookup is a reason to wait unless it is a verdict
// about the resource or the request. A read that failed tells nothing about
// whether anything exists, so it never tears a run down.
func readFailure(err error) error {
	for _, verdict := range []error{ErrOwnership, ErrDrift, ErrInvalid, ErrPolicy, ErrDisabled, ErrOutcomeUnknown, ErrUnreachable} {
		if errors.Is(err, verdict) {
			return err
		}
	}
	return fmt.Errorf("%w: reading the provider: %v", ErrUnreachable, err)
}

func (m *Manager) provider(t Target) (Provider, error) {
	p, ok := m.Providers[t]
	if !ok || p == nil {
		return nil, fmt.Errorf("%w: %s", ErrNoTarget, t)
	}
	return p, nil
}

// Provision makes sure the resource a contract names exists, creating it at
// most once. It is safe to call again after any failure, from any process.
//
// ErrOutcomeUnknown and ErrRejected mean "not yet": call again later. Any other
// error is final for this contract.
func (m *Manager) Provision(ctx context.Context, c Contract) (Receipt, error) {
	p, err := m.provider(c.Target)
	if err != nil {
		return Receipt{}, err
	}
	op, err := m.Journal.Begin(ctx, c)
	if err != nil {
		return Receipt{}, err
	}
	switch op.State {
	case OpRemoving, OpRemoved:
		return Receipt{}, ErrStopped
	case OpRejected:
		if op.RetryAt == nil {
			return Receipt{}, fmt.Errorf("%w: %s", ErrInvalid, op.LastError)
		}
	}

	// Paid resources are never created, or accepted as created, without
	// verified shutdown protection that does not depend on this operator.
	if g, ok := p.(Guarded); ok && g.Paid(c) && op.State != OpObserved {
		if err := m.arm(ctx, g, c, op.Now); err != nil {
			return Receipt{}, err
		}
	}

	found, err := p.Find(ctx, c)
	if err != nil {
		return Receipt{}, readFailure(err)
	}
	if op.State == OpObserved {
		// A recorded resource is checked, never recreated.
		switch {
		case found == nil:
			return Receipt{}, ErrMissing
		case op.Receipt == nil || found.UID != op.Receipt.UID:
			return Receipt{}, ErrOwnership
		}
		return *found, nil
	}
	if found != nil {
		return m.observed(ctx, p, c, *found)
	}

	if op.Dispatched {
		// A create may have been accepted although nothing can be seen yet.
		// Never answer that with another create.
		if !op.Now.Before(c.Deadline.Add(m.CleanupGrace)) {
			return Receipt{}, fmt.Errorf("%w: a recorded create was never confirmed", ErrDeadline)
		}
		return Receipt{}, fmt.Errorf("%w: a create is recorded but the resource is not visible yet", ErrOutcomeUnknown)
	}
	if op.State == OpRejected && op.RetryAt != nil && op.Now.Before(*op.RetryAt) {
		return Receipt{}, fmt.Errorf("%w: waiting to try again: %s", ErrRejected, op.LastError)
	}
	if !op.Now.Before(c.Deadline) {
		return Receipt{}, ErrDeadline
	}

	// The intent is committed before the provider hears of it.
	if err := m.Journal.Dispatching(ctx, c); err != nil {
		return Receipt{}, err
	}
	createErr := p.Create(ctx, c)
	switch {
	case errors.Is(createErr, ErrRejected):
		wait := m.backoff(op.Attempts + 1)
		if err := m.Journal.Rejected(ctx, c, &wait, createErr); err != nil {
			return Receipt{}, err
		}
		return Receipt{}, createErr
	case errors.Is(createErr, ErrInvalid), errors.Is(createErr, ErrPolicy), errors.Is(createErr, ErrDisabled):
		if err := m.Journal.Rejected(ctx, c, nil, createErr); err != nil {
			return Receipt{}, err
		}
		return Receipt{}, createErr
	}

	// Created, or the answer was lost. Read the same immutable name once; that
	// is the only thing an uncertain create may lead to. The read outlives a
	// canceled ctx so a shutting-down worker still records what it started.
	readCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Second)
	defer cancel()
	found, findErr := p.Find(readCtx, c)
	if errors.Is(findErr, ErrOwnership) || errors.Is(findErr, ErrDrift) {
		// The name is taken by something that is not this contract's resource.
		return Receipt{}, findErr
	}
	if findErr != nil || found == nil {
		cause := createErr
		if cause == nil {
			cause = findErr
		}
		if cause == nil {
			cause = errors.New("created resource is not visible")
		}
		return Receipt{}, fmt.Errorf("%w: %v", ErrOutcomeUnknown, cause)
	}
	return m.observed(readCtx, p, c, *found)
}

// observed saves a receipt. If the run started shutting down in the meantime
// the resource was created after the stop request, so remove it here.
func (m *Manager) observed(ctx context.Context, p Provider, c Contract, r Receipt) (Receipt, error) {
	ok, err := m.Journal.Observed(ctx, c, r)
	if err != nil {
		return Receipt{}, err
	}
	if !ok {
		if _, err := m.Shutdown(context.WithoutCancel(ctx), c.RunID); err != nil {
			m.log().Warn("cleanup after stop race", "run_id", c.RunID, "name", c.Name, "error", err)
		}
		return Receipt{}, ErrStopped
	}
	return r, nil
}

// ProvisionError is a failed ProvisionAll. CleanedUp says whether the
// resources the run had already created were confirmed gone.
type ProvisionError struct {
	Err        error
	Name       string
	CleanedUp  bool
	CleanupErr error
}

func (e *ProvisionError) Error() string {
	state := "cleaned up"
	if !e.CleanedUp {
		state = "cleanup pending"
		if e.CleanupErr != nil {
			state += ": " + e.CleanupErr.Error()
		}
	}
	return fmt.Sprintf("provision %s: %v (%s)", e.Name, e.Err, state)
}
func (e *ProvisionError) Unwrap() error { return e.Err }

// ProvisionAll provisions the contracts of one run in order. A "not yet" error
// stops the sequence and keeps what exists, so calling it again continues. Any
// other failure removes everything the run has created and returns a
// *ProvisionError.
func (m *Manager) ProvisionAll(ctx context.Context, cs []Contract) ([]Receipt, error) {
	for _, c := range cs {
		if c.RunID != cs[0].RunID {
			return nil, errors.New("contracts of different runs cannot be provisioned together")
		}
	}
	receipts := make([]Receipt, 0, len(cs))
	for _, c := range cs {
		r, err := m.Provision(ctx, c)
		if err == nil {
			receipts = append(receipts, r)
			continue
		}
		if ctx.Err() != nil || Retryable(err) {
			return receipts, err
		}
		// Clean up even if ctx is done: a half-built run must not keep costing.
		cleanCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), time.Minute)
		done, cleanErr := m.Shutdown(cleanCtx, c.RunID)
		cancel()
		return receipts, &ProvisionError{Err: err, Name: c.Name, CleanedUp: done, CleanupErr: cleanErr}
	}
	return receipts, nil
}

// Observe reports the state of one provisioned resource.
func (m *Manager) Observe(ctx context.Context, runID, kind, name string) (State, error) {
	op, err := m.Journal.Get(ctx, runID, kind, name)
	if err != nil {
		return State{}, err
	}
	if op.Receipt == nil || op.State == OpRemoved {
		return State{Phase: PhaseAbsent}, nil
	}
	p, err := m.provider(op.Contract.Target)
	if err != nil {
		return State{}, err
	}
	state, err := p.Observe(ctx, op.Contract, *op.Receipt)
	if err != nil {
		return State{}, err
	}
	if !state.Phase.Terminal() && state.Phase != PhaseAbsent {
		if err := m.verifyRunning(ctx, op); err != nil {
			return State{}, err
		}
	} else {
		m.checks.forget(guardKey{op.Contract.RunID, op.Contract.Kind, op.Contract.Name})
	}
	return state, nil
}

// Shutdown tears down every resource of a run, newest first, and reports
// whether the provider has confirmed all of them gone. It is safe to repeat
// and safe to run beside a Provision for the same run: operations are marked
// first, so nothing new is created, and a create that was already in flight is
// found by name and removed.
func (m *Manager) Shutdown(ctx context.Context, runID string) (bool, error) {
	// Stop first: from here Begin refuses every operation of the run, so a
	// provision job that has not started, or a later contract of one that has,
	// cannot allocate behind the shutdown.
	if err := m.Journal.Stop(ctx, runID); err != nil {
		return false, err
	}
	ops, err := m.Journal.Open(ctx, runID)
	if err != nil {
		return false, err
	}
	for _, op := range ops {
		if op.State != OpRemoving {
			if err := m.Journal.Removing(ctx, op.Contract); err != nil {
				return false, err
			}
		}
	}
	// Guards go last, whatever order their rows were written in: a guard stays
	// armed until every resource it protects is confirmed gone.
	isGuard := func(op Op) bool {
		g, ok := m.Providers[op.Contract.Target].(Guarded)
		return ok && g.IsGuard(op.Contract)
	}
	sort.SliceStable(ops, func(i, j int) bool { return !isGuard(ops[i]) && isGuard(ops[j]) })
	done := true
	var errs []error
	for _, op := range ops {
		if isGuard(op) && !done {
			continue
		}
		gone, err := m.removeOne(ctx, op)
		if err != nil {
			errs = append(errs, fmt.Errorf("%s: %w", op.Contract.Name, err))
		}
		done = done && gone && err == nil
	}
	if done && len(errs) == 0 {
		m.checks.forgetRun(runID)
	}
	return done, errors.Join(errs...)
}

func (m *Manager) removeOne(ctx context.Context, op Op) (bool, error) {
	c := op.Contract
	p, err := m.provider(c.Target)
	if err != nil {
		return false, err
	}
	receipt := op.Receipt
	if receipt == nil {
		// The create may have succeeded although its answer was lost.
		found, err := p.Find(ctx, c)
		if errors.Is(err, ErrInvalid) && !op.Dispatched {
			// A contract the provider rejects as malformed was never created.
			return true, m.Journal.Removed(ctx, c)
		}
		if errors.Is(err, ErrDrift) && found != nil {
			err = nil // owned but changed by the cluster: still ours to remove
		}
		if err != nil {
			return false, err
		}
		if found == nil {
			if op.Dispatched && op.Now.Before(c.Deadline.Add(m.CleanupGrace)) {
				return false, nil // may still appear; keep looking until the grace ends
			}
			return true, m.Journal.Removed(ctx, c)
		}
		if err := m.Journal.RecordReceipt(ctx, c, *found); err != nil {
			return false, err
		}
		receipt = found
	}
	gone, err := p.Remove(ctx, c, *receipt)
	if err != nil {
		_ = m.Journal.Failed(ctx, c, err)
		return false, err
	}
	if !gone {
		return false, nil
	}
	return true, m.Journal.Removed(ctx, c)
}
