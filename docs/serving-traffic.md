# How much traffic covers a GPU?

Use the same arrival times, requests and output limits for each model. A fast batch
alone won't tell you what it costs to keep the endpoint open during quiet periods.

## Run the benchmark

Use a dedicated, local vLLM chat server with prefix caching enabled and support
for per-request `cache_salt`. Enable prompt token details to measure cache hits.
Use the same server settings across runs. The client only addresses IPv4
loopback. It has no cloud provisioning, credential lookup or shutdown logic.
If using a rented worker, configure its spending limit and teardown separately.

From a checkout with the dev dependencies installed, run the following example
twice, once without `--reuse` and once with it. Change the output filename
between runs. Substitute your server name, hourly costs and reference rates.

```shell
uv run python -m faraday_compute.efficiency.traffic_cli \
  --model my-adapter --port 8000 --rps 25 --seconds 60 --mixed --seed 20427 \
  --gpu-hour 1.43 --other-hour 0.25 --reference-input 2 --reference-output 10 \
  --reuse --save /tmp/traffic-reuse.json
```

The script emits the summary to stdout and optionally saves the synthetic
responses, request timings, token receipts and grades. A nonzero exit after
saving means a request failed or an explicit requirement was missed.
Warm up the model before measuring.
Repeat with a fresh seed for a second sample.

* Four simulated tenants send synthetic stock and QA decisions in proportions
  of roughly 50/30/10/10. The mixed option replaces about 30% of these with
  two-item JSON lookups over inventories of varying lengths. Each case has
  an independent, deterministic answer. No result cache or model fallback runs.
* Six equal periods have relative arrival rates of 1, 3, 0, 1, 2 and 1.
  Requests arrive on a fixed clock. Backpressure from the 256 client slots
  counts toward latency and the 15-second deadline. Reported percentiles use
  nearest rank across all arrivals. The measurement excludes external network
  latency. The workload is a stress test, not a forecast of customer demand.
* By default each request uses a different cache salt. With `--reuse`, only
  requests from the same synthetic tenant in the same run share a salt.
  This requires a backend that honors the salt. Verify the isolated run has
  zero cached tokens before attributing a change to prefix reuse. Missing
  cache telemetry is reported as null.
* Failed, empty, truncated or timed-out responses add no revenue and count as
  incorrect. Incorrect but completed answers are metered. Review accuracy,
  false shipments, task breakdowns and p95 before treating a rate as viable.
  Inspect failed runs separately. Timed-out server work may continue after
  the client deadline. Never treat a failed run as a capacity result.

## Price a replay

Reference input and output prices are dollars per million uncached tokens.
The comparison reprices delivered tokens at that rate. It cannot establish a
different provider's actual tokenization, caching, reasoning cost or quality.
Cached prompt tokens are part of input, never additional tokens.

At half the reference price, a 70% gross margin allows total direct cost of
15% of the reference bill. The script includes the entire scheduled window
and any client drain. Enter allocated networking, storage, orchestration and
other direct expenses through `--other-hour`. These example costs are assumptions.
A positive hourly headroom is the remaining allowance at the target margin.

The Python `margin` function can also charge one measured `startup_s` to the
window or spread it over `session_s` seconds of productive service. Keep
training, packaging, rental setup and idle time outside the measured window
in a separate reconciliation. Avoid billing the same seconds twice.

## Measure two ways to lower cost

Use `--mixed --compact` to constrain the lookup output to a compact JSON array.
Only syntax is constrained. SKUs and quantities still have to come from the model.
The instruction, answer key and token limit stay fixed. The server must support
vLLM regular expression structured outputs. Compare exact accuracy, cost per
correct answer and p95 against the same seed without `--compact`. A shorter
answer can reduce total generation while increasing cost per token.

To compare four dedicated workers with one shared worker, repeat the command
with `--pool-test 1`, `2`, `3`, `4` and `together` in separate runs. Use a
different output path each time. RPS in this mode is **per tenant**. Each
tenant has an independent stream and staggered bursts. The combined run
replays the identical four streams at their original offsets. With `--reuse`
the four tenants still have different cache salts.

