package compute

import (
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

func runWorker(t *testing.T, r *rig) *jobs.Store {
	t.Helper()
	store := jobStore(r)
	runner := &jobs.Runner{
		Store: store, Worker: "w1", Handlers: Handlers(r.m, store),
		Lease: 600 * time.Millisecond, Poll: 20 * time.Millisecond,
		DrainTimeout: 2 * time.Second, StopTimeout: 2 * time.Second,
		Backoff: func(int) time.Duration { return 0 },
		Log:     slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	ctx, cancel := context.WithCancel(t.Context())
	done := make(chan struct{})
	go func() { defer close(done); _ = runner.Run(ctx) }()
	t.Cleanup(func() { cancel(); <-done })
	return store
}

func waitJob(t *testing.T, s *jobs.Store, id string, want jobs.State) jobs.Job {
	t.Helper()
	deadline := time.Now().Add(15 * time.Second)
	for {
		j, err := s.Get(t.Context(), id)
		must(t, err)
		if j.State == want {
			return j
		}
		if j.State.Finished() || time.Now().After(deadline) {
			t.Fatalf("job %s is %s (%v), want %s", id, j.State, ptr(j.LastError), want)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

func ptr(s *string) string {
	if s == nil {
		return ""
	}
	return *s
}

// A provision job that hits an unconfirmed create is retried by the job queue,
// and the retry adopts the resource instead of creating another.
func TestProvisionJobRetriesWithoutDuplicating(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "jrun1", Training, TrainingJob, "fc-jrun1-training", after(time.Hour))
	r.sm.CreateErr, r.sm.Apply = &APIError{Code: "InternalFailure", HTTPStatus: 500}, true
	r.sm.Hide[c.Name] = 2 // invisible for the read after the create and the first retry

	store := runWorker(t, r)
	job, created, err := EnqueueProvision(t.Context(), store, []Contract{c}, 10)
	must(t, err)
	if !created {
		t.Fatal("job not created")
	}
	// Enqueueing the same run again returns the same job.
	again, created, err := EnqueueProvision(t.Context(), store, []Contract{c}, 10)
	must(t, err)
	if created || again.ID != job.ID {
		t.Fatalf("second enqueue created=%v id=%s, want the existing job %s", created, again.ID, job.ID)
	}

	done := waitJob(t, store, job.ID, jobs.Succeeded)
	if done.Attempts < 2 {
		t.Fatalf("attempts = %d, want the job retried", done.Attempts)
	}
	var result ProvisionResult
	must(t, json.Unmarshal(done.Result, &result))
	if len(result.Receipts) != 1 || result.Receipts[0].UID == "" {
		t.Fatalf("result = %s", done.Result)
	}
	if r.sm.CreatedOf(TrainingJob, c.Name) != 1 || r.sm.CreatedOf(Schedule, c.Name) != 1 || r.sm.CreateCalls != 2 {
		t.Fatalf("job creates %d schedule creates %d calls %d, want one of each across retries",
			r.sm.CreatedOf(TrainingJob, c.Name), r.sm.CreatedOf(Schedule, c.Name), r.sm.CreateCalls)
	}
}

// A provision job that fails for good ends, queues its own cleanup, and the
// cleanup job runs until the cluster confirms everything is gone.
func TestFailedProvisionJobQueuesCleanup(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	config := kubeContract(t, "jrun2", Training, "ConfigMap", "fc-jrun2-config", deadline)
	secret := kubeContract(t, "jrun2", Training, "Secret", "fc-jrun2-token", deadline)
	bad := kubeContract(t, "jrun2", Training, "Job", "fc-jrun2-training", deadline)
	bad.Kind = "Deployment"

	store := runWorker(t, r)
	job, _, err := EnqueueProvision(t.Context(), store, []Contract{config, secret, bad}, 5)
	must(t, err)
	failed := waitJob(t, store, job.ID, jobs.Failed)
	if failed.Attempts != 1 {
		t.Fatalf("attempts = %d: an invalid contract must not be retried", failed.Attempts)
	}

	cleanup, created, err := EnqueueShutdown(t.Context(), store, "jrun2", 0)
	must(t, err)
	if created {
		t.Fatal("the failed provision job should already have queued the cleanup")
	}
	waitJob(t, store, cleanup.ID, jobs.Succeeded)
	if r.kube.Count() != 0 || len(openOps(t, r.m, "jrun2")) != 0 {
		t.Fatalf("objects=%d open ops=%d, want everything cleaned up", r.kube.Count(), len(openOps(t, r.m, "jrun2")))
	}
}

func TestEnqueueRejectsBadInput(t *testing.T) {
	r := newRig(t)
	store := jobStore(r)
	if _, _, err := EnqueueProvision(t.Context(), store, nil, 0); err == nil {
		t.Fatal("nothing to provision should be refused")
	}
	a := kubeContract(t, "x", Training, "Job", "a", after(time.Hour))
	b := kubeContract(t, "y", Training, "Job", "b", after(time.Hour))
	if _, _, err := EnqueueProvision(t.Context(), store, []Contract{a, b}, 0); err == nil {
		t.Fatal("contracts of two runs should be refused")
	}
	if _, _, err := EnqueueShutdown(t.Context(), store, "", 0); err == nil {
		t.Fatal("shutdown without a run should be refused")
	}
}
