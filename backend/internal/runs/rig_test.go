package runs

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	neturl "net/url"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/budget"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/compute"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/jackc/pgx/v5"
)

// These tests need PostgreSQL (FARADAY_TEST_DATABASE_URL) and python3 with
// psycopg, because the schema comes from the Python migrations. The first test
// migrates a template database and every test copies it.

var (
	templateOnce sync.Once
	templateName string
	templateErr  error
	dbCounter    atomic.Int64
)

func TestMain(m *testing.M) {
	code := m.Run()
	if err := dropTemplate(); err != nil {
		fmt.Fprintln(os.Stderr, "drop template database:", err)
		code = 1
	}
	os.Exit(code)
}

func dropTemplate() error {
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" || templateName == "" {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	c, err := pgx.Connect(ctx, base)
	if err != nil {
		return err
	}
	defer c.Close(ctx)
	_, err = c.Exec(ctx, "DROP DATABASE IF EXISTS "+pgx.Identifier{templateName}.Sanitize()+" WITH (FORCE)")
	return err
}

func withDatabase(t *testing.T, base, name string) string {
	t.Helper()
	u, err := neturl.Parse(base)
	if err != nil {
		t.Fatal(err)
	}
	u.Path = "/" + name
	q := u.Query()
	q.Del("dbname")
	u.RawQuery = q.Encode()
	return u.String()
}

func newDB(t *testing.T) *database.DB {
	t.Helper()
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for integration tests")
	}
	ctx, cancel := context.WithTimeout(t.Context(), time.Minute)
	defer cancel()
	admin, err := pgx.Connect(ctx, base)
	if err != nil {
		t.Fatal(err)
	}
	defer admin.Close(context.Background())
	templateOnce.Do(func() {
		templateName = fmt.Sprintf("faraday_runs_tmpl_%d", time.Now().UnixNano())
		if _, templateErr = admin.Exec(ctx, "CREATE DATABASE "+pgx.Identifier{templateName}.Sanitize()); templateErr != nil {
			return
		}
		cmd := exec.CommandContext(ctx, "python3", "../database/fixture.py", "upgrade")
		cmd.Env = append(os.Environ(), "FIXTURE_DATABASE_URL="+withDatabase(t, base, templateName))
		if out, err := cmd.CombinedOutput(); err != nil {
			templateErr = fmt.Errorf("migrate: %w: %s", err, out)
		}
	})
	if templateErr != nil {
		t.Fatal(templateErr)
	}
	name := fmt.Sprintf("faraday_runs_%d_%d", time.Now().UnixNano(), dbCounter.Add(1))
	quoted := pgx.Identifier{name}.Sanitize()
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+quoted+" TEMPLATE "+pgx.Identifier{templateName}.Sanitize()); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		c, err := pgx.Connect(context.Background(), base)
		if err != nil {
			t.Error(err)
			return
		}
		defer c.Close(context.Background())
		if _, err := c.Exec(context.Background(), "DROP DATABASE "+quoted+" WITH (FORCE)"); err != nil {
			t.Error(err)
		}
	})
	db, err := database.Open(ctx, withDatabase(t, base, name), 16)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(db.Close)
	return db
}

// world is the outside of the operator: a CPU that trains and a provider that
// accepts work. It counts every create so tests can prove how many allocations
// a sequence of crashes and retries made. It is both the local worker
// supervisor and a cloud provider, over the same trainer.
type world struct {
	root string

	mu     sync.Mutex
	runs   map[string]*worker
	starts map[string]int
	// LoseReply makes the next Start launch the worker and then report an error,
	// as a dropped response does.
	loseReply bool
	// Tamper changes the adapter after the receipt was written.
	tamper bool
	// Gate holds training until it is closed (or the worker is stopped).
	gate chan struct{}
	// Fail makes training end without a receipt.
	fail bool
	// Refuse makes a create fail for good, before any work was accepted.
	refuse bool
	// Usage is what the cloud provider reports for a finished job.
	usage *compute.Usage
}

type worker struct {
	phase compute.Phase
	stop  chan struct{}
	done  chan struct{}
	steps atomic.Int64
	total int64
}

func newWorld(t *testing.T) *world {
	return &world{root: t.TempDir(), runs: map[string]*worker{}, starts: map[string]int{}}
}

func (w *world) startCount(id string) int {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.starts[id]
}

type trainSpec struct {
	Steps   int64           `json:"steps"`
	Binding json.RawMessage `json:"binding"`
}

