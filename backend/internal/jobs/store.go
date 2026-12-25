// Package jobs keeps durable work in Postgres. A worker owns a job only while
// it holds a claim, and every claim has a new generation. Everything that
// changes a claimed job (heartbeat, result, failure, release) must name the
// generation and worker it claimed, so a worker that was presumed dead cannot
// change a job that was handed to someone else.
//
// A claim is current while the job is running, its generation is the one
// claimed and its worker is the one that claimed it. Lease expiry makes a
// running job eligible for recovery but is not part of that rule: a worker that
// pauses past its lease may still finish if nobody has recovered the job yet,
// and loses cleanly once somebody has. Recovery and claiming run in the
// schema's write transaction, so the two cannot interleave.
//
// Lease and backoff times come from the database clock, never from a worker.
package jobs

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

type State string

const (
	Queued    State = "queued"
	Running   State = "running"
	Succeeded State = "succeeded"
	Failed    State = "failed"
	Canceled  State = "canceled"
)

func (s State) Finished() bool { return s == Succeeded || s == Failed || s == Canceled }

var (
	// ErrStaleClaim means the claim is no longer current: the job finished, was
	// recovered, or was claimed again. The caller must stop and write nothing.
	ErrStaleClaim = errors.New("job claim is no longer current")
	ErrNotFound   = errors.New("job not found")
)

const maxErrorText = 2000

// Job is one row of the jobs table.
type Job struct {
	ID                string
	Kind              string
	DedupeKey         *string
	Payload           json.RawMessage
	State             State
	Generation        int64
	Attempts          int
	MaxAttempts       int
	RunAfter          time.Time
	ClaimedBy         *string
	LeaseExpiresAt    *time.Time
	CancelRequestedAt *time.Time
	Result            json.RawMessage
	LastError         *string
	CreatedAt         time.Time
	UpdatedAt         time.Time
	FinishedAt        *time.Time
}

// Claim is what a worker holds while it works on a job.
type Claim struct {
	JobID          string
	Kind           string
	Payload        json.RawMessage
	Worker         string
	Generation     int64
	Attempt        int
	MaxAttempts    int
	LeaseExpiresAt time.Time
}

// Lease is the answer to a heartbeat.
type Lease struct {
	ExpiresAt       time.Time
	CancelRequested bool
}

// NewJob describes work to enqueue. A zero MaxAttempts means three.
type NewJob struct {
	ID          string
	Kind        string
	Payload     json.RawMessage
	DedupeKey   string
	MaxAttempts int
	Delay       time.Duration
}

// Store reads and writes the jobs table of one workspace schema.
type Store struct {
	db     *database.DB
	schema string
}

func NewStore(db *database.DB, schema string) *Store { return &Store{db, schema} }

const jobColumns = `id, kind, dedupe_key, payload, state, generation, attempts, max_attempts,
	run_after, claimed_by, lease_expires_at, cancel_requested_at, result, last_error,
	created_at, updated_at, finished_at`

func scanJob(row pgx.Row) (Job, error) {
	var j Job
	var state string
	var payload, result []byte
	err := row.Scan(&j.ID, &j.Kind, &j.DedupeKey, &payload, &state, &j.Generation, &j.Attempts, &j.MaxAttempts,
		&j.RunAfter, &j.ClaimedBy, &j.LeaseExpiresAt, &j.CancelRequestedAt, &result, &j.LastError,
		&j.CreatedAt, &j.UpdatedAt, &j.FinishedAt)
	j.State, j.Payload, j.Result = State(state), payload, result
	return j, err
}

func seconds(d time.Duration) float64 {
	if d < 0 {
		return 0
	}
	return d.Seconds()
}

func clip(s string) string {
	s = strings.ToValidUTF8(s, "")
	if len(s) > maxErrorText {
		s = strings.ToValidUTF8(s[:maxErrorText], "")
	}
	return s
}

func newID() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(b[:]), nil
}

// Enqueue adds a job. A job with the same DedupeKey is returned instead of a
// second one, with created false.
func (s *Store) Enqueue(ctx context.Context, n NewJob) (job Job, created bool, err error) {
	n, err = n.prepared()
	if err != nil {
		return Job{}, false, err
	}
	err = s.db.Write(ctx, s.schema, func(q database.Queries) error {
		var err error
		job, created, err = EnqueueIn(ctx, q, n)
		return err
	})
	return job, created, err
}

