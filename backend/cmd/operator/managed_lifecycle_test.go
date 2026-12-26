package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/staging"
)

// These tests drive the managed-run routes of the operator against a migrated,
// disposable database and a simulated cluster. The cluster counts every create
// and runs a small worker that writes a real training receipt and adapter, so a
// run goes through admission, the job runner, provider calls, verification and
// the checkpoint exactly as it would, without a cloud account or a model.

// sim is the outside world: one cluster provider and its workers.
type sim struct {
	root string

	mu      sync.Mutex
	starts  map[string]int
	workers map[string]*simWorker
	gate    chan struct{}
	// verifyDown makes the connection check fail.
	verifyDown bool
}

type simWorker struct {
	phase compute.Phase
	steps int64
	total int64
	stop  chan struct{}
	done  chan struct{}
}

func newSim(t *testing.T) *sim {
	return &sim{root: realTemp(t), starts: map[string]int{}, workers: map[string]*simWorker{}}
}

func (s *sim) creates(id string) int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.starts[id]
}

func (s *sim) totalCreates() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	n := 0
	for _, c := range s.starts {
		n += c
	}
	return n
}

func (s *sim) hold() chan struct{} {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.gate = make(chan struct{})
	return s.gate
}

func (s *sim) Target() compute.Target { return compute.Kubernetes }

func (s *sim) Verify(context.Context) []compute.Check {
	s.mu.Lock()
	defer s.mu.Unlock()
	return []compute.Check{
		{Name: "network_policy", OK: !s.verifyDown, Detail: map[bool]string{true: "unreachable"}[s.verifyDown]},
		{Name: "tenant_namespace", OK: true}, {Name: "shared_volume", OK: true},
	}
}

func (s *sim) Create(_ context.Context, c compute.Contract) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.starts[c.RunID]++
	if _, ok := s.workers[c.RunID]; ok {
		return nil
	}
	var spec struct {
		Steps   json.Number     `json:"steps"`
		Binding json.RawMessage `json:"binding"`
	}
	if err := json.Unmarshal(c.Spec, &spec); err != nil {
		return fmt.Errorf("%w: %v", compute.ErrInvalid, err)
	}
	steps, _ := spec.Steps.Int64()
	w := &simWorker{phase: compute.PhaseRunning, total: steps, stop: make(chan struct{}), done: make(chan struct{})}
	s.workers[c.RunID] = w
	go s.train(c.RunID, w, spec.Binding, s.gate)
	return nil
}

func (s *sim) set(w *simWorker, phase compute.Phase) {
	s.mu.Lock()
	w.phase = phase
	s.mu.Unlock()
}

func (s *sim) train(id string, w *simWorker, binding json.RawMessage, gate chan struct{}) {
	defer close(w.done)
	for step := int64(1); step <= w.total; step++ {
		select {
		case <-w.stop:
			s.set(w, compute.PhaseFailed)
			return
		case <-time.After(time.Millisecond):
		}
		s.mu.Lock()
		w.steps = step
		s.mu.Unlock()
	}
	if gate != nil {
		select {
		case <-gate:
		case <-w.stop:
			s.set(w, compute.PhaseFailed)
			return
		}
	}
	if err := s.writeOutput(id, binding, w.total); err != nil {
		s.set(w, compute.PhaseFailed)
		return
	}
	s.set(w, compute.PhaseSucceeded)
}

// writeOutput is what a worker leaves behind: an adapter pair and a training
// receipt whose digest and binding the operator checks.
func (s *sim) writeOutput(id string, binding json.RawMessage, steps int64) error {
	out := filepath.Join(s.root, "runs", id, "output")
	adapter := filepath.Join(out, "adapter")
	if err := os.MkdirAll(adapter, 0o755); err != nil {
		return err
	}
	for name, content := range map[string]string{"adapter_config.json": `{"peft_type":"LORA","r":2}`, "adapter_model.safetensors": "tensors-" + id} {
		if err := os.WriteFile(filepath.Join(adapter, name), []byte(content), 0o644); err != nil {
			return err
		}
	}
	snapshot, err := adapterSnapshot(adapter)
	if err != nil {
		return err
	}
	parsed, ok := strictJSON(string(binding))
	bound, isObject := parsed.(object)
	if !ok || !isObject {
		return errors.New("binding")
	}
	body := object{
		"schema_version": jsonInt(1), "kind": "causal-lm", "state": "requires_evaluation", "binding": bound,
		"training": object{"method": bound["method"], "dataset_sha256": bound["dataset_sha256"],
			"base_model_sha256": bound["base_model_sha256"], "steps": jsonInt(steps)},
		"model": object{"sha256": sha([]byte("base")), "bytes": jsonInt(4)}, "adapter": snapshot,
	}
	encoded, err := encode(body)
	if err != nil {
		return err
	}
	body["sha256"] = sha(encoded)
	receipt, err := encode(body)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(out, receiptName), receipt, 0o644)
}

func (s *sim) phase(id string) compute.Phase {
	s.mu.Lock()
	defer s.mu.Unlock()
	if w, ok := s.workers[id]; ok {
		return w.phase
	}
	return compute.PhaseAbsent
}

func (s *sim) halt(id string) {
	s.mu.Lock()
	w, ok := s.workers[id]
	s.mu.Unlock()
	if !ok {
		return
	}
	select {
	case <-w.stop:
	default:
		close(w.stop)
	}
	<-w.done
}

func (s *sim) Find(_ context.Context, c compute.Contract) (*compute.Receipt, error) {
	if s.phase(c.RunID) == compute.PhaseAbsent {
		return nil, nil
	}
	return &compute.Receipt{Kind: c.Kind, Name: c.Name, UID: "uid-" + c.Name}, nil
}

func (s *sim) Observe(_ context.Context, c compute.Contract, r compute.Receipt) (compute.State, error) {
	if r.UID != "uid-"+c.Name {
		return compute.State{}, compute.ErrOwnership
	}
	return compute.State{Phase: s.phase(c.RunID)}, nil
}

func (s *sim) Remove(_ context.Context, c compute.Contract, _ compute.Receipt) (bool, error) {
	s.halt(c.RunID)
	return true, nil
}

