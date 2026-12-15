# Workflow environments and post-training

Per Datta, product chat, 8 December 2026: make it easy to build RL environments from traffic,
enterprise data, systems and tools, benchmark them, set up evals and focus on post-training.
FC-32 implements the first recorded-path workflow. Live traffic capture and live tools are separate.
FC-34 adds native workflow SFT and rejects workflow RL runs with no reward contrast, following Datta's
8 December request to verify that the post-training path actually works.

## Test answers that change over time

In Studio, open **Environments → Preview example → Create environment**.
Open **Data, tools and training files → Check recorded paths** to verify
all 192 cases. This creates no model requests. Use **Compare models** for
a separate measured run with a reviewed budget and a tool protocol.

The same example is available through the CLI and the authenticated API.

```bash
uv run faraday env company-example --project inventory

curl -fsS -H "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$BASE_URL/v1/environments/company-example"
curl -fsS -H "Authorization: Bearer $FARADAY_API_TOKEN" \
  -H "Content-Type: application/json" -d '{"project":"inventory"}' \
  "$BASE_URL/v1/environments/company-example"
```

The generator uses 24 fictional companies. It accepts only a project
name. The four tasks count engineers, count employees, count open orders
and sum units past their ship date. Fixed SQL queries run against dated
in-memory records. For the example company one engineer leaves and four
start on December 15. The November answer is 100 and the December answer
is 103. Each question, recorded tool call, source digest and reference
answer stays with its snapshot. The grader requires the requested date
and metric, then the exact number. Reusing an earlier answer can fail
even when the question is otherwise identical.

All dates for a company stay together. The 128 training cases use 32
question variants. Development has 24 cases and the test set has 40,
with four distinct phrasings in each of those partitions. Repeated
dates test changing facts. They do not provide independent evidence of
language coverage. Only the training partition feeds the SFT and
workflow RL files. No employee directory, real orders, customer question
text or live database connection enters this generator.

This example replays two frozen dates. To add another period, generate
a new source version and preserve previous records and grades. A
production connector needs permission to read an as-of snapshot and a
reviewed definition for each measure. Do not reuse a company answer
across versions, or let a model execute arbitrary SQL.

### Run a small model locally

With the training extra installed and a trusted local copy of a
mean-pooling sentence encoder such as all-MiniLM-L6-v2, run
`uv run --extra training faraday env company-eval /path/to/encoder`.
The encoder must have safetensors weights and a compatible tokenizer.
The command generates the synthetic dataset in memory. It uses the
mean cosine similarity to the training phrasings to select one of
four measures for each distinct question. It reads the result from
the requested snapshot each time. Ties, wrong tools and incorrect
answers count as misses. Model loading, selection and total run times
are reported separately. The total for each split includes selection
and replay. This tests a closed set of questions with explicit dates.
It does not measure general SQL generation or update any weights.

## Start without cloud setup

Open **Environments** in Studio and choose **Try an example**. It builds 60 synthetic ERP/code
tasks with 32 training, 10 development and 18 test cases. **Check recorded paths** validates the
reference actions and grader without calling a model. The same entry point is available locally:

```bash
uv run faraday env example
uv run faraday env list
uv run faraday env show ENV_ID
uv run faraday env verify ENV_ID
```

Nothing in these commands provisions infrastructure, sends model requests or accesses live systems.
The package lives in the configured tenant's local source store. It includes file hashes,
data-use declarations, original source IDs, review references, group splits and a portable
standard-library `environment.py` runtime. Files are immutable and verified before use/download.

