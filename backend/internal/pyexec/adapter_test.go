package pyexec

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

// Fake workers are shell scripts: the adapter runs `sh -c script worker
// --workdir DIR`, so $2 is the work directory and $OUT is a directory the test
// reads afterwards.

const (
	devDigest     = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	envDigest     = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	datasetDigest = "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
	fileDigest    = "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
)

func cpuSpec() Spec {
	return Spec{
		V:    Version,
		Kind: CPUTrial,
		Artifacts: []ArtifactRef{{
			Kind: "environments", ID: envDigest,
			Files: map[string]string{"dev.tasks.jsonl": devDigest, "train.tasks.jsonl": fileDigest},
		}},
		Inputs: json.RawMessage(`{"expected_dev_sha256":"` + devDigest + `","mode":"labels","approved":true}`),
		Limits: Limits{DeadlineSeconds: 20},
	}
}

func harborSpec() Spec {
	s := cpuSpec()
	s.Kind = HarborCheck
	s.Inputs = json.RawMessage(`{"split":"dev","task_ids":["t1","t2"]}`)
	return s
}

const cpuResult = `{"dataset_id":"` + datasetDigest + `","dev_sha256":"` + devDigest + `","split":"dev","mode":"labels",` +
	`"method":"word_classifier","evidence_kind":"synthetic","train":40,"dev":10,"test_reserved":10,` +
	`"previous_dataset":null,"baseline":{"correct":5,"p50_ms":0.1,"p95_ms":0.2},` +
	`"candidate":{"correct":8,"p50_ms":0.1,"p95_ms":0.3},"new_wording":{"count":2,"baseline_correct":1,"candidate_correct":2},` +
	`"fixed":3,"regressed":0,"fit_ms":1.5,"provider_requests":0,"retained":false}`

const harborResult = `{"harbor_version":"0.28.0","task_ids":["t1","t2"],"trials":[` +
	`{"task_id":"t1","passed":true,"error":false},{"task_id":"t2","passed":true,"error":false}],` +
	`"passed":true,"model_requests":0,"runtime":"harbor-recorded-path-v1","environment_id":"` + envDigest + `",` +
	`"split":"dev","dataset_sha256":"` + devDigest + `","checked":2}`

func progressLine(seq, done, total int) string {
	return fmt.Sprintf(`{"v":1,"type":"progress","seq":%d,"stage":"work","completed":%d,"total":%d}`, seq, done, total)
}

func resultLine(result string) string {
	return `{"v":1,"type":"result","result":` + result + `}`
}

func failureLine(code string) string {
	return `{"v":1,"type":"failure","code":"` + code + `","message":"because"}`
}

type harness struct {
	t   *testing.T
	a   *Adapter
	out string
}

func newHarness(t *testing.T, script string) *harness {
	t.Helper()
	out := t.TempDir()
	return &harness{t: t, out: out, a: &Adapter{
		Command: []string{"sh", "-c", script, "worker"},
		DataDir: t.TempDir(), Tenant: "demo", Schema: "ws_0123456789abcdef", TempDir: t.TempDir(),
		Env:   map[string]string{"OUT": out, "FARADAY_DATABASE_URL": "postgres://db/example"},
		Grace: 300 * time.Millisecond,
		Log:   slog.New(slog.NewTextHandler(io.Discard, nil)),
	}}
}

// emit builds a script that prints each line to the event stream.
func emit(lines ...string) string {
	var b strings.Builder
	for _, l := range lines {
		b.WriteString("printf '%s\\n' '" + strings.ReplaceAll(l, "'", `'\''`) + "'\n")
	}
	return b.String()
}

func (h *harness) run(spec Spec) (json.RawMessage, error) {
	h.t.Helper()
	return h.a.Run(h.t.Context(), Identity{JobID: "job-1", Generation: 3, Attempt: 2}, spec)
}

func wantCode(t *testing.T, err error, code Code) *Error {
	t.Helper()
	var e *Error
	if !errors.As(err, &e) {
		t.Fatalf("got %v, want an *Error with code %s", err, code)
	}
	if e.Code != code {
		t.Fatalf("got code %s (%s), want %s", e.Code, e.Message, code)
	}
	return e
}

