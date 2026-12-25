package evaluation

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"reflect"
	"strings"
	"sync"
	"testing"
)

// The expectations in testdata/python_cases.json were written by the real
// Python code (testdata/gen_python_cases.py). These tests run the same inputs
// through the Go port and require identical answers, down to the last bit of
// every float.

var (
	fixtureOnce sync.Once
	fixture     map[string]json.RawMessage
	fixtureErr  error
)

func section[T any](t *testing.T, name string) []T {
	t.Helper()
	fixtureOnce.Do(func() {
		var data []byte
		if data, fixtureErr = os.ReadFile("testdata/python_cases.json"); fixtureErr == nil {
			fixtureErr = json.Unmarshal(data, &fixture)
		}
	})
	if fixtureErr != nil {
		t.Fatalf("read fixture: %v", fixtureErr)
	}
	raw, ok := fixture[name]
	if !ok {
		t.Fatalf("fixture has no %q section", name)
	}
	var out []T
	if err := json.Unmarshal(raw, &out); err != nil {
		t.Fatalf("decode %s: %v", name, err)
	}
	if len(out) == 0 {
		t.Fatalf("section %s is empty", name)
	}
	return out
}

// sameJSON requires got and want to decode to the same value. Numbers compare
// as float64, so a float that differs in its last bit fails.
func sameJSON(t *testing.T, label string, got any, want json.RawMessage) {
	t.Helper()
	encoded, err := json.Marshal(got)
	if err != nil {
		t.Fatalf("%s: encode: %v", label, err)
	}
	var g, w any
	if err := json.Unmarshal(encoded, &g); err != nil {
		t.Fatalf("%s: %v", label, err)
	}
	if err := json.Unmarshal(want, &w); err != nil {
		t.Fatalf("%s: %v", label, err)
	}
	if !reflect.DeepEqual(g, w) {
		t.Fatalf("%s differs from Python\n go:     %s\n python: %s", label, clip(string(encoded)), clip(string(want)))
	}
}

func clip(s string) string {
	if len(s) > 1500 {
		return s[:1500] + "…"
	}
	return s
}

func TestScoreMatchesPython(t *testing.T) {
	type tc struct {
		Metric, Actual, Expected string
		Want                     bool
	}
	cases := section[tc](t, "score")
	for _, c := range cases {
		got, err := ScoreAnswer(c.Actual, c.Expected, c.Metric)
		if err != nil {
			t.Fatalf("%s(%q, %q): %v", c.Metric, clip(c.Actual), clip(c.Expected), err)
		}
		if got != c.Want {
			t.Fatalf("%s(%q, %q) = %v, Python says %v", c.Metric, clip(c.Actual), clip(c.Expected), got, c.Want)
		}
	}
	t.Logf("%d scoring cases", len(cases))
}

func TestScoreRejectsUnknownMetric(t *testing.T) {
	if _, err := ScoreAnswer("a", "a", "fuzzy"); !errors.Is(err, ErrUnknownMetric) {
		t.Fatalf("err = %v, want ErrUnknownMetric", err)
	}
}

func TestLoadCasesMatchesPython(t *testing.T) {
	type want struct {
		OK      bool        `json:"ok"`
		Cases   [][3]string `json:"cases"`
		Message string      `json:"message"`
	}
	type tc struct {
		Text   string `json:"text"`
		SHA256 string `json:"sha256"`
		Metric string `json:"metric"`
		Max    int    `json:"max"`
		Want   want   `json:"want"`
	}
	for i, c := range section[tc](t, "load") {
		data, err := hex.DecodeString(c.Text)
		if err != nil {
			t.Fatal(err)
		}
		cases, err := LoadCases(data, c.SHA256, c.Max, c.Metric)
		if !c.Want.OK {
			if err == nil {
				t.Fatalf("case %d: Go accepted a dataset Python rejects", i)
			}
			// Python's own messages are part of the contract; an error from
			// the JSON or text decoder is only required to be an error.
			if c.Want.Message != "" && err.Error() != c.Want.Message {
				t.Fatalf("case %d: error %q, Python says %q", i, err, c.Want.Message)
			}
			continue
		}
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		if len(cases) != len(c.Want.Cases) {
			t.Fatalf("case %d: %d cases, Python has %d", i, len(cases), len(c.Want.Cases))
		}
		for j, k := range cases {
			if [3]string{k.ID, k.Input, k.Expected} != c.Want.Cases[j] {
				t.Fatalf("case %d row %d: %+v, Python has %q", i, j, k, c.Want.Cases[j])
			}
		}
	}
}

