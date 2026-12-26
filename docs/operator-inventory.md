# Operator routes, jobs and callers

Inventory of the Python operator (`faraday_compute.api.create_app`) for FAR-62, taken from
`main` at `2010a7f4` on 24 Dec 2026. It feeds the route-scope decision in the Go rebuild
(FC-46): every route has a keep, replace or retire proposal, and the background jobs and other
processes around it are listed. The dataset benchmark and private checkpoint cleanup previews were added after that snapshot.

Files:

- [`operator-inventory/openapi.json`](operator-inventory/openapi.json): OpenAPI export of the default home operator.
- [`operator-inventory/routes.json`](operator-inventory/routes.json): one row per route with handler, access, scope, side effects, callers, decision, reason and confidence. The tables below are rendered from it.
- [`scripts/operator_inventory.py`](../scripts/operator_inventory.py) checks routes and validation field names with `--check`. Use `--write` to refresh `openapi.json` and the Go operator's validation fields. It needs a migrated scratch Postgres and `FARADAY_API_TOKEN`.

## Summary

- The default export has **283 operations on 248 paths**. FC-46 recorded 161 routes at `fbdb129` (13 Dec), so the surface grew by about 122 operations since then. Counting rules may differ.
- Another 12 routes mount only when the host enables local LoRA. They are listed in `routes.json` with `"conditional": true` and are not in the export.
- Proposed decisions for the 283: **225 keep, 56 replace, 2 retire**.
- Callers by surface (a route can have several): Studio 270 routes, MCP 116, internal ops 29, external clients 22, SDKs 7. Four routes have no runtime caller.
- 168 routes carry a note in `routes.json` (`flag`). Section "Findings" lists the ones that matter for the rebuild.

What the decisions mean:

- **keep**: a real runtime caller or external contract exists, and the route is control-plane work. Port it with the same contract.
- **replace**: callers exist, but the route should be merged, reshaped or moved out of the control plane. Most are Python-only work (dataset derivation, CPU fits, model serving, the Kubernetes plan driver, auto-improve execution) where Go would own the HTTP contract and approval record and a Python worker would do the work. The rest are duplicates or demo fixtures. The reason is in the "Replace and retire" table.
- **retire**: no runtime caller and no product workflow needs it.

How it was made: the OpenAPI schema and handler table come from the running app. Callers come from a static scan of Studio, MCP, SDK, CLI, `deploy/`, `scripts/` and `.github/`, then five reviewers read every handler and re-checked the callers the scan missed (MCP calls routes without the `/v1/` prefix, and Studio and MCP build many paths by concatenation). The access rules, drain, health, job and lock facts below were read directly from the source. The per-route side effects, flags and confidence come from the handler reads and were not all re-confirmed. 99 routes are medium confidence and 3 are low.

## Access model

Every route sits behind one app-level dependency (`authenticate` in `api.py`), including `/healthz` and `/livez`. Only `/docs`, `/redoc`, `/openapi.json` and the `/studio` static mount are public.

| Principal | How it authenticates | What it can reach |
|---|---|---|
| Operator token | `Authorization: Bearer <FARADAY_API_TOKEN>` | Every route. |
| Company sign-in | Cloudflare Access JWT, member role from the workspace directory (`admin`, `operator`, `viewer`); writes also need the Studio `Origin` and `X-Faraday-CSRF: 1` | Every route, limited by role below. |
| Trace credential | Bearer `fct_…` key | `POST /v1/traces`, `POST /v1/trace-outcomes` if permitted, `GET /v1/trace-credentials/self`. |
| Inference credential | Bearer `fci_…` key, or a company member with a chat grant | `POST /v1/chat/completions`, `GET /v1/models`, `GET /v1/inference/credentials/self`, `GET /v1/inference/requests/{id}`. |

Role rules (`access.py`, `OperatorAuthentication.access_identity`), checked on the path, not per handler:

- A `viewer` can make no non-GET request.
- A non-admin cannot make non-GET requests under `/v1/operator/`, `/v1/trace-credentials` or `/v1/inference/credentials`.
- GETs pass the path check for every role, but some handlers add their own check: `GET /v1/billing`, `/contact` and `/revision` and `GET /v1/workspace-budget/email` need a company admin (the operator token is refused), `GET /v1/inference/aliases/{name}/rollout` and `GET /v1/data/datasets/{identifier}/impact` refuse viewers, and the local dataset lab refuses viewers on every method. Treat the Access column, not this path rule, as the answer for a GET.
- Anything else is left to the handler: workspace budget routes use `budget_admin` (operator token or admin), billing and checkpoint sharing require an admin identity.

While draining, every non-GET returns 503 except `POST /v1/operator/drain`.

The "Access" column in the tables is derived from these rules plus the handler read: `any role` is a route open to every role (the usual GET), `admin or operator role` is a write open to everyone except viewers, `admin only` needs an admin (some also exclude the operator token). The raw text per route is `principals` in `routes.json`.

Child workspaces are served under `/w/<workspace>/v1/...` by one `create_app` per workspace. Home-only routes are the workspace directory (7), release rollouts (5), the inference study router and `/v1/inference/credentials/members`; the `scope` field says which.

## Callers

- **Studio** (`packages/studio/src/lib/api`) calls full `/v1/...` paths and prefixes `/w/<id>` for a child workspace. It is the main caller.
- **MCP** (`src/faraday_compute/mcp`, the `faraday-*mcp` servers) calls the operator over HTTP with `operator.request("<route>")` relative to `<origin>/v1/`. A grep for `/v1/` misses all of it. Start tools check the `/v1/session` identity first.
- **SDKs and clients**: `packages/telemetry-node` and the Python telemetry exporter call `POST /v1/traces` and `GET /v1/trace-credentials/self`. The `DecisionBatcher` and `StudentBatcher` clients (`docs/decision-client.md`) call `predict-batch` and `predict-student` under `/v1/operator/inference-study`, so those URLs are a customer contract.
- **External clients** use `POST /v1/chat/completions` and `GET /v1/models` with an `fci_` key.
- **Health probes** go through `python -m faraday_compute.health_probe`: the Docker `HEALTHCHECK` uses `--live` (`/livez`, which stays 200 while draining), `faraday host check` (`hosting.py`) and the default mode use `/healthz` (drain-aware), and `scripts/aws_eks.py` configures both Kubernetes probes with it. The shutdown and operator smoke scripts also call both endpoints.
- **CLI** (`faraday …`): most commands call the Python services directly, not HTTP. `faraday train import-record`, the plan commands, `managed` and `inference setup apply` never touch these routes. A Go operator must keep those service paths working against the same Postgres schema or replace them.
- **AWS pilot gateways**: `deploy/aws/studio/runtime.py` runs `create_app` in a private Lambda and only forwards paths on its read and write allowlists (28 paths, no plan, apply or most environment POSTs). `deploy/aws/cloud/gateway.py` has a second, shorter write list. Dropping or renaming a route silently breaks the pilot unless these lists change with it.
- **CI**: `.github/workflows/ci.yml` runs on push and pull request and starts `scripts/operator_smoke.py`, `scripts/operator_shutdown_smoke.py` and `scripts/harbor_operator_smoke.py`. They call `/healthz`, `/livez`, `/v1/environments` (`example`, `verify`, `worker`, `benchmark-plan`, `runs`, `reports`), `/v1/training-drafts`, `/v1/inference/budgets`, `/v1/inference/requests` and `/v1/chat/completions`, so a path or contract change on those routes fails CI. No other workflow calls an operator route.

Routes with no runtime caller: `POST /v1/training-records` (documented import path, the CLI writes the store directly), `GET /v1/learning/capabilities/{capability_id}/bundle`, `POST /v1/environments/{identifier}/benchmarks`. The last two are the retire proposals.

## Background jobs and processes

Started from the app lifespan (`api.py`), once per workspace app:

| Job | Where | Cadence and behavior | Guard |
|---|---|---|---|
| Managed run controller | `managed_controller.py` thread `managed-runs` | Ticks every 1 s over active runs: dispatch, reconcile, stop, serving checks, training metrics. Drives SageMaker, Kubernetes or local backends. Not started when the placement is blocked or in setup-only mode. | Exclusive `flock` on `managed-controller.lock` in the data dir. |
| Workflow comparison worker | `environment_runs.py` thread `faraday-workflow-comparisons` | Claims queued comparison reports, polls every 1 s, up to 4 active, concurrency 1. On start it marks queued, running and stopping runs `interrupted`; nothing is replayed. | Postgres advisory lock `environment-runs` for its lifetime. |
| Trace retention | `trace_retention.py` thread `faraday-trace-retention` | Purges expired traces in batches of 100 every 60 s (0.25 s while a backlog remains). Also callable through the trace retention routes. | In-process lock only. |
| Budget emails | `budget_emails.py` asyncio task | Every 60 s checks monthly budget levels and mails opted-in admins. Runs only when a sender, SES region and Studio origin are configured; stops on drain. | Per-recipient `retry_at` and revision rows. |
| Workspace apps | `workspace_api.py` `WorkspaceApps` | At startup opens one child app for every workspace in the directory, each with its own copies of the jobs above. Job counts scale with workspaces. | Per-workspace schema. |
| Local lab recovery | `local_lora` runs and `DatasetLabs` | Reopens local training workers and recovers interrupted runs. Only with local LoRA enabled. | File leases. |
| Private MCP link | `mcp.private.listen` | Outbound link for the private MCP. Only with `FARADAY_PRIVATE_MCP=true`. | None. |

