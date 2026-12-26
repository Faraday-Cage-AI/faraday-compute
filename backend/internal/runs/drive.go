package runs

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/jackc/pgx/v5"
)

// Stager prepares a run's inputs on the compute target before it is submitted
// (for example copies the verified dataset and base model into the run's
// storage). It must be safe to repeat. An error wrapping ErrTransient is
// retried; any other error fails the run.
type Stager interface {
	Stage(ctx context.Context, o Order) error
}

// Located is a Stager that says where it stages: the storage location a
// provider's jobs read their inputs from (for example "s3://bucket"). A
// provider whose jobs read staged inputs is only used with a Stager that
// stages exactly there.
type Located interface {
	Location() string
}

// Archive is the private, verified archive of a published checkpoint.
type Archive struct {
	// Key names the archive in the checkpoint store. It is derived from the
	// run and the checkpoint, so a repeat finds the archive it made.
	Key string `json:"key"`
	// SHA256 and Bytes are the archive's own digest and size, read back from the
	// store after the upload.
	SHA256 string `json:"sha256"`
	Bytes  int64  `json:"bytes"`
	// Members is the number of files the archive holds.
	Members int `json:"members"`
}

// Archiver publishes a verified checkpoint as one private archive in storage
// the operator controls, and proves what it published by reading it back. It
// must be safe to repeat and must produce the same archive for the same
// artifact. An error wrapping ErrTransient is retried; any other error fails
// the run and nothing is registered.
type Archiver interface {
	MaxStoredBytes() int64
	// Call beforePut immediately before the first write and abort on error.
	ArchiveWithGuard(ctx context.Context, o Order, a Artifact, beforePut func() error) (Archive, error)
}

// ArchiveLimit returns zero only when no private archive will be written.
// A configured writer without a bound cannot obtain a valid quote.
func ArchiveLimit(a Archiver) int64 {
	if a == nil {
		return 0
	}
	if size := a.MaxStoredBytes(); size > 0 {
		return size
	}
	return -1
}

// ProgressSource reads how far a training resource has got. It is advisory:
// an error or a nil answer leaves progress as it was.
type ProgressSource interface {
	Progress(ctx context.Context, o Order) (*Progress, error)
}

// Orchestrator runs managed training. Admit, Cancel, Get, Reconcile and
// Resume are what a handler or a CLI calls; Handlers is what a jobs.Runner
// runs. Several Orchestrators (several operators, a restarted one) may share a
// workspace: every step is conditional on state read from the database.
type Orchestrator struct {
	DB     *database.DB
	Schema string
	// Compute is the only way to reach a provider.
	Compute *compute.Manager
	// Budget decides whether a plan can be held at admission.
	Budget   budget.Monthly
	Verifier Verifier
	Stager   Stager
	// Archiver, when set, publishes the checkpoint archive before the
	// checkpoint is registered. Hosts that serve checkpoints set it.
	Archiver Archiver
	Progress ProgressSource
	// Poll is how often a training resource is looked at. Default 2s.
	Poll time.Duration
	// Fault is for tests. It is called at named points ("after_submit",
	// "before_archive", "after_archive", "before_finalize") and a non-nil error ends the step there, as a crash
	// would. Production leaves it nil.
	Fault func(point string) error
	Log   *slog.Logger
}

func (o *Orchestrator) poll() time.Duration {
	if o.Poll > 0 {
		return o.Poll
	}
	return 2 * time.Second
}

func (o *Orchestrator) log() *slog.Logger {
	if o.Log != nil {
		return o.Log
	}
	return slog.Default()
}

func (o *Orchestrator) fault(point string) error {
	if o.Fault == nil {
		return nil
	}
	return o.Fault(point)
}

// Handlers returns the job handlers for a runner.
func (o *Orchestrator) Handlers() map[string]jobs.Handler {
	return map[string]jobs.Handler{JobDrive: o.drive}
}