func TestRunReturnsValidatedResultAndReportsProgress(t *testing.T) {
	h := newHarness(t, emit(progressLine(1, 0, 3), progressLine(2, 1, 3), resultLine(cpuResult)))
	var seen []Progress
	h.a.OnProgress = func(id Identity, p Progress) {
		if id.JobID != "job-1" {
			t.Errorf("progress for %q", id.JobID)
		}
		seen = append(seen, p)
	}
	res, err := h.run(cpuSpec())
	if err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	if err := json.Unmarshal(res, &got); err != nil || got["method"] != "word_classifier" {
		t.Fatalf("result %s (%v)", res, err)
	}
	if strings.ContainsAny(string(res), "\n ") {
		t.Fatalf("result is not compact: %s", res)
	}
	if len(seen) != 2 || seen[1].Completed != 1 || seen[1].Total != 3 || seen[1].Stage != "work" {
		t.Fatalf("progress %+v", seen)
	}
}

func TestHarborResult(t *testing.T) {
	h := newHarness(t, emit(progressLine(1, 1, 3), resultLine(harborResult)))
	if _, err := h.run(harborSpec()); err != nil {
		t.Fatal(err)
	}
}

func TestWorkerGetsExactRequestAndCleanEnvironment(t *testing.T) {
	t.Setenv("OPENAI_API_KEY", "sk-parent-only")
	t.Setenv("AWS_SECRET_ACCESS_KEY", "parent-only")
	script := `cp "$2/request.json" "$OUT/request.json"; ls -l "$2/request.json" | cut -c1-10 > "$OUT/mode"
echo "$2" > "$OUT/workdir"; env > "$OUT/env"
` + emit(resultLine(cpuResult))
	h := newHarness(t, script)
	if _, err := h.run(cpuSpec()); err != nil {
		t.Fatal(err)
	}
	var req map[string]any
	raw, _ := os.ReadFile(filepath.Join(h.out, "request.json"))
	if err := json.Unmarshal(raw, &req); err != nil {
		t.Fatal(err)
	}
	want := map[string]any{"v": float64(1), "kind": "cpu_trial", "job_id": "job-1", "generation": float64(3),
		"attempt": float64(2), "tenant": "demo", "data_dir": h.a.DataDir}
	for k, v := range want {
		if req[k] != v {
			t.Errorf("request %s = %v, want %v", k, req[k], v)
		}
	}
	for _, k := range []string{"artifacts", "inputs", "limits"} {
		if req[k] == nil {
			t.Errorf("request lacks %s", k)
		}
	}
	if mode, _ := os.ReadFile(filepath.Join(h.out, "mode")); strings.TrimSpace(string(mode)) != "-rw-------" {
		t.Errorf("request.json mode %q", mode)
	}
	env, _ := os.ReadFile(filepath.Join(h.out, "env"))
	workdir, _ := os.ReadFile(filepath.Join(h.out, "workdir"))
	for _, secret := range []string{"OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "sk-parent-only"} {
		if strings.Contains(string(env), secret) {
			t.Errorf("worker environment leaks %s", secret)
		}
	}
	for _, line := range []string{"FARADAY_DATABASE_URL=postgres://db/example", "HARBOR_TELEMETRY=off", "FARADAY_DATABASE_SCHEMA=ws_0123456789abcdef", "HOME=" + strings.TrimSpace(string(workdir))} {
		if !strings.Contains(string(env), line+"\n") {
			t.Errorf("worker environment lacks %s", line)
		}
	}
	if _, err := os.Stat(strings.TrimSpace(string(workdir))); !os.IsNotExist(err) {
		t.Errorf("work directory survives the run: %v", err)
	}
}

