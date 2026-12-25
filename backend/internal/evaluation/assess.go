package evaluation

import (
	"fmt"
	"math"
	"math/big"
	"sort"
	"strings"
)

// Criteria are the final-test rules, frozen before the test is run
// (WorkflowEvaluationCriteria). Rates and money are decimal text, exactly as
// stored, so a limit is compared and reported as it was written.
type Criteria struct {
	MinPassRate          string
	MinIndependentGroups int
	// MinGroupConfidence is the lower bound the share of passing groups must
	// reach; "0" turns the check off.
	MinGroupConfidence string
	CriticalTasks      []string
	ToolSlices         []ToolSlice
	// MaxRolloutP95MS and MaxCostPerPassUSD are nil when not required.
	MaxRolloutP95MS   *float64
	MaxCostPerPassUSD *string
}

// ToolSlice requires a pass rate on the tasks that use one tool.
type ToolSlice struct {
	Tool        string
	MinPassRate string
}

// TaskSpec is one task of the frozen test set.
type TaskSpec struct {
	ID    string
	Group string
	Tools []string
}

// ModelMetric is one model's recorded totals for the run.
type ModelMetric struct {
	Model        string
	Complete     bool
	Passed       int
	PlannedCases int
	// RolloutP95MS is nil when timings are unknown.
	RolloutP95MS *float64
	// CostPerPassUSD is the full cost of a passing task under the expected
	// volume scenario, nil when the cost plan is missing or incomplete.
	CostPerPassUSD *string
}

// Outcome is one measured trial.
type Outcome struct {
	Model  string
	TaskID string
	Passed bool
}

// Check is one rule applied to one model: the measured value, the limit and
// whether it passed. Unknown means the evidence is incomplete, never a pass.
type Check struct {
	Key    string `json:"key"`
	Actual any    `json:"actual"`
	Limit  any    `json:"limit"`
	State  string `json:"state"`
}

// AssessedRow is one model's verdict against the criteria.
type AssessedRow struct {
	Endpoint               string   `json:"endpoint"`
	State                  string   `json:"state"`
	Checks                 []Check  `json:"checks"`
	IndependentGroups      int      `json:"independent_groups"`
	GroupsPassingAllTrials *int     `json:"groups_passing_all_trials"`
	GroupConfidenceLower   *float64 `json:"group_confidence_lower"`
}

// GroupLowerBound is the Wilson lower bound of a 95% interval for the share of
// independent groups that passed every trial.
func GroupLowerBound(passed, count int) *float64 {
	if count == 0 {
		return nil
	}
	// A variable, not a constant: z*z must round as a float64 product, as in
	// Python, not as an exact constant expression.
	z := 1.959963984540054
	n, rate := float64(count), float64(passed)/float64(count)
	zz := float64(z * z)
	root := math.Sqrt(float64(float64(rate*(1-rate))/n) + float64(zz/float64(4*count*count)))
	v := (float64(rate+float64(zz/float64(2*count))) - float64(z*root)) / float64(1+float64(zz/n))
	return &v
}

func ratio(text string) *big.Rat {
	r, ok := new(big.Rat).SetString(strings.TrimSpace(text))
	if !ok {
		return nil
	}
	return r
}

// DecimalQuotient is str(Decimal(a) / Decimal(b)) under Python's default
// context: exact when the quotient ends within 28 digits, otherwise rounded to
// 28 significant digits with ties to even.
func DecimalQuotient(a, b int) string {
	if a == 0 {
		return "0"
	}
	num, den := big.NewInt(int64(a)), big.NewInt(int64(b))
	ten := big.NewInt(10)
	// Find the scale at which the quotient has exactly 28 digits.
	scale := 0
	lo, hi := new(big.Int).Exp(ten, big.NewInt(27), nil), new(big.Int).Exp(ten, big.NewInt(28), nil)
	scaled := func(s int) (q, r *big.Int) {
		n := new(big.Int).Set(num)
		d := new(big.Int).Set(den)
		if s >= 0 {
			n.Mul(n, new(big.Int).Exp(ten, big.NewInt(int64(s)), nil))
		} else {
			d.Mul(d, new(big.Int).Exp(ten, big.NewInt(int64(-s)), nil))
		}
		return new(big.Int).QuoRem(n, d, new(big.Int))
	}
	for {
		q, _ := scaled(scale)
		switch {
		case q.Cmp(lo) < 0:
			scale++
			continue
		case q.Cmp(hi) >= 0:
			scale--
			continue
		}
		break
	}
	q, r := scaled(scale)
	exact := r.Sign() == 0
	if !exact {
		// Round half to even on the remainder.
		d := new(big.Int).Set(den)
		if scale < 0 {
			d.Mul(d, new(big.Int).Exp(ten, big.NewInt(int64(-scale)), nil))
		}
		twice := new(big.Int).Lsh(r, 1)
		switch c := twice.Cmp(d); {
		case c > 0, c == 0 && q.Bit(0) == 1:
			q.Add(q, big.NewInt(1))
			if q.Cmp(hi) >= 0 { // 9.99...9 rounded up to 10.0...0
				q.Set(lo)
				scale--
			}
		}
	}
	digits := q.String()
	if exact {
		// The ideal exponent is zero: drop trailing fractional zeros only.
		for scale > 0 && strings.HasSuffix(digits, "0") {
			digits = digits[:len(digits)-1]
			scale--
		}
	}
	switch {
	case scale <= 0:
		return digits + strings.Repeat("0", -scale)
	case len(digits) > scale:
		return digits[:len(digits)-scale] + "." + digits[len(digits)-scale:]
	}
	return "0." + strings.Repeat("0", scale-len(digits)) + digits
}

