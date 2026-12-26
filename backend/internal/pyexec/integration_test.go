package pyexec

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"sync"
	"testing"
	"time"

	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/database"
	"github.com/Faraday-Cage-AI/faraday-compute/backend/internal/jobs"
	"github.com/jackc/pgx/v5"
)

// These tests run the real Python worker against a real CPU-trial dataset and a
// real Harbor environment. They need FARADAY_TEST_DATABASE_URL (a PostgreSQL
// server; a scratch database is created and dropped) and a Python with the
// project installed: FARADAY_EXEC_PYTHON, or <repo>/.venv/bin/python from
// `uv sync --python 3.12 --locked --extra harbor`.

type fixture struct {
	DatabaseURL string `json:"database_url"`
	DataDir     string `json:"data_dir"`
	Tenant      string `json:"tenant"`
	CPU         struct {
		EnvironmentID string            `json:"environment_id"`
		Files         map[string]string `json:"files"`
		DevSHA        string            `json:"dev_sha256"`
		Mode          string            `json:"mode"`
		Counts        map[string]int    `json:"counts"`
	} `json:"cpu"`
	Harbor struct {
		EnvironmentID string            `json:"environment_id"`
		Files         map[string]string `json:"files"`
		DevTaskIDs    []string          `json:"dev_task_ids"`
	} `json:"harbor"`
}

var (
	fixtureOnce sync.Once
	theFixture  *fixture
	fixtureErr  error
	fixtureDB   string
	fixtureBase string
)

func repoRoot() string {
	root, _ := filepath.Abs("../../..")
	return root
}

func pythonPath() string {
	if p := os.Getenv("FARADAY_EXEC_PYTHON"); p != "" {
		return p
	}
	return filepath.Join(repoRoot(), ".venv", "bin", "python")
}

func TestMain(m *testing.M) {
	code := m.Run()
	if fixtureDB != "" {
		ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
		if c, err := pgx.Connect(ctx, fixtureBase); err == nil {
			_, err = c.Exec(ctx, "DROP DATABASE IF EXISTS "+pgx.Identifier{fixtureDB}.Sanitize()+" WITH (FORCE)")
			if err != nil {
				fmt.Fprintln(os.Stderr, "drop fixture database:", err)
				code = 1
			}
			c.Close(ctx)
		}
		cancel()
	}
	if dir := os.Getenv("PYEXEC_FIXTURE_DIR_CLEANUP"); dir != "" {
		os.RemoveAll(dir)
	}
	os.Exit(code)
}

func realFixture(t *testing.T) *fixture {
	t.Helper()
	base := os.Getenv("FARADAY_TEST_DATABASE_URL")
	if base == "" {
		t.Skip("set FARADAY_TEST_DATABASE_URL for the Python integration tests")
	}
	if _, err := os.Stat(pythonPath()); err != nil {
		t.Skipf("no Python at %s; run `uv sync --python 3.12 --locked --extra harbor` or set FARADAY_EXEC_PYTHON", pythonPath())
	}
	fixtureOnce.Do(func() {
		fixtureBase = base
		dir, err := os.MkdirTemp("", "faraday-pyexec-fixture-")
		if err != nil {
			fixtureErr = err
			return
		}
		os.Setenv("PYEXEC_FIXTURE_DIR_CLEANUP", dir)
		name := fmt.Sprintf("faraday_exec_%d", time.Now().UnixNano())
		fixtureDB = name
		ctx, cancel := context.WithTimeout(context.Background(), 3*time.Minute)
		defer cancel()
		cmd := exec.CommandContext(ctx, pythonPath(), filepath.Join(repoRoot(), "scripts", "exec_fixture.py"),
			"--admin-url", base, "--data-dir", dir, "--database", name)
		cmd.Dir = repoRoot()
		var stdout, stderr bytes.Buffer
		cmd.Stdout, cmd.Stderr = &stdout, &stderr
		if err := cmd.Run(); err != nil {
			fixtureErr = fmt.Errorf("build fixtures: %w\n%s", err, stderr.String())
			return
		}
		theFixture = new(fixture)
		if err := json.Unmarshal(stdout.Bytes(), theFixture); err != nil {
			fixtureErr = fmt.Errorf("fixture output: %w", err)
		}
	})
	if fixtureErr != nil {
		t.Fatal(fixtureErr)
	}
	return theFixture
}

