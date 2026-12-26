package runs

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/jackc/pgx/v5"
)

// Phase is where a run is. The names and the allowed moves are those of the
// Python controller (managed_store.TRANSITIONS), restricted to a run that
// trains and publishes a checkpoint.
type Phase string

const (
	Queued        Phase = "queued"
	Staging       Phase = "staging"
	Training      Phase = "training"
	Verifying     Phase = "verifying"
	Stopping      Phase = "stopping"
	Attention     Phase = "attention"
	Stopped       Phase = "stopped"
	Failed        Phase = "failed"
	ArtifactReady Phase = "artifact_ready"
)

// Terminal reports whether a run in this phase never changes again.
func (p Phase) Terminal() bool { return p == Stopped || p == Failed || p == ArtifactReady }

var transitions = map[Phase][]Phase{
	Queued:    {Staging, Stopping},
	Staging:   {Training, Stopping, Attention},
	Training:  {Verifying, Stopping, Attention},
	Verifying: {ArtifactReady, Stopping, Attention},
	Stopping:  {Stopped, Failed, Attention},
	Attention: {Stopping},
}

func allowed(from, to Phase) bool {
	for _, p := range transitions[from] {
		if p == to {
			return true
		}
	}
	return false
}

// Errors a caller can act on.
var (
	ErrNotFound = errors.New("run not found")
	// ErrKeyReused means the request key belongs to a run with a different plan.
	ErrKeyReused = errors.New("request key was used for a different plan")
	// ErrChanged means the run moved since it was read.
	ErrChanged = errors.New("run changed; read it again")
	// ErrNotSettleable means a charge cannot be recorded yet.
	ErrNotSettleable = errors.New("compute charge cannot be recorded for this run")
	// ErrSettled means the run's compute charge was already recorded.
	ErrSettled = errors.New("compute charge was already recorded")
)

// Progress is the last progress a run reported. Completed never goes down.
type Progress struct {
	Stage     string `json:"stage"`
	Completed int    `json:"completed"`
	Total     int    `json:"total"`
	Message   string `json:"message,omitempty"`
}

// Order is one run.
type Order struct {
	ID         string
	RequestKey string
	Digest     string
	Plan       Plan
	Phase      Phase
	Revision   int64
	// Deadline is the end of training. It was fixed at admission.
	Deadline        time.Time
	StopRequestedAt *time.Time
	StopReason      string
	// StopFinal is the phase a stopping run ends in.
	StopFinal  Phase
	Progress   *Progress
	Result     json.RawMessage
	DriveEpoch int
	CreatedAt  time.Time
	FinishedAt *time.Time
	// Now is the database clock when the row was read.
	Now time.Time
}

// Contract is the provider contract of the run's training resource. It is
// derived only from the stored order, so every retry on every worker sends the
// same bytes.
func (o Order) Contract() compute.Contract {
	return compute.Contract{
		Target:   o.Plan.Target,
		RunID:    o.ID,
		Role:     compute.Training,
		Kind:     o.Plan.Resource.Kind,
		Name:     "fc-" + o.ID + "-training",
		Deadline: o.Deadline,
		Spec:     o.Plan.Resource.Spec,
	}
}

// Stage is the stage of the run's compute hold.
const Stage = "training"

const orderColumns = `id, request_key, plan_digest, plan, phase, revision, deadline,
	stop_requested_at, COALESCE(stop_reason, ''), COALESCE(stop_final, ''), progress, result,
	drive_epoch, created_at, finished_at, clock_timestamp()`

func scanOrder(row pgx.Row) (Order, error) {
	var o Order
	var plan, progress, result []byte
	var phase, final string
	if err := row.Scan(&o.ID, &o.RequestKey, &o.Digest, &plan, &phase, &o.Revision, &o.Deadline,
		&o.StopRequestedAt, &o.StopReason, &final, &progress, &result,
		&o.DriveEpoch, &o.CreatedAt, &o.FinishedAt, &o.Now); err != nil {
		return Order{}, err
	}
	o.Phase, o.StopFinal, o.Result = Phase(phase), Phase(final), result
	if err := json.Unmarshal(plan, &o.Plan); err != nil {
		return Order{}, fmt.Errorf("stored plan is unreadable: %w", err)
	}
	if progress != nil {
		o.Progress = new(Progress)
		if err := json.Unmarshal(progress, o.Progress); err != nil {
			return Order{}, fmt.Errorf("stored progress is unreadable: %w", err)
		}
	}
	return o, nil
}

