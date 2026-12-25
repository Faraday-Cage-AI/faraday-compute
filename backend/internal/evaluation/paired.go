package evaluation

import (
	"errors"
	"fmt"
	"math"
	"math/big"
	"regexp"
	"sort"
)

// The paired comparison resamples whole groups of tasks with one random draw
// for every model and metric, and reports a percentile interval for each
// candidate against the baseline. It is exploratory: it never recommends a
// model, never changes production and never makes a model request.
//
// Python draws the resamples with random.Random(seed).randrange, and the
// intervals depend on every draw. mt19937 and randBelow reproduce that
// generator exactly, so Go and Python give the same bounds for the same trials.
// Products are wrapped in float64() so the compiler cannot fuse a multiply and
// an add, which would change the last bit on some architectures.

// Constants of the method, as in workflow_comparisons.py.
const (
	Resamples    = 9999
	MinGroups    = 20
	Seed         = 20261210
	MetricPass   = "pass_rate"
	MetricP95    = "rollout_p95_ms"
	MetricCost   = "cost_per_pass_usd"
	methodName   = "paired_group_percentile_bootstrap"
	multiplicity = "bonferroni_all_model_pairs_and_three_metrics"
)

var metricKeys = [3]string{MetricPass, MetricP95, MetricCost}

// mt19937 is CPython's Mersenne Twister.
type mt19937 struct {
	state [624]uint32
	index int
}

func newMT19937(seed uint32) *mt19937 {
	m := &mt19937{}
	m.state[0] = 19650218
	for i := 1; i < 624; i++ {
		prev := m.state[i-1]
		m.state[i] = 1812433253*(prev^(prev>>30)) + uint32(i)
	}
	// init_by_array with the one-word key [seed]
	key := []uint32{seed}
	i, j := 1, 0
	for k := 624; k > 0; k-- {
		prev := m.state[i-1]
		m.state[i] = (m.state[i] ^ ((prev ^ (prev >> 30)) * 1664525)) + key[j] + uint32(j)
		i++
		j++
		if i >= 624 {
			m.state[0] = m.state[623]
			i = 1
		}
		if j >= len(key) {
			j = 0
		}
	}
	for k := 623; k > 0; k-- {
		prev := m.state[i-1]
		m.state[i] = (m.state[i] ^ ((prev ^ (prev >> 30)) * 1566083941)) - uint32(i)
		i++
		if i >= 624 {
			m.state[0] = m.state[623]
			i = 1
		}
	}
	m.state[0] = 0x80000000
	m.index = 624
	return m
}

func (m *mt19937) next() uint32 {
	if m.index >= 624 {
		for k := 0; k < 624; k++ {
			y := (m.state[k] & 0x80000000) | (m.state[(k+1)%624] & 0x7fffffff)
			v := m.state[(k+397)%624] ^ (y >> 1)
			if y&1 != 0 {
				v ^= 0x9908b0df
			}
			m.state[k] = v
		}
		m.index = 0
	}
	y := m.state[m.index]
	m.index++
	y ^= y >> 11
	y ^= (y << 7) & 0x9d2c5680
	y ^= (y << 15) & 0xefc60000
	y ^= y >> 18
	return y
}

// randBelow is Random.randrange(n) for 0 < n <= 2**32, which draws k = n.bit_length()
// bits with getrandbits and retries until the draw is below n.
func (m *mt19937) randBelow(n int) int {
	k := 0
	for v := n; v > 0; v >>= 1 {
		k++
	}
	for {
		if r := int(m.next() >> (32 - k)); r < n {
			return r
		}
	}
}

// Trial is one measured attempt of one task by one model.
type Trial struct {
	Passed int
	// Ms is the recorded rollout time, nil when unknown.
	Ms *float64
	// Charge is the full recorded cost of the trial, nil when unknown.
	Charge *float64
}

type stats struct {
	rate float64
	p95  *float64
	cost *float64
}

// statistics summarizes trials: pass rate, 95th percentile time and the cost
// of a passing task. A missing time or charge makes that figure unknown, never
// zero.
func statistics(trials []Trial, overhead *float64, times []float64) (stats, []float64) {
	passed := 0
	knownTimes, knownCharges := true, true
	times = times[:0]
	var charged floatSum
	for _, t := range trials {
		passed += t.Passed
		if t.Ms == nil {
			knownTimes = false
		} else {
			times = append(times, *t.Ms)
		}
		if t.Charge == nil {
			knownCharges = false
		} else {
			charged.add(*t.Charge)
		}
	}
	s := stats{rate: float64(passed) / float64(len(trials))}
	if knownTimes {
		sort.Float64s(times)
		p := times[int(math.Ceil(float64(len(times))*0.95))-1]
		s.p95 = &p
	}
	if overhead != nil && passed > 0 && knownCharges {
		c := (float64(*overhead*float64(len(trials))) + charged.total()) / float64(passed)
		s.cost = &c
	}
	return s, times
}