func realAdapter(t *testing.T, f *fixture) *Adapter {
	t.Helper()
	return &Adapter{
		Command: []string{pythonPath(), "-m", "faraday_compute.exec_worker"},
		DataDir: f.DataDir, Tenant: f.Tenant, Schema: "home", TempDir: t.TempDir(),
		Env: map[string]string{
			"FARADAY_DATABASE_URL": f.DatabaseURL,
			"PYTHONPATH":           filepath.Join(repoRoot(), "src"),
		},
		Grace: 2 * time.Second,
		Log:   slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
}

func (f *fixture) cpuSpec(inputs string) Spec {
	if inputs == "" {
		inputs = fmt.Sprintf(`{"expected_dev_sha256":%q,"mode":%q,"approved":true}`, f.CPU.DevSHA, f.CPU.Mode)
	}
	return Spec{V: Version, Kind: CPUTrial, Inputs: json.RawMessage(inputs), Limits: Limits{DeadlineSeconds: 120},
		Artifacts: []ArtifactRef{{Kind: "environments", ID: f.CPU.EnvironmentID, Files: f.CPU.Files}}}
}

func (f *fixture) harborSpec(n int) Spec {
	ids, _ := json.Marshal(f.Harbor.DevTaskIDs[:n])
	return Spec{V: Version, Kind: HarborCheck, Inputs: json.RawMessage(`{"split":"dev","task_ids":` + string(ids) + `}`),
		Limits:    Limits{DeadlineSeconds: 120},
		Artifacts: []ArtifactRef{{Kind: "environments", ID: f.Harbor.EnvironmentID, Files: f.Harbor.Files}}}
}

func stages(seen *[]Progress) func(Identity, Progress) {
	return func(_ Identity, p Progress) { *seen = append(*seen, p) }
}

// noWorkerLeft fails if any process still has dir (a run's work directory root)
// on its command line.
func noWorkerLeft(t *testing.T, dir string) {
	t.Helper()
	for range 50 {
		if err := exec.Command("pgrep", "-f", dir).Run(); err != nil {
			return // pgrep exits 1 when nothing matches
		}
		time.Sleep(100 * time.Millisecond)
	}
	t.Errorf("a worker process is still running for %s", dir)
}

func TestRealCPUTrialFixture(t *testing.T) {
	f := realFixture(t)
	a := realAdapter(t, f)
	var seen []Progress
	a.OnProgress = stages(&seen)
	res, err := a.Run(t.Context(), Identity{JobID: "cpu", Generation: 1, Attempt: 1}, f.cpuSpec(""))
	if err != nil {
		t.Fatal(err)
	}
	var r struct {
		Method        string `json:"method"`
		Train         int    `json:"train"`
		Dev           int    `json:"dev"`
		TestReserved  int    `json:"test_reserved"`
		Baseline      struct{ Correct int }
		Candidate     struct{ Correct int }
		ProviderCalls int  `json:"provider_requests"`
		Retained      bool `json:"retained"`
	}
	if err := json.Unmarshal(res, &r); err != nil {
		t.Fatal(err)
	}
	if r.Train != f.CPU.Counts["train"] || r.Dev != f.CPU.Counts["dev"] || r.TestReserved != f.CPU.Counts["test"] {
		t.Errorf("counts %+v do not match the dataset %v", r, f.CPU.Counts)
	}
	if r.Candidate.Correct < r.Baseline.Correct || r.ProviderCalls != 0 || r.Retained {
		t.Errorf("result %+v", r)
	}
	var got []string
	for _, p := range seen {
		got = append(got, p.Stage)
	}
	if want := []string{"verify_artifacts", "fit_and_score", "finish"}; !slices.Equal(got, want) {
		t.Errorf("progress stages %v, want %v", got, want)
	}
	t.Logf("method=%s baseline=%d candidate=%d of %d", r.Method, r.Baseline.Correct, r.Candidate.Correct, r.Dev)
}

func TestRealCPUTrialProbe(t *testing.T) {
	f := realFixture(t)
	spec := f.cpuSpec(fmt.Sprintf(`{"expected_dev_sha256":%q,"mode":%q,"approved":true,"probe":"Review order 3"}`, f.CPU.DevSHA, f.CPU.Mode))
	res, err := realAdapter(t, f).Run(t.Context(), Identity{JobID: "probe", Generation: 1, Attempt: 1}, spec)
	if err != nil {
		t.Fatal(err)
	}
	var r struct{ Prediction map[string]any }
	if json.Unmarshal(res, &r) != nil || len(r.Prediction) != 2 {
		t.Fatalf("result %s", res)
	}
}

func TestRealCPUTrialRefusesCloudOnlyHosts(t *testing.T) {
	f := realFixture(t)
	t.Setenv("FARADAY_CLOUD_ONLY", "1")
	_, err := realAdapter(t, f).Run(t.Context(), Identity{JobID: "cloud", Generation: 1, Attempt: 1}, f.cpuSpec(""))
	e := wantCode(t, err, InputRejected)
	if !contains(e.Message, "Local training is disabled") {
		t.Errorf("message %q", e.Message)
	}
}

func TestRealHarborFixture(t *testing.T) {
	f := realFixture(t)
	a := realAdapter(t, f)
	var seen []Progress
	a.OnProgress = stages(&seen)
	res, err := a.Run(t.Context(), Identity{JobID: "harbor", Generation: 1, Attempt: 1}, f.harborSpec(3))
	var e *Error
	if errors.As(err, &e) && e.Code == RuntimeUnavailable {
		t.Skip("harbor is not installed: uv sync --python 3.12 --locked --extra harbor")
	}
	if err != nil {
		t.Fatal(err)
	}
	var r struct {
		Passed  bool  `json:"passed"`
		Checked int   `json:"checked"`
		Trials  []any `json:"trials"`
	}
	if err := json.Unmarshal(res, &r); err != nil || !r.Passed || r.Checked != 3 || len(r.Trials) != 3 {
		t.Fatalf("result %s (%v)", res, err)
	}
	if pass, err := HarborPassed(f.harborSpec(3), res, f.Harbor.Files["dev.tasks.jsonl"]); err != nil || !pass {
		t.Fatalf("benchmark receipt: %v, %v", pass, err)
	}
	if _, err := HarborPassed(f.harborSpec(2), res, f.Harbor.Files["dev.tasks.jsonl"]); err == nil {
		t.Fatal("accepted mismatched task set")
	}
	if len(seen) < 3 || seen[len(seen)-1].Stage != "finish" {
		t.Errorf("progress %+v", seen)
	}
}

func TestRealWorkerFailureCodes(t *testing.T) {
	f := realFixture(t)
	missing := f.cpuSpec("")
	missing.Artifacts[0].ID = "e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0e0"
	changed := f.cpuSpec("")
	changed.Artifacts[0].Files = map[string]string{}
	for k, v := range f.CPU.Files {
		changed.Artifacts[0].Files[k] = v
	}
	changed.Artifacts[0].Files["dev.tasks.jsonl"] = "f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0f0"
	stale := f.cpuSpec(fmt.Sprintf(`{"expected_dev_sha256":%q,"mode":%q,"approved":true}`,
		"a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0a0", f.CPU.Mode))
	// Valid to Go's shape check, refused by the Python model: a probe cannot also ask for examples.
	invalid := f.cpuSpec(fmt.Sprintf(`{"expected_dev_sha256":%q,"mode":%q,"approved":true,"probe":"x","include_examples":true}`,
		f.CPU.DevSHA, f.CPU.Mode))
	unknownTask := f.harborSpec(1)
	unknownTask.Inputs = json.RawMessage(`{"split":"dev","task_ids":["nope"]}`)

	cases := map[string]struct {
		spec Spec
		code Code
	}{
		"artifact missing":         {missing, ArtifactMissing},
		"artifact changed":         {changed, ArtifactMismatch},
		"stale dev split":          {stale, InputRejected},
		"python rejects the input": {invalid, InvalidRequest},
		"harbor task not in split": {unknownTask, InputRejected},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			_, err := realAdapter(t, f).Run(t.Context(), Identity{JobID: "x", Generation: 1, Attempt: 1}, c.spec)
			var e *Error
			if errors.As(err, &e) && e.Code == RuntimeUnavailable && c.spec.Kind == HarborCheck {
				t.Skip("harbor is not installed")
			}
			wantCode(t, err, c.code)
			if e.Code.Retryable() {
				t.Error("an input problem must not be retried")
			}
		})
	}
}

