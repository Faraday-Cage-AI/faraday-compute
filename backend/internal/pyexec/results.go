package pyexec

import (
	"encoding/json"
	"errors"
	"fmt"
	"slices"
)

type fields map[string]json.RawMessage

func (f fields) str(name string) (string, error) {
	var s string
	raw, ok := f[name]
	if !ok || json.Unmarshal(raw, &s) != nil {
		return "", fmt.Errorf("%s must be a string", name)
	}
	return s, nil
}

func (f fields) digest(name string) (string, error) {
	s, err := f.str(name)
	if err == nil && !digestRE.MatchString(s) {
		err = fmt.Errorf("%s must be a SHA-256 digest", name)
	}
	return s, err
}

// count reads a non-negative whole number. JSON has one number type, so 3.0 is
// accepted as 3 but 3.5, a string and null are not.
func (f fields) count(name string) (int, error) {
	var n float64
	raw, ok := f[name]
	if !ok || json.Unmarshal(raw, &n) != nil || n < 0 || n != float64(int64(n)) || n > 1e9 {
		return 0, fmt.Errorf("%s must be a non-negative integer", name)
	}
	return int(n), nil
}

func (f fields) number(name string) (float64, error) {
	var n float64
	raw, ok := f[name]
	if !ok || json.Unmarshal(raw, &n) != nil || n < 0 {
		return 0, fmt.Errorf("%s must be a non-negative number", name)
	}
	return n, nil
}

func (f fields) object(name string) (fields, error) {
	var o fields
	raw, ok := f[name]
	if !ok || json.Unmarshal(raw, &o) != nil || o == nil {
		return nil, fmt.Errorf("%s must be an object", name)
	}
	return o, nil
}

func (f fields) zero(name string, want any) error {
	raw, ok := f[name]
	var got any
	if !ok || json.Unmarshal(raw, &got) != nil || got != want {
		return fmt.Errorf("%s must be %v", name, want)
	}
	return nil
}

func firstError(errs ...error) error { return errors.Join(errs...) }

func checkCPUTrial(spec Spec, f fields) error {
	var in struct {
		ExpectedDev string `json:"expected_dev_sha256"`
		Mode        string `json:"mode"`
	}
	if err := json.Unmarshal(spec.Inputs, &in); err != nil {
		return err
	}
	if _, err := f.digest("dataset_id"); err != nil {
		return err
	}
	dev, err := f.digest("dev_sha256")
	if err != nil {
		return err
	}
	mode, err := f.str("mode")
	if err != nil {
		return err
	}
	method, err := f.str("method")
	if err != nil {
		return err
	}
	if dev != in.ExpectedDev || mode != in.Mode {
		return errors.New("result is for a different dev split or mode than was requested")
	}
	if !slices.Contains([]string{"field_reader", "word_classifier", "numeric_comparison", "order_tree"}, method) ||
		(mode == "records") != (method == "field_reader") {
		return errors.New("method does not fit the mode")
	}
	// Both promises are what makes a CPU trial private: no provider was called
	// and nothing was kept.
	if err := firstError(f.zero("provider_requests", float64(0)), f.zero("retained", false)); err != nil {
		return err
	}
	if _, probe := f["prediction"]; probe {
		p, err := f.object("prediction")
		if err != nil {
			return err
		}
		if _, ok := p["baseline"]; !ok {
			return errors.New("prediction needs baseline")
		}
		if _, ok := p["candidate"]; !ok {
			return errors.New("prediction needs candidate")
		}
		return nil
	}
	return checkScores(f)
}