// floatSum adds floats the way CPython 3.12's sum() does: Neumaier's
// compensated summation, starting from the first item. A plain running sum
// differs from it in the last bits.
type floatSum struct {
	started bool
	sum, c  float64
}

func (s *floatSum) add(x float64) {
	if !s.started {
		s.started, s.sum = true, 0+x
		return
	}
	t := s.sum + x
	if math.Abs(s.sum) >= math.Abs(x) {
		s.c += (s.sum - t) + x
	} else {
		s.c += (x - t) + s.sum
	}
	s.sum = t
}

// total is the sum so far, with the compensation applied unless it is not finite.
func (s floatSum) total() float64 {
	if s.c != 0 && !math.IsInf(s.c, 0) && !math.IsNaN(s.c) {
		return s.sum + s.c
	}
	return s.sum
}

// percentile is the linearly interpolated percentile.
func percentile(values []float64, fraction float64) float64 {
	ordered := append([]float64(nil), values...)
	sort.Float64s(ordered)
	// float64() keeps the compiler from fusing this product into the
	// subtraction below, which would give a fraction Python never computes.
	position := float64(float64(len(ordered)-1) * fraction)
	low, high := int(math.Floor(position)), int(math.Ceil(position))
	return ordered[low] + float64((ordered[high]-ordered[low])*(position-float64(low)))
}

// Interval is a percentile bound.
type Interval struct {
	Low  float64 `json:"low"`
	High float64 `json:"high"`
}

// MetricResult is one metric of one candidate against the baseline.
type MetricResult struct {
	Key        string    `json:"key"`
	Baseline   *float64  `json:"baseline"`
	Candidate  *float64  `json:"candidate"`
	Difference *float64  `json:"difference"`
	Interval   *Interval `json:"interval"`
	Direction  string    `json:"direction"`
	Reason     *string   `json:"reason"`
}

func metricResult(key string, baseline, candidate *float64, samples []float64, groups int, alpha float64) MetricResult {
	r := MetricResult{Key: key, Baseline: baseline, Candidate: candidate, Direction: "inconclusive"}
	var reason string
	if baseline != nil && candidate != nil {
		d := *candidate - *baseline
		r.Difference = &d
	}
	switch {
	case r.Difference == nil:
		reason = "missing_timings"
		if key == MetricCost {
			reason = "missing_costs_or_no_passes"
		}
	case groups < MinGroups:
		reason = "too_few_groups"
	case len(samples) != Resamples || anyNotFinite(samples):
		// A resample with no successes is undefined, not a draw to drop.
		reason = "undefined_resamples"
	default:
		lo, hi := samples[0], samples[0]
		for _, x := range samples {
			lo, hi = math.Min(lo, x), math.Max(hi, x)
		}
		if hi-lo <= float64(1e-12*math.Max(1.0, math.Abs(*r.Difference))) {
			reason = "insufficient_variation"
			break
		}
		low, high := percentile(samples, alpha/2), percentile(samples, 1-alpha/2)
		if low == high {
			reason = "insufficient_variation"
			break
		}
		r.Interval = &Interval{Low: low, High: high}
		switch {
		case low > 0:
			r.Direction = "higher"
		case high < 0:
			r.Direction = "lower"
		default:
			r.Direction = "inconclusive"
			reason = "interval_crosses_zero"
		}
	}
	if reason != "" {
		r.Reason = &reason
	}
	return r
}

func anyNotFinite(xs []float64) bool {
	for _, x := range xs {
		if math.IsNaN(x) || math.IsInf(x, 0) {
			return true
		}
	}
	return false
}

// Row is one candidate's three metrics.
type Row struct {
	Candidate string         `json:"candidate"`
	Metrics   []MetricResult `json:"metrics"`
}

