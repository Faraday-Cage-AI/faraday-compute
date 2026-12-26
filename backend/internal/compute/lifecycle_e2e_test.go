package compute_test

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/runs"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/staging"
)

// These tests run a managed training from admission to a published checkpoint
// over isolated data and a simulated provider account. Nothing is mocked inside
// the operator: the durable job runner, the run orchestrator, the compute
// manager and its journal, the SageMaker provider with its independent
// shutdown schedule, the stager and the archiver are the real ones. Only the
// AWS API, the object store directory and the worker that writes the adapter
// are simulated.

const e2eAccount = "acct-1"

func hexOf(b []byte) string { return runs.Digest(b) }

func ok(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func put(t *testing.T, path string, data []byte) {
	t.Helper()
	ok(t, os.MkdirAll(filepath.Dir(path), 0o700))
	ok(t, os.WriteFile(path, data, 0o600))
}

func adapterFiles() map[string][]byte {
	return map[string][]byte{
		"adapter_config.json":       []byte(`{"r":8,"peft_type":"LORA"}`),
		"adapter_model.safetensors": []byte(strings.Repeat("\x03\x01\x04\x01\x05\x09\x02\x06", 2048)),
	}
}

func modelFiles() map[string][]byte {
	return map[string][]byte{
		"config.json":                  []byte(`{"model_type":"tiny"}`),
		"tokenizer_config.json":        []byte(`{}`),
		"tokenizer.json":               []byte(`{"version":"1.0"}`),
		"model-00001.safetensors":      []byte(strings.Repeat("\x07", 4096)),
		"model.safetensors.index.json": []byte(`{"weight_map":{}}`),
	}
}

// gate fails the provider calls a test asks it to, around the simulated account.
type gate struct {
	compute.SageMakerAPI
	mu         sync.Mutex
	failDelete map[string]bool // kind -> every delete of it fails
	deletes    []string
}

func (g *gate) Delete(ctx context.Context, kind, name string) error {
	g.mu.Lock()
	fail := g.failDelete[kind]
	g.mu.Unlock()
	if fail {
		return errors.New("the provider did not answer")
	}
	g.mu.Lock()
	g.deletes = append(g.deletes, kind)
	g.mu.Unlock()
	return g.SageMakerAPI.Delete(ctx, kind, name)
}

func (g *gate) setDelete(kind string, fail bool) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.failDelete[kind] = fail
}

// chaos is the checkpoint store with failures a network has.
type chaos struct {
	staging.ObjectStore
	mu      sync.Mutex
	failing func(key string, n int) error // n counts every Put
	puts    int
	failed  int
}

func (c *chaos) Put(ctx context.Context, key string, body io.Reader, size int64, sha string) error {
	c.mu.Lock()
	c.puts++
	n, f := c.puts, c.failing
	c.mu.Unlock()
	if f != nil {
		if err := f(key, n); err != nil {
			c.mu.Lock()
			c.failed++
			c.mu.Unlock()
			return err
		}
	}
	return c.ObjectStore.Put(ctx, key, body, size, sha)
}

func (c *chaos) failures() int {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.failed
}

type e2e struct {
	t       *testing.T
	db      *database.DB
	sm      *compute.FakeSageMaker
	api     *gate
	m       *compute.Manager
	o       *runs.Orchestrator
	jobs    *jobs.Store
	store   *staging.DirStore
	chaos   *chaos
	out     string
	dataset string
	model   string

	mu       sync.Mutex
	approved bool
	creates  []string // provider create calls, in order, "Kind@staged|unstaged"
}

