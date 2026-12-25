package compute

import (
	"errors"
	"sync"
	"testing"
	"time"
)

// A reply lost after the cluster accepted the create must not become a second
// job, whether the resource is seen again at once or only on a later attempt
// from another process.
func TestLostReplyNeverDuplicatesKubernetes(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run1", Training, "Job", "fc-run1-training", after(time.Hour))

	r.kube.LoseReply = true
	r.kube.Hide["fc-run1-training"] = 1 // the read right after the create sees nothing
	_, err := r.m.Provision(t.Context(), c)
	if !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("first attempt: %v, want ErrOutcomeUnknown", err)
	}
	if op := openOps(t, r.m, "run1")[0]; op.State != OpDispatching || !op.Dispatched || op.Receipt != nil {
		t.Fatalf("op = %+v, want dispatching with no receipt", op)
	}

	// The cluster still hides it. Retrying from a fresh process must not create.
	r.kube.Hide["fc-run1-training"] = 2
	for range 2 {
		if _, err := r.manager().Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
			t.Fatalf("retry while hidden: %v, want ErrOutcomeUnknown", err)
		}
	}
	if got := r.kube.CreateCalls; got != 1 {
		t.Fatalf("create calls = %d, want exactly 1 while the outcome is unknown", got)
	}

	// Once it is visible the retry adopts it.
	receipt, err := r.manager().Provision(t.Context(), c)
	must(t, err)
	if receipt.UID == "" || r.kube.TotalCreates() != 1 || r.kube.CreateCalls != 1 {
		t.Fatalf("receipt %+v creates %d calls %d, want one job", receipt, r.kube.TotalCreates(), r.kube.CreateCalls)
	}
	if op := openOps(t, r.m, "run1")[0]; op.State != OpObserved || op.Receipt.UID != receipt.UID {
		t.Fatalf("op = %+v, want observed with the receipt", op)
	}
}

func TestLostReplyNeverDuplicatesSageMaker(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "run2", Training, TrainingJob, "fc-run2-training", after(time.Hour))

	r.sm.CreateErr, r.sm.Apply = errors.New("read tcp: connection reset"), true
	r.sm.Hide["fc-run2-training"] = 1
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("first attempt: %v, want ErrOutcomeUnknown", err)
	}
	r.sm.CreateErr = nil
	receipt, err := r.manager().Provision(t.Context(), c)
	must(t, err)
	if r.sm.CreatedOf(TrainingJob, c.Name) != 1 || r.sm.CreatedOf(Schedule, c.Name) != 1 || r.sm.CreateCalls != 2 {
		t.Fatalf("job creates %d schedule creates %d calls %d, want one of each",
			r.sm.CreatedOf(TrainingJob, c.Name), r.sm.CreatedOf(Schedule, c.Name), r.sm.CreateCalls)
	}
	if receipt.Kind != TrainingJob || receipt.UID == "" {
		t.Fatalf("receipt = %+v", receipt)
	}
}

func TestLostReplyNeverDuplicatesLocal(t *testing.T) {
	r := newRig(t)
	c := Contract{Target: Local, RunID: "run3", Role: Training, Kind: "Process", Name: "training", Deadline: after(time.Hour)}
	r.sup.StartErr, r.sup.StartApplies = errors.New("launch was not confirmed"), true
	// The worker started, so the read after the failed Start finds it.
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatalf("provision: %v", err)
	}
	if _, err := r.manager().Provision(t.Context(), c); err != nil {
		t.Fatalf("second provision: %v", err)
	}
	if r.sup.Starts != 1 {
		t.Fatalf("starts = %d, want 1", r.sup.Starts)
	}
}

// A definitive refusal clears the uncertainty: the create may be tried again,
// but only once the backoff passed, and the provider ends with one resource.
func TestRejectedCreateRetriesAfterBackoff(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "run4", Training, TrainingJob, "fc-run4-training", after(time.Hour))
	quota := &APIError{Code: "ResourceLimitExceeded", HTTPStatus: 400}
	r.sm.CreateErrFor[TrainingJob] = quota

	r.m.Backoff = func(int) time.Duration { return time.Hour }
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrRejected) {
		t.Fatalf("quota: %v, want ErrRejected", err)
	}
	if op := opOfKind(t, r.m, "run4", TrainingJob); op.State != OpRejected || op.Dispatched || op.RetryAt == nil {
		t.Fatalf("op = %+v, want rejected, not dispatched, with a retry time", op)
	}
	// Inside the backoff nothing is sent.
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrRejected) {
		t.Fatalf("inside backoff: %v, want ErrRejected", err)
	}
	if n := r.sm.AttemptsOf(TrainingJob, c.Name); n != 1 {
		t.Fatalf("job create calls = %d inside the backoff, want 1", n)
	}

	delete(r.sm.CreateErrFor, TrainingJob)
	r.m.Backoff = func(int) time.Duration { return 0 }
	// The stored retry time is an hour away; shorten it the way time would.
	execSQL(t, r.db, `UPDATE compute_operations SET retry_at = clock_timestamp() - interval '1 second'`)
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatalf("after backoff: %v", err)
	}
	if r.sm.AttemptsOf(TrainingJob, c.Name) != 2 || r.sm.CreatedOf(TrainingJob, c.Name) != 1 || r.sm.Count() != 2 {
		t.Fatalf("job calls %d job creates %d resources %d, want 2, 1, 2 (job and schedule)",
			r.sm.AttemptsOf(TrainingJob, c.Name), r.sm.CreatedOf(TrainingJob, c.Name), r.sm.Count())
	}
}