func TestEvaluateMatchesPython(t *testing.T) {
	type params struct {
		Metric     string   `json:"metric"`
		MinScore   *float64 `json:"min_score"`
		MaxSamples *int     `json:"max_samples"`
		BatchSize  *int     `json:"batch_size"`
	}
	type tc struct {
		Name    string                     `json:"name"`
		Dataset string                     `json:"dataset"`
		SHA256  string                     `json:"sha256"`
		Params  params                     `json:"params"`
		Steps   []float64                  `json:"steps"`
		Replies map[string]json.RawMessage `json:"replies"`
		Want    json.RawMessage            `json:"want"`
	}
	for _, c := range section[tc](t, "evaluate") {
		t.Run(c.Name, func(t *testing.T) {
			p := Params{
				Model: "m", Metric: ExactMatch, MinScore: 0.9, MaxSamples: 100,
				MaxTokens: 256, RequestTimeoutSeconds: 60, BatchSize: 1,
			}
			if c.Params.Metric != "" {
				p.Metric = c.Params.Metric
			}
			if c.Params.MinScore != nil {
				p.MinScore = *c.Params.MinScore
			}
			if c.Params.MaxSamples != nil {
				p.MaxSamples = *c.Params.MaxSamples
			}
			if c.Params.BatchSize != nil {
				p.BatchSize = *c.Params.BatchSize
			}
			n, now := 0, 0.0
			p.Clock = func() float64 {
				now += c.Steps[n%len(c.Steps)]
				n++
				return now
			}
			cases, err := LoadCases([]byte(c.Dataset), c.SHA256, p.MaxSamples, p.Metric)
			if err != nil {
				t.Fatal(err)
			}
			// Replies are scripted by case id; the request names its case by prompt.
			byInput := map[string]json.RawMessage{}
			for _, k := range cases {
				byInput[k.Input] = c.Replies[k.ID]
			}
			complete := func(_ context.Context, group []Request) ([][]byte, error) {
				short := false
				out := make([][]byte, 0, len(group))
				for _, r := range group {
					spec := byInput[r.Messages[0].Content]
					if len(spec) == 0 || string(spec) == "null" {
						out = append(out, []byte("{}"))
						continue
					}
					var s struct {
						Raw   string `json:"raw"`
						Error string `json:"error"`
						Short bool   `json:"short"`
					}
					if err := json.Unmarshal(spec, &s); err != nil {
						t.Fatal(err)
					}
					short = short || s.Short
					switch {
					case s.Error == "timeout":
						return nil, context.DeadlineExceeded
					case s.Error == "oserror":
						return nil, errors.New("down")
					case s.Error == "valueerror":
						return nil, errors.New("bad")
					case s.Error == "badjson":
						return nil, &Failure{Kind: "invalid_response", Message: "bad json"}
					case strings.HasPrefix(s.Error, "failure:"):
						return nil, &Failure{Kind: strings.TrimPrefix(s.Error, "failure:"), Message: "scripted"}
					}
					out = append(out, []byte(s.Raw))
				}
				if short {
					out = out[:len(out)-1]
				}
				return out, nil
			}
			rep, err := Evaluate(context.Background(), p, cases, c.SHA256, complete)
			if err != nil {
				t.Fatal(err)
			}
			sameJSON(t, "report", rep, c.Want)
			// What Evaluate writes is what the release rules will read back.
			back, err := ParseReport(rep.Raw)
			if err != nil {
				t.Fatalf("own report does not parse: %v", err)
			}
			if err := back.Check(); err != nil {
				t.Fatalf("own report does not check: %v", err)
			}
			if got, want := withoutRaw(back), withoutRaw(rep); !reflect.DeepEqual(got, want) {
				t.Fatalf("own report reads back as %+v, wrote %+v", got, want)
			}
		})
	}
}

func TestMersenneTwisterMatchesPython(t *testing.T) {
	type tc struct {
		N      int   `json:"n"`
		Values []int `json:"values"`
	}
	for _, c := range section[tc](t, "randrange") {
		m := newMT19937(Seed)
		for i, want := range c.Values {
			if got := m.randBelow(c.N); got != want {
				t.Fatalf("randrange(%d) draw %d = %d, Python says %d", c.N, i, got, want)
			}
		}
	}
}

