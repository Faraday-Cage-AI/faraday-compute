package evaluation

import (
	"context"
	"encoding/json"
	"errors"
	"math"
	"net"
	"os"
	"sort"
	"strconv"
	"time"
)

// Request is one chat completion the evaluation sends. Every case is one user
// message at temperature zero, so two models see the same prompt.
type Request struct {
	Model       string    `json:"model"`
	Messages    []Message `json:"messages"`
	Temperature int       `json:"temperature"`
	MaxTokens   int       `json:"max_tokens"`
}

// Message is one chat message.
type Message struct {
	Role    string `json:"role"`
	Content string `json:"content"`
}

// Completer sends a group of independent requests and returns one raw JSON
// reply for each, in order. A group of one is an ordinary request. It must
// not retry: a request whose outcome is unknown is never sent again, because
// it may already have been charged.
//
// An error counts the whole group as failed. Return a *Failure to name the
// kind; a timeout error is recognized; anything else is request_failed. A
// canceled context ends the evaluation instead.
type Completer func(ctx context.Context, group []Request) ([][]byte, error)

// Failure names why a request failed, using one of the fixed kinds.
type Failure struct {
	Kind    string
	Message string
}

func (f *Failure) Error() string { return f.Message }

// Params are the bounds of one evaluation, checked like Python's evaluate().
type Params struct {
	Model                 string
	Metric                string
	MinScore              float64
	MaxSamples            int
	MaxTokens             int
	RequestTimeoutSeconds int
	BatchSize             int
	// BeforeRequest runs before every group and may stop the evaluation, for
	// example when the candidate's lease ended or the source was withdrawn.
	BeforeRequest func(context.Context) error
	// Clock returns seconds from a monotonic clock. Tests script it.
	Clock func() float64
}

// Check validates the bounds.
func (p Params) Check() error {
	switch {
	case p.Metric != ExactMatch && p.Metric != Contains && p.Metric != JSONMatch:
		return ErrUnknownMetric
	case !(p.MinScore >= 0 && p.MinScore <= 1) || p.MaxSamples < 1 || p.MaxSamples > MaxSamples:
		return errors.New("Invalid evaluation threshold or sample count")
	case p.MaxTokens < 1 || p.MaxTokens > 8192 || p.RequestTimeoutSeconds < 1 || p.RequestTimeoutSeconds > 120:
		return errors.New("Invalid token or request timeout limit")
	case p.BatchSize < 1 || p.BatchSize > 32:
		return errors.New("Evaluation batch size must be between 1 and 32")
	}
	return nil
}

// roundTo is Python's round(x, digits): the nearest decimal, ties to even.
func roundTo(x float64, digits int) float64 {
	r, _ := strconv.ParseFloat(strconv.FormatFloat(x, 'f', digits, 64), 64)
	return r
}

// promptOrder plans one set of independent prompts, keeping each original
// position. Similar sizes go in one batch when that pads less; it never makes a
// legal request too large for the provider's body limit.
func promptOrder(prompts []string, width int) []int {
	original := make([]int, len(prompts))
	for i := range original {
		original[i] = i
	}
	if width <= 1 || len(prompts) <= width {
		return original
	}
	lengths := make([]int, len(prompts))
	for i, text := range prompts {
		lengths[i] = len(text)
	}
	order := append([]int(nil), original...)
	sort.SliceStable(order, func(a, b int) bool { return lengths[order[a]] < lengths[order[b]] })
	padded := func(sizes []int) int {
		total := 0
		for off := 0; off < len(sizes); off += width {
			group := sizes[off:min(off+width, len(sizes))]
			biggest := 0
			for _, n := range group {
				biggest = max(biggest, n)
			}
			total += biggest * len(group)
		}
		return total
	}
	sorted := make([]int, len(order))
	for i, idx := range order {
		sorted[i] = lengths[idx]
	}
	if padded(sorted) >= padded(lengths) {
		return original
	}
	for off := 0; off < len(order); off += width {
		group := order[off:min(off+width, len(order))]
		if len(group) > 1 {
			size := 0
			for _, idx := range group {
				size += dumpedLen(prompts[idx])
			}
			if size > 2_000_000 {
				return original
			}
		}
	}
	return order
}