// errCleanupPending asks for another attempt: the provider has not confirmed
// that everything is gone.
var errCleanupPending = errors.New("cleanup is not confirmed yet")

func finished(o Order) jobs.Outcome {
	result, _ := json.Marshal(map[string]any{"phase": o.Phase})
	return jobs.Outcome{Result: result}
}

// drive works on one run until it is over, or until it needs a person
// (attention). It decides nothing from memory: each step reads the run first,
// so a repeat after a crash, a lost lease or a retry does the next thing, not
// the first thing again.
func (o *Orchestrator) drive(ctx context.Context, c jobs.Claim) (jobs.Outcome, error) {
	var p drivePayload
	if err := json.Unmarshal(c.Payload, &p); err != nil || p.RunID == "" {
		return jobs.Outcome{}, jobs.Permanent(errors.New("drive job needs a run id"))
	}
	for {
		if err := ctx.Err(); err != nil {
			return jobs.Outcome{}, context.Cause(ctx)
		}
		ord, err := o.Get(ctx, p.RunID)
		if errors.Is(err, ErrNotFound) {
			return jobs.Outcome{}, jobs.Permanent(err)
		}
		if err != nil {
			return jobs.Outcome{}, err
		}
		if ord.Phase.Terminal() || ord.Phase == Attention {
			return finished(ord), nil
		}
		out, err := o.step(ctx, c, ord)
		if err != nil || out != nil {
			if out == nil {
				return jobs.Outcome{}, err
			}
			return *out, err
		}
	}
}

// step does one thing for a run. It returns an outcome when the job is over,
// an error when it should be retried, and neither when the loop should read
// the run again.
func (o *Orchestrator) step(ctx context.Context, c jobs.Claim, ord Order) (*jobs.Outcome, error) {
	if ord.StopRequestedAt != nil && (ord.Phase == Queued || ord.Phase == Staging || ord.Phase == Training || ord.Phase == Verifying) {
		_, err := o.transition(ctx, c, ord, Stopping, map[string]any{"reason": ord.StopReason}, "")
		return nil, err
	}
	// A replacement worker must honor the approved storage limit before it
	// creates paid resources and again before it publishes a checkpoint.
	limit := ArchiveLimit(o.Archiver)
	if (ord.Phase == Staging || ord.Phase == Verifying) && limit != ord.Plan.ArchiveBytes {
		legacy, err := o.legacyArchive(ctx, c, ord, limit)
		if err != nil {
			return nil, err
		}
		if !legacy {
			return o.fail(ctx, c, ord, "The checkpoint storage configuration changed after approval")
		}
	}
	switch ord.Phase {
	case Queued:
		_, err := o.transition(ctx, c, ord, Staging, nil, "")
		return nil, err
	case Staging:
		return o.submit(ctx, c, ord)
	case Training:
		return o.train(ctx, c, ord)
	case Verifying:
		return o.verify(ctx, c, ord)
	case Stopping:
		return o.stop(ctx, ord)
	}
	return nil, fmt.Errorf("run is in unexpected phase %q", ord.Phase)
}

// fail starts stopping a run that cannot go on. The reason is shown to the
// user, so it is always fixed text, never provider output. A stop that was
// already asked for keeps its reason and its final phase.
func (o *Orchestrator) fail(ctx context.Context, c jobs.Claim, ord Order, reason string) (*jobs.Outcome, error) {
	o.log().Warn("run is stopping", "run_id", ord.ID, "phase", ord.Phase, "reason", reason)
	_, err := o.transition(ctx, c, ord, Stopping, map[string]any{"reason": reason},
		`stop_reason = COALESCE(stop_reason, $5), stop_final = COALESCE(stop_final, 'failed')`, reason)
	return nil, err
}