For example, use `--seed 755104 --seconds 12 --rps 8 --mixed --reuse` for a
combined 32 requests per second. Compare the sum of the four dedicated
costs with the combined cost. Compute dedicated p95 from the union of individual
request latencies. Do not average percentiles. This models separate time-based
leases without minimums. Synchronized peaks, multi-model workers, setup and
redundancy can change the result.

## Reproduce the serving assumptions

* Try `--concurrency 32` against the default 256 with identical seeds. Only
  in-flight requests are limited. A waiting request still accrues latency.
* Set `--startup-seconds` to the observed time to start a prepared model.
  Add `--session-seconds 3600` to spread it over an hour. With no duration
  override the entire start is charged to one replay.
* Add `--correct-only` to estimate the effect of refunding wrong answers.
  The time and cost of every attempt still count.
* To exclude model-specific chat templates and stop tokens, use
  `uv run --with tiktoken python -m faraday_compute.efficiency.traffic_cli`
  with the same arguments and `--visible-tokens`. The first use may download
  the public o200k_base vocabulary. Encoding runs locally, outside the timer.
  The raw endpoint counts stay in the summary alongside the pricing counts.

## Check the margin at a useful service level

For a second test, give four workspaces eight requests per second each for
two minutes. Use a fresh seed, staggered peaks, compact lookups and a limit
of 32 concurrent calls. Replace the example prices and startup time with
your measurements. The optional quality and latency thresholds below are
examples. Set them before comparing models.

```shell
uv run --with tiktoken python -m faraday_compute.efficiency.traffic_cli \
  --model my-adapter --port 8000 --seed 60871 --pool-test together \
  --seconds 120 --rps 8 --mixed --compact --reuse --concurrency 32 \
  --visible-tokens --gpu-hour 1.43 --other-hour 0.25 \
  --startup-seconds 80 --session-seconds 3600 \
  --reference-input 2 --reference-output 10 --require-margin \
  --min-accuracy 0.95 --max-p95-ms 1000 --no-false-ships \
  --save /tmp/traffic-confirmation.json
```

The CLI saves the receipts and lists every unmet requirement in
`missed_targets` before returning exit code 1. Any failed or truncated
request always triggers that exit. The accuracy threshold includes the
entire offered load. The false shipment check flags an explicit ship
decision on an order that should be held. Review malformed responses
and other errors separately.

The `economics` fields help diagnose a miss.

* `max_cost_per_million` is the blended COGS ceiling for the billable
  input and output mix. With the CLI defaults it is 15% of the reference
  charge per million tokens.
* `required_throughput_ratio` divides the modeled cost by the allowed cost.
  A value of 1.4 requires 40% more billable tokens per second at the same
  mix, cost and session length. This is a requirement. Verify capacity
  and latency with another replay before raising the traffic limit.
* `minimum_session_s` is the shortest productive duration that could fund
  one startup at the measured throughput. Zero means a warm session already
  meets the target with no startup cost. A null duration means the target
  is unreachable by waiting longer. With no billable tokens all three
  fields are null.

All projections assume the same hourly cost and repeat the measured
traffic pattern, including its quiet periods. A test on a shared adapter
cannot predict the cost of hosting a different adapter for every workspace.

## Compare structured LoRA decisions in Studio and MCP

The structured study measures one specific product interface. Each order, QA
check, SLA check, freight load or build becomes a classification request. A
stock lookup becomes a set of row candidates with two predicted pointers.
Python parses the record, calculates quantities, puts the two operands on a
common bounded scale, anonymizes SKU keys and formats the reply. A frozen
transformer with a trained LoRA adapter and classifier scores every candidate.
There is no external fallback. A rules engine can also solve these synthetic
tasks. This experiment does not establish performance for open-ended chat,
unfamiliar schemas, unrelated models sharing a GPU or customer traffic.

