package evaluation

import (
	"errors"
	"math/big"
	"regexp"
	"strings"
)

// Comparison reasons. A comparison that has any of them shows no difference.
const (
	SameWeights       = "same_weights"
	MissingScores     = "missing_scores"
	DifferentCounts   = "different_counts"
	MissingTest       = "missing_test"
	DifferentTests    = "different_tests"
	DifferentSettings = "different_settings"
	MissingGrader     = "missing_grader"
	DifferentGraders  = "different_graders"
	UnverifiedReceipt = "unverified_receipt"
)

// Scores are one saved model's totals on a test.
type Scores struct {
	Passed int
	Total  int
	Errors int
	// Latencies are nil when unknown.
	P50MS *float64
	P95MS *float64
	// Costs are decimal text with up to eleven places, nil when unknown.
	EstimatedUSDPerCorrect            *string
	EstimatedUSDPerCorrectWithStartup *string
	RecordedUSDPerCorrect             *string
}

// Observation is what is known about one side of a comparison: which weights,
// which test and grader, which settings, and whether the receipt was verified.
type Observation struct {
	RunID           string
	ModelSHA256     string
	GatePassed      *bool
	TestSHA256      string
	GraderSHA256    string
	Metric          string
	LatencyUnit     string
	SettingsSHA256  string
	ReceiptVerified bool
	Scores          *Scores
}

var unitCost = regexp.MustCompile(`^[0-9]+(\.[0-9]{1,11})?$`)

// Check validates the scores the way the Python model does: counts add up,
// costs are well formed, and a cost needs at least one correct answer.
func (s Scores) Check() error {
	switch {
	case s.Passed < 0 || s.Errors < 0 || s.Total < 1 || s.Total > 1000:
		return errors.New("Inconsistent evaluation totals")
	case s.Passed+s.Errors > s.Total || (s.Passed == 0 && s.EstimatedUSDPerCorrect != nil):
		return errors.New("Inconsistent evaluation totals")
	case !duration(s.P50MS) || !duration(s.P95MS):
		return errors.New("Inconsistent evaluation latency")
	case s.P50MS != nil && s.P95MS != nil && *s.P50MS > *s.P95MS:
		return errors.New("Inconsistent evaluation latency")
	}
	for _, c := range []*string{s.EstimatedUSDPerCorrect, s.EstimatedUSDPerCorrectWithStartup, s.RecordedUSDPerCorrect} {
		if c != nil && (len(*c) > 64 || !unitCost.MatchString(*c)) {
			return errors.New("Inconsistent evaluation cost")
		}
	}
	if s.EstimatedUSDPerCorrectWithStartup != nil {
		timed := s.EstimatedUSDPerCorrect
		if timed == nil || decimal(*s.EstimatedUSDPerCorrectWithStartup).Cmp(decimal(*timed)) < 0 {
			return errors.New("Inconsistent startup estimate")
		}
	}
	return nil
}

// duration accepts an unknown latency or one in 0 to 1e12 milliseconds.
func duration(v *float64) bool {
	return v == nil || (*v >= 0 && *v <= 1e12)
}

func decimal(text string) *big.Rat {
	r, _ := new(big.Rat).SetString(text)
	return r
}

// Reasons says why two observations cannot be compared. Empty means they can.
func Reasons(a, b Observation) []string {
	var out []string
	if a.ModelSHA256 == b.ModelSHA256 {
		out = append(out, SameWeights)
	}
	if a.Scores == nil || b.Scores == nil {
		out = append(out, MissingScores)
	} else if a.Scores.Total != b.Scores.Total {
		out = append(out, DifferentCounts)
	}
	if a.TestSHA256 == "" || b.TestSHA256 == "" {
		out = append(out, MissingTest)
	} else if a.TestSHA256 != b.TestSHA256 {
		out = append(out, DifferentTests)
	}
	if a.SettingsSHA256 != b.SettingsSHA256 || a.Metric != b.Metric || a.LatencyUnit != b.LatencyUnit {
		out = append(out, DifferentSettings)
	}
	switch {
	case a.GraderSHA256 == "" || b.GraderSHA256 == "":
		out = append(out, MissingGrader)
	case a.GraderSHA256 != b.GraderSHA256:
		out = append(out, DifferentGraders)
	case !a.ReceiptVerified || a.GatePassed == nil || !b.ReceiptVerified || b.GatePassed == nil:
		out = append(out, UnverifiedReceipt)
	}
	return out
}