func newID() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(b[:]), nil
}

// event appends to managed_events, the audit trail both operators' budgets and
// reports already read. Times come from the database clock.
func event(ctx context.Context, q database.Queries, runID, action, actor string, detail any) error {
	raw, err := json.Marshal(detail)
	if err != nil {
		return err
	}
	_, err = q.Exec(ctx, `
		INSERT INTO managed_events (run_id, at, action, actor, detail)
		VALUES ($1, to_char(clock_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"'), $2, $3, $4)`,
		runID, action, actor, string(raw))
	return err
}

const actor = "go-operator"

func driveKey(id string, epoch int) string { return fmt.Sprintf("%s:%s:%d", JobDrive, id, epoch) }

// JobDrive is the job kind that works on one run until it is finished.
const JobDrive = "runs.drive"

type drivePayload struct {
	RunID string `json:"run_id"`
}

// maxDriveAttempts bounds how often a drive job is retried while it waits for
// a provider (an unconfirmed create, cleanup in progress). When they are
// spent the run is not failed: Resume queues a new job for it.
const maxDriveAttempts = 50

// driver makes sure a live drive job exists for a run that needs one. A job
// that ended (its attempts ran out) cannot be queued again under its own
// dedupe key, so the run takes the next epoch.
func driver(ctx context.Context, q database.Queries, id string, epoch int) error {
	var state string
	err := q.QueryRow(ctx, `SELECT state FROM jobs WHERE dedupe_key = $1`, driveKey(id, epoch)).Scan(&state)
	switch {
	case errors.Is(err, pgx.ErrNoRows):
	case err != nil:
		return err
	case state == string(jobs.Queued) || state == string(jobs.Running):
		return nil
	default:
		epoch++
		if _, err := q.Exec(ctx, `UPDATE run_orders SET drive_epoch = $2, updated_at = clock_timestamp() WHERE id = $1`, id, epoch); err != nil {
			return err
		}
	}
	payload, err := json.Marshal(drivePayload{id})
	if err != nil {
		return err
	}
	_, _, err = jobs.EnqueueIn(ctx, q, jobs.NewJob{
		Kind: JobDrive, Payload: payload, MaxAttempts: maxDriveAttempts, DedupeKey: driveKey(id, epoch),
	})
	return err
}

// Request asks for a run. Key makes the request repeatable: the same key and
// plan return the run that already exists and hold nothing more.
type Request struct {
	Key  string
	Plan Plan
	// By says who asked, for the audit trail.
	By string
	// ID names the run. Empty means a random one. A caller that already has
	// a stable identifier (a request ID) uses it so the run can be found by it.
	ID string
	// Guard runs in the admission transaction, under the workspace write lock
	// and before any money is held, for a run that is about to be created. It
	// is where a caller rechecks what must still be true when capacity is
	// consumed (approval, source consent, how many runs are active). An error
	// refuses the run and nothing is written. It is not called for a repeat of
	// a request that already created its run.
	Guard func(ctx context.Context, q database.Queries) error
}