func newE2E(t *testing.T) *e2e {
	t.Helper()
	e := &e2e{t: t, db: compute.NewTestDB(t), sm: compute.NewFakeSageMaker(), approved: true, out: t.TempDir()}
	e.api = &gate{SageMakerAPI: e.sm, failDelete: map[string]bool{}}
	root := t.TempDir()
	sources, models := filepath.Join(root, "sources"), filepath.Join(root, "models")
	e.store = &staging.DirStore{Root: filepath.Join(root, "store"), Owner: e2eAccount, AtRestEncrypted: true, Bucket: "artifacts"}
	ok(t, os.MkdirAll(e.store.Root, 0o700))
	e.chaos = &chaos{ObjectStore: e.store}

	// An approved dataset, the way the source store writes it.
	inventory := map[string]any{}
	for n, b := range map[string][]byte{
		"train.sft.jsonl": []byte(`{"input":"2+2","target":"4"}` + "\n"),
		"dev.eval.jsonl":  []byte(`{"id":"a","input":"1+1","expected":"2"}` + "\n"),
	} {
		inventory[n] = hexOf(b)
	}
	payload := map[string]any{"schema_version": 1, "kind": "datasets", "files": inventory, "counts": map[string]any{"train": 1}}
	body, _ := json.Marshal(payload)
	canon, err := runs.Canonical(body)
	ok(t, err)
	e.dataset = runs.Digest(canon)
	manifest := map[string]any{"id": e.dataset}
	for k, v := range payload {
		manifest[k] = v
	}
	raw, _ := json.Marshal(manifest)
	dir := filepath.Join(sources, "datasets", e.dataset)
	put(t, filepath.Join(dir, "manifest.json"), append(raw, '\n'))
	put(t, filepath.Join(dir, "train.sft.jsonl"), []byte(`{"input":"2+2","target":"4"}`+"\n"))
	put(t, filepath.Join(dir, "dev.eval.jsonl"), []byte(`{"id":"a","input":"1+1","expected":"2"}`+"\n"))

	// An approved base model snapshot named by its digest.
	table := map[string]any{}
	for n, b := range modelFiles() {
		table[n] = map[string]any{"sha256": hexOf(b), "bytes": len(b)}
	}
	mb, _ := json.Marshal(map[string]any{"schema_version": 1, "format": "transformers-safetensors", "files": table})
	e.model = runs.Digest(mb)
	for n, b := range modelFiles() {
		put(t, filepath.Join(models, e.model, n), b)
	}

	source := &staging.DirSource{Sources: sources, Models: models, Check: func(context.Context, staging.Kind, string) error {
		e.mu.Lock()
		defer e.mu.Unlock()
		if !e.approved {
			return staging.ErrNotApproved
		}
		return nil
	}}
	discard := slog.New(slog.NewTextHandler(io.Discard, nil))
	e.m = &compute.Manager{
		Journal: compute.NewJournal(e.db, "home"),
		Providers: map[compute.Target]compute.Provider{
			compute.SageMaker: &compute.SageMakerProvider{
				API: e.api,
				Config: compute.SageMakerConfig{
					AccountID: "123456789012", Region: "us-east-1", Bucket: "artifacts",
					WorkloadRoleARN: "arn:aws:iam::123456789012:role/faraday-worker",
					InstanceTypes:   []string{"ml.g6.xlarge"}, WritesEnabled: true,
					CleanupRoleARN: "arn:aws:iam::123456789012:role/faraday-cleanup", CleanupSeconds: 3600,
				},
			},
		},
		CleanupGrace: time.Second, GuardInterval: time.Millisecond,
		Backoff: func(int) time.Duration { return 10 * time.Millisecond }, Log: discard,
	}
	e.jobs = jobs.NewStore(e.db, "home")
	e.o = &runs.Orchestrator{
		DB: e.db, Schema: "home", Compute: e.m, Verifier: runs.FolderVerifier{Root: e.out},
		Stager:   &staging.Stager{Source: source, Store: e.chaos, Owner: e2eAccount, Log: discard},
		Archiver: &staging.Archiver{Store: e.chaos, Owner: e2eAccount, Root: e.out, TempDir: t.TempDir()},
		Poll:     5 * time.Millisecond,
	}
	e.sm.BeforeCreate = func(kind, name string) {
		staged := e.isStaged()
		e.mu.Lock()
		defer e.mu.Unlock()
		e.creates = append(e.creates, kind+"@"+map[bool]string{true: "staged", false: "unstaged"}[staged])
	}
	return e
}

// isStaged reports whether every run's inputs carried a completion marker.
func (e *e2e) isStaged() bool {
	ids := e.runIDs()
	if len(ids) == 0 {
		return false
	}
	for _, id := range ids {
		for _, k := range []staging.Kind{staging.Dataset, staging.BaseModel} {
			if _, err := e.store.Head(context.Background(), staging.InputPrefix(id, k)+".manifest.json"); err != nil {
				return false
			}
		}
	}
	return true
}

func (e *e2e) runIDs() (ids []string) {
	err := e.db.Read(context.Background(), "home", func(q database.Queries) error {
		rows, err := q.Query(context.Background(), `SELECT id FROM run_orders ORDER BY created_at`)
		if err != nil {
			return err
		}
		defer rows.Close()
		for rows.Next() {
			var id string
			if err := rows.Scan(&id); err != nil {
				return err
			}
			ids = append(ids, id)
		}
		return rows.Err()
	})
	if err != nil {
		e.t.Error(err)
	}
	return ids
}

