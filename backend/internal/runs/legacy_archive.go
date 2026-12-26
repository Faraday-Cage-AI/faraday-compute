package runs

import (
	"context"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

// A sealed pre-upgrade plan did not specify storage. Only its original
// submission event can distinguish it from a new, explicitly unarchived run.
// Preserve its digest and never rewrite historical or terminal orders.
func (o *Orchestrator) legacyArchive(ctx context.Context, c jobs.Claim, ord Order, limit int64) (bool, error) {
	if ord.Plan.ArchiveBytes != 0 || limit <= 0 || limit > 64<<30 {
		return false, nil
	}
	var legacy bool
	err := o.DB.Write(ctx, o.Schema, func(q database.Queries) error {
		if err := fence(ctx, q, c); err != nil {
			return err
		}
		cur, err := lock(ctx, q, ord.ID)
		if err != nil {
			return err
		}
		if cur.Revision != ord.Revision || cur.Phase != ord.Phase || cur.StopRequestedAt != nil {
			return ErrChanged
		}
		if err := q.QueryRow(ctx, `SELECT EXISTS (
			SELECT 1 FROM managed_events WHERE run_id=$1 AND action='submitted'
			AND detail::jsonb->>'digest'=$2 AND NOT (detail::jsonb ? 'archive_bytes')
		)`, cur.ID, cur.Digest).Scan(&legacy); err != nil {
			return err
		}
		// A completed upload needs only a read-back. During verification
		// defer any new reservation to the worker's pre-write guard.
		if !legacy || cur.Phase != Staging {
			return nil
		}
		return o.reserveLegacyArchive(ctx, q, cur, limit)
	})
	return legacy, err
}

// Under the workspace lock, temporarily account for this missing row before
// checking the additional bytes. Any failed cap check rolls back the insert.
func (o *Orchestrator) reserveLegacyArchive(ctx context.Context, q database.Queries, ord Order, limit int64) error {
	tag, err := q.Exec(ctx, `INSERT INTO managed_archive_holds (run_id,project,bytes,verified)
		VALUES ($1,$2,0,0) ON CONFLICT(run_id) DO NOTHING`, ord.ID, ord.Plan.Project)
	if err != nil {
		return err
	}
	if tag.RowsAffected() == 0 {
		var matches bool
		if err := q.QueryRow(ctx, `SELECT EXISTS (SELECT 1 FROM managed_archive_holds
			WHERE run_id=$1 AND project=$2 AND bytes=$3 AND verified=0)`, ord.ID, ord.Plan.Project, limit).Scan(&matches); err != nil {
			return err
		}
		if !matches {
			return ErrChanged
		}
		return nil
	}
	if err := o.Budget.RequireFunds(ctx, q, map[string]int64{ord.Plan.Project: 0}, limit); err != nil {
		return err
	}
	if _, err := q.Exec(ctx, `UPDATE managed_archive_holds SET bytes=$2 WHERE run_id=$1`, ord.ID, limit); err != nil {
		return err
	}
	return event(ctx, q, ord.ID, "archive_reserved", actor, map[string]any{"bytes": limit})
}