// Progress is the worker's own step count.
func (s *sim) Progress(_ context.Context, o runs.Order) (*runs.Progress, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	w, ok := s.workers[o.ID]
	if !ok || w.total < 1 {
		return nil, nil
	}
	return &runs.Progress{Stage: "training", Completed: int(w.steps), Total: int(w.total)}, nil
}

// ---- Rig ----

type managedRig struct {
	t    *testing.T
	a    *api
	sim  *sim
	svc  *managedService
	ws   workspace
	data string // the approved dataset's identifier
}

var simResource = func(_ object, binding object) (runs.Resource, error) {
	spec, err := json.Marshal(object{"steps": binding["max_steps"], "binding": binding})
	return runs.Resource{Kind: "sim-job", Spec: spec}, err
}

func newService(t *testing.T, a *api, w *sim) *managedService {
	t.Helper()
	svc, err := newManagedService(a.db, &managedService{
		Registry: &compute.Registry{Providers: map[compute.Target]compute.Provider{compute.Kubernetes: w}},
		Resource: simResource, Progress: w, Secret: []byte(strings.Repeat("k", 32)),
		Poll: 20 * time.Millisecond, Lease: 5 * time.Second, DrainTimeout: 3 * time.Second,
		JobBackoff: func(int) time.Duration { return 50 * time.Millisecond },
		Backoff:    func(int) time.Duration { return 50 * time.Millisecond },
	})
	if err != nil {
		t.Fatal(err)
	}
	return svc
}

func (r *managedRig) saveProfile(name string, edit func(body object)) string {
	r.t.Helper()
	body := object{
		"name": name, "tenant": "demo", "project": "claims", "max_reserved_usd": "20.000000", "max_active_runs": jsonInt(2),
		"compute": object{"backend": "kubernetes", "shared_root": r.sim.root, "full_hourly_usd": "2.00", "per_run_overhead_usd": "0.50"},
		"models": []any{object{"name": "base", "sha256": sha([]byte("base-weights")), "kind": "causal-lm",
			"methods": []any{"sft"}, "license_ref": "apache-2.0"}},
	}
	if edit != nil {
		edit(body)
	}
	encoded, err := encode(body)
	if err != nil {
		r.t.Fatal(err)
	}
	digest := sha(encoded)
	err = r.a.db.Write(r.t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(r.t.Context(), "INSERT INTO managed_profiles(name,tenant,digest,body) VALUES($1,$2,$3,$4)", name, str(body["tenant"]), digest, string(encoded))
		return err
	})
	if err != nil {
		r.t.Fatal(err)
	}
	return digest
}

// newManagedRig is an operator over a migrated database, with one approved
// dataset, a simulated cluster and (when configure is true) a controller.
func newManagedRig(t *testing.T, configure bool) *managedRig {
	t.Helper()
	a, _ := budgetAPI(t)
	a.dataDir = realTemp(t)
	r := &managedRig{t: t, a: a, sim: newSim(t), ws: workspace{"home", "home", "demo"}}
	var lines []string
	for n := range 30 {
		lines = append(lines, fmt.Sprintf(`{"id": "r%02d", "q": "Question %d?", "a": "yes", "g": "entity-%d"}`, n, n, n%9))
	}
	upload := fixtureUpload(strings.Join(lines, "\n") + "\n")
	records, err := readUploadedRecords(upload)
	if err != nil {
		t.Fatal(err)
	}
	store := a.sources(r.ws)
	snapshot, err := store.snapshot(upload, "demo", records)
	if err != nil {
		t.Fatal(err)
	}
	spec, errs := parseDatasetSpec(object{"name": "orders-split", "snapshot_ids": []any{snapshot["id"]}, "input_field": "q", "target_field": "a", "group_field": "g"})
	if len(errs) > 0 {
		t.Fatal(errs)
	}
	dataset, err := store.build(spec, true)
	if err != nil {
		t.Fatal(err)
	}
	r.data = dataset["id"].(string)
	if configure {
		r.svc = newService(t, a, r.sim)
		a.managed = r.svc
		r.svc.Start(t.Context())
		t.Cleanup(r.svc.Close)
	}
	return r
}

// restart replaces the controller with a new one on the same database and
// cluster, as a process restart does, and recovers every run.
func (r *managedRig) restart() {
	r.t.Helper()
	r.svc.Close()
	r.svc = newService(r.t, r.a, r.sim)
	r.a.managed = r.svc
	r.svc.Start(r.t.Context())
	r.t.Cleanup(r.svc.Close)
	r.svc.recover(r.t.Context(), r.ws)
}

func (r *managedRig) serve(p *principal, method, path, body string, headers map[string]string) (int, object) {
	r.t.Helper()
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	for k, v := range headers {
		req.Header.Set(k, v)
	}
	w := httptest.NewRecorder()
	if p != nil {
		if !r.a.managedLifecycle(w, req, r.ws, *p) {
			r.t.Fatalf("%s %s was not taken", method, path)
		}
	} else {
		req.Header.Set("Authorization", "Bearer "+r.a.token)
		r.a.ServeHTTP(w, req)
	}
	var out any
	if w.Body.Len() > 0 {
		if err := json.Unmarshal(w.Body.Bytes(), &out); err != nil {
			r.t.Fatalf("%s %s: %v: %s", method, path, err, w.Body)
		}
	}
	o, ok := out.(map[string]any)
	if !ok {
		o = object{"list": out}
	}
	return w.Code, o
}

func (r *managedRig) must(status int, method, path, body string, headers map[string]string) object {
	r.t.Helper()
	got, out := r.serve(nil, method, path, body, headers)
	if got != status {
		r.t.Fatalf("%s %s: %d want %d: %v", method, path, got, status, out)
	}
	return out
}

func (r *managedRig) count(query string, args ...any) int {
	r.t.Helper()
	var n int
	err := r.a.db.Read(r.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(r.t.Context(), query, args...).Scan(&n)
	})
	if err != nil {
		r.t.Fatal(err)
	}
	return n
}

const runID = "0a1b2c3d-0000-4000-8000-000000000001"

func (r *managedRig) body(id string, change func(object)) string {
	m := object{
		"id": id, "name": "claims-sft", "source": object{"kind": "datasets", "id": r.data}, "model": "base",
		"recipe": object{"method": "sft", "max_steps": 5}, "max_training_usd": "5.00",
	}
	if change != nil {
		change(m)
	}
	out, _ := json.Marshal(m)
	return string(out)
}