Started by requests (threads and subprocesses that outlive the request):

- Inference: one `faraday-inference-stream` thread per streamed completion, queue workers and recovery sweeps in `inference_queue.py`. Dispatch and recovery share the advisory lock `inference:<request id>`.
- Auto improve: `improvement/api.py` and `improvement/final.py` start detached worker subprocesses (`start_new_session`, lock file passed to the child) supervised by a daemon thread. Run state is `progress.json` files.
- Inference study runs (`efficiency/runs.py`): a non-daemon thread per run, claimed by a file lock.
- Local training (`local_lora/runs.py`): a worker subprocess watched by a thread.
- Operator telemetry (`telemetry.py`): a `faraday-traces` exporter thread with a local outbox.

Separate processes and apps, none in the OpenAPI export:

| Process | Routes | Notes |
|---|---|---|
| `faraday host run` (`hosting.py`) | serves the operator | One uvicorn worker. `flock` on `.operator.lock` in the data directory: one replica per volume. Drain is a process-local `Event`. |
| `faraday billing-events` | `POST /stripe` | Loopback receiver for signed Stripe test events (port 8045). `GET /v1/billing/revision` depends on it. |
| Serving app (`trained_serving.py`) | `GET /healthz`, `GET /v1/models`, `POST /v1/chat/completions` | Model serving process. Stays Python. |
| SageMaker worker (`sagemaker_worker.py`) | `GET /ping`, `POST /invocations` | Container entry point for SageMaker. Stays Python. |
| AWS Studio pilot (`deploy/aws/studio`) | proxies the allowlists above | Lambda wrapper with its own sign-in probe and canary check. |
| Improvement dispatcher (`deploy/aws/improvement`) | none | Builds and starts the reviewed SageMaker job. |
| MCP servers (`faraday-mcp`, `faraday-data-mcp`, `faraday-studio-mcp`, `faraday-private-mcp`) | none (clients) | Call the operator over HTTP. |

Also mounted on the operator app: `/studio` (static UI, public), `/w` (child workspace apps), and the framework routes `/docs`, `/redoc`, `/openapi.json`.

## Findings

Items 2 to 4 and the role gate behind item 1 were checked in the source. The rest come from the per-route handler reads, with the route list in `routes.json` (`flag`).

1. **Spend controls are open to the operator role.** Only `/v1/workspace-budget*` uses `budget_admin`. The route reads found no admin check on inference budgets, alias state, charges, `POST /v1/managed-runs`, `/serve` or `POST /v1/improvements`, so with only the path gate above any `operator`-role member can start paid work or change spend limits.
2. **Drain is reachable by any company admin**, not only the bearer token. It is process-local and one-way until restart.
3. **Single replica is baked in.** `.operator.lock`, `managed-controller.lock`, file leases and one uvicorn worker mean one process per data volume. This is the same limit as TASK-394 and applies to any Go design that shares the volume.
4. **Probes need a bearer token**, so a plain HTTP load-balancer probe cannot use `/healthz` or `/livez`.
5. **State outside Postgres.** Datasets and sources (`SourceStore`), workflow environments, auto-improve runs (`progress.json`), inference study runs, managed run files and the storage scan under `/v1/workspace-budget/storage` live on the local volume. `traces/environments` commits the file and its database row separately.
6. **State in process memory.** The drain flag, auto-improve predict approvals, `GET /v1/inference/trace-delivery` counters and personal provider keys used by comparison runs.
7. **GETs that write or read private data.** Artifact files, `training-inputs/download`, trace exports, learning export and model or adapter downloads write audit rows, and the route reads found no role check beyond membership (a few GETs do check roles; see the role rules). `GET /v1/improvements/{run_id}` also refreshes state from AWS.
8. **CLI-only workflows with no route.** Registering an inference endpoint (Studio setups stay drafts), creating learning reports (activation and scorecards need one), and the plan and `train import-record` paths. A Go port needs a decision for each.
9. **Paid calls without a safeguard.** `POST /v1/chat/completions` treats `Idempotency-Key` as optional, so a client retry can double-spend. `POST /v1/environments/{id}/benchmarks` spends without an approval digest (it is a retire proposal). `POST /v1/data/imports` skips the synthetic-only and profile checks that `reviewed-uploads` and `eval-suites` apply.
10. **Overlaps.** `/recheck` repeats `/serve`, `/drafts/{id}` repeats `/prepare`, `POST /v1/inference/access-plan` repeats `GET /endpoints/{name}/access-plan`, and `POST /v1/inference/aliases/{name}/rollback` overlaps the rollout rollback.
11. **Legacy Kubernetes plan flow** (`/v1/plans*`, `/v1/cluster/*`, `/v1/release-check`): the pilot blocks `POST /v1/plans`, cloud-only hosts block apply, and `DELETE /v1/plans/{id}` needs no confirmation over the API. Managed runs already cover cloud work.
12. **Billing is Stripe test mode only.**

## Open questions for FC-46

- Confirm the 56 replace proposals, in particular who owns the HTTP contract for work that moves to Python workers (the `DecisionBatcher` and `StudentBatcher` URLs must not change).
- Decide the Go auth model against the access rules above, including whether the `operator` role should be able to start paid work (finding 1).
- Decide what happens to the CLI paths that bypass HTTP, and to the AWS pilot allowlists.
- Decide whether `.operator.lock` single-replica operation is acceptable for the first Go milestone or file-backed state moves first.

## Replace and retire

