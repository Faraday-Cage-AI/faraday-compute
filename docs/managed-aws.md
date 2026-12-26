# Managed training and inference on AWS

The `aws-sagemaker` backend connects the existing managed-run API and Studio to
SageMaker training, private S3 artifacts and SageMaker inference. Customers choose
reviewed data, a registered model, a training method and a cost allowance. Cloud
roles, image digests, storage paths and GPU placement stay in the operator profile.

To run Studio and the API directly on AWS, see the [EKS installer](aws-eks.md).

This backend is opt-in. Install and qualify it on the target account before making
managed compute available. The isolated serving receipt in
[sagemaker-worker.md](sagemaker-worker.md) does not qualify this complete lifecycle.
The [12 December cloud proof](managed-cloud-proof-2026-12-12.md) records one real
managed SFT run through evaluated API/Studio inference and automatic shutdown,
with remaining reliability and method qualifications identified separately.

## Train through the API

Choose **Training → New training run** in Studio or use an authenticated
HTTP client. Both routes use the same JSON. **Check run & view API request**
validates the form and shows the exact submission. **Copy JSON** keeps the run ID.
Changing a field clears the preview. Submit through either Studio or the API.

| Training objective | Method | Data in the prepared dataset |
| --- | --- | --- |
| Learn from example answers | `sft` | `train.sft.jsonl` with prompt and completion |
| Learn directly from preferences | `dpo` | `train.dpo.jsonl` with prompt, chosen and rejected |
| Train a reward model | `reward` | `train.dpo.jsonl` plus feedback source and review reference |
| Improve a policy with GRPO | `grpo` | `train.rl.jsonl` plus a verified reward model |

Each method trains a LoRA adapter. Set `lora_rank` from 1 to 128 (default 16).
DPO uses offline pairs, which can be synthetic or human-reviewed when policy
allows. Reward-model training and GRPO have separate input and provenance
requirements. Only use methods listed for the chosen model.

The example assumes an authenticated `httpx.Client` called `client` with its base
URL set to the workspace origin. Use a workspace identity with training access.
An inference-only key cannot start training. A synthetic workspace can use
`POST /v1/data/demo`. For approved exports, see [company data](company-data.md)
and use `POST /v1/data/imports` followed by `POST /v1/data/datasets`.

```python
def checked(response):
    response.raise_for_status()
    return response.json()


catalog = checked(client.get("/v1/managed-runs/catalog"))
print(catalog["training_options"], catalog["compute_allowance"])
dataset = checked(client.post("/v1/data/demo"))["dataset"]["id"]
preview = checked(
    client.post(
        "/v1/managed-runs/prepare",
        json={
            "name": "inventory-v1",
            "dataset": dataset,
            "method": "sft",
            "lora_rank": 16,
            "metric": "json_match",
            "max_steps": 64,
            "serving_requests": 5,
        },
    )
)
print(preview["training_file"], preview["counts"])
print(preview["compute_hold_usd"], preview["inference_hold_usd"])
submission = preview["request"]
```

For DPO change `method` to `"dpo"` and supply a dataset with preference pairs.
Specify `model` when multiple models support a method. The short form caps each
stage at 900 seconds or the workspace maximum, whichever is lower. The default
evaluation is exact match. To change advanced settings, edit the full submission
and send it back to `/prepare` to check it. A preview reserves nothing. Admission
rechecks the data, model, permissions, limits and remaining funds.

Save the complete submission before dispatch. The following call starts
billable work when compute is enabled. If the connection drops, replay the same
body with the same ID.

```python
run = checked(client.post("/v1/managed-runs", json=submission))
path = "/v1/managed-runs/" + run["id"]
print(checked(client.get(path))["phase"])
```

| Action | API |
| --- | --- |
| Poll phase and evaluation | `GET /v1/managed-runs/{id}` |
| Inspect training steps and transitions | `GET /v1/managed-runs/{id}/metrics` and `/events` |
| Inspect the export | `GET /v1/managed-runs/{id}/artifact` |
| Download an approved file | `GET /v1/managed-runs/{id}/files/adapter/{filename}` or `/files/merged/{filename}` |
| Send a prompt once the phase is `serving` | `POST /v1/chat/completions` with `progress.endpoint.model` and a fresh idempotency key |
| Retrieve a request receipt | `GET /v1/inference/requests/{request_id}` |
| End the run early | `POST /v1/managed-runs/{id}/stop` |

## Run the Python example

Use [managed_lora.py](../examples/managed_lora.py) from a trusted operator shell in
this checkout. Set `FARADAY_WORKSPACE` to the approved HTTPS origin and supply
`FARADAY_API_TOKEN` through your secret manager. On an approved Cloudflare service
route, also set `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`. Browser sign-in
and inference-only tokens cannot authenticate this example.

Use a prepared dataset ID from Studio or the data API. These commands check
availability and create a private local plan. They allocate no compute.

```bash
uv run examples/managed_lora.py catalog
uv run examples/managed_lora.py preview run-plan.json "$DATASET_ID" --method sft --rank 16 --metric json_match
```

For preference pairs, use `--method dpo` and a new plan filename. Choose
`--model` if the catalog has more than one compatible entry. Review the resolved
recipe, evaluation, serving limits and both holds. Use only plans you created
and reviewed. Plans contain workspace and dataset identifiers. Keep them private.

**Submit starts billable work.** A retry with the same file keeps the original
run ID. Use status first after a dropped connection. Metrics can remain
`not_reported` until SageMaker returns the training output.

```bash
uv run examples/managed_lora.py submit run-plan.json
uv run examples/managed_lora.py status run-plan.json
uv run examples/managed_lora.py metrics run-plan.json
```

When the phase is `serving`, send [inference requests](inference.md) to
`progress.endpoint.model`. To finish early, run
`uv run examples/managed_lora.py stop run-plan.json` and check status until
shutdown is confirmed.

## Train from feedback

Use DPO for a single pass over chosen and rejected answers. For RLHF,
first train a reward model on reviewed pairs. Then use GRPO to sample policy
responses and score them with that model. The two submissions have separate
IDs and budgets. Studio and the API use the same `reward` and `grpo` methods.
A synthetic trial exercises these stages with generated labels. Its training
record says `synthetic_reward_rl`. A human-feedback run needs actual human
preferences, a review reference and permission to use that dataset.

1. Open **New training run** and choose **Train reward model**. Record where
   the preferences came from. The review reference should be a non-secret
   record identifier. For synthetic trials, use `synthetic`. When the run
   reaches `artifact_ready`, it has produced a scorer. It has no chat endpoint.
2. Review the scorer before using it. Artifact checks verify provenance and
   integrity. They say nothing about ranking accuracy.
3. Choose **Train policy (GRPO)** and select the same dataset and compatible
   base model. Studio shows matching scorers. On SageMaker and local compute
   a saved scorer can be used directly within the same profile. Kubernetes
   requires a registered scorer. Review the second hold before submitting.
   Only a policy that passes the held-out evaluation can serve requests.

For the HTTP API, send the first body below to `POST /v1/managed-runs/prepare`.
Review and submit its returned `request` as above. After the reward run is ready,
use its `run_id` to look up the scorer name under `reward_models` in the catalog.
Preview and submit the second body separately, replacing the placeholders.
The catalog includes recent runs. For an older eligible run the name is
`reward-` followed by its 32 lowercase hexadecimal ID characters.