func pin(digest string) map[string]string { return map[string]string{profilePinHeader: digest} }

// review quotes a run and returns the headers that submit exactly that quote.
func (r *managedRig) review(digest, body string) (object, map[string]string) {
	r.t.Helper()
	quote := r.must(200, "POST", "/v1/managed-runs/prepare", body, pin(digest))
	approval := obj(quote["approval"])
	return quote, map[string]string{profilePinHeader: digest, approvalHeader: str(approval["token"])}
}

func (r *managedRig) wait(id string, phases ...string) object {
	r.t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	for {
		_, run := r.serve(nil, "GET", "/v1/managed-runs/"+id, "", nil)
		for _, want := range phases {
			if run["phase"] == want {
				return run
			}
		}
		if time.Now().After(deadline) {
			r.t.Fatalf("run %s is %v, wanted %v: %v", id, run["phase"], phases, run)
		}
		time.Sleep(25 * time.Millisecond)
	}
}

func hex32(id string) string { return strings.ReplaceAll(id, "-", "") }

// ---- Tests ----

func TestManagedUnconfiguredInstallationRefusesSafely(t *testing.T) {
	r := newManagedRig(t, false)
	r.saveProfile("cluster", nil) // a saved profile describes history; it is not a controller
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != false || got["reason"] != "Managed compute is not configured" {
		t.Fatalf("%v", got)
	}
	r.must(503, "GET", "/v1/managed-runs/catalog?include_workspace_policy=true", "", nil)
	for _, route := range []string{"/v1/managed-runs/prepare", "/v1/managed-runs", "/v1/managed-runs/verify-connection", "/v1/managed-runs/" + runID + "/stop"} {
		got := r.must(409, "POST", route, r.body(runID, nil), pin(strings.Repeat("a", 64)))
		if got["detail"] != "Managed compute is not configured" {
			t.Errorf("%s: %v", route, got)
		}
	}
	if n := r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs"); n != 0 {
		t.Fatalf("an unconfigured operator wrote %d rows", n)
	}
}

func TestManagedCatalogFollowsTheSavedProfile(t *testing.T) {
	r := newManagedRig(t, true)
	// Configured controller, nothing saved: still the safe refusal.
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != false || got["reason"] != "Managed compute is not configured" {
		t.Fatalf("%v", got)
	}
	digest := r.saveProfile("cluster", nil)
	got := r.must(200, "GET", "/v1/managed-runs/catalog?include_workspace_policy=true", "", nil)
	if got["available"] != true || got["profile"] != "cluster" || obj(got["compute"])["profile_sha256"] != digest || len(got["models"].([]any)) != 1 {
		t.Fatalf("%v", got)
	}
	if policy := obj(got["workspace_policy"]); policy["tenant"] != "demo" || policy["workspace_role"] != "admin" {
		t.Fatalf("%v", policy)
	}
	if options := got["training_options"].([]any); len(options) != 1 || obj(options[0])["method"] != "sft" {
		t.Fatalf("%v", options)
	}
	// A second saved profile needs a choice. Another workspace's profile is invisible.
	r.saveProfile("other", func(b object) { b["tenant"] = "someone-else" })
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != true {
		t.Fatalf("another workspace's profile changed this catalog: %v", got)
	}
	r.saveProfile("second", nil)
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != false || !strings.Contains(str(got["reason"]), "Choose one active compute profile") {
		t.Fatalf("%v", got)
	}
	r.svc.Profile = "cluster"
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != true {
		t.Fatalf("%v", got)
	}
	// A target nobody configured is unavailable, not launchable.
	r.svc.Registry.Providers = map[compute.Target]compute.Provider{}
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != false || got["reason"] != "Managed compute is not configured" {
		t.Fatalf("%v", got)
	}
}

func TestManagedRunFromVerificationToCompletion(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)

	// Verify the target. The pin is required, and a stale one is refused.
	r.must(409, "POST", "/v1/managed-runs/verify-connection", "", nil)
	r.must(409, "POST", "/v1/managed-runs/verify-connection", "", pin(strings.Repeat("0", 64)))
	check := r.must(200, "POST", "/v1/managed-runs/verify-connection", `{"gpu_quotas":false}`, pin(digest))
	if check["ok"] != true || check["target"] != "kubernetes" || len(check["checks"].([]any)) != 3 {
		t.Fatalf("%v", check)
	}
	r.sim.verifyDown = true
	if got := r.must(200, "POST", "/v1/managed-runs/verify-connection", "", pin(digest)); got["ok"] != false {
		t.Fatalf("%v", got)
	}
	r.sim.verifyDown = false
	if n := r.sim.totalCreates() + r.count("SELECT count(*) FROM run_orders"); n != 0 {
		t.Fatalf("a connection check allocated or recorded something: %d", n)
	}

	// Quote it. A quote reserves nothing.
	body := r.body(runID, nil)
	quote, headers := r.review(digest, body)
	if quote["id"] != hex32(runID) || quote["blocked"] != false || quote["hold_usd"] != "5.00" || quote["profile_sha256"] != digest {
		t.Fatalf("%v", quote)
	}
	if n := r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs"); n != 0 {
		t.Fatalf("a quote held %d things", n)
	}

	// Approve it once.
	release := r.sim.hold()
	run := r.must(202, "POST", "/v1/managed-runs", body, headers)
	id := str(run["id"])
	if id != hex32(runID) || run["tenant"] != "demo" || run["compute"] == nil {
		t.Fatalf("%v", run)
	}
	r.wait(id, "training")
	// Follow progress: it only moves forward and reaches the step limit.
	deadline := time.Now().Add(20 * time.Second)
	for {
		metrics := r.must(200, "GET", "/v1/managed-runs/"+runID+"/metrics", "", nil)
		if metrics["state"] == "reported" && metrics["completed"] == float64(5) && metrics["total"] == float64(5) {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("no progress: %v", metrics)
		}
		time.Sleep(25 * time.Millisecond)
	}
	close(release)
	done := r.wait(id, "artifact_ready")
	if obj(done["progress"])["artifact"] == nil || obj(obj(done["progress"])["artifact"])["state"] != "requires_evaluation" {
		t.Fatalf("%v", done)
	}
	if n := r.sim.creates(id); n != 1 {
		t.Fatalf("the provider saw %d creates", n)
	}
	if r.count("SELECT count(*) FROM run_checkpoints WHERE run_id=$1", id) != 1 || r.count("SELECT count(*) FROM managed_compute_holds WHERE run_id=$1 AND held_micro > 0", id) != 1 {
		t.Fatal("expected one checkpoint and a hold kept for billing evidence on a cloud run")
	}

	events := r.must(200, "GET", "/v1/managed-runs/"+runID+"/events", "", nil)["list"].([]any)
	var actions []string
	for _, e := range events {
		actions = append(actions, str(obj(e)["action"]))
		if obj(e)["seq"] == nil || obj(e)["at"] == nil || obj(e)["actor"] == nil {
			t.Fatalf("%v", e)
		}
	}
	if joined := strings.Join(actions, ","); !strings.HasPrefix(joined, "submitted,phase_changed") || !strings.Contains(joined, "checkpoint_registered") {
		t.Fatalf("%v", actions)
	}
	// The same approved request again returns the run and changes nothing.
	again := r.must(202, "POST", "/v1/managed-runs", body, headers)
	if again["id"] != id || r.count("SELECT count(*) FROM run_orders") != 1 || r.count("SELECT count(*) FROM managed_compute_holds") != 1 || r.sim.creates(id) != 1 {
		t.Fatalf("a repeat made more work: %v", again)
	}
	r.must(404, "GET", "/v1/managed-runs/"+"0a1b2c3d-0000-4000-8000-0000000000ff", "", nil)
	// A finished run stays finished when stopped.
	if stopped := r.must(200, "POST", "/v1/managed-runs/"+runID+"/stop", "", nil); stopped["phase"] != "artifact_ready" {
		t.Fatalf("%v", stopped)
	}
}