### Collect a synthetic replay

Run in a fresh private working directory. Set REPO to the checkout. Install
Faraday with its training extra and a CUDA-compatible PyTorch. Stage the reviewed
local safetensors snapshots in models/4b, models/8b, models/14b or models/23b.
The worker supports Qwen3 base families at 4B, 8B and 14B and Luciole 23B.
Use the corresponding Qwen3 or Luciole instruct checkpoints. Create e.g.
8b.done containing a JSON object with the reviewed snapshot digest in the
sha256 field, as computed by faraday_compute.model_snapshot.inspect_model.
No remote model code, cloud provisioning or paid provider calls are required
by the scripts. A rented machine still incurs charges throughout the run.

For an optional historical match, stage raw.jsonl (64) and stress.jsonl
(512) before preparation. Each synthetic line supplies id, task and input.
Keep answer CSVs on the grading machine. The matched CSVs must have the same
ordered id and raw_prompt plus stock, reserved, quantity, QA and expected.
Historical API results also require luna, haiku and each model's _usd and
_latency_ms columns. Omit both files and CSV flags for standalone replays.

```sh
umask 077
python "$REPO/scripts/structured_gpu.py" prepare
python "$REPO/scripts/structured_gpu.py" 8b
# Repeat for the other reviewed sizes in the same directory.
# Copy result/ to the grading machine and verify checksums before teardown.
uv run --project "$REPO" --with tiktoken python "$REPO/scripts/score_structured.py" \
  result --tenant demo --hourly 1.43 --gpu a100-sxm4-80gb --output replay.json
```

Use the actual tenant, device slug and hourly rate. Add --orders orders.csv
and --stress stress.csv when using historical inputs. Each run saves a LoRA
adapter, classifier readout, symbol map, train/dev prompt hashes, development
losses and blind predictions. Training excludes exact evaluation prompts and
selects checkpoints by development loss. Templates and encoded features can
recur across splits. Recreate the exclusion file before changing the test sets.
A single run is evidence about these records, not a confidence interval.

Set FARADAY_SERVING_REPLAY to the absolute path of replay.json before starting
the home operator. Open **Inference → Benchmarks → Serving economics**. This
installation is independent of FARADAY_INFERENCE_STUDY. Keep the underlying
artifacts private. Only aggregate measurements are exposed. The receipt
digest identifies the input manifest and does not authenticate its author.

### Interpret the readout

* The 32 requests/s window reproduces the original two-minute schedule.
  The pooled windows use independent 8 requests/s streams with staggered
  bursts. Rush aligns those bursts. All streams use the same checkpoint.
* The clock includes parsing, coalescing, inference, formatting, queueing,
  idle intervals and draining the queue. The benchmark runs within a worker.
  API transit is excluded. A queue over 12 seconds stops that window and
  yields an overload warning with no price estimate.
* Request prices use o200k_base on the original text and formatted reply.
  The model consumes four symbols per candidate. The details show model and
  padding counts separately. Billing by correct answers removes wrong
  requests from revenue, retaining their full serving cost.
* The example prices are editable assumptions. The target price is half
  the reference bill. At a 70% margin the budget for serving is 15% of that
  bill. The required throughput assumes an unchanged mix and accuracy.
  Local weight loading and graph warmup are spread across the selected
  session length. Provisioning, downloads, training, storage and unmodeled
  operating expenses must be budgeted separately. Raise the hourly overhead
  to account for additional costs. Inspect p95 and errors before using a
  price estimate. Historical API receipts are independent of these scenarios.

### Compare cost at the same quality and latency

**Inference → Benchmarks → Dedicated GPU** shows the lowest cost per correct answer
among completed models on the selected traffic that meet every limit.
The defaults are 70% margin at half the reference rates, at least 99%
accuracy on **each** task, no observed false positives and p95 at most
250 ms. Adjust the accuracy and latency limits in the pricing inputs.
The selection is descriptive. It never routes requests or changes deployment.

