# Go-to-Python execution contract

Go owns jobs, leases and artifacts. Some work still lives in Python: CPU training
trials and Harbor environment checks today, managed training next (FAR-78). This
contract is how the Go operator runs that work. It is version 1.

One job is one short-lived worker process. Go starts it, reads a stream of events,
and decides what the job's outcome is. The worker is treated like a network peer:
its output is parsed strictly and bounded, and nothing it says reaches the jobs table
unless it is a well-formed result for the job's kind.

Code: `backend/internal/pyexec` (Go) and `src/faraday_compute/exec_worker.py` (Python).

## Job payload

Jobs of kind `python.cpu_trial` and `python.harbor_check` carry a `Spec`. It names
what to run and on what; it has no paths, credentials or job identity.

```json
{
  "v": 1,
  "kind": "cpu_trial",
  "artifacts": [
    {"kind": "environments", "id": "<64 hex>", "files": {"dev.tasks.jsonl": "<64 hex>", "...": "..."}}
  ],
  "inputs": {"expected_dev_sha256": "<64 hex>", "mode": "labels", "approved": true},
  "limits": {"deadline_seconds": 300}
}
```

- `v` is the contract version. Any other value is refused (`unsupported_contract`).
  Adding, renaming or removing a field means a new version: unknown fields are errors.
- **Artifact references** name a stored artifact by kind and id, and carry the digest of
  every file it must have. The worker opens the artifact through the store (which
  re-hashes it) and compares the manifest's file digests with the reference before it
  reads anything else. An artifact that changed since the job was planned fails with
  `artifact_mismatch`; one that is gone fails with `artifact_missing`. Exactly one
  `environments` artifact is required, at most eight artifacts in all.
- **Inputs** are per kind and validated twice, by Go before a process is started and by
  the Python models afterwards:
  - `cpu_trial`: `expected_dev_sha256`, `mode` (`records` or `labels`), `approved: true`,
    optional `include_examples` and `probe`. These are `cpu_trial.TrialRequest`.
  - `harbor_check`: `split` (`train`, `dev`, `test`) and `task_ids` (1 to 10, distinct).
- **Limits**: `deadline_seconds`, 1 to 3600, default 300. It is a wall-clock limit on the
  whole worker.

The adapter, not the payload, supplies the data directory, tenant and workspace database
schema (operator configuration, required), and the job's id, generation and attempt (from
the claim). The schema is the one the jobs live in: the worker checks source approval
there, and a withdrawal recorded in another workspace's schema would go unseen. A payload
cannot point a worker at another directory.

## Starting a worker

```
python3 -m faraday_compute.exec_worker --workdir <fresh 0700 temp dir>
```

The adapter writes `<workdir>/request.json` (mode 0600): the spec plus `job_id`,
`generation`, `attempt`, `tenant` and `data_dir`. The worker reads only that file.

- The environment is clean. Only `PATH`, `TMPDIR`, `LANG` and `SYSTEMROOT` are inherited,
  plus what the adapter adds (database URL, `PYTHONPATH`). Provider and cloud credentials
  never reach a worker. `HOME` and the XDG directories are inside the work directory;
  telemetry and Hugging Face network access are off.
- The host's cloud-only placement policy (the `FARADAY_CLOUD_ONLY` flag or the marker file
  under the account's home, which an unreadable path also counts as) is carried into the
  worker as `FARADAY_CLOUD_ONLY=1`, because the worker's own `HOME` and environment are
  scrubbed. A `cpu_trial` on such a host fails `input_rejected`.
- The worker runs in its own process group. The work directory is removed after the run.
- The worker's stdout is the event stream. The worker moves everything libraries write to
  stdout onto stderr, so a stray `print` cannot corrupt it. Stderr is kept (last 4 KiB) and
  logged on failure, but never put into an error or the jobs table: it can hold customer data.

## Events

One JSON object per line, UTF-8, at most 4 MiB. Every event has `"v": 1` and a `type`.
The stream is zero or more `progress` events followed by exactly one terminal event
(`result` or `failure`), then nothing.

```json
{"v":1,"type":"progress","seq":1,"stage":"verify_artifacts","completed":0,"total":3,"message":"..."}
{"v":1,"type":"result","result":{ ... }}
{"v":1,"type":"failure","code":"input_rejected","message":"Development examples changed. Check the dataset again."}
```

**Progress**: `seq` starts at 1 and rises by one; `stage` matches `[a-z][a-z0-9_]{0,63}`;
`0 <= completed <= total`, `total >= 1`, and `completed` never decreases; `message` is
optional, at most 200 characters. Progress is coarse today (verify, run, finish). A
progress callback must not block. It is not stored in the jobs table yet; FAR-78 decides
where it goes.

**Result**: checked against the kind before Go accepts it, then compacted.

- `cpu_trial`: `dataset_id` and `dev_sha256` are digests, and `dev_sha256` and `mode` are
  the ones requested; `method` fits the mode; `provider_requests` is 0 and `retained` is
  false (this is what keeps a CPU trial private). A scored result has whole-number counts,
  `p95_ms >= p50_ms`, and `baseline.correct + fixed - regressed == candidate.correct`. A
  probe result has `prediction.baseline` and `prediction.candidate` instead of scores.
  Optional keys (`examples`, `labels`, `rule`, `validation`, `practice`) pass through.
- `harbor_check`: `task_ids` and `split` are those requested, `trials` has one entry per
  task in order, `passed` equals the conjunction of the trials, `model_requests` is 0 and
  `checked` equals the number of tasks.

