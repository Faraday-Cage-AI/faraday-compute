package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/evaluation"
	"github.com/jackc/pgx/v5"
)

// Comparing saved checkpoints the Go controller published. Nothing here starts
// a provider, a job or a hold: it reads scores that were already recorded.
//
// The scores come from checkpoint_evaluations. That store already refuses a
// report that does not follow its frozen rules and re-checks every stored
// report on read, so an observation read from it is a verified receipt.
// Deviations from the Python comparison, which reads serving-session receipts:
//   - the original score is the evaluation a checkpoint was promoted on (or its
//     first), and "latest" is its newest evaluation;
//   - the grader is identified by the metric, as the Go evaluator is the only
//     grader of these scores;
//   - serving charges, startup cost and per-correct cost are unknown, so those
//     figures are null, and the evaluation's input limits are not recorded, so
//     "settings" is null even when asked for;
//   - there is no graded base model, so a base check has no comparison;
//   - the matched private test is not available.

const maxCandidates = 9

// comparisonOptions are the optional parts of a comparison response.
type comparisonOptions struct{ latest, compute, charges, settings bool }

// comparisonOptionsOf reads the four boolean query flags the way FastAPI does.
func comparisonOptionsOf(w http.ResponseWriter, query url.Values) (comparisonOptions, bool) {
	var errs validationErrors
	flag := func(name string) bool {
		values := query[name]
		if len(values) == 0 {
			return false
		}
		v, ok := boolField(&errs, object{name: values[len(values)-1]}, name)
		return v && ok
	}
	o := comparisonOptions{flag("latest"), flag("include_compute"), flag("include_charges"), flag("include_settings")}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return o, false
	}
	return o, true
}

// graderOf names the grader of a metric. Go scores every text metric itself.
func graderOf(metric string) string {
	sum := sha256.Sum256([]byte("faraday-text-grader/1\x00" + metric))
	return hex.EncodeToString(sum[:])
}

// settingsOf identifies the settings a score was produced under.
func settingsOf(r evaluation.Report) string {
	batch := max(r.BatchSize, 1)
	raw, _ := json.Marshal(object{"metric": r.Metric, "min_score": r.MinScore, "batch_size": batch})
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}

// observed is one side of a comparison: the figures the comparison rules read
// and the JSON the client is shown.
type observed struct {
	o    evaluation.Observation
	json func(comparisonOptions) object
}

// observeCheckpoint is _observe: a saved language model, its source approval
// checked again, and either its original score or its newest.
func (a *api) observeCheckpoint(ctx context.Context, q database.Queries, ws workspace, id string, latest bool) (observed, error) {
	c, err := loadSavedCheckpoint(ctx, q, ws.tenant, id)
	if err != nil {
		return observed{}, err
	}
	if c.kind != "causal-lm" {
		return observed{}, conflict("Choose two saved language models")
	}
	if _, _, err := a.checkpointConsent(ctx, q, ws, c); err != nil {
		if errors.Is(err, pgx.ErrNoRows) {
			return observed{}, conflict(sourceChanged)
		}
		return observed{}, err
	}
	original, err := evaluation.Original(ctx, q, id)
	if err != nil {
		return observed{}, err
	}
	chosen := original
	hasRecheck := original != nil && c.status.Latest != nil && c.status.Latest.ID != original.ID
	if latest && hasRecheck {
		chosen = c.status.Latest
	}
	o := evaluation.Observation{
		RunID: id, ModelSHA256: c.artifactSHA, LatencyUnit: "case", ReceiptVerified: chosen != nil,
	}
	evaluationRun := id
	var scores *evaluation.Scores
	if chosen != nil {
		r := chosen.Report
		gate := r.GatePassed
		p50, p95 := r.LatencyMS.P50, r.LatencyMS.P95
		scores = &evaluation.Scores{Passed: r.Passed, Total: r.Total, Errors: r.Errors, P50MS: &p50, P95MS: &p95}
		if err := scores.Check(); err != nil {
			return observed{}, conflict("Invalid evaluation record")
		}
		o.GatePassed, o.TestSHA256, o.GraderSHA256, o.Metric = &gate, r.DatasetSHA256, graderOf(r.Metric), r.Metric
		o.SettingsSHA256, o.Scores = settingsOf(r), scores
		if chosen.ID != original.ID {
			evaluationRun = chosen.ID
		}
	}
	return observed{o: o, json: func(opt comparisonOptions) object {
		out := object{"run_id": id, "evaluation_run_id": evaluationRun, "model_sha256": c.artifactSHA, "has_recheck": hasRecheck,
			"gate_passed": nil, "test_sha256": nil, "grader_sha256": nil, "metric": o.Metric, "latency_unit": "case",
			"settings_sha256": o.SettingsSHA256, "receipt_verified": o.ReceiptVerified, "scores": nil}
		if o.GatePassed != nil {
			out["gate_passed"], out["test_sha256"], out["grader_sha256"] = *o.GatePassed, o.TestSHA256, o.GraderSHA256
		}
		if scores != nil {
			s := object{"passed": jsonInt(int64(scores.Passed)), "total": jsonInt(int64(scores.Total)), "errors": jsonInt(int64(scores.Errors)),
				"p50_ms": scores.P50MS, "p95_ms": scores.P95MS, "estimated_usd_per_correct": nil}
			if opt.compute {
				s["estimated_usd_per_correct_with_startup"] = nil
			}
			if opt.charges {
				s["serving_charge"], s["recorded_usd_per_correct"] = nil, nil
			}
			out["scores"] = s
		}
		if opt.settings {
			out["settings"], out["raw_order_minimum"] = nil, nil
		}
		if opt.compute {
			out["customer_compute"] = nil
		}
		return out
	}}, nil
}