Both the economics endpoint and `compare_serving_replay` accept
`min_task_accuracy` (a fraction from 0 through 1) and `max_p95_ms`.
`lowest_qualifying_model` is null when no measured run qualifies.
Equal costs are ranked by lower p95, then model ID. Review each row’s
`limits_missed`, sample counts and domain breakdown. A small set with
no errors does not establish the production failure rate. Overloaded runs
with incomplete measurements remain separate.

* `busy_usd`, `idle_usd` and `startup_usd` split the same serving cost.
  Busy time is worker processing time, which includes host work.
  Waiting covers the rest of the replay. Startup amortizes the measured
  load and warmup over the selected serving period. All three use
  the sum of GPU and other hourly costs.
* `cost_limit_usd` is 30% of billable revenue. `max_all_in_hourly`
  is the highest hourly spend that fits that budget at the measured
  throughput with this startup allocation.
* `busy_cost_ratio` divides active cost alone by that budget. A value
  above one means removing all waiting and startup would still miss the
  margin target at the same processing speed. It is null without billable
  revenue. Treat this as a bound, since changing batch size or load can
  change both throughput and latency.



### Compare a refit with the original

Pass `--refit` to both preparation and training for 4B, 8B, 14B or 23B.
For example, run these commands in the same study directory.

```sh
python "$REPO/scripts/structured_gpu.py" prepare --refit
python "$REPO/scripts/structured_gpu.py" 8b --refit
```

The refit reserves an extra seven-task window at 512 requests/s, adds close
orders across all four QA grades and extra inventory lookups to training,
and uses 540 steps with lower learning rates. It captures 13 graph sizes
for smaller padding gaps. Pooled windows allow 35 ms to collect requests.
The historical CSV replays keep the original 20 ms delay. The additional
graphs need memory and time to capture. Check the measured warmup and
p95 under both steady and synchronized demand before choosing a recipe.

The refit lives in a separate result directory, for example result/8b-refit.
Rerun the scorer on result to compare both profiles. Only finished runs are
included. Keep the original templates and seeds fixed for comparisons.
Changes to sampling, optimization and serving are bundled in this experiment.
Measure them separately before assigning credit to any one change.

### Serve a finite task on demand

For the seven synthetic tasks above the learned head sees four input symbols
per candidate. After fitting, enumerate all 17,600 possible inputs and store
the three float32 scores for each. A CPU can look up these scores, select two
distinct pointers for inventory or a binary decision, and format the reply.
Each new adapter needs its own build. This approach requires a bounded input
space. It gives no estimate of generation cost for free text.

To generate both CPU artifacts on a configured study worker, use a new
result directory and add the export flag to training.

```sh
python "$REPO/scripts/structured_gpu.py" prepare --refit
python "$REPO/scripts/structured_gpu.py" 8b --refit --compile-head
```

The same flag works for 4b, 14b and 23b. It writes two self-contained Lambda
packages and a compilation manifest alongside the adapter and readout.
No AWS calls are made by this export. The function handler is
`runtime.handler.handle`. Its event is a list of 1 to 32 pairs of task and
synthetic prompt. Only send the benchmark schemas. The encoder assumes
validated synthetic data and does not enforce real business policy.

* `direct.zip` stores the original scores. Verify end-to-end agreement with
  GPU predictions, including inventory order and quantities. Different
  numeric backends can disagree on near ties.
* `ensemble.zip` stores a second candidate. It averages model scores over
  cyclic renamings of anonymous lookup identifiers and over common quantity
  offsets. Each numeric representation gets weight one plus its training
  frequency. Training counts never contain answers. Uniform shifts can hurt
  rare boundary cases, so grade both variants on a disjoint test set.
