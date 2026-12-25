// Package compute is the provider lifecycle of managed runs: which compute
// targets exist (catalog), whether a customer's account is usable (connection
// check), and how a run's provider resources are created and torn down
// (provision and shutdown) for the local, Kubernetes and SageMaker targets.
//
// The safety rules come from the Python managed controller and are enforced in
// one place, Manager, so no provider can break them:
//
//   - A resource has an immutable name and a contract digest. A retry with a
//     different contract is refused.
//   - The operation is journaled before the provider is called. A create whose
//     outcome is unknown (lost reply, timeout) is never repeated: the next
//     attempt only looks for the named resource and otherwise waits.
//   - Only a definitive refusal (quota, throttling) clears that uncertainty and
//     allows another create.
//   - A resource is deleted only after its owner labels and provider UID are
//     checked against the receipt.
//   - A failed provisioning run removes what it already created, and shutdown
//     can be repeated until the provider confirms everything is gone.
//
// Providers are small interfaces (KubeAPI, SageMakerAPI, Supervisor) so the
// lifecycle is tested against fakes. This package makes no provider calls on
// its own; wiring real clients is the caller's job.
package compute

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"time"
)

// Target is a kind of compute a run can be placed on.
type Target string

const (
	Local      Target = "local"
	Kubernetes Target = "kubernetes"
	SageMaker  Target = "sagemaker"
)

func (t Target) Valid() bool { return t == Local || t == Kubernetes || t == SageMaker }

// Role says what a resource does for a run.
type Role string

const (
	Training  Role = "training"
	Candidate Role = "candidate"
)

func (r Role) Valid() bool { return r == Training || r == Candidate }

// Contract is the immutable description of one provider resource. Name is the
// provider-side name and must be derived from the run, so that a retry in a new
// process finds the resource a previous process created. Spec is the
// provider's own document (a Kubernetes manifest, a SageMaker request).
//
// Deadline is part of the contract: a retry must send the deadline that was
// first recorded (keep it in the job payload), never one it calculated again,
// or it is refused as a different contract.
type Contract struct {
	Target   Target          `json:"target"`
	RunID    string          `json:"run_id"`
	Role     Role            `json:"role"`
	Kind     string          `json:"kind"`
	Name     string          `json:"name"`
	Deadline time.Time       `json:"deadline"`
	Spec     json.RawMessage `json:"spec,omitempty"`
}

func (c Contract) validate() error {
	switch {
	case !c.Target.Valid():
		return fmt.Errorf("compute target %q is not supported", c.Target)
	case c.RunID == "":
		return errors.New("contract needs a run id")
	case !c.Role.Valid():
		return fmt.Errorf("contract role %q is not supported", c.Role)
	case c.Kind == "" || c.Name == "":
		return errors.New("contract needs a kind and a name")
	case c.Deadline.IsZero():
		return errors.New("contract needs a deadline")
	}
	if len(c.Spec) > 0 && !json.Valid(c.Spec) {
		return errors.New("contract spec must be JSON")
	}
	return nil
}

// canonical returns the contract as JSON with sorted keys and no insignificant
// whitespace, and with the deadline in UTC, so equal contracts have equal bytes.
func (c Contract) canonical() ([]byte, error) {
	var spec any
	if len(c.Spec) > 0 {
		if err := json.Unmarshal(c.Spec, &spec); err != nil {
			return nil, err
		}
	}
	return json.Marshal(map[string]any{
		"target":   c.Target,
		"run_id":   c.RunID,
		"role":     c.Role,
		"kind":     c.Kind,
		"name":     c.Name,
		"deadline": c.Deadline.UTC().Format(time.RFC3339Nano),
		"spec":     spec,
	})
}

// Digest identifies the contract. Providers stamp it on what they create.
func (c Contract) Digest() string {
	b, err := c.canonical()
	if err != nil {
		return ""
	}
	sum := sha256.Sum256(b)
	return hex.EncodeToString(sum[:])
}

// Receipt proves a resource exists and is the one the contract named. UID is
// the provider's identity for it (a Kubernetes UID, a SageMaker ARN).
type Receipt struct {
	Kind string `json:"kind"`
	Name string `json:"name"`
	UID  string `json:"uid"`
}

