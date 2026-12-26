package main

import (
	"encoding/json"
	"math"
	"slices"
	"sort"
	"strconv"
	"time"

	"github.com/jackc/pgx/v5"
)

// Frozen cost assumptions and saved scorecards (decision_models.py and
// decisions.py). Records are content-addressed: the identifier covers the kind,
// the tenant and the digest of the content, so an identical request returns the
// record it created before.

type modelEconomics struct {
	target, model, revision, category           string
	inputUSD, outputUSD, retry, scoring         float64
	gpuRate                                     float64
	gpuCount                                    int64
	provisioned, productive, other, training    float64
	amortization                                int64
	reviewBaseline, reviewLessons, reviewerRate float64
}

type decisionPolicy struct {
	name, priceDate, priceSource string
	monthlyTasks, minSamples     int64
	minScore, minLower           float64
	maxP95, maxUSD               *float64
	models                       []modelEconomics
}

var (
	moneyBound  = bounds{0, 1e9, false}
	rateBound   = bounds{0, 1e6, false}
	hoursBound  = bounds{0, 744, false}
	unitBound   = bounds{0, 1, false}
	minuteBound = bounds{0, 1440, false}
)

func fnum(f float64) json.Number { return json.Number(formatFloat(f)) }
func inum(n int64) json.Number   { return json.Number(strconv.FormatInt(n, 10)) }

func parseEconomics(errs *validationErrors, prefix []any, raw any) (modelEconomics, bool) {
	var m modelEconomics
	body, ok := raw.(object)
	if !ok {
		errs.fail("model_attributes_type", prefix)
		return m, false
	}
	before := len(*errs)
	read := func(field string, fallback any, parse func(loc []any, v any)) {
		if v, present := body[field]; present {
			parse(locAt(prefix, field), v)
		} else if fallback == nil {
			errs.fail("missing", locAt(prefix, field))
		}
	}
	str := func(dst *string, min, max int, pattern string) func([]any, any) {
		return func(loc []any, v any) {
			var re = nameShape
			if pattern == "" {
				re = nil
			}
			if s, ok := strField(errs, loc, v, min, max, re); ok {
				*dst = s
			}
		}
	}
	flt := func(dst *float64, b bounds) func([]any, any) {
		return func(loc []any, v any) {
			if f, ok := floatField(errs, loc, v, b); ok {
				*dst = f
			}
		}
	}
	count := func(dst *int64, lo, hi int64) func([]any, any) {
		return func(loc []any, v any) {
			if n, ok := wholeField(errs, loc, v, lo, hi); ok {
				*dst = n
			}
		}
	}
	m.retry, m.amortization = 1, 1
	read("target", nil, str(&m.target, 0, 1<<30, "name"))
	read("model", nil, str(&m.model, 1, 200, ""))
	read("model_revision", nil, str(&m.revision, 1, 200, ""))
	read("category", nil, func(loc []any, v any) {
		if s, ok := literalField(errs, loc, v, "frontier_api", "open_base", "tuned_model"); ok {
			m.category = s
		}
	})
	read("input_usd_per_million", nil, flt(&m.inputUSD, rateBound))
	read("output_usd_per_million", nil, flt(&m.outputUSD, rateBound))
	read("retry_factor", 1, flt(&m.retry, bounds{1, 10, false}))
	read("scoring_usd_per_attempt", 0, flt(&m.scoring, moneyBound))
	read("gpu_hourly_usd", 0, flt(&m.gpuRate, rateBound))
	read("gpu_count", 0, count(&m.gpuCount, 0, 1024))
	read("provisioned_hours_per_month", 0, flt(&m.provisioned, hoursBound))
	read("productive_hours_per_month", 0, flt(&m.productive, hoursBound))
	read("other_monthly_usd", 0, flt(&m.other, moneyBound))
	read("training_usd", 0, flt(&m.training, moneyBound))
	read("amortization_tasks", 1, count(&m.amortization, 1, 1e12))
	read("review_minutes_baseline", 0, flt(&m.reviewBaseline, minuteBound))
	read("review_minutes_with_lessons", 0, flt(&m.reviewLessons, minuteBound))
	read("reviewer_hourly_usd", 0, flt(&m.reviewerRate, rateBound))
	var unknown []string
	for key := range body {
		if !slices.Contains(economicsFields, key) {
			unknown = append(unknown, key)
		}
	}
	sort.Strings(unknown)
	for _, key := range unknown {
		errs.fail("extra_forbidden", locAt(prefix, key))
	}
	if len(*errs) > before {
		return m, false
	}
	// ModelEconomics.consistent_compute.
	switch {
	case m.productive > m.provisioned:
		errs.fail(valueFailure("Productive GPU hours cannot exceed provisioned hours"), prefix)
	case m.gpuRate != 0 && !(m.gpuCount != 0 && m.provisioned != 0):
		errs.fail(valueFailure("GPU pricing requires a count and provisioned hours"), prefix)
	case m.provisioned != 0 && m.gpuCount == 0:
		errs.fail(valueFailure("Provisioned hours require a GPU count"), prefix)
	default:
		return m, true
	}
	return m, false
}