* Pass `--expanded-head` for an optional third candidate, `expanded.zip`.
  This includes the first two exports. It requires the training worker to
  have the matching `efficiency/expanded.py` module. For comparisons it
  moves both quantities apart by one quarter of their distance, rounded
  toward zero and clipped to the symbol range. The expansion preserves
  ordering and ties. Pool distinct offsets of both representations with
  the same training weights. Lookup uses the existing cyclic rotations.
  This assumes only relative order matters. It is invalid for tasks that
  depend on absolute values or gap size. Keep a new holdout for this
  candidate and report its own archive digest and measurements under
  `method="expanded"`. Studio and MCP distinguish it from the original
  average. Offline checks alone do not qualify as AWS measurements.
* All files contain learned information. Treat them as model artifacts.
  Never share weights or examples across workspaces. Use a dedicated,
  authenticated execution role and no public URL or customer records.

The optional `functions` list in a serving replay accepts `FunctionRun`
measurements for an installed checkpoint. Store only the validated aggregate
with the operator. Retain request IDs, prompt hashes, separate training and
development partitions, responses, per-call billed durations and checksums
privately for independent verification. A group identifier denotes a single
simultaneous replay of the same schedule across distinct checkpoints. Give
each separate replay a distinct group ID. Independent windows must never be
joined to reduce overhead.

Studio shows **On demand** alongside **Dedicated GPU** when this evidence is
present. The existing economics endpoint and `compare_serving_replay` MCP
tool return the same estimates. In the Lambda view, duration includes cold
starts and client latency includes queueing, transport and retries. The
reported usage estimate uses [AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/)
for us-east-1 Arm at 128 MiB before free tier and credits, with a conservative
transfer allowance of $0.09 per decimal GB. Throttles are counted at the
request price. The fixed hourly allowance is divided only among the
concurrent runs and charged for the entire group through the last drain.
The standalone estimate assigns the same allowance to one model. These
are scenarios, and the AWS bill is independent of that allowance.

Set `build_usd` to account for one offline compilation per checkpoint
over `session_s`. The default excludes this one-time build. Training and
base downloads stay separate. A 70% margin at half price allows serving cost
of 15% of comparable list price. Actual API receipts cover only their exact
input digest. Do not infer model quality for unmeasured tasks from price math.

### Try a measured package

Install the CPython package ZIPs from the verified replay in a private
operator directory. Name each file with the SHA-256 digest of the entire
ZIP followed by `.zip`. Set `FARADAY_COMPILED_PACKAGES` to that directory
and `FARADAY_SERVING_REPLAY` to the tenant's trusted report. This works
with no active cloud endpoint. Only packages pinned in that replay can be
selected. The operator verifies the file digest on every request and reads
only the numeric table, without importing code from the ZIP.

Open **Inference → Benchmarks → On demand**, pick a checkpoint and expand
**Try**. Change a synthetic example and choose **Run example**. This local
path does not write to a business system or run a new cloud benchmark.

On the home operator, call MCP tool `list_compiled_models`, then use a
returned archive digest with `predict_compiled_model`. The authenticated
HTTP equivalents are `GET /v1/operator/inference-study/heads` and
`POST /v1/operator/inference-study/predict`. The POST body has the
same fields as the MCP request.

```json
{
  "archive": "<sha256 from the installed list>",
  "example": {"task": "release", "stock": 120, "reserved": 33, "qa": "A", "order": 89}
}
```

The response identifies the archive, model, method and predicted decision or
inventory rows. The API accepts only the seven typed synthetic task formats.
It cannot deploy a model, accept arbitrary prompts or spend provider credit.
Keep packages and reports under the same operator access controls.

### Batch synthetic predictions

In **Inference → Benchmarks → On demand**, open an installed checkpoint,
expand **Try**, fill out the form and select **Add to batch**. Edit the
fields or switch tasks before adding another example. **Run batch** submits
the queued copies, preserving order and duplicates. Changing checkpoint
clears the queue. Use **Run example** for a single immediate decision.

The MCP tool `predict_compiled_batch` and the operator endpoint
`POST /v1/operator/inference-study/predict-batch` take the same body.
Supply the archive digest returned by `list_compiled_models`.