// reasonOf is the sentence for a provider failure. Provider errors can name
// customer resources, so only the fixed text of the error class is used.
func reasonOf(err error) string {
	for _, sentinel := range []error{
		compute.ErrInvalid, compute.ErrPolicy, compute.ErrDisabled, compute.ErrNoTarget,
		compute.ErrDeadline, compute.ErrMissing, compute.ErrOwnership, compute.ErrDrift,
		compute.ErrContractChanged, compute.ErrPlacement, compute.ErrStopped, compute.ErrOutcomeUnknown,
		compute.ErrGuardLost, compute.ErrGuard,
	} {
		if errors.Is(err, sentinel) {
			return sentinel.Error()
		}
	}
	return "The provider could not run the training"
}

func (o *Orchestrator) submit(ctx context.Context, c jobs.Claim, ord Order) (*jobs.Outcome, error) {
	// A job that reads staged inputs is never created unless the inputs are
	// staged, in the place the job reads them from.
	if where, reads := o.Compute.StagedInputs(ord.Contract()); reads {
		located, ok := o.Stager.(Located)
		if !ok || where == "" || located.Location() != where {
			return o.fail(ctx, c, ord, "The training inputs are not staged where the job reads them")
		}
	}
	if o.Stager != nil {
		if err := o.Stager.Stage(ctx, ord); err != nil {
			if errors.Is(err, ErrTransient) || ctx.Err() != nil {
				return nil, err
			}
			return o.fail(ctx, c, ord, "The training inputs could not be staged")
		}
	}
	// Provision is the only call that can allocate. It finds what an earlier
	// attempt created and never creates twice, so this line is safe to reach
	// again after a crash anywhere below it.
	receipt, err := o.Compute.Provision(ctx, ord.Contract())
	switch {
	case err == nil:
	case ctx.Err() != nil:
		return nil, context.Cause(ctx)
	case compute.Retryable(err):
		return nil, err
	default:
		return o.fail(ctx, c, ord, reasonOf(err))
	}
	if err := o.fault("after_submit"); err != nil {
		return nil, err
	}
	_, err = o.transition(ctx, c, ord, Training, map[string]any{"receipt": receipt}, "")
	return nil, err
}

func (o *Orchestrator) train(ctx context.Context, c jobs.Claim, ord Order) (*jobs.Outcome, error) {
	if !ord.Now.Before(ord.Deadline) {
		return o.fail(ctx, c, ord, "Training deadline reached")
	}
	contract := ord.Contract()
	state, err := o.Compute.Observe(ctx, ord.ID, contract.Kind, contract.Name)
	switch {
	case err == nil:
	case ctx.Err() != nil:
		return nil, context.Cause(ctx)
	case errors.Is(err, compute.ErrGuardLost):
		// The independent stop is missing or changed. Stop now; the stop that
		// is left, if any, stays until cleanup is confirmed.
		return o.fail(ctx, c, ord, compute.ErrGuardLost.Error())
	case errors.Is(err, compute.ErrOutcomeUnknown), errors.Is(err, compute.ErrMissing),
		errors.Is(err, compute.ErrOwnership), errors.Is(err, compute.ErrDrift),
		errors.Is(err, compute.ErrNoTarget), errors.Is(err, compute.ErrNoOperation):
		return o.fail(ctx, c, ord, "Training ended without a successful job receipt")
	default:
		// Not being able to look says nothing about the training. Look again.
		return nil, err
	}
	switch state.Phase {
	case compute.PhasePending, compute.PhaseRunning:
		o.recordProgress(ctx, c, ord)
		select {
		case <-ctx.Done():
			return nil, context.Cause(ctx)
		case <-time.After(o.poll()):
		}
		return nil, nil
	case compute.PhaseSucceeded:
		patch := map[string]any{}
		if state.Usage != nil {
			patch["training_usage"] = state.Usage
		} else if state.Detail != "" {
			// Provider time that cannot be verified is never recorded as usage.
			patch["training_usage_evidence"] = state.Detail
		}
		_, err := o.transition(ctx, c, ord, Verifying, patch, "")
		return nil, err
	}
	return o.fail(ctx, c, ord, "Training ended without a successful job receipt")
}

