package pyexec

import (
	"context"
	"errors"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

// Handlers returns one jobs.Handler per kind, keyed by job kind
// ("python.cpu_trial", "python.harbor_check"), for jobs.Runner.Handlers.
func (a *Adapter) Handlers() map[string]jobs.Handler {
	out := map[string]jobs.Handler{}
	for _, k := range Kinds() {
		out[k.JobKind()] = a.handler(k)
	}
	return out
}

func (a *Adapter) handler(kind Kind) jobs.Handler {
	return func(ctx context.Context, c jobs.Claim) (jobs.Outcome, error) {
		spec, err := ParseSpec(c.Payload)
		if err == nil && spec.Kind != kind {
			err = fail(InvalidRequest, "payload kind %q does not match job kind %q", spec.Kind, c.Kind)
		}
		var res []byte
		if err == nil {
			res, err = a.Run(ctx, Identity{JobID: c.JobID, Generation: c.Generation, Attempt: c.Attempt}, spec)
		}
		if err != nil {
			var e *Error
			if errors.As(err, &e) && !e.Code.Retryable() {
				return jobs.Outcome{}, jobs.Permanent(err)
			}
			return jobs.Outcome{}, err
		}
		return jobs.Outcome{Result: res}, nil
	}
}