func TestMalformedOutput(t *testing.T) {
	big := cpuResult[:len(cpuResult)-1] + `,"padding":"` + strings.Repeat("x", 3000) + `"}`
	cases := map[string]struct {
		script string
		spec   func() Spec
		max    int
	}{
		"not JSON":                {script: emit("hello")},
		"truncated final line":    {script: `printf '{"v":1,"type":"progress","seq":1'`},
		"empty line":              {script: emit("") + emit(resultLine(cpuResult))},
		"unknown field":           {script: emit(`{"v":1,"type":"progress","seq":1,"stage":"a","completed":0,"total":1,"extra":1}`)},
		"wrong version":           {script: emit(`{"v":2,"type":"progress","seq":1,"stage":"a","completed":0,"total":1}`)},
		"missing version":         {script: emit(`{"type":"progress","seq":1,"stage":"a","completed":0,"total":1}`)},
		"unknown event type":      {script: emit(`{"v":1,"type":"log","message":"x"}`)},
		"trailing data":           {script: emit(progressLine(1, 0, 1) + ` {}`)},
		"trailing garbage":        {script: emit(resultLine(cpuResult) + ` not json`)},
		"trailing character":      {script: emit(resultLine(cpuResult) + `x`)},
		"trailing comma":          {script: emit(progressLine(1, 0, 1) + `,`)},
		"seq gap":                 {script: emit(progressLine(1, 0, 3), progressLine(3, 1, 3))},
		"seq restarts":            {script: emit(progressLine(1, 0, 3), progressLine(1, 1, 3))},
		"progress goes backwards": {script: emit(progressLine(1, 2, 3), progressLine(2, 1, 3))},
		"progress past total":     {script: emit(progressLine(1, 4, 3))},
		"progress stage invalid":  {script: emit(`{"v":1,"type":"progress","seq":1,"stage":"Not OK","completed":0,"total":1}`)},
		"progress after result":   {script: emit(resultLine(cpuResult), progressLine(1, 1, 3))},
		"two results":             {script: emit(resultLine(cpuResult), resultLine(cpuResult))},
		"failure then result":     {script: emit(failureLine("internal"), resultLine(cpuResult))},
		"reserved failure code":   {script: emit(failureLine("timeout"))},
		"unknown failure code":    {script: emit(failureLine("oops"))},
		"result without payload":  {script: emit(`{"v":1,"type":"result"}`)},
		"result has a stage":      {script: emit(`{"v":1,"type":"result","stage":"a","result":` + cpuResult + `}`)},
		"result not an object":    {script: emit(resultLine(`[1]`))},
		"NaN in result":           {script: emit(resultLine(strings.Replace(cpuResult, `"fit_ms":1.5`, `"fit_ms":NaN`, 1)))},
		"invalid UTF-8":           {script: `printf '{"v":1,"type":"progress","seq":1,"stage":"a\377","completed":0,"total":1}\n'`},
		"line over the limit":     {script: emit(resultLine(big)), max: 2048},
		"no events, exit 0":       {script: `exit 0`},
		"result then exit 3":      {script: emit(resultLine(cpuResult)) + `exit 3`},
		"result for another dev split": {script: emit(resultLine(strings.Replace(cpuResult,
			`"dev_sha256":"`+devDigest, `"dev_sha256":"`+fileDigest, 1)))},
		"result for another mode": {script: emit(resultLine(strings.Replace(cpuResult, `"mode":"labels"`, `"mode":"records"`, 1)))},
		"retained model":          {script: emit(resultLine(strings.Replace(cpuResult, `"retained":false`, `"retained":true`, 1)))},
		"provider requests":       {script: emit(resultLine(strings.Replace(cpuResult, `"provider_requests":0`, `"provider_requests":2`, 1)))},
		"missing score":           {script: emit(resultLine(strings.Replace(cpuResult, `"fixed":3,`, ``, 1)))},
		"scores do not reconcile": {script: emit(resultLine(strings.Replace(cpuResult, `"fixed":3`, `"fixed":1`, 1)))},
		"fractional count":        {script: emit(resultLine(strings.Replace(cpuResult, `"train":40`, `"train":40.5`, 1)))},
		"negative count":          {script: emit(resultLine(strings.Replace(cpuResult, `"regressed":0`, `"regressed":-1`, 1)))},
		"method does not fit mode": {script: emit(resultLine(strings.Replace(cpuResult,
			`"method":"word_classifier"`, `"method":"field_reader"`, 1)))},
		"harbor tasks reordered": {spec: harborSpec, script: emit(resultLine(strings.Replace(
			strings.Replace(harborResult, `"task_ids":["t1","t2"]`, `"task_ids":["t2","t1"]`, 1), "x", "x", 1)))},
		"harbor passed contradicts trials": {spec: harborSpec, script: emit(resultLine(strings.Replace(
			harborResult, `{"task_id":"t2","passed":true`, `{"task_id":"t2","passed":false`, 1)))},
		"harbor made a model request": {spec: harborSpec, script: emit(resultLine(strings.Replace(
			harborResult, `"model_requests":0`, `"model_requests":1`, 1)))},
		"harbor missing a trial": {spec: harborSpec, script: emit(resultLine(strings.Replace(
			harborResult, `,{"task_id":"t2","passed":true,"error":false}`, ``, 1)))},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, c.script)
			h.a.MaxLine = c.max
			spec := cpuSpec()
			if c.spec != nil {
				spec = c.spec()
			}
			res, err := h.run(spec)
			e := wantCode(t, err, MalformedOutput)
			if res != nil {
				t.Errorf("malformed output produced a result: %s", res)
			}
			if e.Code.Retryable() {
				t.Error("malformed output must not be retried")
			}
		})
	}
}