// dumpedLen is len(json.dumps(text)): the quoted, ASCII-escaped form.
func dumpedLen(text string) int {
	n := 2
	for _, r := range text {
		switch {
		case r == '"' || r == '\\' || r == '\n' || r == '\r' || r == '\t' || r == '\b' || r == '\f':
			n += 2
		case r >= 0x10000:
			n += 12
		case r < 0x20 || r >= 0x7f:
			n += 6
		default:
			n++
		}
	}
	return n
}

// completedAnswer accepts one finished text answer, never a partial answer or
// an unfinished tool turn. A reply that is not one is a failure kind.
func completedAnswer(result *value) (string, string) {
	choices, ok := result.obj["choices"]
	if !ok || choices.kind != kArray || len(choices.arr) != 1 {
		return "", "invalid_response"
	}
	choice := choices.arr[0]
	reason := ""
	if choice.kind == kObject {
		if r, ok := choice.obj["finish_reason"]; ok && r.kind == kString {
			reason = r.s
		} else {
			reason = "\x00"
		}
	} else {
		reason = "\x00"
	}
	if reason != "stop" {
		switch reason {
		case "length":
			return "", "length_limit"
		case "tool_calls", "function_call", "content_filter":
			return "", "non_text"
		}
		return "", "invalid_response"
	}
	message, ok := choice.obj["message"]
	if !ok || message.kind != kObject {
		return "", "invalid_response"
	}
	if role, ok := message.obj["role"]; !ok || role.kind != kString || role.s != "assistant" {
		return "", "invalid_response"
	}
	if tc, ok := message.obj["tool_calls"]; ok && tc.kind != kNull && !(tc.kind == kArray && len(tc.arr) == 0) {
		return "", "non_text"
	}
	if fc, ok := message.obj["function_call"]; ok && fc.kind != kNull {
		return "", "non_text"
	}
	if rf, ok := message.obj["refusal"]; ok && rf.kind != kNull && !(rf.kind == kString && rf.s == "") {
		return "", "non_text"
	}
	content, ok := message.obj["content"]
	if !ok || content.kind != kString || pyStrip(content.s) == "" {
		return "", "empty_reply"
	}
	return content.s, ""
}

// usage reads the provider's token counts. Missing counts are zero; a count
// that is not a whole nonnegative number invalidates the reply.
func usage(result *value) (prompt, completion int, ok bool) {
	u, present := result.obj["usage"]
	if !present || u.kind == kNull {
		return 0, 0, true
	}
	if u.kind != kObject {
		return 0, 0, false
	}
	read := func(key string) (int, bool) {
		n, present := u.obj[key]
		if !present {
			return 0, true
		}
		if n.kind != kInt || n.i.Sign() < 0 || !n.i.IsInt64() || n.i.Int64() > math.MaxInt32 {
			return 0, false
		}
		return int(n.i.Int64()), true
	}
	var okP, okC bool
	prompt, okP = read("prompt_tokens")
	completion, okC = read("completion_tokens")
	return prompt, completion, okP && okC
}

func isTimeout(err error) bool {
	var ne net.Error
	return errors.Is(err, context.DeadlineExceeded) || errors.Is(err, os.ErrDeadlineExceeded) ||
		(errors.As(err, &ne) && ne.Timeout())
}