func TestRealWorkerRefusesOtherContractVersions(t *testing.T) {
	f := realFixture(t)
	for name, c := range map[string]struct {
		edit func(map[string]any)
		code Code
	}{
		"future version": {func(r map[string]any) { r["v"] = 2 }, UnsupportedContract},
		"unknown kind":   {func(r map[string]any) { r["kind"] = "shell" }, UnsupportedKind},
		"relative dir":   {func(r map[string]any) { r["data_dir"] = "relative" }, InvalidRequest},
		"no artifacts":   {func(r map[string]any) { r["artifacts"] = []any{} }, InvalidRequest},
		"bad digest": {func(r map[string]any) {
			r["artifacts"] = []any{map[string]any{"kind": "environments", "id": "../x", "files": map[string]string{"a": "b"}}}
		}, InvalidRequest},
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			req := map[string]any{"v": 1, "kind": "cpu_trial", "job_id": "j", "generation": 1, "attempt": 1,
				"tenant": f.Tenant, "data_dir": f.DataDir, "inputs": map[string]any{},
				"artifacts": []any{map[string]any{"kind": "environments", "id": f.CPU.EnvironmentID, "files": f.CPU.Files}}}
			c.edit(req)
			body, _ := json.Marshal(req)
			if err := os.WriteFile(filepath.Join(dir, "request.json"), body, 0o600); err != nil {
				t.Fatal(err)
			}
			cmd := exec.CommandContext(t.Context(), pythonPath(), "-m", "faraday_compute.exec_worker", "--workdir", dir)
			cmd.Env = []string{"PYTHONPATH=" + filepath.Join(repoRoot(), "src"), "PATH=" + os.Getenv("PATH")}
			out, _ := cmd.Output()
			p := &parser{spec: f.cpuSpec(""), maxLine: DefaultMaxLine}
			for _, line := range bytes.Split(bytes.TrimSpace(out), []byte("\n")) {
				if err := p.feed(line); err != nil {
					t.Fatalf("worker output %q: %v", line, err)
				}
			}
			if p.terminal == nil || p.terminal.failure == nil || p.terminal.failure.Code != c.code {
				t.Fatalf("outcome %+v, want failure %s; output %s", p.terminal, c.code, out)
			}
		})
	}
}