func (e *e2e) plan() runs.Plan {
	bind, _ := json.Marshal(map[string]any{"method": "sft", "dataset_sha256": e.dataset, "base_model_sha256": e.model, "max_steps": 10})
	spec := `{"ResourceConfig":{"InstanceType":"ml.g6.xlarge","InstanceCount":1},"StoppingCondition":{"MaxRuntimeInSeconds":200,"MaxPendingTimeInSeconds":60}}`
	return runs.Plan{
		ArchiveBytes: e.o.Archiver.MaxStoredBytes(),
		Project:      "alpha", Profile: "gpu", Target: compute.SageMaker, MaxTrainingUSD: "5.00", DeadlineSeconds: 300,
		Binding: bind, Resource: runs.Resource{Kind: compute.TrainingJob, Spec: json.RawMessage(spec)},
	}
}

func (e *e2e) admit(key string) runs.Order {
	e.t.Helper()
	o, _, err := e.o.Admit(e.t.Context(), runs.Request{Key: key, Plan: e.plan()})
	ok(e.t, err)
	return o
}

// run starts a job runner that stops when the test ends or stop is called.
func (e *e2e) run(worker string) (stop func()) {
	e.t.Helper()
	r := &jobs.Runner{
		Store: e.jobs, Worker: worker, Handlers: e.o.Handlers(),
		Lease: 2 * time.Second, Poll: 5 * time.Millisecond,
		Backoff:      func(int) time.Duration { return 10 * time.Millisecond },
		DrainTimeout: time.Second, StopTimeout: time.Second,
	}
	ctx, cancel := context.WithCancel(e.t.Context())
	done := make(chan struct{})
	go func() { defer close(done); _ = r.Run(ctx) }()
	var once sync.Once
	stop = func() { once.Do(func() { cancel(); <-done }) }
	e.t.Cleanup(stop)
	return stop
}

