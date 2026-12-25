package compute

import (
	"context"
	"errors"
	"fmt"
)

// CloudRequired is the message a cloud-only host gives for local compute. It is
// the text of the Python operator's CLOUD_REQUIRED, which Studio shows.
const CloudRequired = "Local training is disabled. Connect an approved AWS SageMaker training profile."

// Policy is the host-level placement policy. It does not depend on workspace
// or API credentials: a cloud-only host refuses local and in-cluster compute
// whatever a profile says.
type Policy struct{ CloudOnly bool }

// RequireLocal fails with ErrPolicy on a cloud-only host.
func (p Policy) RequireLocal() error {
	if p.CloudOnly {
		return fmt.Errorf("%w: %s", ErrPolicy, CloudRequired)
	}
	return nil
}

// WorkerPhase is what a local worker's supervisor reports.
type WorkerPhase string

const (
	WorkerAbsent    WorkerPhase = "absent"
	WorkerRunning   WorkerPhase = "running"
	WorkerSucceeded WorkerPhase = "succeeded"
	WorkerFailed    WorkerPhase = "failed"
	// WorkerUnknown means the worker started and ended without a verified
	// receipt. Whether it did its work cannot be known.
	WorkerUnknown WorkerPhase = "unknown"
)

// Supervisor starts and stops the synthetic local qualification worker. The
// worker itself stays outside this process (today, Python's managed_process);
// the supervisor owns the lock and receipt files that say whether it ran.
type Supervisor interface {
	Observe(ctx context.Context, runID string, role Role) (WorkerPhase, error)
	// Start launches the worker. It returns an error if the launch could not
	// be confirmed; the outcome is then unknown, not "not started".
	Start(ctx context.Context, c Contract) error
	// Stop asks the worker to end and returns what it then observes.
	Stop(ctx context.Context, runID string, role Role) (WorkerPhase, error)
}

// LocalProvider runs the synthetic CPU qualification worker. It makes no
// provider calls, downloads nothing and never falls back to customer data.
type LocalProvider struct {
	Supervisor Supervisor
	Policy     Policy
	// Enabled is true when a profile explicitly selects local qualification.
	Enabled bool
}

func (l *LocalProvider) Target() Target { return Local }

func (l *LocalProvider) Verify(ctx context.Context) []Check {
	checks := []Check{{Name: "local_policy", OK: !l.Policy.CloudOnly}, {Name: "local_qualification", OK: l.Enabled}}
	if l.Policy.CloudOnly {
		checks[0].Detail = "cloud_only"
	}
	if !l.Enabled {
		checks[1].Detail = "not_configured"
	}
	return checks
}

func localUID(c Contract) string { return fmt.Sprintf("%s/%s/%d", c.RunID, c.Role, c.Deadline.Unix()) }

func (l *LocalProvider) Find(ctx context.Context, c Contract) (*Receipt, error) {
	phase, err := l.Supervisor.Observe(ctx, c.RunID, c.Role)
	switch {
	case err != nil:
		return nil, err
	case phase == WorkerAbsent:
		return nil, nil
	case phase == WorkerUnknown:
		return nil, fmt.Errorf("%w: local worker ended without a verified receipt", ErrOutcomeUnknown)
	}
	return &Receipt{Kind: c.Kind, Name: c.Name, UID: localUID(c)}, nil
}

func (l *LocalProvider) Create(ctx context.Context, c Contract) error {
	if !l.Enabled {
		return fmt.Errorf("%w: local qualification must be explicitly configured", ErrInvalid)
	}
	if err := l.Policy.RequireLocal(); err != nil {
		return err
	}
	return l.Supervisor.Start(ctx, c)
}

func (l *LocalProvider) Observe(ctx context.Context, c Contract, r Receipt) (State, error) {
	if r.UID != localUID(c) {
		return State{}, ErrOwnership
	}
	phase, err := l.Supervisor.Observe(ctx, c.RunID, c.Role)
	if err != nil {
		return State{}, err
	}
	switch phase {
	case WorkerAbsent:
		return State{Phase: PhaseAbsent}, nil
	case WorkerRunning:
		return State{Phase: PhaseRunning}, nil
	case WorkerSucceeded:
		return State{Phase: PhaseSucceeded}, nil
	case WorkerFailed:
		return State{Phase: PhaseFailed}, nil
	}
	return State{}, fmt.Errorf("%w: local worker ended without a verified receipt", ErrOutcomeUnknown)
}

// Remove stops the worker. An unknown end is an error, never "gone": the
// supervisor may have died before reaping its child, and a recycled process id
// must not be signaled, so the run stays in attention with its cost hold.
func (l *LocalProvider) Remove(ctx context.Context, c Contract, r Receipt) (bool, error) {
	if r.UID != localUID(c) {
		return false, ErrOwnership
	}
	phase, err := l.Supervisor.Stop(ctx, c.RunID, c.Role)
	if err != nil {
		return false, err
	}
	if phase == WorkerUnknown {
		return false, errors.New("local worker termination could not be confirmed")
	}
	return phase != WorkerRunning, nil
}