func TestGroupLowerBoundMatchesPython(t *testing.T) {
	rows := section[[3]float64](t, "lower_bound")
	for _, r := range rows {
		p, c := int(r[0]), int(r[1])
		got := GroupLowerBound(p, c)
		if got == nil || *got != r[2] {
			t.Fatalf("GroupLowerBound(%d, %d) = %v, Python says %v", p, c, got, r[2])
		}
	}
	if GroupLowerBound(0, 0) != nil {
		t.Fatal("no groups must have no bound")
	}
}

func TestDecimalQuotientMatchesPython(t *testing.T) {
	for _, r := range section[[3]any](t, "quotient") {
		a, b, want := int(r[0].(float64)), int(r[1].(float64)), r[2].(string)
		if got := DecimalQuotient(a, b); got != want {
			t.Fatalf("DecimalQuotient(%d, %d) = %s, Python says %s", a, b, got, want)
		}
	}
}

func TestPairedSummaryMatchesPython(t *testing.T) {
	type tc struct {
		Name      string                              `json:"name"`
		Grouped   map[string]map[string][][3]*float64 `json:"grouped"`
		Baseline  string                              `json:"baseline"`
		Overheads map[string]*float64                 `json:"overheads"`
		Want      json.RawMessage                     `json:"want"`
	}
	for _, c := range section[tc](t, "paired") {
		t.Run(c.Name, func(t *testing.T) {
			grouped := map[string]map[string][]Trial{}
			for g, by := range c.Grouped {
				grouped[g] = map[string][]Trial{}
				for m, trials := range by {
					for _, x := range trials {
						grouped[g][m] = append(grouped[g][m], Trial{Passed: int(*x[0]), Ms: x[1], Charge: x[2]})
					}
				}
			}
			sameJSON(t, "summary", PairedSummary(grouped, c.Baseline, c.Overheads), c.Want)
		})
	}
}

func chargeMap(t *testing.T, rows [][4]any) map[ChargeKey]float64 {
	t.Helper()
	out := map[ChargeKey]float64{}
	for _, r := range rows {
		// Python keys a trial by the raw batch id; Go prefixes its type.
		batch := "null"
		if s, ok := r[1].(string); ok {
			batch = "s:" + s
		}
		out[ChargeKey{Model: r[0].(string), Batch: batch, TaskID: r[2].(string)}] = r[3].(float64)
	}
	return out
}

func TestTrialChargesMatchPython(t *testing.T) {
	type tc struct {
		Name   string          `json:"name"`
		Report json.RawMessage `json:"report"`
		Want   [][4]any        `json:"want"`
	}
	for _, c := range section[tc](t, "charges") {
		t.Run(c.Name, func(t *testing.T) {
			got, err := TrialCharges(c.Report)
			if err != nil {
				t.Fatal(err)
			}
			want := chargeMap(t, c.Want)
			if !reflect.DeepEqual(got, want) {
				t.Fatalf("charges differ\n go:     %v\n python: %v", got, want)
			}
		})
	}
}

