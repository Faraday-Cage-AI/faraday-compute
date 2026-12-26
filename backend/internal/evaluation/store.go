package evaluation

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"reflect"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/jackc/pgx/v5"
)

// Rules are what the caller fixed before the held-out test was run: which file
// is the test, how answers are scored and how high the bar is. An evaluation
// is accepted, and a promotion allowed, only under the same rules, so a report
// cannot choose its own test or lower its own bar.
type Rules struct {
	TestSHA256 string
	Metric     string
	MinScore   float64
}

// Check says whether a report was produced under the rules.
func (r Rules) Check(rep Report) error {
	switch {
	case rep.DatasetSHA256 != r.TestSHA256:
		return fmt.Errorf("%w: the report scored a different test file", ErrRules)
	case rep.Metric != r.Metric:
		return fmt.Errorf("%w: the report used a different metric", ErrRules)
	case rep.MinScore != r.MinScore:
		return fmt.Errorf("%w: the report was judged against a different bar", ErrRules)
	}
	return nil
}

// Errors a caller can act on.
var (
	ErrNoCheckpoint     = errors.New("checkpoint not found")
	ErrNoEvaluation     = errors.New("evaluation not found for this checkpoint")
	ErrRules            = errors.New("the evaluation does not follow the frozen rules")
	ErrKeyReused        = errors.New("request key was used for a different report")
	ErrFailedEvaluation = errors.New("a checkpoint cannot be promoted on a failed evaluation")
	ErrSuperseded       = errors.New("a newer evaluation of this checkpoint exists")
	ErrAlreadyPromoted  = errors.New("checkpoint was promoted on a different evaluation")
)

// Evaluation is one recorded test of one checkpoint.
type Evaluation struct {
	ID             string
	Seq            int64
	RunID          string
	ArtifactSHA256 string
	Report         Report
	RecordedBy     string
	CreatedAt      time.Time
}

// Promotion says a checkpoint may be released, and on which evaluation.
type Promotion struct {
	RunID          string
	ArtifactSHA256 string
	EvaluationID   string
	PromotedBy     string
	PromotedAt     time.Time
}

func newID() (string, error) {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "", err
	}
	return hex.EncodeToString(b[:]), nil
}

// lockCheckpoint serializes everything that records or promotes one checkpoint.
// It returns the checkpoint's artifact digest.
func lockCheckpoint(ctx context.Context, q database.Queries, runID string) (string, error) {
	var artifact string
	err := q.QueryRow(ctx, `SELECT artifact_sha256 FROM run_checkpoints WHERE run_id = $1 FOR UPDATE`, runID).Scan(&artifact)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", ErrNoCheckpoint
	}
	return artifact, err
}

const evaluationColumns = `id, seq, run_id, artifact_sha256, report::text, recorded_by, created_at,
	test_sha256, metric, min_score, total, passed, errors, gate_passed`

func scanEvaluation(row pgx.Row) (Evaluation, error) {
	var e Evaluation
	var report string
	var rules Rules
	var total, passed, errorCount int
	var gatePassed bool
	if err := row.Scan(&e.ID, &e.Seq, &e.RunID, &e.ArtifactSHA256, &report, &e.RecordedBy, &e.CreatedAt,
		&rules.TestSHA256, &rules.Metric, &rules.MinScore, &total, &passed, &errorCount, &gatePassed); err != nil {
		return Evaluation{}, err
	}
	rep, err := ParseReport([]byte(report))
	if err != nil {
		return Evaluation{}, fmt.Errorf("%w: stored evaluation %s is unreadable: %v", ErrRules, e.ID, err)
	}
	// PostgreSQL enforces the gate on columns. The document is what the caller
	// sees. Older rows and imports need the same check as fresh writes.
	if rep.Check() != nil || rules.Check(rep) != nil || rep.Total != total ||
		rep.Passed != passed || rep.Errors != errorCount || rep.GatePassed != gatePassed {
		return Evaluation{}, fmt.Errorf("%w: stored evaluation %s has inconsistent evidence", ErrRules, e.ID)
	}
	e.Report = rep
	return e, nil
}

// Check the modeled fields without re-encoding a Harbor receipt or dropping
// provider-specific evidence. The original bytes still identify retries.
func (r Report) checkReceipt() error {
	saved, err := ParseReport(r.Raw)
	if err != nil {
		return fmt.Errorf("%w: unreadable evaluation receipt: %v", ErrRules, err)
	}
	r.Raw, saved.Raw = nil, nil
	// An empty failure map may be omitted by the JSON encoder.
	if len(r.FailureCounts) == 0 && len(saved.FailureCounts) == 0 {
		r.FailureCounts, saved.FailureCounts = nil, nil
	}
	if !reflect.DeepEqual(r, saved) {
		return fmt.Errorf("%w: evaluation fields disagree with the receipt", ErrRules)
	}
	return nil
}