func TestManagedApprovalIsBoundAndExpires(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	now := time.Now()
	r.svc.Now = func() time.Time { return now }
	body := r.body(runID, nil)
	_, headers := r.review(digest, body)
	empty := func() int {
		return r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs") + r.sim.totalCreates()
	}

	// No approval, a garbled one, one for another run, and one for another plan.
	r.must(409, "POST", "/v1/managed-runs", body, pin(digest))
	r.must(409, "POST", "/v1/managed-runs", body, map[string]string{profilePinHeader: digest, approvalHeader: "v1.1.abc"})
	other := "0a1b2c3d-0000-4000-8000-000000000002"
	r.must(409, "POST", "/v1/managed-runs", r.body(other, nil), headers)
	r.must(409, "POST", "/v1/managed-runs", r.body(runID, func(m object) { m["max_training_usd"] = "6.00" }), headers)
	if n := empty(); n != 0 {
		t.Fatalf("a refused submission left %d rows or creates", n)
	}

	// Expired.
	now = now.Add(r.svc.ttl() + time.Second)
	expired := r.must(409, "POST", "/v1/managed-runs", body, headers)
	if !strings.Contains(str(expired["detail"]), "expired") {
		t.Fatalf("%v", expired)
	}
	if n := empty(); n != 0 {
		t.Fatalf("an expired approval left %d rows or creates", n)
	}

	// A fresh review works, and the approval is spent by its run: another run
	// cannot borrow it, and a replay returns the first run.
	_, headers = r.review(digest, body)
	first := r.must(202, "POST", "/v1/managed-runs", body, headers)
	r.must(409, "POST", "/v1/managed-runs", r.body(other, nil), headers)
	now = now.Add(r.svc.ttl() + time.Second) // a late replay is an exact retry, not a new run
	if replay := r.must(202, "POST", "/v1/managed-runs", body, headers); replay["id"] != first["id"] {
		t.Fatalf("%v", replay)
	}
	if r.count("SELECT count(*) FROM run_orders") != 1 || r.count("SELECT count(*) FROM managed_compute_holds") != 1 {
		t.Fatal("a replay made a second run or hold")
	}
	// The same run ID with a different request is refused, not merged.
	r.must(409, "POST", "/v1/managed-runs", r.body(runID, func(m object) { m["max_training_usd"] = "6.00" }), headers)
	r.wait(str(first["id"]), "artifact_ready")
}

func TestManagedDuplicateSubmissionsMakeOneRun(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, nil)
	_, headers := r.review(digest, body)
	release := r.sim.hold()
	var wg sync.WaitGroup
	var mu sync.Mutex
	statuses := map[int]int{}
	for range 12 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			status, out := r.serve(nil, "POST", "/v1/managed-runs", body, headers)
			mu.Lock()
			defer mu.Unlock()
			statuses[status]++
			if status == 202 && out["id"] != hex32(runID) {
				t.Errorf("%v", out)
			}
		}()
	}
	wg.Wait()
	if statuses[202] != 12 {
		t.Fatalf("%v", statuses)
	}
	r.wait(hex32(runID), "training")
	if n := r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs WHERE kind='runs.drive'"); n != 3 {
		t.Fatalf("expected one run, one hold and one drive job, found %d rows", n)
	}
	close(release)
	r.wait(hex32(runID), "artifact_ready")
	if n := r.sim.creates(hex32(runID)); n != 1 {
		t.Fatalf("%d creates", n)
	}
}

