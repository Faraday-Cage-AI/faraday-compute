# Go operator

Run `go run ./cmd/operator` or `go test -race ./...` from this directory.
Build with `docker build -t faraday-operator .`. The server exposes probes,
sessions, workspace administration, trace ingestion (`POST /v1/traces`,
`POST /v1/trace-outcomes`), trace list and detail, and trace and inference
credential management. The Python operator still serves production traffic.

- `PORT` defaults to 8080 and must be between 1 and 65535.
- `FARADAY_DRAIN_DELAY` defaults to `5s` and can be zero.
- `FARADAY_SHUTDOWN_TIMEOUT` defaults to `30s` and must be positive.

On SIGTERM or SIGINT, readiness (`/healthz`, `/readyz`) and new work return
503 while `/livez` stays healthy. After the drain delay the listener closes
and active requests have up to the shutdown timeout to finish. Allow more
than the sum of both durations before forcing termination.

Each request gets a fresh `X-Faraday-Request-ID`. Match it to `request_id`
in the JSON logs on stdout.

Set `FARADAY_API_TOKEN` or `FARADAY_API_TOKEN_FILE` (at least 32 characters)
when using a database. Configured servers authenticate `/healthz` and
`/livez`. The Go readiness probe `/readyz` stays public. Set `FARADAY_TENANT`
to match the Python installation (default `demo`). For company sign-in, set
`FARADAY_ACCESS_TEAM`, `FARADAY_ACCESS_AUDIENCE`, `FARADAY_ACCESS_EMAILS` and
`FARADAY_STUDIO_ORIGIN` together. Startup initializes the home directory and configured administrators
without restoring removed memberships. Manage workspaces and invitations at
`/v1/workspaces`. Unprefixed credential routes use `FARADAY_DATABASE_SCHEMA`
(default `home`). Named workspace requests use `/w/ws-<id>/v1/...` and resolve
their schema independently through the directory.

Issue, list, inspect and revoke credentials at `/v1/trace-credentials` and
`/v1/inference/credentials`. Issuance returns a bearer secret once. Reusing the
request ID returns 409. Home-only chat grants at `/v1/inference/credentials/members`
bind to company identity and never return a secret.


Review a trace at `/v1/traces/{id}/review`, withdraw it at `/revoke`, and
check where it is used at `/impact`. `POST /v1/traces/exports` snapshots
approved traces and `GET /v1/traces/exports/{id}` downloads the ZIP, recording the
authorization in the same transaction. Both verify every trace again, so a
withdrawn or expired trace blocks the download. `/v1/traces/retention` reports
cleanup, `/retention/check` runs one batch, and a goroutine per workspace
sweeps every 60 seconds (0.25 seconds while a backlog remains), like the Python
worker. Request bodies are checked field by field and fail with the same 422
responses as Python, which need `schema_fields.go` to name the fields FastAPI
would report. Run `uv run python scripts/operator_inventory.py --write` from
the repository root against a migrated scratch database to regenerate the
[inventory](../docs/operator-inventory.md) and Go fields together.

The impact route reads the audit trail, exports, drafts, plans and download
authorizations. Environment packages and managed runs live in artifact storage
and the run journal, which Go does not read yet, so it adds the error
"Environments and managed runs are not inspected by this operator yet." whenever
either could hold work built from the trace. A `json_match` approval whose
expected answer is not valid JSON returns 422 without Python's parser message.