// prepared validates a NewJob and fills in its defaults.
func (n NewJob) prepared() (NewJob, error) {
	if n.Kind == "" {
		return n, errors.New("job kind is required")
	}
	if len(n.Payload) == 0 {
		n.Payload = json.RawMessage("{}")
	}
	if !json.Valid(n.Payload) {
		return n, errors.New("job payload must be a JSON object")
	}
	if n.MaxAttempts < 0 || n.Delay < 0 {
		return n, errors.New("job attempts and delay cannot be negative")
	}
	if n.MaxAttempts == 0 {
		n.MaxAttempts = 3
	}
	if n.ID == "" {
		id, err := newID()
		if err != nil {
			return n, err
		}
		n.ID = id
	}
	return n, nil
}

// EnqueueIn adds a job inside the caller's transaction, so the job exists if
// and only if the caller's own writes commit. Use it when work must be queued
// atomically with the record that needs it. The caller holds the workspace
// write lock (DB.Write). Dedupe works as for Enqueue.
func EnqueueIn(ctx context.Context, q database.Queries, n NewJob) (job Job, created bool, err error) {
	if n, err = n.prepared(); err != nil {
		return Job{}, false, err
	}
	var key *string
	if n.DedupeKey != "" {
		key = &n.DedupeKey
	}
	job, err = scanJob(q.QueryRow(ctx, `
		INSERT INTO jobs (id, kind, dedupe_key, payload, max_attempts, run_after)
		VALUES ($1, $2, $3, $4, $5, clock_timestamp() + make_interval(secs => $6))
		ON CONFLICT (dedupe_key) DO NOTHING
		RETURNING `+jobColumns, n.ID, n.Kind, key, []byte(n.Payload), n.MaxAttempts, seconds(n.Delay)))
	if err == nil {
		return job, true, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return Job{}, false, err
	}
	job, err = scanJob(q.QueryRow(ctx, `SELECT `+jobColumns+` FROM jobs WHERE dedupe_key = $1`, n.DedupeKey))
	return job, false, err
}

// Get returns one job.
func (s *Store) Get(ctx context.Context, id string) (job Job, err error) {
	err = s.db.Read(ctx, s.schema, func(q database.Queries) error {
		job, err = scanJob(q.QueryRow(ctx, `SELECT `+jobColumns+` FROM jobs WHERE id = $1`, id))
		return err
	})
	if errors.Is(err, pgx.ErrNoRows) {
		err = ErrNotFound
	}
	return job, err
}

// recover hands the jobs of workers whose lease ran out to the next claimer.
// A job with a cancel request is canceled, one with no attempts left fails, and
// the rest are queued. It reports how many jobs it moved.
func recoverExpired(ctx context.Context, q database.Queries) (int64, error) {
	tag, err := q.Exec(ctx, `
		WITH expired AS (
			SELECT id, cancel_requested_at IS NOT NULL AS cancel, attempts >= max_attempts AS exhausted
			FROM jobs
			WHERE state = 'running' AND lease_expires_at <= clock_timestamp()
			ORDER BY lease_expires_at, id
			FOR UPDATE SKIP LOCKED
		)
		UPDATE jobs j SET
			state = CASE WHEN e.cancel THEN 'canceled' WHEN e.exhausted THEN 'failed' ELSE 'queued' END,
			claimed_by = NULL,
			lease_expires_at = NULL,
			run_after = clock_timestamp(),
			last_error = CASE WHEN e.cancel THEN j.last_error ELSE 'worker lease expired' END,
			finished_at = CASE WHEN e.cancel OR e.exhausted THEN clock_timestamp() END,
			updated_at = clock_timestamp()
		FROM expired e WHERE j.id = e.id`)
	return tag.RowsAffected(), err
}

// Recover applies recovery without claiming. Claim does the same first, so
// calling this is only needed to settle jobs while no worker is polling.
func (s *Store) Recover(ctx context.Context) (n int64, err error) {
	err = s.db.Write(ctx, s.schema, func(q database.Queries) error {
		n, err = recoverExpired(ctx, q)
		return err
	})
	return n, err
}