func (e *e2e) wait(id string, phases ...runs.Phase) runs.Order {
	e.t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	for {
		o, err := e.o.Get(e.t.Context(), id)
		ok(e.t, err)
		if slices.Contains(phases, o.Phase) {
			return o
		}
		if time.Now().After(deadline) {
			e.t.Fatalf("run %s is %s (result %s), wanted one of %v", id, o.Phase, o.Result, phases)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (e *e2e) until(what string, cond func() bool) {
	e.t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			e.t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func jobName(id string) string { return "fc-" + id + "-training" }

// finish is the worker ending: it writes the adapter and receipt the verifier
// reads, and the provider reports the job completed with billable time.
func (e *e2e) finish(o runs.Order) {
	e.t.Helper()
	folder := filepath.Join(e.out, o.ID, "output")
	files := map[string]any{}
	for n, b := range adapterFiles() {
		put(e.t, filepath.Join(folder, "adapter", n), b)
		files[n] = map[string]any{"sha256": hexOf(b), "bytes": len(b)}
	}
	adapter := map[string]any{"format": "peft-safetensors", "files": files}
	ab, _ := json.Marshal(adapter)
	ac, err := runs.Canonical(ab)
	ok(e.t, err)
	adapter["sha256"] = runs.Digest(ac)
	var bind map[string]any
	ok(e.t, json.Unmarshal(o.Plan.Binding, &bind))
	body := map[string]any{
		"schema_version": 1, "kind": "causal-lm", "state": "requires_evaluation", "binding": bind,
		"training": map[string]any{"steps": 10, "method": "sft", "dataset_sha256": e.dataset, "base_model_sha256": e.model},
		"model":    map[string]any{"name": "tiny"}, "adapter": adapter,
	}
	bb, _ := json.Marshal(body)
	bc, err := runs.Canonical(bb)
	ok(e.t, err)
	body["sha256"] = runs.Digest(bc)
	raw, _ := json.Marshal(body)
	put(e.t, filepath.Join(folder, "training-artifact.json"), raw)

	secs := int64(90)
	e.sm.Mutate(compute.TrainingJob, jobName(o.ID), func(r *compute.SMResource) {
		r.Status, r.InstanceType, r.InstanceCount, r.BillableSeconds = "Completed", "ml.g6.xlarge", 1, &secs
	})
}

type holdRow struct {
	Reserved, Held int64
	Charge         *int64
}

func (e *e2e) hold(id string) (h holdRow) {
	e.t.Helper()
	ok(e.t, e.db.Read(e.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(e.t.Context(), `SELECT reserved_micro, held_micro, charge_micro FROM managed_compute_holds WHERE run_id=$1 AND stage='training'`, id).
			Scan(&h.Reserved, &h.Held, &h.Charge)
	}))
	return h
}

func (e *e2e) count(query string, args ...any) (n int) {
	e.t.Helper()
	ok(e.t, e.db.Read(e.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(e.t.Context(), query, args...).Scan(&n)
	}))
	return n
}

func (e *e2e) resultText(id, path string) (s string) {
	e.t.Helper()
	ok(e.t, e.db.Read(e.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(e.t.Context(), `SELECT COALESCE(result #>> $2, '') FROM run_orders WHERE id=$1`, id, strings.Split(path, ",")).Scan(&s)
	}))
	return s
}

// created is how many times the provider accepted a create of this kind.
func (e *e2e) created(id, kind string) int { return e.sm.CreatedOf(kind, jobName(id)) }

func (e *e2e) attempts(id, kind string) int { return e.sm.AttemptsOf(kind, jobName(id)) }

func (e *e2e) order() []string {
	e.mu.Lock()
	defer e.mu.Unlock()
	return slices.Clone(e.creates)
}

func (e *e2e) scheduleState(id string) string {
	r, err := e.sm.Describe(e.t.Context(), compute.Schedule, jobName(id))
	ok(e.t, err)
	if r == nil || r.Schedule == nil {
		return ""
	}
	return r.Schedule.State
}

func TestManagedRunFromAdmissionToPublishedCheckpoint(t *testing.T) {
	e := newE2E(t)
	e.run("w1")
	o := e.admit("happy")
	o = e.wait(o.ID, runs.Training)

	// Inputs were staged and verified before anything was paid for, and the
	// independent stop was armed and verified before the paid job existed.
	if got, want := e.order(), []string{"Schedule@staged", "TrainingJob@staged"}; !slices.Equal(got, want) {
		t.Fatalf("provider creates = %v, want %v", got, want)
	}
	if st := e.scheduleState(o.ID); st != "ENABLED" {
		t.Fatalf("guard state while training = %q", st)
	}
	// The job trains on this run's staged inputs, and on nothing else.
	var sent struct {
		InputDataConfig []struct {
			ChannelName string
			DataSource  struct{ S3DataSource struct{ S3Uri string } }
		}
	}
	ok(t, json.Unmarshal(e.sm.RequestOf(compute.TrainingJob, jobName(o.ID)), &sent))
	if len(sent.InputDataConfig) != 2 {
		t.Fatalf("input channels = %+v", sent.InputDataConfig)
	}
	for _, ch := range sent.InputDataConfig {
		want := "s3://artifacts/" + staging.InputPrefix(o.ID, staging.Kind(ch.ChannelName)) + "/files/"
		if ch.DataSource.S3DataSource.S3Uri != want {
			t.Fatalf("channel %s reads %q, want %q", ch.ChannelName, ch.DataSource.S3DataSource.S3Uri, want)
		}
	}

	e.finish(o)
	o = e.wait(o.ID, runs.ArtifactReady)
	if e.created(o.ID, compute.TrainingJob) != 1 || e.created(o.ID, compute.Schedule) != 1 {
		t.Fatalf("creates: job %d, guard %d", e.created(o.ID, compute.TrainingJob), e.created(o.ID, compute.Schedule))
	}
	if e.sm.Has(compute.Schedule, jobName(o.ID)) {
		t.Fatal("the shutdown schedule was left behind after cleanup")
	}
	if i, j := slices.Index(e.sm.ActionList(), "delete:TrainingJob/"+jobName(o.ID)), slices.Index(e.sm.ActionList(), "delete:Schedule/"+jobName(o.ID)); j < 0 || (i >= 0 && j < i) {
		t.Fatalf("the guard was removed before the job: %v", e.sm.ActionList())
	}

	// A private, verified archive exists and is recorded with the checkpoint.
	key := e.resultText(o.ID, "artifact,archive,key")
	if key == "" {
		t.Fatalf("no archive recorded: %s", o.Result)
	}
	info, err := e.store.Head(t.Context(), key)
	ok(t, err)
	if e.resultText(o.ID, "artifact,archive,sha256") != info.SHA256 {
		t.Fatal("the recorded archive digest is not the stored object's digest")
	}
	if e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND project='alpha' AND bytes=$2 AND verified=1`, o.ID, info.Bytes) != 1 {
		t.Fatal("the verified archive must replace its reservation with the actual stored size")
	}
	if n := e.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, o.ID); n != 1 {
		t.Fatalf("checkpoints registered = %d", n)
	}

	// The hold stays until a measured charge settles it, once.
	if h := e.hold(o.ID); h.Held == 0 || h.Charge != nil {
		t.Fatalf("hold after publication = %+v, want it held pending billing evidence", h)
	}
	ok(t, e.o.Reconcile(t.Context(), o.ID, 1_500_000, "invoice-123", "tester"))
	if h := e.hold(o.ID); h.Held != 0 || h.Charge == nil || *h.Charge != 1_500_000 {
		t.Fatalf("hold after reconcile = %+v", h)
	}
	if err := e.o.Reconcile(t.Context(), o.ID, 1_500_000, "invoice-123", "tester"); !errors.Is(err, runs.ErrSettled) {
		t.Fatalf("second reconcile = %v, want ErrSettled", err)
	}
}

// Simulate the exact rows a pre-storage worker left behind, with no change
// to the order's sealed digest. Only the worker is replaced between steps.
func (e *e2e) legacyOrder(key string) runs.Order {
	e.t.Helper()
	plan := e.plan()
	plan.ArchiveBytes = 0
	archiver := e.o.Archiver
	e.o.Archiver = nil
	o, _, err := e.o.Admit(e.t.Context(), runs.Request{Key: key, Plan: plan})
	ok(e.t, err)
	e.o.Archiver = archiver
	ok(e.t, e.db.Write(e.t.Context(), "home", func(q database.Queries) error {
		if _, err := q.Exec(e.t.Context(), `UPDATE managed_events SET detail=(detail::jsonb - 'archive_bytes')::text
			WHERE run_id=$1 AND action='submitted'`, o.ID); err != nil {
			return err
		}
		_, err := q.Exec(e.t.Context(), `DELETE FROM managed_archive_holds WHERE run_id=$1`, o.ID)
		return err
	}))
	return o
}

func TestOldAdmissionSurvivesStorageUpgrade(t *testing.T) {
	e := newE2E(t)
	o := e.legacyOrder("upgrade")
	e.run("upgrade")
	e.wait(o.ID, runs.Training)
	if e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=$2 AND verified=0`, o.ID, e.o.Archiver.MaxStoredBytes()) != 1 {
		t.Fatal("expected a storage allowance before dispatch of the older order")
	}
	e.finish(o)
	done := e.wait(o.ID, runs.ArtifactReady)
	if done.Digest != o.Digest || e.created(o.ID, compute.TrainingJob) != 1 || e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND verified=1`, o.ID) != 1 {
		t.Fatal("upgrading must preserve approval and publish one verified archive")
	}
}

func TestOldUploadRecoversFromReceiptWithoutAnotherWrite(t *testing.T) {
	e := newE2E(t)
	o := e.legacyOrder("already-uploaded")
	stop := e.run("first")
	o = e.wait(o.ID, runs.Training)
	stop()
	e.finish(o)
	art, err := e.o.Verifier.Verify(t.Context(), o)
	ok(t, err)
	arch, err := e.o.Archiver.(*staging.Archiver).Archive(t.Context(), o, art)
	ok(t, err)
	// Recreate the earlier worker's crash between upload and registration.
	ok(t, e.db.Write(t.Context(), "home", func(q database.Queries) error {
		if _, err := q.Exec(t.Context(), `DELETE FROM managed_events WHERE run_id=$1 AND action='archive_reserved'`, o.ID); err != nil {
			return err
		}
		_, err := q.Exec(t.Context(), `DELETE FROM managed_archive_holds WHERE run_id=$1`, o.ID)
		return err
	}))
	e.chaos.failing = func(string, int) error { return staging.ErrPosture }
	e.run("replacement")
	e.wait(o.ID, runs.ArtifactReady)
	if e.created(o.ID, compute.TrainingJob) != 1 || e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=$2 AND verified=1`, o.ID, arch.Bytes) != 1 ||
		e.count(`SELECT count(*) FROM managed_events WHERE run_id=$1 AND action='archive_started'`, o.ID) != 0 {
		t.Fatal("an existing object must be recovered by verification alone")
	}
}