| Route | Decision | Why |
|---|---|---|
| `POST /v1/inference/access-plan` | replace | Same plan builder as GET /endpoints/{name}/access-plan; merge into one plan route and keep the AWS policy templates in Python. |
| `GET /v1/inference/checks/example` | replace | Stateless demo of the Python answer_checks library; serve as a static fixture or keep in Python rather than porting the evaluator (MCP even compares against its own local checks.example()). |
| `GET /v1/improvements` | replace | Index of file-backed runs; reshape so the Python worker writes run records to Postgres and Go serves the catalog. |
| `POST /v1/improvements` | replace | Launches training; Go should own approval/hold record and hand execution to a Python worker (run_id is a content digest so retries are idempotent). |
| `POST /v1/improvements/preview` | replace | Resolves training inputs from artifact files and calls the AWS dispatcher; belongs with the Python job service. |
| `GET /v1/improvements/{run_id}` | replace | GET mutates file state and calls AWS; move status ownership to the worker/job record in Postgres. |
| `GET /v1/improvements/{run_id}/case` | replace | Inspects per-case results stored in run files; follow the run-record move. |
| `GET /v1/improvements/{run_id}/final-test` | replace | Status of a worker-run local test; reshape with run records. |
| `POST /v1/improvements/{run_id}/final-test` | replace | Local worker execution; Go keeps only the approval/consumption record. |
| `POST /v1/improvements/{run_id}/final-test/preview` | replace | Reads reserved test manifest and checkpoint receipts from local artifacts; ML/worker side. |
| `POST /v1/improvements/{run_id}/predict` | replace | Model execution belongs in the Python worker; Go should keep approval only. |
| `POST /v1/improvements/{run_id}/predict/preview` | replace | Approval state is process memory; move to a persisted approval and run predictions in the Python worker. |
| `POST /v1/data/datasets/{identifier}/benchmark-plan` | replace | Split into 'retain environment' (Python check) plus the existing POST /v1/environments/{id}/benchmark-plan quote. |
| `POST /v1/data/datasets/{identifier}/benchmark-preview` | replace | Keep the workspace budget check in the operator and delegate the temporary grader check to a Python worker. |
| `POST /v1/data/datasets/{identifier}/cpu-revisions` | replace | Dataset derivation plus CPU refit are Python; Go route delegates to worker. |
| `POST /v1/data/datasets/{identifier}/cpu-revisions/preview` | replace | Same CPU trial engine; run in a Python worker. |
| `POST /v1/data/datasets/{identifier}/cpu-trial` | replace | CPU model fitting is Python ML code; run it in a worker, not in the Go control plane. |
| `POST /v1/data/datasets/{identifier}/eval-check` | replace | Grader controls and Harbor bridge are Python; expose via Go route to a Python worker. |
| `POST /v1/data/datasets/{identifier}/follow-ups` | replace | Same derivation engine; Go route delegates to Python. |
| `POST /v1/data/datasets/{identifier}/follow-ups/preview` | replace | Derivation logic is Python (follow_ups.py). |
| `POST /v1/data/datasets/{identifier}/training-variants` | replace | Same derivation engine as preview; Go route delegates to Python. |
| `POST /v1/data/datasets/{identifier}/training-variants/preview` | replace | Dataset-derivation logic lives in Python (training_variants.py); keep as worker. |
| `POST /v1/data/eval-suites` | replace | Dataset check/Harbor reference run and splitting are Python; keep the HTTP contract in Go and delegate to a Python worker. |
| `POST /v1/data/record-practice` | replace | Stateless Python generator; belongs with the Python data worker. |
| `POST /v1/data/reviewed-uploads/practice` | replace | Same Python check engine as eval-check; run in the Python worker. |
| `POST /v1/data/synthetic-examples` | replace | Pure Python generator (synthetic_examples.py) with no state; MCP recomputes it locally and compares. Run it as a Python data worker behind the Go route. |
| `GET /v1/learning/capabilities/{capability_id}/export` | replace | Export copies Python portable_runtime.py source and the repository LICENSE. FAR-91 builds the zip in Go from embedded copies of both (backend/cmd/operator/export_assets, checked against the sources by a test); no Python worker. |
| `POST /v1/inference/configuration` | replace | Pure validation of Python pydantic models; expose as client-side/OpenAPI-driven validation or keep in Python instead of duplicating the schema in Go. |
| `GET /v1/operator/inference-study` | replace | File-backed run/offer listing on one host; move behind Python study service. |
| `POST /v1/operator/inference-study` | replace | Launches local GPU work and threads on the operator; this is worker-side execution, not control plane. |
| `GET /v1/operator/inference-study/capacity` | replace | Computes from host-local capacity reports and replay; belongs with the Python study service. |
| `GET /v1/operator/inference-study/economics` | replace | Pure computation over host-local replay evidence; keep with Python study service. |
| `GET /v1/operator/inference-study/heads` | replace | Enumerates host-local compiled head packages; Python worker side. Archive digests are the contract DecisionBatcher uses. |
| `POST /v1/operator/inference-study/predict` | replace | In-process model execution; Python worker side behind a stable contract. |
| `POST /v1/operator/inference-study/predict-batch` | replace | Same as /predict; DecisionBatcher (docs/decision-client.md) is a customer-facing client, so keep the contract but serve from Python. |
| `POST /v1/operator/inference-study/predict-documents` | replace | In-process model serving on the operator; move to the Python inference worker. |
| `POST /v1/operator/inference-study/predict-student` | replace | Model serving belongs in the Python worker; keep URL/contract because StudentBatcher client (docs/decision-client.md) targets it. |
| `GET /v1/operator/inference-study/replay` | replace | Reads host-local evidence files tied to Python ledger models; serve from a Python study/benchmark service, Go only proxies. |
| `POST /v1/operator/inference-study/sagemaker` | replace | File-handshake approval for a SageMaker worker; replace with a Postgres approval record plus Python worker. |
| `GET /v1/operator/inference-study/shortlist` | replace | Reads run directories from the host study folder; Python study service. |
| `GET /v1/managed-runs/{identifier}/adapter-review` | replace | Parses safetensors/LoRA shape (lora_transfer); keep with the Python artifact tooling and let Go proxy. |
| `GET /v1/cluster/check` | replace | Read-only kubectl diagnostics for customer Kubernetes; belongs with the Python cluster driver. |
| `POST /v1/plans` | replace | Spec validation and manifest rendering (models.py, render.py) are Python; plans are also made by training drafts. Keep storage in control plane, rendering in the Python side. |
| `DELETE /v1/plans/{plan_id}` | replace | Namespace deletion runs through the Python kubectl driver; move with apply into the worker side. |
| `POST /v1/plans/{plan_id}/apply` | replace | kubectl driver and workload lifecycle belong with the Python worker side (managed runs); Go should only authorise and record. |
| `GET /v1/plans/{plan_id}/preparation` | replace | Manifest rendering is Python (render.py); keep with the plan renderer, not the Go control plane. |
| `GET /v1/plans/{plan_id}/results` | replace | Report collection parses Job logs via the Python driver; managed evaluations already report through managed runs. |
| `GET /v1/plans/{plan_id}/status` | replace | Live Kubernetes observation is the Python kubectl driver; superseded by managed-run status for cloud work. |
| `POST /v1/providers/configuration` | replace | Pure pydantic validation shared with the Python comparison workers and `faraday providers configure`; serve from the Python side or validate in Studio. |
| `GET /v1/release-check` | replace | Gate over Kubernetes plan results; replace with alias rollout reviews (/v1/inference/aliases/{name}/rollout/*) and trained-model comparisons. |
| `POST /v1/traces/example` | replace | Studio can post the same synthetic body to POST /v1/traces as an operator. |
| `GET /v1/environments/company-example` | replace | Demo fixture; serve as static Studio asset or via the Python CLI generator (faraday env company-example). |
| `POST /v1/environments/company-example` | replace | Fold into POST /v1/environments/imports with content generated by the Python CLI/worker. |
| `POST /v1/environments/example` | replace | Fixture creation duplicates POST /v1/environments/imports with the example content. |
| `GET /v1/environments/example-file` | replace | Static sample file; ship as a Studio asset. |
| `GET /v1/workspace-budget/storage` | replace | Scans the operator's local volume; belongs with whichever (Python) process owns the artifact files, exposed through the control plane. |
| `GET /v1/learning/capabilities/{capability_id}/bundle` | retire | No runtime caller (docs+tests only); Studio uses /export, whose zip already contains bundle.json. |
| `POST /v1/environments/{identifier}/benchmarks` | retire | Superseded by /benchmark-plan + /runs; no runtime HTTP caller (CLI calls the service directly). |

## Routes by area

Callers lists surfaces with a runtime caller. ⚑ marks a route with a note in `routes.json`. Access is described in "Access model".

### AWS access

2 routes: 1 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `POST /v1/inference/access-plan` | admin or operator role | read-only; builds AWS IAM policy text for a proposed endpoint body, no AWS call | studio | replace ⚑ |
| `GET /v1/inference/endpoints/{name}/access-plan` | any role | read-only; builds IAM policy text for a registered AWS endpoint, no AWS call | studio | keep |

### Answer checks

3 routes: 2 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/checks/example` | any role | read-only; pure in-process compute on six synthetic decisions | studio, mcp | replace |
| `POST /v1/inference/endpoints/{name}/monitor/checks` | admin or operator role | writes inference_answer_checks (replaces operator rule, bumps revision); no traffic change | studio, mcp | keep |
| `POST /v1/inference/endpoints/{name}/monitor/preview` | admin or operator role | read-only; evaluates a proposed answer-check rule on recent windows without saving | studio, mcp | keep ⚑ |

### Auto improve

11 routes: 1 keep, 10 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/improvements` | any role | read-only (drafts + profiles + scans run dir for history/latest pointer) | mcp, studio | replace ⚑ |
| `POST /v1/improvements` | admin or operator role | starts background job: local training subprocess or paid AWS SageMaker job via dispatcher Lambda (AWS hold) | mcp, studio | replace ⚑ |
| `GET /v1/improvements/draft-options` | any role | read-only (artifact metadata + worker profiles; loads no weights) | mcp, studio | keep |
| `POST /v1/improvements/preview` | admin or operator role | read-only for local profiles; for AWS profiles invokes the pinned dispatcher Lambda (preview action) to price the job | mcp, studio | replace |
| `GET /v1/improvements/{run_id}` | any role | read-only usually; polling a running AWS run refreshes status via dispatcher (writes progress.json) and marks dead local runs failed | mcp, studio | replace ⚑ |
| `GET /v1/improvements/{run_id}/case` | any role | read-only (saved receipt only, never polls a worker) | mcp, studio | replace |
| `GET /v1/improvements/{run_id}/final-test` | any role | read-only (reads improvement_final_tests; may mark an interrupted test failed) | mcp, studio | replace ⚑ |
| `POST /v1/improvements/{run_id}/final-test` | admin or operator role | starts background job: inserts improvement_final_tests row and spawns local GPU scoring subprocess; consumes held-out test set | mcp, studio | replace |
| `POST /v1/improvements/{run_id}/final-test/preview` | admin or operator role | read-only (builds test plan, checks the held-out set is unused) | mcp, studio | replace |
| `POST /v1/improvements/{run_id}/predict` | admin or operator role | runs local model inference in a subprocess on the approved checkpoint (GPU/CPU time); nothing stored of prompts/replies | mcp, studio | replace |
| `POST /v1/improvements/{run_id}/predict/preview` | admin or operator role | writes in-memory pending approval (64 entries, expiring) only | mcp, studio | replace ⚑ |

### Billing (Stripe test mode)

6 routes: 6 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/billing` | admin only (not operator token) | calls external provider (Stripe test API, read-only customer, invoices, charges); may read local billing_accounts | studio | keep ⚑ |
| `GET /v1/billing/contact` | admin only (not operator token) | read-only (control.workspace_members, billing_contacts) | studio | keep |
| `POST /v1/billing/contact` | admin only | writes control.billing_contacts (expected_revision guard) and audit; no email or Stripe call | studio | keep |
| `POST /v1/billing/document` | admin only | calls external provider (Stripe read) and returns a signed invoice or receipt URL | studio | keep ⚑ |
| `POST /v1/billing/portal` | admin only | writes billing_accounts, creates Stripe test customer (idempotency key) and a billing portal session | studio | keep ⚑ |
| `GET /v1/billing/revision` | admin only (not operator token) | read-only (local billing event revision) | studio | keep ⚑ |

### Budget email preferences

2 routes: 2 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/workspace-budget/email` | admin only (not operator token) | read-only (control.budget_emails) | studio | keep |
| `POST /v1/workspace-budget/email` | admin only | writes control.budget_emails + audit; enabled rows make a 60s background loop send SES budget emails | studio | keep ⚑ |

### Checkpoint sharing

4 routes: 4 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `DELETE /v1/checkpoint-grants/{grant}` | admin only | writes revoked_at + event; asks any active shared evaluate/serve session to stop (controller wake) | studio | keep ⚑ |
| `GET /v1/checkpoint-grants/{grant}/history` | admin only | read-only (control.checkpoint_share_events) | studio | keep ⚑ |
| `GET /v1/managed-runs/{run}/shares` | admin only | read-only (control.checkpoint_shares, workspace_members) | studio | keep ⚑ |
| `POST /v1/managed-runs/{run}/shares` | admin only | writes control.checkpoint_shares and event; grants inspect/evaluate/serve with a USD allowance (no hold taken here) | studio | keep ⚑ |

### Company data

35 routes: 22 keep, 13 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/data/artifacts/{kind}/{identifier}` | any role | read-only: full integrity load of the artifact + eligibility status | studio | keep ⚑ |
| `GET /v1/data/artifacts/{kind}/{identifier}/files/{filename}` | any role | writes download audit rows (record_download, trace events) in BEGIN IMMEDIATE; streams file | studio | keep ⚑ |
| `POST /v1/data/column-plan` | admin or operator role | spends money: one approved inference request via the endpoint's provider (budget hold); only headers and counts sent | studio | keep ⚑ |
| `POST /v1/data/datasets` | admin or operator role | writes dataset (split) to SourceStore from snapshots after eligibility check | studio | keep ⚑ |
| `POST /v1/data/datasets/{identifier}/benchmark-plan` | admin or operator role | writes retained environment (checks.run retain=True) and returns optional dev-run cost plan; no model calls | studio, mcp | replace ⚑ |
| `POST /v1/data/datasets/{identifier}/benchmark-preview` | admin or operator role | checks temporary dev tasks and workspace limits without retention, holds or model calls | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/cpu-revisions` | admin or operator role | writes new dataset version (identical dev/test partitions) to SourceStore after CPU refit | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/cpu-revisions/preview` | admin or operator role | read-only (CPU): refits in temp storage with reviewed additions; nothing saved | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/cpu-trial` | admin or operator role | read-only (CPU): fits temporary CPU models on training rows in the API process; compares on dev only | studio, mcp | replace ⚑ |
| `POST /v1/data/datasets/{identifier}/eval-check` | admin or operator role | read-only: dev grader controls in scratch schema (Harbor reference run if enabled); no model calls, no retained copy | studio, mcp | replace ⚑ |
| `POST /v1/data/datasets/{identifier}/follow-ups` | admin or operator role | writes new dataset version with approved follow-up replies; no jobs start | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/follow-ups/preview` | admin or operator role | read-only: previews unanswered follow-up prompts from SFT rows; no model calls | studio, mcp | replace ⚑ |
| `GET /v1/data/datasets/{identifier}/impact` | admin or operator role (viewers rejected in handler) | read-only: managed-run/source inventory for the upload (no training content) | studio | keep ⚑ |
| `POST /v1/data/datasets/{identifier}/training-variants` | admin or operator role | writes new dataset version with variants; holdouts unchanged; may verify AWS data target | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/training-variants/preview` | admin or operator role | read-only: previews synthetic variants of approved SFT rows | studio, mcp | replace |
| `POST /v1/data/datasets/{identifier}/withdraw` | admin or operator role | writes withdrawn_uploads tombstone (idempotent); blocks new uses and downloads; managed runs stop on next eligibility recheck | studio | keep ⚑ |
| `POST /v1/data/demo` | admin or operator role | writes synthetic example snapshot + dataset to SourceStore | studio | keep ⚑ |
| `POST /v1/data/eval-suites` | admin or operator role | writes snapshot, dataset and retained environment (SourceStore + env store); runs grader/Harbor reference check in scratch schema | studio, mcp | replace ⚑ |
| `POST /v1/data/imports` | admin or operator role | writes source snapshot to SourceStore from uploaded CSV/JSONL text (no server path accepted) | studio | keep ⚑ |
| `GET /v1/data/prompt-comparisons` | any role | read-only (recent two-model comparisons, no prompts or replies) | studio, mcp | keep |
| `POST /v1/data/prompt-comparisons` | admin or operator role | writes prompt_comparisons row + registers expected trace request ids; no model calls | studio | keep ⚑ |
| `POST /v1/data/prompt-comparisons/preview` | admin or operator role | read-only: quotes two endpoints and combined hold (inference.preview usage=False) | studio | keep |
| `POST /v1/data/prompt-comparisons/results` | admin or operator role | read-only: compares the actor's completed reviews on the same requests | studio, mcp | keep ⚑ |
| `POST /v1/data/prompt-comparisons/resume-preview` | admin or operator role | read-only: verifies the saved run and quotes only the remaining requests | studio | keep |
| `POST /v1/data/prompt-comparisons/{run_id}/reply-review` | admin or operator role | writes blind-pair reviews/votes for the actor; no model calls | studio | keep ⚑ |
| `POST /v1/data/prompt-comparisons/{run_id}/requests` | admin or operator role | spends money: one inference request per call (claim committed first, then hold); updates completed counter + trace capture | studio | keep |
| `POST /v1/data/record-practice` | admin or operator role | read-only: generates synthetic practice cases from task name and seed | studio, mcp | replace |
| `POST /v1/data/reply-drafts` | admin or operator role | spends money: one approved inference request (endpoint budget hold); nothing saved | studio | keep ⚑ |
| `POST /v1/data/reply-trials/preview` | admin or operator role | read-only: checks both endpoints and combined hold, returns approval digest; no model calls | studio | keep ⚑ |
| `POST /v1/data/reply-trials/requests` | admin or operator role | spends money: one inference request (budget hold, or user's own provider key); no prompt or reply journal | studio | keep ⚑ |
| `POST /v1/data/reviewed-uploads` | admin or operator role | writes snapshot + dataset (group-separated SFT/eval) to SourceStore; customer path verifies AWS/Kubernetes data target | studio, mcp | keep ⚑ |
| `POST /v1/data/reviewed-uploads/practice` | admin or operator role | read-only: temporary grader/dataset check in scratch schema; nothing saved, no model or GPU | studio | replace |
| `GET /v1/data/snapshots/{identifier}/preview` | any role | read-only: preview of snapshot rows after eligibility check | studio | keep ⚑ |
| `POST /v1/data/synthetic-examples` | admin or operator role | read-only: deterministic synthetic row generator; no model calls, nothing saved | studio, mcp | replace ⚑ |
| `POST /v1/data/synthetic-examples/draft` | admin or operator role | spends money: one approved inference request (max 192 tokens); nothing saved | studio | keep ⚑ |
| `GET /v1/data/workspace` | any role | read-only: verifies up to 200 manifests/page (file hashes), reads budget notice for admins | studio, mcp, external-client | keep ⚑ |

### Company learning

18 routes: 16 keep, 1 replace, 1 retire.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/learning/capabilities` | any role | read-only (capabilities, LIMIT 200) | studio | keep ⚑ |
| `POST /v1/learning/capabilities` | admin or operator role | writes capabilities row (draft, new version) + learning_events; needs approved corrections | studio | keep ⚑ |
| `GET /v1/learning/capabilities/{capability_id}` | any role | read-only; re-verifies bundle digest | studio | keep |
| `POST /v1/learning/capabilities/{capability_id}/activate` | admin or operator role | writes capabilities status, active_capabilities, retires previous version, learning_events | studio | keep ⚑ |
| `GET /v1/learning/capabilities/{capability_id}/bundle` | any role | read-only (digest + content JSON) | none (tests/docs only) | retire ⚑ |
| `POST /v1/learning/capabilities/{capability_id}/deactivate` | admin or operator role | deletes active_capabilities row, sets status retired, learning_events | studio | keep ⚑ |
| `GET /v1/learning/capabilities/{capability_id}/export` | any role | writes learning_events 'exported' audit row; builds zip (bundle, runtime.py, sft/dpo/regression jsonl, LICENSE) of private source material | studio | replace ⚑ |
| `POST /v1/learning/capabilities/{capability_id}/preview` | admin or operator role | read-only (matching_lessons for one capability, any status) | studio | keep ⚑ |
| `POST /v1/learning/context` | admin or operator role | read-only (active capability lessons by name/workflow/scope) | studio | keep ⚑ |
| `GET /v1/learning/corrections` | any role | read-only (corrections, hard LIMIT 200) | studio | keep ⚑ |
| `POST /v1/learning/corrections` | admin or operator role | writes corrections row (pending) + learning_events audit row | studio | keep ⚑ |
| `GET /v1/learning/corrections/{correction_id}` | any role | read-only | studio | keep |
| `POST /v1/learning/corrections/{correction_id}/review` | admin or operator role | writes corrections status/body + learning_events; 409 if already reviewed | studio | keep ⚑ |
| `GET /v1/learning/events/{resource_id}` | any role | read-only (learning_events audit trail, no LIMIT) | studio | keep ⚑ |
| `GET /v1/learning/load-tests` | any role | read-only (load_runs table, newest first) | studio | keep ⚑ |
| `GET /v1/learning/load-tests/{run_id}` | any role | read-only (load_runs, load_requests) | studio | keep |
| `GET /v1/learning/reports` | any role | read-only (learning_reports, LIMIT 200) | studio | keep ⚑ |
| `GET /v1/learning/reports/{report_id}` | any role | read-only | studio | keep |

### Endpoint setups

7 routes: 6 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `POST /v1/inference/configuration` | admin or operator role | read-only; pure pydantic normalization of an InferenceSetup into an endpoint config | studio | replace ⚑ |
| `GET /v1/inference/setups` | any role | read-only (last 200 inference_setups, integrity-checked) | studio | keep |
| `POST /v1/inference/setups` | admin or operator role | writes inference_setups + inference_setup_events draft (cap 1000); no endpoint registered | studio | keep ⚑ |
| `GET /v1/inference/setups/{identifier}` | any role | read-only | studio | keep |
| `PATCH /v1/inference/setups/{identifier}` | admin or operator role | writes new setup revision + event (refused once registered/withdrawn) | studio | keep |
| `GET /v1/inference/setups/{identifier}/events` | any role | read-only (last 200 events) | studio | keep |
| `POST /v1/inference/setups/{identifier}/withdraw` | admin or operator role | writes setup state=withdrawn + event | studio | keep |

### Endpoints

4 routes: 4 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/endpoints` | any role | read-only (last 200 endpoints with usage and funding preview) | studio, mcp, internal-ops | keep |
| `GET /v1/inference/endpoints/{name}` | any role | read-only | studio, mcp | keep |
| `GET /v1/inference/endpoints/{name}/monitor` | any role | read-only; reads inference_requests and consented trace reviews, no model call | studio, mcp | keep |
| `POST /v1/inference/endpoints/{name}/readiness` | admin or operator role | calls AWS (STS, Bedrock/SageMaker describe, EC2, TLS probe) with host identity; no model request, no store write | studio, mcp | keep ⚑ |

### Inference budgets

8 routes: 8 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/budgets` | any role | read-only (summaries with live holds/charges) | studio, mcp, internal-ops | keep |
| `POST /v1/inference/budgets` | admin or operator role | writes inference_budgets + budget event (immutable allowance; defines money cap) | studio, internal-ops | keep ⚑ |
| `GET /v1/inference/budgets/{name}` | any role | read-only | studio, internal-ops | keep |
| `GET /v1/inference/budgets/{name}/events` | any role | read-only (audit trail, after cursor) | studio | keep |
| `GET /v1/inference/budgets/{name}/holds` | any role | read-only (held requests, after cursor) | studio | keep |
| `POST /v1/inference/budgets/{name}/state` | admin or operator role | writes inference_budgets.enabled + pause/resume event; resume refused while overrun or review pending | studio | keep ⚑ |
| `POST /v1/inference/endpoints/{name}/budget` | admin or operator role | writes inference_budget_bindings (one-time, immutable endpoint-budget binding) | studio | keep ⚑ |
| `POST /v1/inference/requests/{request_id}/charge` | admin or operator role | writes inference_budget_reservations charge, releases hold, may auto-pause budget; operator-declared, not provider-verified | studio | keep ⚑ |

### Inference credentials

6 routes: 6 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/credentials` | any role | read-only (application and member grants with usage) | studio | keep ⚑ |
| `POST /v1/inference/credentials` | admin only | writes inference_credentials (hash only) + event; returns one-time secret; pins model/budget digests; reserves no money | studio | keep ⚑ |
| `POST /v1/inference/credentials/members` | admin only | writes inference_credentials member grant bound to tenant/team/audience/origin/email; sends no email, no bearer token | studio | keep ⚑ |
| `GET /v1/inference/credentials/self` | inference credential only | read-only; no model request or reservation | studio, external-client | keep |
| `GET /v1/inference/credentials/{identifier}` | any role | read-only (grant detail and access history) | studio | keep |
| `POST /v1/inference/credentials/{identifier}/revoke` | admin only | writes inference_credentials.revoked_at + event; blocks new admissions | studio | keep |

### Inference gateway

3 routes: 3 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `POST /v1/chat/completions` | admin or operator role + inference credential | spends money: provider call (OpenAI/Anthropic/Bedrock/SageMaker/GPU) under budget hold; writes inference_requests, trace | external-client, studio, mcp, sdk, internal-ops | keep ⚑ |
| `POST /v1/inference/batches` | admin or operator role | spends money (managed GPU endpoint): budget holds per item + dispatch, writes inference_requests, starts one packed call | studio, mcp, sdk | keep ⚑ |
| `GET /v1/models` | any role + inference credential | read-only; no discovery request to providers | external-client | keep ⚑ |

### Inference requests

4 routes: 4 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/requests` | any role | read-only (last 50 inference_requests + reservations) | studio, internal-ops | keep ⚑ |
| `GET /v1/inference/requests/{request_id}` | any role + inference credential | read-only; credential callers get minimal own-request receipt | studio, mcp, external-client | keep ⚑ |
| `POST /v1/inference/requests/{request_id}/acknowledge-unknown` | admin or operator role | writes inference_requests.status=unknown + budget event; keeps hold until charge reconciled | studio | keep ⚑ |
| `GET /v1/inference/requests/{request_id}/recovery` | any role | read-only; probes the Postgres advisory lock inference:<uuid> to tell if a local runner is active | studio | keep ⚑ |

### Inference study (local benchmark lab)

12 routes: 12 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/operator/inference-study` | any role | read-only (lists study runs, SageMaker offers, capability flags) | mcp, studio | replace |
| `POST /v1/operator/inference-study` | admin only | starts background local GPU benchmark thread (file lock .gpu.lock, writes run dir); no cloud spend | mcp, studio | replace ⚑ |
| `GET /v1/operator/inference-study/capacity` | any role | read-only (capacity/student-capacity estimate from host reports) | mcp, studio | replace |
| `GET /v1/operator/inference-study/economics` | any role | read-only (cost estimate from installed replay + query prices) | studio | replace |
| `GET /v1/operator/inference-study/heads` | any role | read-only (lists installed compiled model packages, verified against replay) | mcp, studio | replace |
| `POST /v1/operator/inference-study/predict` | admin only | CPU inference in-process on a verified compiled head; no provider requests | mcp, studio | replace |
| `POST /v1/operator/inference-study/predict-batch` | admin only | CPU inference in-process (batch); provider_requests must be 0 | mcp, studio, sdk | replace ⚑ |
| `POST /v1/operator/inference-study/predict-documents` | admin only | CPU model inference in-process on operator host (no provider calls, no persistence) | studio, mcp | replace ⚑ |
| `POST /v1/operator/inference-study/predict-student` | admin only | CPU model inference in-process (distilled student); no provider requests | studio, mcp, sdk | replace ⚑ |
| `GET /v1/operator/inference-study/replay` | any role | read-only (validates installed replay evidence file) | mcp | replace ⚑ |
| `POST /v1/operator/inference-study/sagemaker` | admin only | writes approval file for a staged SageMaker sweep (exclusive create); worker later spends AWS money | studio, mcp | replace |
| `GET /v1/operator/inference-study/shortlist` | any role | read-only (compares completed study runs on disk) | studio, mcp | replace |

### Learning drafts

6 routes: 6 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/training-drafts` | any role | read-only (lists drafts; adds improvement_target from worker profiles file) | studio | keep ⚑ |
| `POST /v1/training-drafts` | admin or operator role | writes training_drafts + audit event; never submits work | mcp, studio, internal-ops | keep ⚑ |
| `GET /v1/training-drafts/{identifier}` | any role | read-only | studio, internal-ops | keep |
| `PATCH /v1/training-drafts/{identifier}` | admin or operator role | writes new draft revision + audit event | studio | keep |
| `GET /v1/training-drafts/{identifier}/events` | any role | read-only (draft audit trail) | studio, internal-ops | keep |
| `POST /v1/training-drafts/{identifier}/plan` | admin or operator role | writes job plan (plans table, draft link, audit) in one transaction; does not apply to cluster | studio | keep ⚑ |

### Local training (local lab)

12 routes: 12 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/local-lora` | any role | reads local worker state | studio, mcp | keep ⚑ |
| `POST /v1/local-lora` | admin or operator role | starts a local worker process; writes run files | studio, mcp | keep ⚑ |
| `GET /v1/local-lora/datasets/{dataset_id}` | admin or operator role (operator_only rejects viewers, including on GET) | read-only | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}` | admin or operator role (operator_only rejects viewers, including on GET) | starts a local worker process; writes run files | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}/preview` | admin or operator role (operator_only rejects viewers, including on GET) | read-only | studio, mcp | keep ⚑ |
| `GET /v1/local-lora/datasets/{dataset_id}/{identifier}/adapter` | admin or operator role (operator_only rejects viewers, including on GET) | reads adapter files from local disk | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}/{identifier}/evaluate` | admin or operator role (operator_only rejects viewers, including on GET) | runs local evaluation in a worker | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}/{identifier}/predict` | admin or operator role (operator_only rejects viewers, including on GET) | runs local inference in a worker | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}/{identifier}/select` | admin or operator role (operator_only rejects viewers, including on GET) | writes selection record | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/datasets/{dataset_id}/{identifier}/stop` | admin or operator role (operator_only rejects viewers, including on GET) | signals the worker process | studio, mcp | keep ⚑ |
| `GET /v1/local-lora/{identifier}/adapter` | any role | reads adapter files from local disk | studio, mcp | keep ⚑ |
| `POST /v1/local-lora/{identifier}/stop` | admin or operator role | signals the worker process | studio, mcp | keep ⚑ |

### Managed training runs

29 routes: 28 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/managed-runs` | any role | read-only (run snapshots) | mcp, studio | keep |
| `POST /v1/managed-runs` | admin or operator role | spends money: admits run, places compute+request holds, wakes controller to start SageMaker/K8s job | mcp, studio, external-client | keep ⚑ |
| `GET /v1/managed-runs/budget-sessions` | any role | read-only (active runs tied to a request budget, incl. pending shutdowns) | mcp, studio | keep |
| `GET /v1/managed-runs/catalog` | any role | read-only (capacity, holds, budget summary, model catalog; ?include_workspace_policy adds role/policy) | mcp, studio, internal-ops | keep |
| `GET /v1/managed-runs/drafts/{identifier}` | any role | read-only (draft readiness/blockers, linked runs) | studio, external-client | keep |
| `POST /v1/managed-runs/drafts/{identifier}` | admin or operator role | spends money: same as POST /v1/managed-runs, from a saved draft revision | studio, external-client | keep ⚑ |
| `POST /v1/managed-runs/drafts/{identifier}/prepare` | admin or operator role | read-only (quote against a saved draft revision; no reservation) | studio, external-client | keep ⚑ |
| `POST /v1/managed-runs/inference-budget` | admin or operator role | writes inference budget record (spend cap) in the workspace store; no GPU or holds | studio | keep ⚑ |
| `POST /v1/managed-runs/prepare` | admin or operator role | read-only (quote and approval digest; no reservation or GPU allocation) | mcp, studio | keep |
| `POST /v1/managed-runs/verify-connection` | admin or operator role | calls external provider: reads customer cloud account, storage and optional GPU quotas; allow_setup path; no allocation or holds | mcp, studio | keep ⚑ |
| `GET /v1/managed-runs/{identifier}` | any role | read-only (run snapshot, optional compare_to and synthetic cases; may include admin-only fields) | mcp, studio, external-client | keep |
| `GET /v1/managed-runs/{identifier}/adapter` | any role | read-only (hashes adapter files, returns bound manifest) | mcp | keep |
| `GET /v1/managed-runs/{identifier}/adapter-review` | any role | read-only (reviews LoRA safetensors rank/layers, hashes adapter pair) | studio, mcp | replace ⚑ |
| `GET /v1/managed-runs/{identifier}/adapter/{filename}` | any role | streams verified adapter file; writes download audit record (record_download) | mcp, studio | keep ⚑ |
| `GET /v1/managed-runs/{identifier}/artifact` | any role | read-only but hashes exported model files to verify the manifest (long IO) | studio | keep ⚑ |
| `GET /v1/managed-runs/{identifier}/events` | any role | read-only (run audit events: seq, at, action, actor) | studio | keep ⚑ |
| `GET /v1/managed-runs/{identifier}/files/{filename}` | any role | streams verified model weights; writes download audit record (record_download) | studio, external-client | keep ⚑ |
| `GET /v1/managed-runs/{identifier}/metrics` | any role | read-only (reported training metrics from the run journal) | mcp, studio | keep |
| `GET /v1/managed-runs/{identifier}/recheck` | any role | read-only (quote for a held-out evaluation) | mcp, studio | keep |
| `POST /v1/managed-runs/{identifier}/recheck` | admin or operator role | spends money: admits a held-out evaluation run (compute + request holds), wakes controller; stops before publication | mcp, studio | keep ⚑ |
| `GET /v1/managed-runs/{identifier}/recheck-plan` | any role | read-only (prices missing full-test checks for candidate runs; no reservation) | mcp, studio | keep |
| `GET /v1/managed-runs/{identifier}/samples` | any role | read-only (intermediate development results; prompts/answers only for admins) | mcp, studio | keep |
| `GET /v1/managed-runs/{identifier}/serve` | any role | read-only (serving quote with start token; reserves nothing) | mcp, studio | keep |
| `POST /v1/managed-runs/{identifier}/serve` | admin or operator role | spends money: admits a serving session child run with compute + request holds, wakes controller | mcp, studio | keep ⚑ |
| `POST /v1/managed-runs/{identifier}/stop` | admin or operator role | writes stop request on journal run, disables its inference endpoint; controller wake tears down compute | mcp, studio, external-client | keep |
| `POST /v1/managed-runs/{identifier}/training-meter/verify` | admin only | read-only toward holds (verifies billable time and cleanup for a held job against provider evidence) | mcp, studio | keep |
| `GET /v1/managed-runs/{identifier}/training-steps` | any role | read-only (private save receipts, optional storage totals) | mcp, studio | keep |
| `POST /v1/managed-runs/{identifier}/training-steps/cleanup-preview` | admin or operator role | read-only preview of private save receipts, current page file sizes and newest step integrity | mcp, studio | keep |
| `POST /v1/managed-runs/{identifier}/training-steps/verify` | admin or operator role | read-only toward the run (verifies one retained step, cannot start or modify a job); reads checkpoint files | mcp, studio | keep |

### Model decisions

6 routes: 6 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/decisions/policies` | any role | read-only (LIMIT 200, re-verifies each digest) | studio | keep ⚑ |
| `POST /v1/decisions/policies` | admin or operator role | writes decision_records row (content-addressed, idempotent) | studio | keep ⚑ |
| `GET /v1/decisions/policies/{identifier}` | any role | read-only | studio | keep ⚑ |
| `GET /v1/decisions/scorecards` | any role | read-only (LIMIT 200, re-verifies each digest) | studio | keep ⚑ |
| `POST /v1/decisions/scorecards` | admin or operator role | writes decision_records scorecard (content-addressed) from a learning report + policy | studio | keep ⚑ |
| `GET /v1/decisions/scorecards/{identifier}` | any role | read-only | studio | keep ⚑ |

### Model names

7 routes: 7 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/aliases` | any role | read-only (inference_aliases) | studio, mcp, internal-ops | keep |
| `POST /v1/inference/aliases` | admin or operator role | writes inference_aliases + inference_alias_events (immutable revision 1) | studio | keep ⚑ |
| `GET /v1/inference/aliases/{name}` | any role | read-only | studio | keep |
| `GET /v1/inference/aliases/{name}/events` | any role | read-only (revision history, after cursor) | studio | keep |
| `POST /v1/inference/aliases/{name}/promote` | admin or operator role | writes new alias revision (inference_aliases/events); no compute started | studio | keep ⚑ |
| `POST /v1/inference/aliases/{name}/rollback` | admin or operator role | writes new alias revision restoring an older target | studio | keep ⚑ |
| `POST /v1/inference/aliases/{name}/state` | admin or operator role | writes new alias revision (enabled true/false); existing requests may finish | studio | keep ⚑ |

### Plans and Kubernetes (legacy)

18 routes: 9 keep, 9 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/cluster/check` | any role | calls cluster (kubectl get nodes and storageclasses, read-only) | studio | replace ⚑ |
| `GET /v1/cluster/profiles` | any role | read-only (cluster_profiles, integrity re-hash) | studio, internal-ops | keep ⚑ |
| `POST /v1/cluster/profiles` | admin or operator role | writes cluster_profiles (content-addressed, ON CONFLICT DO NOTHING); no cluster access | studio | keep ⚑ |
| `POST /v1/inference/open-models/search` | admin or operator role | read-only; no downloads, endpoint probes or spend | studio, mcp | keep ⚑ |
| `GET /v1/plans` | any role | read-only (plans table) | studio, internal-ops, external-client | keep ⚑ |
| `POST /v1/plans` | admin or operator role | writes plans table (renders Kubernetes manifests and digest); no cluster access | studio | replace ⚑ |
| `DELETE /v1/plans/{plan_id}` | admin or operator role | applies to cluster: kubectl delete namespace (PVCs and Secrets lost); marks plan deletion_requested | studio | replace ⚑ |
| `GET /v1/plans/{plan_id}` | any role | read-only (plan plus source eligibility check) | studio | keep ⚑ |
| `POST /v1/plans/{plan_id}/apply` | admin or operator role | applies to cluster: kubectl apply --server-side of the plan manifests; can start a paid GPU workload | studio | replace ⚑ |
| `POST /v1/plans/{plan_id}/approve` | admin or operator role | writes plan status draft to approved after digest, integrity and source-eligibility checks; no cluster access | studio | keep ⚑ |
| `GET /v1/plans/{plan_id}/events` | any role | read-only (plan audit events) | studio | keep ⚑ |
| `GET /v1/plans/{plan_id}/manifests` | any role | read-only; returns YAML (full export requires source eligibility) | studio | keep ⚑ |
| `GET /v1/plans/{plan_id}/preparation` | any role | read-only; renders namespace and PVC manifests, no cluster write | studio | replace ⚑ |
| `GET /v1/plans/{plan_id}/results` | any role | calls cluster (kubectl logs of evaluation job) and writes cached report on first call | studio | replace ⚑ |
| `GET /v1/plans/{plan_id}/status` | any role | calls cluster (kubectl get deployment/job, read-only) | studio | replace ⚑ |
| `GET /v1/providers` | any role | read-only static catalog | studio | keep ⚑ |
| `POST /v1/providers/configuration` | admin or operator role | read-only; validates ProviderComparison and returns config, no provider or credential access | studio | replace |
| `GET /v1/release-check` | any role | calls cluster (kubectl observe, log report) and may write report cache; changes no production state | studio | replace ⚑ |

### Platform and health

4 routes: 4 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /healthz` | any role | read-only; 503 while draining | internal-ops | keep ⚑ |
| `GET /livez` | any role | read-only; stays 200 while draining | internal-ops | keep |
| `POST /v1/operator/drain` | admin only | sets process-local one-way draining flag: later writes 503 and /healthz 503 until restart | internal-ops | keep ⚑ |
| `GET /v1/session` | any role | read-only | studio, mcp, internal-ops | keep ⚑ |

### Recorded training

3 routes: 3 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/training-records` | any role | read-only (training_records page, cursor by rowid, digest re-check) | studio | keep |
| `POST /v1/training-records` | admin or operator role | writes immutable training_records row (idempotent by job identity; 409 if contents differ) | none (tests/docs only) | keep ⚑ |
| `GET /v1/training-records/{identifier}` | any role | read-only (digest + schema re-check) | studio | keep ⚑ |

### Release rollout

5 routes: 5 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/aliases/{name}/rollout` | admin or operator role (viewers rejected on GET) | read-only (alias route, rollout_attempts, stage health) | mcp, studio | keep |
| `POST /v1/inference/aliases/{name}/rollout/apply` | admin or operator role | writes alias route + rollout_attempts (Postgres); runs read-only provider/capacity evidence checks | studio | keep ⚑ |
| `POST /v1/inference/aliases/{name}/rollout/preview` | admin or operator role | read-only (computes approval_sha256, no writes) | studio | keep |
| `POST /v1/inference/aliases/{name}/rollout/reviews` | admin or operator role | writes candidate request grade (rollout_health, Postgres) | studio | keep |
| `POST /v1/inference/aliases/{name}/rollout/shadow` | admin or operator role | spends money: one paid inference request via InferenceService.complete (request hold/settlement) and writes shadow review | studio | keep ⚑ |

### Trace credentials

5 routes: 5 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/trace-credentials` | any role | read-only (credential metadata, no secrets) | studio, internal-ops | keep ⚑ |
| `POST /v1/trace-credentials` | admin only | writes trace_credentials (hash only) + event; returns one-time secret; cap 500 | studio | keep ⚑ |
| `GET /v1/trace-credentials/self` | trace credential only | read-only; does not consume record quota | sdk | keep ⚑ |
| `GET /v1/trace-credentials/{identifier}` | any role | read-only (policy, usage, events) | studio | keep |
| `POST /v1/trace-credentials/{identifier}/revoke` | admin only | writes trace_credentials.revoked_at + event (idempotent) | studio | keep |

### Trace delivery

1 routes: 1 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/inference/trace-delivery` | any role | read-only; returns process-local best-effort counters of the in-process TraceClient | studio, internal-ops | keep ⚑ |

### Trace outcomes

1 routes: 1 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `POST /v1/trace-outcomes` | admin or operator role + trace credential | writes trace_outcomes (idempotent on outcome id+payload; max 16 per trace); no content read-back for credentials | sdk, studio, external-client | keep |

### Trace review

15 routes: 14 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/traces` | any role | read-only; cursor page (after) of captured traces with content for operator identities | studio, mcp, internal-ops | keep ⚑ |
| `POST /v1/traces` | admin or operator role + trace credential | writes traces row (idempotent on trace_id+payload), consumes credential rate limit, appends trace_events | sdk, studio, external-client | keep |
| `POST /v1/traces/environment-plan` | admin or operator role | read-only preview: snapshots approved traces, environment id, digest, blockers; no model calls | studio, mcp | keep ⚑ |
| `POST /v1/traces/environments` | admin or operator role | writes retained environment artifact files plus trace_exports receipt and environment_built events; no model calls | studio, mcp | keep ⚑ |
| `GET /v1/traces/environments/{identifier}/updates` | any role | read-only; finds compatible approved feedback and previews a new environment version; no model calls | studio | keep ⚑ |
| `POST /v1/traces/example` | admin or operator role | writes a synthetic trace record (random trace_id, consent policy built from caller identity) | studio | replace ⚑ |
| `POST /v1/traces/exports` | admin or operator role | writes trace_exports receipt (content-addressed, idempotent) and 'exported' trace_events; capacity capped | studio | keep |
| `GET /v1/traces/exports/{identifier}` | any role | records the download authorization in the consent store (write) and returns a ZIP of private source content | studio | keep ⚑ |
| `GET /v1/traces/retention` | any role | read-only; status of the in-process trace retention sweeper and stored counts | studio, internal-ops | keep ⚑ |
| `POST /v1/traces/retention/check` | admin or operator role | deletes expired trace content (batch purge); writes trace_events and trace_retention_state; 503 if cleanup unavailable | studio | keep |
| `GET /v1/traces/{identifier}` | any role | read-only; full trace record with content, review, outcomes and events | studio | keep ⚑ |
| `GET /v1/traces/{identifier}/impact` | any role | read-only; finds exports, environments, datasets and runs affected by a trace | studio | keep |
| `GET /v1/traces/{identifier}/related` | any role | read-only; up to 100 linked request steps in same tenant/project/evidence kind | studio | keep |
| `POST /v1/traces/{identifier}/review` | admin or operator role | writes traces status/review (approve or reject), trace_events; approve builds training task; deletes dependent reply reviews | studio | keep ⚑ |
| `POST /v1/traces/{identifier}/revoke` | admin or operator role | removes trace content, sets status revoked, writes trace_events; blocks future downloads and linked use | studio | keep ⚑ |

### Trained models

6 routes: 6 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/trained-models` | any role | read-only (managed runs journal) | studio, mcp, external-client | keep |
| `GET /v1/trained-models/{identifier}` | any role | read-only (run, receipts, serving state) | studio, mcp, external-client | keep |
| `GET /v1/trained-models/{identifier}/compare/base` | any role | read-only; saved base check, starts no work | studio, mcp, external-client | keep ⚑ |
| `GET /v1/trained-models/{identifier}/compare/{candidate}` | any role | read-only; saved score deltas | studio, mcp, external-client | keep ⚑ |
| `GET /v1/trained-models/{identifier}/compare/{candidate}/matched` | any role | read-only; inspects matched settings and receipts, starts no work | studio, mcp | keep ⚑ |
| `GET /v1/trained-models/{identifier}/comparisons` | any role | read-only; one snapshot of saved scores, starts no work | studio, mcp, external-client | keep ⚑ |

### Training inputs

2 routes: 2 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/plans/{plan_id}/training-inputs` | any role | read-only (re-checks plan, source eligibility, dataset hash) | studio | keep |
| `GET /v1/plans/{plan_id}/training-inputs/download` | any role | writes training_inputs_exported audit event; returns zip of training.jsonl (private data) | studio | keep ⚑ |

### Workflow costs

3 routes: 3 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/environments/reports/{run_id}/cost-plan` | any role | read-only; saved cost plan, current basis and projection; no provider/cloud calls | studio, mcp | keep |
| `POST /v1/environments/reports/{run_id}/cost-plan` | admin or operator role | writes workflow_cost_plans revision (planning estimates only; no spend, routing or budget change) | studio | keep ⚑ |
| `GET /v1/environments/reports/{run_id}/cost-plan/history` | any role | read-only; all saved cost plan revisions | studio | keep |

### Workflow environments

24 routes: 19 keep, 4 replace, 1 retire.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/environments` | any role | read-only; scans artifact dir (max 200 manifests) and checks source eligibility | studio, mcp, internal-ops | keep ⚑ |
| `GET /v1/environments/company-example` | any role | read-only; generates synthetic company snapshots preview, no model calls | studio | replace ⚑ |
| `POST /v1/environments/company-example` | admin or operator role | writes environment artifact files from generated synthetic records; no model calls | studio | replace ⚑ |
| `GET /v1/environments/datasets/{dataset_id}/benchmarks` | any role | read-only; saved scores and charges per dataset version, no model calls | studio, mcp | keep |
| `GET /v1/environments/datasets/{dataset_id}/benchmarks/baseline` | any role | read-only, compares saved results against one baseline without model calls | studio, mcp | keep |
| `GET /v1/environments/datasets/{dataset_id}/benchmarks/changes` | any role | read-only; compares two saved scores per task and repeat, no model calls | studio, mcp | keep |
| `POST /v1/environments/example` | admin or operator role | writes environment artifact files from a 60-task synthetic fixture; no model calls | studio, internal-ops | replace ⚑ |
| `GET /v1/environments/example-file` | any role | read-only; returns the synthetic example content | studio | replace |
| `POST /v1/environments/from-dataset` | admin or operator role | writes a separate environment artifact (files) from an approved dataset; no model calls | studio | keep ⚑ |
| `POST /v1/environments/imports` | admin or operator role | writes environment artifact files (retained copy); replays recorded tool calls; no model calls; 2 MiB cap | studio | keep ⚑ |
| `GET /v1/environments/reports` | any role | read-only; rebuilds up to 100 full reports per call (N+1 reads of ledger/execution) | studio, mcp, internal-ops | keep ⚑ |
| `GET /v1/environments/reports/{run_id}` | any role | read-only; recomputes request accounting, metrics and evaluation from saved report plus inference ledger | studio, mcp, internal-ops | keep |
| `GET /v1/environments/reports/{run_id}/paired-comparison` | any role | read-only; paired differences from saved evidence, no model calls | studio, mcp | keep |
| `GET /v1/environments/reports/{run_id}/regrades` | any role | read-only; previews regrade of saved dev answers and lists saved scorecards; no model calls | studio, mcp | keep |
| `POST /v1/environments/reports/{run_id}/regrades` | admin or operator role | writes environment_regrades (scores, identities, digests only); idempotent on digest; no model calls | studio, mcp | keep |
| `POST /v1/environments/reports/{run_id}/reply-review` | admin or operator role | writes environment_reply_reviews (blind pair assignment and votes); no model calls | studio | keep ⚑ |
| `POST /v1/environments/reports/{run_id}/stop` | admin or operator role | writes environment_runs stop request; queued run cancelled, running run stops before next authorization | studio, mcp | keep |
| `GET /v1/environments/reports/{run_id}/task-economics` | any role | read-only; cost per correct on-time trial from saved evidence, no model calls | studio, mcp | keep |
| `GET /v1/environments/worker` | any role | read-only; status and queue counts of the in-process comparison worker thread | studio, internal-ops | keep ⚑ |
| `GET /v1/environments/{identifier}` | any role | read-only; loads environment manifest plus source eligibility | studio, mcp | keep ⚑ |
| `GET /v1/environments/{identifier}/activity` | any role | read-only; lists comparisons, learning drafts and job plans for this exact environment version | studio | keep |
| `POST /v1/environments/{identifier}/benchmark-plan` | admin or operator role | read-only preview: model contracts, budget holds, approval_digest, worker status; no model calls | studio, mcp, internal-ops | keep ⚑ |
| `POST /v1/environments/{identifier}/benchmarks` | admin or operator role | synchronous: spends money on model requests inside the HTTP call; writes report; no Stop control | none (tests/docs only) | retire ⚑ |
| `POST /v1/environments/{identifier}/runs` | admin or operator role | queues background comparison; worker sends task data to model providers and spends held funds (max 4 active) | studio, mcp, internal-ops | keep ⚑ |
| `POST /v1/environments/{identifier}/verify` | admin or operator role | read-only replay of recorded tool calls and reference answers; no model calls | studio, mcp, internal-ops | keep ⚑ |

### Workflow evaluation rules

3 routes: 3 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/environments/evaluation-policies/{identifier}` | any role | read-only; one frozen rule set with integrity check and admitted run id | studio | keep |
| `GET /v1/environments/{identifier}/evaluation-policies` | any role | read-only; final-test preview options, existing rules and matching cost plans; no model calls | studio | keep |
| `POST /v1/environments/{identifier}/evaluation-policies` | admin or operator role | writes workflow_evaluation_policies (frozen criteria; client UUID id gives idempotency); no model calls | studio | keep ⚑ |

### Workspace budget

8 routes: 7 keep, 1 replace.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/workspace-budget` | any role | read-only (budget versions, holds, managed compute profile) | studio, mcp | keep |
| `POST /v1/workspace-budget` | admin only | writes workspace_budget_versions (append-only policy, expected_revision and profile digest guards); changes spend caps | studio, mcp | keep ⚑ |
| `GET /v1/workspace-budget/aws-billing` | admin only | read-only labels from the managed ledger; no AWS calls | studio, mcp | keep ⚑ |
| `GET /v1/workspace-budget/compute-holds` | admin only | read-only (managed compute reservations ledger) | studio, mcp | keep ⚑ |
| `GET /v1/workspace-budget/notice` | admin only | read-only (most urgent budget alert) | studio | keep |
| `GET /v1/workspace-budget/preview` | admin only | read-only; computes amounts for a proposed reset day without saving | studio, mcp | keep |
| `GET /v1/workspace-budget/request-holds` | admin only | read-only (inference budget reservations joined to requests) | studio, mcp | keep |
| `GET /v1/workspace-budget/storage` | admin only | read-only filesystem walk of the workspace data dir (<=100k entries, 5s); no file contents read | studio, mcp | replace ⚑ |

### Workspaces and members

7 routes: 7 keep.

| Route | Access | Side effects | Callers | Decision |
|---|---|---|---|---|
| `GET /v1/workspaces` | any role | read-only (control.workspaces, workspace_members) | studio, mcp | keep |
| `POST /v1/workspaces` | admin only | writes control.workspaces, admin membership and audit; provisions a Postgres workspace schema (max 16) | studio, mcp | keep ⚑ |
| `POST /v1/workspaces/{space}/invitations` | admin or operator role | writes control.workspace_members (pending, 7-day expiry) and audit; sends no email | studio, mcp | keep |
| `POST /v1/workspaces/{space}/invitations/{identifier}/accept` | admin or operator role | writes control.workspace_members (pending to active) and audit | studio, mcp | keep |
| `GET /v1/workspaces/{space}/members` | admin only | read-only (control.workspace_members) | studio, mcp | keep |
| `DELETE /v1/workspaces/{space}/members/{identifier}` | admin or operator role | marks membership removed (or cancels invite); disables budget emails, clears billing contact; audit | studio, mcp | keep |
| `PATCH /v1/workspaces/{space}/members/{identifier}` | admin or operator role | writes member role; demotion also disables budget emails and clears billing contact; audit row | studio, mcp | keep |