// Record stores the result of scoring a checkpoint's held-out test, whether it
// passed or failed. It runs in the caller's write transaction.
//
// The report must be consistent (its verdict follows from its counts) and must
// follow the rules. The same key with the same report returns the stored
// evaluation and created false; the same key with another report is refused.
// A failing report is recorded like any other: it is the evidence that keeps an
// older pass from being promoted.
func Record(ctx context.Context, q database.Queries, runID, key string, rules Rules, rep Report, by string) (Evaluation, bool, error) {
	if key == "" || by == "" {
		return Evaluation{}, false, errors.New("an evaluation needs a request key and a recorder")
	}
	if err := rep.Check(); err != nil {
		return Evaluation{}, false, fmt.Errorf("%w: %v", ErrRules, err)
	}
	if err := rules.Check(rep); err != nil {
		return Evaluation{}, false, err
	}
	if len(rep.Raw) == 0 {
		raw, err := json.Marshal(rep)
		if err != nil {
			return Evaluation{}, false, err
		}
		rep.Raw = raw
	}
	if err := rep.checkReceipt(); err != nil {
		return Evaluation{}, false, err
	}
	artifact, err := lockCheckpoint(ctx, q, runID)
	if err != nil {
		return Evaluation{}, false, err
	}
	sum := sha256.Sum256(rep.Raw)
	digest := hex.EncodeToString(sum[:])
	var prior string
	err = q.QueryRow(ctx, `SELECT report_digest FROM checkpoint_evaluations WHERE run_id = $1 AND request_key = $2`, runID, key).Scan(&prior)
	switch {
	case err == nil:
		if prior != digest {
			return Evaluation{}, false, ErrKeyReused
		}
		e, err := scanEvaluation(q.QueryRow(ctx, `SELECT `+evaluationColumns+` FROM checkpoint_evaluations WHERE run_id = $1 AND request_key = $2`, runID, key))
		return e, false, err
	case !errors.Is(err, pgx.ErrNoRows):
		return Evaluation{}, false, err
	}
	id, err := newID()
	if err != nil {
		return Evaluation{}, false, err
	}
	e, err := scanEvaluation(q.QueryRow(ctx, `
		INSERT INTO checkpoint_evaluations
			(id, run_id, artifact_sha256, request_key, test_sha256, metric, total, passed, errors,
			 min_score, gate_passed, report, report_digest, recorded_by)
		VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12::jsonb, $13, $14)
		RETURNING `+evaluationColumns,
		id, runID, artifact, key, rep.DatasetSHA256, rep.Metric, rep.Total, rep.Passed, rep.Errors,
		rep.MinScore, rep.GatePassed, string(rep.Raw), digest, by))
	return e, err == nil, err
}

