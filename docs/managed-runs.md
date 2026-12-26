# Managed model runs

Per Datta, Compute build chat, 9 December 2026: accept approved data through an API,
train and evaluate a model, then host it behind the same inference API. Infrastructure
belongs to the operator. Data services and customer VPC deployment are optional.

The managed-run API now connects approved data, TRL training, verified model exports,
held-out text evaluation and bounded inference. A real synthetic CPU qualification
exercises this sequence through the authenticated API, including restart and stop.
Managed compute requires an enabled operator profile. Qualify the GPU lifecycle
for each deployment before accepting work. Workflow RL uses recorded actions.
Live tool execution, aliases and rollback remain separate work.

## Use Studio

To use your own AWS account, Azure subscription, Google Cloud project or
private GPU cluster, [connect a dedicated operator](customer-compute.md) first.

Before you upload examples, Studio checks the smallest compute hold for
guided AWS LoRA training and evaluation. If the balance is too low, you can
still prepare data. Workspace admins can review holds for finished runs.
The minimum covers two 60-second stages plus cleanup. Review the exact
quote before starting. Opening the form reserves nothing.

Open **Training → New run**. Choose a prepared dataset, registered base model,
method and separate training/serving compute allowances. Recipe, evaluation and
time limits live in Advanced settings. SFT and DPO use LoRA; reward training records
feedback provenance, and GRPO requires a registered, verified reward model. For recorded
tool calls, open **Environments → your workflow → Review run**. The cost review
shows the serving limits and the exact API request before starting.