// recordProgress saves what the worker reports. Progress only moves forward,
// and is written without touching the run's revision, so a slow report can
// never make a transition fail.
func (o *Orchestrator) recordProgress(ctx context.Context, c jobs.Claim, ord Order) {
	if o.Progress == nil {
		return
	}
	p, err := o.Progress.Progress(ctx, ord)
	if err != nil || p == nil {
		return
	}
	if p.Total < 1 || p.Completed < 0 || p.Completed > p.Total || len(p.Stage) > 64 || len(p.Message) > 500 {
		o.log().Warn("ignored an inconsistent progress report", "run_id", ord.ID)
		return
	}
	if prev := ord.Progress; prev != nil && (p.Completed < prev.Completed || *p == *prev) {
		return
	}
	raw, err := json.Marshal(p)
	if err != nil {
		return
	}
	err = o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		if err := fence(ctx, q, c); err != nil {
			return err
		}
		_, err := q.Exec(ctx, `
			UPDATE run_orders SET progress = $2, updated_at = clock_timestamp()
			WHERE id = $1 AND phase = 'training'
			  AND (progress IS NULL OR (progress ->> 'completed')::int <= $3)`, ord.ID, raw, p.Completed)
		return err
	})
	if err != nil && ctx.Err() == nil {
		o.log().Warn("could not save progress", "run_id", ord.ID, "error", err)
	}
}

// beginArchive records the possibility of a stored object before the first
// upload. From here on, a lost reply or cancellation cannot prove zero bytes.
func (o *Orchestrator) beginArchive(ctx context.Context, c jobs.Claim, ord Order, limit int64) error {
	return o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		if err := fence(ctx, q, c); err != nil {
			return err
		}
		cur, err := lock(ctx, q, ord.ID)
		if err != nil {
			return err
		}
		if cur.Revision != ord.Revision || cur.Phase != Verifying || cur.StopRequestedAt != nil {
			return ErrChanged
		}
		if cur.Plan.ArchiveBytes == 0 {
			if err := o.reserveLegacyArchive(ctx, q, cur, limit); err != nil {
				return err
			}
		}
		var reserved, started bool
		if err := q.QueryRow(ctx, `SELECT
			EXISTS(SELECT 1 FROM managed_archive_holds WHERE run_id=$1 AND project=$2 AND bytes=$3 AND verified=0),
			EXISTS(SELECT 1 FROM managed_events WHERE run_id=$1 AND action='archive_started')`,
			cur.ID, cur.Plan.Project, limit).Scan(&reserved, &started); err != nil {
			return err
		}
		if !reserved {
			return ErrChanged
		}
		if started {
			return nil
		}
		return event(ctx, q, cur.ID, "archive_started", actor, map[string]any{"bytes": limit})
	})
}

func (o *Orchestrator) verify(ctx context.Context, c jobs.Claim, ord Order) (*jobs.Outcome, error) {
	art, err := o.Verifier.Verify(ctx, ord)
	if err != nil {
		var no refused
		if errors.As(err, &no) {
			return o.fail(ctx, c, ord, no.Error())
		}
		return nil, err // unreadable right now; read again
	}
	// The training resource is done. Its cleanup is confirmed before the
	// checkpoint exists, so a published model never has compute still running.
	done, err := o.Compute.Shutdown(ctx, ord.ID)
	switch {
	case errors.Is(err, compute.ErrOwnership), errors.Is(err, compute.ErrDrift):
		return o.fail(ctx, c, ord, "Provider resources need attention before the checkpoint can be published")
	case err != nil:
		return nil, err
	case !done:
		return nil, errCleanupPending
	}
	limit := ArchiveLimit(o.Archiver)
	if o.Archiver != nil {
		if err := o.fault("before_archive"); err != nil {
			return nil, err
		}
		archive, err := o.Archiver.ArchiveWithGuard(ctx, ord, art, func() error {
			return o.beginArchive(ctx, c, ord, limit)
		})
		switch {
		case err == nil:
			if archive.Bytes < 1 || archive.Bytes > limit || !isDigest(archive.SHA256) || archive.Key == "" {
				return o.fail(ctx, c, ord, "The checkpoint archive did not match the approved storage limit or receipt")
			}
			art.Archive = &archive
		case ctx.Err() != nil:
			return nil, context.Cause(ctx)
		case errors.Is(err, ErrTransient):
			return nil, err
		default:
			return o.fail(ctx, c, ord, "The checkpoint archive could not be published")
		}
		if err := o.fault("after_archive"); err != nil {
			return nil, err
		}
	}
	if err := o.fault("before_finalize"); err != nil {
		return nil, err
	}
	return &jobs.Outcome{
		Result: json.RawMessage(`{"phase":"artifact_ready"}`),
		Commit: func(ctx context.Context, q database.Queries) error { return publish(ctx, q, ord, art, limit) },
	}, nil
}

