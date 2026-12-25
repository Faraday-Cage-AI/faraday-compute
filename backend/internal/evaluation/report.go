package evaluation

import (
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"regexp"
	"sort"
)

// Report is the receipt of one evaluation: what was scored, the counts, and
// whether the gate passed. It is the document every release rule reads, so
// ParseReport is strict about it and Check recomputes the verdict from the
// counts instead of trusting GatePassed.
type Report struct {
	SchemaVersion int `json:"schema_version"`
	// EvaluationElapsedMS is the whole window, not the sum of request times.
	EvaluationElapsedMS float64 `json:"evaluation_elapsed_ms"`
	UsageIncomplete     bool    `json:"usage_incomplete,omitempty"`
	BatchSize           int     `json:"batch_size,omitempty"`
	Batches             int     `json:"batches,omitempty"`
	Model               string  `json:"model"`
	DatasetSHA256       string  `json:"dataset_sha256"`
	Metric              string  `json:"metric"`
	Total               int     `json:"total"`
	Passed              int     `json:"passed"`
	Errors              int     `json:"errors"`
	// FailureCounts partitions the failed cases by a fixed, non-sensitive label.
	FailureCounts map[string]int `json:"failure_counts,omitempty"`
	Score         float64        `json:"score"`
	MinScore      float64        `json:"min_score"`
	GatePassed    bool           `json:"gate_passed"`
	LatencyMS     Latency        `json:"latency_ms"`
	Tokens        Tokens         `json:"tokens"`

	// Raw is the document as it was read or written. Fields this package does
	// not model (raw order checks, synthetic diagnostics, Harbor evidence) stay
	// in it, and it is what the database keeps.
	Raw json.RawMessage `json:"-"`
}

// Latency is the per-case time in milliseconds.
type Latency struct {
	P50 float64 `json:"p50"`
	P95 float64 `json:"p95"`
}

// Tokens is the usage the provider reported.
type Tokens struct {
	Prompt     int `json:"prompt"`
	Completion int `json:"completion"`
}

// Failure kinds. A report may only name these, never a provider's own text.
var failureKinds = map[string]bool{
	"length_limit": true, "empty_reply": true, "non_text": true, "invalid_response": true,
	"invalid_usage": true, "incomplete_batch": true, "timeout": true, "request_failed": true,
}

var digest = regexp.MustCompile(`^[0-9a-f]{64}$`)

// GateFor is the gate: every case answered, and enough of them right.
func GateFor(passed, total, errors int, minScore float64) bool {
	return float64(passed)/float64(total) >= minScore && errors == 0
}