**Failure**: `code` is one of the worker codes below; `message` is at most 500 characters
and must not contain customer data.

## Authorization

Digests prove the files are unchanged; they do not prove the data is still approved.
Before it runs, and again before it sends a result, the worker re-reads the environment,
compares its file digests with the reference, and asks `SourceEligibility` whether the
source is still usable (a withdrawn upload, or traces that were withdrawn or expired,
block it). A source that was withdrawn while the job ran leaves no result: the job fails
`input_rejected`. If the database cannot be reached, whether at start-up or during the check, the failure
is `runtime_unavailable`, which is retried. Whether this workspace may train on a dataset at all (the managed
profile and upload policy that `cpu_trial.permitted` reads) depends on operator state the
worker does not have, so the Go caller decides that before it enqueues the job.

## Failure codes

| Code | Reported by | Meaning | Retry |
| --- | --- | --- | --- |
| `invalid_request` | worker | The request or an input is malformed | no |
| `unsupported_contract` | worker | The version is not 1 | no |
| `unsupported_kind` | worker | Unknown job kind | no |
| `artifact_missing` | worker | A referenced artifact does not exist | no |
| `artifact_mismatch` | worker | An artifact is invalid or its files changed | no |
| `input_rejected` | worker | The inputs are well formed but refused (stale dev split, approval withdrawn, task not in the split) | no |
| `runtime_unavailable` | worker or Go | The runtime is missing: Harbor not installed, or the worker could not start | yes |
| `canceled` | worker or Go | The job was canceled | no |
| `internal` | worker | Unexpected error; the type name is in the message, the text only on stderr | no |
| `timeout` | Go only | The deadline passed | no |
| `worker_crashed` | Go only | The process died without a terminal event | yes |
| `malformed_output` | Go only | The output broke the grammar or the result failed validation | no |

A worker that reports `timeout`, `worker_crashed` or `malformed_output` is itself
malformed. The job handler marks every non-retryable code `jobs.Permanent`, so a job
fails once instead of burning its attempts; retryable codes use the job's backoff and
attempts. A job whose cancel was requested ends `canceled` whatever the cause.

## Cancellation

The Go runner stops a handler's context on a cancel request (seen at the next
heartbeat), a lost lease, a drain, or the deadline. The adapter then sends SIGTERM to the
worker's process group, waits the grace period (5 s), and sends SIGKILL. Whatever is left
in the group after the leader exits is killed too. The worker turns SIGTERM into a
`canceled` failure event and exits 1.

A context that ends before a terminal event is accepted makes the run `canceled` (or
`timeout`) and it unwraps to the context's cause, so `jobs.StopCause` logic still works. A
terminal event that arrives after the context ended is the worker answering SIGTERM, not an
outcome, so the stop reason still decides (a worker's own `canceled` failure does not turn a
deadline into a cancel). A terminal event that was already accepted wins over a later
cancel, except that a worker
which reports a result and then does not exit cleanly within the grace period is
`malformed_output`: a result is only trusted from a worker that finished.

## Malformed output

Each of these is `malformed_output`, stops the worker immediately and produces no result:
a line that is not a JSON object, has an unknown field, has trailing data (more JSON or any
other text after the object) or invalid UTF-8,
is empty, is over the line limit or is cut off at the end of the stream; a wrong or missing
`v`; an unknown event type; progress with a skipped, repeated or reversed `seq`, a bad
stage, or `completed` outside `0..total` or decreasing; any event after the terminal event;
two terminal events; a result that does not pass its kind's checks; a failure with a
reserved or unknown code; a worker that exits 0 with no terminal event; a worker that
reports a result and then exits non-zero. A worker that exits non-zero without any terminal
event is `worker_crashed`.

## Running it

```go
adapter := &pyexec.Adapter{
    DataDir: "/var/lib/faraday", Tenant: "demo", Schema: "home", // the jobs store's schema
    Env: map[string]string{"FARADAY_DATABASE_URL": url, "PYTHONPATH": "/app/src"},
}
runner := &jobs.Runner{Store: store, Worker: name, Handlers: adapter.Handlers()}
```

`Handlers()` registers `python.cpu_trial` and `python.harbor_check`. The handler returns the
validated result as the job's result. Publishing side effects belongs in `Outcome.Commit`
(FAR-78), which runs in the transaction that finishes the job, so a retried claim cannot
publish twice.

## Tests

- `go test ./internal/pyexec` (from `backend`): the grammar, malformed output, crashes,
  cancel and deadline against scripted workers; with `FARADAY_TEST_DATABASE_URL` set and the
  Python environment synced (`uv sync --python 3.12 --locked --extra harbor`), also a CPU
  trial and a Harbor check on real fixtures built by `scripts/exec_fixture.py`, every
  worker-side failure code, cancel of a running Harbor job, and jobs run through
  `jobs.Runner` (success, immediate failure on bad output, retried crash, cancel of a
  running job).
- `uv run pytest tests/test_exec_worker.py`: the worker alone, including that a CPU trial
  through the contract equals `cpu_trial.run` in process.

## Not in version 1

- Progress is not persisted; the jobs table has no progress column.
- `cpu_trial` runs one environment. Training revisions (`previous`, additions, fresh
  checks) and reviewed-upload practice runs stay in process until their routes move.
- Managed training and checkpoint publication (FAR-78) will add kinds and likely a
  streaming artifact output; the version number is how they will be introduced.
- Linux and macOS only: the adapter uses process groups.