// A quota refusal that took SDK retries may follow an accepted attempt, so it is
// not a definitive refusal and must not be answered with another create.
func TestRetriedQuotaRefusalIsNotDefinitive(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "run5", Training, TrainingJob, "fc-run5-training", after(time.Hour))
	r.sm.CreateErrFor[TrainingJob] = &APIError{Code: "ResourceLimitExceeded", HTTPStatus: 400, Retries: 2}
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) || errors.Is(err, ErrRejected) {
		t.Fatalf("got %v, want an unknown outcome", err)
	}
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("retry: %v", err)
	}
	if n := r.sm.AttemptsOf(TrainingJob, c.Name); n != 1 {
		t.Fatalf("job create calls = %d, want 1", n)
	}
}

func TestContractChangeIsRefused(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run6", Training, "Job", "fc-run6-training", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	changed := c
	changed.Spec = rawJSON(t, map[string]any{"apiVersion": "v1", "kind": "Job", "metadata": map[string]any{"name": c.Name}, "spec": map[string]any{"parallelism": 8}})
	if _, err := r.m.Provision(t.Context(), changed); !errors.Is(err, ErrContractChanged) {
		t.Fatalf("got %v, want ErrContractChanged", err)
	}
	if r.kube.CreateCalls != 1 {
		t.Fatalf("create calls = %d, want 1", r.kube.CreateCalls)
	}
}

// A resource that was recorded and then vanished is reported, never recreated.
func TestRecordedResourceIsNeverRecreated(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run7", Training, "Job", "fc-run7-training", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	r.kube.mu.Lock()
	delete(r.kube.objects, objKey("Job", c.Name))
	r.kube.mu.Unlock()
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrMissing) {
		t.Fatalf("got %v, want ErrMissing", err)
	}
	if r.kube.CreateCalls != 1 {
		t.Fatalf("create calls = %d, want 1", r.kube.CreateCalls)
	}
}

func TestDeadlinePassedBeforeAllocation(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run8", Training, "Job", "fc-run8-training", time.Now().Add(-time.Second))
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrDeadline) {
		t.Fatalf("got %v, want ErrDeadline", err)
	}
	if r.kube.CreateCalls != 0 {
		t.Fatal("allocated after the deadline")
	}
}

// Many workers asking for the same resource at once make one create.
func TestConcurrentProvisionsMakeOneCreate(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run9", Training, "Job", "fc-run9-training", after(time.Hour))
	var wg sync.WaitGroup
	errs := make([]error, 8)
	for i := range errs {
		wg.Add(1)
		go func() {
			defer wg.Done()
			_, errs[i] = r.manager().Provision(t.Context(), c)
		}()
	}
	wg.Wait()
	for _, err := range errs {
		if err != nil && !errors.Is(err, ErrOutcomeUnknown) {
			t.Fatalf("unexpected error: %v", err)
		}
	}
	if r.kube.TotalCreates() != 1 || r.kube.CreateCalls != 1 {
		t.Fatalf("creates %d calls %d, want 1 and 1", r.kube.TotalCreates(), r.kube.CreateCalls)
	}
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatalf("settled provision: %v", err)
	}
}

// A resource under the same name that belongs to someone else is never adopted
// and never deleted.
func TestForeignResourceIsNeitherAdoptedNorDeleted(t *testing.T) {
	r := newRig(t)
	foreign := map[string]any{"metadata": map[string]any{
		"labels":      map[string]any{LabelRun: "other-run", LabelRole: "training"},
		"annotations": map[string]any{AnnotationHash: "deadbeef"},
	}}
	r.kube.Put("Job", "fc-run10-training", foreign)
	c := kubeContract(t, "run10", Training, "Job", "fc-run10-training", after(time.Hour))

	_, err := r.m.ProvisionAll(t.Context(), []Contract{c})
	var pe *ProvisionError
	if !errors.As(err, &pe) || !errors.Is(err, ErrOwnership) {
		t.Fatalf("got %v, want an ownership ProvisionError", err)
	}
	if r.kube.CreateCalls != 0 {
		t.Fatal("created over a foreign resource")
	}
	done, _ := r.m.Shutdown(t.Context(), "run10")
	if !r.kube.Has("Job", "fc-run10-training") || len(r.kube.Deleted) != 0 {
		t.Fatalf("foreign resource touched: deleted %v", r.kube.Deleted)
	}
	if done {
		t.Fatal("shutdown claimed to be done while a foreign resource holds the name")
	}
}