// publish ends a run that trained: the checkpoint, the phase change and the
// charge are written together, in the transaction that finishes the job.
func publish(ctx context.Context, q database.Queries, ord Order, art Artifact, limit int64) error {
	cur, err := lock(ctx, q, ord.ID)
	if err != nil {
		return err
	}
	if cur.Revision != ord.Revision || cur.Phase != Verifying {
		return ErrChanged
	}
	local := cur.Plan.Target == compute.Local
	patch := map[string]any{
		"cleanup_complete": true,
		"artifact": map[string]any{
			"sha256": art.SHA256, "adapter_sha256": art.AdapterSHA256, "kind": art.Kind, "state": "requires_evaluation",
		},
	}
	if art.Archive != nil {
		// An older worker may have written and verified this object before
		// storage holds existed. Record only the proven size on recovery.
		if cur.Plan.ArchiveBytes == 0 {
			if _, err := q.Exec(ctx, `
				INSERT INTO managed_archive_holds(run_id,project,bytes,verified)
				VALUES ($1,$2,$3,0) ON CONFLICT(run_id) DO NOTHING`, cur.ID, cur.Plan.Project, limit); err != nil {
				return err
			}
		}
		tag, err := q.Exec(ctx, `
			UPDATE managed_archive_holds SET bytes=$4, verified=1
			WHERE run_id=$1 AND project=$2 AND bytes=$3 AND verified=0`,
			cur.ID, cur.Plan.Project, limit, art.Archive.Bytes)
		if err != nil {
			return err
		}
		if tag.RowsAffected() != 1 {
			return ErrChanged
		}
		patch["artifact"].(map[string]any)["archive"] = art.Archive
	}
	if !local {
		patch["charge"] = pendingBilling
	}
	next, err := move(ctx, q, cur, ArtifactReady, patch, "")
	if err != nil {
		return err
	}
	files, err := json.Marshal(art.Files)
	if err != nil {
		return err
	}
	if _, err := q.Exec(ctx, `
		INSERT INTO run_checkpoints (run_id, artifact_sha256, adapter_sha256, kind, files)
		VALUES ($1, $2, $3, $4, $5)`, ord.ID, art.SHA256, art.AdapterSHA256, art.Kind, files); err != nil {
		return err
	}
	if err := event(ctx, q, ord.ID, "checkpoint_registered", actor, map[string]any{
		"artifact_sha256": art.SHA256, "adapter_sha256": art.AdapterSHA256, "kind": art.Kind,
	}); err != nil {
		return err
	}
	if !local {
		return nil
	}
	return settleLocal(ctx, q, next, "local-qualification: no provider cost")
}

// pendingBilling marks a finished run whose hold stays until a measured
// charge is recorded with Reconcile. Provider-reported usage and the plan's
// limit are not billing evidence.
const pendingBilling = "pending_billing_evidence"