func TestLargeResultWithinLimitIsAccepted(t *testing.T) {
	pad := strings.Repeat("x", 3<<20)
	big := cpuResult[:len(cpuResult)-1] + `,"examples":"` + pad + `"}`
	if err := os.WriteFile(filepath.Join(t.TempDir(), "unused"), nil, 0o600); err != nil {
		t.Fatal(err)
	}
	h := newHarness(t, `cat "$OUT/line"`)
	if err := os.WriteFile(filepath.Join(h.out, "line"), []byte(resultLine(big)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	res, err := h.run(cpuSpec())
	if err != nil || len(res) < 3<<20 {
		t.Fatalf("len %d, err %v", len(res), err)
	}
}

func TestCrashesAreCodedAndKeepStderrOut(t *testing.T) {
	cases := map[string]string{
		"exit status":      `echo "secret customer row" >&2; exit 3`,
		"killed (SIGKILL)": `kill -9 $$`,
		"after progress":   emit(progressLine(1, 0, 3)) + `exit 1`,
	}
	for name, script := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, script)
			_, err := h.run(cpuSpec())
			e := wantCode(t, err, WorkerCrashed)
			if !e.Code.Retryable() {
				t.Error("a crash should be retryable")
			}
			if strings.Contains(e.Error(), "secret customer row") {
				t.Errorf("stderr leaked into the error: %v", e)
			}
		})
	}
}

func TestWorkerReportedFailures(t *testing.T) {
	retry := map[Code]bool{RuntimeUnavailable: true}
	for code := range workerCodes {
		t.Run(string(code), func(t *testing.T) {
			h := newHarness(t, emit(progressLine(1, 0, 3), failureLine(string(code)))+`exit 1`)
			_, err := h.run(cpuSpec())
			e := wantCode(t, err, code)
			if e.Code.Retryable() != retry[code] {
				t.Errorf("retryable = %v", e.Code.Retryable())
			}
			if e.Message != "because" {
				t.Errorf("message %q", e.Message)
			}
		})
	}
}

func TestStartFailureIsRuntimeUnavailable(t *testing.T) {
	h := newHarness(t, "")
	h.a.Command = []string{filepath.Join(h.out, "no-such-python")}
	_, err := h.run(cpuSpec())
	if e := wantCode(t, err, RuntimeUnavailable); !e.Code.Retryable() {
		t.Error("a missing runtime should be retryable")
	}
}

var errAsked = errors.New("someone asked")

func processGone(pid int) bool {
	for range 100 {
		if err := syscall.Kill(pid, 0); errors.Is(err, syscall.ESRCH) {
			return true
		}
		time.Sleep(20 * time.Millisecond)
	}
	return false
}

func TestCancelStopsTheWholeProcessGroup(t *testing.T) {
	cases := map[string]string{
		"worker exits on SIGTERM": `sleep 60 & echo $! > "$OUT/child"; ` + emit(progressLine(1, 0, 3)) + `wait`,
		// The worker and its child both ignore SIGTERM, so only SIGKILL ends them.
		"worker ignores SIGTERM": `trap '' TERM; sleep 60 & echo $! > "$OUT/child"; ` + emit(progressLine(1, 0, 3)) + `while :; do sleep 1; done`,
	}
	for name, script := range cases {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, script)
			ctx, cancel := context.WithCancelCause(t.Context())
			defer cancel(nil)
			started := make(chan struct{})
			h.a.OnProgress = func(Identity, Progress) { close(started) }
			done := make(chan error, 1)
			go func() {
				_, err := h.a.Run(ctx, Identity{JobID: "j", Generation: 1, Attempt: 1}, cpuSpec())
				done <- err
			}()
			select {
			case <-started:
			case <-time.After(5 * time.Second):
				t.Fatal("worker never reported progress")
			}
			begin := time.Now()
			cancel(errAsked)
			var err error
			select {
			case err = <-done:
			case <-time.After(5 * time.Second):
				t.Fatal("Run did not return after cancel")
			}
			e := wantCode(t, err, Canceled)
			if !errors.Is(err, errAsked) {
				t.Errorf("error does not unwrap to the cancel cause: %v", e.cause)
			}
			if e.Code.Retryable() {
				t.Error("cancel must not be retried")
			}
			if took := time.Since(begin); took > 3*time.Second {
				t.Errorf("cancel took %s", took)
			}
			raw, _ := os.ReadFile(filepath.Join(h.out, "child"))
			pid, _ := strconv.Atoi(strings.TrimSpace(string(raw)))
			if pid == 0 || !processGone(pid) {
				t.Errorf("child process %d survived the cancel", pid)
			}
		})
	}
}