The run detail shows recorded stages, completed optimizer steps/loss, held-out
evaluation scores, exported model files and a **Try model** action once evaluation
passes. It never invents percent completion or live loss charts. Try model opens
the existing inference client with streaming off; it does not send a request.
Model files are verified before download. For large weights, **Save to disk**
streams each file with your current sign-in on supported browsers. You can
also [copy a verified download command](model-inventory.md#saved-models).

If a start response is interrupted, Studio checks the original run ID once.
When the run exists, Studio opens it. Otherwise, **Upload and train** shows
the ID, model and approved limit. Choose **Check status** to look again
without reserving anything. The same controls are available in **Training**.

Only **Retry same request** resends the approved request. It keeps the same
ID, settings and review hashes. If the first request never arrived, a retry
can start the run and reserve its budget. Status checks and retries run one
at a time. Reloading clears the saved request in this tab. Choose **Copy run ID**
before reloading. Paste the full ID in **Training → Search runs** or
**Search workspace** with or without hyphens. If the run is missing from
the latest 100 results, select **Look up run by ID**. This checks
`GET /v1/managed-runs/{id}` in the current workspace without starting a job.
If you cannot open the job, verify workspace access before submitting again.

Stop disables inference immediately. Studio shows worker cleanup and
unreconciled compute holds separately.

Drafts and advanced job plans remain accessible below the run list. If managed
compute is unavailable, Studio offers data preparation and learning drafts without
claiming a run can start. A local CPU profile is explicitly labeled synthetic-only.

### Review a run from an upload

In **Upload and train**, check the development examples before starting a run.
If all of them repeat the training wording after folding case, whitespace and
digit runs, add a separate set of differently worded requests. This diagnostic
uses only training and development data. It does not inspect the reserved tests.

For supervised or preference LoRA, open **LoRA settings** to change the step
count, batch size, gradient accumulation or adapter rank. Turn off **Short
answers** first if that preset is selected. Each edit discards the estimate.
**Review run** checks the saved dataset again without reserving compute.
Check the new estimate before starting. **Reset to defaults** restores the
workspace recipe.

An incomplete reply counts as an error even if the returned text looks correct.
When available, the run details and MCP `training_status` separate incorrect
answers from errors using aggregate `evaluation.failure_counts`. For example,
`length_limit` means generation reached the output limit. Check whether training
taught the model to finish its answer before raising that limit. Any evaluation
error keeps inference off. Older runs can show only a total error count.

### Raw order safety checks

Managed text evaluations recognize [shipment worksheets](answer-checks.md)
with the printed release rule and all four fields. For these worksheets,
the operator sets `raw_order_min_score` in the approved compute profile
after agreeing on a threshold above zero and at most one. An omitted value
keeps launch blocked before any reservation. The API preview still shows
the estimated hold and `raw_order_review.min_score` as `null`. Studio explains
the block and MCP issues no approval. A profile change requires a new quote.

Use exact match and set `evaluation.max_samples` to cover the full test
split. Check the printed rule against each worksheet's expected answer.
The higher of the workspace and run minimum applies separately to the
overall score and the order subset. Correct answers on other tasks cannot
offset missed orders.
A single unsafe shipment or a response outside `ship` and `hold` also
blocks inference. Read `progress.evaluation.raw_orders` in the API or
`evaluation.raw_orders` in MCP for the counts. Restarts require a passing
safety receipt for the same test data under the current minimum.

For a model evaluated exclusively on these worksheets, send one user
message with the printed rule and all four fields. Invalid requests return
HTTP 422 before reservation. On mixed models the check applies to messages
with the printed rule. Other tasks keep their own input format.

The managed inference gateway checks each model reply against the worksheet.
Disagreement, extra text or truncation returns HTTP 409 (`order_review`).
Review the order manually. The gateway withholds the answer, records failed
usage and makes no replacement prediction or automatic retry. An explicit
batch returns no answers if one fails. Independent requests grouped by the
scheduler keep separate outcomes. Evaluation still measures unmodified model
outputs, including unsafe decisions.

This check covers the managed text route for those specific worksheets.
It cannot certify a free-form request or a Harbor task. Use the separate
[blind order comparison](lora-quality-protocol.md#compare-raw-order-decisions-before-release)
to establish improvement against base models and benchmark costs.

## Choose a GPU

Studio shows **GPU** in the upload review and the training form when SageMaker
offers approved instances. **Automatic** keeps the operator's priority order or
tries the lowest reviewed hourly price first for each stage. Select an exact
instance for a controlled hardware comparison. That limits training, evaluation
and subsequent serving of these weights to that type. If capacity is unavailable,
the run cannot switch to another type. Automatic placement uses the operator's
pool ceiling. When the operator has [approved a lower training ceiling](managed-aws.md#a-smaller-hold-for-a-single-instance-type)
for a specific type, selecting it can reduce the hold for training and evaluation.
The cleanup windows stay the same. The advanced form keeps your entered limits.
Use **Reduce hold** to apply the lower amounts.

If the shortest automatic run exceeds the budget, **Upload and train** can
offer a single GPU type. Select **Review L4 only** for an L4 offer, then review
the new quote. If needed, preview a shorter time per stage with zero serving
requests. Training still requires a separate approval. A shortened run can
hit its deadline before evaluation finishes.

The operator may approve up to five single-GPU options across G5 (A10G)
and G6 (L4). Both families support `xlarge`, `2xlarge` and `4xlarge` in
Studio. A larger host in the same family still has one GPU. It can use a
different capacity pool. Check both regional quotas, the workload policy,
training and serving prices, and the reservation ceiling before enabling a
new size. Existing profiles keep their current choices.

### Retry an AWS capacity failure

In **Upload and train** or **New run**, review the run and select
**Retry once if AWS has no serving GPU** to authorize one extra session.
Studio shows the additional ceiling and total limit. This option starts
off and appears only for eligible, fully funded synthetic text SFT runs.
With zero requests, select **Retry once if AWS has no evaluation GPU**.
The retry grades the same saved checkpoint privately and stops, even on
a passing score. Both options exclude raw-order checks, drafts, training
from saved weights, and customer compute.

If AWS confirms a capacity failure before grading, Studio waits for cleanup,
then rechecks the original weights, permissions, GPU selection, worker, test
set and budget. The original holds remain. The extra compute hold applies
only when the new session is admitted. It has its own time limit and must
start within the original serving window. It keeps the same request count
and idle timeout. A stop on the original also stops its automatic retry.
Use **Open retry session** to see the evaluation and the new session’s charges.

For a compact API or MCP quote, set `retry_on_capacity` to `true` for
synthetic SFT. The expanded request includes `capacity_retry_usd` and
the workflow limit covers both attempts.

To compare both choices side by side, add `?include_capacity_retry=true` to
`POST /v1/managed-runs/prepare`. The ordinary request stays unchanged.
When an offer is returned, review `capacity_retry.workflow.limits_usd.combined`.
To approve it, add `capacity_retry_usd` with the exact string from
`capacity_retry.max_serving_usd` to the expanded `request` and send
`capacity_retry.workflow.version_sha256` in `X-Faraday-Workflow-SHA256` at
submission. Keep the reviewed profile header. Follow
`progress.capacity_retry.run_id` on the original, or `capacity_retry.run_id`
in MCP `training_status`. A `blocked` reason means no automatic session was created.

If no automatic session was created after a capacity failure, open the saved
model and choose **Retry with saved weights** when available.
Review the new serving quote. Studio records one linked session against the
current budget and keeps the original job and its holds intact. The session
must pass the original held-out test before it can accept requests. The
original request, runtime and idle limits still apply. Evaluation-only jobs
remain private.

For the API, read `compute_rate.instance_types` from
`GET /v1/managed-runs/catalog` in the same workspace. Omit `instance_type`
for automatic placement. If a listed type fits the model, include it in
`POST /v1/managed-runs/prepare`. For example, if the list includes
`ml.g5.xlarge`:

```json
{
  "name": "order-check",
  "dataset": "APPROVED_DATASET_SHA256",
  "model": "REGISTERED_MODEL_NAME",
  "method": "sft",
  "instance_type": "ml.g5.xlarge",
  "lora_rank": 8
}
```

Check the returned `request.instance_type`, training settings and both holds.
A preview never reserves a GPU. After review submit the returned `request`
unchanged. Changing placement requires a new request ID. The worker checks
the actual instance before accepting the training output or using the endpoint.
A catalog entry does not guarantee live capacity.

## Use the managed API

Configure `FARADAY_MANAGED_PROFILE` on the operator with the path to a JSON
`ManagedProfile`. The catalog is host-owned; API callers cannot change destinations,
images, credentials or mount paths. With no profile, the API stays available for data
preparation and drafts, and managed submissions return a clear configuration error.

1. Import approved JSONL using `POST /v1/data/imports`, then prepare independent
   partitions with `POST /v1/data/datasets`.
2. Read `GET /v1/managed-runs/catalog` for registered model names and the reviewed
   compute rate. Keep one UUID for a submission; replaying it with identical choices
   returns the same run. Changing its choices returns a conflict.
3. Submit the following to `POST /v1/managed-runs` with the workspace authentication:

```json
{
  "id": "f52e8367-48c5-4e02-a9c3-a229271248d6",
  "name": "review-model",
  "source": {"kind": "datasets", "id": "REVIEWED_DATASET_SHA256"},
  "model": "REGISTERED_MODEL_NAME",
  "recipe": {"method": "sft", "max_steps": 100},
  "evaluation": {"metric": "exact_match", "min_score": 0.9},
  "max_training_usd": "5.00",
  "max_serving_usd": "2.00",
  "training_timeout_seconds": 3600,
  "serving_seconds": 1800,
  "serving_requests": 100
}
```

The values above are examples. To review the run before starting it, send the
request to `POST /v1/managed-runs/prepare`. This step reserves nothing. Submit the
returned `request` unchanged with its `profile_sha256` in the
`X-Faraday-Profile-SHA256` header. Studio requires the header on both direct and
draft launches. Operator token clients can still submit standard runs directly
unless the request includes development checks, starts from saved weights or
uses a customer AWS account with per-GPU prices or uses a lower pinned GPU
ceiling. These cases require a
reviewed workflow version.

For reviewed requests to `POST /v1/managed-runs`, also send
`workflow.version_sha256` in `X-Faraday-Workflow-SHA256`. Studio sends this pin
from a checked plan. The server checks it before reserving compute.
If the catalog includes `compute_rate.gpu_rates`, compare those prices to the
quote's `gpu_rates`. The workflow version covers the price sheet, including its
region, review date and both stages. An added, removed or changed sheet
requires a new review, even if the maximum hold stays the same. A retry
with the same ID and body checks the original version, even after a rollout.
Keep both headers on a retry. If settings changed (HTTP 409), refresh the catalog
and review a new quote.
If the response was lost, look up the original ID first. Retry only the original
ID, body and pins together. Lookup and stop work even after a profile change.

In Studio, open **Run plan** on the training preview or a saved run. Select
**Compare settings** to see which steps an edit affects. The API accepts
`?compare_to=<run-id>` on both prepare and run detail. A change to the training
data changes training and downstream checks. A grader change leaves the training
inputs intact. The version identifies settings, independent of the run name,
ID, live balance and progress. Older runs without a version remain readable.

`workflow.limits_usd` shows the training limit, one shared compute limit for
evaluation and serving, and the allowance for future inference requests.
`combined` is their sum. Compute is held on admission. Inference is held as
requests arrive. Read `compute` for current holds and recorded charges.
To inspect a plan with a busy worker or insufficient funds, use
`POST /v1/managed-runs/prepare?include_blocked=true`. Check `launch_blocked`
and `next_action`. If the run is blocked, `launch_blocked` reports the first
failure for older clients. The ordered `launch_blockers` list reports every
applicable limit from the same snapshot as `allowances`. A runnable plan omits
both fields. A failed policy or validation check can still stop the preview.

- For `requests` and `compute`, ask the operator to check outstanding holds and
  limits. For `workspace` and `project`, an admin can review monthly Budgets.
  Each money check reports `required_usd`, `available_usd`, `over_limit_usd`
  and `shortfall_usd`. With $2 already over a cap and $5 needed, the gap
  is $7. Never sum the gaps. The same spending can count against several caps.
- For `active_runs`, wait for a slot. This check carries no dollar amounts.

A blocked SageMaker preview can include `request_fit` when fewer inference
requests would fit every reported limit. It gives the largest lower
`serving_requests` count, the resulting `inference_hold_usd` and the new
`total_hold_usd`. This works for drafts too. Change only `serving_requests`
and prepare again. Zero saves the model after evaluation and stops serving.
The suggestion keeps the GPU, time limits, training and tests unchanged.

Recheck the same form after a change. Previews never reserve funds or queue
work. Submission verifies permissions and capacity again.

### Compare answers before the final step

In **New training run**, choose LoRA SFT with a reviewed text dataset. For a
100-step run, set **Check progress every (steps)** to 25, then choose
**Check run & view API request**. Review steps 25, 50 and 75 and the token
limit before starting. Set the interval to 0 to turn checks off in Studio.

For the API example above, add `"sample_every_steps": 25` to `recipe`.
For the compact request use the top-level field with `method` set to `sft`.
Call `POST /v1/managed-runs/prepare`, review `workflow.development_samples`
and submit the returned request with both headers. A run with development
checks requires a matching workflow version even with an operator token.

- Each check uses the same first one to three development prompts. Their
  expected answers and the final test set stay with the operator. Repeated
  prompts across these splits block the preview.
- The single training worker generates up to 24 tokens per answer at one to
  eight intermediate steps. The preview includes the total token limit.
  Generation uses time within the training timeout and can increase actual
  compute charges or leave less time to finish. It adds no worker, checkpoint,
  separate inference charge or increase to the approved hold.
- Open **Development checks** on the run, select **View results** and choose
  a prompt. Compare matches and lengths across steps. A token limit flag
  means the answer may be cut short. Only the final evaluation can qualify
  the model for serving. SageMaker delivers checks with the training output.
  A shared training volume can deliver completed checks during training.
- `GET /v1/managed-runs/{id}/samples` returns the schedule and per-step
  results. Workspace admins can select **Show prompts and answers**. That
  request uses `?include_text=true` and requires an admin or the operator
  token. The report is encrypted in the output. Its key stays with the
  private training inputs. Protect both locations.
- Access is checked when opening results and again before returning them.
  Stopped runs cannot be read. An isolated worker checks its local stop
  marker and deadline between tokens. It cannot see a remote permission
  change until the controller stops it. The sampling window ends at the
  run's creation time plus its training timeout, including time in queue.
  Missing results do not trigger another job.

### Reuse matching weights

Studio looks for a passing model on SageMaker or a
[connected customer cluster](customer-compute.md#stop-and-reuse-a-checkpoint)
when you review training. It
checks up to ten matching runs in this workspace, including runs outside the
recent list. The data, training recipe, model snapshot and evaluation must
match. A revoked source, failed check or changed grader prevents the shortcut.

The preview may include a `saved_model` suggestion. It carries no approval.
A new training submission always trains. Choose the separate option to skip
training, even if the full training request exceeds the available budget.

| Suggested action | What to do |
| --- | --- |
| `reuse` or `wait` | Open **View session** or read `GET /v1/managed-runs/{session_id}`. Existing request and time limits apply. |
| `saved` | With zero serving requests, open **View saved run** to inspect the existing evaluation. |
| `start` | Choose **Review inference**. The new quote keeps the requested session duration and request count. |

For `start`, call `GET /v1/managed-runs/{run_id}/serve` with the suggested
`serving_seconds`, `serving_requests` and `prefer_warm=true`. Use the saved
training run ID. Recheck the artifact digest. A session may already have
started since the preview. A fresh session needs separate approval of the
current quote, verifies the archive and runs the held-out check again before
enabling inference. Requests have their own allowance.

Add `include_blocked=true` to inspect the limits when a new session
would exceed a budget. A blocked review returns `action: "blocked"`,
`reserved: false` and `launch_blockers`. It omits `quote_sha256`. If
`request_fit` is present, the suggested request count still covers at
least one request. Change only `serving_requests` and get a fresh quote.
Keep `prefer_warm=true` to find a session that started during review.

In **Models → Start inference**, choose **Use 2 requests and recheck**
when two requests fit. **Recheck limits** keeps the original count after
a budget change. Neither option starts a GPU. Review the current terms
before choosing **Start serving** or **Schedule GPU**.

Poll `GET /v1/managed-runs/{id}`. `serving` includes the model name to use at
`POST /v1/chat/completions`; no endpoint is published when evaluation fails.
Use `POST /v1/managed-runs/{id}/stop` to block new requests and begin cleanup.
Read the verified receipt at `GET /v1/managed-runs/{id}/artifact` and download its
listed model/adapter files from `GET /v1/managed-runs/{id}/files/merged/{filename}`
or `/files/adapter/{filename}`. Verify file hashes against the receipt. These are
portable weights, not resumable optimizer checkpoints.

### Start from a saved learning draft

In **New learning draft**, choose a base model from the registered models supporting
the selected method. **Choose later** keeps model selection optional; **Enter a model
manually** preserves advanced and not-yet-registered choices. Changing methods or
refreshing the catalog never replaces a saved model silently. An unavailable choice
stays visible with an explanation, and a catalog outage does not prevent saving.
Compute readiness and model compatibility are checked again before admission.

In Studio, open **Training → Drafts → Resume → Review training run**. The saved
name, data version, model, method and step count appear together; review budget,
evaluation and optional tuning settings before selecting **Start run**. No cluster,
image, mount or credentials belong in this form. Managed compute must already be
connected by the operator. Advanced Harbor job plans remain available separately.

API clients can read `GET /v1/managed-runs/drafts/{draft_id}` for readiness and the
latest 100 linked runs, including runs from earlier revisions. This read never
reserves money or dispatches work. Readiness is advisory: admission checks the
current source permissions, profile, capabilities, budget and capacity again.

In **Review training run**, select **Check run & view API request**. Studio checks
the saved revision and shows the compute and request allowances without starting
a job. **Copy JSON** copies the compact submission body. Editing the form clears
the preview. Check again before copying a revised request.

**Run from your terminal → Copy API commands** works for new runs and saved drafts.
Set `FARADAY_URL` to the trusted API origin and `FARADAY_API_TOKEN` to your
operator credential in Bash or Zsh. The pasted function includes your workspace
path, run ID, recipe options, budget and version headers. It contains no browser
credentials. Defining it makes no requests.

| Command | Effect |
| --- | --- |
| `faraday_run draft` | Read readiness and linked runs for a saved draft. |
| `faraday_run check` | Refresh the preview. Review the limits and any blockers before proceeding. |
| `faraday_run start` | Submit the reviewed request. This can reserve funds and start compute. |
| `faraday_run status` | Look up this run, including after a lost reply. |
| `faraday_run stop` | Request shutdown. Check status until cleanup finishes. |

Both `check` and `start` verify the reviewed profile and workflow. If either
changes, reopen Studio and review again. A stopped run can still hold funds.
Check `compute[].held_usd` and `recorded_charge_usd` in the status response.
Holds remain until the operator [reconciles each stage](#find-outstanding-compute-reservations).

For saved drafts, send the compact body below to
`POST /v1/managed-runs/drafts/{draft_id}/prepare?include_blocked=true`.
The response includes `learning_draft` with ID, digest and revision. Its expanded
`request` is for inspection. Submit the **original compact body** to
`POST /v1/managed-runs/drafts/{draft_id}` with the profile and workflow headers
described above. Use one run UUID across both requests, the saved draft's
`expected_digest`, and the normal budget, evaluation and timing fields.
Omit `name`, `source`, `model`, `recipe.method` and `recipe.max_steps`; the server
binds these from the reviewed draft in the admission transaction. Those overrides
are rejected, including nested recipe overrides. For example:

```json
{
  "id": "6f567ad2-e533-4f3c-a189-5a4335c780f1",
  "expected_digest": "REVIEWED_DRAFT_SHA256",
  "max_training_usd": "5.00",
  "max_serving_usd": "2.00",
  "training_timeout_seconds": 3600,
  "serving_seconds": 1800,
  "evaluation": {"metric": "exact_match", "min_score": 0.9}
}
```

Amounts are illustrative, not approved spending. Reuse the exact POST URL, run ID
and body after an interrupted reply. A matching retry returns the recorded run even
if the draft was subsequently edited or compute disconnected. Changed choices or a
changed draft digest require review and a new submission ID. The run's
`learning_draft` records its original ID, digest, name and revision; editing a draft
never rewrites that provenance. Source withdrawal continues to block execution and
inference, including for a run recovered by idempotent retry.

SFT, DPO, reward-model training and reward-based GRPO use the existing training
adapters. `reward` requires `feedback_origin` and `feedback_ref`; `grpo` requires a
registered `reward_model` whose receipt verifies its provenance. A reward classifier
finishes at `artifact_ready`, without a chat endpoint. For the AWS qualification
workspace, see [Harbor training](#harbor-training).

## Harbor training

The workspace operator must enable `harbor_workflows` on a synthetic-only AWS
profile, disable thinking, install the pinned Harbor runtime, select the Harbor
workflow engine, and allow the method on a compatible model. Both GPU images
must understand the workflow artifact. The managed protocol uses text JSON
actions with recorded tool results. No calls reach a live ERP.

### Try a workflow from the CLI

Start with one decision such as reading an order status. A table of orders
alone is missing the task, the tools used and the correct answer. For each
reviewed example, keep an ID, a group (such as the order ID), the instruction,
each tool call with arguments and recorded result, the expected answer, and
the approval and review reference. Keep related examples in the same group.
Use the real data origin and only data approved for training and evaluation.

Set `TENANT` and `PROJECT` to your workspace values. The example generates
synthetic records. Checking the package runs locally and reports split sizes,
leakage checks and the test request count without uploading records.

```sh
uv run scripts/harbor_orders.py --tenant "$TENANT" --project "$PROJECT" > workflow.json
uv run examples/managed_lora.py check-workflow workflow.json
```

In a trusted shell, set `FARADAY_WORKSPACE` to the HTTPS origin and
`FARADAY_API_TOKEN` to the operator token. If required, also supply
`CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`. Import saves the workflow.
You can then open it in **Environments** or prepare a plan from the terminal.
Check the quote and make sure the test request limit covers every action.

```sh
uv run examples/managed_lora.py import-workflow workflow.json > imported.json
uv run examples/managed_lora.py preview plan.json "$(jq -er .environment imported.json)" \
  --method grpo_env --name harbor-rl --metric exact_match --steps 32 \
  --batch-size 4 --gradient-accumulation-steps 1
```

Only `uv run examples/managed_lora.py submit plan.json` starts paid training.
Use `uv run examples/managed_lora.py status plan.json` to follow the same run.
For demonstration-only training choose `--method sft_env`.

### Play Night Shift before training

Schedule a telescope when a slot can disappear between lookup and booking.
Each of 48 synthetic targets has three versions. The first site accepts,
the first site is taken and a backup fits, or the backup falls one minute
short. The last case requires deferring the observation. A correct guess
without the recorded tool calls earns zero.

```sh
uv run scripts/harbor_observatory.py --play > night-shift.html
uv run scripts/harbor_observatory.py --tenant "$TENANT" --project "$PROJECT" > workflow.json
uv run examples/managed_lora.py check-workflow workflow.json
```

Open the HTML file and select **Play example** or try the controls yourself.
It embeds just the 21 development cases and the outcomes from Studio's
replay grader. All actions are offline. An unsupported tool call ends the
attempt. The JSON import contains the full set, including the 99 training
cases and 24 held-out cases. All versions of a target stay in one split.
To vary the windows, pass the same integer `--seed` to both generator calls.

For a candidate such as
[Nemotron Nano 4B v1.1](https://huggingface.co/nvidia/Llama-3.1-Nemotron-Nano-4B-v1.1),
check a reviewed local tokenizer before spending compute. The check uses the
managed prompt template and verifies that each action survives encoding and
decoding, including the final report. It reads no weights and needs no GPU.

```sh
uv run --with transformers --with jinja2 scripts/harbor_observatory.py --check-tokenizer "$TOKENIZER_DIR"
```

A tokenizer check alone cannot establish model quality or GPU compatibility.
The operator must verify the licensed weights and enable the model for
`grpo_env` in the workspace. Follow the import and preview steps above with
`--model "$MODEL_NAME" --requests 0` on the preview. Confirm the base
model in the quote. The full Harbor gate needs 80 action requests across
all 24 test cases. With 32 steps the first 16 teach the actions with LoRA
and the next 16 use grouped rollouts. Inspect reward contrast and policy
updates before interpreting the held-out score.

### Practice recovery after a booking fails

Generate a separate synthetic environment.

```sh
uv run scripts/harbor_recovery.py --tenant "$TENANT" --project "$PROJECT" --seed 675 recovery.json
```

Choose a fresh seed for an independent experiment and lock the splits before training.
Keep previous test groups out of the training pool. Changing the seed alone
does not guarantee new targets.

Each target presents four cases. The first booking succeeds, a valid backup
succeeds, the backup is one minute short, or both sites refuse. Each case
appears with raw durations and with spare minutes calculated from the same
durations. Availability is learned only through a reservation. Report each
display separately so the arithmetic hint cannot hide a regression.

The 640 training, 64 development and 128 test tasks contain disjoint targets.
There are 16 test targets with eight variants each. A full pass needs 448
action requests per model. The score requires every tool call and the final
answer. A 90% goal requires at least 58 of 64 in each display. Compare the
starting adapter, supervised checkpoint and RL checkpoint on the same draw.
Do not tune on these results and reuse the draw for a release claim.

### Use the HTTP API

1. Set `API` to the Studio origin and supply your operator token through `TOKEN`.
   Use your workspace's tenant and project. The fixture makes 160 synthetic
   orders with independent groups.
2. Review the quote, including both holds, the model and the evaluation gate.
   The first two commands import data and prepare the run without starting compute.

```sh
python scripts/harbor_orders.py --tenant "$TENANT" --project "$PROJECT" |
  curl -fsS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  --data-binary @- "$API/v1/environments/imports" > orders.json
jq '{name:"harbor-rl", dataset:.id, method:"grpo_env", metric:"exact_match",
     lora_rank:16, max_steps:32, batch_size:4, gradient_accumulation_steps:1}' orders.json |
  curl -fsS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  --data-binary @- "$API/v1/managed-runs/prepare" > quote.json
jq . quote.json
```

After approval, submit the unchanged request once. Retry only with the same ID
and body. Read the phase, training counts, gate result and measured compute
estimates from `GET /v1/managed-runs/{id}`.

```sh
profile=$(jq -er '.profile_sha256' quote.json) || exit 1
plan=$(jq -er '.workflow.version_sha256' quote.json) || exit 1
jq .request quote.json |
  curl -H "X-Faraday-Profile-SHA256: $profile" -H "X-Faraday-Workflow-SHA256: $plan" -fsS -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  --data-binary @- "$API/v1/managed-runs"
```

`sft_env` uses all steps for demonstrations. `grpo_env` starts with supervised
LoRA, then uses the remaining half of the steps for grouped policy rollouts.
A complete path earns one point. The worker withholds weights if no group
shows reward contrast or no policy update occurs. The isolated learner uses
Faraday's recorded path rules. A separate Harbor job replays the full test split
against the merged model, checking every tool call and final answer. The
evaluation request limit must cover all calls and final answers. Harbor failure
or a missed threshold blocks serving. These are verifiable rewards.

For human feedback, choose **Training → New run → RLHF 1** or prepare
`method: reward` using a preference dataset, `feedback_origin: human` and a
review reference. Use the saved reward model name in **RLHF 2** or
`method: grpo` with the same base and dataset. Synthetic-only profiles reject
a human origin. Training on generated preferences is labeled synthetic RL.

## Operator setup and recovery

The `ManagedProfile` schema separates the model catalog, compute placement, full
reviewed hourly compute rate, profile reservation cap and existing inference budget.
Use a new profile name for an explicitly reviewed configuration change; existing
profile identities are immutable. Restore a run's exact profile to reconcile it.
Do not switch profiles while active runs need cleanup.

For Kubernetes, configure an explicit context, tenant-labeled namespace, pinned
training image, `ReadWriteMany` artifact PVC, controller namespace/pod selector and
qualified training/inference GPU pools. Mount the same artifact volume on the operator
at `shared_root`. Preload verified models at `models/{sha256}`. The operator's
records live in Postgres, separate from shared artifact storage.
Enable the existing write and network-isolation gates only after qualification.
Required namespaced permissions cover Jobs, ConfigMaps, Secrets, Services, policies,
PVC reads and pod observation; namespace ownership must also be readable.
On AWS, use [the setup bundle and doctor](managed-aws-setup.md) to prepare that wiring.

Kubernetes supports reviewed synthetic uploads for the matching project.
For company examples, explicitly enable `compute.kubernetes_customer_uploads`
in a reviewed profile. The profile and operator must both attest network
isolation. Operator writes must be enabled and the context must match. Check
`customer_uploads` in the catalog before sending rows. For a [customer compute
account](customer-compute.md#upload-and-train), include the reviewed
`X-Faraday-Profile-SHA256` header. This switch controls new
reviewed uploads. Existing dataset permissions still govern access to stored data.
The [MCP setup guide](workspace-mcp.md#choose-compute) covers target selection.

Training pods mount only their model and training partition read-only, and their
output directory writable. They never receive the held-out dataset. Candidate pods
mount verified weights read-only, use a private ClusterIP service and accept traffic
only from the configured controller selector. Both worker kinds have finite Job
deadlines, no retries and a durable exclusive start claim. Existing GPU nodes are not
required for admission: a qualified autoscaling pool may schedule a pending Job, and
pending time still counts toward its deadline. This does not provision a GPU pool.

Operation contracts and intents are committed before dispatch. After a lost response,
the controller adopts only matching named resources and UIDs; absent uncertain work
is never recreated. Cleanup uses foreground deletion with UID preconditions and
checks remaining worker pods. Unconfirmed termination leaves the run in `attention`.
An interrupted evaluation is not automatically replayed. Submitted stop requests and
current source eligibility are checked before dispatch and every new inference hold.

The `local-qualification` backend must explicitly use zero GPU and zero external
compute rates and accepts synthetic data only. It uses real offline CPU subprocesses,
independent lifetimes, private credentials and the same API/journal. It is a test
backend, not a customer-data or production cloud fallback. Abrupt supervisor failure
may require operator reconciliation; no unrelated PID is signaled during recovery.

In **Training**, expand the compute budget to see available funds, active holds,
finished holds by stage and recorded charges. Select a finished run to check its
compute details. The API catalog and MCP `training_catalog` expose the same
`compute_allowance` for the active profile. The separate `compute_holds` object
explains that balance. Its `active_usd` plus `finished.total_usd` equals
`compute_allowance.held_usd`. The finished breakdown counts each run once
and includes up to ten run IDs for inspection. Totals cover the entire profile.
The general run history can include earlier profiles.

Studio shows an estimated GPU cost for the finished holds when the loaded
receipts match every held run and stage. It sums the runtime estimates for
those stages only. A missing receipt, missing estimate or mismatched total
hides the estimate. It excludes storage, shared overhead and credits.
The estimate never changes the available balance.

For session costs per delivered reply and per million tokens, see
[Read serving costs](customer-compute.md#read-serving-costs).

### Verify a finished SageMaker training job

In Training, open the held run, expand **Compute and request details** and
select **Verify AWS training usage**. This is available to workspace admins
for finished training with recorded GPU usage and an outstanding hold. The
server uses its existing workload role. No personal AWS login is needed.

An admin or operator token can also POST the run's current integer `revision`
to `/v1/managed-runs/{id}/training-meter/verify` as JSON. The server checks
the saved job identity, tags, contract, single on-demand instance, billable
seconds and absence of the run's scheduled stops and serving resources.
If the profile, run, hold or provider evidence has changed, refresh and
investigate. No resources are created or deleted.

The result confirms metered training time as of the check. It does not
confirm a price, serving cost, invoice or credits. It makes no ledger
changes. Use the billing review below to record a final charge.

### Check the operator workspace

When `FARADAY_MANAGED_PROFILE` points to a connected profile, the managed
commands use that workspace for runs, models, comparisons, budgets, storage,
holds, stop requests and upload recovery. A named workspace uses the same
database schema and artifact directory as Studio. A broken profile or
conflicting workspace configuration stops the command before opening the
ledger. With no profile configured, local inspection uses the configured
database schema and data directory.

Use the [budget check from Studio](workspace-budgets.md#check-the-connected-account)
to verify the operator before making changes. Check the full run ID with
`faraday managed show` before requesting a stop.

### Find outstanding compute reservations

On the operator host, select the workspace's existing `FARADAY_DATA_DIR` and
`FARADAY_TENANT`. With `FARADAY_MANAGED_PROFILE` set, a connected named
operator uses that workspace’s tenant and database schema for charge review
and reconciliation. A conflicting explicit schema stops the commands.
Run `faraday managed review-charges` to see every open training
and serving hold, including those from older profiles. Add `--profile NAME`
to match the compute allowance in Training. The command opens the local
journal read-only and makes no provider calls. Keep this report internal.
It can include AWS account and resource identifiers.

- `active` covers all nonterminal runs, including those needing attention.
- `needs_cleanup` requires confirmation that the resources stopped.
- `needs_evidence` means cleanup is confirmed. Check the final provider
  charge before settling that stage. A missing receipt, a rejected create or
  an empty billing search cannot establish a zero charge.

Rows with `job_operation=go_operator` are training orders admitted by Go.
They have no `lookup_arn` here. Use the originating operator for review and
settlement.

For an observed SageMaker job, match `lookup_arn` to the exact training job
or endpoint in the payer's billing evidence. Check that the billing window
covers its full lifetime and that the charge belongs to this run and stage.
If the resource is absent or the charge is ambiguous, keep the hold.
The report excludes inference requests and storage. Each stage has its
own `expected_revision`. Recheck the report after a settlement. Only the
settled stage should disappear.

Training and serving reserve separate compute allowances before admission. Unknown
charges retain their holds. After confirmed cleanup, an operator records measured
charges with `faraday managed reconcile-charge RUN_ID training --charge-usd AMOUNT
--evidence-ref REFERENCE --expected-revision REVISION` (or stage `serving`).
The reservations and reviewed rate constrain admission, not an AWS invoice. Retained
storage, shared infrastructure and provider billing must be accounted for separately.
Inference continues to use the existing request-budget ledger and has no automatic
retry. The current portable worker supports bounded non-streaming text completions.

### Review a canceled stage

For an explicit stop, inspect training and serving separately. Studio and
MCP can distinguish a stop before dispatch from an observed job that lacks
a meter. Neither finding releases money. A stop during training can leave a
serving hold even if the endpoint never started.

**Observed training job.** The controller retains positive billable seconds
from the final cleanup check for an owned, single-instance on-demand job.
To check a previous cancellation, open the training receipt and select
**Verify AWS training usage**. Studio verifies the original job, ownership,
placement, shutdown and revision. If SageMaker reports a complete
[Starting → Pending → Stopped timeline](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_SecondaryStatusTransition.html)
without a selected worker or [billable time](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_DescribeTrainingJob.html),
Studio reports the wait separately. Keep the hold until the payer confirms
the charge. This lookup cannot change the original receipt or the budget.

**Stopped before dispatch.** On the operator host, preview the stage shown
in Budgets. Use `serving` for a saved evaluation.

```sh
faraday managed review-cancellation "$RUN_ID" serving
```

Check the account, region, expected resource name, reservation and timestamps.
Verify the complete provider history and the final payer record independently.
An empty search or a missing charge is insufficient. Keep the hold if any
evidence is ambiguous. A job intent, a rejected create, an incomplete history
or a missing cleanup event blocks this path.

Only after verifying that this exact stage was never dispatched and incurred
no charge, repeat the preview with `--evidence-ref` and a private record ID.
Keep credentials and raw evidence out of that ID. Review the amount and
stage. An authorized operator can then repeat that command with
`--confirm-no-charge` and the returned `approval_sha256` to record zero for
that stage. Changed evidence, run history or a previous settlement invalidates
the approval. Check the remaining stages in Budgets. Studio and MCP cannot
submit the approval.

<a name="check-aws-billing-for-one-hold"></a>

### Check AWS billing for a run

From a compute-blocked preview, a signed-in workspace admin can select
**Review compute holds in a new tab**. Budgets opens the active profile's
receipts when it has holds. The original tab keeps the draft. You can also
open **Budgets → Review compute holds** and select a profile.

Open a training or serving row and expand **Check AWS billing**. If both
stages have outstanding holds and metered usage, copy the combined command.
A missing hourly rate prevents an estimate but still permits an evidence check.
Use **Check one stage** for a separate query or an existing single-stage
response. On the operator host, select the workspace database, data directory
and tenant. Faraday checks the holds, cleanup and saved AWS receipts together.
It prints a private query with the exact training job and endpoint ARNs. No
Faraday command in this check calls AWS or changes the balance.

```sh
umask 077
# Use a fresh private directory. Substitute training or serving for a single stage.
faraday managed aws-billing "$RUN_ID" both >request.json
```

On the trusted payer workstation, inspect the account, region, resources and
UTC dates in the request. Check that
[daily resource data](https://docs.aws.amazon.com/cost-management/latest/userguide/ce-resource-daily.html)
is enabled for SageMaker. The
[resource query](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_GetCostAndUsageWithResources.html)
covers at most the past 14 days. The end date is exclusive. For older runs
use an archived response for the identical period or a separate billing
export. If the resource is unavailable, keep the hold.

Only run the following **billable** step with approval. Check
[AWS pricing](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/).
This requests one page with no automatic retries. Keep payer credentials
off Studio and the operator host.

```sh
umask 077
AWS_MAX_ATTEMPTS=1 aws ce get-cost-and-usage-with-resources \
  --profile "$BILLING_PROFILE" --region us-east-1 \
  --cli-input-json file://request.json --no-paginate --output json >response.json
```

Return the original response to the operator host privately. Run the same
command with the response file.

```sh
faraday managed aws-billing "$RUN_ID" both --response response.json
```

Use the same stage selection for the request and review. With `both`, the
report checks each resource against its own usage window. The combined USD
amount appears only when both stages are ready for review. An incomplete
report leaves that amount empty. Only positive, unblended on-demand GPU
usage is counted. Credits, discounts, tax, requests and storage are outside
this check.
Keep the original query and response with their digests. A file cannot
authenticate the payer or prove which filters were used.

- **missing** or **partial** means usage was absent or some serving days
  had no matching usage. Never infer a zero charge.
- **usage_mismatch** means training hours disagree with billable seconds or
  serving time exceeds the endpoint window.
- **estimated** includes any current UTC day or AWS estimate.
- **review** requires a human to confirm the final payer record, original
  request, entire lifecycle, rate and attribution before settlement.

Pagination, a changed receipt, unrecognized usage or a mismatched result
require investigation. No status releases a hold. Recheck the stage and
revision before using the separate reconciliation command above.

### Check several runs in one AWS query

Open **Budgets → Review compute holds → Review AWS by profile**. Leave
**All projects** selected or choose a project. This includes earlier
profiles even when the current profile has no funds on hold. Expand a
profile to see its stages. Profiles with the most money eligible for
review on this page appear first. Each amount is a reservation.

For just the current profile select **Current profile → Check AWS billing**.
Both views read only the workspace ledger. Each stage shows
whether it has an observed SageMaker receipt and completed UTC days in
the query window. Use **Check charge** to narrow the list to finished stages.
**Copy billing command** covers eligible rows for one profile on this page.
Check **Next holds** for more stages, including any from the same profile. One
eligible row uses the single-stage command. Evaluation endpoints use the
serving hold. **Show command and review steps** displays both commands.

Admins using MCP can call `list_compute_holds` with `aws_billing=true` and
either a `profile` or `group_by_profile=true`. In grouped results, take
`billing_holds` from one `billing_groups` entry at a time. The CLI accepts
2 to 50 distinct entries from one saved profile in the same workspace.
It rechecks each stage, including its shutdown, before printing a private
request. If any selected stage has changed or is ineligible, refresh the list.

```sh
umask 077
faraday managed aws-billing-batch "$FIRST:training" "$FIRST:serving" "$SECOND:training" >request.json
```

Follow the private payer handoff above and keep the original request.
Use the same entries in the same order to check the returned file.

```sh
faraday managed aws-billing-batch "$FIRST:training" "$FIRST:serving" "$SECOND:training" \
  --request request.json --response response.json
```

Each item is matched by resource and its own UTC dates. The total stays
empty until every stage is ready for human review. Preserve both files
and verify the payer and filters separately. Neither command changes a
balance. Keep resource IDs and payer files off Studio and MCP.

### Review a final AWS billing export

If Cost Explorer lacks resource detail, use the [AWS CUR 2.0 manifest](https://docs.aws.amazon.com/cur/latest/userguide/dataexports-manifest.html)
and **every** original CSV gzip part from one closed billing month. Keep the
files and invoice IDs on the private operator. Verify the exporting account,
S3 object versions, resource filters, delivery and invoice in AWS before
approval. The command cannot authenticate a downloaded file. It reads the
files you name and never follows the S3 URLs in the manifest.

```sh
faraday managed settle-aws-export "$FIRST:training" "$FIRST:serving" \
  --manifest billing-Manifest.json \
  --part billing-00001.csv.gz --part billing-00002.csv.gz
```

Use a daily, resource-level export from the compute account, scoped to
SageMaker on-demand usage in the profile region. Include these columns.

```text
bill_invoice_id bill_bill_type bill_billing_period_start_date bill_billing_period_end_date
line_item_usage_account_id line_item_line_item_type line_item_usage_start_date
line_item_usage_end_date line_item_product_code line_item_usage_type line_item_operation
line_item_resource_id line_item_usage_amount line_item_currency_code line_item_unblended_cost
pricing_unit product_region_code identity_line_item_id
```

This path accepts up to 32 parts, 8 MiB in total before and after
decompression, and 10,000 rows. It checks the file list, headers, row count,
distinct line IDs and one usage row per selected resource per day. Choose
1–50 holds from one saved profile. Other resources in the same scoped
delivery remain untouched. Missing or duplicate usage, an open month,
[missing invoice IDs](https://docs.aws.amazon.com/cur/latest/userguide/table-dictionary-cur2-bill.html),
a different GPU type, or a meter mismatch blocks the batch. Retain disputed
holds for review.

Compare the per-stage totals to the final payer record. To post approved
charges, repeat the command with `--approve-final-charges` and the reviewed
`approval_sha256`. The review binds the original manifest, the names and
bytes of each part, the workspace and the current receipts. A changed file
or hold requires a new review.

### Record approved AWS charges

Per Datta in Roma FC-19 and FC-63 on Dec 22, 2026, keep the payer handoff
on the operator and show the resulting charges in the workspace.

Use **Copy review command** on the same page, or copy a stage’s review
command from its run. Keep the original files in a private directory.
The command accepts 1 to 50 stages in the original query order.

```sh
faraday managed settle-aws "$FIRST:training" "$FIRST:serving" "$SECOND:training" \
  --request request.json --response response.json
```

This previews the profile, account suffix, periods, usage, original USD
amounts and holds. Check each stage against the final payer records. A
matching JSON file alone cannot establish the payer, filters or completeness.
The charge is unblended usage before credits. Each stage rounds to the
nearest $0.000001, with ties rounded up. A negative `hold_minus_charge_usd`
means the charges exceed the holds. Verify any overage.

Only after verification, repeat the same command with
`--approve-final-charges` followed by the reviewed `approval_sha256`.
The operator rechecks the receipts and exact file bytes under one ledger
lock. It records all selected stages and their evidence digests together.
A changed hold, file or receipt invalidates approval. A replay cannot post
the same charge twice. On interruption check `review-charges` and the run
history before repeating any action. Refresh Budgets and reopen comparisons
to see the recorded amounts.

Neither step calls AWS, charges a payment method or applies cloud credits.
For a zero, a different cost basis or a correction, review the specific
stage with [manual reconciliation](#find-outstanding-compute-reservations).

### Test a saved checkpoint after a capacity failure

If training finished but SageMaker reported `capacity_unavailable` before the
first evaluation, wait for cleanup. For a synthetic SFT dataset run with no
serving requests, open **Models**, select the saved model and choose
**Review evaluation**. Check the maximum hold and time limit. **Start evaluation**
creates a separate run. **View evaluation result** on the model opens its
latest grade, including a failed one.

In MCP, use `quote_recheck` with the original `run_id` and
`target="checkpoint"`. The private evaluation uses the original weights, test
file, metric and compute profile. The new quote pins the current grader.
Customer compute, raw order safety checks,
stopped requests and runs with existing scores are excluded from this recovery.

The quote is read-only. A blocked quote cannot start a GPU. A new evaluation
requires approval for its own hold in Studio or a separate `start_recheck` request in MCP.
Check `training_status` on the new ID through cleanup. The original run and its
reservations stay unchanged. The check never repeats training, publishes an
endpoint or makes the original model eligible to serve.
Choose the latest evaluation to see the score in a comparison. The original
run stays unscored. Studio checks the grader used for each score before
reporting differences.

#### Fund one private evaluation

When only the compute profile is short, an operator can cover the gap for
one checkpoint check. Use the original run ID and duration from the blocked
`quote_recheck`. Set the expiry to a UTC Unix timestamp within the next hour.

```sh
expiry=$(($(date +%s) + 1800))
faraday managed fund-recheck "$RUN" --serving-seconds 780 --expires-at "$expiry"
```

Check the dataset and checkpoint digests, available balance, additional USD,
total hold and expiry. To approve funding, repeat the same command with
`--approve` and the reviewed `approval_sha256`. The operator records the
decision on the original run. No GPU starts and no funds are reserved yet.

Get a fresh MCP quote for the same checkpoint and duration. Review the full
hold and approve the evaluation separately. The ordinary workspace, project,
host and concurrency limits still apply. A different duration, changed balance
or expired approval requires a fresh review. A changed balance supersedes
the earlier offer as soon as the operator approves the new terms.
The start records the full hold and consumes the increase in a single
transaction. The displayed limit covers only the extra amount still in use
by the evaluation. Settlement and corrections recalculate that amount.
Unused funding never increases the general allowance.

#### After an AWS pool change

If the original checkpoint belongs to a previous profile, include
`--source-profile-sha256` with the training receipt's original profile digest
in both operator commands. This is available only for the same synthetic
capacity failure, with all original GPU options still present. The replacement
must match the entire AWS boundary, worker, storage, model registry, project,
hourly ceiling and evaluation policies. Only its name, approval reference,
reservation limit, GPU list and price reference may differ.

The replacement profile must already have its allowance fully committed.
Review the two profile digests, allowed GPU list and **full** evaluation hold.
The original profile keeps its own charges. On the new profile the operator
funds all of this evaluation independently. Use the active profile digest
for the new MCP quote. Ordinary serving and training remain unavailable
through this recovery path.

### Evaluate a late SageMaker upload

If a synthetic dataset SFT run reached its training deadline during upload, check
the original job before submitting again. An operator can recover a completed,
network-isolated job on the configured SageMaker host. Confirm that the operator
has permission to spend the remaining evaluation hold and check the exact
artifact SHA-256 against the worker record. Both original compute holds must
remain intact. For an evaluation with zero serving calls, run

```sh
faraday managed recover-upload "$RUN_ID" --expected-revision "$REVISION" \
  --artifact-sha256 "$ARTIFACT_SHA256" --hold-usd "$ORIGINAL_TOTAL_HOLD" \
  --confirm-evaluation
```

If the original plan also included live requests, append both
`--confirm-serving-requests "$ORIGINAL_COUNT"` and
`--confirm-request-hold-usd "$ORIGINAL_REQUEST_HOLD"`. Copy these limits from
the approved workflow. Keep the request allowance separate from `--hold-usd`.
Studio checks the rate, available request funds and monthly budget again before
resuming. It records both limits and reserves each request when dispatched.
Only a passing evaluation can open the original serving session.

This command can start a billable evaluation endpoint. It verifies the AWS job,
the full export and the dataset against the original request, then records
`upload_recovered` with the previous revision and digest. The managed controller
resumes verification under the same run ID. Training never restarts. The
original evaluation threshold, serving deadline and cleanup process still apply.
Follow `training_status` through cleanup and check the AWS resources before
reconciling charges. An explicit stop, a previous evaluation attempt, changed
permissions or holds, and a second recovery all block the command.

## Customer contract

A customer chooses reviewed data, a permitted base model, the learning method and
spend limits. They receive one durable run ID with progress, failure recovery,
evaluations, downloadable weights and a serving endpoint after release qualification.
The standard request does not contain Kubernetes contexts, namespaces, PVC names,
container images, cloud credentials or server filesystem paths.

The operator selects an AWS compute profile and an immutable model catalog. It owns
the cluster connection, pinned worker images, storage, permitted model snapshots,
pricing references, GPU capacity and serving credentials. An unavailable profile
blocks execution while preserving the customer's choices. Creating a profile is not
proof that its infrastructure is ready.

## Lifecycle

1. Bind the run to an exact approved data version, training-only partition, base model,
   recipe, compute profile and budget. An idempotent submission cannot start paid work
   twice. Keep development and test data out of the training worker.
2. Stage the approved inputs in private storage. Verify their bytes before dispatch.
3. Run the existing TRL/PEFT recipe with bounded steps, time and resources. Record
   submission before the external operation; reconcile uncertain submissions instead
   of blindly retrying. A restart must not create another optimization job.
4. Finalize a portable artifact that binds the actual model and adapter files to the
   training contract. A completed optimizer or a directory path alone is insufficient.
5. Stage serving from that exact artifact. Verify weights before loading them, then
   evaluate independent tasks through the existing governed inference/Harbor path.
6. Publish a model alias only after the chosen quality, cost and serving-health checks
   pass. Preserve the previous alias target for rollback. An evaluation failure keeps
   the artifact available without replacing a working endpoint.
7. Enforce a separately bounded serving lifetime and budget. Stopping or withdrawing
   a source prevents new dispatches and triggers owned-resource cleanup. Account for
   already authorized work and show unresolved charges honestly.

LoRA is the adaptation method; SFT, DPO and reward-based RL have separate objectives.
Reward-model artifacts cannot be served as causal language models. Human-feedback
provenance is required for an RLHF claim. Harbor provides tasks and rollouts; routing
those rollouts into policy optimization is a separate required integration.

## Verification

The automated qualification uses the real optimizer, verifies and reloads its
exported weights, evaluates held-out data and obtains an inference response through the
managed route. It also downloads verified weights, resumes serving after controller
restart, rejects streaming before reserving budget, blocks use of unavailable source
data and confirms stop/cleanup. A local CPU qualification proves the lifecycle but not GPU performance,
model quality or production deployment. A bounded, authorized AWS run remains required.

Verify the [operator](aws-hosting.md#check-an-ec2-release) separately from
compute. A successful release does not reserve GPU capacity. Check the active
profile, available allowance and cleanup permissions before submitting a job.
For an end-to-end result, verify the training artifact, invoke the deployed
model, and confirm the endpoint is gone after shutdown.

## Product reference: River

Per Datta, Compute build chat, 9 December 2026: use River's training console as a
reference. The signed-in training list, overview, checkpoints and inference deployment
screens were inspected on 9 December, alongside the public documentation below.
Populated run detail and metric charts were not directly verified in this inspection.

Observed UI patterns to carry into Faraday:

- A compact Training Runs page with status, base-model, tag and initiator filters,
  a refresh control and a short empty state. Training starts through the API.
- Separate Checkpoints navigation, with Training and Inference filters. Keep saved
  model weights distinct from the complete state needed to resume optimization.
- Separate base-model inference from dedicated deployments. Explain a stable endpoint
  and model alias independently of the underlying GPU deployment.
- Overview offers an explicit initial API setup sequence. Faraday should show the
  next actionable step for the current run, with only the data, model, method and
  budget choices needed to proceed. Keep cloud setup in operator settings.

Use these interaction patterns with Faraday's own branding and source/release controls.
Do not infer a working run or deployment from an empty console or documentation.

| Documented River behavior | Faraday implementation target | Current gap |
| --- | --- | --- |
| Shared runs, checkpoints, deployments, usage and spend ([operations](https://docs.river.ai/guides/operations/)) | One run page linking data, training progress, saved weights, evaluation and endpoint | AWS GPU qualification and provider billing reconciliation |
| Loss, reward and evaluation metrics associated with their training step ([metrics](https://docs.river.ai/guides/metrics/)) | [Persistent optimizer history](training-metrics.md), live charts and downloads; held-out evaluation stays separate | AWS GPU worker qualification |
| Separate resumable training and inference checkpoints ([checkpoints](https://docs.river.ai/guides/checkpoints/)) | Clearly label downloadable model weights; only offer Resume when optimizer and training state are retained | Current exports contain weights, not resumable optimizer state |
| Checkpoint deployment with a serving lifetime separate from training ([deployments](https://docs.river.ai/guides/deployments/)) | Evaluate exact saved weights, then deploy with a separate serving budget and stop control | Production placement qualification |

Use a short customer flow: **Data → Train → Evaluate → Deploy**. Start with data,
model, method and budget; infrastructure settings belong in operator configuration.
Training runs should be the main work surface. Put method explanations and setup
instructions in contextual help rather than repeating them across empty panels.

River's [Apache-2.0 recipes](https://github.com/riverai-org/river-recipes) are examples
that call its hosted service. They are not an open implementation of its managed
training infrastructure. This reference does not add a River SDK dependency, move
customer data to River or authorize a paid River deployment. Faraday continues to
use TRL/PEFT for training and Harbor for governed environments and evaluations.

## Candidate worker qualification

`faraday_compute.trained_serving` loads a finalized, verified causal-model artifact
offline and exposes authenticated OpenAI-compatible text completions. The artifact
remains a candidate until an independent release decision. Reward classifiers,
streaming, native tools and unimplemented sampling controls are rejected explicitly.

The worker's request allowance is per process. Its token and generation bounds and
absolute expiry limit candidate evaluation; they do not replace durable budget
reservations or prove that a cloud resource was released. Generation deadlines are
cooperative. A controller must enforce resource lifetime externally, mount the model
read-only, reconcile crashes and record cleanup. The managed controller now performs
those lifecycle steps; the portable worker is not a production autoscaling model server.

### Worker recovery for LoRA SFT

A model export contains the adapter and merged weights. Continuing optimization
also needs the optimizer, scheduler, random state and exact data cursor.
Keep these files private to the training job.

Use `RecoveryArchive` with a single approved LoRA text SFT worker. The operator
provides two persistent, private POSIX directories outside the export and the
worker's temporary files. The first holds the training state. Only trusted workers
and the operator can write the separate receipt store. Keep both beyond the
lifetime of the worker. Their parent directories must already exist, be trusted
and support atomic rename and fsync. Existing roots must be owned by the worker
and deny group and other access.

```python
from faraday_compute.recovery_archive import RecoveryArchive
from faraday_compute.training import train
from faraday_compute.training_artifact import TrainingBinding

binding = TrainingBinding.model_validate(approved_config["artifact_binding"])
archive = RecoveryArchive(state_dir, receipt_dir, binding)
plan = archive.plan(first_scratch, every_steps=25)
result = train(approved_config, recovery=plan)
```

Pick an interval shorter than the run. After each intermediate save the worker
copies just the training files, verifies them, then publishes the receipt. An
interrupted copy cannot appear in the list. An identical retry reuses the saved
step. Conflicting saves at one step fail and leave the first receipt intact.

After an interruption, open the archive with the same binding on a fresh worker.
`archive.steps()` returns receipt metadata, newest step first. Check the step
number and recorded size before choosing a step. Selection rechecks all files.
A missing or damaged step fails the request. There is no automatic fallback.

```python
saved = archive.steps()
if saved:
    plan = archive.plan(next_scratch, every_steps=25, resume_step=saved[0].step)
    result = train({**approved_config, "output_path": str(new_export)}, recovery=plan)
```

Use a fresh, absent scratch and export path for each attempt. Only the export
path can change in the approved configuration. Changing the data, model, recipe,
bound run or checked runtime invalidates recovery. The archive keeps every
committed step until the operator removes it. Include the recovery files,
receipts and any interrupted temporary copies in storage and deletion policies.
For other stores, `training_recovery.Recovery` accepts a synchronous publish
callback and a trusted `Checkpoint` for resuming.

Never accept optimizer state or an expected receipt from an upload. The worker
verifies a private copy before giving it to the trainer. The recovery interface
does not grant compute, create a job, authorize a retry or alter billing. Studio,
MCP and the managed SageMaker launcher do not schedule optimizer retries yet.

### Review a retained step in Studio

An operator can publish private saves to the workspace during a managed LoRA
SFT run. In the trusted worker integration, use
`operator_archive(settings, binding)` from `faraday_compute.managed_recovery`
in place of the archive constructor above. Use the exact binding staged for
that run. The operator reads `training-state` and `training-receipts` under the
workspace data directory. Mount those two directories separately on persistent
storage. Keep the rest of the operator directory off the worker. Only the trusted
publisher may create receipts. Do not mount either directory on inference workers.

In **Training**, open the run and choose **View saves**. Studio shows the newest
25 receipts with step number, save time and size. Use **Older steps** to page
back. **Verify** checks all retained files against the exact receipt and checks
access again afterwards. **Copy MCP arguments** copies only the run ID, step
number and review digest. A new verification checks those values again.
The panel appears for runs with a mounted receipt directory and current access.

Open **Private storage** for the exact saved bytes. If there are more than
25 saves, choose **Total all saves** to read the full set of receipts. Enter
your private volume rate in USD per GiB-month to estimate a month of storage.
Studio keeps this rate in the open panel. Published model archives have a
separate rate. These receipts measure checkpoint payloads at save time.
Use **Verify** to check a specific save against its receipt.

The same flow is available through the operator API.

1. Read `GET /v1/managed-runs/{id}/training-steps`. For another page set
   `before` to the previous page's `next_before`. Add `include_storage=true`
   for `storage.count` and `storage.bytes` across the entire run, even when
   requesting an older page. The scan reads receipt metadata only. An invalid
   receipt or withdrawn access stops the scan without returning a partial total.
2. Send the selected row's `step` and `review_sha256` as a JSON object to
   `POST /v1/managed-runs/{id}/training-steps/verify`.
3. Check the returned step, remaining steps and verification time. A failure
   requires inspecting the selected save or permissions. No other step is tried.

The review pins the original request, workflow, compute profile, source and
receipt. Verification reads private files on the operator and never loads an
optimizer or transfers files to the browser. A trusted controller can use
`verified_checkpoint(runs, identifier, choice)` to recheck that selection before
an independently authorized restore. Keep the returned checkpoint handle
inside the trusted worker integration. The worker must still verify its runtime,
staged bytes and training binding. Verification alone reserves no funds and
leaves the job unchanged.

### Preview cleanup of private training saves

Viewers can read receipts and totals. As an operator or administrator,
open **Preview cleanup** in **Private storage**. Choose a cutoff date,
how many of the highest steps to keep (at least one) and, optionally, up to
25 other step numbers. **Review saves** shows the potential reduction in
recorded bytes, the protected count and the highest verified step. Expand
a step to see its files. A rate entered in Studio prices the eligible bytes
for a month. It stays in the browser.

For example, with saves at steps 3, 5, 6 and 9 before the cutoff, keeping
the latest two and selecting step 3 leaves only step 5 eligible. While a
run is active or provider cleanup is unconfirmed, all four stay protected.

Send the same selection to
`POST /v1/managed-runs/{id}/training-steps/cleanup-preview`.

```json
{"saved_before":"2027-01-01","keep_latest":2,"keep_steps":[3]}
```

- The cutoff is exclusive at midnight UTC. Only this run’s private training
  saves count. Exports and serving files have a separate lifecycle.
- `total` and `eligible` cover the full run. Each page checks file names
  and sizes for up to 25 saves. The server rehashes the highest step on
  each request. Runtime compatibility is checked separately at restore.
- **Check again** repeats the selection with `review_sha256`. To see older
  saves include that digest and pass `next_before` as `before_step`.
  Refresh saves after a conflict. A change to the run, selection, access
  or receipt set invalidates the review.
- This preview never sets an expiry, saves a pin, deletes data, changes a
  reservation or confirms a provider credit. There is no confirmation
  endpoint for deletion.

### Include stock balance for supervised order models

On the upload review in Studio, choose **Include stock balance** to get
a new quote. Review the revised settings before starting. Use
`order_balance: true` with the MCP training quote or the compact
`POST /v1/managed-runs/prepare` request. Verify that the expanded
`request.recipe.order_balance` is `"v1"`. Submit the reviewed request
unchanged. Omit this option for ordinary text or mixed datasets.

The operator requires SageMaker with thinking disabled and an exact-match
test of release worksheets. Before reserving compute, it checks training
labels against the printed policy, rejects duplicate orders even when the
fields move, and checks that every test grade occurs in training. Only the
training file goes to the trainer. The signed balance (stock minus reserved
units minus order quantity) is computed from each input. The receipt binds
that format to the checkpoint. The model predicts the label.

This mode requires training and serving images that understand the v1
recipe. A checkpoint can be evaluated again with its original recipe.
Raw base-model rechecks are disabled for these checkpoints because they
would use different inputs.
