// Package evaluation decides whether a trained checkpoint is good enough to
// release. It ports the Python operator's scoring (evaluator.py), the final-test
// criteria (workflow_evaluations.py), the paired comparison
// (workflow_comparisons.py) and the release gates (release_gates.py,
// checkpoint_comparison.py), and it adds the one rule the rest depend on: a
// checkpoint is promoted only on the strength of a passing evaluation of that
// exact artifact, and the database refuses a promotion that has none.
//
// Everything here except Store is pure: it makes no model request, reads no
// clock of its own and touches no file. The caller supplies the completion
// function, the clock and the evidence, so a test can run the same cases
// against a fixture and compare the result with what Python produced.
package evaluation

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
	"unicode/utf8"
)

// Metrics a case can be scored with.
const (
	ExactMatch = "exact_match"
	Contains   = "contains"
	JSONMatch  = "json_match"
)

// Limits of a dataset file and a case count, as in Python.
const (
	MaxDatasetBytes = 64 * 1024 * 1024
	MaxSamples      = 10000
)

// ErrUnknownMetric is returned for a metric the gate does not define.
var ErrUnknownMetric = errors.New("Unknown metric")

// ScoreAnswer says whether an answer matches the expected text under a metric.
// An expected value that is not JSON never matches under json_match.
func ScoreAnswer(actual, expected, metric string) (bool, error) {
	switch metric {
	case ExactMatch:
		return pyStrip(actual) == pyStrip(expected), nil
	case Contains:
		return strings.Contains(pyStrip(actual), pyStrip(expected)), nil
	case JSONMatch:
		a, err := parse(actual)
		if err != nil {
			return false, nil
		}
		e, err := parse(expected)
		if err != nil {
			return false, nil
		}
		return equal(a, e), nil
	}
	return false, ErrUnknownMetric
}

// Case is one held-out example.
type Case struct {
	ID       string
	Input    string
	Expected string
}

// LoadCases reads a reviewed dataset: JSON lines of exactly id, input and
// expected, all nonempty strings, ids unique. The bytes must hash to
// expectedSHA256 before anything is read, so a changed file is never scored.
// At most maxSamples cases are returned, in file order.
func LoadCases(data []byte, expectedSHA256 string, maxSamples int, metric string) ([]Case, error) {
	if len(data) > MaxDatasetBytes {
		return nil, errors.New("Dataset exceeds 64 MiB")
	}
	if sum := sha256.Sum256(data); hex.EncodeToString(sum[:]) != expectedSHA256 {
		return nil, errors.New("Dataset SHA-256 does not match the reviewed dataset")
	}
	if !utf8.Valid(data) {
		return nil, errors.New("Dataset is not valid UTF-8")
	}
	var cases []Case
	ids := map[string]bool{}
	for _, line := range pyLines(string(data)) {
		if pyStrip(line) == "" {
			continue
		}
		row, err := parse(line)
		if err != nil {
			return nil, err
		}
		if row.kind != kObject || len(row.obj) != 3 {
			return nil, errors.New("Each dataset row must contain only id, input, and expected")
		}
		var fields [3]string
		for i, key := range []string{"id", "input", "expected"} {
			v, ok := row.obj[key]
			if !ok {
				return nil, errors.New("Each dataset row must contain only id, input, and expected")
			}
			if v.kind != kString || pyStrip(v.s) == "" {
				return nil, errors.New("Dataset fields must be nonempty strings")
			}
			fields[i] = v.s
		}
		if ids[fields[0]] {
			return nil, errors.New("Dataset case ids must be unique")
		}
		if metric == JSONMatch {
			if _, err := parse(fields[2]); err != nil {
				return nil, fmt.Errorf("expected answer is not JSON: %w", err)
			}
		}
		ids[fields[0]] = true
		cases = append(cases, Case{ID: fields[0], Input: fields[1], Expected: fields[2]})
		if len(cases) >= maxSamples {
			break
		}
	}
	if len(cases) == 0 {
		return nil, errors.New("Dataset is empty")
	}
	return cases, nil
}
