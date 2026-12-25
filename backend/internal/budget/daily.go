package budget

import (
	"context"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
)

// The receipt and event tables stay authoritative. inference_budget_days is a
// transactional index that triggers keep current for every writer, so a Go
// writer needs only to check that it is complete before it applies deltas.

type totals struct {
	requests, pending, missing, unknownEstimates, reviews, held, charged int64
}

// dailyReady reports whether the index covers every reservation. A truncated
// index must never create headroom: reads fall back to the raw receipts.
func dailyReady(ctx context.Context, q database.Queries) (bool, error) {
	var ready bool
	err := q.QueryRow(ctx, `SELECT (SELECT count(*) FROM inference_budget_reservations) =
        (SELECT COALESCE(sum(requests),0) FROM inference_budget_days)`).Scan(&ready)
	return ready, err
}

// BeginWrite restores the index from the receipts when it is partial. Applying
// a delta to a partial index could double-count a hold or underflow on a later
// correction, so every writer calls it first, inside its write transaction.
func BeginWrite(ctx context.Context, q database.Queries) error {
	ready, err := dailyReady(ctx, q)
	if err != nil || ready {
		return err
	}
	for _, statement := range []string{
		"DELETE FROM inference_previous_values",
		"DELETE FROM inference_touched_requests",
		"DELETE FROM inference_budget_days",
		`INSERT INTO inference_budget_days(budget,day,requests,pending,missing,unknown_estimates,reviews,
            held_units,held_fraction,charged_units,charged_fraction,invalid)
         SELECT budget,day,SUM(requests),SUM(pending),SUM(missing),SUM(unknown_estimates),SUM(reviews),
            SUM(held_units),SUM(held_fraction),SUM(charged_units),SUM(charged_fraction),SUM(invalid)
         FROM inference_receipt_values GROUP BY budget,day`,
	} {
		if _, err := q.Exec(ctx, statement); err != nil {
			return err
		}
	}
	return nil
}

// usage counts the actual receipts of one budget in this snapshot.
func usage(ctx context.Context, q database.Queries, budget string) (totals, error) {
	var t totals
	ready, err := dailyReady(ctx, q)
	if err != nil {
		return t, err
	}
	if ready {
		rows, err := q.Query(ctx, `SELECT requests,pending,missing,unknown_estimates,reviews,
            held_units,held_fraction,charged_units,charged_fraction,invalid
            FROM inference_budget_days WHERE budget=$1`, budget)
		if err != nil {
			return t, err
		}
		defer rows.Close()
		for rows.Next() {
			var requests, pending, missing, unknown, reviews, hu, hf, cu, cf, invalid int64
			if err := rows.Scan(&requests, &pending, &missing, &unknown, &reviews, &hu, &hf, &cu, &cf, &invalid); err != nil {
				return t, err
			}
			if invalid != 0 {
				return t, conflict(incomplete)
			}
			t.requests += requests
			t.pending += pending
			t.missing += missing
			t.unknownEstimates += unknown
			t.reviews += reviews
			t.held += hu*1_000_000 + hf
			t.charged += cu*1_000_000 + cf
		}
		return t, rows.Err()
	}
	err = q.QueryRow(ctx, `SELECT COUNT(*),
        COUNT(*) FILTER (WHERE r.status='pending'),
        COUNT(*) FILTER (WHERE b.estimated_usd IS NULL),
        COUNT(*) FILTER (WHERE r.status IS NULL OR b.held_micro IS NULL),
        COALESCE(SUM(b.review_required),0)::bigint,
        COALESCE(SUM(b.held_micro),0)::bigint,
        COALESCE(SUM(b.charge_micro),0)::bigint
        FROM inference_budget_reservations b
        LEFT JOIN inference_requests r ON r.id=b.request_id WHERE b.budget=$1`, budget).
		Scan(&t.requests, &t.pending, &t.unknownEstimates, &t.missing, &t.reviews, &t.held, &t.charged)
	return t, err
}