var economicsFields = []string{"target", "model", "model_revision", "category", "input_usd_per_million",
	"output_usd_per_million", "retry_factor", "scoring_usd_per_attempt", "gpu_hourly_usd", "gpu_count",
	"provisioned_hours_per_month", "productive_hours_per_month", "other_monthly_usd", "training_usd",
	"amortization_tasks", "review_minutes_baseline", "review_minutes_with_lessons", "reviewer_hourly_usd"}

// parseDecisionPolicy is DecisionPolicy.model_validate for a JSON object. Errors
// come in pydantic's order: each field in declaration order, then unsupported
// fields, and only when those pass the whole-model rules.
func parseDecisionPolicy(body object) (*decisionPolicy, validationErrors) {
	var errs validationErrors
	p := &decisionPolicy{minScore: 0.9, minSamples: 30}
	if s, ok := text(&errs, body, "name", true, 0, 1<<30, nameShape); ok {
		p.name = s
	}
	if v, present := body["price_date"]; !present {
		errs.add("missing", "price_date")
	} else if d, ok := dateField(&errs, []any{"price_date"}, v); ok {
		p.priceDate = d
	}
	p.priceSource, _ = text(&errs, body, "price_source", true, 1, 2000, nil)
	if v, present := body["monthly_tasks"]; !present {
		errs.add("missing", "monthly_tasks")
	} else if n, ok := wholeField(&errs, []any{"monthly_tasks"}, v, 1, 1e12); ok {
		p.monthlyTasks = n
	}
	if v, present := body["min_score"]; present {
		if f, ok := floatField(&errs, []any{"min_score"}, v, unitBound); ok {
			p.minScore = f
		}
	}
	if v, present := body["min_samples"]; present {
		if n, ok := wholeField(&errs, []any{"min_samples"}, v, 1, 10000); ok {
			p.minSamples = n
		}
	}
	if v, present := body["min_confidence_lower_bound"]; present {
		if f, ok := floatField(&errs, []any{"min_confidence_lower_bound"}, v, unitBound); ok {
			p.minLower = f
		}
	}
	if v, present := body["max_p95_ms"]; present && v != nil {
		if f, ok := floatField(&errs, []any{"max_p95_ms"}, v, bounds{0, 1e9, true}); ok {
			p.maxP95 = &f
		}
	}
	if v, present := body["max_usd_per_success"]; present && v != nil {
		if f, ok := floatField(&errs, []any{"max_usd_per_success"}, v, moneyBound); ok {
			p.maxUSD = &f
		}
	}
	switch raw, present := body["models"]; {
	case !present:
		errs.add("missing", "models")
	default:
		list, ok := raw.([]any)
		if !ok {
			errs.add("list_type", "models")
			break
		}
		if len(list) > 5 {
			errs.add("too_long", "models")
			break
		}
		bad := false
		for i, item := range list {
			m, ok := parseEconomics(&errs, []any{"models", i}, item)
			bad = bad || !ok
			p.models = append(p.models, m)
		}
		if len(list) < 2 && !bad {
			errs.add("too_short", "models")
		}
	}
	// Literal[True] behind a before-validator: absent is "missing", any other
	// value but true is the validator's error.
	if v, present := body["assumptions_reviewed"]; !present {
		errs.add("missing", "assumptions_reviewed")
	} else if v != true {
		errs.add(valueFailure("Explicit review of cost assumptions is required"), "assumptions_reviewed")
	}
	extras(&errs, body, "name", "price_date", "price_source", "monthly_tasks", "min_score", "min_samples",
		"min_confidence_lower_bound", "max_p95_ms", "max_usd_per_success", "models", "assumptions_reviewed")
	if len(errs) > 0 {
		return nil, errs
	}
	targets := map[string]bool{}
	for _, m := range p.models {
		if targets[m.target] {
			errs.add(valueFailure("Use one cost model per target"))
			return nil, errs
		}
		targets[m.target] = true
	}
	sort.SliceStable(p.models, func(i, j int) bool { return p.models[i].target < p.models[j].target })
	return p, nil
}