```json
{"name":"score-v1","dataset":"<dataset-id>","method":"reward","feedback_origin":"synthetic","feedback_ref":"synthetic-pairs-v1","lora_rank":8,"max_steps":16}
```

```json
{"name":"policy-v1","dataset":"<dataset-id>","method":"grpo","reward_model":"<catalog-name>","lora_rank":8,"max_steps":8,"metric":"json_match"}
```

With the [Python example](../examples/managed_lora.py), use `--method reward`
with `--feedback-origin` and `--feedback-ref`, then `--method grpo` with
`--reward-model`. Use separate plan files. The policy inherits the verified
feedback origin from the reward model.

## Serve a saved model

Open **Models**, choose a stopped model with a passing evaluation, then select
**Serve again**. Set a time limit and request count. Review the compute hold and
per-request reserve before starting. Startup and evaluation use the same time
limit as inference. Only requests after evaluation count toward the request limit.
The session stops when either limit is reached. **Stop run** ends it early.

This creates an inference session with its own ID and a link to the training
run. It skips training and reuses the encrypted SageMaker archive. The operator
checks current source permissions, model registration, the archive's SHA-256
checksum and the original held-out set. The endpoint remains private until
the evaluation passes again. A missing archive fails the session before GPU
allocation. Models lists each set of weights once and links to its active session.

For API clients, use an authenticated HTTP session and the original training run
ID. A quote checks available budget without reserving compute. Review the quote
and persist the exact request before posting. The following example uses a
preconfigured HTTP client with the workspace base URL and authentication.

```python
from uuid import uuid4

path = f"/v1/managed-runs/{training_run_id}/serve"
response = client.get(path, params={"serving_seconds": 900, "serving_requests": 5})
response.raise_for_status()
quote = response.json()
print(quote["max_serving_usd"], quote["inference_reserve_per_request_usd"])
body = {
    key: quote[key]
    for key in ("serving_seconds", "serving_requests", "max_serving_usd", "quote_sha256")
}
body["id"] = str(uuid4())
```

After approval, send `client.post(path, json=body)`. Poll
`GET /v1/managed-runs/{id}` with the new ID. If the response was lost,
replay the same body including the ID. A second session for the same model
is blocked while the first is active. Once serving, use the model from
`progress.endpoint.model` with `POST /v1/chat/completions`.

## What one run does

1. Reserve training and serving allowances in the durable journal. Check source
   permissions, the base-model digest, method and workspace time limits.
2. Stage only the training partition in encrypted S3. Keep held-out cases on the
   operator. Record the complete AWS requests before dispatch.