// A failed provision removes what the run had already created, and cleanup is
// confirmed by a later pass that sees the cluster empty.
func TestFailedProvisionCleansUpKubernetes(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	good1 := kubeContract(t, "run11", Training, "ConfigMap", "fc-run11-config", deadline)
	good2 := kubeContract(t, "run11", Training, "Secret", "fc-run11-token", deadline)
	bad := kubeContract(t, "run11", Training, "Job", "fc-run11-training", deadline)
	bad.Kind = "Deployment" // the manifest says Job: the contract is invalid

	receipts, err := r.m.ProvisionAll(t.Context(), []Contract{good1, good2, bad})
	var pe *ProvisionError
	if !errors.As(err, &pe) || !errors.Is(err, ErrInvalid) || pe.Name != bad.Name {
		t.Fatalf("got %v, want an invalid ProvisionError for %s", err, bad.Name)
	}
	if len(receipts) != 2 {
		t.Fatalf("receipts = %d, want the two that were created", len(receipts))
	}
	if r.kube.Has("ConfigMap", good1.Name) || r.kube.Has("Secret", good2.Name) {
		t.Fatal("resources of the failed run are still in the cluster")
	}
	if len(r.kube.Deleted) != 2 {
		t.Fatalf("deleted = %v, want both resources removed with their UIDs", r.kube.Deleted)
	}
	// Deletion is only confirmed by a later read.
	done, err := r.m.Shutdown(t.Context(), "run11")
	must(t, err)
	if !done || len(openOps(t, r.m, "run11")) != 0 {
		t.Fatalf("done=%v open=%d, want cleanup confirmed", done, len(openOps(t, r.m, "run11")))
	}
}

func TestFailedProvisionCleansUpSageMaker(t *testing.T) {
	r := newRig(t)
	deadline := after(time.Hour)
	model := smContract(t, "run12", Candidate, Model, "fc-run12-model", deadline)
	config := smContract(t, "run12", Candidate, EndpointConfig, "fc-run12-config", deadline)
	endpoint := smContract(t, "run12", Candidate, Endpoint, "fc-run12-endpoint", deadline)
	r.sm.CreateErrFor[Endpoint] = &APIError{Code: "ValidationException", HTTPStatus: 400}

	_, err := r.m.ProvisionAll(t.Context(), []Contract{model, config, endpoint})
	var pe *ProvisionError
	if !errors.As(err, &pe) || !errors.Is(err, ErrInvalid) {
		t.Fatalf("got %v, want an invalid ProvisionError", err)
	}
	// Deletes were issued at once, but only a later describe confirms them. The
	// stop schedule stays armed until the resources it protects are confirmed gone.
	if r.sm.Count() != 1 || !r.sm.Has(Schedule, endpoint.Name) {
		t.Fatalf("%d resources left after a failed provision, want only the armed schedule", r.sm.Count())
	}
	if pe.CleanedUp {
		t.Fatal("cleanup was reported confirmed before a later read saw the account empty")
	}
	shutdownUntilDone(t, r.m, "run12")
	if len(openOps(t, r.m, "run12")) != 0 || r.sm.Count() != 0 {
		t.Fatalf("open=%d resources=%d, want cleanup confirmed", len(openOps(t, r.m, "run12")), r.sm.Count())
	}
}

// A provider that keeps refusing an operator's cleanup is reported, not lost.
func TestShutdownReportsWhatItCannotConfirm(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run13", Training, "Job", "fc-run13-training", after(time.Hour))
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	r.kube.Unreachable = true
	done, err := r.m.Shutdown(t.Context(), "run13")
	if done || err == nil {
		t.Fatalf("done=%v err=%v, want an unconfirmed cleanup with an error", done, err)
	}
	op := openOps(t, r.m, "run13")[0]
	if op.State != OpRemoving || op.LastError == "" {
		t.Fatalf("op = %+v, want removing with the cause recorded", op)
	}
	// Provisioning is over for a run that is shutting down.
	r.kube.Unreachable = false
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrStopped) {
		t.Fatalf("got %v, want ErrStopped", err)
	}
	// Repeating shutdown finishes the job: one pass asks for deletion, the next
	// sees the cluster empty.
	var done2 bool
	for range 3 {
		if done2, err = r.m.Shutdown(t.Context(), "run13"); err != nil {
			t.Fatal(err)
		}
		if done2 {
			break
		}
	}
	if !done2 || r.kube.Count() != 0 {
		t.Fatalf("done=%v objects=%d, want everything gone", done2, r.kube.Count())
	}
}