// Admit checks the plan and the budget, then records the run, its hold and
// the job that drives it in one transaction. Either all three exist or none
// does. created is false when the key already named this plan.
func (o *Orchestrator) Admit(ctx context.Context, r Request) (order Order, created bool, err error) {
	if r.Key == "" || len(r.Key) > 200 || !plainName(r.Key) {
		return Order{}, false, errors.New("request key is required")
	}
	hold, err := r.Plan.Check()
	if err != nil {
		return Order{}, false, err
	}
	digest, err := r.Plan.Digest()
	if err != nil {
		return Order{}, false, err
	}
	planJSON, err := json.Marshal(r.Plan)
	if err != nil {
		return Order{}, false, err
	}
	id := r.ID
	if id == "" {
		if id, err = newID(); err != nil {
			return Order{}, false, err
		}
	} else if len(id) != 32 || strings.Trim(id, "0123456789abcdef") != "" {
		return Order{}, false, errors.New("run id must be 32 lowercase hex digits")
	}
	by := r.By
	if by == "" {
		by = actor
	}
	err = o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		existing, err := scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE request_key = $1`, r.Key))
		switch {
		case err == nil:
			if existing.Digest != digest {
				return ErrKeyReused
			}
			order, created = existing, false
			// A run whose driver was lost in a crash gets one now.
			if !existing.Phase.Terminal() && existing.Phase != Attention {
				return driver(ctx, q, existing.ID, existing.DriveEpoch)
			}
			return nil
		case !errors.Is(err, pgx.ErrNoRows):
			return err
		}
		// Admission is under the workspace write lock, so concurrent requests
		// see each other's holds.
		if r.Guard != nil {
			if err := r.Guard(ctx, q); err != nil {
				return err
			}
		}
		allowance, err := o.Budget.ArchiveAllowance(ctx, q, r.Plan.ArchiveBytes)
		if err != nil {
			return err
		}
		if r.Plan.ArchiveBytes != ArchiveLimit(o.Archiver) || r.Plan.ArchiveReserveMicro != allowance {
			return ErrChanged
		}
		if err := o.Budget.RequireFunds(ctx, q, map[string]int64{r.Plan.Project: hold}, r.Plan.ArchiveBytes); err != nil {
			return err
		}
		order, err = scanOrder(q.QueryRow(ctx, `
			INSERT INTO run_orders (id, request_key, plan_digest, plan, project, deadline)
			VALUES ($1, $2, $3, $4, $5, clock_timestamp() + make_interval(secs => $6))
			RETURNING `+orderColumns, id, r.Key, digest, planJSON, r.Plan.Project, float64(r.Plan.DeadlineSeconds)))
		if err != nil {
			return err
		}
		if _, err := q.Exec(ctx, `
			INSERT INTO managed_compute_holds (run_id, stage, reserved_micro, held_micro, charge_micro, revision)
			VALUES ($1, $2, $3, $3, NULL, 0)`, id, Stage, hold); err != nil {
			return err
		}
		// Both operators require a storage record for every training hold,
		// including runs configured to store zero bytes.
		if _, err := q.Exec(ctx, `
			INSERT INTO managed_archive_holds (run_id, project, bytes, verified)
			VALUES ($1, $2, $3, 0)`, id, r.Plan.Project, r.Plan.ArchiveBytes); err != nil {
			return err
		}
		if err := event(ctx, q, id, "submitted", by, map[string]any{
			"digest": digest, "reserved_usd": budget.Dollars(hold), "archive_bytes": r.Plan.ArchiveBytes,
		}); err != nil {
			return err
		}
		created = true
		return driver(ctx, q, id, 0)
	})
	return order, created, err
}

// Lookup returns the run a request key created, if there is one.
func (o *Orchestrator) Lookup(ctx context.Context, key string) (order Order, found bool, err error) {
	err = o.DB.Read(ctx, o.Schema, func(q database.Queries) error {
		var rerr error
		order, rerr = scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE request_key = $1`, key))
		if errors.Is(rerr, pgx.ErrNoRows) {
			return nil
		}
		found = rerr == nil
		return rerr
	})
	return order, found, err
}

