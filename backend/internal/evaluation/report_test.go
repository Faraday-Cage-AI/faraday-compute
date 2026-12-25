package evaluation

import (
	"strings"
	"testing"
)

const harborReport = `{
  "execution_contract": {"engine": "harbor"},
  "model": "candidate",
  "dataset_sha256": "7e57000000000000000000000000000000000000000000000000000000000000",
  "metric": "exact_match",
  "total": 20, "passed": 19, "errors": 0,
  "score": 0.95, "min_score": 0.9, "gate_passed": true,
  "evaluation_elapsed_ms": 81234,
  "model_requests": 20, "endpoint_invocations": 20, "max_batch_used": 1,
  "tokens": {"prompt": 100, "completion": 40},
  "latency_ms": {"p50": 3000.5, "p95": 7000.25}
}`

// A Harbor gate report has the fields of an evaluation report but no
// schema_version or failure_counts, and it must pass the same checks.
func TestHarborReportsPassTheSameChecks(t *testing.T) {
	r, err := ParseReport([]byte(harborReport))
	if err != nil {
		t.Fatal(err)
	}
	if !r.Passing() {
		t.Fatalf("a consistent passing Harbor report must pass: %v", r.Check())
	}
	if r.LatencyMS.P50 != 3000.5 || r.LatencyMS.P95 != 7000.25 {
		t.Fatalf("latency %+v", r.LatencyMS)
	}
	if r.EvaluationElapsedMS != 81234 || r.Tokens.Prompt != 100 || r.Tokens.Completion != 40 {
		t.Fatalf("runtime %v, tokens %+v", r.EvaluationElapsedMS, r.Tokens)
	}
	failing := strings.NewReplacer(`"passed": 19`, `"passed": 17`, `"score": 0.95`, `"score": 0.85`, `"gate_passed": true`, `"gate_passed": false`).Replace(harborReport)
	f, err := ParseReport([]byte(failing))
	if err != nil {
		t.Fatal(err)
	}
	if f.Passing() || f.Check() != nil {
		t.Fatalf("a consistent failing report is valid but does not pass: %v", f.Check())
	}
}

func TestAReportCannotVouchForItself(t *testing.T) {
	swap := func(from, to string) string { return strings.Replace(harborReport, from, to, 1) }
	parsed := map[string]string{
		"the flag forged over a low score":  swap(`"passed": 19`, `"passed": 17`),
		"the flag forged over a failure":    swap(`"errors": 0`, `"errors": 1`),
		"a score that is not passed/total":  swap(`"score": 0.95`, `"score": 0.96`),
		"counts that exceed the total":      swap(`"passed": 19`, `"passed": 21`),
		"a bar above one":                   swap(`"min_score": 0.9`, `"min_score": 1.5`),
		"no dataset digest":                 swap(`7e57000000000000000000000000000000000000000000000000000000000000`, `latest`),
		"an unknown metric":                 swap(`"exact_match"`, `"vibes"`),
		"failure counts that do not add up": swap(`"errors": 0`, `"errors": 0, "failure_counts": {"timeout": 2}`),
		"an invented failure kind": strings.Replace(
			swap(`"errors": 0`, `"errors": 2, "passed": 18, "score": 0.9, "failure_counts": {"my own words": 2}`),
			`"gate_passed": true`, `"gate_passed": false`, 1),
	}
	for name, doc := range parsed {
		r, err := ParseReport([]byte(doc))
		if err != nil {
			t.Fatalf("%s: %v", name, err)
		}
		if r.Check() == nil || r.Passing() {
			t.Errorf("%s: accepted", name)
		}
	}
	unreadable := map[string]string{
		"a number for the verdict":  swap(`"gate_passed": true`, `"gate_passed": 1`),
		"a text verdict":            swap(`"gate_passed": true`, `"gate_passed": "true"`),
		"a fractional count":        swap(`"passed": 19`, `"passed": 19.0`),
		"a negative count":          swap(`"errors": 0`, `"errors": -1`),
		"no model":                  swap(`"model": "candidate",`, ``),
		"not an object":             `[1]`,
		"NaN for the score":         swap(`"score": 0.95`, `"score": NaN`),
		"text for the bar":          swap(`"min_score": 0.9`, `"min_score": "0.9"`),
		"failure counts of zero":    swap(`"errors": 0`, `"errors": 0, "failure_counts": {"timeout": 0}`),
		"failure counts as a list":  swap(`"errors": 0`, `"errors": 0, "failure_counts": [1]`),
		"not JSON at all":           `passed`,
		"a count past 32-bit range": swap(`"total": 20`, `"total": 4294967296`),
	}
	for name, doc := range unreadable {
		if _, err := ParseReport([]byte(doc)); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}
