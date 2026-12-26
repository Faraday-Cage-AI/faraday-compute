package evaluation

import (
	"context"
	"errors"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Original is the evaluation a checkpoint is judged on before anyone checks it
// again: the one it was promoted on, otherwise the first one recorded. It is nil
// when nothing was recorded. A later evaluation, whatever its result, is not
// the original; Status.Latest is the newest.
func Original(ctx context.Context, q database.Queries, runID string) (*Evaluation, error) {
	e, err := scanEvaluation(q.QueryRow(ctx, `
		SELECT `+evaluationColumns+` FROM checkpoint_evaluations
		WHERE run_id = $1
		ORDER BY (id = (SELECT evaluation_id FROM checkpoint_promotions WHERE run_id = $1)) DESC, seq ASC
		LIMIT 1`, runID))
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	return &e, nil
}