func TestManagedAdmissionChecksComeBeforeDispatch(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	nothing := func(when string) {
		t.Helper()
		if n := r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs") + r.sim.totalCreates(); n != 0 {
			t.Fatalf("%s left %d rows or creates", when, n)
		}
	}
	good := r.body(runID, nil)
	_, headers := r.review(digest, good)

	// Roles. Only administrators spend or stop compute; members may review.
	admin, member, viewer := principal{method: "cloudflare_access", role: "admin"}, principal{method: "cloudflare_access", role: "member"}, principal{method: "cloudflare_access", role: "viewer"}
	for name, c := range map[string]struct {
		p       principal
		method  string
		path    string
		headers map[string]string
		status  int
	}{
		"member creates":      {member, "POST", "/v1/managed-runs", headers, 403},
		"viewer creates":      {viewer, "POST", "/v1/managed-runs", headers, 403},
		"member stops":        {member, "POST", "/v1/managed-runs/" + runID + "/stop", nil, 403},
		"member verifies":     {member, "POST", "/v1/managed-runs/verify-connection", pin(digest), 403},
		"viewer quotes":       {viewer, "POST", "/v1/managed-runs/prepare", pin(digest), 403},
		"member quotes":       {member, "POST", "/v1/managed-runs/prepare", pin(digest), 200},
		"model credential":    {principal{method: "inference_credential"}, "GET", "/v1/managed-runs/catalog", nil, 403},
		"trace credential":    {principal{method: "trace_credential"}, "GET", "/v1/managed-runs/" + runID, nil, 403},
		"viewer reads":        {viewer, "GET", "/v1/managed-runs/catalog", nil, 200},
		"admin quotes":        {admin, "POST", "/v1/managed-runs/prepare", pin(digest), 200},
		"wrong method create": {admin, "GET", "/v1/managed-runs", nil, 405},
	} {
		p := c.p
		body := ""
		if c.method == "POST" && !strings.HasSuffix(c.path, "/stop") && !strings.HasSuffix(c.path, "verify-connection") {
			body = good
		}
		if status, out := r.serve(&p, c.method, c.path, body, c.headers); status != c.status {
			t.Errorf("%s: %d want %d: %v", name, status, c.status, out)
		}
	}
	nothing("role checks")

	// Profile, model, limits.
	r.must(409, "POST", "/v1/managed-runs", good, map[string]string{approvalHeader: headers[approvalHeader]})
	r.must(409, "POST", "/v1/managed-runs", good, map[string]string{profilePinHeader: strings.Repeat("b", 64), approvalHeader: headers[approvalHeader]})
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["model"] = "unapproved" }), pin(digest))
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["recipe"] = object{"method": "dpo", "max_steps": 5} }), pin(digest))
	if got := r.must(409, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["max_training_usd"] = "25.00" }), pin(digest)); !strings.Contains(str(got["detail"]), "above what the compute profile may reserve") {
		t.Fatalf("%v", got)
	}
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["max_training_usd"] = "0" }), pin(digest))
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["unknown"] = true }), pin(digest))
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["recipe"] = object{"method": "sft", "max_steps": 0} }), pin(digest))

	// Dataset: unknown, wrong kind, and one whose upload was withdrawn.
	r.must(404, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["source"] = object{"kind": "datasets", "id": strings.Repeat("c", 64)} }), pin(digest))
	r.must(422, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) { m["source"] = object{"kind": "snapshots", "id": r.data} }), pin(digest))
	nothing("rejected requests")

	// Withdrawing consent after review blocks admission even with a valid approval.
	err := r.a.db.Write(r.t.Context(), "home", func(q database.Queries) error {
		manifest, err := r.a.sources(r.ws).metadata("datasets", r.data)
		if err != nil {
			return err
		}
		for _, id := range obj(manifest["spec"])["snapshot_ids"].([]any) {
			if _, err := q.Exec(r.t.Context(), "INSERT INTO withdrawn_uploads(tenant,snapshot_id,dataset_id,actor,withdrawn_at) VALUES('demo',$1,$2,'admin','2026-12-25T00:00:00+00:00')", id, r.data); err != nil {
				return err
			}
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	if got := r.must(409, "POST", "/v1/managed-runs", good, headers); !strings.Contains(str(got["detail"]), "withdrawn") {
		t.Fatalf("%v", got)
	}
	nothing("withdrawn consent")
	r.must(409, "POST", "/v1/managed-runs/prepare", good, pin(digest))
	nothing("a quote after withdrawal")
}

func TestManagedQuotePinsStorageUntilVerifiedPublication(t *testing.T) {
	r := newManagedRig(t, false)
	r.svc = newService(t, r.a, r.sim)
	store := &staging.DirStore{Root: t.TempDir(), Owner: "test", AtRestEncrypted: true}
	if err := os.Chmod(store.Root, 0700); err != nil {
		t.Fatal(err)
	}
	r.svc.Archiver = &staging.Archiver{Store: store, Owner: store.Owner, Root: filepath.Join(r.sim.root, "runs"), MaxBytes: 1 << 30, TempDir: t.TempDir()}
	r.a.managed = r.svc
	r.svc.Start(t.Context())
	t.Cleanup(r.svc.Close)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, nil)
	price := func(revision int, rate string) {
		t.Helper()
		r.must(200, "POST", "/v1/workspace-budget", fmt.Sprintf(`{"limit_usd":"10","reset_day":1,"storage_reserve_usd":"0","projects":[{"project":"claims","limit_usd":"5.25"}],"expected_revision":%d,"archive_usd_per_gib_month":"%s"}`, revision, rate), nil)
	}
	price(0, "0.26")
	blocked := r.must(200, "POST", "/v1/managed-runs/prepare?include_blocked=true", body, pin(digest))
	if blocked["blocked"] != true || blocked["approval"] != nil || blocked["archive_reserve_usd"] != "0.260000" {
		t.Fatal("the project cap must include the checkpoint before issuing approval")
	}
	price(1, "0.25")
	quote, headers := r.review(digest, body)
	if quote["archive_reserve_usd"] != "0.250000" || quote["archive_bytes"] != float64(1<<30) {
		t.Fatal("quote did not include the approved storage limit and allowance")
	}
	price(2, "0.20")
	r.must(409, "POST", "/v1/managed-runs", body, headers)
	if r.sim.totalCreates()+r.count("SELECT count(*) FROM managed_archive_holds") != 0 {
		t.Fatal("stale approval left work or storage")
	}
	_, headers = r.review(digest, body)
	run := r.must(202, "POST", "/v1/managed-runs", body, headers)
	id := str(run["id"])
	r.wait(id, "artifact_ready")
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	if r.count("SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND project='claims' AND verified=1 AND bytes BETWEEN 1 AND 1073741823", id) != 1 || r.sim.totalCreates() != 1 {
		t.Fatal("expected one launch and one measured archive after retry")
	}
}

func TestManagedBudgetAndConcurrencyLimitsHoldBackDispatch(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", func(b object) { b["max_active_runs"] = jsonInt(1) })
	// A $4 project cap cannot hold a $5 run.
	r.must(200, "POST", "/v1/workspace-budget", `{"limit_usd":"10","reset_day":1,"storage_reserve_usd":"1","projects":[{"project":"claims","limit_usd":"4"}],"expected_revision":0}`, nil)
	body := r.body(runID, nil)
	if got := r.must(409, "POST", "/v1/managed-runs/prepare", body, pin(digest)); got["detail"] == nil {
		t.Fatalf("%v", got)
	}
	blocked := r.must(200, "POST", "/v1/managed-runs/prepare?include_blocked=true", body, pin(digest))
	if blocked["blocked"] != true || blocked["approval"] != nil || len(blocked["blocks"].([]any)) == 0 {
		t.Fatalf("%v", blocked)
	}
	// An approval issued before the cap was lowered cannot spend past it.
	r.must(200, "POST", "/v1/workspace-budget", `{"limit_usd":"10","reset_day":1,"storage_reserve_usd":"1","projects":[{"project":"claims","limit_usd":"6"}],"expected_revision":1}`, nil)
	_, headers := r.review(digest, body)
	r.must(200, "POST", "/v1/workspace-budget", `{"limit_usd":"10","reset_day":1,"storage_reserve_usd":"1","projects":[{"project":"claims","limit_usd":"4"}],"expected_revision":2}`, nil)
	if got := r.must(409, "POST", "/v1/managed-runs", body, headers); got["detail"] == nil {
		t.Fatalf("%v", got)
	}
	if n := r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds") + r.count("SELECT count(*) FROM jobs") + r.sim.totalCreates(); n != 0 {
		t.Fatalf("a refused admission left %d rows or creates", n)
	}

	// The profile runs one run at a time.
	r.must(200, "POST", "/v1/workspace-budget", `{"limit_usd":"20","reset_day":1,"storage_reserve_usd":"1","projects":[{"project":"claims","limit_usd":"15"}],"expected_revision":3}`, nil)
	release := r.sim.hold()
	second := "0a1b2c3d-0000-4000-8000-000000000002"
	// Both runs are reviewed while nothing is active, so only the check made
	// under the admission lock can keep the second one out.
	_, headers = r.review(digest, body)
	secondBody := r.body(second, nil)
	_, secondHeaders := r.review(digest, secondBody)
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	if got := r.must(409, "POST", "/v1/managed-runs", secondBody, secondHeaders); !strings.Contains(str(got["detail"]), "maximum number of runs") {
		t.Fatalf("%v", got)
	}
	if got := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil); got["available"] != false || !strings.Contains(str(got["reason"]), "maximum number of runs") {
		t.Fatalf("%v", got)
	}
	r.must(409, "POST", "/v1/managed-runs/prepare", r.body(second, nil), pin(digest))
	if r.count("SELECT count(*) FROM run_orders") != 1 {
		t.Fatal("a second run was admitted past the profile limit")
	}
	close(release)
	r.wait(hex32(runID), "artifact_ready")
}