// A worker that answers SIGTERM with its own canceled failure has not decided
// the outcome: the adapter asked it to stop, so the reason it was asked wins.
func TestStopAcknowledgedByWorkerKeepsTheStopReason(t *testing.T) {
	script := `trap 'printf "%s\n" "$ACK"; exit 1' TERM
` + emit(progressLine(1, 0, 3)) + `sleep 60 & wait`
	setup := func(t *testing.T) *harness {
		h := newHarness(t, script)
		h.a.Env["ACK"] = failureLine("canceled")
		return h
	}
	t.Run("cancel", func(t *testing.T) {
		h := setup(t)
		ctx, cancel := context.WithCancelCause(t.Context())
		defer cancel(nil)
		started := make(chan struct{})
		h.a.OnProgress = func(Identity, Progress) { close(started) }
		done := make(chan error, 1)
		go func() {
			_, err := h.a.Run(ctx, Identity{JobID: "j", Generation: 1, Attempt: 1}, cpuSpec())
			done <- err
		}()
		<-started
		cancel(errAsked)
		err := <-done
		wantCode(t, err, Canceled)
		if !errors.Is(err, errAsked) {
			t.Errorf("cancel cause lost: %v", err)
		}
	})
	t.Run("deadline", func(t *testing.T) {
		h := setup(t)
		spec := cpuSpec()
		spec.Limits.DeadlineSeconds = 1
		_, err := h.run(spec)
		wantCode(t, err, Timeout)
		if !errors.Is(err, ErrDeadline) {
			t.Errorf("deadline cause lost: %v", err)
		}
	})
	t.Run("even a result sent after the stop is not an outcome", func(t *testing.T) {
		h := newHarness(t, `trap 'printf "%s\n" "$ACK"; exit 0' TERM
`+emit(progressLine(1, 0, 3))+`sleep 60 & wait`)
		h.a.Env["ACK"] = resultLine(cpuResult)
		spec := cpuSpec()
		spec.Limits.DeadlineSeconds = 1
		_, err := h.run(spec)
		wantCode(t, err, Timeout)
	})
}

