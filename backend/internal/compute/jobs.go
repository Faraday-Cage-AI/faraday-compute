package compute

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

// Job kinds. Provisioning and shutdown run as durable jobs so a worker that
// dies mid-way hands the run to the next worker, which continues from the
// journal instead of starting over.
const (
	JobProvision = "compute.provision"
	JobShutdown  = "compute.shutdown"
)

type provisionPayload struct {
	Contracts []Contract `json:"contracts"`
}

type shutdownPayload struct {
	RunID string `json:"run_id"`
}

// ProvisionResult is the result of a finished provision job.
type ProvisionResult struct {
	Receipts []Receipt `json:"receipts"`
}

// EnqueueProvision queues the provisioning of one run's resources. Queueing the
// same run again returns the job that exists. maxAttempts bounds how long a
// rejected or unconfirmed create is waited on; zero means 20.
func EnqueueProvision(ctx context.Context, store *jobs.Store, contracts []Contract, maxAttempts int) (jobs.Job, bool, error) {
	if len(contracts) == 0 {
		return jobs.Job{}, false, errors.New("nothing to provision")
	}
	for _, c := range contracts {
		if err := c.validate(); err != nil {
			return jobs.Job{}, false, err
		}
		if c.RunID != contracts[0].RunID {
			return jobs.Job{}, false, errors.New("contracts of different runs cannot be provisioned together")
		}
	}
	payload, err := json.Marshal(provisionPayload{contracts})
	if err != nil {
		return jobs.Job{}, false, err
	}
	if maxAttempts == 0 {
		maxAttempts = 20
	}
	return store.Enqueue(ctx, jobs.NewJob{
		Kind: JobProvision, Payload: payload, MaxAttempts: maxAttempts,
		DedupeKey: JobProvision + ":" + contracts[0].RunID,
	})
}

// EnqueueShutdown queues the removal of everything a run has. Shutdown is
// repeated until the provider confirms, so the job gets many attempts; zero
// means 50.
func EnqueueShutdown(ctx context.Context, store *jobs.Store, runID string, maxAttempts int) (jobs.Job, bool, error) {
	if runID == "" {
		return jobs.Job{}, false, errors.New("shutdown needs a run id")
	}
	payload, err := json.Marshal(shutdownPayload{runID})
	if err != nil {
		return jobs.Job{}, false, err
	}
	if maxAttempts == 0 {
		maxAttempts = 50
	}
	return store.Enqueue(ctx, jobs.NewJob{
		Kind: JobShutdown, Payload: payload, MaxAttempts: maxAttempts,
		DedupeKey: JobShutdown + ":" + runID,
	})
}

// Handlers returns the job handlers for a runner.
func Handlers(m *Manager, store *jobs.Store) map[string]jobs.Handler {
	return map[string]jobs.Handler{
		JobProvision: func(ctx context.Context, c jobs.Claim) (jobs.Outcome, error) {
			var p provisionPayload
			if err := json.Unmarshal(c.Payload, &p); err != nil {
				return jobs.Outcome{}, jobs.Permanent(err)
			}
			receipts, err := m.ProvisionAll(ctx, p.Contracts)
			var failed *ProvisionError
			switch {
			case err == nil:
				result, err := json.Marshal(ProvisionResult{Receipts: receipts})
				return jobs.Outcome{Result: result}, err
			case errors.As(err, &failed):
				if !failed.CleanedUp && len(p.Contracts) > 0 {
					// Provisioning is over for this run, but its cleanup is not.
					if _, _, qerr := EnqueueShutdown(context.WithoutCancel(ctx), store, p.Contracts[0].RunID, 0); qerr != nil {
						return jobs.Outcome{}, fmt.Errorf("cleanup is pending and could not be queued: %w", qerr)
					}
				}
				return jobs.Outcome{}, jobs.Permanent(err)
			case Retryable(err) && c.Attempt < c.MaxAttempts:
				return jobs.Outcome{}, err // wait, then continue from the journal
			case Retryable(err):
				// The last attempt is spent. What the run already created would
				// keep running, so hand it to a shutdown job before giving up.
				if len(p.Contracts) > 0 {
					if _, _, qerr := EnqueueShutdown(context.WithoutCancel(ctx), store, p.Contracts[0].RunID, 0); qerr != nil {
						return jobs.Outcome{}, fmt.Errorf("attempts are spent and cleanup could not be queued: %w", qerr)
					}
				}
			}
			return jobs.Outcome{}, jobs.Permanent(err)
		},
		JobShutdown: func(ctx context.Context, c jobs.Claim) (jobs.Outcome, error) {
			var p shutdownPayload
			if err := json.Unmarshal(c.Payload, &p); err != nil {
				return jobs.Outcome{}, jobs.Permanent(err)
			}
			done, err := m.Shutdown(ctx, p.RunID)
			switch {
			case done:
				return jobs.Outcome{Result: json.RawMessage(`{"done":true}`)}, nil
			case err != nil:
				return jobs.Outcome{}, err
			}
			return jobs.Outcome{}, errors.New("cleanup is not confirmed yet")
		},
	}
}