func TestRealCancelStopsAHarborRun(t *testing.T) {
	f := realFixture(t)
	a := realAdapter(t, f)
	ctx, cancel := context.WithCancelCause(t.Context())
	defer cancel(nil)
	running := make(chan struct{})
	var once sync.Once
	a.OnProgress = func(_ Identity, p Progress) {
		if p.Stage == "run_harbor" {
			once.Do(func() { close(running) })
		}
	}
	done := make(chan error, 1)
	go func() {
		_, err := a.Run(ctx, Identity{JobID: "cancel", Generation: 1, Attempt: 1}, f.harborSpec(len(f.Harbor.DevTaskIDs)))
		done <- err
	}()
	select {
	case <-running:
	case err := <-done:
		var e *Error
		if errors.As(err, &e) && e.Code == RuntimeUnavailable {
			t.Skip("harbor is not installed")
		}
		t.Fatalf("run ended before it could be canceled: %v", err)
	case <-time.After(60 * time.Second):
		t.Fatal("no run_harbor progress")
	}
	begin := time.Now()
	cancel(errors.New("user asked"))
	select {
	case err := <-done:
		wantCode(t, err, Canceled)
	case <-time.After(15 * time.Second):
		t.Fatal("Run did not return after cancel")
	}
	t.Logf("canceled in %s", time.Since(begin))
	noWorkerLeft(t, a.TempDir)
}