// Method describes how the intervals were made.
type Method struct {
	Name                 string  `json:"name"`
	Version              int     `json:"version"`
	Resamples            int     `json:"resamples"`
	Seed                 int     `json:"seed"`
	MinimumGroups        int     `json:"minimum_groups"`
	FamilyConfidence     float64 `json:"family_confidence"`
	IndividualConfidence float64 `json:"individual_confidence"`
	Comparisons          int     `json:"comparisons"`
	Multiplicity         string  `json:"multiplicity"`
	Coverage             string  `json:"coverage"`
}

// Summary is the result of PairedSummary.
type Summary struct {
	Groups         int    `json:"groups"`
	TrialsPerModel int    `json:"trials_per_model"`
	Rows           []Row  `json:"rows"`
	Method         Method `json:"method"`
}

// PairedSummary resamples whole groups with the same indices for every model and
// metric. grouped is group digest, then model, then that model's trials in
// order. overheads has one entry per model; a nil entry means the full cost is
// unknown.
func PairedSummary(grouped map[string]map[string][]Trial, baseline string, overheads map[string]*float64) Summary {
	groups := sortedKeys(grouped)
	models := sortedKeys(overheads)
	observed := map[string]stats{}
	for _, m := range models {
		var all []Trial
		for _, g := range groups {
			all = append(all, grouped[g][m]...)
		}
		observed[m], _ = statistics(all, overheads[m], nil)
	}
	var candidates []string
	for _, m := range models {
		if m != baseline {
			candidates = append(candidates, m)
		}
	}
	// Cover every possible baseline within this run, not only the displayed one.
	comparisons := len(models) * (len(models) - 1) / 2 * len(metricKeys)
	alpha := 0.05 / float64(comparisons)
	draws := map[string]*[3][]float64{}
	for _, m := range candidates {
		draws[m] = &[3][]float64{}
	}
	if len(groups) >= MinGroups {
		rng := newMT19937(Seed)
		selected := make([]string, len(groups))
		var scratch []float64
		for range Resamples {
			for i := range selected {
				selected[i] = groups[rng.randBelow(len(groups))]
			}
			values := map[string][3]*float64{}
			for _, m := range models {
				var all []Trial
				for _, g := range selected {
					all = append(all, grouped[g][m]...)
				}
				var s stats
				s, scratch = statistics(all, overheads[m], scratch)
				rate := s.rate
				values[m] = [3]*float64{&rate, s.p95, s.cost}
			}
			for _, m := range candidates {
				for i := range metricKeys {
					a, b := values[baseline][i], values[m][i]
					if a != nil && b != nil {
						draws[m][i] = append(draws[m][i], *b-*a)
					} else {
						draws[m][i] = append(draws[m][i], math.NaN())
					}
				}
			}
		}
	}
	base := observed[baseline]
	pick := func(s stats, i int) *float64 {
		switch i {
		case 0:
			r := s.rate
			return &r
		case 1:
			return s.p95
		}
		return s.cost
	}
	out := Summary{Groups: len(groups), Rows: []Row{}}
	for _, g := range groups {
		out.TrialsPerModel += len(grouped[g][baseline])
	}
	for _, m := range candidates {
		row := Row{Candidate: m}
		for i, key := range metricKeys {
			row.Metrics = append(row.Metrics, metricResult(key, pick(base, i), pick(observed[m], i), draws[m][i], len(groups), alpha))
		}
		out.Rows = append(out.Rows, row)
	}
	resamples := 0
	if len(groups) >= MinGroups {
		resamples = Resamples
	}
	out.Method = Method{
		Name: methodName, Version: 1, Resamples: resamples, Seed: Seed, MinimumGroups: MinGroups,
		FamilyConfidence: 0.95, IndividualConfidence: 1 - alpha, Comparisons: comparisons,
		Multiplicity: multiplicity, Coverage: "approximate_not_guaranteed",
	}
	return out
}

// PairedCase is one measured trial recorded in a comparison report.
type PairedCase struct {
	Model      string
	Batch      string // BatchKey of the batch id
	TaskID     string
	Repetition int
	Passed     bool
	Status     string
	ElapsedMS  *float64
}

// BatchKey is the batch id as comparison keys carry it: "null" without one.
func BatchKey(id *string) string {
	if id == nil {
		return "null"
	}
	return "s:" + *id
}

// ChargeKey names the trial a charge belongs to; Batch is a BatchKey.
type ChargeKey struct{ Model, Batch, TaskID string }

