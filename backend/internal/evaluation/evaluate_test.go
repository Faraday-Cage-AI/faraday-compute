package evaluation

import (
	"context"
	"errors"
	"testing"
	"time"
)

// The request timeout reaches the completer as a deadline on its context, and
// a request that runs into it is a counted timeout, not a hang.
func TestRequestsRunUnderTheRequestTimeout(t *testing.T) {
	cases := []Case{{ID: "a", Input: "q", Expected: "yes"}}
	p := Params{Model: "m", Metric: ExactMatch, MinScore: 1, MaxSamples: 10, MaxTokens: 16, RequestTimeoutSeconds: 1, BatchSize: 1}

	var limit time.Duration
	var calls int
	stall := func(ctx context.Context, _ []Request) ([][]byte, error) {
		calls++
		deadline, ok := ctx.Deadline()
		if !ok {
			return nil, errors.New("no deadline reached the completer")
		}
		limit = time.Until(deadline)
		<-ctx.Done()
		return nil, ctx.Err()
	}
	began := time.Now()
	rep, err := Evaluate(context.Background(), p, cases, testSHA, stall)
	if err != nil {
		t.Fatal(err)
	}
	if calls != 1 || limit <= 0 || limit > time.Second {
		t.Fatalf("calls=%d, deadline %v away; want one call under the 1s limit", calls, limit)
	}
	if took := time.Since(began); took > 5*time.Second {
		t.Fatalf("a stalled request held the evaluation for %v", took)
	}
	if rep.FailureCounts["timeout"] != 1 || rep.Errors != 1 || rep.GatePassed {
		t.Fatalf("a request that timed out must count as a timeout and fail the gate: %+v", rep)
	}

	// A caller that cancels is still not a counted timeout.
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if _, err := Evaluate(ctx, p, cases, testSHA, stall); !errors.Is(err, context.Canceled) {
		t.Fatalf("canceled evaluation returned %v", err)
	}
}