func TestManagedAdmissionCountsPythonRunsAndBothStages(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", func(b object) { b["max_active_runs"] = jsonInt(1) })
	body := r.body(runID, nil)
	_, headers := r.review(digest, body)
	ctx := t.Context()
	write := func(query string) {
		t.Helper()
		if err := r.a.db.Write(ctx, "home", func(q database.Queries) error {
			_, err := q.Exec(ctx, query)
			return err
		}); err != nil {
			t.Fatal(err)
		}
	}
	// One Python job consumes a single slot, even with two stage reservations.
	write(`INSERT INTO managed_runs(id,tenant,profile,create_digest,phase,revision,body) VALUES
		('prior','demo','cluster','test','serving',1,'{}'),
		('other','demo','different','test','serving',1,'{}'),
		('foreign','other','cluster','test','serving',1,'{}')`)
	write(`INSERT INTO managed_compute_holds(run_id,stage,reserved_micro,held_micro) VALUES
		('prior','training',10000000,10000000),('prior','serving',6000000,6000000),
		('other','training',8000000,8000000),('foreign','training',9000000,9000000)`)
	catalog := r.must(200, "GET", "/v1/managed-runs/catalog", "", nil)
	if catalog["active_runs"] != float64(1) || catalog["available"] != false {
		t.Fatalf("expected one occupied slot, got %v", catalog)
	}
	r.must(409, "POST", "/v1/managed-runs", body, headers)
	// The job finishes but one stage is still held. The other costs $9.01.
	write(`UPDATE managed_runs SET phase='evaluation_failed' WHERE id='prior'`)
	write(`UPDATE managed_compute_holds SET held_micro=0, charge_micro=9010000, revision=1
		WHERE run_id='prior' AND stage='training'`)
	for _, path := range []string{"/v1/managed-runs/prepare", "/v1/managed-runs"} {
		got := r.must(409, "POST", path, body, headers)
		if !strings.Contains(str(got["detail"]), "Available USD 4.990000") {
			t.Fatalf("expected combined profile commitment, got %v", got)
		}
	}
	r.must(200, "POST", "/v1/managed-runs/prepare",
		r.body(runID, func(m object) { m["max_training_usd"] = "4.99" }), pin(digest))
	if r.count("SELECT count(*) FROM run_orders") != 0 || r.sim.totalCreates() != 0 {
		t.Fatal("refused admission created work")
	}
}