// differenceJSON is the part of a difference the options ask for.
func differenceJSON(d *evaluation.Differences, opt comparisonOptions) any {
	if d == nil {
		return nil
	}
	out := object{"accuracy_points": d.AccuracyPoints, "p50_ms": d.P50MS, "p95_ms": d.P95MS, "estimated_usd_per_correct": d.EstimatedUSDPerCorrect}
	if opt.compute {
		out["estimated_usd_per_correct_with_startup"] = d.EstimatedUSDPerCorrectWithStartup
	}
	if opt.charges {
		out["recorded_usd_per_correct"] = d.RecordedUSDPerCorrect
	}
	return out
}

// comparisonRow is _row: a candidate against a baseline.
func comparisonRow(baseline, candidate observed, opt comparisonOptions) object {
	c := evaluation.Compare(baseline.o, candidate.o)
	return object{"candidate": candidate.json(opt), "reasons": c.Reasons, "difference": differenceJSON(c.Difference, opt)}
}

func comparisonFor(baseline, candidate observed, opt comparisonOptions) object {
	row := comparisonRow(baseline, candidate, opt)
	row["baseline"], row["latest"], row["checked_at"] = baseline.json(opt), opt.latest, timestamp(time.Now())
	return row
}

// comparisonRoutes serves the comparison reads of /v1/trained-models/{id}. It
// reports whether it took the path.
func (a *api) comparisonRoutes(w http.ResponseWriter, r *http.Request, ws workspace, id string, rest []string) bool {
	switch {
	case len(rest) == 1 && rest[0] == "comparisons":
	case len(rest) == 2 && rest[0] == "compare":
	case len(rest) == 3 && rest[0] == "compare" && rest[2] == "matched":
	default:
		return false
	}
	if r.Method != "GET" {
		methodNotAllowed(w, "GET")
		return true
	}
	base := strings.ReplaceAll(traceUUID(id), "-", "")
	if base == "" {
		validation(w, "identifier", "invalid", "Check this value and its related fields.")
		return true
	}
	if a.db == nil {
		reject(w, 503, unavailable.detail)
		return true
	}
	query := r.URL.Query()
	var other string
	var candidates []string
	var errs validationErrors
	switch {
	case rest[0] == "comparisons":
		for i, raw := range query["candidate"] {
			if v := strings.ReplaceAll(traceUUID(raw), "-", ""); v == "" {
				errs.add("uuid_parsing", "candidate", i)
			} else {
				candidates = append(candidates, v)
			}
		}
		switch {
		case len(errs) > 0:
		case len(candidates) < 2:
			errs.add("too_short", "candidate")
		case len(candidates) > maxCandidates:
			errs.add("too_long", "candidate")
		}
	case rest[1] != "base":
		if other = strings.ReplaceAll(traceUUID(rest[1]), "-", ""); other == "" {
			errs.add("uuid_parsing", "candidate")
		}
	}
	if len(errs) > 0 {
		respondValidation(w, errs)
		return true
	}
	opt, ok := comparisonOptionsOf(w, query)
	if !ok {
		return true
	}
	if other != "" && other == base {
		reject(w, 422, "Choose two different saved models")
		return true
	}
	if rest[0] == "comparisons" {
		seen := map[string]bool{base: true}
		for _, c := range candidates {
			if seen[c] {
				reject(w, 422, "Choose distinct saved models")
				return true
			}
			seen[c] = true
		}
	}
	ctx := r.Context()
	var out object
	err := a.db.Read(ctx, ws.schema, func(q database.Queries) error {
		first, err := a.observeCheckpoint(ctx, q, ws, base, opt.latest)
		if err != nil {
			return err
		}
		switch {
		case rest[0] == "comparisons":
			rows := []any{}
			for _, c := range candidates {
				next, err := a.observeCheckpoint(ctx, q, ws, c, opt.latest)
				if err != nil {
					return err
				}
				rows = append(rows, comparisonRow(first, next, opt))
			}
			out = object{"baseline": first.json(opt), "rows": rows, "latest": opt.latest, "checked_at": timestamp(time.Now())}
		case rest[1] == "base":
			c, err := loadSavedCheckpoint(ctx, q, ws.tenant, base)
			if err != nil {
				return err
			}
			var test any
			if first.o.TestSHA256 != "" {
				test = first.o.TestSHA256
			}
			// No graded base model is recorded for a Go checkpoint.
			out = object{"run_id": base, "base_sha256": c.baseSHA, "checkpoint_sha256": first.o.ModelSHA256, "test_sha256": test, "latest": opt.latest, "comparison": nil}
		case len(rest) == 3:
			if _, err := a.observeCheckpoint(ctx, q, ws, other, true); err != nil {
				return err
			}
			return conflict("Matched tests are not available for these checkpoints yet.")
		default:
			second, err := a.observeCheckpoint(ctx, q, ws, other, opt.latest)
			if err != nil {
				return err
			}
			out = comparisonFor(first, second, opt)
		}
		return nil
	})
	if err != nil {
		managedError(w, err)
		return true
	}
	respond(w, 200, out)
	return true
}