// Get returns one run.
func (o *Orchestrator) Get(ctx context.Context, id string) (order Order, err error) {
	err = o.DB.Read(ctx, o.Schema, func(q database.Queries) error {
		order, err = scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE id = $1`, id))
		return err
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return Order{}, ErrNotFound
	}
	return order, err
}

// Cancel asks a run to stop. It changes nothing a worker is doing: the run's
// driver sees the request at its next step, stops provider work, confirms
// cleanup, and then ends the run as stopped. Asking again changes nothing. A
// run in attention is sent back to cleanup.
func (o *Orchestrator) Cancel(ctx context.Context, id, reason, by string) (order Order, err error) {
	if reason == "" {
		reason = "Stopped on request"
	}
	if len(reason) > 500 || !plainName(reason) {
		return Order{}, errors.New("reason must be plain text of at most 500 characters")
	}
	if by == "" {
		by = actor
	}
	err = o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		current, err := scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE id = $1 FOR UPDATE`, id))
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrNotFound
		}
		if err != nil {
			return err
		}
		order = current
		if current.Phase.Terminal() || current.StopRequestedAt != nil && current.Phase != Attention {
			return nil
		}
		next := current.Phase
		if current.Phase == Attention {
			next = Stopping
		}
		order, err = scanOrder(q.QueryRow(ctx, `
			UPDATE run_orders SET
				stop_requested_at = COALESCE(stop_requested_at, clock_timestamp()),
				stop_reason = COALESCE(stop_reason, $3),
				stop_final = COALESCE(stop_final, 'stopped'),
				phase = $4, revision = revision + 1, updated_at = clock_timestamp()
			WHERE id = $1 AND revision = $2
			RETURNING `+orderColumns, id, current.Revision, reason, string(next)))
		if err != nil {
			return err
		}
		if err := event(ctx, q, id, "stop_requested", by, map[string]any{"reason": reason}); err != nil {
			return err
		}
		return driver(ctx, q, id, order.DriveEpoch)
	})
	return order, err
}

// Resume gives every run that has no live driver a new one. Run it when the
// operator starts, and now and then after: a run is never lost, but a driver
// that spent its attempts waiting on a provider stays idle until then. It
// returns how many runs got a driver. Runs in attention wait for Cancel.
func (o *Orchestrator) Resume(ctx context.Context) (restarted int, err error) {
	var ids []string
	err = o.DB.Read(ctx, o.Schema, func(q database.Queries) error {
		rows, err := q.Query(ctx, `SELECT id FROM run_orders WHERE phase NOT IN ('stopped','failed','artifact_ready','attention') ORDER BY created_at`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var id string
			if err := rows.Scan(&id); err != nil {
				return err
			}
			ids = append(ids, id)
		}
		return rows.Err()
	})
	if err != nil {
		return 0, err
	}
	for _, id := range ids {
		err := o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
			current, err := scanOrder(q.QueryRow(ctx, `SELECT `+orderColumns+` FROM run_orders WHERE id = $1 FOR UPDATE`, id))
			if err != nil || current.Phase.Terminal() || current.Phase == Attention {
				return err
			}
			before := current.DriveEpoch
			if err := driver(ctx, q, id, before); err != nil {
				return err
			}
			var after int
			if err := q.QueryRow(ctx, `SELECT drive_epoch FROM run_orders WHERE id = $1`, id).Scan(&after); err != nil {
				return err
			}
			if after != before {
				restarted++
			}
			return nil
		})
		if err != nil {
			return restarted, err
		}
	}
	return restarted, nil
}

// fence confirms the job claim still owns the run. A worker whose lease moved
// to another worker fails here and writes nothing.
func fence(ctx context.Context, q database.Queries, c jobs.Claim) error {
	var one int
	err := q.QueryRow(ctx, `
		SELECT 1 FROM jobs WHERE id = $1 AND state = 'running' AND generation = $2 AND claimed_by = $3
		FOR SHARE`, c.JobID, c.Generation, c.Worker).Scan(&one)
	if errors.Is(err, pgx.ErrNoRows) {
		return jobs.ErrStaleClaim
	}
	return err
}

// move changes a run's phase if it is still at the revision that was read and
// the move is legal. patch is merged into the result. It runs in the caller's
// transaction, so it can share it with the writes that belong to the move.
func move(ctx context.Context, q database.Queries, from Order, to Phase, patch map[string]any, set string, args ...any) (Order, error) {
	if !allowed(from.Phase, to) {
		return Order{}, fmt.Errorf("a run cannot go from %s to %s", from.Phase, to)
	}
	if patch == nil {
		patch = map[string]any{}
	}
	merged, err := json.Marshal(patch)
	if err != nil {
		return Order{}, err
	}
	finished := ""
	if to.Terminal() {
		finished = ", finished_at = clock_timestamp()"
	}
	if set != "" {
		set = ", " + set
	}
	next, err := scanOrder(q.QueryRow(ctx, `
		UPDATE run_orders SET phase = $3, revision = revision + 1, updated_at = clock_timestamp(),
			result = result || $4::jsonb`+finished+set+`
		WHERE id = $1 AND revision = $2
		RETURNING `+orderColumns, append([]any{from.ID, from.Revision, string(to), string(merged)}, args...)...))
	if errors.Is(err, pgx.ErrNoRows) {
		return Order{}, ErrChanged
	}
	if err != nil {
		return Order{}, err
	}
	detail := map[string]any{"from": from.Phase, "to": to}
	for k, v := range patch {
		if k == "reason" {
			detail[k] = v
		}
	}
	return next, event(ctx, q, from.ID, "phase_changed", actor, detail)
}