```json
{
  "archive": "<sha256 from the installed list>",
  "examples": [
    {"task": "release", "stock": 120, "reserved": 33, "qa": "A", "order": 89},
    {"task": "available", "available": 21, "required": 22}
  ]
}
```

One request covers 1 to 32 examples on one checkpoint. An invalid example
rejects the batch. The response includes the checkpoint identity,
`execution="operator_cpu"`, `provider_requests=0` and a `predictions` list.
The operator reads the bounded report on each request and reuses validation
only for identical bytes. It verifies the selected package hash once per
batch. Batch latency includes any time spent waiting to collect examples
at the caller. The operator adds no waiting window of its own.

To try a newly compiled version before paying for cloud qualification,
the operator can add a `candidates` list to the private replay file. Each
entry has a `model` already present in the GPU rows, a distinct `archive`
SHA-256 and a `method` of `direct`, `ensemble` or `expanded`. Install the
matching file under the same hash in the package directory. Studio lists
these separately as **Local candidates**. The API and MCP identify their
source as `local_candidate`. They never inherit another package's pricing,
latency, or accuracy. Remove a candidate from the report to revoke it.

### Size the operator with measured traffic

The optional **CPU capacity** view in Studio → Inference → Benchmarks uses
the same data as the read-only MCP tool `compare_serving_capacity` and
`GET /v1/operator/inference-study/capacity`. It is for structured classifiers.
Each model name identifies the source of the compiled scores. A request
executes the classifier on the CPU. It does not decode a language model.

Use a local Linux Arm64 run of the authenticated operator. Keep the full
scheduled window, queue time, drain, failure count, cgroup counters and
per-model scores. For a given workload and arrival rate, supply the same
schedule digest, checkpoint identifiers and request counts for every variant.
The `Report` schema in `efficiency/capacity.py` accepts aggregates only.
Keep the raw synthetic run separately and use its SHA-256 as the receipt.
Use the existing replay's receipts digest and tenant. Each model and archive
must match a candidate or function in that replay.

Set `FARADAY_CAPACITY_REPORT` to the reviewed JSON path on the operator and
`FARADAY_CAPACITY_SHA256` to its SHA-256. Restart the operator to change the
pin. Each request rechecks the file, tenant and checkpoint references.
Without a report the API returns `{"available":false}`. A checksum does not
prove who prepared the measurements. Only install reports you have audited.

Set `duty` to the fraction of each paid hour that repeats the measured
pattern, including the quiet periods in the original schedule. The rest
of the hour earns no revenue. The default keeps the entire $0.25/hour
reserve in addition to the modeled expenses. `reserve_hour=0` is useful for
inspecting the cost breakdown. Vary `reference_input`, `reference_output`
and `p95_ms` to check a different price or latency requirement. Example:

```json
{"duty":0.5,"reserve_hour":0.25,"reference_input":0.10,"reference_output":0.50,"p95_ms":50}
```

The projection charges two always-on replicas at [US East (N. Virginia)
Linux Arm rates](https://aws.amazon.com/fargate/pricing/) with 2 GB/vCPU.
Only one replica's measured throughput earns revenue. It includes one
[application load balancer](https://aws.amazon.com/elasticloadbalancing/pricing/)
with ten or fewer rules, ten calls per TLS connection and up to 24 open
connections, four [public IPv4 addresses](https://aws.amazon.com/vpc/pricing/),
$0.09/GB of response traffic, 20% padding on the recorded HTTP byte estimates,
and $0.01/hour for monitoring and storage. Adjust the reserve for real
logging, NAT, observability, support and other costs. The projection excludes
training, builds and cold starts. Local readiness measures startup with
a local image. Network latency on AWS and cloud throughput need separate tests.

Count only correct responses at half the reference price, using o200k_base
on compact JSON inputs and unwrapped outputs. This is a shared pricing
unit, independent of provider-specific tokenization and API invoices. The
default goal also requires every response correct and p95 at most 50 ms
for each model and the entire run. Inspect p99 separately. Different
request lengths can change the margin substantially at the same throughput.