func settleLocal(ctx context.Context, q database.Queries, ord Order, evidence string) error {
	rev, err := holdRevision(ctx, q, ord.ID)
	if err != nil {
		return err
	}
	return settle(ctx, q, ord.ID, rev, 0, evidence, actor)
}

// lock reads a run for update, inside a transaction.
func lock(ctx context.Context, q database.Queries, id string) (Order, error) {
	cur, err := scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE id = $1 FOR UPDATE`, id))
	if errors.Is(err, pgx.ErrNoRows) {
		return Order{}, ErrNotFound
	}
	return cur, err
}

func (o *Orchestrator) stop(ctx context.Context, ord Order) (*jobs.Outcome, error) {
	// Shutdown first records that the run is stopping, so nothing new is
	// created for it, then removes what exists, newest first, and reports done
	// only when the provider confirms.
	done, err := o.Compute.Shutdown(ctx, ord.ID)
	switch {
	case ctx.Err() != nil:
		return nil, context.Cause(ctx)
	case errors.Is(err, compute.ErrOwnership), errors.Is(err, compute.ErrDrift):
		// A resource carries another identity. It is neither adopted nor
		// deleted, and the hold stays until a person decides.
		// Publish Attention in the same transaction that retires this driver.
		// Otherwise Cancel can see Attention and reuse a job that is exiting.
		out := finished(Order{Phase: Attention})
		out.Commit = func(ctx context.Context, q database.Queries) error {
			_, err := move(ctx, q, ord, Attention, map[string]any{"attention": "Provider resources need attention"}, "")
			return err
		}
		return &out, nil
	case err != nil:
		return nil, err
	case !done:
		return nil, errCleanupPending
	}
	return &jobs.Outcome{
		Result: json.RawMessage(`{"phase":"` + string(ord.StopFinal) + `"}`),
		Commit: func(ctx context.Context, q database.Queries) error { return finishStop(ctx, q, ord) },
	}, nil
}

// finishStop ends a stopped or failed run once cleanup is confirmed. If
// nothing was ever sent to a provider, or the compute is the local synthetic
// worker, the run cost nothing and its hold is released at once. Otherwise
// the hold stays: provider usage is not an invoice.
func finishStop(ctx context.Context, q database.Queries, ord Order) error {
	cur, err := lock(ctx, q, ord.ID)
	if err != nil {
		return err
	}
	if cur.Revision != ord.Revision || cur.Phase != Stopping {
		return ErrChanged
	}
	if cur.StopFinal != Stopped && cur.StopFinal != Failed {
		return fmt.Errorf("run %s is stopping without a final phase", cur.ID)
	}
	var dispatched bool
	if err := q.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM compute_operations WHERE run_id = $1 AND dispatched AND kind <> 'Schedule')`, cur.ID).Scan(&dispatched); err != nil {
		return err
	}
	local := cur.Plan.Target == compute.Local
	free := local || !dispatched
	patch := map[string]any{"cleanup_complete": true, "reason": cur.StopReason}
	if !free {
		patch["charge"] = pendingBilling
	}
	next, err := move(ctx, q, cur, cur.StopFinal, patch, "")
	if err != nil {
		return err
	}
	if _, err := q.Exec(ctx, `
			UPDATE managed_archive_holds SET bytes=0
			WHERE run_id=$1 AND project=$2 AND bytes>0 AND verified=0
			AND NOT EXISTS (SELECT 1 FROM managed_events WHERE run_id=$1 AND action='archive_started')
			AND (bytes=$3 OR EXISTS (SELECT 1 FROM managed_events WHERE run_id=$1 AND action='archive_reserved'))`,
		cur.ID, cur.Plan.Project, cur.Plan.ArchiveBytes); err != nil {
		return err
	}
	if !free {
		return nil
	}
	evidence := "never-submitted: no provider resource was created"
	if local {
		evidence = "local-qualification: no provider cost"
	}
	return settleLocal(ctx, q, next, evidence)
}