// Promote marks a checkpoint releasable on the strength of one evaluation.
//
// The evaluation must be of this checkpoint, must have passed, must follow the
// rules, must still be consistent when read back, and must be the newest
// evaluation of the artifact: a later failure withdraws an earlier pass. Each
// refusal is a distinct error, and the database refuses the same cases even if
// this function is bypassed. Promoting again on the same evaluation returns
// the existing promotion and created false.
func Promote(ctx context.Context, q database.Queries, runID, evaluationID string, rules Rules, by string) (Promotion, bool, error) {
	if by == "" {
		return Promotion{}, false, errors.New("a promotion needs a recorder")
	}
	artifact, err := lockCheckpoint(ctx, q, runID)
	if err != nil {
		return Promotion{}, false, err
	}
	e, err := scanEvaluation(q.QueryRow(ctx, `SELECT `+evaluationColumns+` FROM checkpoint_evaluations WHERE id = $1 AND run_id = $2 AND artifact_sha256 = $3`, evaluationID, runID, artifact))
	if errors.Is(err, pgx.ErrNoRows) {
		return Promotion{}, false, ErrNoEvaluation
	}
	if err != nil {
		return Promotion{}, false, err
	}
	if err := benchmarkEvidence(ctx, q, e, ""); err != nil {
		return Promotion{}, false, err
	}
	if !e.Report.Passing() {
		return Promotion{}, false, ErrFailedEvaluation
	}
	if err := rules.Check(e.Report); err != nil {
		return Promotion{}, false, err
	}
	var newest int64
	if err := q.QueryRow(ctx, `SELECT max(seq) FROM checkpoint_evaluations WHERE run_id = $1 AND artifact_sha256 = $2`, runID, artifact).Scan(&newest); err != nil {
		return Promotion{}, false, err
	}
	if newest != e.Seq {
		return Promotion{}, false, ErrSuperseded
	}
	var p Promotion
	err = q.QueryRow(ctx, `SELECT run_id, artifact_sha256, evaluation_id, promoted_by, promoted_at FROM checkpoint_promotions WHERE run_id = $1`, runID).
		Scan(&p.RunID, &p.ArtifactSHA256, &p.EvaluationID, &p.PromotedBy, &p.PromotedAt)
	switch {
	case err == nil:
		if p.EvaluationID != evaluationID {
			return Promotion{}, false, ErrAlreadyPromoted
		}
		return p, false, nil
	case !errors.Is(err, pgx.ErrNoRows):
		return Promotion{}, false, err
	}
	err = q.QueryRow(ctx, `
		INSERT INTO checkpoint_promotions (run_id, artifact_sha256, evaluation_id, promoted_by)
		VALUES ($1, $2, $3, $4)
		RETURNING run_id, artifact_sha256, evaluation_id, promoted_by, promoted_at`,
		runID, artifact, evaluationID, by).
		Scan(&p.RunID, &p.ArtifactSHA256, &p.EvaluationID, &p.PromotedBy, &p.PromotedAt)
	return p, err == nil, err
}

// Status is where a checkpoint stands.
type Status struct {
	RunID          string
	ArtifactSHA256 string
	// Evaluated is how many evaluations were recorded.
	Evaluated int
	// Latest is the newest evaluation, nil when none was recorded.
	Latest *Evaluation
	// Promotion is nil until the checkpoint is promoted.
	Promotion        *Promotion
	benchmarkBlocked bool
}

// Releasable is true only for a promoted checkpoint whose newest evaluation is
// the one it was promoted on and still passes. Serving, sharing and model-name
// code should ask this before release. Any new evaluation after promotion
// makes it false, even when the new evaluation passes.
func (s Status) Releasable() bool {
	return !s.benchmarkBlocked &&
		s.Promotion != nil &&
		s.Latest != nil &&
		s.Promotion.RunID == s.RunID &&
		s.Latest.RunID == s.RunID &&
		s.Promotion.ArtifactSHA256 == s.ArtifactSHA256 &&
		s.Latest.ArtifactSHA256 == s.ArtifactSHA256 &&
		s.Latest.ID == s.Promotion.EvaluationID &&
		s.Latest.Report.Passing()
}

// StatusOf reads where a checkpoint stands.
func StatusOf(ctx context.Context, q database.Queries, runID string) (Status, error) {
	s := Status{RunID: runID}
	err := q.QueryRow(ctx, `SELECT artifact_sha256 FROM run_checkpoints WHERE run_id = $1`, runID).Scan(&s.ArtifactSHA256)
	if errors.Is(err, pgx.ErrNoRows) {
		return Status{}, ErrNoCheckpoint
	}
	if err != nil {
		return Status{}, err
	}
	if err := q.QueryRow(ctx, `SELECT count(*) FROM checkpoint_evaluations WHERE run_id = $1`, runID).Scan(&s.Evaluated); err != nil {
		return Status{}, err
	}
	latest, err := scanEvaluation(q.QueryRow(ctx, `SELECT `+evaluationColumns+` FROM checkpoint_evaluations WHERE run_id = $1 ORDER BY seq DESC LIMIT 1`, runID))
	switch {
	case err == nil:
		s.Latest = &latest
	case !errors.Is(err, pgx.ErrNoRows):
		return Status{}, err
	}
	var p Promotion
	err = q.QueryRow(ctx, `SELECT run_id, artifact_sha256, evaluation_id, promoted_by, promoted_at FROM checkpoint_promotions WHERE run_id = $1`, runID).
		Scan(&p.RunID, &p.ArtifactSHA256, &p.EvaluationID, &p.PromotedBy, &p.PromotedAt)
	switch {
	case err == nil:
		s.Promotion = &p
		if s.Latest != nil {
			s.benchmarkBlocked = benchmarkEvidence(ctx, q, *s.Latest, "") != nil
		}
	case !errors.Is(err, pgx.ErrNoRows):
		return Status{}, err
	}
	return s, nil
}