// Shutdown finds a resource whose create reply was lost and which was never
// recorded, and removes it.
func TestShutdownFindsUnrecordedResource(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "run14", Training, TrainingJob, "fc-run14-training", after(time.Hour))
	r.sm.CreateErr, r.sm.Apply = errors.New("timeout"), true
	r.sm.Hide[c.Name] = 1
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v", err)
	}
	r.sm.CreateErr = nil

	done, err := r.m.Shutdown(t.Context(), "run14")
	must(t, err)
	if done {
		t.Fatal("a running training job cannot be confirmed gone on the first pass")
	}
	if len(r.sm.Actions) != 1 || r.sm.Actions[0] != "stop:"+c.Name {
		t.Fatalf("actions = %v, want the lost-reply job stopped", r.sm.Actions)
	}
	if op := opOfKind(t, r.m, "run14", TrainingJob); op.Receipt == nil {
		t.Fatal("receipt found during shutdown was not recorded")
	}
	shutdownUntilDone(t, r.m, "run14")
	if r.sm.Has(Schedule, c.Name) {
		t.Fatal("the stop schedule was left after cleanup was confirmed")
	}
}

// A dispatched resource that never shows up is treated as possibly running
// until the cleanup grace after its deadline, then released.
func TestShutdownWaitsOutUncertainCreate(t *testing.T) {
	r := newRig(t)
	c := smContract(t, "run15", Training, TrainingJob, "fc-run15-training", after(400*time.Millisecond))
	r.sm.CreateErr, r.sm.Apply = errors.New("timeout"), true
	r.sm.Hide[c.Name] = 1000 // never visible
	if _, err := r.m.Provision(t.Context(), c); !errors.Is(err, ErrOutcomeUnknown) {
		t.Fatalf("got %v", err)
	}
	r.m.CleanupGrace = 200 * time.Millisecond
	if done, err := r.m.Shutdown(t.Context(), "run15"); done || err != nil {
		t.Fatalf("done=%v err=%v: an unconfirmed create must keep its hold before the deadline", done, err)
	}
	time.Sleep(700 * time.Millisecond)
	shutdownUntilDone(t, r.m, "run15")
}

// A stop that arrives while a create is in flight does not leak the resource
// the create then makes.
func TestStopDuringCreateRemovesTheResource(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run16", Training, "Job", "fc-run16-training", after(time.Hour))
	r.kube.Block, r.kube.Started = make(chan struct{}), make(chan struct{}, 1)

	result := make(chan error, 1)
	go func() { _, err := r.m.Provision(t.Context(), c); result <- err }()
	<-r.kube.Started

	done, err := r.manager().Shutdown(t.Context(), "run16")
	must(t, err)
	if done {
		t.Fatal("shutdown must not finish while a create may still land")
	}
	close(r.kube.Block)
	if err := <-result; !errors.Is(err, ErrStopped) {
		t.Fatalf("provision: %v, want ErrStopped", err)
	}
	if r.kube.Has("Job", c.Name) {
		t.Fatal("the job that landed after the stop is still there")
	}
	if done, err := r.m.Shutdown(t.Context(), "run16"); err != nil || !done {
		t.Fatalf("done=%v err=%v, want cleanup confirmed", done, err)
	}
}

func TestObserve(t *testing.T) {
	r := newRig(t)
	c := kubeContract(t, "run17", Training, "Job", "fc-run17-training", after(time.Hour))
	if st, err := r.m.Observe(t.Context(), "run17", c.Kind, c.Name); !errors.Is(err, ErrNoOperation) {
		t.Fatalf("unknown op: %+v %v", st, err)
	}
	if _, err := r.m.Provision(t.Context(), c); err != nil {
		t.Fatal(err)
	}
	if st, err := r.m.Observe(t.Context(), "run17", c.Kind, c.Name); err != nil || st.Phase != PhasePending {
		t.Fatalf("state = %+v %v, want pending", st, err)
	}
	r.kube.Mutate("Job", c.Name, func(o map[string]any) {
		o["status"] = map[string]any{"conditions": []any{map[string]any{"type": "Complete", "status": "True"}}}
	})
	if st, err := r.m.Observe(t.Context(), "run17", c.Kind, c.Name); err != nil || st.Phase != PhaseSucceeded {
		t.Fatalf("state = %+v %v, want succeeded", st, err)
	}
}