// The profile's allowance is one budget for every run it funds, not a limit on
// each request: what earlier runs still hold or were charged comes off it, and
// that includes finished runs whose hold awaits the provider's billing.
func TestManagedProfileAllowanceCoversEveryRunItFunds(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil) // USD 20 for the profile, two runs at a time
	money := func(m object) { m["max_training_usd"] = "15.00" }
	second := "0a1b2c3d-0000-4000-8000-000000000002"
	third := "0a1b2c3d-0000-4000-8000-000000000003"
	// Both are reviewed while nothing is committed, so only the check made
	// under the admission lock can keep the second one out.
	_, first := r.review(digest, r.body(runID, money))
	_, secondHeaders := r.review(digest, r.body(second, money))
	r.must(202, "POST", "/v1/managed-runs", r.body(runID, money), first)
	got := r.must(409, "POST", "/v1/managed-runs", r.body(second, money), secondHeaders)
	if !strings.Contains(str(got["detail"]), "insufficient uncommitted funds") || !strings.Contains(str(got["detail"]), "Available USD 5.000000") {
		t.Fatalf("%v", got)
	}
	if n := r.count("SELECT count(*) FROM run_orders") + r.count("SELECT count(*) FROM managed_compute_holds"); n != 2 {
		t.Fatalf("a refused run left rows: %d", n)
	}
	// A new quote sees the same allowance.
	r.must(409, "POST", "/v1/managed-runs/prepare", r.body(third, money), pin(digest))
	blocked := r.must(200, "POST", "/v1/managed-runs/prepare?include_blocked=true", r.body(third, money), pin(digest))
	if blocked["blocked"] != true || blocked["approval"] != nil {
		t.Fatalf("%v", blocked)
	}
	// A run that fits in what is left is quoted.
	r.must(200, "POST", "/v1/managed-runs/prepare", r.body(third, func(m object) { m["max_training_usd"] = "5.00" }), pin(digest))

	// A finished run keeps counting while it holds money or has been charged.
	r.wait(hex32(runID), "artifact_ready")
	committed := r.count("SELECT COALESCE(SUM(held_micro + COALESCE(charge_micro, 0)), 0)::bigint FROM managed_compute_holds")
	if committed == 0 {
		t.Fatal("a finished run left nothing committed")
	}
	over := budget.Dollars(20_000_000 - int64(committed) + 1)
	if got := r.must(409, "POST", "/v1/managed-runs/prepare", r.body(third, func(m object) { m["max_training_usd"] = over }), pin(digest)); !strings.Contains(str(got["detail"]), "insufficient uncommitted funds") {
		t.Fatalf("%v", got)
	}
}

// A reservation must pay for the whole time limit. A 24-hour deadline behind a
// few dollars would let the provider train after the money is gone.
func TestManagedReservationMustCoverTheTrainingDeadline(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil) // USD 2.00 an hour and USD 0.50 per run
	prepare := func(status int, limit string, seconds int) object {
		return r.must(status, "POST", "/v1/managed-runs/prepare", r.body(runID, func(m object) {
			m["max_training_usd"], m["training_timeout_seconds"] = limit, seconds
		}), pin(digest))
	}
	if got := prepare(422, "20.00", 86400); !strings.Contains(str(got["detail"]), "USD 48.500000") {
		t.Fatalf("%v", got)
	}
	prepare(422, "4.49", 7200)
	prepare(200, "4.50", 7200)
	prepare(200, "2.50", 3600)
	prepare(422, "2.49", 3600)
	_, headers := r.review(digest, r.body(runID, func(m object) { m["max_training_usd"], m["training_timeout_seconds"] = "4.50", 7200 }))
	// A longer deadline cannot ride on a quote for a shorter one: the cost
	// check refuses it, and so would the approval, which is bound to the plan.
	r.must(422, "POST", "/v1/managed-runs", r.body(runID, func(m object) { m["max_training_usd"], m["training_timeout_seconds"] = "4.50", 86400 }), headers)
	if n := r.count("SELECT count(*) FROM run_orders") + r.sim.totalCreates(); n != 0 {
		t.Fatalf("a refused run left %d rows or creates", n)
	}
}

func TestManagedProfileRatesFeedTheDeadlineCost(t *testing.T) {
	cloud := savedProfile{hourlyMicro: 2_000_000, overheadMicro: 500_000, cleanupSeconds: 1800}
	if got := cloud.trainingCost(7200); got != 5_500_000 {
		t.Fatalf("cost with cleanup funded: %d", got)
	}
	if got := (savedProfile{hourlyMicro: 1}).trainingCost(1); got != 1 {
		t.Fatalf("a partial microdollar rounds up: %d", got)
	}
	parse := func(compute object) error {
		body := object{"name": "p", "tenant": "demo", "project": "claims", "max_reserved_usd": "20", "compute": compute,
			"models": []any{object{"name": "base", "methods": []any{"sft"}}}}
		encoded, err := encode(body)
		if err != nil {
			t.Fatal(err)
		}
		_, err = parseProfile("demo", sha(encoded), string(encoded))
		return err
	}
	cluster := func(change func(object)) object {
		c := object{"backend": "kubernetes", "shared_root": "/shared", "full_hourly_usd": "2.00"}
		if change != nil {
			change(c)
		}
		return c
	}
	if err := parse(cluster(nil)); err != nil {
		t.Fatal(err)
	}
	// A cloud profile without a reviewed rate cannot price a deadline.
	for _, c := range []object{cluster(func(c object) { delete(c, "full_hourly_usd") }), cluster(func(c object) { c["full_hourly_usd"] = "0" }), cluster(func(c object) { c["per_run_overhead_usd"] = "-1" })} {
		if err := parse(c); err == nil {
			t.Fatalf("accepted %v", c)
		}
	}
	// SageMaker funds the cleanup window the profile declares.
	sage := cluster(func(c object) { c["backend"] = "aws-sagemaker"; c["aws"] = object{"cleanup_seconds": jsonInt(3600)} })
	var found savedProfile
	body := object{"name": "p", "tenant": "demo", "project": "claims", "max_reserved_usd": "20", "compute": sage,
		"models": []any{object{"name": "base", "methods": []any{"sft"}}}}
	encoded, _ := encode(body)
	found, err := parseProfile("demo", sha(encoded), string(encoded))
	if err != nil || found.cleanupSeconds != 3600 {
		t.Fatalf("%v %v", found.cleanupSeconds, err)
	}
}