After checking a baseline, use **New SFT draft** to draft native tool-call SFT. It teaches each
reviewed action and final answer, rather than only answering from prefilled tool results. Compare the
exported model before trying **New RL draft**. Both use `train.grpo.jsonl` from the training
partition. Cloud setup and its approved budget can be added when the plan is ready to run. See
[training](training.md#workflow-rl) for loss masking, sequence limits and the no-reward-signal gate.

## Resume a workflow

Per Datta, Compute build chat, 9 December 2026: keep the workflow easy to resume and make cost,
data permissions and unfinished setup clear. **Open environment** now brings its comparisons,
learning drafts and training job plans together. **Back to workflow** returns from a comparison,
learning draft or linked job plan. The overview uses the exact environment ID and training-file
hashes, never a shared display name. An older job plan remains visible after its draft is revised
or moved to another environment; a draft's current revision appears with its current data version.

The next action opens a saved running comparison, reviews the latest report, or prepares a first
baseline. It does not recommend training based on a completed-run badge. Reports show evaluated
and planned task counts, recorded tool coverage, conservative budget holds and manually recorded
charges. Synthetic evidence stays labeled. These figures do not prove production quality or
total operating cost. Saved drafts, approvals and submitted plans do not establish completed
training, exported weights or private serving.

`GET /v1/environments/{id}/activity` supplies up to 50 recent comparisons, 50 current learning drafts
and 50 training plans for that version. Filtering occurs before the limit. Each collection reports
truncation, unreadable rows and load errors; unavailable data is not represented as an empty successful
read. Source permission status is rechecked. A read never contacts a model or cluster, reserves funds,
submits work or replays a request. The response contains summaries, not task/trace content, weights
or credentials. It requires operator access; application-scoped credentials cannot use it.

Reopening or **Refresh workflow** fetches new activity. The page is a bounded view of recent saved
records, not an atomic cross-service audit or automatic cluster monitor. Current source permissions
gate each subsequent operation separately. No serving lineage is inferred from model names: model
export, quality/cost qualification, private serving and recovery still need their own evidence.

## Import reviewed work

For examples already in the Trace inbox, choose **Use reviewed traces**. Select
one workflow, preview its train/dev/test groups and data approvals, then build
directly into the workspace. The package is a separate copy with its own retention;
inbox expiry or withdrawal keeps the files but blocks new linked managed use.
Review affected work from the source trace. No ZIP download, manual JSONL
transfer or cloud setup is needed. [Guided build and recovery behavior](trace-inbox.md#build-an-environment-in-studio).

Use `examples/environment.yaml.template` as the configuration for
`faraday env build environment.yaml traces.jsonl`, or paste JSONL in Studio. Use enough independent
groups to populate all three splits. A group should represent the business entity that could leak
between tasks, such as an order, customer or repository. Hashing `(split_seed, group)` keeps related
tasks together; duplicate IDs and normalized inputs are rejected before splitting. This is not semantic
duplicate detection. Keep the same group definitions and seed across dataset versions.

One task per line (formatted below for readability):

```json
{
  "id": "reviewed-order-42",
  "group": "order-42",
  "input": "Look up order 42 and report its availability status.",
  "calls": [{
    "name": "erp.get_order",
    "description": "Read the approved order snapshot by id.",
    "arguments": {"id": "42"},
    "result": {"status": "available"}
  }],
  "expected": "available",
  "metric": "exact_match",
  "review_ref": "Your recorded review reference",
  "approved": true
}
```

`expected` is a reviewed answer, not automatically the output observed in production. Use one
metric per package: `exact_match` trims surrounding whitespace; `json_match` compares canonical
JSON and preserves types. Rewards require every recorded action in order and the matching answer.
No tool calls are required for answer-only tasks. Each task is limited to eight calls and 64 KiB;
individual tool results are at most 16 KiB. Imports allow up to 1,000 tasks. CLI content is bounded
to 8 MiB; Studio/API content is 1 MiB inside a 2 MiB request envelope.

For a sequential chat export choose `format: chat_traces`. Each line has `id`, `group`, `approved`,
`review_ref`, `tools` (function definitions with names/descriptions), and `messages`:

1. One user message with string `content`.
2. Zero or more pairs of one assistant `tool_calls` message and its matching `tool` result.
3. One final assistant message with string `content`.

Tool calls use `{id, type: "function", function: {name, arguments}}`; the result uses
`{role: "tool", tool_call_id, content}`. Arguments can be a JSON object or encoded JSON string.
An optional `reviewed_answer` replaces the original final answer. Parallel calls, system messages,
images and arbitrary telemetry envelopes are not imported. Review/transform those exports first.
This is a deliberately narrow interchange format, not general OpenTelemetry ingestion.

Remove credentials, personal information and unauthorized fields before import. Task review and
data-use approval must be explicit. Tenant, project, permitted principals, rights reference and
approver are operator declarations, not proof of legal rights or per-user authorization. The operator
token can read the approved corpus and held-out answers. Storage remains customer/operator managed;
company sign-in and automatic trace-inbox expiry are available; distinct reviewer roles and
retention across imported datasets/models remain open. Inference content is captured only when
its endpoint has an explicit field-level policy. Only explicitly imported reviewed traces enter
the environment package; capturing a trace does not approve or import it.

## Benchmark with a request budget

The comparison preview also shows **Trace recording** for each endpoint: off,
metadata, or the explicitly selected content fields and retention. An endpoint's
capture project and data origin must match the environment. If content is enabled,
its complete source-use policy must match too. A mismatch blocks the comparison
before any request or budget reservation; choose an appropriately configured endpoint.
This does not change the provider's logging or retention.

Comparison request IDs are journaled with their environment and dev/test partition
before dispatch. Captured requests are **evaluation evidence** and cannot be approved
as training examples or included in managed trace exports. This applies to development
and test comparisons, including requests that fail. Investigate a failure using the
report's **Review requests → Open captured trace** link when capture reached the inbox.
The trace links back to its report. Capture remains opt-in and best-effort; an absent
link is not proof that capture was disabled or that no model request occurred.

Existing comparison journals are indexed when the operator upgrades. Saved capture
digests, review history and files do not change. Older approved comparison captures
are blocked from new exports and linked managed training/evaluation use. Already
downloaded copies and models require separate review; arbitrary reimports with new
identities and semantic duplicates are not automatically identified. Inspecting test
failures can itself influence future choices: keep a fresh independent test set for
the final model decision.

Register inference endpoints and attach an inference budget first. In Studio open **Inference**
and select **Benchmark** on a model, or start a comparison from **Environments**. Choose the
workflow, baselines and dev/test partition, then review destinations and the maximum allowance.
The selected model stays checked. Development is the default partition while iterating.
Only **Run comparison** dispatches requests. Studio selects JSON actions when any selected
endpoint lacks native tool support. Native tool calls remain the CLI and API default; register
support and a template reference on every endpoint before using that protocol. Protocol,
repetitions and load settings are available under **Tools, repeats and load test**. CLI equivalents:

```bash
# Preview only: no model requests
uv run faraday env benchmark ENV_ID --model baseline --model candidate --max-cases 3
# Explicitly permit this bounded run after reviewing destinations and limits
uv run faraday env benchmark ENV_ID --model baseline --model candidate --max-cases 3 --run
uv run faraday env report RUN_ID
```

The request bound sums `(recorded calls + final answer)` across every scheduled trial, including
repeats and warm-up. It is checked against endpoint allowances and shared budget availability before
dispatch. Each call then reserves funds atomically through the existing inference service. Requests
are never retried automatically. A provider error, exhausted limit, stop or dispatch deadline stops
new calls; already-authorized requests may finish and incur charges. Their ledger outcomes are
retained before the worker finalizes the report. Use development tasks while iterating; reserve test
tasks for the final comparison.

### Repeated and concurrent workflow trials

In Studio, expand **Repeat and load-test** when choosing models. The defaults remain one pass and
one concurrent task. Both the recorded runner and Harbor use the same approved schedule and guarded
dispatch. Each model runs in its own batch at the same configured concurrency. The seed fixes task
and model batch order; completion order depends on response times. Changing the schedule, concurrency,
warm-up or deadline changes the approval digest and requires a new review.

| Setting | Default | Limit |
| --- | --- | --- |
| Independent tasks per model | 3 | 1–20 from the selected held-out partition |
| Repeats per task | 1 | 1–10 measured rounds |
| Concurrent tasks | 1 | 1–4; cannot exceed the endpoint/budget limits or selected task count |
| Warm-up tasks per model | 0 | 0–5, capped at the selected task count |
| Order seed | 0 | 0–4,294,967,295 |
| Dispatch deadline | 600 seconds | 1–600 seconds across the full run, including orchestration |
| Model requests | 24 | At most 256 across all models, warm-up and measured trials |

```bash
# Preview only. Review the exact request/hold allowance before permitting a run.
uv run faraday env benchmark ENV_ID --model baseline --model candidate \
  --max-cases 3 --repetitions 3 --concurrency 2 --warmup-cases 1 \
  --seed 7 --max-requests 64 --deadline-seconds 300
```

Warm-up is separate from measured quality, latency and throughput, but its requests and recorded
charges still count. Provider caches are not cleared or independently verified. Repeated trials
measure variation, not additional independent quality examples. Reports retain batch, phase and
round identity for each case and request. Comparison trace captures remain evaluation-only.

The results table shows completed measured trials per second using the sum of that endpoint's
measured batch wall times, including Harbor startup and verification. Per-trial rollout p50/p95
exclude that orchestration time. Both include recorded tool-result replay, not live ERP/tool calls.
This is a closed-loop recorded-workflow load test, not a fixed-arrival-rate capacity test or a
vendor performance claim. Throughput stays unavailable for interrupted work or missing batch timing.

The endpoint receives task instructions, available tool names/descriptions/argument names, and tool
results only as it requests the correct recorded actions. It never receives the reference answer.
Native mode supplies the same `act(action_json)` function schema and reset prompt as workflow RL.
Call `act` once per turn with `action_json` containing `{"tool":"erp.get_order","arguments":{"id":"42"}}`,
then `{"final":"available"}`. Responses use native assistant/tool messages with matching call IDs.
Plain text is an `invalid_tool_call` in native mode, not silently treated as an action. Parallel or
malformed provider calls fail the request and stop the run; no unreviewed tool can execute.

For text-only endpoints, explicitly select **JSON actions** or pass `--protocol json_actions`.
That legacy mode expects the bare JSON action as response text. Existing saved reports without a
protocol remain labeled JSON actions. Never mix protocols when attributing a score difference to training.
Existing API callers that expect the old text wrapper must now send `protocol: "json_actions"`.
Any unrecorded tool/argument/order is **out_of_coverage**, with zero reward.
That means the recording cannot evaluate the action; it does not prove that the action is incorrect
in the live system. Recorded outcomes cannot establish live authorization or live-world success.

Reports retain outcomes, request IDs, timing, usage and token estimates, not raw prompts or answers.
They also retain the protocol/runtime/schema hashes, registered model revision, declared template
reference/hash and endpoint generation limits. Template and revision declarations are not verification
of a remote provider's actual weights or formatting. Expand **Models and templates** to review them.
Full token costs are unknown when usage or prices are missing. Ledger holds remain until charges are
reconciled, including failed/unknown calls. These local allowances do not cap provider invoices or
represent total operating costs. No result automatically promotes a model or changes a release gate.

Studio comparisons run in the background. The report updates once a second while open; closing
the panel or reloading does not stop the run. One worker executes one comparison at a time, with
at most four active or queued runs. Each run keeps its approved dispatch deadline (600 seconds by
default). The queue does not reserve funds in advance. Source permissions, endpoint availability,
credentials and budget are checked again when work starts, and before each request as applicable.

**Stop after current requests** saves a stop request. Queued work is cancelled without dispatch.
For running work, stop and request authorization serialize through the same database transaction:
an already-authorized call may finish, but no next call is authorized. Stopping is idempotent and
does not release budget holds or retry requests. A stop arriving after the final authorization can
leave a completed run. Request IDs and the inference ledger are the evidence for possible charges.

The worker holds a lifetime filesystem lock on this single operator's local block volume. On
shutdown it cancels queued work, requests running work to stop, and waits up to five seconds. It
keeps the lock until the worker thread exits. After a process restart, unfinished managed runs
become **interrupted**; even queued runs are never dispatched automatically. Inspect requests and
holds, then preview and approve a new run. This is not a distributed queue or automatic recovery.

Preview with `POST /v1/environments/{id}/benchmark-plan`. Submit to `/{id}/runs` with the same
choices, `approved: true`, `approved_plan` set to the preview's `approval_digest`, and a unique
`Idempotency-Key` UUID. A `202` response records admission, not model success. The approval binds
the environment, model and budget contracts, protocol and request allowance; changing any of
these requires a new preview. Dynamic availability is checked separately. Reusing a run ID is
rejected; after an uncertain response, GET its report rather than submitting a new ID blindly.
`GET /v1/environments/worker` reports worker availability and queue counts.

Studio shows this checked-at snapshot before submission, including available slots; it is not a
reservation or a model/network connectivity test. Refresh the preview to recheck availability and
budget without making model calls. Previews keep machine-readable `issues` alongside legacy
`blockers` text. Saved execution issues distinguish paused endpoints/budgets, missing credentials,
insufficient funds/request allowance, incompatible tool support, unavailable artifacts and withdrawn
source permission. Diagnostics contain fixed messages and validated configuration names, never
exception text, credentials, task inputs or provider response bodies. Older reports may have no issues.

Admission failures use HTTP 409 with `comparison_admission`: `state` is `rejected` when this attempt
created no run, or `existing` when its ID already has a report; `run_id` identifies the submission and
`issues` explains rejection. Duplicate identity is checked before capacity or changing setup gates.
A network error or generic server failure may occur after admission and has no rejection guarantee.
Studio keeps such attempts locked for saved-report inspection. It never retries automatically.
Confirmed rejection clears the checkbox and requires a fresh preview; terminal reports offer
**Review a new comparison**, which restores choices but requires a new approval before any call.

`POST /v1/environments/reports/{run_id}/stop` saves a stop request. On the same operator host,
`faraday env stop RUN_ID` does the same without starting another worker. `faraday env report RUN_ID`
reads results and execution events. The existing `/{id}/benchmarks` API and `faraday env benchmark
--run --run-id UUID` remain synchronous for compatibility; they have no managed Stop control.

API: `/v1/environments` for listing, `/imports` for imports, `/{id}/verify` for reference checks,
`/{id}/benchmark-plan` for previews and `/{id}/runs` for approved background execution.
Reports live at `/v1/environments/reports/{run_id}`. All require operator authentication. Artifact downloads
use `/v1/data/artifacts/environments/{id}/files/{filename}`.

## Train, then compare again

Studio's **Compare results** table shows each endpoint's passed/planned tasks,
recorded-path rollout p50/p95, and recorded model cost per passed task. The API and
downloaded report include the same versioned `comparison_metrics` projection.
Reopening a report uses one current execution/request/charge ledger snapshot; reading
the table never invokes a model or changes a charge. Blocked or failed provider requests are
shown separately. A model with only blocked requests is **Not measured**, not a zero quality
score. Incomplete provider results cannot produce a quality, speed or cost-per-pass winner.

Percentiles use the nearest-rank method over measured cases, including failed
answers and coverage gaps. They appear only after the whole run finishes and every
planned case has a finite timing. These are case-start-to-recorded-rollout-end times:
they exclude queueing, Harbor setup/verification and live ERP/tool execution. Missing
historical timings, unverified Harbor cases and interrupted runs remain unavailable.
This is not a load test or an independently controlled host-performance comparison.

Model cost per passed trial divides **all** that endpoint's recorded request charges,
including warm-up, by its passed measured trials, so failed work is not discarded. It stays unavailable while the
run, attribution, request outcomes, holds or charge reviews are incomplete, or when
there are no passing tasks. An explicitly reviewed zero charge is distinct from an
unknown charge. Holds and token-price estimates never stand in for final charges.
These operator-entered charges are not provider-verified and exclude training, review,
hosting, storage and other operating costs. No winner or release recommendation is
derived from this table; retain the full-cost and independent-quality gates in the
[competitive benchmark plan](competitive-benchmark.md).

Choose **Cost plan** on a saved comparison to add training, hosting, review and other
expenses at low, expected and peak volume. [Workflow cost plans](workflow-costs.md)
keep missing inputs unknown, bind assumptions to reviewed charges, and retain each
saved version. They are planning estimates, not a provider price or performance claim.

From an environment choose **Teach this workflow** or **Create workflow RL plan**. The form selects
the training partition and verified hash. Compute can be connected later; image, storage, model,
limits and budget still need operator configuration before submission.

| File / method | Purpose |
| --- | --- |
| `train.sft.jsonl` / `sft` | Teach reviewed final answers given recorded tool observations; does not teach native tool-call sequences |
| `train.grpo.jsonl` / `sft_env` | Teach native calls one reviewed step at a time; only the assistant action receives loss |
| `train.grpo.jsonl` / `grpo_env` | Training-only task envelopes for the local TRL environment adapter |
| `dev.tasks.jsonl`, `test.tasks.jsonl` | Held-out workflow action comparisons |
| `dev.eval.jsonl`, `test.eval.jsonl` | Answer-only evals with recorded observations already supplied |

Stage only the selected training export on the dataset PVC. A `grpo_env` plan uses the existing
training spec with `method: grpo_env`, the dataset hash and ordinary model/output mounts; it needs
no learned-reward checkpoint. Effective batch size must be divisible by `num_generations`.
The positive KL penalty, step limit, completion-token limit, job deadline and compute-budget gates
also apply. The runtime rejects non-training envelopes, mixed spec provenance and duplicate task IDs.
Hashes attest the selected file, not that an operator has never relabeled held-out data.

The adapter reuses the pinned [TRL 1.19 environment API](https://huggingface.co/docs/trl/v1.19.0/grpo_trainer).
Each rollout gets a reset environment with the selected training task ID, one `act(action_json)` tool,
and a terminal reward. Unknown actions and invalid JSON fail closed. Answer acknowledgements reveal
neither the grade nor the reference. There is no arbitrary Python tool/reward execution or network access.
TRL's API is experimental; a local model must have a supported tool-calling chat template and response
parser. The package checks that the complete reference path fits the completion-token budget (including tool observations), and that prompt plus allowance fits the sequence limit before training.

Native benchmarks and TRL share the initial prompt, `act` schema, replay state and grader. HTTP carries
JSON-encoded function arguments and tool IDs; TRL consumes parsed arguments and constructs its own tool
messages. The reward adapter replays the emitted transcript and requires one call per assistant turn
plus the matching observation. Parallel calls, missing/truncated observations and fabricated results
receive zero, even if TRL's internal tool runner reached a correct answer. Benchmarking ends on the
final `act` call; TRL can generate a suffix after it, which does not change the terminal reward.

Training resolves TRL's prefix-preserving template before token-budget preflight, exports that template
with the merged model, and records its SHA-256, the protocol contract and generation settings in
`training-report.json`. Use the same exported template for baseline and candidate serving. Request
limits, tokenization, sampling and provider templates still need qualification; shared action semantics
do not establish identical token sequences on every server. This adapter reports `verifiable_reward_rl`;
learned human-feedback rewards use the separate [RLHF path](training.md).

See [native-tool qualification](native-tool-qualification.md) for an offline protocol demonstration
and a pinned Qwen/vLLM recipe. FC-33 adds this path; FC-9 still requires actual model/GPU results.

The local SFT smoke test runs two optimization steps, verifies changed LoRA weights and reloads the
merged model. The random tiny-model RL test must instead write a no-reward-signal diagnostic and export
no candidate. These check compatibility, not useful learning. Qualify a real model/GPU, untouched
eval set, reward hacking, deployment boundaries and full costs before a customer rollout.

Comparison reports include a metadata-only request log: endpoint, task ID, step, attempt ID,
current inference-ledger status, safe failure reason and money holds. Attempt IDs are journaled
before inference admission. An ID alone does not prove reservation, dispatch or a charge.
Only an explicitly recorded rejection before reservation is shown as blocked before reservation.
A missing historical ledger record stays unconfirmed. An existing reservation always takes
precedence over a repeated attempt's rejection.

The report reads execution, request and charge evidence in one database snapshot. Recorded holds,
operator-entered charges and unreconciled requests update when the report is reopened or refreshed.
Pending, failed and unknown requests retain their holds; a provider failure is not evidence of no
charge. Reconciliation remains explicit and requires billing evidence, the current charge revision
and a stopped/settled request. Acknowledging an unknown outcome does not retry it or release funds.
Studio links each attempt to request inspection, budget review and the original comparison. The
full download includes every recorded attempt; the visible log shows the latest ten.

Diagnostics use fixed codes and text. Source content, tool arguments, prompts, responses,
credentials and exception text are not added to the comparison report. AWS identity/access/network
checks have safe explanations, but these records do not qualify a private route or a model deployment.
The compatibility field `request_accounting.not_reserved` counts absent inference ledger records;
use `request_evidence` to distinguish a confirmed rejection from incomplete historical evidence.
