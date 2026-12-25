package pyexec

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"os/exec"
	"path/filepath"
	"sync"
	"time"
)

// ErrDeadline is the cause of a run that outlived its deadline.
var ErrDeadline = errors.New("job deadline exceeded")

// Adapter runs jobs in Python workers. The zero value is not usable: set
// DataDir and Tenant. Safe for concurrent use.
type Adapter struct {
	// Command starts the worker; the adapter appends "--workdir", <dir>. Default
	// is python3 -m faraday_compute.exec_worker.
	Command []string
	// DataDir and Tenant name the artifact store, like Python's data_dir and
	// tenant. They come from operator configuration, never from a job payload.
	DataDir string
	Tenant  string
	// Schema is the workspace's database schema ("home" or "ws_<16 hex>"), the
	// one the jobs store uses. The worker rechecks source approval there, and a
	// withdrawal recorded in another schema would go unseen, so it is required.
	Schema string
	// Env is added to the worker's environment (for example the database URL
	// and PYTHONPATH). Nothing else is inherited except PATH, TMPDIR, LANG and
	// SYSTEMROOT, so provider and cloud credentials never reach a worker.
	Env map[string]string
	// TempDir holds per-run work directories. Default: the system temp dir.
	TempDir string
	// Grace is how long a worker gets between SIGTERM and SIGKILL. Default 5s.
	Grace time.Duration
	// MaxLine bounds one event line. Default DefaultMaxLine.
	MaxLine int
	// OnProgress, when set, sees every progress event of a claimed job. It runs
	// on the goroutine that reads the worker's output and must not block.
	OnProgress func(jobs Identity, p Progress)
	Log        *slog.Logger
}

func (a *Adapter) command() []string {
	if len(a.Command) > 0 {
		return a.Command
	}
	return []string{"python3", "-m", "faraday_compute.exec_worker"}
}

func (a *Adapter) grace() time.Duration {
	if a.Grace > 0 {
		return a.Grace
	}
	return 5 * time.Second
}

func (a *Adapter) log() *slog.Logger {
	if a.Log != nil {
		return a.Log
	}
	return slog.Default()
}