// TestJobsRunnerWithRealWorkers sends jobs through the durable runner: a
// success, a permanent failure from malformed output, a retried crash and a
// cancellation of a job that is running.
func TestJobsRunnerWithRealWorkers(t *testing.T) {
	f := realFixture(t)
	db, err := database.Open(t.Context(), f.DatabaseURL, 8)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	store := jobs.NewStore(db, "home")

	real := realAdapter(t, f)
	garbage := realAdapter(t, f)
	garbage.Command = []string{"sh", "-c", `echo "this is not an event"`, "worker"}
	// A real Python process that reports progress and then never finishes.
	slow := realAdapter(t, f)
	slow.Command = []string{pythonPath(), "-c", `import time
print('{"v":1,"type":"progress","seq":1,"stage":"work","completed":0,"total":2}', flush=True)
time.sleep(120)`}
	crash := realAdapter(t, f)
	crash.Command = []string{"sh", "-c", `exit 7`, "worker"}
	handlers := map[string]jobs.Handler{
		CPUTrial.JobKind():    real.Handlers()[CPUTrial.JobKind()],
		HarborCheck.JobKind(): real.Handlers()[HarborCheck.JobKind()],
		"python.slow":         slow.Handlers()[CPUTrial.JobKind()],
		"python.garbage":      garbage.Handlers()[CPUTrial.JobKind()],
		"python.crash":        crash.Handlers()[CPUTrial.JobKind()],
	}
	runner := &jobs.Runner{
		Store: store, Worker: "pyexec-test", Handlers: handlers,
		Lease: 600 * time.Millisecond, Poll: 50 * time.Millisecond, Concurrency: 4,
		DrainTimeout: 30 * time.Second, StopTimeout: 15 * time.Second,
		Backoff: func(int) time.Duration { return 0 },
		Log:     slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	ctx, stop := context.WithCancel(t.Context())
	finished := make(chan error, 1)
	go func() { finished <- runner.Run(ctx) }()
	defer func() {
		stop()
		if err := <-finished; err != nil {
			t.Errorf("runner: %v", err)
		}
	}()

	enqueue := func(kind string, spec Spec, attempts int) jobs.Job {
		payload, _ := json.Marshal(spec)
		j, _, err := store.Enqueue(t.Context(), jobs.NewJob{Kind: kind, Payload: payload, MaxAttempts: attempts})
		if err != nil {
			t.Fatal(err)
		}
		return j
	}
	wait := func(id string, ok func(jobs.Job) bool) jobs.Job {
		t.Helper()
		deadline := time.Now().Add(120 * time.Second)
		for {
			j, err := store.Get(t.Context(), id)
			if err != nil {
				t.Fatal(err)
			}
			if ok(j) {
				return j
			}
			if time.Now().After(deadline) {
				t.Fatalf("timed out; job is %+v", j)
			}
			time.Sleep(50 * time.Millisecond)
		}
	}
	finishedJob := func(j jobs.Job) bool { return j.State.Finished() }

	good := wait(enqueue(CPUTrial.JobKind(), f.cpuSpec(""), 3).ID, finishedJob)
	if good.State != jobs.Succeeded || good.Attempts != 1 {
		t.Fatalf("cpu job: %+v", good)
	}
	var r struct{ Dev int }
	if json.Unmarshal(good.Result, &r) != nil || r.Dev != f.CPU.Counts["dev"] {
		t.Errorf("stored result %s", good.Result)
	}

	bad := wait(enqueue("python.garbage", f.cpuSpec(""), 3).ID, finishedJob)
	if bad.State != jobs.Failed || bad.Attempts != 1 || bad.LastError == nil || !contains(*bad.LastError, "malformed_output") {
		t.Fatalf("malformed output must fail at once: %+v", bad)
	}
	if bad.Result != nil {
		t.Errorf("a failed job has a result: %s", bad.Result)
	}

	crashed := wait(enqueue("python.crash", f.cpuSpec(""), 2).ID, finishedJob)
	if crashed.State != jobs.Failed || crashed.Attempts != 2 || crashed.LastError == nil || !contains(*crashed.LastError, "worker_crashed") {
		t.Fatalf("a crash is retried until attempts run out: %+v", crashed)
	}

	invalid := wait(enqueue(CPUTrial.JobKind(), f.cpuSpec(`{"expected_dev_sha256":"x"}`), 3).ID, finishedJob)
	if invalid.State != jobs.Failed || invalid.Attempts != 1 || !contains(*invalid.LastError, "invalid_request") {
		t.Fatalf("a bad payload fails at once: %+v", invalid)
	}

	long := enqueue("python.slow", f.cpuSpec(""), 3)
	wait(long.ID, func(j jobs.Job) bool { return j.State == jobs.Running })
	time.Sleep(500 * time.Millisecond) // the worker is running by now
	begin := time.Now()
	if _, err := store.Cancel(t.Context(), long.ID); err != nil {
		t.Fatal(err)
	}
	c := wait(long.ID, finishedJob)
	if c.State != jobs.Canceled || c.Result != nil {
		t.Fatalf("a canceled job ends canceled with no result: %+v", c)
	}
	t.Logf("job canceled and its worker stopped in %s", time.Since(begin))
	noWorkerLeft(t, slow.TempDir)
}

func contains(s, sub string) bool { return bytes.Contains([]byte(s), []byte(sub)) }