// content is DecisionPolicy.model_dump(mode="json").
func (p *decisionPolicy) content() object {
	models := make([]any, len(p.models))
	for i, m := range p.models {
		models[i] = object{
			"target": m.target, "model": m.model, "model_revision": m.revision, "category": m.category,
			"input_usd_per_million": fnum(m.inputUSD), "output_usd_per_million": fnum(m.outputUSD),
			"retry_factor": fnum(m.retry), "scoring_usd_per_attempt": fnum(m.scoring),
			"gpu_hourly_usd": fnum(m.gpuRate), "gpu_count": inum(m.gpuCount),
			"provisioned_hours_per_month": fnum(m.provisioned), "productive_hours_per_month": fnum(m.productive),
			"other_monthly_usd": fnum(m.other), "training_usd": fnum(m.training),
			"amortization_tasks": inum(m.amortization), "review_minutes_baseline": fnum(m.reviewBaseline),
			"review_minutes_with_lessons": fnum(m.reviewLessons), "reviewer_hourly_usd": fnum(m.reviewerRate),
		}
	}
	optional := func(f *float64) any {
		if f == nil {
			return nil
		}
		return fnum(*f)
	}
	return object{
		"name": p.name, "price_date": p.priceDate, "price_source": p.priceSource,
		"monthly_tasks": inum(p.monthlyTasks), "min_score": fnum(p.minScore), "min_samples": inum(p.minSamples),
		"min_confidence_lower_bound": fnum(p.minLower), "max_p95_ms": optional(p.maxP95),
		"max_usd_per_success": optional(p.maxUSD), "models": models, "assumptions_reviewed": true,
	}
}

// saveDecision stores a record under its content address and leaves an
// existing one untouched, as INSERT ... ON CONFLICT DO NOTHING does.
func (s learningStore) saveDecision(kind string, content object) (string, error) {
	digest := learningDigest(content)
	id := learningDigest(object{"kind": kind, "tenant": s.tenant, "content_digest": digest})
	raw, err := canonicalJSON(object{"id": id, "kind": kind, "digest": digest, "created_at": timestamp(time.Now()), "content": content})
	if err != nil {
		return "", err
	}
	_, err = s.q.Exec(s.ctx, "INSERT INTO decision_records(id,kind,body) VALUES($1,$2,$3) ON CONFLICT DO NOTHING", id, kind, raw)
	return id, err
}

func (s learningStore) createPolicy(body object) (object, error) {
	policy, errs := parseDecisionPolicy(body)
	if len(errs) > 0 {
		return nil, validationFailure{errs}
	}
	id, err := s.saveDecision("policies", policy.content())
	if err != nil {
		return nil, err
	}
	return s.one("policies", id)
}

// validationFailure carries field errors out of a transaction callback.
type validationFailure struct{ errs validationErrors }

func (validationFailure) Error() string { return "invalid request" }

func (s learningStore) assess(body object) (object, error) {
	var errs validationErrors
	reportID, _ := text(&errs, body, "report_id", true, 0, 1<<30, nil)
	policyID, _ := text(&errs, body, "policy_id", true, 0, 1<<30, nil)
	extras(&errs, body, "report_id", "policy_id")
	if len(errs) > 0 {
		return nil, validationFailure{errs}
	}
	report, err := s.one("reports", reportID)
	if err != nil {
		return nil, err
	}
	record, err := s.one("policies", policyID)
	if err != nil {
		return nil, err
	}
	content, err := scoreReport(report, record)
	if err != nil {
		return nil, err
	}
	id, err := s.saveDecision("scorecards", content)
	if err != nil {
		return nil, err
	}
	return s.one("scorecards", id)
}

// --- scoring ---------------------------------------------------------------

var errReport = apiError{500, "Internal Server Error"}

func jsonTruthy(v any) bool {
	switch t := v.(type) {
	case nil:
		return false
	case bool:
		return t
	case json.Number:
		f, _ := strconv.ParseFloat(string(t), 64)
		return f != 0
	case string:
		return t != ""
	case []any:
		return len(t) > 0
	case object:
		return len(t) > 0
	}
	return true
}

