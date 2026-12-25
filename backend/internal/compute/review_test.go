package compute

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
)

// Kubernetes scopes names by kind, and the Python builder gives a run's
// ConfigMap, NetworkPolicy and Job the same name. They are three operations.
func TestObjectsOfDifferentKindsMayShareAName(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	const name = "fc-run20-training"
	cs := []Contract{
		kubeContract(t, "run20", Training, "ConfigMap", name, deadline),
		kubeContract(t, "run20", Training, "NetworkPolicy", name, deadline),
		kubeContract(t, "run20", Training, "Job", name, deadline),
	}
	receipts, err := r.m.ProvisionAll(t.Context(), cs)
	must(t, err)
	if len(receipts) != 3 || r.kube.Count() != 3 {
		t.Fatalf("receipts %d objects %d, want 3 and 3", len(receipts), r.kube.Count())
	}
	if len(openOps(t, r.m, "run20")) != 3 {
		t.Fatal("want one journal row per kind")
	}
	// Each is observed under its own kind.
	if st, err := r.m.Observe(t.Context(), "run20", "Job", name); err != nil || st.Phase != PhasePending {
		t.Fatalf("job state = %+v %v", st, err)
	}
	if done, err := r.m.Shutdown(t.Context(), "run20"); err != nil || done {
		t.Fatalf("done=%v err=%v after the first pass", done, err)
	}
	if done, err := r.m.Shutdown(t.Context(), "run20"); err != nil || !done || r.kube.Count() != 0 {
		t.Fatalf("done=%v err=%v objects=%d", done, err, r.kube.Count())
	}
}

// The API leaves out empty lists when it serializes a deny-all policy.
func TestEmptyCollectionsMayComeBackOmitted(t *testing.T) {
	k := NewFakeKube()
	p := newKube(k)
	spec := map[string]any{
		"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy", "metadata": map[string]any{"name": "fc-r-training"},
		"spec": map[string]any{"podSelector": map[string]any{}, "policyTypes": []any{"Ingress", "Egress"}, "ingress": []any{}, "egress": []any{}},
	}
	c := Contract{Target: Kubernetes, RunID: "r", Role: Training, Kind: "NetworkPolicy", Name: "fc-r-training", Deadline: after(time.Hour), Spec: rawJSON(t, spec)}
	must(t, p.Create(t.Context(), c))
	k.Mutate("NetworkPolicy", c.Name, func(o map[string]any) {
		s := o["spec"].(map[string]any)
		delete(s, "ingress")
		delete(s, "egress")
		delete(s, "podSelector") // an empty selector is omitted as well
	})
	if r, err := p.Find(t.Context(), c); err != nil || r == nil {
		t.Fatalf("find = %v %v: a valid deny-all policy was reported as drift", r, err)
	}
	// A non-empty list that is missing is still drift.
	k.Mutate("NetworkPolicy", c.Name, func(o map[string]any) { o["spec"].(map[string]any)["policyTypes"] = []any{"Ingress"} })
	if _, err := p.Find(t.Context(), c); !errors.Is(err, ErrDrift) {
		t.Fatalf("got %v, want ErrDrift", err)
	}
	for _, tc := range []struct {
		expected, actual any
		want             bool
	}{
		{[]any{}, nil, true},
		{map[string]any{}, nil, true},
		{[]any{"x"}, nil, false},
		{map[string]any{"a": "1"}, nil, false},
		{map[string]any{"e": []any{}}, map[string]any{}, true},
		{map[string]any{"e": []any{"x"}}, map[string]any{}, false},
	} {
		if got := matchesContract(tc.expected, tc.actual, ""); got != tc.want {
			t.Errorf("matchesContract(%v, %v) = %v, want %v", tc.expected, tc.actual, got, tc.want)
		}
	}
}

// A lookup that fails says nothing about the resource, so it waits: it does not
// fail the run and tear down what was already created.
func TestUnreachableLookupWaitsInsteadOfTearingDown(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	first := kubeContract(t, "run21", Training, "ConfigMap", "fc-run21-config", deadline)
	second := kubeContract(t, "run21", Training, "Job", "fc-run21-training", deadline)

	if _, err := r.m.Provision(t.Context(), first); err != nil {
		t.Fatal(err)
	}
	r.kube.Unreachable = true
	_, err := r.m.ProvisionAll(t.Context(), []Contract{first, second})
	var pe *ProvisionError
	if errors.As(err, &pe) || !Retryable(err) {
		t.Fatalf("got %v, want a retryable error and no teardown", err)
	}
	r.kube.Unreachable = false
	if !r.kube.Has("ConfigMap", first.Name) || len(r.kube.Deleted) != 0 {
		t.Fatal("an outage tore down what the run had created")
	}
	if _, err := r.m.ProvisionAll(t.Context(), []Contract{first, second}); err != nil {
		t.Fatalf("after the outage: %v", err)
	}

	// An unclassified read error behaves the same way.
	if got := readFailure(errors.New("kubectl get failed with exit code 1")); !errors.Is(got, ErrUnreachable) {
		t.Fatalf("got %v, want it wrapped as unreachable", got)
	}
	if got := readFailure(ErrOwnership); !errors.Is(got, ErrOwnership) || errors.Is(got, ErrUnreachable) {
		t.Fatalf("got %v: a verdict must stay a verdict", got)
	}
}