Artifact storage and dataset uploads live under `FARADAY_DATA_DIR` (default
`.faraday`, like Python's `data_dir`). Go reads and writes the same
content-addressed layout as `source_data.SourceStore`:
`<data dir>/<tenant>/sources/<snapshots|datasets|environments>/<sha256>/` holds
`manifest.json` and the files it lists, and a child workspace keeps its tenant
under `<data dir>/workspaces/<id>`. Either operator can read what the other
wrote; the same input gives the same identifier. Go serves
`POST /v1/data/imports` (JSONL or CSV text, at most 2 MiB), `GET
/v1/data/artifacts/{kind}/{id}`, `GET .../files/{name}` (which records the
download authorization in the same transaction, and answers ranges and
validators like Starlette's `FileResponse`) and `GET
/v1/data/snapshots/{id}/preview`. Names are checked before any path is built,
manifests and files are re-hashed on every read, and symbolic links and special
files are refused. A write goes to a hidden `.pending-*` directory, with the
manifest last, and is renamed into place, so a failed or interrupted upload
leaves no artifact and removes its directory. A crash in the middle can still
leave a `.pending-*` directory, as in Python; nothing sweeps them.

Go also builds datasets: `POST /v1/data/datasets` maps imported snapshots to
input, target, group and optional rejected fields, splits the entities into
train, dev and test with `sha256(seed + NUL + group)` and the fixed fractions,
and writes the same content-addressed dataset as `SourceStore.build`. Omit
`split_seed` and it searches for a seed that fills every split, as Python does;
a given seed is fixed. The identifier covers the spec, sources, counts, every
file and the lineage that names each case's split, so equal identifiers mean
equal splits. A build writes the artifact and no database row, plan or job.
`testdata/dataset_cases.json` holds 379 builds that Python's own `SourceStore`
made from fixed synthetic records (regenerate with
`testdata/gen_dataset_cases.py`), and `TestDatasetBuildsMatchPython` rebuilds
each in Go and compares identifiers, counts, file digests and error text.
Request validation follows `DatasetSpec`, including pydantic's lax float
parsing and its application-written messages (`safeMessages` in
`trace_body.go`). Unsupported fields are reported in alphabetical order, not
request order, and a body over 1 MiB reports invalid JSON.

Still on Python: `GET /v1/data/workspace`, reviewed uploads, synthetic examples
and record practice, training variants, follow-up replies, CPU trials and
revisions, dataset withdrawal and impact, the demo, learning drafts
(`/v1/training-drafts`) and everything that plans or starts a job. These need
the managed profile, a model, or Python's `random` module, and belong with the
Go-to-Python execution contract (FAR-77). Source eligibility follows
Python, including the trace-aware check for an environment built from the inbox:
every linked trace must still be approved, unexpired and not comparison evidence,
and the stored snapshot must match what those traces export today. The artifact
view, saved-model reads and `GET .../files/{name}` use it; a download of
trace-derived data also records an `artifact_download_authorized` event on every
linked trace, as Python does. Known deviations: lone surrogates and floats that overflow
in an uploaded record fail with a different 422 message, CPython's
`RecursionError` on deeply nested JSON is not reproduced, and conditional or
range requests with unusual headers follow `net/http`. JSON and CSV error text
is checked against CPython with fixtures from
`cmd/operator/testdata/gen_python_cases.py`.

Saved model weights are served from the same operator. Go reads the run journal
(`managed_runs`) and the stored compute profile (`managed_profiles`) with the
digest checks Python applies, and serves `GET /v1/managed-runs/{id}/artifact`,
`/adapter`, `/adapter/{file}` and `/files/{path}`. Every read checks source
approval again (`artifact_access`), reads the training receipt, and re-hashes the
adapter pair and, for the full export, the merged snapshot against it; a changed,
missing, extra or linked file is a 422 before any byte is sent. A download hashes
the file once more, records the authorization in the transaction that rechecks
approval, and rechecks approval after every 1 MiB chunk; if approval is withdrawn
the connection is cut. A serving session exports its parent's saved weights, as in
Python. Run records are never written by Go. Deviations: the receipt's `training`
evidence is matched to the run's binding but not re-validated field by field, and
a training receipt that is not valid UTF-8 reports a generic 422 message.

`GET /v1/managed-runs/{run}/shares` and `GET /v1/checkpoint-grants/{grant}/history`
(home workspace, signed-in administrators) read the grant tables.
`POST /v1/managed-runs/{run}/shares` creates a grant and
`DELETE /v1/checkpoint-grants/{grant}` revokes one (FAR-92, partial). Both repeat
every check in the transaction that writes: the signer's current administrator
membership, the recipient workspace's administrator, release state, source consent
for the recipient, the 30 day expiry limit and the artifact digest. A grant that
spends money (`evaluate` or `serve` with an allowance) is refused unless the
original and active profiles match, as in Python. A revoke is final, writes one
event, and asks a running shared session to stop. Neither route takes a hold or
starts compute.

## Saved checkpoints published by Go (FAR-92, partial)

A run the Go controller trains has no row in the Python run journal
(`managed_runs`). It lives in `run_orders`, `run_checkpoints`,
`checkpoint_evaluations` and `checkpoint_promotions`. The Go operator reads those
tables natively instead of copying them into the journal:

- `GET /v1/trained-models` and `GET /v1/trained-models/{id}` list and describe
  them, with the Python filters, cursor paging and source-approval check.
  A checkpoint is `released` only when its run finished and cleaned up, it is a
  language model, and its newest evaluation passed and is the one it was promoted
  on. A later failing evaluation withdraws the release.
- Grant creation accepts such a checkpoint and applies the same release and consent
  rules as it does to a journal run. A run of another workspace is never revealed.

- `GET /v1/trained-models/{id}/compare/{candidate}`, `/comparisons?candidate=...`
  (2 to 9 candidates) and `/compare/base` compare recorded scores, with
  `latest`, `include_compute`, `include_charges` and `include_settings` as in
  Python. Nothing starts a provider or takes a hold. The core rules are
  `evaluation.Compare`; the scores come from `checkpoint_evaluations`, which
  checks every stored report on read. Deviations from Python, which reads
  serving-session receipts: the original score is the evaluation the checkpoint
  was promoted on (otherwise its first), and `latest` is its newest; the grader
  is identified by its metric; serving charges and per-correct costs are null
  because no cost is recorded; `settings` is null even when asked for because the
  input limits are not recorded; `/compare/base` has no `comparison` because a
  base model's score is not recorded; and `/compare/{candidate}/matched` answers
  409 because the matched private test is not ported.

Not ported yet: journal (Python) runs in the Go inventory and comparisons, the
matched private test, `recheck` and `serve` quotes and starts, the
`/v1/shared-checkpoints/{grant}` session routes, and a serving role in the compute
layer. The existing artifact, adapter and export reads still read only the
journal, so they do not see a Go-created checkpoint. These stay on Python (or
unrouted) until they are ported, and a Go-created grant cannot yet be used to
start a shared session.

`GET /v1/managed-runs/{id}/adapter-review` stays on Python; it needs the base
model's layout.

Authorization runs before dispatch. When adding handlers, check their own
resource permissions and recheck grants in the transaction that consumes
capacity. Model dispatch for the endpoint kinds listed under
[Inference routing](#inference-routing-streaming-and-metering) still runs in Python.

For SDK and Studio testing, route `POST /v1/traces`, `POST /v1/trace-outcomes`,
authenticated `GET /v1/traces` and `GET /v1/traces/{uuid}` to Go. Go reproduces
Python's stored trace body byte for byte (ASCII-escaped `json.dumps`), its digests,
redaction, 413/422/409/429 responses and credential accounting; a retry that
replays a stored record returns the original receipt without charging the
credential again. Go has no startup writer for the trace owner table, so it
claims `trace_owner` on the first write and rejects a different tenant.
Known deviations: JSON strings holding lone surrogates and non-finite numbers
are rejected, and Unicode word boundaries in redaction follow Go's tables. Keep the other Studio reads, including
`/v1/traces/retention`, on Python against the same database. Both trace
reads run retention cleanup under the workspace writer lock.

When configured with `FARADAY_DATABASE_URL` or `FARADAY_DATABASE_URL_FILE`,
the operator checks migration versions and review cleanup triggers before
listening. With neither set, it can still serve probes. Use the existing
`faraday db migrate` owner command for upgrades. Keep
`internal/database/ready.sql` in sync with the Python migrations and
`review_cleanup_ready`. See [database setup](../docs/database.md).

Use `DB.Read` and `DB.Write` with an authorized schema name. Writes acquire
the same transaction lock as Python before the callback runs. Keep all
queries inside that callback. The pool defaults to 10 connections and accepts
`FARADAY_DATABASE_POOL_SIZE`.

For the upgrade and concurrency test, activate the repository Python
environment and set `FARADAY_TEST_DATABASE_URL` to a disposable PostgreSQL 17
instance before running `go test -race ./...` here. The fixture creates and
drops a database and the Python migrator can create a cluster-wide group role.

## Budgets and usage accounting

`internal/budget` ports `inference_budget.py` and `workspace_budget.py`; the
routes are in `cmd/operator/budgets.go`. Go serves `POST/GET /v1/inference/budgets`,
`GET /v1/inference/budgets/{name}` with `/events`, `/holds` and `/state`,
`POST /v1/inference/requests/{uuid}/charge`, and `GET/POST /v1/workspace-budget`
with `/notice` and `/preview`. Money is integer microdollars; JSON carries
Python's `str(Decimal)` text, and the stored config digest is reproduced exactly.

- **Holds.** Admission runs inside `DB.Write`, so every writer in a workspace
  serializes on the schema lock and concurrent reservations add up. A hold is
  never released on a token estimate. Only a charge that carries
  `expected_revision` and `evidence_ref` settles it.
- **Duplicate and stale settlement.** A second settlement of the same revision
  gets 409 "Charge revision changed" and changes nothing. A pending request
  cannot be settled. A charge above the reservation, or one that pushes the
  budget over its limit, pauses the budget. Resume is blocked until overruns
  are reconciled.
- **Daily index.** A writer checks that `inference_budget_days` is complete and
  rebuilds it from receipts when it is not. Reads fall back to receipts, so a
  partial index never creates headroom.

Still on Python:
`/v1/workspace-budget/{storage,compute-holds,request-holds,aws-billing,email}`,
`/v1/managed-runs/budget-sessions`, `/v1/managed-runs/inference-budget`, and the
Stripe billing routes. Known deviations: `GET /v1/workspace-budget` omits the
`compute_profile` overlay (it needs the managed profile, which Go does not read yet; FAR-78 did not
port it), so a save with a non-null `expected_profile_sha256` returns 409; USD strings with underscores, which
Python accepts, get 422.

Tests need `FARADAY_TEST_DATABASE_URL` and the Python environment on `PATH`
(they run real Python against the same database). Regenerate
`internal/budget/testdata/python_budget_cases.json` with `gen_python_cases.py`
there, and `cmd/operator/testdata/budget_validation.json` with
`gen_budget_validation.py`.

## Inference routing, streaming and metering

`cmd/operator/inference_*.go` ports `InferenceService`, `HTTPCompleter`,
`completion_stream.py`, the application-credential and alias checks and the
queue wait (FAR-76). Go serves:

- `POST /v1/chat/completions`, with and without `stream`, for direct HTTP
  endpoints and for model names that point at one; operator tokens, signed-in
  members and application credentials; `Idempotency-Key`,
  `X-Faraday-Alias-Digest`, `X-Faraday-Queue-Seconds`; and a caller's own
  provider key (`X-Faraday-Provider`, `X-Faraday-Provider-Key`, non-streaming
  only, canonical OpenAI and Anthropic endpoints only).
- `GET /v1/inference/endpoints`, `GET /v1/inference/endpoints/{name}`,
  `POST /v1/inference/endpoints/{name}/budget`, `GET /v1/inference/requests` and
  `GET /v1/inference/requests/{id}` (an application credential reads only its
  own request, as a receipt).

- `/v1/inference/aliases` supports listing, creation, detail, events, state,
  promotion and rollback. Operators can preview and apply releases, inspect
  status, run shadow checks and review live requests under `/{name}/rollout`.
  Each approval is single-use. After an interrupted apply, look up the attempt
  by ID in rollout status before submitting a new proposal.
- Staged releases require registered HTTP endpoints whose `model_revision`
  pins the Go checkpoint artifact SHA-256. Both checkpoints must have a current
  promotion in the budget project, matching training and test datasets, metric,
  policy, request limits and reserve. Registration is the deployment trust
  boundary. Go does not attest a remote HTTP server's loaded weights or lease.
  Shadow checks are explicit paid requests. Ordinary traffic follows stable
  UUID cohorts at 0%, 10%, 50% and 100%. Advance again to finalize or roll
  back to the original baseline. Each stage uses fresh observations.

Outside the Go gateway: `GET /v1/models`,
setups, monitors, readiness and recovery, batches and coalescing. Calls the Go
operator cannot serve are refused with 501 `python_only` **before anything is
reserved**: AWS and SageMaker endpoints, managed GPU endpoints, endpoints with a
trace policy. Alias mutations reject these unsupported destinations.

How a hold is kept:

- **Admission is one transaction.** Endpoint and budget checks, the monthly
  funds check, the budget reservation, the application allowance and the
  `pending` request row commit together under the workspace writer lock. A
  refusal leaves nothing behind, so a refused call never needs a release.
- **A request settles once.** Settlement is `UPDATE ... WHERE status='pending'`
  in a transaction that also writes the token estimate, so a second settlement
  gets 409 and changes nothing. A hold is not released by a token estimate; only
  a reviewed charge (`POST /v1/inference/requests/{id}/charge`) does. A failed
  or interrupted call keeps its hold because its usage is unknown.
- **A caller cannot cancel accounting.** Dispatch and settlement run on a context
  detached from the connection. A disconnect during a stream stops the provider
  read and settles the request as `interrupted` (`client_disconnected`); a stream
  that outlives `timeout_seconds` settles `interrupted` (`stream_timeout`); a
  malformed, truncated or tool-calling stream settles `failed`
  (`stream_invalid_response`). A stream that finished validly stays `completed`
  even if the client leaves afterwards.
- **No retry.** A provider is called at most once per request. Only refusals
  that happen before dispatch (`endpoint_busy`, `budget_busy`) are retried by the
  `X-Faraday-Queue-Seconds` wait, and the wait is bounded per process (32 waiting
  calls, 2 per caller).
- **One runner per request ID.** A session advisory lock on
  `faraday:{schema}:inference:{id}` is held from admission to settlement, the
  same key Python uses, so recovery in either operator can tell a live runner
  from an abandoned request.
- **Streams.** At most eight per process. Events go through a bounded queue
  (32); an idle stream sends `: waiting` every ten seconds; the closing error
  event replaces the oldest queued event if the reader is slow.

Known deviations from Python: the upstream timeout bounds the whole exchange
instead of each socket operation; the destination is dialed directly without
proxy, redirect or keep-alive, as in Python, but DNS and connect failures report
`URLError` for every cause; a server shutdown mid-stream reports
`client_disconnected`; and `lookup` reports a damaged credential record as 401
rather than 403.

`inference_test.go` runs the whole path against a scripted upstream (provider
errors, timeouts, malformed and truncated streams, disconnects, concurrency
limits, every hold settling once). `inference_parity_test.go` compares chat
validation and token cost with tables recorded from Python; regenerate them with
`.venv/bin/python backend/cmd/operator/testdata/gen_inference_cases.py`.
`tests/operator_contract.py` also sends the same chat, stream, read, credential
and budget-binding requests to FastAPI and Go against a fake provider and
compares responses, the provider's view of the request and every database row.

## Python–Go contract tests

From the repository root, with Go, uv and a disposable Postgres admin connection
that can create databases, run the same check as the go-operator CI job:

```sh
FARADAY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres \
  uv run --locked --dev pytest -q tests/operator_contract.py
```

Use a numeric host so the Python fixture does not append libpq's hostaddr
option to the Go connection string. The explicit filename keeps Go optional
for the normal Python suite.

Each side gets a separate copy of the migrated database and a seeded artifact
directory. The driver sends the same authenticated request to FastAPI and the
Go handler on loopback. It compares status, repeated headers, parsed JSON
(including errors) or raw bytes, and the rows and files added or removed
during each request. Rows retain duplicate counts. Files use relative paths
and SHA-256. Startup writes, sequences and filesystem metadata are outside
the comparison. For self-inspection and revocation, the driver checks generated timestamps
against the request interval before comparing the other fields exactly.

Date and Server vary by transport. Content-Length can differ with JSON
whitespace. Go generates a request ID, checked separately as 32 lowercase
hex digits. Only the draining health probe gets two extra Go headers, checked
for exact values before comparison (Retry-After 5 and X-Faraday-Request-Accepted
false).

`test_saved_model_downloads` saves models through Python, copies the run and profile
tables to the Go database, and compares every manifest and download, including
damaged, extra, missing and linked files, a changed source, a tampered record and
profile, and a transfer cut off when approval is withdrawn. `test_checkpoint_share_reads`
seeds grants and events directly and compares both pages of each listing, bad
cursors and who may look.

Coverage includes probes, operator sessions, signed company assertions,
origin and role checks, scoped access, wrong workspaces and revocation. The trace
review test copies traces made by Python into the Go database, then sends the
same malformed, stale, approving, withdrawing, exporting, downloading, impact and
retention requests to both. It compares responses, ZIP contents and stored rows
with timestamps, and the digests that contain them, set aside.
The data test imports the same JSONL and CSV, malformed and oversized text to
both, then reads, downloads, ranges and previews each artifact, copies one
written by Python into the Go directory, damages artifacts on both sides, and
compares responses, audit rows and the files added or removed. The dataset test
builds splits from the same snapshots on both sides (mappings, fractions, seeds,
JSON targets, rejected answers, overlapping prompts, mixed boundaries, withdrawn
and damaged snapshots, and every request validation failure) and checks that a
build adds files and nothing else. ETag and
Last-Modified are compared only for files copied with their modification time.

## Studio test across both operators

`packages/studio/e2e/trace-review-go.e2e.ts` ingests a trace through Python, then
drives Studio to review, export and withdraw it while the trace routes go to Go
on the same database. Python reads back what Go wrote. Run it from
`packages/studio` after `npm run build`, with a migrated database:

```sh
FARADAY_E2E_GO=1 FARADAY_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres \
  npx playwright test e2e/trace-review-go.e2e.ts
```

CI sets `FARADAY_E2E_GO` for the whole Studio suite. The test skips without
`FARADAY_E2E_GO_URL`.
Trace cases cover pagination, integrity failures, provenance, outcome and export
lineage, expiration, and workspace isolation. Ingestion cases send the same
requests to both servers and compare responses, stored rows and credential
counters: retries, duplicate IDs, conflicts, scoped credentials, concurrent
replays, a field-by-field fuzz of malformed values, and the real Python
`TraceClient` and Node `FaradaySpanExporter` through a proxy that injects 503s,
lost replies and dropped connections. The driver verifies that denials leave storage unchanged and repeated
revocation creates no duplicate audit event.

## Durable jobs

`internal/jobs` keeps background work in the `jobs` table of each workspace
schema (migration `0007_job_claims`, which `faraday db migrate` applies; the Go
server will not start without it). Nothing serves jobs over HTTP yet, and the
operator starts no runner. The Go ports of compute discovery
(FAR-75) and the execution contract (FAR-77) register handlers on a `Runner`;
billing (FAR-74) settles synchronously and registers none.

- **Claims and leases.** `Claim` takes the oldest runnable job of the requested
  kinds and gives it a lease and a new `generation`. `Heartbeat` extends the
  lease. Times come from the database clock, so worker clock skew does not
  matter.
- **Fencing.** `Heartbeat`, `Complete`, `Fail` and `Release` only act while the
  job is running with the generation and worker that were claimed. Otherwise
  they return `ErrStaleClaim` and write nothing. An expired lease alone changes
  nothing: the next `Claim` (or `Recover`) is what hands the job over, so a
  worker that only paused can still finish if nobody has taken the job.
- **One result.** `Complete` runs its `commit` callback in the same transaction
  as the fence check and the state change. Put the writes that publish a result
  there. A job that finished never changes again, enforced by a trigger.
- **Retries.** `Fail` queues the job again after a backoff while attempts remain
  (default 3), then fails it. `Permanent` errors fail at once. A job whose
  worker died is retried the same way, and fails with `worker lease expired`
  once its attempts are spent.
- **Cancellation.** `Cancel` ends a queued job, or one whose lease ran out,
  immediately. A job with a live lease is marked, and its worker learns at the
  next heartbeat: the handler's context ends, and `Fail` records `canceled`
  rather than retrying. A result that was already produced is kept.
- **Drain.** Cancel the context given to `Runner.Run`. It stops claiming, lets
  running jobs finish for `DrainTimeout`, then cancels them and `Release`s each
  claim without spending an attempt. A handler that ignores its context keeps
  its claim until the lease expires, and `Run` returns an error saying so.

The tests in `internal/jobs` need `FARADAY_TEST_DATABASE_URL` and `python3` with
psycopg, like the database tests. They simulate worker death by expiring a
lease, retry on another worker, and then drive the dead worker's late
`Complete`, `Heartbeat`, `Fail` and `Release`, including 25 rounds where both
claimants commit at once. Exactly one commit lands, always the newer
generation.

Work that still lives in Python runs through `internal/pyexec`: one short-lived,
isolated worker per job, a versioned request, a strict stream of progress and
result events, and coded failures. See `docs/execution-contract.md`. Register
`pyexec.Adapter.Handlers()` with a `jobs.Runner` to run `python.cpu_trial` and
`python.harbor_check` jobs. Its integration tests need
`FARADAY_TEST_DATABASE_URL` and `uv sync --python 3.12 --locked --extra harbor`
(or `FARADAY_EXEC_PYTHON`), and skip without them.

## Compute discovery and provider lifecycle

`internal/compute` is the provider side of managed runs for the local,
Kubernetes and SageMaker targets: which targets can take work (catalog), whether
a customer's account is usable (connection check), and how a run's provider
resources are created and removed (provision and shutdown). Like the job queue
it has no HTTP route yet, and the operator starts no runner or provider. It
needs migration `0008_compute_operations`.

Providers are small interfaces (`KubeAPI`, `SageMakerAPI`, `Supervisor`) so the
lifecycle is tested against in-memory fakes. `Kubectl` implements `KubeAPI` with
kubectl, as Python does. There is no AWS SDK client or local process supervisor
in Go yet; until they exist the lifecycle can only be driven against fakes.

- **Catalog.** `Registry.Catalog` lists the three targets with `available`, a
  fixed `reason` and the names of the checks each one runs. A cloud-only host
  (`Policy.CloudOnly`) makes local and Kubernetes compute unavailable with the
  text Studio already shows. This is the provider part of Python's
  `/v1/managed-runs/catalog`; allowance, holds and model lists belong to run
  admission.
- **Connection check.** `Registry.Verify` reads the account and storage and
  allocates nothing. SageMaker reports `workload_identity`, `bucket_owner`,
  `bucket_region`, `public_access_block` and `encryption`; Kubernetes reports
  `network_policy`, `tenant_namespace` and `shared_volume`. Details are fixed
  codes, never provider text, because provider errors name customer resources.
  Only one check runs at a time; a second caller gets `ErrBusy`.
- **Journal.** Every resource is a row in `compute_operations`, keyed by run,
  kind and provider name (a run's ConfigMap, NetworkPolicy and Job share one
  name), written before the provider is called. The contract digest is
  stored with it, so a retry with a different contract (including a different
  deadline) is refused. A removed row never changes again.
- **No duplicate allocation.** `Manager.Provision` finds the named resource
  first. It creates only when no create is recorded, after committing
  `dispatching`. A create whose outcome is unknown (lost reply, timeout, an AWS
  error after SDK retries) is never repeated: the next attempt only looks for
  the name and otherwise waits (`ErrOutcomeUnknown`). Only a definitive refusal
  (SageMaker quota on the first try, throttling, an unreachable cluster before
  any write) clears that and allows a later create after a backoff. A recorded
  resource that disappears is `ErrMissing`, never recreated. Many workers asking
  at once make one create.
- **Ownership.** The operator stamps the run, role and contract digest on what
  it creates (Kubernetes labels and annotation, SageMaker tags) and a spec cannot
  set them, its namespace or its name. A resource with another identity is
  `ErrOwnership` and is neither adopted nor deleted. Kubernetes deletes carry a
  UID precondition and compare live objects with the contract, ignoring API
  defaulting and quantity spelling (`1Gi` equals `1024Mi`).
- **Cleanup.** `ProvisionAll` stops on a "not yet" error and keeps what exists.
  Any other failure shuts the run down and returns a `ProvisionError` that says
  whether cleanup was confirmed. `Shutdown` first records a run-level stop that
  makes `Begin` refuse every operation of the run, then marks every operation,
  so nothing new is created, even by a provision job that has not started. It then
  removes newest first, finds a resource whose create reply was lost, and
  reports done only when the provider confirms: a delete
  request alone never counts. An unconfirmed create that cannot be found stays
  held until its deadline plus `CleanupGrace`. A stop that races a create in
  flight removes what the create then makes. A resource the cluster changed
  before its receipt was recorded (admission, defaulting) is still removed.
- **Jobs.** `Handlers` registers `compute.provision` and `compute.shutdown` on a
  `jobs.Runner`. A provision job that fails for good queues its own shutdown job,
  which repeats until cleanup is confirmed. Keep the contracts, deadline
  included, in the job payload so a retry on another worker sends the same
  bytes.

Shutdown protection and usage evidence are in
[Provisioning guards, staging and checkpoint archives](#provisioning-guards-staging-and-checkpoint-archives).
Not ported here: run budgets and holds, which belong to managed-run
orchestration. The Python `/v1/cluster/*` plan driver is
marked replace in the route inventory and is not ported.

The tests in `internal/compute` need `FARADAY_TEST_DATABASE_URL` and `python3`
with psycopg, like the jobs tests. They cover lost replies, retries from a fresh
process, rejection and backoff, concurrent provisioning, a stop during a create,
foreign resources, failed provisioning with cleanup, and the same flows through
the job runner. Removing both duplicate-create guards in `Manager` and the
journal makes the duplicate-allocation tests fail.

## Managed training orchestration

`internal/runs` takes one managed training run from admission to a registered
checkpoint. `cmd/operator/managed_service.go` and `managed_lifecycle.go` serve it
over HTTP (see [Managed-run routes](#managed-run-routes)). It needs migration
`0009_managed_orchestration`.

It adds no new way to spend money or allocate compute. Money stays in
`managed_compute_holds` and `managed_events`, the tables both operators' budgets
read. The provider is only reached through `compute.Manager`.

- **Plan.** A `Plan` (project, profile, target, the cap in USD, the deadline, the
  training binding of method, dataset, base model and step limit, and the provider
  resource) is checked and sealed by its digest. The same request key and plan
  return the same run; the same key with another plan is `ErrKeyReused`.
- **Admission.** One transaction checks the monthly caps (`Monthly.RequireFunds`,
  under the workspace write lock), inserts the run, inserts the hold and queues the
  job that drives the run. All three exist or none does. A refused plan holds
  nothing. A budget now takes the project of a run in `run_orders` when there is no
  `managed_runs` row, so project caps count these holds.
- **Phases.** `queued`, `staging`, `training`, `verifying`, `artifact_ready`, and
  `stopping` to `stopped` or `failed`, plus `attention`: the phases and moves of the
  Python controller. A move names the revision it read and the job claim that owns
  the run, so a worker that lost its lease writes nothing, and a finished run never
  changes (a trigger).
- **Submission.** The training contract is derived from the stored run only (name
  `fc-<run>-training`, the deadline fixed at admission), so every retry sends the same
  bytes. `Manager.Provision` finds what an earlier attempt created. A crash between
  the provider accepting the job and the run moving to `training` is repaired by
  the next worker finding the named resource: there is one create.
- **Progress.** An optional `ProgressSource` is read while training. Progress only
  moves forward, is written without changing the revision, and is ignored when
  inconsistent.
- **Cancellation.** `Cancel` records the request and does nothing else. The driver
  moves the run to `stopping`, `Manager.Shutdown` removes what exists and confirms it,
  and only then does the run end as `stopped`. A run canceled before submission
  never reaches a provider. A resource that carries another identity sends the run
  to `attention`, hold kept; `Cancel` again, after a person fixed it, goes back to
  cleanup.
- **Finalization.** `FolderVerifier` checks `<root>/<run>/output`: the training
  receipt's own digest, its binding against the plan, its training evidence against
  the authorized inputs and step limit, and the adapter files against the digests it
  lists (links, extra files and changed files are refused). Cleanup is confirmed before
  the checkpoint exists. One transaction, the one that finishes the job, then moves the
  run to `artifact_ready`, inserts `run_checkpoints` and settles the hold.
- **Charges.** A hold is settled once, by one conditional update that names the
  revision it read, with a `charge_reconciled` event. A run that cost nothing is
  settled at the end: a local synthetic worker, or any run that never created a
  provider resource. A cloud run keeps its hold with `charge: pending_billing_evidence`
  until `Reconcile` is called with the invoice; provider-reported usage is recorded in
  the run's result but is not billing. A second settlement is `ErrSettled`.
- **Drivers.** A drive job that spent its attempts waiting on a provider leaves the
  run where it is; `Resume` queues a new one (the next `drive_epoch`, because a
  finished job's dedupe key cannot be queued again).

The tests in `internal/runs` need `FARADAY_TEST_DATABASE_URL` and `python3` with
psycopg. They run a real CPU training job (gradient descent that writes a
safetensors adapter and a training receipt) through the job runner to a registered
checkpoint, and kill the worker right after the provider accepted the job and
again just before the checkpoint is committed, for the local and a cloud-style
provider. Another worker finishes each run; the provider sees one create, the hold
is settled at most once, and the dead worker's late transition and commit are
refused. They also cover repeated and conflicting requests, project caps, a lost
create reply, cancellation before submission, during training and with a foreign
resource, failed and tampered training, the deadline, progress and `Resume`.

Not ported here: the Python trainer (the tests' worker stands in for it), an AWS
client, serving, and HTTP routes. Staging and the checkpoint archive are in
[Provisioning guards, staging and checkpoint archives](#provisioning-guards-staging-and-checkpoint-archives). Evaluating and promoting a checkpoint is `internal/evaluation`, below. The download routes still read
`managed_runs`, so a checkpoint registered by Go is not served until they read
`run_checkpoints`. Both operators' monthly workspace budget (`workspace_budget.py`
and `internal/budget`) take a Go run's project and phase from `run_orders`, so its
hold counts against the workspace and project caps whoever admits the next run.
Both admission paths count the profile's active runs, reservations and recorded
charges across the two ledgers. Python's compute holds and charge reviews also
include Go training orders bound to the tenant and saved profile. Their
`operator=go` rows carry no Python job receipt or AWS billing lookup.
Every new training hold includes a storage record, zero when archiving is off.
With an archiver, the quote shows `archive_bytes` and the separate monthly
`archive_reserve_usd`. Admission checks both caps again. Publication replaces
the reservation with the verified object size. A stop before upload releases
the reservation. An uncertain upload keeps it pending until reconciled.
For an in-flight run admitted before storage records existed, recovery checks
the original submission and reserves room before dispatch or a new upload.
It can recover an already stored checkpoint by reading and verifying it.
Unproven historical records still require review before enabling storage
pricing. Keep a single writer per workspace. Checkpoint downloads and settlement
still need the operator that created the run.

### Managed-run routes

The operator serves the training lifecycle of `/v1/managed-runs` itself, with no
Python fallback: `GET /catalog`, `POST /verify-connection`, `POST /prepare`,
`POST /` (create), `GET /{id}`, `GET /{id}/events`, `GET /{id}/metrics` and
`POST /{id}/stop`. Other `/v1/managed-runs` routes (drafts, serving, rechecks,
steps, samples, budget sessions) are not claimed and are still Python's.

`api.managed` is the controller (`managedService`): the providers
(`compute.Registry`), a function that builds the provider's document for a run
(`Resource`), an approval secret, and one orchestrator and job runner per
workspace. **An installation without one is unconfigured.** The catalog says
`available: false, reason: "Managed compute is not configured"`, and prepare,
create, verify and stop return 409 without reading or writing anything. A saved
profile alone never makes compute launchable. `startManaged` recovers every
workspace's unfinished runs (`Orchestrator.Resume`) when the operator starts and
picks up new workspaces every 30 seconds.

**Not wired in production yet.** `main` does not build a controller, because Go
has no SageMaker client, local supervisor or Kubernetes job builder yet (see
FAR-77, FAR-78). Until they exist every real installation is unconfigured, and
the lifecycle is exercised with simulated providers in
`managed_lifecycle_test.go`. Wiring a real provider means setting `api.managed`
before `startManaged`.

The active profile is the one saved row of `managed_profiles` for the workspace's
tenant (or the one `managedService.Profile` names). Its digest is checked on
every read, and `X-Faraday-Profile-SHA256` pins it: verify-connection and create
require the header, prepare accepts it, and a mismatch is 409.

- **Verify.** Admins only. Reads the account and storage through
  `Registry.Verify`; allocates, reserves and records nothing. A second check at
  once is 409.
- **Quote (prepare).** Admins and members. Checks the model and method the
  profile approves, the profile's reserve limit, that the reservation pays for
  the whole training time limit (the deadline plus the profile's cleanup time at
  its `full_hourly_usd`, plus `per_run_overhead_usd`, as Python's
  `training_pricing` does; a longer deadline than the money covers is 422),
  source consent for the dataset (`approvedSource`, hashing the files) and that
  the data belongs to the profile's project, then asks the workspace budget
  (`FundingBlocks`), the profile's `max_active_runs` and what is left of its
  `max_reserved_usd`. That allowance is one budget for every run the profile
  funds: holds and recorded charges of earlier runs, finished runs with a pending
  hold included, come off it. Nothing is held. A blocked quote is 409, or 200 with
  `blocked` and no approval when `include_blocked=true`. A good quote carries an
  approval: an HMAC over the workspace, the reviewer, the run ID, the plan digest
  and an expiry (15 minutes), sent back in `X-Faraday-Approval`.
- **Create.** Admins only. Needs the pin and an approval for exactly this plan,
  this run ID and this person. The request ID is the run ID and the idempotency
  key. An exact retry of a request that already made its run returns that run
  (202) without a fresh approval and without touching the budget, the queue or a
  provider; the same ID with another request is 409. Otherwise the approval must
  be unexpired (409 when not). Admission is `Orchestrator.Admit`, and its `Guard`
  runs under the workspace write lock before any money is held: it reads the
  profile and source consent again, counts the profile's active runs and
  its committed allowance, so concurrent submissions and a limit lowered after
  review cannot slip through. A retry that changes the name, model, method,
  source, step limit, spending limit or time limit is 409.
  The run, its hold and its drive job exist together or not at all.
- **Follow.** `GET /{id}` shows the phase, request, compute and progress without
  host paths or provider documents. `/events` is the audit trail, `/metrics`
  the reported step progress. An unknown run is 404.
- **Stop.** Admins only. `Orchestrator.Cancel`: it records the request, the
  driver shuts down what exists, and the run ends `stopped` only after the
  provider confirms. Asking again, or stopping a finished run, changes nothing.

Credentials for tracing or model calls never reach these routes (403), viewers
cannot write, and members can only quote.

`managed_lifecycle_test.go` needs `FARADAY_TEST_DATABASE_URL` and the Python
environment (it migrates a database with the Python migrations). It runs a
simulated cluster whose worker writes a real training receipt and adapter. It
covers the catalog for unconfigured, saved and misconfigured workspaces; verify,
quote, approve, follow and finish; roles, pins, models, limits, withdrawn consent
and budget refusals that leave no run, hold, job or create behind; expired,
forged, borrowed and replayed approvals; twelve concurrent identical submissions
making one run; the profile's run limit enforced under the lock; stop to
confirmed cleanup; and a controller restart during training and one right after
the provider accepted the job, each finishing with one provider create, one hold
and one checkpoint.

Known limits: the lifecycle takes a Go request shape (`source`, `model`,
`recipe`, `max_training_usd`), not Python's `ManagedRunCreate`, and runs live in
`run_orders`, not `managed_runs`, so the Python run list, serving and download
routes do not see them (the README above already says not to admit runs with
both operators for one workspace). A cloud run keeps its hold with
`charge: pending_billing_evidence` until `Reconcile` is called.

## Provisioning guards, staging and checkpoint archives

FAR-87 extends the managed lifecycle from the first dispatch to publication. The
three parts below sit behind seams (`compute.Guarded`, `runs.Stager`,
`runs.Archiver`); no part of it falls back to the Python operator.

**Independent shutdown protection.** A paid resource is never created, and a
recorded create is never accepted, until protection that does not depend on this
process exists and has been read back.

- *SageMaker.* The guard is an EventBridge Scheduler one-time schedule named like
  the job (kind `Schedule`) that calls `StopTrainingJob` (or `DeleteEndpoint`) at the
  contract deadline, under a separate cleanup role (`SageMakerConfig.CleanupRoleARN`,
  `CleanupSeconds`, at least 60). It goes through `Manager.Provision`, so it is
  journaled and never duplicated. `VerifyGuard` requires the schedule to exist, be
  ours, be enabled, fire at exactly the deadline in UTC with no flexible window, name
  the right target, role and input, and use the expected retry policy. The training
  job must also carry `StoppingCondition.MaxRuntimeInSeconds` and not use managed
  spot. A missing guard is refused with `ErrGuard`.
- *Kubernetes.* The guard is the Job controller's `activeDeadlineSeconds`, set from
  the contract deadline (the smaller of the authored value and the time left),
  `backoffLimit` forced to 0. `VerifyGuard` reads the live Job and refuses a
  deadline that outlives the contract or a retry.
- *While it runs.* `Manager.Observe` re-reads the guard at most once per
  `GuardInterval` (30s) per process; a restart reads at once. A missing, disabled or
  changed guard is `ErrGuardLost` and the run is failed and stopped.
- *Cleanup order.* `Shutdown` removes the guard last, and only after the paid
  resources before it are confirmed gone, so the protection is never removed while
  money can still be spent. A guard alone never counts as dispatched compute: a run
  that never created a paid resource still releases its hold.
- *Usage evidence.* A SageMaker job's usage is recorded only for an approved
  instance type, one instance, and billable seconds within the stopping condition; a
  Kubernetes Job's from its own creation and completion times. Anything else is recorded
  as `training_usage_evidence` (`usage_unverified`, `usage_exceeds_limit`), never as
  usage. Usage is still not billing: the hold stays until `Reconcile`.

**Staging (`internal/staging`).** `Stager` implements `runs.Stager` over a private
object store (`ObjectStore`). `DirStore` is the local implementation: owner-checked,
operator-declared encryption at rest, 0700/0600, atomic writes, sizes and SHA-256
verified on every `Put` and read back.

- Inputs come from `DirSource`: a dataset in `<sources>/datasets/<sha>/` whose id must
  be the digest of its canonical manifest and whose files must match its inventory, and
  a base model snapshot whose per-file digests must produce the approved snapshot
  digest. Links, extra files and files that change while read are refused. Each
  input is approved again just before it is marked complete; without an approval
  function nothing stages.
- A staged input is complete only when its marker verifies, and the marker is
  written last and removed before any repair, so a crash never leaves a marker over
  missing files. A repeat verifies and skips what is already there. Final verdicts
  (not approved, input changed, bad digest, bad store posture) fail the run before any
  provider call; everything else is a transient error and is retried.
- A SageMaker training job trains on its run's staged inputs and nothing else. A
  training request cannot name its own `InputDataConfig` (it is refused before
  anything is created); the provider adds one channel per staged input,
  `s3://<bucket>/runs/<run>/inputs/<dataset|base_model>/files/`, the place staging
  writes them. The run is also refused, before anything is created, unless its
  `Stager` stages in the place the job reads (`Stager.Location()` equals
  `s3://<bucket>`, from the provider's `StagedInputs`): no stager, or a store that
  is elsewhere or does not say where it is, fails the run and releases the hold.
  A guard-read failure (a timeout on the schedule) is a retryable read error, never
  a refused run.

**Checkpoint archive.** `Archiver` implements `runs.Archiver`. After cleanup is
confirmed and before the checkpoint is registered it builds a deterministic gzip
tar (the training receipt and the adapter files, sorted, zero timestamps), uploads
it, and reads it back: member set, member digests, nothing after the stream, and
the whole-archive digest. Its receipt is written last, and a repeat reuses an
archive only when that receipt and the read-back verify. The archive key and
digest are recorded with the checkpoint (`artifact.archive`). A host sets
`Orchestrator.Archiver` to turn it on.

The tests need `FARADAY_TEST_DATABASE_URL` and `python3` with psycopg for the
database parts. `internal/compute` (`guard_test.go`, `guard_kube_test.go`) covers the
guard rules, `internal/staging` the stager, store and archiver including hostile
inputs, lying stores and dead processes, and `internal/compute/lifecycle_e2e_test.go`
runs the real job runner, orchestrator, journal, SageMaker provider, stager and
archiver over a simulated account: the happy path to a published archive, lost
replies and a killed worker (one create per kind, guard first), a restarted
operator, a store that fails halfway through staging (nothing paid for before
staging completes), withdrawn approval (provider never reached, hold released), a
guard disabled while training, an archive that cannot be published, a guard whose
deletion the provider cannot confirm (the run is not settleable until it is), and a
create whose reply is lost and whose resource is hidden (hold kept). Removing the
guard before the paid create, or removing it before the job is gone, makes them
fail.

Not done here: a real AWS (S3, EventBridge Scheduler, SageMaker) or Kubernetes
client in Go. Everything above is tested against simulated providers, as the issue
asks. `DirStore`'s encryption is declared by the operator, not measured.

## Evaluation, comparisons and promotion

`internal/evaluation` is the held-out test of a checkpoint and the rule that
decides whether it may be released. Like the other packages it has no HTTP route
and starts nothing: it never calls a model itself. `Evaluate` takes a `Completer`
(send these requests, return these raw replies) and the caller owns the endpoint,
the lease and the money. It needs migration `0010_checkpoint_promotion`.

- **Scoring.** `ScoreAnswer` and `LoadCases` are `evaluator.score_answer` and
  `load_cases`: `exact_match`, `contains` and `json_match` (JSON equality with
  Python's number and key rules), and a dataset that must hash to the reviewed
  digest and hold only nonempty `id`, `input` and `expected` strings.
- **Evaluation.** `Evaluate` sends each case once at temperature zero, in batches
  ordered by prompt size as Python orders them, and never retries: a request whose
  outcome is unknown may already have been charged. A failure is counted under one
  of a fixed set of kinds, never with a provider's text. The `Report` it returns is
  the receipt; `Report.Check` recomputes the verdict from the counts and
  `Report.Passing` is true only when that verdict is a pass, so a stored
  `gate_passed` is never trusted by itself. Harbor reports have the same shape and
  pass through the same checks.
- **Comparisons.** `PairedSummary` and `ComparePaired` are the paired group
  bootstrap of `workflow_comparisons.py` (9,999 resamples, seed 20261210, at least
  20 independent groups), `TrialCharges` attributes recorded charges to trials
  without ever counting a missing one as zero, `Assess` and `Eligible` apply the
  frozen final-test criteria, and `Compare`, `Scores.Check` and `ComparisonGate`
  are the checkpoint comparison and the common release gate. A comparison that
  cannot be made says why and shows no difference.
- **Promotion.** `Record` stores an evaluation of a checkpoint's exact artifact,
  idempotent by request key and report. Every modeled field must match the
  original receipt. Reads also check its rules, counts and verdict against the
  database columns. A failed evaluation keeps an older pass from being promoted.
  `Promote` marks the checkpoint releasable and refuses a failed evaluation
  (`ErrFailedEvaluation`), an evaluation under other rules (`ErrRules`), an older one
  (`ErrSuperseded`), one of another checkpoint (`ErrNoEvaluation`), and a second,
  different promotion (`ErrAlreadyPromoted`). Rules (`Rules`: the test file, the
  metric and the bar) are fixed by the caller before the test runs, so a report
  cannot choose its own test or lower its own bar. `StatusOf(...).Releasable()` is
  the check for serving, sharing and model names. Reuse the same request key and
  original report bytes when retrying a write. A new key records a new evaluation
  and permanently supersedes the existing promotion for that run, even if the
  score is identical. Only one promotion is allowed per run.
- **In the database too.** The same rule is kept by constraints, so a script or
  another operator cannot get around the Go code. An evaluation row cannot say it
  passed when its counts do not (a `CHECK`), a promotion cites its evaluation
  through a foreign key that includes `gate_passed = true`, so a failed evaluation
  cannot be cited, a trigger refuses a promotion on an evaluation that is not the
  newest, and both tables are append-only. `run_checkpoints` is untouched: a
  finished run cannot change, so evaluation and promotion are separate tables.

The Python parity tests (`python_parity_test.go`) run inputs recorded from the real
Python functions through the Go port and require identical answers, down to the last
bit of every float: about 3,300 scoring cases, 26 datasets, 17 scripted evaluations
(failure kinds, batches, a scripted clock), 15 Mersenne Twister streams of 3,000
draws, every Wilson bound up to 79 groups, 11,000 `Decimal` quotients, 8 paired
summaries, 19 charge attributions, 7 whole comparisons, 19 criteria assessments, 21
checkpoint comparisons and 9 release gates. The fixture is `testdata/python_cases.json`;
regenerate it from the repository root after changing the Python:

    .venv/bin/python backend/internal/evaluation/testdata/gen_python_cases.py

Matching to the last bit needed three things worth knowing before changing the
numeric code: CPython's `sum()` of floats is compensated since 3.12 (`floatSum`);
Go may fuse a multiply into a following add, so products are wrapped in `float64()`;
and a constant such as the Wilson `z` must be a variable so `z*z` rounds as a
float64 product. Removing the compensation or a `float64()` makes the paired tests
fail.

The store tests need `FARADAY_TEST_DATABASE_URL` and `python3` with psycopg, like
`internal/runs`. They cover a pass that promotes, failed and unanswered evaluations
that cannot (in Go and by direct `INSERT`), a superseded pass, frozen rules, key
reuse, a later failure withdrawing a promotion, the checks on contradictory rows,
append-only records, concurrent promotions and a failure racing a promotion. Removing
the newest-evaluation trigger, the `gate_passed` part of the foreign key or the
verdict `CHECK` each makes a test fail.

Known differences from Python, all in malformed input:

- JSON nested deeper than 900 levels is an error. Python raises an uncaught
  `RecursionError`.
- A token count above 2^31 - 1 is invalid usage.
- Criteria rates and limits are echoed as the decimal text that was stored.
- `failure_counts` is validated only when a report has any.

Not ported: synthetic diagnostics, `worker_metrics` and `on_answer` of `evaluate()`
(they serve the Python runner), the database-reading half of
`WorkflowComparisons.get` (only its pure core is here), the Harbor runner, the
HTTP routes (`/v1/environments/reports/{run_id}/paired-comparison`,
`/v1/trained-models/.../compare`) and the
Python gates that read `result.evaluation.gate_passed`
(`approved_export`, `checkpoint_sharing`, `managed_serving`, `managed_workflow`,
`release_gates`). Those still look at the managed-run record, so a Go
evaluation is not seen by Python until the MCP and remaining workflows (FAR-80,
FAR-81) read `checkpoint_evaluations` and ask `Status.Releasable`.

## Learning and decisions (FAR-81, partial)

The Go operator records and reviews corrections, reads capabilities and bundles,
previews scoped lessons, activates and retires evaluated revisions, resolves active
context, and reads learning events, reports, decision policies and scorecards.
Writes use the workspace transaction lock shared with Python. A correction can
be reviewed once. Activation requires passing HTTP evidence from a customer
suite bound to the same capability and digest.

Run `pytest tests/operator_contract.py -k learning_workflows` from the repository
root with a disposable `FARADAY_TEST_DATABASE_URL`. The test compares successful
HTTP calls with the learning and decision entries in the route inventory and
checks the shared records using Python. The six remaining operations in these
groups are capability creation and ZIP export, load-test list and detail, and
policy and scorecard creation. Python still serves those operations. No route
has been retired. Invalid bodies can return a generic 422 detail in Go.

### Checkpoint benchmarks

Run these trusted commands with the Go operator binary. The manifest comes
from the operator who reviewed the checkpoint, environment and test data.
Keep that file under the same access controls as release policy. Never
accept a threshold, model digest or manifest from an inference client.

```json
{
  "RunID": "<run_checkpoints.run_id>",
  "ArtifactSHA256": "<candidate artifact digest>",
  "BaselineSHA256": "<baseline artifact digest>",
  "Rules": {
    "TestSHA256": "<SHA-256 of the held-out JSONL file>",
    "Metric": "exact_match",
    "MinScore": 0.9
  },
  "HarborDatasetSHA256": "<digest of test.tasks.jsonl>",
  "Harbor": {
    "v": 1,
    "kind": "harbor_check",
    "inputs": {"split": "test", "task_ids": ["<task id>"]},
    "artifacts": [{
      "kind": "environments",
      "id": "<environment digest>",
      "files": {"test.tasks.jsonl": "<digest of test.tasks.jsonl>"}
    }]
  }
}
```

Replace the example files map with the environment's reviewed file map.
Set `FARADAY_BENCHMARK_DATA` to a JSONL file containing string fields
`id`, `input` and `expected`. Both models see the same first 10,000 cases
or the entire file when smaller. The digest covers the whole file.
Set `FARADAY_DATABASE_URL` and optionally `FARADAY_BENCHMARK_SCHEMA`
(default `home`). Plan works offline.

```sh
operator benchmark plan manifest.json
operator benchmark start manifest.json
operator benchmark inspect manifest.json JOB_ID
operator benchmark stop manifest.json JOB_ID
operator benchmark resume manifest.json JOB_ID
operator benchmark worker manifest.json
```

Run the long-lived worker separately with the same manifest and data.
It needs an absolute `FARADAY_DATA_DIR`, `FARADAY_TENANT`, a Python
environment on PATH with the Harbor extra, and `FARADAY_BENCHMARK_ENDPOINT`
pointing to a trusted chat completions gateway. Use a private endpoint
authorized for held-out data. The gateway must resolve and return the exact
model SHA-256 and honor Idempotency-Key across worker loss. The worker
reclaims expired leases automatically. Explicit resume creates a new job
from the last canceled or failed attempt and reruns the pinned inputs.

Inspect the job's Result and Reasons. A succeeded job can contain a failed
evaluation. Harbor checks environment tasks without model calls. The Go
worker scores both models, rejects baseline errors and regressions, and
records candidate evidence in the same transaction that completes the job.

```sh
operator benchmark promote manifest.json
operator benchmark release-check manifest.json
```

The release check is a diagnostic snapshot. Sharing and serving writers
must call `evaluation.Benchmark.RequireRelease(ctx, q)` with the current
approved manifest inside the same workspace write transaction as the
mutation. Starting another attempt immediately blocks prior evidence.
Existing checkpoint promotions are immutable, so a superseded promotion
cannot be replaced on the same run.
