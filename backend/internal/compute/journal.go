package compute

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// OpState is where a journaled operation is.
type OpState string

const (
	OpPending     OpState = "pending"     // nothing sent to the provider yet
	OpDispatching OpState = "dispatching" // a create may have reached the provider
	OpRejected    OpState = "rejected"    // the provider refused the create
	OpObserved    OpState = "observed"    // the resource was seen and its receipt saved
	OpRemoving    OpState = "removing"    // shutdown started; nothing new is created
	OpRemoved     OpState = "removed"     // the provider confirmed the resource is gone
)

// Op is one row of compute_operations.
type Op struct {
	Contract   Contract
	Digest     string
	State      OpState
	Dispatched bool
	Attempts   int
	RetryAt    *time.Time
	Receipt    *Receipt
	LastError  string
	// Now is the database clock when the row was read. Deadlines and retry
	// times are compared with it, never with the worker's clock.
	Now time.Time
}

// ErrNoOperation means the run has no such operation.
var ErrNoOperation = errors.New("compute operation not found")

// Journal reads and writes the compute_operations table of one workspace schema.
type Journal struct {
	db     *database.DB
	schema string
}

func NewJournal(db *database.DB, schema string) *Journal { return &Journal{db, schema} }

const opColumns = `contract, digest, state, dispatched, attempts, retry_at, receipt,
	COALESCE(last_error, ''), clock_timestamp()`

func scanOp(row pgx.Row) (Op, error) {
	var o Op
	var contract, receipt []byte
	var state string
	if err := row.Scan(&contract, &o.Digest, &state, &o.Dispatched, &o.Attempts, &o.RetryAt, &receipt, &o.LastError, &o.Now); err != nil {
		return Op{}, err
	}
	o.State = OpState(state)
	if err := json.Unmarshal(contract, &o.Contract); err != nil {
		return Op{}, err
	}
	if len(receipt) > 0 {
		o.Receipt = new(Receipt)
		if err := json.Unmarshal(receipt, o.Receipt); err != nil {
			return Op{}, err
		}
	}
	return o, nil
}

func clipError(s string) string {
	s = strings.ToValidUTF8(s, "")
	if len(s) > 2000 {
		s = strings.ToValidUTF8(s[:2000], "")
	}
	return s
}

// Stop records that a run is shutting down. From then on Begin refuses every
// operation of the run, including ones that were never recorded.
func (j *Journal) Stop(ctx context.Context, runID string) error {
	return j.db.Write(ctx, j.schema, func(q database.Queries) error {
		_, err := q.Exec(ctx, `INSERT INTO compute_run_stops (run_id) VALUES ($1) ON CONFLICT DO NOTHING`, runID)
		return err
	})
}

// Begin records the intent to create a resource, or returns the operation that
// is already recorded for the same run, kind and name. A recorded operation
// with a different contract digest is refused, and so is any operation of a run
// that was stopped.
func (j *Journal) Begin(ctx context.Context, c Contract) (op Op, err error) {
	if err := c.validate(); err != nil {
		return Op{}, err
	}
	canonical, err := c.canonical()
	if err != nil {
		return Op{}, err
	}
	digest := c.Digest()
	err = j.db.Write(ctx, j.schema, func(q database.Queries) error {
		var stopped bool
		if err := q.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM compute_run_stops WHERE run_id = $1)`, c.RunID).Scan(&stopped); err != nil {
			return err
		}
		if stopped {
			return ErrStopped
		}
		if _, err := q.Exec(ctx, `
			INSERT INTO compute_operations (run_id, name, target, role, kind, digest, contract, deadline)
			VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
			ON CONFLICT (run_id, kind, name) DO NOTHING`,
			c.RunID, c.Name, string(c.Target), string(c.Role), c.Kind, digest, canonical, c.Deadline); err != nil {
			return err
		}
		op, err = scanOp(q.QueryRow(ctx, `SELECT `+opColumns+` FROM compute_operations WHERE run_id = $1 AND kind = $2 AND name = $3`, c.RunID, c.Kind, c.Name))
		return err
	})
	if err != nil {
		return Op{}, err
	}
	if op.Digest != digest {
		return Op{}, ErrContractChanged
	}
	return op, nil
}

type opKey struct{ run, kind, name string }

func keyOf(c Contract) opKey { return opKey{c.RunID, c.Kind, c.Name} }

// transition runs one conditional update. It returns false when the operation
// was not in one of the from states, which is how a stop that raced with a
// create is noticed. Extra arguments start at $5.
func (j *Journal) transition(ctx context.Context, k opKey, from []OpState, set string, args ...any) (bool, error) {
	states := make([]string, len(from))
	for i, s := range from {
		states[i] = string(s)
	}
	var ok bool
	err := j.db.Write(ctx, j.schema, func(q database.Queries) error {
		tag, err := q.Exec(ctx, `
			UPDATE compute_operations SET `+set+`, updated_at = clock_timestamp()
			WHERE run_id = $1 AND kind = $2 AND name = $3 AND state = ANY($4)`,
			append([]any{k.run, k.kind, k.name, states}, args...)...)
		ok = err == nil && tag.RowsAffected() == 1
		return err
	})
	return ok, err
}

// Dispatching commits the intent to create, before the provider is called.
// It is the only way to start a create. The deadline and the run's stop are
// checked in the same statement, against the database clock: a slow lookup
// before it cannot carry an allocation past the deadline, and a run that is
// shutting down never starts one.
func (j *Journal) Dispatching(ctx context.Context, c Contract) error {
	k := keyOf(c)
	var ok bool
	err := j.db.Write(ctx, j.schema, func(q database.Queries) error {
		tag, err := q.Exec(ctx, `
			UPDATE compute_operations SET
				state = 'dispatching', dispatched = true, attempts = attempts + 1,
				retry_at = NULL, last_error = NULL, updated_at = clock_timestamp()
			WHERE run_id = $1 AND kind = $2 AND name = $3 AND state IN ('pending', 'rejected')
				AND deadline > clock_timestamp()
				AND NOT EXISTS (SELECT 1 FROM compute_run_stops WHERE run_id = $1)`,
			k.run, k.kind, k.name)
		ok = err == nil && tag.RowsAffected() == 1
		return err
	})
	if err != nil || ok {
		return err
	}
	// Refused: find out why.
	var stopped bool
	err = j.db.Read(ctx, j.schema, func(q database.Queries) error {
		return q.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM compute_run_stops WHERE run_id = $1)`, k.run).Scan(&stopped)
	})
	if err != nil {
		return err
	}
	op, err := j.Get(ctx, k.run, k.kind, k.name)
	if err != nil {
		return err
	}
	switch {
	case stopped || op.State == OpRemoving || op.State == OpRemoved:
		return ErrStopped
	case op.State == OpPending || op.State == OpRejected:
		return ErrDeadline
	}
	return fmt.Errorf("%w: another worker is already creating this resource", ErrOutcomeUnknown)
}