// Differences are candidate minus baseline. Accuracy is in percentage points;
// an unknown figure on either side is unknown, never zero.
type Differences struct {
	AccuracyPoints                    float64  `json:"accuracy_points"`
	P50MS                             *float64 `json:"p50_ms"`
	P95MS                             *float64 `json:"p95_ms"`
	EstimatedUSDPerCorrect            *string  `json:"estimated_usd_per_correct"`
	EstimatedUSDPerCorrectWithStartup *string  `json:"estimated_usd_per_correct_with_startup"`
	RecordedUSDPerCorrect             *string  `json:"recorded_usd_per_correct"`
}

func change(x, y *float64) *float64 {
	if x == nil || y == nil {
		return nil
	}
	d := roundTo(*y-*x, 6)
	return &d
}

// costChange is format(Decimal(right) - Decimal(left), "f"): exact, with as many
// places as the longer operand.
func costChange(left, right *string) *string {
	if left == nil || right == nil {
		return nil
	}
	places := func(s string) int {
		if i := strings.IndexByte(s, '.'); i >= 0 {
			return len(s) - i - 1
		}
		return 0
	}
	n := max(places(*left), places(*right))
	diff := new(big.Rat).Sub(decimal(*right), decimal(*left))
	scaled := new(big.Rat).Mul(diff, new(big.Rat).SetInt(new(big.Int).Exp(big.NewInt(10), big.NewInt(int64(n)), nil)))
	digits := new(big.Int).Abs(scaled.Num()).String()
	if n > 0 {
		digits = strings.Repeat("0", max(0, n+1-len(digits))) + digits
		digits = digits[:len(digits)-n] + "." + digits[len(digits)-n:]
	}
	if diff.Sign() < 0 {
		digits = "-" + digits
	}
	return &digits
}

// Difference compares two sets of scores on the same test.
func Difference(a, b Scores) Differences {
	return Differences{
		AccuracyPoints:                    roundTo(float64(100*(b.Passed-a.Passed))/float64(a.Total), 6),
		P50MS:                             change(a.P50MS, b.P50MS),
		P95MS:                             change(a.P95MS, b.P95MS),
		RecordedUSDPerCorrect:             costChange(a.RecordedUSDPerCorrect, b.RecordedUSDPerCorrect),
		EstimatedUSDPerCorrect:            costChange(a.EstimatedUSDPerCorrect, b.EstimatedUSDPerCorrect),
		EstimatedUSDPerCorrectWithStartup: costChange(a.EstimatedUSDPerCorrectWithStartup, b.EstimatedUSDPerCorrectWithStartup),
	}
}

// Comparison is a baseline and a candidate, with the reasons they cannot be
// compared or the difference when they can.
type Comparison struct {
	Reasons    []string
	Difference *Differences
}

// Compare checks two observations and, when nothing stands in the way, returns
// the candidate's difference from the baseline.
func Compare(baseline, candidate Observation) Comparison {
	reasons := Reasons(baseline, candidate)
	if len(reasons) > 0 {
		return Comparison{Reasons: reasons}
	}
	d := Difference(*baseline.Scores, *candidate.Scores)
	return Comparison{Reasons: []string{}, Difference: &d}
}

// ErrBaselineMismatch means a baseline was scored on different data.
var ErrBaselineMismatch = errors.New("Baseline must use the same dataset, metric, and case count")

// ComparisonGate is the common release gate (release_gates.comparison_gate): a
// report that failed its own gate is a reason, and so is a score below the
// baseline's on the same dataset, metric and case count. A baseline measured on
// something else is an error, not a comparison.
func ComparisonGate(report Report, baseline *Report) ([]string, error) {
	reasons := []string{}
	if !report.GatePassed {
		reasons = append(reasons, "Evaluation threshold or error gate failed")
	}
	if baseline != nil {
		if report.DatasetSHA256 != baseline.DatasetSHA256 || report.Metric != baseline.Metric || report.Total != baseline.Total {
			return nil, ErrBaselineMismatch
		}
		if report.Score < baseline.Score {
			reasons = append(reasons, "Candidate score regressed against baseline")
		}
	}
	return reasons, nil
}