// launch starts the CPU worker for a contract. It is one create.
func (w *world) launch(c compute.Contract) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.refuse {
		return fmt.Errorf("%w: refused", compute.ErrInvalid)
	}
	w.starts[c.RunID]++
	if _, ok := w.runs[c.RunID]; ok {
		return nil
	}
	var spec trainSpec
	if err := json.Unmarshal(c.Spec, &spec); err != nil {
		return fmt.Errorf("%w: %v", compute.ErrInvalid, err)
	}
	wk := &worker{phase: compute.PhaseRunning, stop: make(chan struct{}), done: make(chan struct{}), total: spec.Steps}
	w.runs[c.RunID] = wk
	go w.train(c.RunID, wk, spec, w.gate, w.fail, w.tamper)
	if w.loseReply {
		w.loseReply = false
		return errors.New("connection reset by peer")
	}
	return nil
}

// train is a real CPU job: gradient descent on a small least-squares problem,
// one step at a time, then the adapter files and the training receipt.
func (w *world) train(id string, wk *worker, spec trainSpec, gate chan struct{}, fail, tamper bool) {
	defer close(wk.done)
	finish := func(p compute.Phase) {
		w.mu.Lock()
		wk.phase = p
		w.mu.Unlock()
	}
	xs, ys := make([]float64, 64), make([]float64, 64)
	for i := range xs {
		xs[i] = float64(i) / 64
		ys[i] = 3*xs[i] + 1
	}
	a, b, loss := 0.0, 0.0, 0.0
	for step := int64(1); step <= spec.Steps; step++ {
		select {
		case <-wk.stop:
			finish(compute.PhaseFailed)
			return
		default:
		}
		if gate != nil {
			select {
			case <-gate:
			case <-wk.stop:
				finish(compute.PhaseFailed)
				return
			}
		}
		var ga, gb float64
		loss = 0
		for i := range xs {
			e := a*xs[i] + b - ys[i]
			ga += 2 * e * xs[i] / float64(len(xs))
			gb += 2 * e / float64(len(xs))
			loss += e * e / float64(len(xs))
		}
		a, b = a-0.5*ga, b-0.5*gb
		wk.steps.Store(step)
		time.Sleep(time.Millisecond)
	}
	if fail {
		finish(compute.PhaseFailed)
		return
	}
	if err := writeOutput(w.root, id, spec, a, b, loss, tamper); err != nil {
		finish(compute.PhaseFailed)
		return
	}
	finish(compute.PhaseSucceeded)
}

func writeOutput(root, id string, spec trainSpec, a, b, loss float64, tamper bool) error {
	out := filepath.Join(root, id, "output")
	adapter := filepath.Join(out, "adapter")
	if err := os.MkdirAll(adapter, 0o755); err != nil {
		return err
	}
	// A valid safetensors file: a length-prefixed JSON header, then the floats.
	data := make([]byte, 16)
	binary.LittleEndian.PutUint64(data[0:], math.Float64bits(a))
	binary.LittleEndian.PutUint64(data[8:], math.Float64bits(b))
	header := fmt.Sprintf(`{"lora_A":{"dtype":"F64","shape":[2],"data_offsets":[0,%d]}}`, len(data))
	weights := binary.LittleEndian.AppendUint64(nil, uint64(len(header)))
	weights = append(append(weights, header...), data...)
	if err := os.WriteFile(filepath.Join(adapter, adapterWeights), weights, 0o644); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(adapter, adapterConfig), []byte(`{"peft_type":"LORA","r":2}`), 0o644); err != nil {
		return err
	}
	snapshot, err := adapterSnapshot(adapter)
	if err != nil {
		return err
	}
	var bind map[string]any
	if err := json.Unmarshal(spec.Binding, &bind); err != nil {
		return err
	}
	body := map[string]any{
		"schema_version": 1, "kind": "causal-lm", "state": "requires_evaluation",
		"binding": bind,
		"training": map[string]any{
			"method": bind["method"], "dataset_sha256": bind["dataset_sha256"],
			"base_model_sha256": bind["base_model_sha256"], "steps": spec.Steps, "final_loss": loss,
		},
		"model":   map[string]any{"sha256": sha([]byte("base")), "bytes": 4},
		"adapter": snapshot,
	}
	encoded, err := canonical(body)
	if err != nil {
		return err
	}
	body["sha256"] = sha(encoded)
	receipt, err := canonical(body)
	if err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(out, receiptFile), receipt, 0o644); err != nil {
		return err
	}
	if tamper {
		return os.WriteFile(filepath.Join(adapter, adapterWeights), append(weights, 0), 0o644)
	}
	return nil
}

func (w *world) phase(id string) compute.Phase {
	w.mu.Lock()
	defer w.mu.Unlock()
	if wk, ok := w.runs[id]; ok {
		return wk.phase
	}
	return compute.PhaseAbsent
}