func toFloat(v any) (float64, error) {
	switch t := v.(type) {
	case json.Number:
		f, _ := strconv.ParseFloat(string(t), 64)
		return f, nil
	case bool:
		if t {
			return 1, nil
		}
		return 0, nil
	}
	return 0, errReport
}

// field is report[key]: a missing key is a KeyError, which the API reports as 404.
func field(m object, key string) (any, error) {
	v, ok := m[key]
	if !ok {
		return nil, pgx.ErrNoRows
	}
	return v, nil
}

func fieldFloat(m object, key string) (float64, error) {
	v, err := field(m, key)
	if err != nil {
		return 0, err
	}
	return toFloat(v)
}

func fieldObject(m object, key string) (object, error) {
	v, err := field(m, key)
	if err != nil {
		return nil, err
	}
	o, ok := v.(object)
	if !ok {
		return nil, errReport
	}
	return o, nil
}

// wilson is the 95% Wilson interval. Python's max(0, x) and min(1, x) return
// the integer when it wins a tie, and that shows in the stored JSON.
func wilson(passed, total float64) []any {
	if total <= 0 {
		return []any{fnum(0), fnum(1)}
	}
	// A variable, not a constant: z*z must round in float64 like Python's, not exactly.
	z := 1.959963984540054
	p, z2 := passed/total, z*z
	center := (p + z2/float64(2*total)) / (1 + z2/total)
	half := float64(z*math.Sqrt(float64(p*(1-p))/total+z2/float64(4*total*total))) / (1 + z2/total)
	var low, high any = fnum(center - half), fnum(center + half)
	if center-half <= 0 {
		low = inum(0)
	}
	if center+half >= 1 {
		high = inum(1)
	}
	return []any{low, high}
}

// pySum is sum() over floats in CPython 3.12: Neumaier compensated addition.
func pySum(values []float64) float64 {
	result, c := 0.0, 0.0
	for _, x := range values {
		t := result + x
		if math.Abs(result) >= math.Abs(x) {
			c += (result - t) + x
		} else {
			c += (x - t) + result
		}
		result = t
	}
	if c != 0 && !math.IsInf(c, 0) && !math.IsNaN(c) {
		result += c
	}
	return result
}

func estimateCost(summary object, arm string, m modelEconomics, volume int64) (object, error) {
	total, err := fieldFloat(summary, "total")
	if err != nil {
		return nil, err
	}
	if total <= 0 {
		return nil, apiError{422, "Cannot cost an empty evaluation"}
	}
	needsTokens := m.inputUSD > 0 || m.outputUSD > 0
	usageKnown := jsonTruthy(summary["usage_complete"])
	vol := float64(volume)
	var modelCalls any
	var tokenCost float64
	known := usageKnown || !needsTokens
	if known {
		tokens, err := fieldObject(summary, "tokens")
		if err != nil {
			return nil, err
		}
		prompt, err := fieldFloat(tokens, "prompt")
		if err != nil {
			return nil, err
		}
		completion, err := fieldFloat(tokens, "completion")
		if err != nil {
			return nil, err
		}
		tokenCost = (float64(prompt*m.inputUSD) + float64(completion*m.outputUSD)) / float64(1e6*total)
		modelCalls = float64(tokenCost * m.retry)
	}
	gpu := float64(float64(m.gpuRate*float64(m.gpuCount))*m.provisioned) / vol
	idle := float64(float64(m.gpuRate*float64(m.gpuCount))*(m.provisioned-m.productive)) / vol
	minutes := m.reviewBaseline
	if arm == "with_lessons" {
		minutes = m.reviewLessons
	}
	scoring := float64(m.scoring * m.retry)
	other := m.other / vol
	amortized := m.training / float64(m.amortization)
	review := float64(minutes*m.reviewerRate) / 60
	components := object{
		"model_calls_usd": nil, "scoring_usd": fnum(scoring), "compute_usd": fnum(gpu),
		"other_operations_usd": fnum(other), "training_amortization_usd": fnum(amortized),
		"human_review_usd": fnum(review),
	}
	out := object{
		"components_per_task": components, "idle_compute_usd_per_task": fnum(idle),
		"usd_per_task": nil, "usd_per_success": nil, "monthly_usd": nil, "review_minutes_per_task": fnum(minutes),
		"retry_factor": fnum(m.retry), "usage_complete": usageKnown, "missing": []any{"provider_token_usage"},
	}
	if !known {
		return out, nil
	}
	components["model_calls_usd"] = fnum(modelCalls.(float64))
	perTask := pySum([]float64{modelCalls.(float64), scoring, gpu, other, amortized, review})
	passed, err := fieldFloat(summary, "passed")
	if err != nil {
		return nil, err
	}
	out["missing"] = []any{}
	out["usd_per_task"] = fnum(perTask)
	out["monthly_usd"] = fnum(float64(perTask * vol))
	if rate := passed / total; rate != 0 {
		out["usd_per_success"] = fnum(perTask / rate)
	}
	return out, nil
}