func TestHostCloudOnlySettingReachesTheWorker(t *testing.T) {
	read := func(t *testing.T) string {
		h := newHarness(t, `env > "$OUT/env"; `+emit(resultLine(cpuResult)))
		if _, err := h.run(cpuSpec()); err != nil {
			t.Fatal(err)
		}
		env, _ := os.ReadFile(filepath.Join(h.out, "env"))
		return string(env)
	}
	home := t.TempDir()
	old := homeDir
	t.Cleanup(func() { homeDir = old })
	homeDir = func() (string, error) { return home, nil }
	t.Setenv("FARADAY_CLOUD_ONLY", "")

	if env := read(t); strings.Contains(env, "FARADAY_CLOUD_ONLY") {
		t.Errorf("cloud-only is set without a reason:\n%s", env)
	}
	for _, v := range []string{"1", "true", "yes"} {
		t.Setenv("FARADAY_CLOUD_ONLY", v)
		if env := read(t); !strings.Contains(env, "FARADAY_CLOUD_ONLY=1\n") {
			t.Errorf("flag %q did not reach the worker", v)
		}
	}
	for _, v := range []string{"0", "false", " "} {
		t.Setenv("FARADAY_CLOUD_ONLY", v)
		if env := read(t); strings.Contains(env, "FARADAY_CLOUD_ONLY") {
			t.Errorf("flag %q turned cloud-only on", v)
		}
	}
	t.Setenv("FARADAY_CLOUD_ONLY", "")
	marker := filepath.Join(home, ".config", "faraday-compute", "cloud-only")
	if err := os.MkdirAll(filepath.Dir(marker), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(marker, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	if env := read(t); !strings.Contains(env, "FARADAY_CLOUD_ONLY=1\n") {
		t.Error("the marker file did not reach the worker")
	}
	// A home that cannot be found or read fails closed, like Python.
	homeDir = func() (string, error) { return "", errors.New("no home") }
	if env := read(t); !strings.Contains(env, "FARADAY_CLOUD_ONLY=1\n") {
		t.Error("an unknown home must count as cloud-only")
	}
	homeDir = func() (string, error) { return marker, nil } // a file where a directory should be
	if env := read(t); !strings.Contains(env, "FARADAY_CLOUD_ONLY=1\n") {
		t.Error("an unreadable marker path must count as cloud-only")
	}
}

func TestCancelBeforeStartRunsNothing(t *testing.T) {
	h := newHarness(t, `touch "$OUT/ran"`)
	ctx, cancel := context.WithCancel(t.Context())
	cancel()
	_, err := h.a.Run(ctx, Identity{JobID: "j", Generation: 1, Attempt: 1}, cpuSpec())
	wantCode(t, err, Canceled)
	if _, err := os.Stat(filepath.Join(h.out, "ran")); !os.IsNotExist(err) {
		t.Error("the worker ran")
	}
}

func TestDeadline(t *testing.T) {
	h := newHarness(t, emit(progressLine(1, 0, 3))+`sleep 60`)
	spec := cpuSpec()
	spec.Limits.DeadlineSeconds = 1
	begin := time.Now()
	_, err := h.run(spec)
	e := wantCode(t, err, Timeout)
	if !errors.Is(err, ErrDeadline) || e.Code.Retryable() {
		t.Errorf("err %v retryable %v", err, e.Code.Retryable())
	}
	if took := time.Since(begin); took > 4*time.Second {
		t.Errorf("took %s", took)
	}
}

func TestWorkerThatReportsAndHangsIsStoppedAfterGrace(t *testing.T) {
	h := newHarness(t, emit(resultLine(cpuResult))+`trap '' TERM; sleep 60`)
	begin := time.Now()
	_, err := h.run(cpuSpec())
	// The result was valid but the worker did not exit cleanly, so it is not trusted.
	wantCode(t, err, MalformedOutput)
	if took := time.Since(begin); took > 4*time.Second {
		t.Errorf("took %s", took)
	}
}

func TestSpecValidation(t *testing.T) {
	mut := func(f func(*Spec)) Spec { s := cpuSpec(); f(&s); return s }
	cases := map[string]struct {
		spec Spec
		code Code
	}{
		"ok":                {cpuSpec(), ""},
		"harbor ok":         {harborSpec(), ""},
		"future version":    {mut(func(s *Spec) { s.V = 2 }), UnsupportedContract},
		"no version":        {mut(func(s *Spec) { s.V = 0 }), UnsupportedContract},
		"unknown kind":      {mut(func(s *Spec) { s.Kind = "shell" }), UnsupportedKind},
		"no artifacts":      {mut(func(s *Spec) { s.Artifacts = nil }), InvalidRequest},
		"two environments":  {mut(func(s *Spec) { s.Artifacts = append(s.Artifacts, s.Artifacts[0]) }), InvalidRequest},
		"bad artifact kind": {mut(func(s *Spec) { s.Artifacts[0].Kind = "../etc" }), InvalidRequest},
		"path as id":        {mut(func(s *Spec) { s.Artifacts[0].ID = "../../x" }), InvalidRequest},
		"bad file digest":   {mut(func(s *Spec) { s.Artifacts[0].Files["dev.tasks.jsonl"] = "abc" }), InvalidRequest},
		"no file digests":   {mut(func(s *Spec) { s.Artifacts[0].Files = nil }), InvalidRequest},
		"deadline too long": {mut(func(s *Spec) { s.Limits.DeadlineSeconds = 99999 }), InvalidRequest},
		"negative deadline": {mut(func(s *Spec) { s.Limits.DeadlineSeconds = -1 }), InvalidRequest},
		"inputs not object": {mut(func(s *Spec) { s.Inputs = json.RawMessage(`[]`) }), InvalidRequest},
		"inputs null":       {mut(func(s *Spec) { s.Inputs = json.RawMessage(`null`) }), InvalidRequest},
		"unapproved trial": {mut(func(s *Spec) {
			s.Inputs = json.RawMessage(`{"expected_dev_sha256":"` + devDigest + `","mode":"labels","approved":false}`)
		}), InvalidRequest},
		"unknown trial input": {mut(func(s *Spec) {
			s.Inputs = json.RawMessage(`{"expected_dev_sha256":"` + devDigest + `","mode":"labels","approved":true,"provider":"x"}`)
		}), InvalidRequest},
		"bad mode": {mut(func(s *Spec) {
			s.Inputs = json.RawMessage(`{"expected_dev_sha256":"` + devDigest + `","mode":"all","approved":true}`)
		}), InvalidRequest},
		"harbor no tasks": {func() Spec {
			s := harborSpec()
			s.Inputs = json.RawMessage(`{"split":"dev","task_ids":[]}`)
			return s
		}(), InvalidRequest},
		"harbor duplicate task": {func() Spec {
			s := harborSpec()
			s.Inputs = json.RawMessage(`{"split":"dev","task_ids":["a","a"]}`)
			return s
		}(), InvalidRequest},
		"harbor eleven tasks": {func() Spec {
			s := harborSpec()
			s.Inputs = json.RawMessage(`{"split":"dev","task_ids":["1","2","3","4","5","6","7","8","9","10","11"]}`)
			return s
		}(), InvalidRequest},
		"harbor bad split": {func() Spec {
			s := harborSpec()
			s.Inputs = json.RawMessage(`{"split":"all","task_ids":["a"]}`)
			return s
		}(), InvalidRequest},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			err := c.spec.Validate()
			if c.code == "" {
				if err != nil {
					t.Fatal(err)
				}
				return
			}
			wantCode(t, err, c.code)
		})
	}
}

