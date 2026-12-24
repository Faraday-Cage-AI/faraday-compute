package main

import (
	"context"
	"errors"
	"log/slog"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

const (
	retentionBatch    = 100
	retentionInterval = 60 * time.Second
	retentionBacklog  = 250 * time.Millisecond
)

var errRetention = errors.New("Trace cleanup could not finish; check operator storage and logs")

// retention is one workspace's cleanup state: the same status fields the
// Python worker reports, driven by a goroutine instead of a thread.
type retention struct {
	schema, tenant string
	interval       time.Duration

	sweeping sync.Mutex
	mu       sync.Mutex
	running  bool
	busy     bool
	started  any
	attempt  any
	next     any
	failure  string
	failures int
	begun    time.Time
	finished time.Time
}

func (a *api) retention(ws workspace) *retention {
	a.retentionMu.Lock()
	defer a.retentionMu.Unlock()
	if a.retentions == nil {
		a.retentions = map[string]*retention{}
	}
	r := a.retentions[ws.schema]
	if r == nil {
		r = &retention{schema: ws.schema, tenant: ws.tenant, interval: retentionInterval}
		a.retentions[ws.schema] = r
	}
	return r
}

func retentionInbox(ctx context.Context, q database.Queries) (object, error) {
	at := timestamp(time.Now())
	rows, err := traceRows(ctx, q, `SELECT COUNT(*) AS total,
 COUNT(*) FILTER (WHERE status='expired') AS expired,
 COUNT(*) FILTER (WHERE status='revoked') AS withdrawn,
 COUNT(*) FILTER (WHERE expires_at<=$1 AND status NOT IN ('expired','revoked')) AS due,
 MIN(CASE WHEN expires_at<=$1 AND status NOT IN ('expired','revoked') THEN expires_at END) AS oldest_due_at
 FROM traces`, at)
	if err != nil || len(rows) == 0 {
		return nil, err
	}
	return rows[0], nil
}

// purge removes up to limit expired traces and records the check.
func (r *retention) purge(ctx context.Context, db *database.DB, actor string) (object, error) {
	var out object
	err := db.Write(ctx, r.schema, func(q database.Queries) error {
		if err := checkTraceState(ctx, q, r.tenant); err != nil {
			return err
		}
		removedCount, err := expireTraces(ctx, q, retentionBatch, actor)
		if err != nil {
			return err
		}
		checked := timestamp(time.Now())
		if _, err := q.Exec(ctx, `INSERT INTO trace_retention_state(id,checked_at,removed,actor) VALUES(1,$1,$2,$3)
ON CONFLICT(id) DO UPDATE SET checked_at=excluded.checked_at,removed=excluded.removed,actor=excluded.actor`, checked, removedCount, actor); err != nil {
			return err
		}
		inbox, err := retentionInbox(ctx, q)
		if err != nil {
			return err
		}
		out = object{"checked_at": checked, "status": "expired_content_removed", "removed": removedCount, "remaining": inbox["due"]}
		return nil
	})
	return out, err
}

// sweep runs one cleanup batch. Concurrent sweeps are refused, not queued.
func (r *retention) sweep(ctx context.Context, db *database.DB, actor string) (object, error) {
	if !r.sweeping.TryLock() {
		return nil, traceConflict("Trace cleanup is already running; refresh its status shortly")
	}
	defer r.sweeping.Unlock()
	r.mu.Lock()
	r.busy, r.attempt, r.begun = true, timestamp(time.Now()), time.Now()
	r.mu.Unlock()
	out, err := r.purge(ctx, db, actor)
	r.mu.Lock()
	defer r.mu.Unlock()
	r.busy, r.finished = false, time.Now()
	if err != nil {
		var conflict traceConflict
		code := "storage_unavailable"
		if errors.As(err, &conflict) {
			code = "cleanup_failed"
		}
		r.failure = code
		r.failures++
		// The error text can carry paths or captured content, so log only the code.
		slog.Warn("Trace retention check failed; a retry will be scheduled", "code", code)
		return nil, errRetention
	}
	r.failure = ""
	return out, nil
}

func (r *retention) start(ctx context.Context, db *database.DB) {
	r.mu.Lock()
	if r.running {
		r.mu.Unlock()
		return
	}
	r.running, r.started = true, timestamp(time.Now())
	r.begun, r.finished, r.failure, r.next = time.Time{}, time.Time{}, "", nil
	r.mu.Unlock()
	go func() {
		defer func() {
			r.mu.Lock()
			r.running = false
			r.mu.Unlock()
		}()
		for ctx.Err() == nil {
			delay := r.interval
			if out, err := r.sweep(ctx, db, "retention-worker"); err == nil {
				if remaining, _ := out["remaining"].(int64); remaining > 0 {
					delay = retentionBacklog
				}
			}
			r.mu.Lock()
			r.next = timestamp(time.Now().Add(delay))
			r.mu.Unlock()
			select {
			case <-ctx.Done():
			case <-time.After(delay):
			}
		}
	}()
}

// startRetention cleans up every workspace in the background, including those
// created after startup.
func (a *api) startRetention(ctx context.Context) {
	if a.db == nil {
		return
	}
	go func() {
		for {
			spaces := []workspace{{"home", a.rootSchema, a.tenant}}
			var ids []string
			err := a.db.Read(ctx, "control", func(q database.Queries) error {
				rows, err := q.Query(ctx, "SELECT id FROM workspaces ORDER BY id")
				if err != nil {
					return err
				}
				ids, err = pgx.CollectRows(rows, pgx.RowTo[string])
				return err
			})
			if err == nil {
				for _, id := range ids {
					spaces = append(spaces, workspace{id, strings.Replace(id, "-", "_", 1), id})
				}
			}
			for _, ws := range spaces {
				a.retention(ws).start(ctx, a.db)
			}
			select {
			case <-ctx.Done():
				return
			case <-time.After(30 * time.Second):
			}
		}
	}()
}

func (r *retention) status(ctx context.Context, db *database.DB) object {
	var evidence object
	available := true
	err := db.Read(ctx, r.schema, func(q database.Queries) error {
		inbox, err := retentionInbox(ctx, q)
		if err != nil {
			return err
		}
		last, err := traceRows(ctx, q, "SELECT checked_at,removed,actor FROM trace_retention_state WHERE id=1")
		if err != nil {
			return err
		}
		var cleanup any
		if len(last) > 0 {
			cleanup = last[0]
		}
		evidence = object{"inbox": inbox, "last_cleanup": cleanup}
		return nil
	})
	if err != nil {
		evidence, available = object{"inbox": nil, "last_cleanup": nil}, false
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	progress := r.finished
	if progress.IsZero() {
		progress = r.begun
	}
	overdue := !progress.IsZero() && time.Since(progress) > 2*r.interval+5*time.Second
	state := "waiting"
	switch {
	case !r.running:
		state = "stopped"
	case !available || r.failure != "" || overdue:
		state = "attention"
	case r.busy:
		state = "checking"
	case r.finished.IsZero():
		state = "starting"
	case dueCount(evidence) > 0:
		state = "catching_up"
	}
	var next, failure any
	if r.running {
		next = r.next
	}
	if r.failure != "" {
		failure = r.failure
	}
	out := object{
		"state": state, "running": r.running, "storage_available": available,
		"interval_seconds": int(r.interval / time.Second), "batch_size": retentionBatch,
		"started_at": r.started, "last_attempt_at": r.attempt, "next_run_at": next,
		"last_error": failure, "failed_runs": r.failures,
	}
	for key, value := range evidence {
		out[key] = value
	}
	return out
}

func (a *api) retentionStatus(w http.ResponseWriter, r *http.Request, ws workspace) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	respond(w, 200, a.retention(ws).status(r.Context(), a.db))
}

func (a *api) retentionCheck(w http.ResponseWriter, r *http.Request, ws workspace, p principal) {
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return
	}
	out, err := a.retention(ws).sweep(r.Context(), a.db, actorOf(p))
	if errors.Is(err, errRetention) {
		w.Header().Set("Retry-After", "60")
		reject(w, 503, err.Error())
		return
	}
	traceResult(w, 200, out, err)
}

func dueCount(evidence object) int64 {
	inbox, _ := evidence["inbox"].(object)
	due, _ := inbox["due"].(int64)
	return due
}
