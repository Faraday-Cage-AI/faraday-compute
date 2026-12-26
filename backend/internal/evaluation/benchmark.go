package evaluation

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/pyexec"
	"github.com/jackc/pgx/v5"
)

// Benchmark is a reviewed manifest. A worker only claims its exact manifest.
// Model names are immutable artifact digests, never mutable deployment aliases.
type Benchmark struct {
	RunID, ArtifactSHA256, BaselineSHA256 string
	Rules                                 Rules
	Harbor                                pyexec.Spec
	HarborDatasetSHA256                   string
}

func (b Benchmark) Kind() (string, error) {
	if b.RunID == "" || !digest.MatchString(b.ArtifactSHA256) || !digest.MatchString(b.BaselineSHA256) || b.ArtifactSHA256 == b.BaselineSHA256 || !digest.MatchString(b.HarborDatasetSHA256) || !digest.MatchString(b.Rules.TestSHA256) || b.Harbor.Kind != pyexec.HarborCheck {
		return "", ErrRules
	}
	if err := b.Harbor.Validate(); err != nil {
		return "", err
	}
	if err := b.params().Check(); err != nil {
		return "", err
	}
	// Normalize object ordering in the raw worker inputs as PostgreSQL does.
	var inputs map[string]any
	if err := json.Unmarshal(b.Harbor.Inputs, &inputs); err != nil {
		return "", err
	}
	for _, a := range b.Harbor.Artifacts {
		if a.Kind == "environments" && a.Files[fmt.Sprint(inputs["split"])+".tasks.jsonl"] != b.HarborDatasetSHA256 {
			return "", ErrRules
		}
	}
	b.Harbor.Inputs, _ = json.Marshal(inputs)
	raw, err := json.Marshal(b)
	return fmt.Sprintf("benchmark.%x", sha256.Sum256(raw)), err
}

func (b Benchmark) params() Params {
	return Params{Metric: b.Rules.Metric, MinScore: b.Rules.MinScore, MaxSamples: MaxSamples, MaxTokens: 512, RequestTimeoutSeconds: 60, BatchSize: 1}
}

func (b Benchmark) Cases(data []byte) ([]Case, error) {
	if _, err := b.Kind(); err != nil {
		return nil, err
	}
	return LoadCases(data, b.Rules.TestSHA256, MaxSamples, b.Rules.Metric)
}

const latestBenchmark = `SELECT id, kind, state, result, payload FROM jobs WHERE kind LIKE 'benchmark.%' AND payload->>'RunID'=$1 ORDER BY created_at DESC,id DESC LIMIT 1`

// Start serializes attempts with promotions. Resume only from the last stopped
// attempt, preserving the original inputs and retaining the previous job.
func (b Benchmark) Start(ctx context.Context, q database.Queries, resume string) (jobs.Job, error) {
	kind, err := b.Kind()
	if err != nil {
		return jobs.Job{}, err
	}
	artifact, err := lockCheckpoint(ctx, q, b.RunID)
	if err != nil {
		return jobs.Job{}, err
	}
	if artifact != b.ArtifactSHA256 {
		return jobs.Job{}, ErrRules
	}
	var id, k string
	var state jobs.State
	err = q.QueryRow(ctx, latestBenchmark, b.RunID).Scan(&id, &k, &state, nil, nil)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return jobs.Job{}, err
	}
	if resume != "" {
		if id != resume || k != kind || (state != jobs.Canceled && state != jobs.Failed) {
			return jobs.Job{}, ErrSuperseded
		}
	} else if id != "" && !state.Finished() {
		return jobs.Job{}, errors.New("benchmark already active")
	}
	payload, err := json.Marshal(b)
	if err != nil {
		return jobs.Job{}, err
	}
	j, _, err := jobs.EnqueueIn(ctx, q, jobs.NewJob{Kind: kind, Payload: payload})
	return j, err
}

type benchmarkResult struct {
	Harbor              json.RawMessage
	Baseline, Candidate Report
	Reasons             []string
}