func TestInvalidSpecNeverStartsAWorker(t *testing.T) {
	h := newHarness(t, `touch "$OUT/ran"`)
	s := cpuSpec()
	s.Artifacts[0].ID = "nope"
	_, err := h.run(s)
	wantCode(t, err, InvalidRequest)
	if _, err := os.Stat(filepath.Join(h.out, "ran")); !os.IsNotExist(err) {
		t.Error("the worker ran")
	}
}

func TestParseSpecIsStrict(t *testing.T) {
	good, _ := json.Marshal(cpuSpec())
	if _, err := ParseSpec(good); err != nil {
		t.Fatal(err)
	}
	for name, payload := range map[string]string{
		"not JSON":      `nope`,
		"unknown field": strings.Replace(string(good), `"kind"`, `"data_dir":"/etc","kind"`, 1),
		"trailing data": string(good) + `{}`,
		"trailing text": string(good) + ` junk`,
		"empty":         ``,
	} {
		t.Run(name, func(t *testing.T) {
			_, err := ParseSpec([]byte(payload))
			wantCode(t, err, InvalidRequest)
		})
	}
}

func TestAdapterNeedsConfiguration(t *testing.T) {
	for name, edit := range map[string]func(*Adapter){
		"relative data dir": func(a *Adapter) { a.DataDir = "relative/path" },
		"no tenant":         func(a *Adapter) { a.Tenant = "" },
		"no schema":         func(a *Adapter) { a.Schema = "" },
		"invalid schema":    func(a *Adapter) { a.Schema = "public" },
		"schema injection":  func(a *Adapter) { a.Schema = "home; drop schema home" },
	} {
		t.Run(name, func(t *testing.T) {
			h := newHarness(t, `touch "$OUT/ran"`)
			edit(h.a)
			_, err := h.run(cpuSpec())
			wantCode(t, err, Internal)
			if _, err := os.Stat(filepath.Join(h.out, "ran")); !os.IsNotExist(err) {
				t.Error("the worker ran")
			}
		})
	}
}

// The schema is the adapter's, whatever the caller put in Env.
func TestSchemaCannotBeOverriddenThroughEnv(t *testing.T) {
	h := newHarness(t, `env > "$OUT/env"; `+emit(resultLine(cpuResult)))
	h.a.Env["FARADAY_DATABASE_SCHEMA"] = "home"
	if _, err := h.run(cpuSpec()); err != nil {
		t.Fatal(err)
	}
	env, _ := os.ReadFile(filepath.Join(h.out, "env"))
	if !strings.Contains(string(env), "FARADAY_DATABASE_SCHEMA=ws_0123456789abcdef\n") || strings.Contains(string(env), "SCHEMA=home") {
		t.Errorf("worker environment:\n%s", env)
	}
}