func TestManagedStopFollowsCancellationToCleanup(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, func(m object) { m["recipe"] = object{"method": "sft", "max_steps": 5} })
	_, headers := r.review(digest, body)
	release := r.sim.hold() // never released: only a stop ends this run
	t.Cleanup(func() { close(release) })
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	id := hex32(runID)
	r.wait(id, "training")

	r.must(404, "POST", "/v1/managed-runs/0a1b2c3d-0000-4000-8000-0000000000ff/stop", "", nil)
	first := r.must(200, "POST", "/v1/managed-runs/"+runID+"/stop", "", nil)
	if first["stop_requested"] != true {
		t.Fatalf("%v", first)
	}
	r.must(200, "POST", "/v1/managed-runs/"+runID+"/stop", "", nil) // asking twice changes nothing
	stopped := r.wait(id, "stopped")
	if obj(stopped["progress"])["cleanup_complete"] != true {
		t.Fatalf("%v", stopped)
	}
	if r.sim.phase(id) != compute.PhaseFailed {
		t.Fatalf("the worker is still %v", r.sim.phase(id))
	}
	if r.count("SELECT count(*) FROM run_checkpoints") != 0 {
		t.Fatal("a stopped run registered a checkpoint")
	}
	// The cloud run's hold stays until a measured charge settles it.
	if r.count("SELECT count(*) FROM managed_compute_holds WHERE run_id=$1 AND held_micro > 0", id) != 1 {
		t.Fatal("the hold was released without billing evidence")
	}
	if n := r.sim.creates(id); n != 1 {
		t.Fatalf("%d creates", n)
	}
	events := r.must(200, "GET", "/v1/managed-runs/"+runID+"/events", "", nil)["list"].([]any)
	var seen bool
	for _, e := range events {
		seen = seen || obj(e)["action"] == "stop_requested"
	}
	if !seen || r.must(200, "POST", "/v1/managed-runs/"+runID+"/stop", "", nil)["phase"] != "stopped" {
		t.Fatalf("%v", events)
	}
}

func TestManagedRunSurvivesAControllerRestart(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, nil)
	_, headers := r.review(digest, body)
	release := r.sim.hold()
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	id := hex32(runID)
	r.wait(id, "training")

	// The controller goes away mid-run. The worker keeps going; nothing is lost.
	r.svc.Close()
	if r.count("SELECT count(*) FROM run_orders WHERE phase='training'") != 1 {
		t.Fatal("the run moved while no controller was running")
	}
	r.restart()
	// An exact retry during recovery is still one run.
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	r.wait(id, "training")
	close(release)
	done := r.wait(id, "artifact_ready")
	if obj(obj(done["progress"])["artifact"])["state"] != "requires_evaluation" {
		t.Fatalf("%v", done)
	}
	if n := r.sim.creates(id); n != 1 {
		t.Fatalf("the provider saw %d creates across the restart", n)
	}
	if r.count("SELECT count(*) FROM run_orders") != 1 || r.count("SELECT count(*) FROM managed_compute_holds") != 1 || r.count("SELECT count(*) FROM run_checkpoints") != 1 {
		t.Fatal("a restart duplicated the run, its hold or its checkpoint")
	}
}

func TestManagedRestartAfterTheProviderAcceptedTheJob(t *testing.T) {
	r := newManagedRig(t, false)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, nil)
	// The process dies right after the provider accepted the job and before the
	// run could record it. Its failed drive job is not due for an hour.
	crashed := make(chan struct{})
	var once sync.Once
	svc := newService(t, r.a, r.sim)
	svc.JobBackoff = func(int) time.Duration { return time.Hour }
	svc.Fault = func(point string) error {
		if point != "after_submit" {
			return nil
		}
		first := false
		once.Do(func() { first = true; close(crashed) })
		if first {
			return errors.New("simulated crash")
		}
		return nil
	}
	r.svc, r.a.managed = svc, svc
	svc.Start(t.Context())
	t.Cleanup(svc.Close)
	_, headers := r.review(digest, body)
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	select {
	case <-crashed:
	case <-time.After(20 * time.Second):
		t.Fatal("the run never reached the provider")
	}
	id := hex32(runID)
	svc.Close()
	if r.sim.creates(id) != 1 {
		t.Fatalf("%d creates before the restart", r.sim.creates(id))
	}
	if r.count("SELECT count(*) FROM run_orders WHERE phase='staging'") != 1 {
		t.Fatal("the run should still be waiting to record the submission")
	}

	// A new controller recovers the run from the database and the journal. Make
	// the failed job due, as the hour passing would.
	r.restart()
	err := r.a.db.Write(t.Context(), "home", func(q database.Queries) error {
		_, err := q.Exec(t.Context(), "UPDATE jobs SET run_after = clock_timestamp() WHERE kind='runs.drive' AND state='queued'")
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	r.wait(id, "artifact_ready")
	if r.sim.creates(id) != 1 {
		t.Fatalf("the restarted controller created again: %d", r.sim.creates(id))
	}
	if r.count("SELECT count(*) FROM run_checkpoints") != 1 || r.count("SELECT count(*) FROM managed_compute_holds") != 1 || r.count("SELECT count(*) FROM run_orders") != 1 {
		t.Fatal("duplicate run, checkpoint or hold")
	}
}

func TestManagedRoutesStayWithTheirOwners(t *testing.T) {
	r := newManagedRig(t, true)
	// Routes this controller does not own are not claimed by it.
	for _, path := range []string{"/v1/managed-runs/budget-sessions", "/v1/managed-runs/drafts/" + runID, "/v1/managed-runs/" + runID + "/serve", "/v1/managed-runs/nope"} {
		if r.a.managedLifecycle(httptest.NewRecorder(), httptest.NewRequest("GET", path, nil), r.ws, principal{method: "operator_token", role: "admin"}) {
			t.Errorf("%s was taken", path)
		}
	}
}

// A retry that changes anything the run was approved with is refused, the step
// limit included, whether it arrives first or races the original.
func TestManagedRetryWithAnotherStepLimitIsRefused(t *testing.T) {
	r := newManagedRig(t, true)
	digest := r.saveProfile("cluster", nil)
	body := r.body(runID, nil)
	_, headers := r.review(digest, body)
	r.must(202, "POST", "/v1/managed-runs", body, headers)
	longer := r.body(runID, func(m object) { m["recipe"] = object{"method": "sft", "max_steps": 6} })
	if got := r.must(409, "POST", "/v1/managed-runs", longer, headers); got["detail"] == nil {
		t.Fatalf("%v", got)
	}
	// With no approval at all a changed retry still cannot read the old run.
	r.must(409, "POST", "/v1/managed-runs", longer, pin(digest))
	if run := r.must(202, "POST", "/v1/managed-runs", body, headers); run["id"] != hex32(runID) {
		t.Fatalf("%v", run)
	}
	if n := r.count("SELECT count(*) FROM run_orders"); n != 1 {
		t.Fatalf("%d runs", n)
	}
	r.wait(hex32(runID), "artifact_ready")
}