// PairedInput is what a comparison needs from a saved, complete report.
type PairedInput struct {
	Baseline    string
	Models      []string
	Repetitions int
	// Groups maps each selected task to the digest of its independence group.
	Groups map[string]string
	// Measured is every measured case, warm-ups excluded.
	Measured []PairedCase
	// Charges is TrialCharges of the report.
	Charges map[ChargeKey]float64
	// Overheads is each model's amortized fixed cost per task, nil when the
	// cost plan is missing or incomplete.
	Overheads map[string]*float64
	// IncludedInference lists models whose inference cost is part of hosting.
	IncludedInference map[string]bool
	// UnknownCosts lists models whose recorded charges are incomplete.
	UnknownCosts map[string]bool
}

// ErrUnpaired means the measured cases are not exactly one trial per model,
// task and repetition. Nothing is compared then.
var ErrUnpaired = errors.New("unpaired_trials")

// ComparePaired groups the measured trials by task group and summarizes them.
func ComparePaired(in PairedInput) (Summary, error) {
	expected := map[[2]string]bool{}
	for task := range in.Groups {
		for r := 1; r <= in.Repetitions; r++ {
			expected[[2]string{task, fmt.Sprint(r)}] = true
		}
	}
	seen := map[string]map[[2]string]bool{}
	for _, m := range in.Models {
		seen[m] = map[[2]string]bool{}
	}
	for _, c := range in.Measured {
		if _, ok := seen[c.Model]; ok {
			seen[c.Model][[2]string{c.TaskID, fmt.Sprint(c.Repetition)}] = true
		}
		if c.Passed != (c.Status == "passed") {
			return Summary{}, ErrUnpaired
		}
	}
	for _, m := range in.Models {
		if len(seen[m]) != len(expected) {
			return Summary{}, ErrUnpaired
		}
		for k := range expected {
			if !seen[m][k] {
				return Summary{}, ErrUnpaired
			}
		}
	}
	cases := append([]PairedCase(nil), in.Measured...)
	sort.SliceStable(cases, func(a, b int) bool {
		x, y := cases[a], cases[b]
		if x.TaskID != y.TaskID {
			return x.TaskID < y.TaskID
		}
		if x.Repetition != y.Repetition {
			return x.Repetition < y.Repetition
		}
		return x.Model < y.Model
	})
	grouped := map[string]map[string][]Trial{}
	for _, c := range cases {
		g := in.Groups[c.TaskID]
		if grouped[g] == nil {
			grouped[g] = map[string][]Trial{}
		}
		t := Trial{Ms: validTime(c.ElapsedMS)}
		if c.Passed {
			t.Passed = 1
		}
		switch {
		case in.IncludedInference[c.Model]:
			zero := 0.0
			t.Charge = &zero
		case in.UnknownCosts[c.Model]:
		default:
			if v, ok := in.Charges[ChargeKey{c.Model, c.Batch, c.TaskID}]; ok {
				t.Charge = &v
			}
		}
		grouped[g][c.Model] = append(grouped[g][c.Model], t)
	}
	overheads := map[string]*float64{}
	for _, m := range in.Models {
		overheads[m] = in.Overheads[m]
	}
	return PairedSummary(grouped, in.Baseline, overheads), nil
}

func validTime(v *float64) *float64 {
	if v == nil || math.IsNaN(*v) || math.IsInf(*v, 0) || *v < 0 {
		return nil
	}
	return v
}

var decimalText = regexp.MustCompile(`^\s*[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?\s*$`)

// money reads a recorded amount: a nonnegative finite decimal, from a number
// or text. Anything else, including a boolean, is unknown.
func money(v *value) (*big.Rat, bool) {
	if v == nil {
		return nil, false
	}
	var text string
	switch v.kind {
	case kInt:
		text = v.i.String()
	case kFloat:
		if math.IsNaN(v.f) || math.IsInf(v.f, 0) {
			return nil, false
		}
		text = fmtFloat(v.f)
	case kString:
		if !decimalText.MatchString(v.s) {
			return nil, false
		}
		text = pyStrip(v.s)
	default:
		return nil, false
	}
	r, ok := new(big.Rat).SetString(text)
	if !ok || r.Sign() < 0 {
		return nil, false
	}
	return r, true
}

func field(v *value, key string) *value {
	if v == nil || v.kind != kObject {
		return nil
	}
	if f, ok := v.obj[key]; ok && f.kind != kNull {
		return f
	}
	return nil
}