func TestOversizedArchiveReleasesUnusedStorage(t *testing.T) {
	e := newE2E(t)
	e.o.Archiver.(*staging.Archiver).MaxBytes = 32
	o := e.admit("oversize")
	e.run("writer")
	e.wait(o.ID, runs.Training)
	e.finish(o)
	e.wait(o.ID, runs.Failed)
	if e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=0 AND verified=0`, o.ID) != 1 ||
		e.count(`SELECT count(*) FROM managed_events WHERE run_id=$1 AND action='archive_started'`, o.ID) != 0 {
		t.Fatal("rejecting an oversized checkpoint before Put must release unused storage")
	}
}

func TestExplicitlyUnarchivedRunCannotAdoptAnArchiver(t *testing.T) {
	e := newE2E(t)
	plan := e.plan()
	plan.ArchiveBytes = 0
	archiver := e.o.Archiver
	e.o.Archiver = nil
	o, _, err := e.o.Admit(t.Context(), runs.Request{Key: "no-storage", Plan: plan})
	ok(t, err)
	e.o.Archiver = archiver
	e.run("replacement")
	e.wait(o.ID, runs.Failed)
	if len(e.order()) > 0 || e.count(`SELECT count(*) FROM managed_events WHERE run_id=$1 AND action='archive_reserved'`, o.ID) != 0 {
		t.Fatal("a new zero-byte approval must never be treated as a legacy run")
	}
}

func TestChangedArchiveConfigurationStopsBeforeCompute(t *testing.T) {
	e := newE2E(t)
	o := e.admit("storage-changed")
	e.o.Archiver = nil
	e.run("w1")
	e.wait(o.ID, runs.Failed)
	if len(e.order()) != 0 || e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=0 AND verified=0`, o.ID) != 1 {
		t.Fatal("changed storage must stop before dispatch and release unused space")
	}
}