// When the last attempt of a provision job is spent on a "not yet" error, what
// the run already created is handed to a shutdown job.
func TestFinalAttemptQueuesCleanup(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	model := smContract(t, "run22", Candidate, Model, "fc-run22-model", deadline)
	endpoint := smContract(t, "run22", Candidate, Endpoint, "fc-run22-endpoint", deadline)
	r.sm.CreateErrFor[Endpoint] = &APIError{Code: "ResourceLimitExceeded", HTTPStatus: 400}

	store := runWorker(t, r)
	job, _, err := EnqueueProvision(t.Context(), store, []Contract{model, endpoint}, 1)
	must(t, err)
	waitJob(t, store, job.ID, jobs.Failed)

	cleanup, created, err := EnqueueShutdown(t.Context(), store, "run22", 0)
	must(t, err)
	if created {
		t.Fatal("the spent provision job should have queued the cleanup itself")
	}
	waitJob(t, store, cleanup.ID, jobs.Succeeded)
	if r.sm.Count() != 0 {
		t.Fatalf("%d resources left running", r.sm.Count())
	}
}

// Shutdown stops the run, not only the operations that exist yet.
func TestShutdownBeforeProvisionBlocksAllocation(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	first := kubeContract(t, "run23", Training, "ConfigMap", "fc-run23-config", deadline)
	second := kubeContract(t, "run23", Training, "Job", "fc-run23-training", deadline)

	// Shutdown finishes before a queued provision job has started.
	if done, err := r.m.Shutdown(t.Context(), "run23"); err != nil || !done {
		t.Fatalf("done=%v err=%v for a run with nothing yet", done, err)
	}
	if _, err := r.m.Provision(t.Context(), first); !errors.Is(err, ErrStopped) {
		t.Fatalf("got %v, want ErrStopped", err)
	}
	if r.kube.CreateCalls != 0 {
		t.Fatal("allocated after shutdown")
	}

	// And a later contract of a run whose shutdown began after the first.
	other := kubeContract(t, "run24", Training, "ConfigMap", "fc-run24-config", deadline)
	if _, err := r.m.Provision(t.Context(), other); err != nil {
		t.Fatal(err)
	}
	if _, err := r.m.Shutdown(t.Context(), "run24"); err != nil {
		t.Fatal(err)
	}
	later := kubeContract(t, "run24", Training, "Job", "fc-run24-training", deadline)
	if _, err := r.m.Provision(t.Context(), later); !errors.Is(err, ErrStopped) {
		t.Fatalf("got %v, want ErrStopped for a contract that begins after shutdown", err)
	}
	if r.kube.Has("Job", later.Name) {
		t.Fatal("a contract began after shutdown")
	}
	_ = second
}

type slowFind struct {
	Provider
	delay time.Duration
}

func (s slowFind) Find(ctx context.Context, c Contract) (*Receipt, error) {
	time.Sleep(s.delay)
	return s.Provider.Find(ctx, c)
}

// The deadline is checked again, against the database clock, at the moment the
// create is committed, so a slow lookup cannot carry an allocation past it.
func TestSlowLookupCannotCarryAllocationPastDeadline(t *testing.T) {
	r := newRig(t)
	r.m.Providers[Kubernetes] = slowFind{Provider: r.m.Providers[Kubernetes], delay: 400 * time.Millisecond}
	c := kubeContract(t, "run25", Training, "Job", "fc-run25-training", after(250*time.Millisecond))
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrDeadline) {
		t.Fatalf("got %v, want ErrDeadline", err)
	}
	if r.kube.CreateCalls != 0 {
		t.Fatal("created after the deadline")
	}
	op, err := r.m.Journal.Get(t.Context(), "run25", "Job", c.Name)
	must(t, err)
	if op.State != OpPending || op.Dispatched {
		t.Fatalf("op = %+v, want nothing recorded as sent", op)
	}
}

// A resource the cluster changed after it was created (admission, defaulting)
// before its receipt was recorded is still removed by shutdown.
func TestShutdownRemovesDriftedResource(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run26", Training, "Job", "fc-run26-training", after(time.Hour))
	r.kube.LoseReply = true
	r.kube.Hide[c.Name] = 1
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v", err)
	}
	r.kube.Mutate("Job", c.Name, func(o map[string]any) {
		o["spec"].(map[string]any)["template"].(map[string]any)["spec"].(map[string]any)["containers"].([]any)[0].(map[string]any)["resources"].(map[string]any)["limits"].(map[string]any)["memory"] = "64Gi"
	})
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrDrift) {
		t.Fatalf("got %v, want ErrDrift", err)
	}
	if _, err := r.m.Shutdown(t.Context(), "run26"); err != nil {
		t.Fatalf("shutdown: %v", err)
	}
	if r.kube.Has("Job", c.Name) || len(r.kube.Deleted) != 1 {
		t.Fatalf("the drifted job was left in the cluster (deleted %v)", r.kube.Deleted)
	}
}