func (w *world) halt(id string) compute.Phase {
	w.mu.Lock()
	wk, ok := w.runs[id]
	w.mu.Unlock()
	if !ok {
		return compute.PhaseAbsent
	}
	select {
	case <-wk.stop:
	default:
		close(wk.stop)
	}
	<-wk.done
	return w.phase(id)
}

// Supervisor: the local worker.

func (w *world) Observe(_ context.Context, id string, _ compute.Role) (compute.WorkerPhase, error) {
	switch w.phase(id) {
	case compute.PhaseRunning, compute.PhasePending:
		return compute.WorkerRunning, nil
	case compute.PhaseSucceeded:
		return compute.WorkerSucceeded, nil
	case compute.PhaseFailed:
		return compute.WorkerFailed, nil
	}
	return compute.WorkerAbsent, nil
}

func (w *world) Start(_ context.Context, c compute.Contract) error { return w.launch(c) }

func (w *world) Stop(ctx context.Context, id string, role compute.Role) (compute.WorkerPhase, error) {
	w.halt(id)
	return w.Observe(ctx, id, role)
}

// cloud is the same world seen as a SageMaker-like provider.
type cloud struct{ *world }

func (cloud) Target() compute.Target                                { return compute.SageMaker }
func (cloud) Verify(context.Context) []compute.Check                { return nil }
func (c cloud) Create(_ context.Context, ct compute.Contract) error { return c.launch(ct) }

func (c cloud) Find(_ context.Context, ct compute.Contract) (*compute.Receipt, error) {
	if c.phase(ct.RunID) == compute.PhaseAbsent {
		return nil, nil
	}
	return &compute.Receipt{Kind: ct.Kind, Name: ct.Name, UID: "arn:" + ct.Name}, nil
}

func (c cloud) Observe(_ context.Context, ct compute.Contract, r compute.Receipt) (compute.State, error) {
	if r.UID != "arn:"+ct.Name {
		return compute.State{}, compute.ErrOwnership
	}
	st := compute.State{Phase: c.phase(ct.RunID)}
	if st.Phase == compute.PhaseSucceeded {
		st.Usage = c.usage
	}
	return st, nil
}

func (c cloud) Remove(_ context.Context, ct compute.Contract, r compute.Receipt) (bool, error) {
	c.halt(ct.RunID)
	return true, nil
}

// swappable is a provider whose implementation can be replaced while runs are
// being driven. The Manager's provider map is read on every poll, so tests must
// never write to it once a runner is up; they swap behind this instead.
type swappable struct {
	cur atomic.Pointer[compute.Provider]
}

func newSwappable(p compute.Provider) *swappable {
	s := &swappable{}
	s.set(p)
	return s
}

func (s *swappable) set(p compute.Provider) { s.cur.Store(&p) }
func (s *swappable) p() compute.Provider    { return *s.cur.Load() }

func (s *swappable) Target() compute.Target                     { return s.p().Target() }
func (s *swappable) Verify(ctx context.Context) []compute.Check { return s.p().Verify(ctx) }
func (s *swappable) Find(ctx context.Context, c compute.Contract) (*compute.Receipt, error) {
	return s.p().Find(ctx, c)
}
func (s *swappable) Create(ctx context.Context, c compute.Contract) error {
	return s.p().Create(ctx, c)
}
func (s *swappable) Observe(ctx context.Context, c compute.Contract, r compute.Receipt) (compute.State, error) {
	return s.p().Observe(ctx, c, r)
}
func (s *swappable) Remove(ctx context.Context, c compute.Contract, r compute.Receipt) (bool, error) {
	return s.p().Remove(ctx, c, r)
}

// Progress reads the worker's step counter.
func (w *world) Progress(_ context.Context, o Order) (*Progress, error) {
	w.mu.Lock()
	wk := w.runs[o.ID]
	w.mu.Unlock()
	if wk == nil {
		return nil, nil
	}
	return &Progress{Stage: "train", Completed: int(wk.steps.Load()), Total: int(wk.total)}, nil
}

// rig is an operator over a database and a world.
type rig struct {
	t      *testing.T
	db     *database.DB
	w      *world
	jobs   *jobs.Store
	o      *Orchestrator
	budget budget.Monthly
	cloud  *swappable // the SageMaker-like provider; swap it to change behaviour
}