// ParseReport reads a stored or received report. Counts must be whole numbers,
// the verdict must be a boolean, and a number never stands for a boolean.
func ParseReport(raw []byte) (Report, error) {
	v, err := parse(string(raw))
	if err != nil {
		return Report{}, errors.New("evaluation report is not valid JSON")
	}
	if v.kind != kObject {
		return Report{}, errors.New("evaluation report is not an object")
	}
	r := Report{Raw: append(json.RawMessage(nil), raw...)}
	str := func(key string) (string, error) {
		f, ok := v.obj[key]
		if !ok || f.kind != kString {
			return "", fmt.Errorf("evaluation report has no text %s", key)
		}
		return f.s, nil
	}
	count := func(key string) (int, error) {
		f, ok := v.obj[key]
		if !ok || f.kind != kInt || !f.i.IsInt64() || f.i.Int64() < 0 || f.i.Int64() > math.MaxInt32 {
			return 0, fmt.Errorf("evaluation report has no whole count %s", key)
		}
		return int(f.i.Int64()), nil
	}
	number := func(key string) (float64, error) {
		f, ok := v.obj[key]
		switch {
		case !ok:
		case f.kind == kInt:
			x, _ := new(bigFloat).SetInt(f.i).Float64()
			return x, nil
		case f.kind == kFloat && !math.IsNaN(f.f) && !math.IsInf(f.f, 0):
			return f.f, nil
		}
		return 0, fmt.Errorf("evaluation report has no number %s", key)
	}
	if r.Model, err = str("model"); err != nil {
		return Report{}, err
	}
	if r.DatasetSHA256, err = str("dataset_sha256"); err != nil {
		return Report{}, err
	}
	if r.Metric, err = str("metric"); err != nil {
		return Report{}, err
	}
	for key, dst := range map[string]*int{"total": &r.Total, "passed": &r.Passed, "errors": &r.Errors} {
		if *dst, err = count(key); err != nil {
			return Report{}, err
		}
	}
	if r.Score, err = number("score"); err != nil {
		return Report{}, err
	}
	if r.MinScore, err = number("min_score"); err != nil {
		return Report{}, err
	}
	gate, ok := v.obj["gate_passed"]
	if !ok || gate.kind != kBool {
		return Report{}, errors.New("evaluation report has no verdict")
	}
	r.GatePassed = gate.b
	if f, ok := v.obj["schema_version"]; ok && f.kind == kInt && f.i.IsInt64() {
		r.SchemaVersion = int(f.i.Int64())
	}
	// Optional fields. Harbor receipts may leave them out or shape them
	// differently, so one that is absent or malformed reads as zero. None of
	// them decides a release; Raw keeps the document as received.
	if x, ok := v.obj["evaluation_elapsed_ms"]; ok {
		switch {
		case x.kind == kFloat && !math.IsNaN(x.f) && !math.IsInf(x.f, 0):
			r.EvaluationElapsedMS = x.f
		case x.kind == kInt:
			r.EvaluationElapsedMS, _ = new(bigFloat).SetInt(x.i).Float64()
		}
	}
	if x, ok := v.obj["usage_incomplete"]; ok && x.kind == kBool {
		r.UsageIncomplete = x.b
	}
	optionalCount := func(f *value) int {
		if f.kind == kInt && f.i.IsInt64() && f.i.Int64() >= 0 && f.i.Int64() <= math.MaxInt32 {
			return int(f.i.Int64())
		}
		return 0
	}
	if x, ok := v.obj["batch_size"]; ok {
		r.BatchSize = optionalCount(x)
	}
	if x, ok := v.obj["batches"]; ok {
		r.Batches = optionalCount(x)
	}
	if f, ok := v.obj["tokens"]; ok && f.kind == kObject {
		if x, ok := f.obj["prompt"]; ok {
			r.Tokens.Prompt = optionalCount(x)
		}
		if x, ok := f.obj["completion"]; ok {
			r.Tokens.Completion = optionalCount(x)
		}
	}
	if f, ok := v.obj["latency_ms"]; ok && f.kind == kObject {
		for key, dst := range map[string]*float64{"p50": &r.LatencyMS.P50, "p95": &r.LatencyMS.P95} {
			if x, ok := f.obj[key]; ok {
				switch {
				case x.kind == kFloat && !math.IsNaN(x.f) && !math.IsInf(x.f, 0):
					*dst = x.f
				case x.kind == kInt:
					*dst, _ = new(bigFloat).SetInt(x.i).Float64()
				}
			}
		}
	}
	if f, ok := v.obj["failure_counts"]; ok {
		if f.kind != kObject {
			return Report{}, errors.New("evaluation report has invalid failure counts")
		}
		r.FailureCounts = map[string]int{}
		for key, n := range f.obj {
			if n.kind != kInt || !n.i.IsInt64() || n.i.Int64() <= 0 || n.i.Int64() > math.MaxInt32 {
				return Report{}, errors.New("evaluation report has invalid failure counts")
			}
			r.FailureCounts[key] = int(n.i.Int64())
		}
	}
	return r, nil
}

// Check verifies that a report is consistent and that its verdict is the one
// its own numbers give. A report that says it passed with a score below its
// bar, or with failed cases, or whose counts do not add up, is refused: the
// flag alone never releases a checkpoint.
func (r Report) Check() error {
	switch {
	case r.Total < 1:
		return errors.New("evaluation report has no cases")
	case r.Passed+r.Errors > r.Total:
		return errors.New("evaluation report counts do not add up")
	case !digest.MatchString(r.DatasetSHA256):
		return errors.New("evaluation report has no dataset digest")
	case r.Metric != ExactMatch && r.Metric != Contains && r.Metric != JSONMatch:
		return errors.New("evaluation report has an unknown metric")
	case r.MinScore < 0 || r.MinScore > 1:
		return errors.New("evaluation report has an invalid bar")
	case r.Score != float64(r.Passed)/float64(r.Total):
		return errors.New("evaluation report score does not match its counts")
	case r.GatePassed != GateFor(r.Passed, r.Total, r.Errors, r.MinScore):
		return errors.New("evaluation report verdict does not match its counts")
	}
	if len(r.FailureCounts) > 0 {
		sum := 0
		for key, n := range r.FailureCounts {
			if !failureKinds[key] {
				return errors.New("evaluation report has an unknown failure kind")
			}
			sum += n
		}
		if sum != r.Errors {
			return errors.New("evaluation report failure counts do not match its errors")
		}
	}
	return nil
}

// Passing reports whether the report is consistent and passed its gate.
func (r Report) Passing() bool { return r.Check() == nil && r.GatePassed }

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	return keys
}