// Phase is where a provider resource is in its life.
type Phase string

const (
	PhaseAbsent    Phase = "absent"
	PhasePending   Phase = "pending"
	PhaseRunning   Phase = "running"
	PhaseSucceeded Phase = "succeeded"
	PhaseFailed    Phase = "failed"
)

func (p Phase) Terminal() bool { return p == PhaseSucceeded || p == PhaseFailed }

// State is what observing a resource shows. Detail is a fixed code, never
// provider text, because provider errors can name customer resources.
type State struct {
	Phase  Phase  `json:"phase"`
	Detail string `json:"detail,omitempty"`
	// Usage is the provider's billable time for a finished training job, set
	// only when the placement was verified.
	Usage *Usage `json:"usage,omitempty"`
}

// Usage is billable provider time on one instance type.
type Usage struct {
	Instance string `json:"instance"`
	Seconds  int64  `json:"seconds"`
}

// Check is one line of a connection check. Detail is a fixed code.
type Check struct {
	Name   string `json:"name"`
	OK     bool   `json:"ok"`
	Detail string `json:"detail,omitempty"`
}

var (
	// ErrOutcomeUnknown means a create may have been accepted but cannot be seen.
	// Do not create again; look again later.
	ErrOutcomeUnknown = errors.New("provider outcome is unknown; not creating again")
	// ErrRejected means the provider refused a create before accepting any work
	// (quota, throttling). Creating again later is safe.
	ErrRejected = errors.New("provider rejected the create")
	// ErrInvalid means the provider refused a create and retrying cannot help.
	ErrInvalid = errors.New("provider refused the request")
	// ErrOwnership means a resource carries another run's or contract's identity.
	ErrOwnership = errors.New("resource ownership or identity changed")
	// ErrDrift means a resource no longer matches its recorded contract.
	ErrDrift = errors.New("resource differs from its recorded contract")
	// ErrMissing means a resource that was recorded as created is gone. It is
	// not created again.
	ErrMissing = errors.New("recorded resource disappeared; it will not be recreated")
	// ErrContractChanged means a retry named a different contract for an
	// operation that is already recorded.
	ErrContractChanged = errors.New("operation was recorded with a different contract")
	// ErrDeadline means the operation's deadline passed before allocation.
	ErrDeadline = errors.New("operation deadline passed before allocation")
	// ErrStopped means the run is being shut down and nothing new is created.
	ErrStopped = errors.New("run is shutting down")
	// ErrUnreachable marks a provider read that failed for a reason that says
	// nothing about the resource (network, throttling, an unclassified error). It
	// is retried; it never tears a run down.
	ErrUnreachable = errors.New("provider unreachable")
	// ErrPolicy means host policy forbids the target (cloud-only hosts).
	ErrPolicy = errors.New("host policy does not allow this compute target")
	// ErrPlacement means the provider confirmed ownership but not the requested hardware.
	ErrPlacement = errors.New("could not verify the requested placement")
	// ErrBusy means another connection check is running.
	ErrBusy = errors.New("a connection check is already running")
	// ErrDisabled means provisioning is switched off on this host.
	ErrDisabled = errors.New("provisioning is disabled on this host")
	// ErrNoTarget means no provider is configured for the target.
	ErrNoTarget = errors.New("compute target is not configured")
	// ErrGuard means independent shutdown protection could not be created or
	// verified, so nothing paid is dispatched.
	ErrGuard = errors.New("independent shutdown protection could not be verified")
	// ErrGuardLost means protection that was verified before dispatch is now
	// missing, disabled or changed. The run must be shut down.
	ErrGuardLost = errors.New("the automatic shutdown protection is missing or changed")
)

// Retryable reports whether an error leaves the operation in a state that a
// later attempt can continue, so partial work must be kept rather than cleaned up.
func Retryable(err error) bool {
	return errors.Is(err, ErrOutcomeUnknown) || errors.Is(err, ErrRejected) || errors.Is(err, ErrUnreachable)
}