func newRig(t *testing.T) *rig {
	t.Helper()
	db := newDB(t)
	w := newWorld(t)
	sm := newSwappable(cloud{w})
	m := &compute.Manager{
		Journal: compute.NewJournal(db, "home"),
		Providers: map[compute.Target]compute.Provider{
			compute.Local:     &compute.LocalProvider{Supervisor: w, Enabled: true},
			compute.SageMaker: sm,
		},
		CleanupGrace: time.Second,
		Backoff:      func(int) time.Duration { return 10 * time.Millisecond },
	}
	r := &rig{t: t, db: db, w: w, jobs: jobs.NewStore(db, "home"), cloud: sm}
	r.o = &Orchestrator{
		DB: db, Schema: "home", Compute: m, Verifier: FolderVerifier{Root: w.root},
		Progress: w, Poll: 5 * time.Millisecond, Log: nil,
	}
	return r
}

// plan is a small CPU training run: steps of gradient descent, USD held.
func plan(target compute.Target, steps int, usd string) Plan {
	bind := fmt.Sprintf(`{"method":"sft","dataset_sha256":%q,"base_model_sha256":%q,"max_steps":%d}`,
		sha([]byte("dataset")), sha([]byte("base")), steps)
	spec := fmt.Sprintf(`{"steps":%d,"binding":%s}`, steps, bind)
	return Plan{
		Project: "alpha", Profile: "cpu", Target: target, MaxTrainingUSD: usd, DeadlineSeconds: 60,
		Binding:  json.RawMessage(bind),
		Resource: Resource{Kind: "Process", Spec: json.RawMessage(spec)},
	}
}

func (r *rig) admit(key string, p Plan) Order {
	r.t.Helper()
	o, _, err := r.o.Admit(r.t.Context(), Request{Key: key, Plan: p})
	if err != nil {
		r.t.Fatal(err)
	}
	return o
}

// runner starts a job runner and stops it when the test ends.
func (r *rig) runner(worker string) {
	r.t.Helper()
	runner := &jobs.Runner{
		Store: r.jobs, Worker: worker, Handlers: r.o.Handlers(),
		Lease: 2 * time.Second, Poll: 5 * time.Millisecond,
		Backoff:      func(int) time.Duration { return 10 * time.Millisecond },
		DrainTimeout: time.Second, StopTimeout: time.Second,
	}
	ctx, cancel := context.WithCancel(r.t.Context())
	done := make(chan struct{})
	go func() { defer close(done); _ = runner.Run(ctx) }()
	r.t.Cleanup(func() { cancel(); <-done })
}

func (r *rig) waitFor(id string, phases ...Phase) Order {
	r.t.Helper()
	deadline := time.Now().Add(30 * time.Second)
	for {
		o, err := r.o.Get(r.t.Context(), id)
		if err != nil {
			r.t.Fatal(err)
		}
		for _, p := range phases {
			if o.Phase == p {
				return o
			}
		}
		if time.Now().After(deadline) {
			r.t.Fatalf("run %s is %s (result %s), wanted one of %v", id, o.Phase, o.Result, phases)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func (r *rig) count(query string, args ...any) (n int) {
	r.t.Helper()
	err := r.db.Read(r.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(r.t.Context(), query, args...).Scan(&n)
	})
	if err != nil {
		r.t.Fatal(err)
	}
	return n
}

type hold struct {
	Reserved, Held int64
	Charge         *int64
	Revision       int64
}

func (r *rig) hold(id string) (h hold) {
	r.t.Helper()
	err := r.db.Read(r.t.Context(), "home", func(q database.Queries) error {
		return q.QueryRow(r.t.Context(), `SELECT reserved_micro, held_micro, charge_micro, revision FROM managed_compute_holds WHERE run_id=$1 AND stage='training'`, id).
			Scan(&h.Reserved, &h.Held, &h.Charge, &h.Revision)
	})
	if err != nil {
		r.t.Fatal(err)
	}
	return h
}

func (r *rig) events(id, action string) int {
	return r.count(`SELECT count(*) FROM managed_events WHERE run_id=$1 AND action=$2`, id, action)
}

func (r *rig) setPolicy(limit, project string) {
	r.t.Helper()
	err := r.db.Write(r.t.Context(), "home", func(q database.Queries) error {
		_, err := r.budget.Save(r.t.Context(), q, budget.Change{Policy: budget.Policy{
			LimitUSD: budget.MustUSD(limit), ResetDay: 1, StorageReserveUSD: budget.MustUSD("0"),
			Projects: []budget.ProjectLimit{{Project: "alpha", LimitUSD: budget.MustUSD(project)}},
		}, ArchiveRateGiven: true}, "test", nil, nil)
		return err
	})
	if err != nil {
		r.t.Fatal(err)
	}
	r.o.Budget = r.budget
}