func (b Benchmark) Handler(data []byte, harbor jobs.Handler, complete Completer) (jobs.Handler, error) {
	cases, err := b.Cases(data)
	if err != nil {
		return nil, err
	}
	kind, _ := b.Kind()
	return func(ctx context.Context, c jobs.Claim) (jobs.Outcome, error) {
		var saved Benchmark
		if json.Unmarshal(c.Payload, &saved) != nil {
			return jobs.Outcome{}, jobs.Permanent(ErrRules)
		}
		if k, err := saved.Kind(); err != nil || k != kind || c.Kind != kind {
			return jobs.Outcome{}, jobs.Permanent(ErrRules)
		}
		check := c
		check.Kind = pyexec.HarborCheck.JobKind()
		check.Payload, _ = json.Marshal(b.Harbor)
		out, err := harbor(ctx, check)
		if err != nil {
			return jobs.Outcome{}, err
		}
		passed, err := pyexec.HarborPassed(b.Harbor, out.Result, b.HarborDatasetSHA256)
		if err != nil {
			return jobs.Outcome{}, jobs.Permanent(err)
		}
		res := benchmarkResult{Harbor: out.Result}
		if !passed {
			res.Reasons = []string{"Harbor task check failed"}
			raw, err := json.Marshal(res)
			return jobs.Outcome{Result: raw}, err
		}
		// A recovered generation repeats the same ordered requests. Give the
		// gateway stable keys, including for distinct cases with identical text.
		index := 0
		send := func(ctx context.Context, g []Request) ([][]byte, error) {
			index++
			return complete(context.WithValue(ctx, requestKey{}, fmt.Sprintf("%s-%d", c.JobID, index)), g)
		}
		p := b.params()
		p.Model = b.BaselineSHA256
		res.Baseline, err = Evaluate(ctx, p, cases, b.Rules.TestSHA256, send)
		if err != nil {
			return jobs.Outcome{}, err
		}
		p.Model = b.ArtifactSHA256
		res.Candidate, err = Evaluate(ctx, p, cases, b.Rules.TestSHA256, send)
		if err != nil {
			return jobs.Outcome{}, err
		}
		res.Reasons, err = ComparisonGate(res.Candidate, &res.Baseline)
		if err != nil {
			return jobs.Outcome{}, err
		}
		if res.Baseline.Errors != 0 {
			res.Reasons = append(res.Reasons, "Baseline incomplete")
		}
		raw, err := json.Marshal(res)
		if err != nil {
			return jobs.Outcome{}, err
		}
		return jobs.Outcome{Result: raw, Commit: func(ctx context.Context, q database.Queries) error {
			var live bool
			if err := q.QueryRow(ctx, `SELECT cancel_requested_at IS NULL AND lease_expires_at>clock_timestamp() FROM jobs WHERE id=$1`, c.JobID).Scan(&live); err != nil {
				return err
			}
			if !live {
				return jobs.ErrStaleClaim
			}
			artifact, err := lockCheckpoint(ctx, q, b.RunID)
			if err != nil {
				return err
			}
			if artifact != b.ArtifactSHA256 {
				return ErrRules
			}
			_, _, err = Record(ctx, q, b.RunID, c.JobID, b.Rules, res.Candidate, "benchmark")
			return err
		}}, nil
	}, nil
}

// benchmarkEvidence also fences a previous pass as soon as a new job starts.
// Non-benchmark evaluations retain their existing promotion contract.
func benchmarkEvidence(ctx context.Context, q database.Queries, e Evaluation, expected string) error {
	var id, kind string
	var state jobs.State
	var raw, payload []byte
	err := q.QueryRow(ctx, latestBenchmark, e.RunID).Scan(&id, &kind, &state, &raw, &payload)
	if errors.Is(err, pgx.ErrNoRows) && expected == "" && e.RecordedBy != "benchmark" {
		return nil
	}
	if err != nil {
		return err
	}
	if expected != "" && kind != expected {
		return ErrRules
	}
	var plan Benchmark
	if json.Unmarshal(payload, &plan) != nil {
		return ErrRules
	}
	if k, err := plan.Kind(); err != nil || k != kind || plan.ArtifactSHA256 != e.ArtifactSHA256 || plan.Rules.Check(e.Report) != nil {
		return ErrRules
	}
	var r benchmarkResult
	if state != jobs.Succeeded || json.Unmarshal(raw, &r) != nil || r.Reasons == nil || len(r.Reasons) != 0 || r.Baseline.Errors != 0 || r.Baseline.Check() != nil || e.Report.Model != e.ArtifactSHA256 {
		return ErrFailedEvaluation
	}
	if ok, err := pyexec.HarborPassed(plan.Harbor, r.Harbor, plan.HarborDatasetSHA256); err != nil || !ok || r.Baseline.Model != plan.BaselineSHA256 || plan.Rules.Check(r.Baseline) != nil {
		return ErrFailedEvaluation
	}
	if reasons, err := ComparisonGate(e.Report, &r.Baseline); err != nil || len(reasons) != 0 {
		return ErrFailedEvaluation
	}
	var matches bool
	if err := q.QueryRow(ctx, `SELECT request_key=$2 AND report=$3::jsonb->'Candidate' FROM checkpoint_evaluations WHERE id=$1`, e.ID, id, string(raw)).Scan(&matches); err != nil {
		return err
	}
	if !matches {
		return ErrSuperseded
	}
	return nil
}

// RequireRelease must run in the same workspace write transaction as the
// share or serving mutation, using the currently approved manifest.
func (b Benchmark) RequireRelease(ctx context.Context, q database.Queries) error {
	kind, err := b.Kind()
	if err != nil {
		return err
	}
	artifact, err := lockCheckpoint(ctx, q, b.RunID)
	if err != nil {
		return err
	}
	if artifact != b.ArtifactSHA256 {
		return ErrRules
	}
	s, err := StatusOf(ctx, q, b.RunID)
	if err != nil {
		return err
	}
	if !s.Releasable() {
		return ErrFailedEvaluation
	}
	return benchmarkEvidence(ctx, q, *s.Latest, kind)
}

func (b Benchmark) Promote(ctx context.Context, q database.Queries, by string) error {
	kind, err := b.Kind()
	if err != nil {
		return err
	}
	artifact, err := lockCheckpoint(ctx, q, b.RunID)
	if err != nil {
		return err
	}
	if artifact != b.ArtifactSHA256 {
		return ErrRules
	}
	s, err := StatusOf(ctx, q, b.RunID)
	if err != nil {
		return err
	}
	if s.Latest == nil {
		return ErrNoEvaluation
	}
	if err := benchmarkEvidence(ctx, q, *s.Latest, kind); err != nil {
		return err
	}
	_, _, err = Promote(ctx, q, b.RunID, s.Latest.ID, b.Rules, by)
	return err
}

// RequestKey identifies one provider call across retries of a benchmark job.
func RequestKey(ctx context.Context) string { key, _ := ctx.Value(requestKey{}).(string); return key }

type requestKey struct{}