// transition is move in its own fenced transaction.
func (o *Orchestrator) transition(ctx context.Context, c jobs.Claim, from Order, to Phase, patch map[string]any, set string, args ...any) (next Order, err error) {
	err = o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		if err := fence(ctx, q, c); err != nil {
			return err
		}
		next, err = move(ctx, q, from, to, patch, set, args...)
		return err
	})
	return next, err
}

// settle records a run's compute charge: the one conditional update that
// turns the hold into a charge, and its audit event. The update names the
// revision it read and a hold that is still held, so a second settlement of
// the same run changes nothing and fails with ErrSettled. The run must be over
// with its resources confirmed gone, as in the Python reconcile_in.
func settle(ctx context.Context, q database.Queries, id string, revision, charge int64, evidence, by string) error {
	if evidence = strings.TrimSpace(evidence); evidence == "" || len(evidence) > 1000 {
		return errors.New("a charge needs billing evidence of at most 1000 characters")
	}
	if charge < 0 || charge > maxHoldMicro {
		return errors.New("a charge must be between 0 and 1000000 USD")
	}
	var phase string
	var cleaned bool
	err := q.QueryRow(ctx, `SELECT phase, COALESCE((result ->> 'cleanup_complete')::boolean, false) FROM run_orders WHERE id = $1`, id).Scan(&phase, &cleaned)
	if errors.Is(err, pgx.ErrNoRows) {
		return ErrNotFound
	}
	if err != nil {
		return err
	}
	if !Phase(phase).Terminal() || !cleaned {
		return fmt.Errorf("%w: confirm resource cleanup first", ErrNotSettleable)
	}
	tag, err := q.Exec(ctx, `
		UPDATE managed_compute_holds SET held_micro = 0, charge_micro = $4, revision = revision + 1
		WHERE run_id = $1 AND stage = $2 AND revision = $3 AND held_micro > 0 AND charge_micro IS NULL`,
		id, Stage, revision, charge)
	if err != nil {
		return err
	}
	if tag.RowsAffected() != 1 {
		var settled bool
		if err := q.QueryRow(ctx, `SELECT charge_micro IS NOT NULL FROM managed_compute_holds WHERE run_id = $1 AND stage = $2`, id, Stage).Scan(&settled); err != nil && !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		if settled {
			return ErrSettled
		}
		return ErrChanged
	}
	return event(ctx, q, id, "charge_reconciled", by, map[string]any{
		"stage": Stage, "charge_usd": budget.Dollars(charge), "evidence_ref": evidence,
	})
}

// holdRevision reads the revision of the run's hold.
func holdRevision(ctx context.Context, q database.Queries, id string) (int64, error) {
	var rev int64
	err := q.QueryRow(ctx, `SELECT revision FROM managed_compute_holds WHERE run_id = $1 AND stage = $2`, id, Stage).Scan(&rev)
	return rev, err
}

// Reconcile records the measured charge of a finished run, once. Provider
// usage and token estimates are not billing; call it with the evidence of the
// provider's invoice. A run that is not over, or whose resources are not
// confirmed gone, is refused, and so is a second charge.
func (o *Orchestrator) Reconcile(ctx context.Context, id string, charge int64, evidence, by string) error {
	if by == "" {
		by = actor
	}
	return o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		rev, err := holdRevision(ctx, q, id)
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrNotFound
		}
		if err != nil {
			return err
		}
		return settle(ctx, q, id, rev, charge, evidence, by)
	})
}