func checkScores(f fields) error {
	if err := f.zero("split", "dev"); err != nil {
		return err
	}
	counts := map[string]int{}
	for _, name := range []string{"train", "dev", "test_reserved", "fixed", "regressed"} {
		n, err := f.count(name)
		if err != nil {
			return err
		}
		counts[name] = n
	}
	if counts["train"] < 1 || counts["dev"] < 1 || counts["train"]+counts["dev"]+counts["test_reserved"] > 1000 {
		return errors.New("train, dev and test_reserved counts are out of range")
	}
	if _, err := f.number("fit_ms"); err != nil {
		return err
	}
	correct := map[string]int{}
	for _, name := range []string{"baseline", "candidate"} {
		s, err := f.object(name)
		if err != nil {
			return err
		}
		n, err := s.count("correct")
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		p50, err := s.number("p50_ms")
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		p95, err := s.number("p95_ms")
		if err != nil {
			return fmt.Errorf("%s: %w", name, err)
		}
		if p95 < p50 || n > counts["dev"] {
			return fmt.Errorf("%s score is inconsistent", name)
		}
		correct[name] = n
	}
	if correct["baseline"]+counts["fixed"]-counts["regressed"] != correct["candidate"] ||
		correct["baseline"] < counts["regressed"] ||
		correct["baseline"]+counts["fixed"] > counts["dev"] {
		return errors.New("fixed and regressed do not reconcile baseline with candidate")
	}
	return nil
}

func checkHarbor(spec Spec, f fields) error {
	var in struct {
		Split   string   `json:"split"`
		TaskIDs []string `json:"task_ids"`
	}
	if err := json.Unmarshal(spec.Inputs, &in); err != nil {
		return err
	}
	if v, err := f.str("harbor_version"); err != nil || v == "" {
		return errors.New("harbor_version must be a non-empty string")
	}
	if _, err := f.digest("dataset_sha256"); err != nil {
		return err
	}
	if split, err := f.str("split"); err != nil || split != in.Split {
		return errors.New("result is for a different split than was requested")
	}
	var ids []string
	if json.Unmarshal(f["task_ids"], &ids) != nil || !slices.Equal(ids, in.TaskIDs) {
		return errors.New("task_ids do not match the request")
	}
	if n, err := f.count("checked"); err != nil || n != len(in.TaskIDs) {
		return errors.New("checked does not match the number of requested tasks")
	}
	if err := f.zero("model_requests", float64(0)); err != nil {
		return err
	}
	var trials []struct {
		TaskID *string `json:"task_id"`
		Passed *bool   `json:"passed"`
		Error  *bool   `json:"error"`
	}
	if json.Unmarshal(f["trials"], &trials) != nil || len(trials) != len(ids) {
		return errors.New("trials must list one entry per requested task")
	}
	all := true
	for i, t := range trials {
		if t.TaskID == nil || t.Passed == nil || t.Error == nil || *t.TaskID != ids[i] {
			return errors.New("trials are incomplete or out of order")
		}
		all = all && *t.Passed
	}
	var passed bool
	if raw, ok := f["passed"]; !ok || json.Unmarshal(raw, &passed) != nil || passed != all {
		return errors.New("passed does not match the trials")
	}
	return nil
}

// HarborPassed revalidates persisted worker evidence against the reviewed task
// selection and dataset. A trial with an execution error cannot pass.
func HarborPassed(spec Spec, raw json.RawMessage, dataset string) (bool, error) {
	if spec.Kind != HarborCheck {
		return false, errors.New("expected a Harbor check")
	}
	if _, err := validateResult(spec, raw); err != nil {
		return false, err
	}
	var h struct {
		Environment string `json:"environment_id"`
		Dataset     string `json:"dataset_sha256"`
		Passed      bool
		Trials      []struct{ Error bool }
	}
	if err := json.Unmarshal(raw, &h); err != nil {
		return false, err
	}
	for _, a := range spec.Artifacts {
		if a.Kind == "environments" && a.ID != h.Environment {
			return false, errors.New("Harbor environment changed")
		}
	}
	if h.Dataset != dataset {
		return false, errors.New("Harbor dataset changed")
	}
	for _, trial := range h.Trials {
		if trial.Error {
			return false, nil
		}
	}
	return h.Passed, nil
}