// Claim takes the oldest runnable job of one of the kinds, or returns nil when
// there is none. It first recovers jobs whose lease ran out.
func (s *Store) Claim(ctx context.Context, worker string, kinds []string, lease time.Duration) (*Claim, error) {
	if worker == "" {
		return nil, errors.New("worker name is required")
	}
	if lease <= 0 {
		return nil, errors.New("lease must be positive")
	}
	if len(kinds) == 0 {
		return nil, nil
	}
	var claim *Claim
	err := s.db.Write(ctx, s.schema, func(q database.Queries) error {
		claim = nil
		if _, err := recoverExpired(ctx, q); err != nil {
			return err
		}
		var c Claim
		var payload []byte
		err := q.QueryRow(ctx, `
			UPDATE jobs SET
				state = 'running',
				generation = generation + 1,
				attempts = attempts + 1,
				claimed_by = $2,
				lease_expires_at = clock_timestamp() + make_interval(secs => $3),
				updated_at = clock_timestamp()
			WHERE id = (
				SELECT id FROM jobs
				WHERE state = 'queued' AND kind = ANY($1) AND run_after <= clock_timestamp()
				ORDER BY run_after, created_at, id
				LIMIT 1
				FOR UPDATE SKIP LOCKED
			)
			RETURNING id, kind, payload, claimed_by, generation, attempts, max_attempts, lease_expires_at`,
			kinds, worker, seconds(lease)).
			Scan(&c.JobID, &c.Kind, &payload, &c.Worker, &c.Generation, &c.Attempt, &c.MaxAttempts, &c.LeaseExpiresAt)
		if errors.Is(err, pgx.ErrNoRows) {
			return nil
		}
		if err != nil {
			return err
		}
		c.Payload = payload
		claim = &c
		return nil
	})
	if err != nil {
		return nil, err
	}
	return claim, nil
}