// Evaluate sends every case once, scores each finished answer and returns the
// report. Per-request failures are counted, never retried; an error returned
// here means the evaluation itself could not run to the end (a canceled
// context, a refused authorization) and there is no report.
func Evaluate(ctx context.Context, p Params, cases []Case, datasetSHA256 string, complete Completer) (Report, error) {
	if err := p.Check(); err != nil {
		return Report{}, err
	}
	if len(cases) == 0 || len(cases) > p.MaxSamples {
		return Report{}, errors.New("Dataset is empty")
	}
	if p.Clock == nil {
		origin := time.Now()
		p.Clock = func() float64 { return time.Since(origin).Seconds() }
	}
	failures := map[string]int{}
	var latencies []float64
	passed, promptTokens, completionTokens := 0, 0, 0
	completeUsage := true
	started := p.Clock()

	ordered := cases
	if p.BatchSize > 1 && len(cases) > p.BatchSize {
		prompts := make([]string, len(cases))
		for i, c := range cases {
			prompts[i] = c.Input
		}
		ordered = make([]Case, len(cases))
		for i, idx := range promptOrder(prompts, p.BatchSize) {
			ordered[i] = cases[idx]
		}
	}
	for off := 0; off < len(ordered); off += p.BatchSize {
		group := ordered[off:min(off+p.BatchSize, len(ordered))]
		if p.BeforeRequest != nil {
			if err := p.BeforeRequest(ctx); err != nil {
				return Report{}, err
			}
		}
		if err := ctx.Err(); err != nil {
			return Report{}, err
		}
		bodies := make([]Request, len(group))
		for i, c := range group {
			bodies[i] = Request{Model: p.Model, Messages: []Message{{Role: "user", Content: c.Input}}, MaxTokens: p.MaxTokens}
		}
		begin := p.Clock()
		// The completer sees the request timeout as a deadline on its context;
		// Request carries no limit of its own. Python passes the same limit to
		// each upstream call.
		reqCtx, cancel := context.WithTimeout(ctx, time.Duration(p.RequestTimeoutSeconds)*time.Second)
		replies, err := complete(reqCtx, bodies)
		cancel()
		elapsed := (p.Clock() - begin) * 1000
		for range group {
			latencies = append(latencies, elapsed)
		}
		if err == nil && len(replies) != len(group) {
			err = &Failure{Kind: "incomplete_batch", Message: "Incomplete evaluation batch"}
		}
		if err != nil {
			if ctx.Err() != nil {
				return Report{}, ctx.Err()
			}
			kind := "request_failed"
			var f *Failure
			switch {
			case errors.As(err, &f):
				if failureKinds[f.Kind] {
					kind = f.Kind
				}
			case isTimeout(err):
				kind = "timeout"
			}
			// A group whose execution is unknown is never retried, not even case by case.
			failures[kind] += len(group)
			continue
		}
		for i, c := range group {
			result, perr := parse(string(replies[i]))
			if perr != nil || result.kind != kObject {
				failures["invalid_response"]++
				continue
			}
			pt, ct, ok := usage(result)
			if !ok {
				failures["invalid_usage"]++
				continue
			}
			// A rejected or truncated reply can still have used tokens. Keep
			// valid usage even when the reply cannot qualify.
			completeUsage = completeUsage && pt > 0 && ct > 0
			promptTokens += pt
			completionTokens += ct
			answer, kind := completedAnswer(result)
			if kind != "" {
				failures[kind]++
				continue
			}
			correct, err := ScoreAnswer(answer, c.Expected, p.Metric)
			if err != nil {
				return Report{}, err
			}
			if correct {
				passed++
			}
		}
	}
	errs := 0
	for _, n := range failures {
		errs += n
	}
	sort.Float64s(latencies)
	percentile := func(f float64) float64 {
		i := int(math.Ceil(float64(len(latencies))*f)) - 1
		return roundTo(latencies[max(0, i)], 2)
	}
	total := len(cases)
	score := float64(passed) / float64(total)
	r := Report{
		SchemaVersion:       1,
		EvaluationElapsedMS: roundTo((p.Clock()-started)*1000, 2),
		UsageIncomplete:     !completeUsage,
		Model:               p.Model,
		DatasetSHA256:       datasetSHA256,
		Metric:              p.Metric,
		Total:               total,
		Passed:              passed,
		Errors:              errs,
		Score:               score,
		MinScore:            p.MinScore,
		GatePassed:          GateFor(passed, total, errs, p.MinScore),
		LatencyMS:           Latency{P50: percentile(0.5), P95: percentile(0.95)},
		Tokens:              Tokens{Prompt: promptTokens, Completion: completionTokens},
	}
	if p.BatchSize > 1 {
		r.BatchSize = p.BatchSize
		r.Batches = (total + p.BatchSize - 1) / p.BatchSize
	}
	if errs > 0 {
		r.FailureCounts = failures
	}
	raw, err := json.Marshal(r)
	if err != nil {
		return Report{}, err
	}
	r.Raw = raw
	return r, nil
}