3. Create and verify an independent Scheduler stop rule before allocating one GPU.
   Train offline with network isolation and the same unprivileged socket restriction
   as the serving worker. SFT, DPO, reward training and reward-based GRPO use the
   existing training implementations. Opted-in synthetic profiles support
   [recorded Harbor workflows](managed-runs.md#harbor-training) via JSON actions.
4. Import the bounded output archive, reject unsafe entries and verify the complete
   artifact against the admitted run, dataset, base model and training contract.
5. Arm an endpoint-deletion schedule, then create the immutable model, endpoint
   configuration and endpoint. Verify the AWS deployment and run held-out cases
   using IAM-signed completions. No request is automatically retried.
6. Publish `/v1/chat/completions` only after evaluation passes. On stop, disable
   new inference first, confirm provider termination/deletion, then remove the guard.

A lost create response is reconciled by the same resource name and contract.
A timeout, restart, altered resource or missing receipt cannot launch another
optimizer. Explicit AWS throttling permits a bounded retry only after a new
intent commits. An interrupted evaluation fails closed rather than replaying its
requests. Unknown creation retains its independent cleanup guard through the
original deadline and cleanup window. Source withdrawal blocks new work.

If SageMaker returns HTTP 400 with `ResourceLimitExceeded` while creating a
training job or endpoint, Studio shows **Waiting for AWS quota**. MCP reports
`provider_status` as `quota_wait`. The worker keeps the same job name, GPU
selection, budget hold and shutdown deadline. It waits 15 seconds, then 30,
then 60 and then 90 between attempts. Eight quota refusals end the run.
You can stop while it waits. If a retry loses its reply, the worker checks for
the job and keeps the original shutdown guard until the outcome is known.
Compute holds still require billing reconciliation.

## Restart and stop

After an operator restart, new inference waits until the controller confirms
the running endpoint and its original, enabled shutdown schedule. It checks
the schedule before evaluation and publication, then refreshes the check
every 15 seconds while serving. A failed schedule read pauses admission.
After 30 seconds without confirmation, even a stalled controller cannot admit
new requests. A temporary pause returns HTTP 503 before reserving a request.

If the schedule disappears or changes, the controller disables traffic and
starts cleanup of the resources it can verify. It leaves replaced resources
for operator review. Stop blocks new requests immediately. An in-flight call
may still finish or fail. Its reservation stays on the ledger, and the
controller never resends the request. Compute holds remain until reconciliation.

When the last allowed request settles, the controller shuts down the worker
early. Failed calls also consume their slots. The original lease and independent
shutdown schedule still apply even if a request hangs.

SageMaker inference reuses local AWS service definitions on up to four worker
threads. Each request still resolves credentials in a fresh session and checks
the account, live model, endpoint and configuration before signing. Named
profiles and custom SDK data paths use their own loaders.

## Operator setup

Use a dedicated `ManagedProfile` with `compute.backend: aws-sagemaker`, an absolute
local artifact cache, one `amd64` GPU, a reviewed full hourly rate and digest-pinned
training/serving images in the account's regional ECR registry. The AWS fields are
validated by `managed_sagemaker_models.SageMakerCompute`:

- `region`, `account_id`, private encrypted `bucket`, and a dedicated `prefix`.
- `workload_role_arn`, `execution_role_arn`, and `cleanup_role_arn`.
- `serving_image` and ordered `instance_types` from the reviewed single-GPU pool.
- Bounds for pending capacity, provisioning, download, startup, training, serving,
  cleanup and artifact size. No Spot instances or Capacity Blocks are requested.
- Optional `enable_thinking` selects the model's documented chat-template mode.
  Leave it unset to preserve the template default, or set it to `false` for a
  supported non-thinking model such as Qwen3. The setting is frozen in the
  deployment, SFT and DPO training contracts. With a chat template, the DPO
  worker formats each pair as a user message and two alternative assistant
  replies. It rejects pairs that change the serving prefix, exceed the sequence
  limit or tokenize to identical answers. Plain text models keep their original
  pair format. Pin a training image with this support before relying on it.
  Benchmark base and trained models with the same mode.
- Optional `compute.aws.evaluation_batch_size` groups held-out prompts from a
  single run into one signed invocation. It defaults to 1. Pin a serving image
  built with batch support before enabling it in a new profile. Start with 4
  and compare scores, token totals, peak GPU memory and elapsed evaluation time
  against the same model and dataset at 1.
  For text evaluations spanning several batches, the controller selects the
  reviewed sample first. It groups inputs by UTF-8 byte length when this
  reduces estimated padding and leaves room for the signed request envelope.
  Expected answers never influence grouping. This can change the order of
  dispatch. Tokenizers and shared prefixes differ, so compare measured elapsed
  time and quality on the actual workload.
  The operator limits batches to 32 prompts and reduces the width until the
  padded input and output bounds fit 8,192 tokens, falling back to single
  requests for longer contexts. The worker counts each prompt against its
  allowance, including failed generations. Each response must match its case
  and model. Stop takes effect between invocations. An incomplete batch fails
  the gate without a retry. The report counts the full wait for each case
  in a batch. Use wall time across the whole evaluation to measure throughput.
  During an SFT or RL workflow evaluation, Harbor can run up to eight tests
  concurrently under this limit. Each test follows its own sequence of
  recorded tool calls. The operator waits up to 30 ms for independent actions
  to share an invocation, then sends the available work. Width one skips
  collection. In the evaluation receipt, `model_requests` counts every action,
  `endpoint_invocations` counts calls to the worker and `max_batch_used` is the
  largest group sent. The task score still requires independent verification.
- Optional `compute.aws.inference_batch_size` controls simultaneous chat calls on
  one SageMaker worker. The default is 1. A value of 4 enables up to four pending
  calls. The operator caps this at 32, the session request count and 8,192
  padded tokens across the batch. The inference budget and each application key
  can impose a lower concurrency limit. Use a new profile with a compatible pinned
  worker image. Existing profiles keep their single-request behavior.
  [Queued chat](training-loop.md#reuse-a-warm-session-and-collect-corrections)
  can also group follow-up messages. For groups of eight, set both batch
  limits to at least eight and check the application and budget limits.

  For a file with 24 short prompts, set both batch limits to 24 on a compatible
  profile. A 288-token input limit and a 32-token output limit reserve 7,680
  tokens across the file. Check the actual prompt length including chat
  templates before using these limits. The session and shared budget must
  allow 24 requests at once. The budget defaults to four. An application also
  needs enough available requests and an appropriate per-minute limit.
  Check the reported `max_batch_size` before dispatch. Benchmark with your
  own examples, including the slowest output, before increasing concurrency.

### Continuous batching for concurrent chat calls

For a new profile with a compatible pinned worker, add these settings under
`compute.aws` and keep the verified model at native precision.

```yaml
inference_batch_size: 8
serving_attention: sdpa
continuous_batching: true
```

The worker uses the Transformers continuous decoder with private cache pages
for independent requests. A completed row releases its slot even during a
longer generation. Each request retains its output limit, timeout and usage.
The operator still bounds concurrency by the request allowance and context
size. A profile that fits only one row uses ordinary generation. Packed
evaluation retains exclusive access and drops the idle decoder before it runs.

For short prompts with a large input limit, set `continuous_page_admission: true`
on a new continuous profile and raise `inference_batch_size` to the desired
caller limit (up to 32). For example, a 512-token input and 32-token output
limit normally allow 15 simultaneous requests. With page admission, 32
prompts of 224 tokens or fewer can fit at once. Each request reserves its
tokenized input plus the requested output rounded up to private 32-token
pages. All active rows together use at most 256 pages. A caller waiting
for pages keeps its place and original deadline. It spends no generation
allowance until admitted. When all caller slots are occupied, new calls
receive HTTP 429. Keep the single-row fallback for long contexts.

Run one worker per customer and loaded artifact. A queue belongs to that
worker for its lifetime, including idle periods. A second worker cannot
submit to it or stop its decoder, even with the same model name. This
guard supplements the deployment's customer and GPU placement checks.

Use this mode for full-attention Qwen3 and Llama causal models with standard
rotary positions, plain text, greedy generation and an unmodified cache. The
worker rejects unsupported generation settings. The model and bounded KV
cache must fit together on a single device. A timed-out request is cancelled
and the decoder drains existing work before accepting a new cohort. A caller
can receive a busy response during that time. There is no automatic replay.

Compare with the same profile omitting both continuous settings. Check the mix of
short and long outputs at sustained concurrency. Compare exact answers, errors,
throughput and tail latency as well as GPU time per correct answer. Count setup
and idle time separately when estimating the full bill.

For a dedicated worker, `faraday_compute.efficiency.continuous.run_window`
accepts a list of dictionaries with `input` and `limit`, a fixed `clients`
count and an optional GPU utilization callback returning 0 through 100.
Use `summarize(window, expected_strings, hourly_usd)` to count exact stopped
answers and price the entire interval. Every call consumes request allowance.
Keep raw responses private. The timer includes tokenization, worker waiting,
generation and drain. It excludes transport, loading and external queues.
At fixed concurrency a faster worker receives requests sooner. This measures
capacity under load, without simulating a fixed external arrival rate.

### Reducing repeated work on one model

These optional settings under `compute.aws` apply to new serving profiles.
Pin a compatible worker image before changing them.

- `serving_attention: sdpa` selects PyTorch scaled dot product attention at
  model load. The default is `eager`. Confirm model support before enabling it.
- `reuse_batch_prefix: true` processes common instructions once per packed
  invocation on a full-attention Qwen3 model with standard rotary positions.
  Set both batch sizes above to 8 to allow eight prompts per inference batch.
- `reuse_mixed_prefixes: true` also allows multiple exact prefixes within
  one explicit batch. This requires `reuse_batch_prefix: true` and extends
  support to full-attention Llama models with default or Llama 3 rotary scaling.
- `reuse_mixed_prefixes: short` considers exact token prefixes as short as
  16 tokens if at least 128 repeated tokens can be saved. It requires
  `reuse_batch_prefix: true`. The extra prefill can cost more than it saves.
  Compare the same data with sharing on and off before enabling this.
- `serving_precision` defaults to `native`. The experimental `int8` path uses
  symmetric row scales for both weights and activations. The experimental
  `int4` path packs groups of 64 weights with affine scales and keeps BF16
  activations. Both require a compatible PyTorch CUDA build and a merged
  Qwen3 BF16 model. The full model must fit for loading. Projection kernels
  are checked at startup. Unsupported settings fail startup. Embeddings,
  normalization and the language head retain their original precision.
  Re-evaluate the saved artifact, especially false-positive counts and p95,
  with the selected worker image before publishing. The quantized weights
  live only in the worker and leave the training artifact unchanged.
- `reuse_mixed_prefixes: aligned` lets each group use a different number of
  shared tokens. It requires the same settings and a worker image that
  supports this value. Try it when instructions or examples vary in length.
  Existing boolean settings keep their original behavior.

All modes need at least four rows. The default thresholds are 64 identical
starting tokens and 448 repeated token positions saved in total. The explicit
`short` option lowers those thresholds to 16 and 128 respectively.
Keep instructions first and put variable data last. With `true`, the shortest
prompt limits the prefix length for every group. With `aligned`, the worker
can move some of a shorter prompt's existing padding into the cache. It
masks those slots during generation. Every row retains at least one real
uncached token.

For example, four distinct sets of instructions can each appear twice in an
eight-row batch. If each pair shares 200 tokens, the worker can skip 800
repeated positions. It computes the four prefixes together, restores the
original row order and generates every answer separately in one batch.
Token savings alone do not predict wall time or cost. The extra prefill
and cache copy also take time.

For example, consider three requests sharing 160 tokens, three sharing 112,
each followed by six more tokens, and two unrelated prompts of one and
50 tokens. With a common prefix length the single-token prompt prevents
reuse. In aligned mode the shorter group uses its 112 real tokens and 48
masked slots. The first pass processes four rows of 160 positions and the
second processes eight rows of six. This reduces prompt work from 1,328 to
688 positions without shortening any input. Only the 544 duplicated real
tokens count toward the activation threshold.

Only an explicit packed inference or evaluation batch can reuse a prefix.
Independently queued chat calls never share this state. The worker discards it
after generation. Each prompt retains its full token counts, request allowance,
deadline and response. The serving model and lease stay the same.

When one long prompt would add substantial padding to the others, the worker
can read the shared prefix once and decode long and short suffixes separately.
The same split thresholds below apply to the original input lengths. Each
group gets its own cache rows. Results return together in the original order
under the original deadline and token limits. A plan with padding inside
the prefix keeps the original batch layout.

Qualify each setting on the target hardware with identical prompts and
generation limits. Compare answers, stop reasons, token counts, peak memory
and elapsed time per correct answer. Floating point differences can affect
greedy decoding. Count startup and idle time separately when comparing bills.

### Sharing a running model

Clients keep using `POST /v1/chat/completions` with a distinct idempotency key
for each prompt. The gateway reserves each request independently. Clients can
[wait for a free slot](inference-access.md#share-a-running-model) before reservation.
With batching enabled the worker waits up to 50 ms to combine calls with the
same output limit on the same model. A full queue starts immediately.
If prompt lengths vary widely, the worker can split these calls into two groups
to avoid padding every short prompt to the length of a long document. It runs
the oldest eligible caller's group first. Remaining calls retain their place,
deadline and slot. A split must save at least 25% of the padded input positions,
1,024 positions in total and 16 times the common output limit. This heuristic
uses token counts only. Explicit batches use the same thresholds inside a
single invocation.
Measure elapsed time, tail latency and correct responses on the intended workload.
A second generation can cost more than padding when responses are long.
Each caller receives only its own response and token counts. Worker wait time counts
toward the generation deadline. When the session reaches its request limit,
automatic shutdown waits for pending calls to settle. The separate AWS lease
deadline still applies. An uncertain generation is never replayed automatically.

To use an already running model, read `GET /v1/trained-models/{training_run_id}`.
When `serving.available` is true, use `serving.model` for chat. Studio's **Try
model** action opens that session without starting another GPU or extending
the lease. If a session is still loading, check `serving_session` for the ID to
watch in Training.

On Models, ready sessions appear first. **Try model** rechecks availability,
**View session** opens the existing run, and **Start inference** opens a quote.
The first startup is historical, measured on the original run. A different GPU
or image may take longer. Startup, evaluation and requests all share one lease.
The saved model API exposes the session ID, free request allowance and the
configured maximum concurrency. Admission still checks every request.

Use an existing session for a batch with a trusted workspace and an approved
input file containing one JSON string per line.

```sh
uv run examples/managed_lora.py batch "$TRAINING_RUN_ID" prompts.jsonl --parallel 4
```

The client resolves the original run to a ready session, caps parallelism at
the endpoint limit and returns results in input order with individual receipt
IDs. It will not start compute or retry interrupted requests. Check each
receipt before resubmitting failed items. Use a lower parallelism setting for
latency-sensitive work. The default of four assumes queued work.

For independent prompts with varied lengths, add `--group-by-length`. In
packed mode, the CLI groups similar lengths only if that reduces estimated
padding. It returns replies in input order. `prompt_number` counts nonblank
prompts starting at 1 across the files. If a batch fails, `unsent_prompts`
lists the numbers never attempted. Keep the default for file-order dispatch.
The option has no effect if the session only supports individual calls.

If the session is starting, add `--wait-seconds 600` to check every three
seconds while the current GPU loads and evaluates. The CLI remembers that
session ID and exits without sending prompts if it changes, access is revoked,
evaluation fails, time runs out or the remaining allowance is too small.
The wait does not extend the lease. The default is zero. The reported
`lookup_ms` includes any wait. Studio also refreshes active rows while
the Models page is visible.

### Reuse a GPU or start one within a limit

Use the original training ID for every batch. To allow a cold start, set a
combined dollar limit for the compute hold and the maximum request holds.

```sh
uv run examples/managed_lora.py batch "$TRAINING_RUN_ID" prompts.jsonl \
  --start-within-usd 3.25 --seconds 600 --requests 192 --idle-seconds 30
uv run examples/managed_lora.py batch "$TRAINING_RUN_ID" more.jsonl
```

The first command asks for up to 192 slots across batches. It can start
one SageMaker session if the quote fits. The second command can only use a
ready session. A cap covers this invocation. It does not change existing
limits, reconcile cloud billing or extend a running GPU. A hold reserves
allowance. Measure the actual hosting interval, including startup, evaluation,
idle time and cleanup, when comparing costs.

With a start cap, omit `--requests` and `--idle-seconds` to use the workspace
defaults. The CLI checks the cap against every requested slot, including those
for later batches. Set `--requests` to the number of prompts for a single batch.
Without workspace defaults, the CLI requests only enough slots for this file.
Omit the start cap to use a warm GPU without authorizing a new one.

For queued work, pass multiple files for the same model and set a minimum
number of prompts before paying for a new GPU. For example, to combine two
approved files and require at least 1,000 prompts for a cold start, use
your own combined hold limit in `MAX_HOLD_USD`.

```sh
uv run examples/managed_lora.py batch "$TRAINING_RUN_ID" first.jsonl second.jsonl \
  --min-start-prompts 1000 --start-within-usd "$MAX_HOLD_USD"
```

The CLI reads all files before contacting the workspace and preserves file
and line order, including repeated prompts. A smaller job can still use a
ready or starting session. If none exists, the command exits without saving
the input or starting a GPU. Combine more work and submit again. There is no
background queue. With this option the new session requests exactly the input
count unless you explicitly reserve extra slots with `--requests`. Extra slots
never count toward the minimum. The worker still enforces its own batch width,
budget, idle limit and deadline. The minimum is a count of work ready now,
not a guarantee that all requests fit in the lease.

For the same flow over HTTP, request
`GET /v1/managed-runs/{training_id}/serve?prefer_warm=true&serving_seconds=600&serving_requests=192&idle_seconds=30`.
For `reuse` or `wait`, pin `serving.session_id` and check the trained model
again before sending prompts. For `start`, review the quote and submit its
limits, including `idle_seconds`, with a new ID. If another caller starts
first, resolve once more. Never repeat a start or a prompt after an uncertain
response. The CLI reports the session ID, action, new compute hold, time to
ready and batch duration.

The idle timer starts when a model passes evaluation. Pending requests prevent
idle shutdown and settled requests reset the timer. For a new SageMaker
session the maximum idle time is five minutes or the workspace limit, whichever
is shorter. Omit `idle_seconds` or pass zero for an immediate start with the
workspace timer. A scheduled start needs an explicit timer. To shorten it, use
at least 10 seconds and less than the session lifetime. A lease of 10 seconds
or less already has a shorter hard stop. Use the returned limit in the start
request. Reuse never extends a running session.

For training, use **After evaluation → Save and stop the GPU** or pass
`serving_requests: 0` to `POST /v1/managed-runs/prepare` on an AWS workspace
with `save_after_evaluation` enabled. This still pays for startup, training,
held-out evaluation and cleanup. The candidate is deleted without publishing
an inference endpoint. After cleanup, a passing artifact can be started from
Models with a separate quote. To try a few prompts while the GPU is warm,
choose four requests instead. The GPU stops at the request cap, idle limit
or absolute deadline. Reward training always saves a scorer separately.

### Schedule one GPU before the first request

In Studio open a saved model, choose **Start inference**, then set **First
request** to a local time. For a batch due in 10 minutes the CLI equivalent is

```sh
uv run examples/managed_lora.py prewarm "$TRAINING_RUN_ID" --in-minutes 10 \
  --l4-only --start-within-usd 1.56 --seconds 900 --idle-seconds 300 --requests 32
uv run examples/managed_lora.py batch "$TRAINING_RUN_ID" prompts.jsonl --wait-seconds 720
```

The dollar cap is an example. The first command reserves one workspace slot
and compute allowance now. The second waits for that session and sends prompts
as soon as it passes evaluation. Omit the second command until you need it.
Use the session ID to cancel before launch. A restart preserves the schedule.

Add `ready_at` (UTC Unix seconds within 24 hours) and optionally `l4_only=true`
to the GET above. For a start offer, submit the same values with the reviewed
limits and digest. The API calculates `prewarm_at` from the training run's
endpoint startup (four minutes if unknown), evaluation time and up to ten
seconds for handoff. It caps this lead below the idle limit so that an early
finish stays usable at the target. Short idle limits may leave some startup
time on the first request. If the start time has passed, work begins immediately. A late
controller skips an unstarted request after the target. Readiness depends on
capacity and evaluation. L4 placement permits only approved G6 instances.

Waiting in the queue uses no GPU time. Hosting includes startup, evaluation
and idle time. Scheduled sessions require a positive idle limit, which starts
when evaluation passes and resets after each completed request. A warm lookup
does not reset the clock. The original lease and request limits always apply.
Connect later with the original training ID and `prefer_warm=true` without a
new target. The result is `wait` or `reuse` while that session is active.

### Set workspace defaults for merged LoRA

Under `compute.aws` in a new profile, an operator can set the following fields.

```json
{
  "use_training_archive": true,
  "max_artifact_bytes": 10737418240,
  "session_defaults": {
    "sft_model": "qwen3-4b",
    "sft_steps": 210,
    "metric": "json_match",
    "serving_requests": 32,
    "idle_seconds": 300
  }
}
```

Register the chosen causal model with SFT enabled. Set the compute ceiling
from the remaining allowance after previous holds and charges. Keep the same
inference budget. Switch profiles only when no run is active.

Studio, the compact prepare API and `managed_lora.py preview` use the configured
SFT model and step count when omitted. Explicit choices take precedence.
Check the resolved settings and limits in the saved plan before submitting.
Each training run retains its
adapter and exports merged weights for inference. After a passing evaluation,
the same endpoint stays available until it reaches the idle, request or absolute
time limit. Reopening that model with `prefer_warm=true` returns the session
without a second reservation. No GPU is kept running between expired leases.

With `use_training_archive`, the operator hashes the SageMaker output during
import, verifies its extracted model and adapter against the training receipt,
and serves the original encrypted archive with a pinned S3 ETag. The worker
independently verifies the reviewed artifact before loading it. Retain the
original job output for as long as the model should be restartable. This avoids
a second gzip pass and the 5 GiB single-upload limit on serving archives. The
operator's compressed and expanded size bounds still apply. Existing profiles
keep their original archive format and digest.

### Size a larger model

Run `faraday managed size-model /path/to/snapshot` on the operator. It hashes the
local files and prints storage settings, estimated device memory, and candidate
instances. It makes no upload, profile change or GPU request. Guided AWS setup
uses the same calculation. For an existing operator, review the proposed storage
values against the largest snapshot in the pool before issuing a new signed
profile. Keep the existing limits if they're larger. Preserve prior spend and
open holds when changing profiles.

The estimate assumes dense BF16 weights. The volume covers the input, two
copies of the planned output and 8 GiB of workspace. The output estimate
allows 25% above the snapshot plus 1 GiB. Direct archive reuse avoids a second
upload for large outputs. Existing signed profiles retain their exact limits.
Bounded extraction, per-file 5 GiB input shards, the 500 GiB volume limit
and workspace storage reservations still apply.

Training uses one card. In addition to G5 and G6, operators can
review G6e or G7e (2, 4 or 8xlarge) and P5 (4xlarge) in a pool of up to five
instances. Each placement needs an approved regional rate, IAM permissions,
separate training and hosting quota, and a compatible image. Check the
[instance specifications](https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html)
and qualify the actual model, context, adapter, optimizer and batch size.
The estimate does not guarantee runtime fit or live capacity. An empty list
means the estimate exceeds the supported training devices.

For hosting, run `faraday managed size-model /path/to/snapshot --hosting`.
This sizes an uncompressed S3 prefix without training output copies. Use a
separate serving profile for `ml.g7e.12xlarge` (2 cards) or one of
`ml.g6e.12xlarge`, `ml.g5.12xlarge` and `ml.g6.12xlarge` (4 cards). Set `compute.gpu_count` to match every instance in the pool.
The hourly rate covers one whole host. Training submissions remain disabled
on these pools. Existing signed profiles retain their prior worker settings.

The worker keeps contiguous blocks of Llama, Qwen3 or Qwen3 Next text decoders
on each card and checks the actual placement before accepting traffic.
Use an uncompressed source checkpoint and ordinary batches. Leave continuous batching,
prefix reuse and session defaults off. Size for the full BF16 model, then
verify placement, memory and output on the requested machines. Layer sizes
can differ, especially with mixture-of-experts checkpoints.

For a merged Qwen3 decoder, an operator can select `serving_precision` of
`int4` or `int8`. Packing happens after loading and leaves the embedding
and output layers in BF16. The worker checks each projection shape per GPU.
An unsupported kernel fails startup. Compare the same held-out tasks at
native and packed precision before promoting an endpoint.

For Qwen3 Next 80B-A3B, `serving_precision: int8` and a four-GPU
serving profile pack only the routed expert weights. The worker reads
the verified BF16 checkpoint on the host, transfers one packed layer at
a time and checks the placement of every block and its scales before
accepting requests. Activations, attention and the shared weights stay in
BF16. Allow room for the uncompressed checkpoint on disk and in host
memory. The sizing command reports dense BF16 requirements even when an
operator plans to pack the experts. Validate the exact batch, context,
time limits and devices in an isolated deployment before enabling traffic.
Profile changes still require their own review and authorization.

### Run multiple prompts on one GPU

On **Models**, choose **Run batch** on a ready model, enter one prompt per
line and review the total request hold. Studio groups a paste into sequential
calls on the same warm session when both the session and budget report enough
remaining requests. Ten prompts at width four use three calls (4, 4, 2).
Studio groups similar lengths within one paste when that reduces padding
estimated from UTF-8 bytes. Replies stay in input order. If a group fails,
the receipt and unsent lists identify the original nonblank prompt numbers.
Batch composition can affect generated text. Check quality on your workload.
Each prompt has its own hold and receipt. The form allows up to 128 prompts,
or a single group when capacity details are missing or the width is two.
If a call cannot be confirmed, Studio keeps earlier replies, shows the IDs
to check in Inference and counts unsent prompts. It never retries the group.

The CLI groups prompts automatically on an idle worker that advertises
`serving.max_batch_size` of at least two. The default group size is four.
Use `--parallel 8` to allow up to eight prompts on a qualified session.
The CLI respects the advertised group size. Individual chat calls always
use at most four workers, including when packing is unavailable.
Use `--separate` to compare individual chat requests.
Groups run sequentially. A final single prompt uses the chat endpoint.
If a group fails, the CLI returns its IDs for review and reports the count
of unsent prompts. No failed group is retried as individual requests.

Check quality at the batch size you plan to use. A reply can change when
the same model processes different groups of prompts. Compare each case
against its expected answer and check for new mistakes even when the total
score is unchanged. Use `--parallel 1` to submit one prompt at a time.

#### Check speed and quality on one warm GPU

Use approved evaluation JSONL with exactly three nonempty string fields per
line. Keep IDs unique and opaque. For example,

```json
{"id":"sample-01","input":"Return the sum of 2 and 3 as JSON.","expected":"5"}
```

The example below needs a ready session with room for groups of eight.
Choose a number of cases divisible by both group sizes. For 96 cases
at a hold of $0.01 per request, both passes together require $1.92.

```sh
uv run examples/managed_lora.py benchmark "$TRAINING_RUN_ID" cases.jsonl \
  --baseline 4 --candidate 8 --max-hold-usd 1.92 > comparison.json
```

The command sends only the inputs to the current model. It never starts a GPU
or retries an uncertain request. Both passes use the same session and prompt
order. The command checks limits before each pass and stops on a session
change. The cap covers request holds. Active compute estimates use the
reported hourly rate and elapsed time during each pass, excluding startup,
idle time and shutdown. An unknown rate leaves those estimates empty.

The output records case IDs, individual receipts, correctness and throughput.
Use `--metric exact_match` for text or the default `json_match` for JSON.
On a later run add `--reference comparison.json` and write to a **new** file.
This also checks the current candidate against the previous candidate for
the same training run, file digest, metric and output limit. The command
returns a nonzero exit code for incomplete runs, any newly missed case or
zero correct candidate replies. Existing errors can remain even when the
comparison passes. Review accuracy and repeat with representative data
before changing a deployment.

##### Measure sustained inference without startup

Use `--sustained-passes N` for an already queued workload. The command sends
one warmup batch at each width, then times N passes through the same file at
that width, one batch at a time. Both windows use the same ready session.
No GPU starts, automatic extensions, model switches or retries occur.

For 96 cases, ten passes per width and widths 4 and 8, the request count is
`2 × 96 × 10 + 4 + 8 = 1,932`. At $0.01 held per request this requires $19.32
in available request holds. Check the session lifetime and remaining slots
first. The hold cap includes warmups and is separate from the GPU hourly rate.

```sh
uv run examples/managed_lora.py benchmark "$TRAINING_RUN_ID" cases.jsonl \
  --baseline 4 --candidate 8 --sustained-passes 10 \
  --max-hold-usd 19.32 > sustained.json
```

- Read `sustained` first. Both timed windows must reach 60 seconds and
  20 batches. A shorter run still prints its observations and exits nonzero.
  The command never sends extra requests to satisfy those thresholds.
- Check `correct_per_pass` and `regressions`. A case the baseline gets right
  even once must pass every candidate attempt. Repeated inputs test stability
  and throughput. They do not increase the number of distinct evaluation cases.
- Compare `active_usd_per_1000_correct` and `batch_p95_ms` together.
  Active compute equals the session hourly rate times elapsed seconds divided
  by 3,600. The timer includes API calls, gaps and scoring. It excludes
  provisioning, warmups, the session checks and shutdown. Batch latency
  starts at dispatch, excluding any time spent waiting to fill the queue.
  These are compute estimates. The full bill can include other charges.
- `compute_time_saved_fraction_per_correct` compares time per correct reply
  at the same rate. Positive values mean the candidate used less time.
  This field stays empty for short runs, any regression, or zero correct
  replies at either width. Token rates use reported counts only. The cost
  per million tokens combines input and output at this workload's actual mix.

##### Compare the cost of passing an evaluation

Studio shows the estimated cost per 1,000 passing cases under **Inference cost**.
The managed run detail API returns the same figures under `inference_cost.graded`
when it has a serving rate, elapsed time and consistent case counts.

- `usd_per_1000_passed` divides the estimated GPU cost of the timed evaluation
  by the number of cases that passed, then multiplies by 1,000. A workflow
  with multiple tool calls counts once. Time spent on failures is included.
- `usd_per_1000_passed_with_startup` allocates one recorded endpoint startup
  to that evaluation. An unknown startup leaves this estimate empty.
- Both rates are empty when no case passes. The estimated evaluation cost
  remains visible even when the worker lacks token counts.

These estimates exclude later requests, idle time outside the evaluation
and training. Compare runs on the same cases and grading rules. Check the
full session estimate separately to see the cost of keeping capacity idle.

##### Measure cost per correct lookup on a ready model

Use the same synthetic questions across model sizes. Preview the workload offline
without credentials or GPU access.

```sh
uv run examples/benchmark_lookups.py
```

The 48 cases span orders, returns and shipments. Every model sees all three
tools. It chooses a tool and supplies the record ID before the local replay
returns a previous and a current status. A second model response must report
the current status exactly. The benchmark rejects early answers, invalid actions
and truncated replies. Each lookup uses at most two requests.

For a ready session, set the cap to cover up to 96 request holds. At a hold of
$0.01 per request, one pass needs at most $0.96. The hold cap is separate from
the cost of a running GPU. The example never starts, extends or stops a session.

```sh
uv run examples/benchmark_lookups.py --run "$TRAINING_RUN_ID" \
  --width 8 --max-hold-usd 0.96 > lookups.json
```

Use widths 1, 2, 4 or 8. Each group sends the first actions together and then
the valid follow-ups together. The worker can reuse common instructions when
its approved profile enables `reuse_batch_prefix`. A single remaining action
uses the chat endpoint. With a compatible operator, add `--queue-seconds 5`
to allow up to five seconds per dispatch for other requests to finish. This
wait counts toward measured latency and cost. The default is zero.
An uncertain response stops the run and preserves
request IDs for review without retrying.

Compare `correct` and individual `outcomes` first. The command exits nonzero on
any miss or incomplete pass. For equal quality, compare
`active_usd_per_1000_correct` and `group_p95_ms`. Each pass includes the API,
model, replay and scoring time after the session check. Estimates use the
reported instance rate and exclude startup, idle time outside the pass,
training and non-GPU costs. A missing price or zero correct answers leaves
unit cost empty. This short synthetic check measures a burst. Use the
sustained test above for a longer single-turn workload.

For a lower input-token count, add `--compact`. The first call still chooses
among all three tools and supplies the ID. After that lookup succeeds, the
second call receives the original question and the entire observation. It
omits the tool catalog and the previous assistant turn. Both calls still
require valid JSON. This optimization applies to this single-read task only.
Compare `outcomes` for the same cases before drawing cost conclusions.

The `turns.tool` and `turns.answer` reports count requests, dispatches, elapsed
seconds and reported token usage. Time includes sending, queueing and receiving
each group once. `other_seconds` includes local replay, scoring and bookkeeping.
`active_usd_per_million_tokens` blends input and output tokens at this task mix.
Compare that metric only for equivalent workloads. Shorter prompts can make a
correct task cheaper while increasing the blended price per token. Incomplete
or inconsistent usage leaves token rates empty.

For direct API use, send a workspace-authenticated
`POST /v1/inference/batches` with fresh UUIDs in the body. Application
credentials retain their existing single-request scope.

```json
{
  "model": "managed-0123456789abcdef0123456789abcdef",
  "max_tokens": 96,
  "items": [
    {"id": "1291e9ee-eed9-47fd-8c95-7af676093442", "prompt": "Classify a duplicate invoice."},
    {"id": "1d89cb4e-7ed4-4af0-9408-842d501fc140", "messages": [
      {"role": "user", "content": "Classify this missing SKU."},
      {"role": "assistant", "content": "Is it on the purchase order?"},
      {"role": "user", "content": "Yes. It is missing from the delivery."}
    ]}
  ]
}
```

Each item takes either a short `prompt` or the full text `messages` for one
conversation. Include prior replies and end with the new user message.
Submitting the group together avoids waiting for concurrent chat requests
to arrive in the same window. Send the next group after the previous one
finishes. Use the direct model ID and the current limits returned by
`GET /v1/trained-models/{training_run_id}`. The API accepts 2 to 32 text
prompts, subject to both worker batch limits, concurrency and remaining budget.
Each item uses one slot. The operator acquires all reservations in one
transaction. A failed admission rolls them all back. An admitted group uses
one signed SageMaker invocation after live account and deployment checks.
One oversized or invalid worker response can fail the entire group.
Check each `GET /v1/inference/requests/{id}` before resubmitting any prompts.

When a serving resource disappears between an AWS description and its tag
lookup during cleanup, the controller checks its name again. The controller
waits for a deleting endpoint and releases its dependencies only after AWS
confirms absence. If the resource still exists and ownership cannot be
verified, the run requires operator review.

### Read startup metrics

For new deployments Studio shows measured AWS endpoint startup when the
provider supplies both timestamps. This includes worker initialization, which
includes tokenizer and model loading. Do not add those durations. The worker
verifies the local artifact while initializing the installed runtime and checks
the files again after loading. Peak GPU memory covers PyTorch allocations on the
worker through evaluation. Driver and other non-PyTorch memory are excluded.
These optional metrics need no additional AWS permissions. Omitted metrics
mean no measurement was available.

The API's workload role must use automatically renewed container, instance or web
identity credentials. Personal SSO and static keys are rejected for provisioning.
`managed_sagemaker_policy.policies(profile)` produces separate scoped workload,
execution and cleanup documents plus service trust documents. It installs nothing.
The workload receives no role-management permissions; `iam:PassRole` is limited to
those two service roles. Keep workload, execution and cleanup roles distinct.
Use a dedicated resource prefix and roles per workspace. Limit S3 listings to the
tenant path including its trailing slash. A bare prefix can match a sibling name.
Permit ownership tags only when creating resources. Require the workspace tag on
invocation, deletion and stop requests, including the independent cleanup role.

Before installing revised policies, verify the tenant tag on running resources.
Test reads, writes and listings with two synthetic workspaces whose names share a
prefix. Verify both positive access and explicit access failures. Check that the
scheduled role can stop its own tagged job. Policy generation changes no live
permissions. Each AWS operation also needs its original workspace journal entry
before staging, status polling or shutdown.

Build `deploy/sagemaker-training.Dockerfile` and `deploy/sagemaker.Dockerfile` on the
same reviewed training runtime. The training entrypoint verifies its configuration
hash and fixed channels, sets output ownership, removes network access, drops to
UID 10000 and only then imports Torch. Stage each reviewed base snapshot under
`shared_root/models/<sha256>`. Set `FARADAY_MANAGED_PROFILE` to the profile file and
`FARADAY_APPLY_ENABLED=true` only after the installation is ready.

The existing single-writer operator journal remains required. AWS resources survive
an operator restart and are reconciled; this does not make the operator multi-writer or
remove the deployment replacement gap.

## Cost and evidence

Studio shows the current workspace's compute allowance, remaining requests and
active runs in Training and in the run form. The same snapshot is available in
`GET /v1/managed-runs/catalog` as `compute_allowance`, `inference_allowance` and
`synthetic_only`. Compute availability deducts both open holds and recorded
charges from the profile limit. Stopping a worker frees a run slot and keeps
its outstanding hold.

Remaining requests are the shared inference budget divided by its per-request
reserve, rounded down. A null allowance means there is no matching budget.
SageMaker admission checks the requested response count before starting a chat
model training job. Other clients can still use that allowance while training
runs. Each request reserves its own funds at dispatch. The catalog contains no
organization credit balances.

Serving archives use gzip level 1 to reduce packaging time on the operator.
Artifact hashes, safe file handling and unprivileged ownership remain enforced.
In a local check on a 64 MiB prefix of the pinned Qwen3-4B safetensors, level 1
took 2.37 seconds versus 6.19 seconds at level 9, with 53,785,899 versus 53,287,505
compressed bytes. This measures packaging on one local sample, not cloud startup
or end-to-end latency. Record import, packaging, capacity, download, model loading
and generation separately when assessing startup performance.

Admission reserves `(requested lifetime + cleanup window) × reviewed hourly rate`,
plus the configured training overhead. Automatic placement uses the full
pool ceiling. A run pinned to one GPU type can use its own operator-approved
[training ceiling](#a-smaller-hold-for-a-single-instance-type). The Studio form
includes the reserve and respects workspace time limits.
Storage and shared infrastructure need their own allowance. A stop schedule is a
cleanup control, not an AWS billing cap. Holds remain until measured charges are
explicitly reconciled with billing evidence; a completed job never means zero cost.

### Find missed synthetic cases

Open a run in Studio and expand **Review failed synthetic cases** under
**Evaluation**. The managed run API returns `progress.evaluation.synthetic_test_rows`.
The MCP training status includes the same field under `evaluation`.
`incorrect` lists finished answers that failed the grader. `errors` lists
requests or replies that could not be scored. Both use one-based positions in
the original `test.eval.jsonl` file, skipping blank lines, before batch sorting.
For example, `{"incorrect":[1,5],"errors":[4]}` means the first and fifth
answers were wrong and the fourth case had no usable answer.

For a new synthetic text evaluation of up to 1,000 cases, open **Evaluation**
and **Review test cases** on the run. Filter misses and errors or download the
complete CSV. Request `GET /v1/managed-runs/{id}?include_cases=true` to include
`evaluation_cases` in the owned run detail. Each row shows
the full wait for its batch. The estimated cost per row is the observed
call time times the placement's hourly rate divided by 3,600 seconds and by
the batch size. This includes the call round trip and excludes startup,
idle time and shutdown. A missing rate leaves the cost blank. Use the
separate session estimate or billing receipt for total spend.

Only tests with misses include `synthetic_test_rows`. Older runs without
timings, shared checkpoints, customer data and Harbor trials have no case
table. Reports contain no case IDs, prompts, answers or provider messages.
Opening the table makes no model calls.

### Smaller serving image for eager inference

For merged models using the eager PyTorch runtime on Linux amd64 with the
reviewed Python 3.12 CUDA 13 training image, build a separate serving image.

```sh
docker buildx build --platform linux/amd64 --network=none --provenance=false \
  --build-arg TRAINING_IMAGE="$PINNED_TRAINING_IMAGE" \
  -f deploy/sagemaker-inference.Dockerfile -t "$SERVING_TAG" --load .
```

The image splits CUDA and PyTorch into reusable layers. Training packages,
Triton compilation and dataset tooling are omitted. Keep the full image for
workloads requiring those dependencies. Qualify actual GPU inference and
compare the same verified weights, evaluation set and model outputs before
rolling out. Check end-to-end cold startup separately from warm request latency.

Publish to the profile’s existing serving repository and set
`FARADAY_SAGEMAKER_SERVING_DIGEST` on the operator to the reviewed image
digest, including the `sha256:` prefix. A customer request cannot select
a registry, repository or digest. New quotes bind that selection and new
runs pin it before dispatch. Remove the setting to return future runs to the
profile image. Existing sessions retain the image selected at admission.

### Evaluate the original base

A checkpoint recheck reuses the saved serving archive. A base check requires a
worker built with base snapshot support. Set `FARADAY_SAGEMAKER_BASE_EVAL_DIGEST`
on the operator to the exact approved serving image digest, including `sha256:`.
The value must match the active serving digest above or the profile image if
no override is set. Unset it to block new base checks. An operator update alone
cannot qualify the GPU image. Verify the image with a synthetic checkpoint
and an approved budget before offering it to users.

The worker uses the [uncompressed SageMaker model format](https://docs.aws.amazon.com/sagemaker/latest/dg/large-model-inference-uncompressed.html)
under the original project’s model prefix. Only the pinned base files are
staged. The operator verifies the source and local snapshot before provisioning.
The isolated worker checks the complete downloaded snapshot before and after
loading. Test cases stay with the evaluator. Both checks reserve only the
serving lease and cleanup allowance. They use the scheduled shutdown guard
and end without publishing an inference endpoint. Billing reconciliation is
still required. The timed cost per correct case excludes startup and cleanup.

### Prefer lower hourly prices

Set `FARADAY_SAGEMAKER_RATES` on the operator to a reviewed local JSON file.
For example, for a profile permitting only the two types below, use the following
shape with current USD prices in the workload region.

```json
{
  "region": "us-east-1",
  "reviewed_on": "2026-12-12",
  "training": {"ml.g6.xlarge": "1.127", "ml.g5.xlarge": "1.408"},
  "serving": {"ml.g6.xlarge": "1.1267", "ml.g5.xlarge": "1.408"}
}
```

The operator loads the file at startup. Both tables must exactly match the
profile pool and stay within its hourly ceiling. Review prices and restart the
operator after changes. New runs record both tables, including saved-model
restarts. Existing runs keep their original order. With no file the profile
order applies. A tie preserves profile order. AWS can select a higher-priced
option when capacity is limited. Compare time and quality as well as hourly rates.

### A smaller hold for a single instance type

If your operator approves a separate hourly ceiling for an exact GPU type, add
an optional field to the reviewed rate file. For the example table above, the
extra field could be `"pinned_training_hourly_usd": {"ml.g6.xlarge": "1.127"}`.
Check current regional prices before choosing a ceiling. Every listed instance
must already be in the pool. The ceiling must cover both its training and
serving rates and cannot exceed the pool ceiling. The operator rejects the
entire file on an invalid entry. Run `faraday managed rates PROFILE.json` with
the file configured to check it offline. Restart the operator to use it.

This setting applies only to a new training run with an explicit instance type
and its attached evaluation and serving stage. Both AWS requests must use that
type. Automatic placement, other types, capacity retries and separate restarts
of saved weights still need the pool ceiling. An estimate alone never reduces
a hold. Existing workflows retain their original prices and holds. Editing
only this ceiling preserves previously approved serving retries. A change
to the underlying price table still requires review.

For example, take two 60-second stages, 1,800 seconds of cleanup per stage and
$0.10 overhead. At a pool ceiling of $1.515 per hour the hold is $1.665500.
With the exact instance above it is $1.264568. Both stages round up separately.
The lower hold leaves $0.400932 more available. Actual charges still require
usage evidence. A 60-second deadline can interrupt either stage.

### Observed placement costs

Studio and the run API show `compute_estimates` for observed single-instance
placements. Training uses SageMaker billable seconds. Serving uses the elapsed
window from endpoint creation through confirmed cleanup at the initial ready
rate. Missing placement or timing leaves the corresponding estimate absent.
When the original run has no per-instance rate, Studio shows the measured
time and marks the rate unavailable. The billing check still works with
verified usage. Gross estimates exclude credits, storage and shared overhead. Reconcile
against AWS billing separately. [Check one or both stages by resource ARN](managed-runs.md#check-aws-billing-for-a-run)
when the payer has resource-level data for SageMaker.

Use `batch_size` and `gradient_accumulation_steps` in the compact preview API
(or `--batch-size` and `--gradient-accumulation-steps` in the example) to
process more rows per forward pass. Keep their product fixed to compare the
same effective batch and verify memory use and held-out quality before adopting it.

### Check SageMaker credits

Run this on a billing workstation with the payer profile and the 12-digit account
that runs the workloads. Keep the output private. Studio and the training role
do not need billing access.

```sh
uv run --locked python scripts/aws_credits.py --profile "$BILLING_PROFILE" --account "$WORKLOAD_ACCOUNT"
```

The profile needs `billing:GetCreditAllocationHistory`, `billing:GetCredits` and,
for a linked account, `organizations:DescribeAccount`. The script checks the caller
with STS. It reads the current UTC month's
[allocations](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_billing_GetCreditAllocationHistory.html)
and the [credit inventory](https://docs.aws.amazon.com/aws-cost-management/latest/APIReference/API_billing_GetCredits.html).
It only prints details for grants applied to that account's SageMaker usage and
makes no Cost Explorer requests.

- A positive `offset_usd` means AWS recorded a reduction for SageMaker in that
  account. A null value means no matching record was found. Charges may arrive later.
- `estimated_bill` means at least one allocation can still change.
- `estimated_remaining_usd` belongs to the whole grant. Other services and accounts
  can draw on it. A missing grant or balance remains unknown.

Compare the offset with the gross SageMaker usage for the same account and billing
period in AWS Billing. These records cover the entire service. They cannot tell
you the cost of one model, whether a future job is covered, or what a separate
vendor charged. The check never releases a hold or changes admission limits.

### Cloud qualification

Cloud qualification must record a real nonzero optimizer update, artifact digests,
held-out results, an inference request, timings, conservative cost and confirmed
cleanup through the deployed API. Passing synthetic tests or an existing manually
hosted checkpoint alone does not establish that outcome. Synthetic preferences do
not demonstrate human-feedback RLHF, and a failed quality gate must stay failed.

References: [AWS training job API](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_CreateTrainingJob.html),
[AWS opt-in training retry strategy](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_RetryStrategy.html),
[AWS SageMaker IAM conditions](https://docs.aws.amazon.com/service-authorization/latest/reference/list_sagemaker.html).