// Heartbeat extends the lease. ErrStaleClaim means the worker lost the job.
// Lease.CancelRequested asks the worker to stop; it should then call Fail.
func (s *Store) Heartbeat(ctx context.Context, c Claim, lease time.Duration) (Lease, error) {
	if lease <= 0 {
		return Lease{}, errors.New("lease must be positive")
	}
	var l Lease
	err := s.db.Write(ctx, s.schema, func(q database.Queries) error {
		return q.QueryRow(ctx, `
			UPDATE jobs SET
				lease_expires_at = clock_timestamp() + make_interval(secs => $4),
				updated_at = clock_timestamp()
			WHERE id = $1 AND state = 'running' AND generation = $2 AND claimed_by = $3
			RETURNING lease_expires_at, cancel_requested_at IS NOT NULL`,
			c.JobID, c.Generation, c.Worker, seconds(lease)).Scan(&l.ExpiresAt, &l.CancelRequested)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return Lease{}, ErrStaleClaim
	}
	return l, err
}

// Complete records the result and finishes the job. commit, when set, runs in
// the same transaction after the claim is confirmed current and before the job
// is marked finished: put the writes that publish the result there, and they
// either all happen for exactly one claim or none do. If commit fails nothing
// is written and the claim stays current, so the worker can retry or call Fail.
// A cancel request that arrives after the work is done does not discard it.
func (s *Store) Complete(ctx context.Context, c Claim, result json.RawMessage, commit func(context.Context, database.Queries) error) error {
	var res []byte
	if len(result) > 0 {
		if !json.Valid(result) {
			return errors.New("job result must be JSON")
		}
		res = result
	}
	err := s.db.Write(ctx, s.schema, func(q database.Queries) error {
		var one int
		err := q.QueryRow(ctx, `
			SELECT 1 FROM jobs
			WHERE id = $1 AND state = 'running' AND generation = $2 AND claimed_by = $3
			FOR UPDATE`, c.JobID, c.Generation, c.Worker).Scan(&one)
		if errors.Is(err, pgx.ErrNoRows) {
			return ErrStaleClaim
		}
		if err != nil {
			return err
		}
		if commit != nil {
			if err := commit(ctx, q); err != nil {
				return err
			}
		}
		_, err = q.Exec(ctx, `
			UPDATE jobs SET
				state = 'succeeded', result = $2, last_error = NULL,
				claimed_by = NULL, lease_expires_at = NULL,
				finished_at = clock_timestamp(), updated_at = clock_timestamp()
			WHERE id = $1`, c.JobID, res)
		return err
	})
	return err
}

// Fail ends a claim after an error and returns the state the job is now in.
// A retryable failure queues the job again after backoff while attempts
// remain. A job with a cancel request is canceled instead, whatever the cause.
func (s *Store) Fail(ctx context.Context, c Claim, cause string, retryable bool, backoff time.Duration) (State, error) {
	var state string
	err := s.db.Write(ctx, s.schema, func(q database.Queries) error {
		return q.QueryRow(ctx, `
			UPDATE jobs SET
				state = CASE
					WHEN cancel_requested_at IS NOT NULL THEN 'canceled'
					WHEN $4 AND attempts < max_attempts THEN 'queued'
					ELSE 'failed' END,
				last_error = $6,
				claimed_by = NULL,
				lease_expires_at = NULL,
				run_after = clock_timestamp() + make_interval(secs => $5),
				finished_at = CASE
					WHEN cancel_requested_at IS NOT NULL OR NOT ($4 AND attempts < max_attempts)
					THEN clock_timestamp() END,
				updated_at = clock_timestamp()
			WHERE id = $1 AND state = 'running' AND generation = $2 AND claimed_by = $3
			RETURNING state`,
			c.JobID, c.Generation, c.Worker, retryable, seconds(backoff), clip(cause)).Scan(&state)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return "", ErrStaleClaim
	}
	return State(state), err
}

// Release gives a claim back without counting the attempt, for a worker that is
// draining. A job with a cancel request is canceled instead.
func (s *Store) Release(ctx context.Context, c Claim) (State, error) {
	var state string
	err := s.db.Write(ctx, s.schema, func(q database.Queries) error {
		return q.QueryRow(ctx, `
			UPDATE jobs SET
				state = CASE WHEN cancel_requested_at IS NOT NULL THEN 'canceled' ELSE 'queued' END,
				attempts = attempts - 1,
				claimed_by = NULL,
				lease_expires_at = NULL,
				run_after = clock_timestamp(),
				finished_at = CASE WHEN cancel_requested_at IS NOT NULL THEN clock_timestamp() END,
				updated_at = clock_timestamp()
			WHERE id = $1 AND state = 'running' AND generation = $2 AND claimed_by = $3
			RETURNING state`, c.JobID, c.Generation, c.Worker).Scan(&state)
	})
	if errors.Is(err, pgx.ErrNoRows) {
		return "", ErrStaleClaim
	}
	return State(state), err
}

// Cancel stops a job. A queued job, or a running job whose lease has run out,
// is canceled at once. A running job with a live lease is marked, and its worker
// sees the mark at its next heartbeat. A finished job is returned unchanged.
func (s *Store) Cancel(ctx context.Context, id string) (job Job, err error) {
	err = s.db.Write(ctx, s.schema, func(q database.Queries) error {
		job, err = scanJob(q.QueryRow(ctx, `
			UPDATE jobs j SET
				cancel_requested_at = COALESCE(j.cancel_requested_at, clock_timestamp()),
				state = CASE WHEN t.dead THEN 'canceled' ELSE j.state END,
				claimed_by = CASE WHEN t.dead THEN NULL ELSE j.claimed_by END,
				lease_expires_at = CASE WHEN t.dead THEN NULL ELSE j.lease_expires_at END,
				finished_at = CASE WHEN t.dead THEN clock_timestamp() END,
				updated_at = clock_timestamp()
			FROM (
				SELECT id, state = 'queued' OR lease_expires_at <= clock_timestamp() AS dead
				FROM jobs WHERE id = $1 AND state IN ('queued', 'running') FOR UPDATE
			) t
			WHERE j.id = t.id
			RETURNING `+prefixed("j.", jobColumns), id))
		if !errors.Is(err, pgx.ErrNoRows) {
			return err
		}
		job, err = scanJob(q.QueryRow(ctx, `SELECT `+jobColumns+` FROM jobs WHERE id = $1`, id))
		return err
	})
	if errors.Is(err, pgx.ErrNoRows) {
		err = ErrNotFound
	}
	return job, err
}

func prefixed(prefix, columns string) string {
	parts := strings.Split(columns, ",")
	for i, p := range parts {
		parts[i] = prefix + strings.TrimSpace(p)
	}
	return strings.Join(parts, ", ")
}

func (c Claim) String() string {
	return fmt.Sprintf("job %s generation %d by %s", c.JobID, c.Generation, c.Worker)
}