func (a *Adapter) environment(workdir string) []string {
	env := map[string]string{}
	for _, k := range []string{"PATH", "TMPDIR", "LANG", "SYSTEMROOT"} {
		if v, ok := os.LookupEnv(k); ok {
			env[k] = v
		}
	}
	// Same isolation as the Python Harbor bridge: nothing can phone home or
	// write outside the run's directory.
	env["HOME"] = workdir
	env["XDG_CACHE_HOME"] = filepath.Join(workdir, "cache")
	env["XDG_CONFIG_HOME"] = filepath.Join(workdir, "config")
	env["HARBOR_TELEMETRY"] = "off"
	env["DO_NOT_TRACK"] = "1"
	env["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
	env["HF_HUB_OFFLINE"] = "1"
	env["HF_HUB_DISABLE_TELEMETRY"] = "1"
	env["PYTHONDONTWRITEBYTECODE"] = "1"
	env["PYTHONUNBUFFERED"] = "1"
	// The Python policy reads this flag and a marker file under the user's home.
	// HOME is scrubbed above, so the flag is how a worker learns the host's setting.
	if cloudOnly() {
		env["FARADAY_CLOUD_ONLY"] = "1"
	}
	for k, v := range a.Env {
		env[k] = v
	}
	// Set last: the schema the jobs live in is the schema approvals are checked in.
	env["FARADAY_DATABASE_SCHEMA"] = a.Schema
	out := make([]string, 0, len(env))
	for k, v := range env {
		out = append(out, k+"="+v)
	}
	return out
}

// Run executes spec in a fresh worker and returns its validated result,
// compacted. Every failure is an *Error. When ctx ends first the error has code
// canceled, or timeout if the spec's deadline was what ran out, and unwraps to
// the context's cause; the worker's process group is stopped either way.
func (a *Adapter) Run(ctx context.Context, id Identity, spec Spec) (json.RawMessage, error) {
	if err := spec.Validate(); err != nil {
		return nil, err
	}
	if a.DataDir == "" || a.Tenant == "" || !filepath.IsAbs(a.DataDir) || !schemaRE.MatchString(a.Schema) {
		return nil, fail(Internal, "adapter needs an absolute data dir, a tenant and a workspace schema")
	}
	if err := ctx.Err(); err != nil {
		return nil, &Error{Code: Canceled, Message: "job was canceled before it started", cause: context.Cause(ctx)}
	}
	workdir, err := os.MkdirTemp(a.TempDir, "faraday-exec-")
	if err != nil {
		return nil, fail(Internal, "cannot create a work directory: %v", err)
	}
	defer os.RemoveAll(workdir)
	body, err := json.Marshal(request{
		V: Version, Kind: spec.Kind, JobID: id.JobID, Generation: id.Generation, Attempt: id.Attempt,
		Tenant: a.Tenant, DataDir: a.DataDir, Artifacts: spec.Artifacts, Inputs: spec.Inputs, Limits: spec.Limits,
	})
	if err == nil {
		err = os.WriteFile(filepath.Join(workdir, "request.json"), body, 0o600)
	}
	if err != nil {
		return nil, fail(Internal, "cannot write the request: %v", err)
	}

	deadline := time.Duration(spec.Deadline()) * time.Second
	rctx, stopTimer := context.WithTimeoutCause(ctx, deadline, ErrDeadline)
	defer stopTimer()

	argv := append(append([]string{}, a.command()...), "--workdir", workdir)
	cmd := exec.Command(argv[0], argv[1:]...)
	cmd.Dir = workdir
	cmd.Env = a.environment(workdir)
	stderr := &tail{max: 4096}
	cmd.Stderr = stderr
	cmd.SysProcAttr = groupAttr()
	pr, pw, err := os.Pipe()
	if err != nil {
		return nil, fail(Internal, "cannot create a pipe: %v", err)
	}
	cmd.Stdout = pw
	if err := cmd.Start(); err != nil {
		pr.Close()
		pw.Close()
		a.log().Error("worker did not start", "job", id.JobID, "error", err)
		return nil, fail(RuntimeUnavailable, "the Python worker could not be started")
	}
	pw.Close()
	defer pr.Close()
	pid := cmd.Process.Pid

	exited := make(chan struct{})
	var stopOnce sync.Once
	stop := func() { stopOnce.Do(func() { go terminate(pid, a.grace(), exited) }) }
	go func() {
		select {
		case <-rctx.Done():
			stop()
		case <-exited:
		}
	}()

	p := &parser{spec: spec, maxLine: a.maxLine()}
	if a.OnProgress != nil {
		p.onProg = func(pg Progress) { a.OnProgress(id, pg) }
	}
	var bad *Error
	// A terminal event that arrives after the context ended is the worker's
	// answer to our SIGTERM, not an outcome: the stop reason decides.
	lateTerminal := false
	reader := bufio.NewReaderSize(pr, 64<<10)
	for bad == nil {
		line, err := readLine(reader, p.maxLine)
		if err != nil {
			switch {
			case errors.Is(err, errLineTooLong):
				bad = fail(MalformedOutput, "event line exceeds %d bytes", p.maxLine)
			case errors.Is(err, io.EOF) && len(line) > 0:
				bad = fail(MalformedOutput, "output ends in the middle of a line")
			case !errors.Is(err, io.EOF):
				bad = fail(Internal, "reading worker output: %v", err)
			}
			break
		}
		if bad = p.feed(line); bad == nil && p.terminal != nil {
			lateTerminal = rctx.Err() != nil
			// A worker that reports and then hangs gets the grace period, not
			// the whole deadline.
			t := time.AfterFunc(a.grace(), stop)
			defer t.Stop()
		}
	}
	if bad != nil {
		stop()
	}
	pr.Close()
	waitErr := cmd.Wait()
	close(exited)
	// Whatever the worker left behind (helpers, children) goes with its group.
	killGroup(pid)

	if tail := stderr.String(); tail != "" && (waitErr != nil || bad != nil || (p.terminal != nil && p.terminal.failure != nil)) {
		a.log().Warn("worker stderr", "job", id.JobID, "stderr", tail)
	}
	if p.terminal == nil || lateTerminal {
		if cause := context.Cause(rctx); rctx.Err() != nil {
			if errors.Is(cause, ErrDeadline) {
				return nil, &Error{Code: Timeout, Message: fmt.Sprintf("job exceeded %d seconds", spec.Deadline()), cause: ErrDeadline}
			}
			return nil, &Error{Code: Canceled, Message: "job was canceled", cause: cause}
		}
	}
	switch {
	case bad != nil:
		return nil, bad
	case p.terminal == nil && waitErr != nil:
		return nil, fail(WorkerCrashed, "worker exited without a result: %v", waitErr)
	case p.terminal == nil:
		return nil, fail(MalformedOutput, "worker ended without a result or a failure")
	case p.terminal.failure != nil:
		return nil, p.terminal.failure
	case waitErr != nil:
		return nil, fail(MalformedOutput, "worker reported a result but then failed: %v", waitErr)
	}
	return p.terminal.result, nil
}

func (a *Adapter) maxLine() int {
	if a.MaxLine > 0 {
		return a.MaxLine
	}
	return DefaultMaxLine
}

// tail keeps the last max bytes written to it.
type tail struct {
	mu  sync.Mutex
	max int
	buf []byte
}

func (t *tail) Write(b []byte) (int, error) {
	t.mu.Lock()
	defer t.mu.Unlock()
	t.buf = append(t.buf, b...)
	if len(t.buf) > t.max {
		t.buf = t.buf[len(t.buf)-t.max:]
	}
	return len(b), nil
}

func (t *tail) String() string {
	t.mu.Lock()
	defer t.mu.Unlock()
	return string(t.buf)
}