// Rejected records a definitive refusal: nothing was created. retryAfter nil
// means retrying cannot help.
func (j *Journal) Rejected(ctx context.Context, c Contract, retryAfter *time.Duration, cause error) error {
	var secs *float64
	if retryAfter != nil {
		s := retryAfter.Seconds()
		secs = &s
	}
	_, err := j.transition(ctx, keyOf(c), []OpState{OpDispatching},
		`state = 'rejected', dispatched = false,
		 retry_at = CASE WHEN $5::float8 IS NULL THEN NULL ELSE clock_timestamp() + make_interval(secs => $5::float8) END,
		 last_error = $6`, secs, clipError(cause.Error()))
	return err
}

// Observed saves the receipt of a resource that was seen. It reports false when
// the run started shutting down in the meantime; the caller then owns cleanup.
func (j *Journal) Observed(ctx context.Context, c Contract, r Receipt) (bool, error) {
	b, err := json.Marshal(r)
	if err != nil {
		return false, err
	}
	return j.transition(ctx, keyOf(c), []OpState{OpPending, OpDispatching, OpRejected, OpObserved},
		`state = 'observed', dispatched = true, receipt = $5, retry_at = NULL, last_error = NULL`, b)
}

// Failed records why an operation could not continue, without changing its state.
func (j *Journal) Failed(ctx context.Context, c Contract, cause error) error {
	_, err := j.transition(ctx, keyOf(c), []OpState{OpPending, OpDispatching, OpRejected, OpObserved, OpRemoving},
		`last_error = $5`, clipError(cause.Error()))
	return err
}

// Removing marks an operation for removal. From here nothing is created for it.
func (j *Journal) Removing(ctx context.Context, c Contract) error {
	_, err := j.transition(ctx, keyOf(c), []OpState{OpPending, OpDispatching, OpRejected, OpObserved}, `state = 'removing'`)
	return err
}

// RecordReceipt saves a receipt found during removal without leaving 'removing'.
func (j *Journal) RecordReceipt(ctx context.Context, c Contract, r Receipt) error {
	b, err := json.Marshal(r)
	if err != nil {
		return err
	}
	_, err = j.transition(ctx, keyOf(c), []OpState{OpRemoving}, `receipt = $5, dispatched = true`, b)
	return err
}

// Removed records that the provider confirmed the resource is gone.
func (j *Journal) Removed(ctx context.Context, c Contract) error {
	_, err := j.transition(ctx, keyOf(c), []OpState{OpRemoving}, `state = 'removed', removed_at = clock_timestamp()`)
	return err
}

// Get returns one operation.
func (j *Journal) Get(ctx context.Context, runID, kind, name string) (op Op, err error) {
	err = j.db.Read(ctx, j.schema, func(q database.Queries) error {
		op, err = scanOp(q.QueryRow(ctx, `SELECT `+opColumns+` FROM compute_operations WHERE run_id = $1 AND kind = $2 AND name = $3`, runID, kind, name))
		return err
	})
	if errors.Is(err, pgx.ErrNoRows) {
		err = ErrNoOperation
	}
	return op, err
}

// Open returns the operations of a run that are not removed, newest first, the
// order in which they should be torn down.
func (j *Journal) Open(ctx context.Context, runID string) (ops []Op, err error) {
	err = j.db.Read(ctx, j.schema, func(q database.Queries) error {
		ops = ops[:0]
		rows, err := q.Query(ctx, `SELECT `+opColumns+` FROM compute_operations
			WHERE run_id = $1 AND state <> 'removed' ORDER BY seq DESC`, runID)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			op, err := scanOp(rows)
			if err != nil {
				return err
			}
			ops = append(ops, op)
		}
		return rows.Err()
	})
	return ops, err
}