// Assess applies the criteria to every model's recorded trials. sourceUsable is
// false when the test data's approval was withdrawn, which leaves every check
// unknown. Nothing here recommends a model or changes production.
func Assess(c Criteria, tasks []TaskSpec, metrics []ModelMetric, outcomes []Outcome, sourceUsable bool) []AssessedRow {
	byTask := map[string]TaskSpec{}
	groupSet := map[string]bool{}
	for _, t := range tasks {
		byTask[t.ID] = t
		groupSet[t.Group] = true
	}
	groups := sortedKeys(groupSet)
	critical := map[string]bool{}
	for _, id := range c.CriticalTasks {
		critical[id] = true
	}
	slices := append([]ToolSlice(nil), c.ToolSlices...)
	sort.SliceStable(slices, func(a, b int) bool { return slices[a].Tool < slices[b].Tool })
	var rows []AssessedRow
	for _, m := range metrics {
		var mine []Outcome
		for _, o := range outcomes {
			if o.Model == m.Model {
				mine = append(mine, o)
			}
		}
		complete := m.Complete && sourceUsable
		var checks []Check
		add := func(key string, actual, limit any, passed *bool) {
			state := "unknown"
			if passed != nil {
				state = "failed"
				if *passed {
					state = "passed"
				}
			}
			checks = append(checks, Check{Key: key, Actual: actual, Limit: limit, State: state})
		}
		verdict := func(ok bool) *bool { return &ok }

		var rateText any
		var rateOK *bool
		if complete {
			rateText = DecimalQuotient(m.Passed, m.PlannedCases)
			rate := new(big.Rat).SetFrac64(int64(m.Passed), int64(m.PlannedCases))
			rateOK = verdict(rate.Cmp(ratio(c.MinPassRate)) >= 0)
		}
		add("pass_rate", rateText, c.MinPassRate, rateOK)

		var enough *bool
		if complete {
			enough = verdict(len(groups) >= c.MinIndependentGroups)
		}
		add("independent_groups", len(groups), c.MinIndependentGroups, enough)

		var passingGroups *int
		var lower *float64
		if complete {
			n := 0
			for _, g := range groups {
				all := true
				for _, o := range mine {
					if byTask[o.TaskID].Group == g && !o.Passed {
						all = false
					}
				}
				if all {
					n++
				}
			}
			passingGroups = &n
			lower = GroupLowerBound(n, len(groups))
		}
		if r := ratio(c.MinGroupConfidence); r != nil && r.Sign() != 0 {
			var ok *bool
			var actual any
			if complete {
				limit, _ := r.Float64()
				ok = verdict(*lower >= limit)
				actual = *lower
			}
			add("group_confidence_lower", actual, c.MinGroupConfidence, ok)
		}
		if len(critical) > 0 {
			var failures any
			var ok *bool
			if complete {
				n := 0
				for _, o := range mine {
					if critical[o.TaskID] && !o.Passed {
						n++
					}
				}
				failures, ok = n, verdict(n == 0)
			}
			add("critical_tasks", failures, 0, ok)
		}
		for _, s := range slices {
			passed, selected := 0, 0
			for _, o := range mine {
				for _, tool := range byTask[o.TaskID].Tools {
					if tool == s.Tool {
						selected++
						if o.Passed {
							passed++
						}
						break
					}
				}
			}
			var actual any
			var ok *bool
			if complete && selected > 0 {
				actual = DecimalQuotient(passed, selected)
				ok = verdict(new(big.Rat).SetFrac64(int64(passed), int64(selected)).Cmp(ratio(s.MinPassRate)) >= 0)
			}
			add("tool:"+s.Tool, actual, s.MinPassRate, ok)
		}
		if c.MaxRolloutP95MS != nil {
			var actual any
			var ok *bool
			if complete && m.RolloutP95MS != nil {
				actual, ok = *m.RolloutP95MS, verdict(*m.RolloutP95MS <= *c.MaxRolloutP95MS)
			}
			add("recorded_rollout_p95_ms", actual, *c.MaxRolloutP95MS, ok)
		}
		if c.MaxCostPerPassUSD != nil {
			var actual any
			var ok *bool
			if m.CostPerPassUSD != nil {
				actual = *m.CostPerPassUSD
				cost, limit := ratio(*m.CostPerPassUSD), ratio(*c.MaxCostPerPassUSD)
				ok = verdict(cost != nil && limit != nil && cost.Cmp(limit) <= 0)
			}
			add("full_cost_per_pass_usd", actual, *c.MaxCostPerPassUSD, ok)
		}
		state := "passed"
		for _, ch := range checks {
			if ch.State == "failed" {
				state = "failed"
				break
			}
			if ch.State == "unknown" {
				state = "incomplete"
			}
		}
		rows = append(rows, AssessedRow{
			Endpoint: m.Model, State: state, Checks: checks, IndependentGroups: len(groups),
			GroupsPassingAllTrials: passingGroups, GroupConfidenceLower: lower,
		})
	}
	return rows
}

// Eligible reports whether every model passed every criterion. Only a fully
// assessed, fully passing row counts; incomplete evidence is not eligibility.
func Eligible(rows []AssessedRow, endpoint string) error {
	for _, r := range rows {
		if r.Endpoint == endpoint {
			if r.State != "passed" {
				return fmt.Errorf("%s did not pass the final-test criteria (%s)", endpoint, r.State)
			}
			return nil
		}
	}
	return fmt.Errorf("%s was not assessed", endpoint)
}