func TestComparePairedMatchesPython(t *testing.T) {
	type tc struct {
		Name      string              `json:"name"`
		Models    []string            `json:"models"`
		Reps      int                 `json:"reps"`
		Groups    map[string]string   `json:"groups"`
		Report    json.RawMessage     `json:"report"`
		Unknown   []string            `json:"unknown"`
		Included  []string            `json:"included"`
		Overheads map[string]*float64 `json:"overheads"`
		State     *string             `json:"state"`
		Want      json.RawMessage     `json:"want"`
	}
	type reportCase struct {
		Model      string   `json:"model"`
		BatchID    *string  `json:"batch_id"`
		TaskID     string   `json:"task_id"`
		Phase      string   `json:"phase"`
		Repetition int      `json:"repetition"`
		Passed     bool     `json:"passed"`
		Status     string   `json:"status"`
		ElapsedMS  *float64 `json:"elapsed_ms"`
	}
	set := func(xs []string) map[string]bool {
		m := map[string]bool{}
		for _, x := range xs {
			m[x] = true
		}
		return m
	}
	for _, c := range section[tc](t, "compare_paired") {
		t.Run(c.Name, func(t *testing.T) {
			var report struct {
				Cases []reportCase `json:"cases"`
			}
			if err := json.Unmarshal(c.Report, &report); err != nil {
				t.Fatal(err)
			}
			charges, err := TrialCharges(c.Report)
			if err != nil {
				t.Fatal(err)
			}
			in := PairedInput{
				Baseline: c.Models[0], Models: c.Models, Repetitions: c.Reps, Groups: c.Groups,
				Charges: charges, Overheads: c.Overheads,
				IncludedInference: set(c.Included), UnknownCosts: set(c.Unknown),
			}
			for _, k := range report.Cases {
				if k.Phase != "measured" {
					continue
				}
				in.Measured = append(in.Measured, PairedCase{
					Model: k.Model, Batch: BatchKey(k.BatchID), TaskID: k.TaskID,
					Repetition: k.Repetition, Passed: k.Passed, Status: k.Status, ElapsedMS: k.ElapsedMS,
				})
			}
			summary, err := ComparePaired(in)
			if c.State != nil {
				if *c.State != "unpaired_trials" || !errors.Is(err, ErrUnpaired) {
					t.Fatalf("err = %v, Python says state %s", err, *c.State)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			sameJSON(t, "summary", summary, c.Want)
		})
	}
}

func TestAssessMatchesPython(t *testing.T) {
	type criteria struct {
		MinPassRate          string   `json:"min_pass_rate"`
		MinIndependentGroups int      `json:"min_independent_groups"`
		MinGroupConfidence   string   `json:"min_group_confidence"`
		CriticalTasks        []string `json:"critical_tasks"`
		ToolSlices           []struct {
			Tool        string `json:"tool"`
			MinPassRate string `json:"min_pass_rate"`
		} `json:"tool_slices"`
		MaxRolloutP95MS   *float64 `json:"max_rollout_p95_ms"`
		MaxCostPerPassUSD *string  `json:"max_cost_per_pass_usd"`
	}
	type tc struct {
		Name     string     `json:"name"`
		Criteria criteria   `json:"criteria"`
		Tasks    []TaskSpec `json:"tasks"`
		Metrics  []struct {
			Model        string  `json:"model"`
			Complete     bool    `json:"complete"`
			Passed       int     `json:"passed"`
			PlannedCases int     `json:"planned_cases"`
			Cost         *string `json:"cost"`
			Rollout      struct {
				P95 *float64 `json:"p95"`
			} `json:"rollout_ms"`
		} `json:"metrics"`
		Cases []struct {
			Model  string `json:"model"`
			TaskID string `json:"task_id"`
			Passed bool   `json:"passed"`
		} `json:"cases"`
		Usable bool            `json:"usable"`
		Want   json.RawMessage `json:"want"`
	}
	for _, c := range section[tc](t, "assess") {
		t.Run(c.Name, func(t *testing.T) {
			crit := Criteria{
				MinPassRate:          c.Criteria.MinPassRate,
				MinIndependentGroups: c.Criteria.MinIndependentGroups,
				MinGroupConfidence:   c.Criteria.MinGroupConfidence,
				CriticalTasks:        c.Criteria.CriticalTasks,
				MaxRolloutP95MS:      c.Criteria.MaxRolloutP95MS,
				MaxCostPerPassUSD:    c.Criteria.MaxCostPerPassUSD,
			}
			for _, s := range c.Criteria.ToolSlices {
				crit.ToolSlices = append(crit.ToolSlices, ToolSlice{Tool: s.Tool, MinPassRate: s.MinPassRate})
			}
			var metrics []ModelMetric
			for _, m := range c.Metrics {
				metrics = append(metrics, ModelMetric{
					Model: m.Model, Complete: m.Complete, Passed: m.Passed, PlannedCases: m.PlannedCases,
					RolloutP95MS: m.Rollout.P95, CostPerPassUSD: m.Cost,
				})
			}
			var outcomes []Outcome
			for _, o := range c.Cases {
				outcomes = append(outcomes, Outcome{Model: o.Model, TaskID: o.TaskID, Passed: o.Passed})
			}
			sameJSON(t, "rows", Assess(crit, c.Tasks, metrics, outcomes, c.Usable), c.Want)
		})
	}
}

func TestScoresCheckMatchesPython(t *testing.T) {
	type tc struct {
		Name   string `json:"name"`
		Scores struct {
			Passed   int      `json:"passed"`
			Total    int      `json:"total"`
			Errors   int      `json:"errors"`
			P50      *float64 `json:"p50_ms"`
			P95      *float64 `json:"p95_ms"`
			Estimate *string  `json:"estimated_usd_per_correct"`
			Startup  *string  `json:"estimated_usd_per_correct_with_startup"`
			Recorded *string  `json:"recorded_usd_per_correct"`
		} `json:"scores"`
		Valid bool `json:"valid"`
	}
	for _, c := range section[tc](t, "scores") {
		s := Scores{
			Passed: c.Scores.Passed, Total: c.Scores.Total, Errors: c.Scores.Errors,
			P50MS: c.Scores.P50, P95MS: c.Scores.P95,
			EstimatedUSDPerCorrect: c.Scores.Estimate, EstimatedUSDPerCorrectWithStartup: c.Scores.Startup,
			RecordedUSDPerCorrect: c.Scores.Recorded,
		}
		if err := s.Check(); (err == nil) != c.Valid {
			t.Fatalf("%s: Check() = %v, Python says valid=%v", c.Name, err, c.Valid)
		}
	}
}

type observationJSON struct {
	RunID           string  `json:"run_id"`
	ModelSHA256     string  `json:"model_sha256"`
	GatePassed      *bool   `json:"gate_passed"`
	TestSHA256      *string `json:"test_sha256"`
	GraderSHA256    *string `json:"grader_sha256"`
	Metric          string  `json:"metric"`
	LatencyUnit     string  `json:"latency_unit"`
	SettingsSHA256  string  `json:"settings_sha256"`
	ReceiptVerified bool    `json:"receipt_verified"`
	Scores          *struct {
		Passed   int      `json:"passed"`
		Total    int      `json:"total"`
		Errors   int      `json:"errors"`
		P50      *float64 `json:"p50_ms"`
		P95      *float64 `json:"p95_ms"`
		Estimate *string  `json:"estimated_usd_per_correct"`
		Startup  *string  `json:"estimated_usd_per_correct_with_startup"`
		Recorded *string  `json:"recorded_usd_per_correct"`
	} `json:"scores"`
}

func (o observationJSON) observation() Observation {
	text := func(s *string) string {
		if s == nil {
			return ""
		}
		return *s
	}
	out := Observation{
		RunID: o.RunID, ModelSHA256: o.ModelSHA256, GatePassed: o.GatePassed,
		TestSHA256: text(o.TestSHA256), GraderSHA256: text(o.GraderSHA256),
		Metric: o.Metric, LatencyUnit: o.LatencyUnit, SettingsSHA256: o.SettingsSHA256,
		ReceiptVerified: o.ReceiptVerified,
	}
	if s := o.Scores; s != nil {
		out.Scores = &Scores{
			Passed: s.Passed, Total: s.Total, Errors: s.Errors, P50MS: s.P50, P95MS: s.P95,
			EstimatedUSDPerCorrect: s.Estimate, EstimatedUSDPerCorrectWithStartup: s.Startup,
			RecordedUSDPerCorrect: s.Recorded,
		}
	}
	return out
}

func TestCompareMatchesPython(t *testing.T) {
	type tc struct {
		Name       string          `json:"name"`
		Baseline   observationJSON `json:"baseline"`
		Candidate  observationJSON `json:"candidate"`
		Reasons    json.RawMessage `json:"reasons"`
		Difference json.RawMessage `json:"difference"`
	}
	for _, c := range section[tc](t, "compare") {
		t.Run(c.Name, func(t *testing.T) {
			got := Compare(c.Baseline.observation(), c.Candidate.observation())
			sameJSON(t, "reasons", got.Reasons, c.Reasons)
			sameJSON(t, "difference", got.Difference, c.Difference)
		})
	}
}

func TestComparisonGateMatchesPython(t *testing.T) {
	type tc struct {
		Name     string  `json:"name"`
		Report   Report  `json:"report"`
		Baseline *Report `json:"baseline"`
		Want     struct {
			Reasons []string `json:"reasons"`
			Error   *string  `json:"error"`
		} `json:"want"`
	}
	for _, c := range section[tc](t, "gate") {
		t.Run(c.Name, func(t *testing.T) {
			got, err := ComparisonGate(c.Report, c.Baseline)
			if c.Want.Error != nil {
				if err == nil || err.Error() != *c.Want.Error {
					t.Fatalf("err = %v, Python says %q", err, *c.Want.Error)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			if fmt.Sprint(got) != fmt.Sprint(c.Want.Reasons) || len(got) != len(c.Want.Reasons) {
				t.Fatalf("reasons = %q, Python says %q", got, c.Want.Reasons)
			}
		})
	}
}