// ident is a value's identity for comparison: type and content, with absent and
// null the same, as dict.get gives.
func ident(v *value) string {
	if v == nil || v.kind == kNull {
		return "null"
	}
	switch v.kind {
	case kString:
		return "s:" + v.s
	case kInt:
		return "i:" + v.i.String()
	case kBool:
		return fmt.Sprint("b:", v.b)
	}
	return fmt.Sprintf("o:%d", v.kind)
}

func truthy(v *value) bool {
	if v == nil {
		return false
	}
	switch v.kind {
	case kNull:
		return false
	case kBool:
		return v.b
	case kInt:
		return v.i.Sign() != 0
	case kFloat:
		return v.f != 0
	case kString:
		return v.s != ""
	case kArray:
		return len(v.arr) > 0
	}
	return len(v.obj) > 0
}

// TrialCharges returns the recorded cost of each trial of a comparison report.
// All attempts stay attached to their trial. A trial whose attribution is
// unknown, or whose charges are missing, unsettled or still held, has no entry:
// a missing cost is never zero. report is the parsed JSON of the saved report.
func TrialCharges(raw []byte) (map[ChargeKey]float64, error) {
	report, err := parse(string(raw))
	if err != nil || report.kind != kObject {
		return nil, errors.New("comparison report is not valid JSON")
	}
	metrics := field(report, "comparison_metrics")
	if metrics == nil || metrics.kind != kObject {
		return nil, errors.New("comparison report has no metrics")
	}
	type caseInfo struct {
		phase, repetition string
		requests          int64
	}
	cases := map[ChargeKey]caseInfo{}
	list := field(report, "cases")
	if list == nil || list.kind != kArray {
		return nil, errors.New("comparison report has no cases")
	}
	for _, c := range list.arr {
		model, task := field(c, "model"), field(c, "task_id")
		if model == nil || task == nil || model.kind != kString || task.kind != kString {
			return nil, errors.New("comparison case has no model or task")
		}
		info := caseInfo{phase: ident(field(c, "phase")), repetition: ident(field(c, "repetition"))}
		if n := field(c, "requests"); n != nil && n.kind == kInt && n.i.IsInt64() {
			info.requests = n.i.Int64()
		} else {
			return nil, errors.New("comparison case has no request count")
		}
		cases[ChargeKey{model.s, ident(field(c, "batch_id")), task.s}] = info
	}
	if !truthy(field(metrics, "attribution_known")) {
		return map[ChargeKey]float64{}, nil
	}
	evidence := field(report, "request_evidence")
	if evidence == nil || evidence.kind != kArray {
		return nil, errors.New("comparison report has no request evidence")
	}
	charges := map[ChargeKey]*big.Rat{}
	counts := map[ChargeKey]int64{}
	for _, e := range evidence.arr {
		endpoint, task := field(e, "endpoint"), field(e, "task_id")
		key := ChargeKey{"", ident(field(e, "batch_id")), ""}
		if endpoint != nil && endpoint.kind == kString {
			key.Model = endpoint.s
		} else {
			return map[ChargeKey]float64{}, nil
		}
		if task != nil && task.kind == kString {
			key.TaskID = task.s
		} else {
			return map[ChargeKey]float64{}, nil
		}
		info, ok := cases[key]
		if !ok || ident(field(e, "phase")) != info.phase || ident(field(e, "repetition")) != info.repetition {
			return map[ChargeKey]float64{}, nil
		}
		counts[key]++
		if _, started := charges[key]; !started {
			charges[key] = new(big.Rat)
		}
		status, recorded := field(e, "status"), field(e, "ledger_recorded")
		if status == nil || status.kind != kString {
			return nil, errors.New("request evidence has no status")
		}
		if status.s == "blocked" && !truthy(recorded) {
			continue
		}
		budget := field(e, "budget")
		if !truthy(budget) {
			budget = nil
		}
		amount, haveAmount := money(field(budget, "recorded_charge_usd"))
		held, haveHeld := money(field(budget, "held_usd"))
		switch {
		case !truthy(recorded) || (status.s != "completed" && status.s != "failed") ||
			!haveHeld || held.Sign() != 0 || !haveAmount:
			charges[key] = nil
		case charges[key] != nil:
			charges[key] = new(big.Rat).Add(charges[key], amount)
		}
	}
	out := map[ChargeKey]float64{}
	for key, amount := range charges {
		if amount != nil && counts[key] >= cases[key].requests {
			f, _ := amount.Float64()
			out[key] = f
		}
	}
	return out, nil
}