type scoredRow struct {
	row   object
	cost  float64
	p95   float64
	label string
}

func scoreReport(report, policyRecord object) (object, error) {
	content, _ := policyRecord["content"].(object)
	var errs validationErrors
	policy, errs := parseDecisionPolicy(content)
	if len(errs) > 0 {
		return nil, conflict("Decision record integrity check failed")
	}
	targets, err := fieldObject(report, "targets")
	if err != nil {
		return nil, err
	}
	if len(targets) != len(policy.models) {
		return nil, apiError{422, "Cost policy must cover exactly the report's model targets"}
	}
	for _, m := range policy.models {
		if _, ok := targets[m.target]; !ok {
			return nil, apiError{422, "Cost policy must cover exactly the report's model targets"}
		}
	}
	transport, err := field(report, "transport")
	if err != nil {
		return nil, err
	}
	kind, err := field(report, "evidence_kind")
	if err != nil {
		return nil, err
	}
	var evidence []any
	if transport != "http" {
		evidence = append(evidence, "simulated_evidence")
	}
	if kind != "customer" {
		evidence = append(evidence, "not_customer_evidence")
	}
	if report["evaluation_split"] != "test" {
		evidence = append(evidence, "not_final_test")
	}
	if report["decision_policy_digest"] != policyRecord["digest"] {
		evidence = append(evidence, "policy_not_bound_before_comparison")
	}
	rows := []any{}
	var eligible []scoredRow
	for _, m := range policy.models {
		target, err := fieldObject(targets, m.target)
		if err != nil {
			return nil, err
		}
		if got, err := field(target, "model"); err != nil {
			return nil, err
		} else if got != m.model {
			return nil, apiError{422, "Model identity mismatch for target " + m.target}
		}
		revisionMatches := target["model_revision"] == m.revision
		for _, arm := range []string{"baseline", "with_lessons"} {
			summary, err := fieldObject(target, arm)
			if err != nil {
				return nil, err
			}
			passed, err := fieldFloat(summary, "passed")
			if err != nil {
				return nil, err
			}
			total, err := fieldFloat(summary, "total")
			if err != nil {
				return nil, err
			}
			score, err := fieldFloat(summary, "score")
			if err != nil {
				return nil, err
			}
			interval := wilson(passed, total)
			cost, err := estimateCost(summary, arm, m, policy.monthlyTasks)
			if err != nil {
				return nil, err
			}
			slices, err := fieldObject(summary, "slices")
			if err != nil {
				return nil, err
			}
			latency, err := fieldObject(summary, "latency_ms")
			if err != nil {
				return nil, err
			}
			errorsSeen, err := field(summary, "errors")
			if err != nil {
				return nil, err
			}
			critical, err := field(summary, "critical_failures")
			if err != nil {
				return nil, err
			}
			var reasons []any
			if score < policy.minScore {
				reasons = append(reasons, "below_minimum_score")
			}
			if total < float64(policy.minSamples) {
				reasons = append(reasons, "too_few_cases")
			}
			lower, _ := toFloat(interval[0])
			if lower+1e-12 < policy.minLower {
				reasons = append(reasons, "confidence_bound_below_threshold")
			}
			if jsonTruthy(errorsSeen) {
				reasons = append(reasons, "request_errors")
			}
			if jsonTruthy(critical) {
				reasons = append(reasons, "critical_case_failed")
			}
			for _, name := range sortedObjectKeys(slices) {
				slice, ok := slices[name].(object)
				if !ok {
					return nil, errReport
				}
				sliceScore, err := fieldFloat(slice, "score")
				if err != nil {
					return nil, err
				}
				if sliceScore < policy.minScore {
					reasons = append(reasons, "slice_below_threshold")
					break
				}
			}
			if arm == "with_lessons" {
				failures, err := field(target, "new_failures")
				if err != nil {
					return nil, err
				}
				if jsonTruthy(failures) {
					reasons = append(reasons, "guidance_introduced_regressions")
				}
				coverage, err := fieldObject(report, "coverage")
				if err != nil {
					return nil, err
				}
				gates, err := field(coverage, "gate_reasons")
				if err != nil {
					return nil, err
				}
				list, ok := gates.([]any)
				if !ok {
					return nil, errReport
				}
				reasons = append(reasons, list...)
			}
			if !revisionMatches {
				reasons = append(reasons, "model_revision_not_verified")
			}
			perSuccess, available := cost["usd_per_success"].(json.Number)
			var successCost float64
			if !available {
				reasons = append(reasons, "cost_or_success_rate_unavailable")
			} else {
				successCost, _ = toFloat(perSuccess)
				if policy.maxUSD != nil && successCost > *policy.maxUSD {
					reasons = append(reasons, "cost_over_budget")
				}
			}
			p95 := math.NaN()
			if policy.maxP95 != nil || available {
				if v, ok := latency["p95"]; ok && v != nil {
					p95, err = toFloat(v)
					if err != nil {
						return nil, err
					}
				}
			}
			if policy.maxP95 != nil {
				if math.IsNaN(p95) {
					return nil, errReport
				}
				if p95 > *policy.maxP95 {
					reasons = append(reasons, "latency_over_limit")
				}
			}
			if reasons == nil {
				reasons = []any{}
			}
			row := object{
				"target": m.target, "model": m.model, "model_revision": m.revision, "category": m.category,
				"arm": arm, "score": summary["score"], "passed": summary["passed"], "total": summary["total"],
				"confidence_interval_95": interval, "latency_ms": latency, "critical_failures": critical,
				"slices": slices, "cost": cost, "criteria_passed": len(reasons) == 0, "reasons": reasons,
			}
			rows = append(rows, row)
			if len(reasons) == 0 {
				if math.IsNaN(p95) {
					return nil, errReport
				}
				eligible = append(eligible, scoredRow{row, successCost, p95, m.target + "\x00" + arm})
			}
		}
	}
	sort.SliceStable(eligible, func(i, j int) bool {
		a, b := eligible[i], eligible[j]
		if a.cost != b.cost {
			return a.cost < b.cost
		}
		if a.p95 != b.p95 {
			return a.p95 < b.p95
		}
		return a.label < b.label
	})
	var selected any
	recommendation := object{"action": "review_failures", "selected": nil,
		"reasons": []any{"no_candidate_passes_quality_cost_and_latency_requirements"}}
	if len(eligible) > 0 {
		pick := eligible[0].row
		selected = object{"target": pick["target"], "arm": pick["arm"], "category": pick["category"]}
		recommendation = object{"action": "use_" + str(pick["category"]), "selected": selected,
			"reasons": []any{"lowest_estimated_cost_among_candidates_passing_policy"}}
	}
	if len(evidence) > 0 {
		recommendation = object{"action": "collect_qualified_evidence", "selected": nil, "reasons": evidence}
	}
	reportDigest, err := canonicalJSON(report)
	if err != nil {
		return nil, err
	}
	split := report["evaluation_split"]
	if _, ok := report["evaluation_split"]; !ok {
		split = "unknown"
	}
	return object{
		"report_id": report["id"], "report_digest": hash(reportDigest), "policy_id": policyRecord["id"],
		"policy_digest": policyRecord["digest"], "name": policy.name, "price_date": policy.priceDate,
		"price_source": policy.priceSource, "monthly_tasks": inum(policy.monthlyTasks),
		"evidence_kind": kind, "transport": transport, "evaluation_split": split, "rows": rows,
		"scenario_pick": selected, "recommendation": recommendation, "production_changed": false,
		"limitations": []any{
			"Cost inputs, categories and revisions are operator declarations, not attestation.",
			"Retry and review assumptions do not alter the observed single-attempt quality score.",
			"GPU costs include all provisioned hours; idle cost is a subset, not an extra charge.",
			"Failed requests may be billed. Such errors block a recommendation.",
			"Wilson intervals describe these cases, not guaranteed future performance.",
			"A test label asserts a holdout. Independent collection still needs verification.",
			"With-lessons means prompt guidance, not evidence that weights were trained.",
		},
	}, nil
}

func sortedObjectKeys(m object) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}