func TestCrashAfterUploadReusesTheReservation(t *testing.T) {
	e := newE2E(t)
	var once sync.Once
	e.o.Fault = func(point string) error {
		var err error
		if point == "after_archive" {
			once.Do(func() { err = errors.New("worker stopped before committing the checkpoint") })
		}
		return err
	}
	e.run("w1")
	o := e.admit("archive-restart")
	o = e.wait(o.ID, runs.Training)
	e.finish(o)
	e.wait(o.ID, runs.ArtifactReady)
	if e.count(`SELECT count(*) FROM managed_events WHERE run_id=$1 AND action='archive_started'`, o.ID) != 1 ||
		e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND verified=1 AND bytes>0 AND bytes<$2`, o.ID, o.Plan.ArchiveBytes) != 1 ||
		e.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, o.ID) != 1 ||
		e.created(o.ID, compute.TrainingJob) != 1 {
		t.Fatal("worker retry must reuse the existing upload, storage reservation and training job")
	}
}

func TestLostRepliesAndACrashNeverCreateTwice(t *testing.T) {
	e := newE2E(t)
	// Both creates reach the provider but their answers are lost.
	e.sm.Apply = true
	e.sm.CreateErrFor[compute.Schedule] = errors.New("connection reset by peer")
	e.sm.CreateErrFor[compute.TrainingJob] = errors.New("connection reset by peer")
	// The worker also dies right after the provider call, once.
	var once sync.Once
	e.o.Fault = func(point string) error {
		if point != "after_submit" {
			return nil
		}
		var err error
		once.Do(func() { err = errors.New("worker killed") })
		return err
	}
	e.run("w1")
	o := e.admit("lost")
	o = e.wait(o.ID, runs.Training)
	e.finish(o)
	e.wait(o.ID, runs.ArtifactReady)
	for _, kind := range []string{compute.Schedule, compute.TrainingJob} {
		if n, a := e.created(o.ID, kind), e.attempts(o.ID, kind); n != 1 || a != 1 {
			t.Fatalf("%s: created %d, attempted %d, want one of each", kind, n, a)
		}
	}
}

func TestAWorkerRestartedMidRunContinuesWithoutNewResources(t *testing.T) {
	e := newE2E(t)
	stop := e.run("w1")
	o := e.admit("restart")
	o = e.wait(o.ID, runs.Training)
	stop() // the operator process dies while the job trains

	// A second operator process: its own manager and orchestrator over the
	// same database and the same provider account.
	second := *e.o
	second.Compute = &compute.Manager{
		Journal: compute.NewJournal(e.db, "home"), Providers: e.m.Providers,
		CleanupGrace: time.Second, GuardInterval: time.Millisecond,
		Backoff: func(int) time.Duration { return 10 * time.Millisecond },
	}
	e.o = &second
	e.run("w2")
	e.finish(o)
	e.wait(o.ID, runs.ArtifactReady)
	if e.created(o.ID, compute.TrainingJob) != 1 || e.created(o.ID, compute.Schedule) != 1 || len(e.order()) != 2 {
		t.Fatalf("creates after restart = %v", e.order())
	}
}

func TestStagingInterruptedHalfwayCreatesNothingPaid(t *testing.T) {
	e := newE2E(t)
	// The store dies for a while partway through the inputs.
	e.chaos.failing = func(key string, n int) error {
		if n >= 3 && n <= 6 {
			return errors.New("connection reset by peer")
		}
		return nil
	}
	e.run("w1")
	o := e.admit("staging")
	o = e.wait(o.ID, runs.Training)
	if e.chaos.failures() == 0 {
		t.Fatal("the interruption never happened")
	}
	for _, c := range e.order() {
		if !strings.HasSuffix(c, "@staged") {
			t.Fatalf("a provider create happened before the inputs were staged: %v", e.order())
		}
	}
	e.finish(o)
	e.wait(o.ID, runs.ArtifactReady)
}

func TestWithdrawnApprovalNeverReachesTheProviderAndReleasesTheHold(t *testing.T) {
	e := newE2E(t)
	e.mu.Lock()
	e.approved = false
	e.mu.Unlock()
	e.run("w1")
	o := e.admit("withdrawn")
	o = e.wait(o.ID, runs.Failed)
	if e.sm.Calls() != 0 {
		t.Fatalf("the provider was reached %d times for unapproved inputs", e.sm.Calls())
	}
	if h := e.hold(o.ID); h.Held != 0 || h.Charge == nil || *h.Charge != 0 {
		t.Fatalf("hold = %+v, want released at no charge", h)
	}
}

func TestShutdownProtectionLostWhileTrainingStopsTheRunAndKeepsTheHold(t *testing.T) {
	e := newE2E(t)
	e.run("w1")
	o := e.admit("guardlost")
	o = e.wait(o.ID, runs.Training)
	// Someone disables the independent stop while the job runs.
	e.sm.Mutate(compute.Schedule, jobName(o.ID), func(r *compute.SMResource) { r.Schedule.State = "DISABLED" })
	o = e.wait(o.ID, runs.Failed)
	if !strings.Contains(o.StopReason, "shutdown protection") {
		t.Fatalf("stop reason = %q", o.StopReason)
	}
	if !slices.Contains(e.sm.ActionList(), "stop:"+jobName(o.ID)) {
		t.Fatalf("the training job was never stopped: %v", e.sm.ActionList())
	}
	if e.sm.Has(compute.Schedule, jobName(o.ID)) {
		t.Fatal("the schedule was left behind after cleanup")
	}
	if e.created(o.ID, compute.TrainingJob) != 1 {
		t.Fatal("a second job was created")
	}
	if h := e.hold(o.ID); h.Held == 0 || h.Charge != nil {
		t.Fatalf("hold = %+v, want it kept for billing evidence", h)
	}
	if n := e.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, o.ID); n != 0 {
		t.Fatal("a checkpoint was registered for a run whose protection was lost")
	}
}

func TestArchiveThatCannotBePublishedRegistersNoCheckpoint(t *testing.T) {
	e := newE2E(t)
	e.chaos.failing = func(key string, n int) error {
		if strings.Contains(key, "/checkpoint/") {
			return staging.ErrPosture
		}
		return nil
	}
	e.run("w1")
	o := e.admit("archive")
	o = e.wait(o.ID, runs.Training)
	e.finish(o)
	o = e.wait(o.ID, runs.Failed)
	if e.count(`SELECT count(*) FROM managed_archive_holds WHERE run_id=$1 AND bytes=$2 AND verified=0`, o.ID, o.Plan.ArchiveBytes) != 1 {
		t.Fatal("uncertain publication must keep the pending archive allowance")
	}
	if n := e.count(`SELECT count(*) FROM run_checkpoints WHERE run_id=$1`, o.ID); n != 0 {
		t.Fatalf("checkpoints = %d", n)
	}
	if h := e.hold(o.ID); h.Held == 0 || h.Charge != nil {
		t.Fatalf("hold = %+v, want it kept: compute ran", h)
	}
	if e.sm.Has(compute.Schedule, jobName(o.ID)) {
		t.Fatal("the schedule was left behind")
	}
}

func TestCleanupMustBeConfirmedBeforeAChargeIsRecorded(t *testing.T) {
	e := newE2E(t)
	e.api.setDelete(compute.Schedule, true) // the provider cannot confirm the guard gone
	e.run("w1")
	o := e.admit("cleanup")
	o = e.wait(o.ID, runs.Training)
	_, err := e.o.Cancel(t.Context(), o.ID, "Stopped on request", "tester")
	ok(t, err)
	e.until("the job to be stopped", func() bool {
		return slices.Contains(e.sm.ActionList(), "stop:"+jobName(o.ID))
	})
	time.Sleep(200 * time.Millisecond)
	cur, err := e.o.Get(t.Context(), o.ID)
	ok(t, err)
	if cur.Phase != runs.Stopping {
		t.Fatalf("phase = %s, want stopping while the guard cannot be confirmed gone", cur.Phase)
	}
	if err := e.o.Reconcile(t.Context(), o.ID, 1, "invoice", "tester"); !errors.Is(err, runs.ErrNotSettleable) {
		t.Fatalf("reconcile before cleanup = %v, want ErrNotSettleable", err)
	}

	e.api.setDelete(compute.Schedule, false)
	e.wait(o.ID, runs.Stopped)
	if e.sm.Has(compute.Schedule, jobName(o.ID)) {
		t.Fatal("the schedule was left behind")
	}
	ok(t, e.o.Reconcile(t.Context(), o.ID, 250_000, "invoice-9", "tester"))
	if h := e.hold(o.ID); h.Held != 0 || h.Charge == nil || *h.Charge != 250_000 {
		t.Fatalf("hold = %+v", h)
	}
}

func TestUncertainDispatchKeepsTheHoldUntilTheProviderConfirms(t *testing.T) {
	e := newE2E(t)
	// The job is created but its answer is lost, and the provider will not show
	// it for a while.
	e.sm.Apply = true
	e.sm.CreateErrFor[compute.TrainingJob] = errors.New("connection reset by peer")
	o := e.admit("uncertain")
	e.sm.Hide[jobName(o.ID)] = 12
	e.run("w1")
	e.until("the job to be created", func() bool { return e.created(o.ID, compute.TrainingJob) == 1 })
	_, err := e.o.Cancel(t.Context(), o.ID, "Stopped on request", "tester")
	ok(t, err)
	o = e.wait(o.ID, runs.Stopped, runs.Failed, runs.Attention)
	if o.Phase == runs.Attention {
		t.Fatalf("run needs attention: %s", o.Result)
	}
	if e.created(o.ID, compute.TrainingJob) != 1 || e.attempts(o.ID, compute.TrainingJob) != 1 {
		t.Fatal("the job was created again")
	}
	if h := e.hold(o.ID); h.Held == 0 || h.Charge != nil {
		t.Fatalf("hold = %+v, want it kept: the job may have run", h)
	}
	if !slices.Contains(e.sm.ActionList(), "stop:"+jobName(o.ID)) {
		t.Fatalf("the possibly running job was never stopped: %v", e.sm.ActionList())
	}
	if e.sm.Has(compute.Schedule, jobName(o.ID)) {
		t.Fatal("the schedule was left behind")
	}
}

// A job that reads staged inputs is never created unless the operator staged
// them, in the bucket the job reads from. Nothing paid is reached, and the hold
// is released.
func TestTrainingJobIsNeverCreatedWithoutInputsStagedWhereItReads(t *testing.T) {
	for name, set := range map[string]func(e *e2e){
		"no stager": func(e *e2e) { e.o.Stager = nil },
		"another bucket": func(e *e2e) {
			other := &staging.DirStore{Root: t.TempDir(), Owner: e2eAccount, AtRestEncrypted: true, Bucket: "elsewhere"}
			e.o.Stager = &staging.Stager{Source: e.o.Stager.(*staging.Stager).Source, Store: other, Owner: e2eAccount}
		},
		"a store that does not say where it is": func(e *e2e) {
			other := &staging.DirStore{Root: t.TempDir(), Owner: e2eAccount, AtRestEncrypted: true}
			e.o.Stager = &staging.Stager{Source: e.o.Stager.(*staging.Stager).Source, Store: other, Owner: e2eAccount}
		},
	} {
		t.Run(name, func(t *testing.T) {
			e := newE2E(t)
			set(e)
			e.run("w1")
			o := e.admit("unstaged")
			o = e.wait(o.ID, runs.Failed)
			if e.sm.Calls() != 0 {
				t.Fatalf("the provider was reached %d times", e.sm.Calls())
			}
			if h := e.hold(o.ID); h.Held != 0 || h.Charge == nil || *h.Charge != 0 {
				t.Fatalf("hold = %+v, want released at no charge", h)
			}
		})
	}
}
