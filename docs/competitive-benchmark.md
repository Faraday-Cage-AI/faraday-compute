# Prove lower cost and faster results

Product acceptance plan, 7 December 2026, per Datta's request to beat Fireworks, Baseten and
Bedrock on speed and cost and compare against Together AI. The
[11 December synthetic pilot](pilot-benchmark-2026-12-11.md) measured a 4B base model,
its LoRA candidate and Bedrock reference models. The LoRA candidate regressed. This
does not establish a competitive hosting result: equivalent host configurations,
representative whole workflows and invoice reconciliation remain unfinished.

## Check whether a discounted price covers serving costs

`examples/batch_margin.py` is an offline check for paired inference windows.
It makes no network calls. Run it with two JSON files, candidate first.

```sh
python examples/batch_margin.py faraday.json reference.json \
  --discount 0.20 --margin 0.50 --max-p95-ms 1000 --extra-per-1k 0.003
```

Both files need these fields.

| Field | Meaning |
| --- | --- |
| `case_hashes` | Ordered SHA-256 hex digests of each canonical input, expected answer and grading rule together. Use the same serialization for both runs. |
| `outcomes` | One grade per offer in the same order. True means correct, false means wrong and null means missed. |
| `cost_usd` | Total window cost including paid setup, idle time, failed attempts, retries and minimum billing increments. Include other direct costs here or separately below. |
| `p95_ms` | End-to-end p95 in milliseconds including queue time. |
| `measured` | True only for verified real runs with observed costs. Set false for projections and unconfirmed bills. |
| `held_out` | True only for cases reserved before development and excluded from calibration and tuning. |

The example assumes a 20% customer discount and a 50% gross margin target.
The optional extra cost is in dollars per 1,000 **offered** records on the candidate.
Include hosting, storage, networking, review costs and any setup or training share
once. The check prices 1,000 **correct** results. It compares that price to the
reference cost for 1,000 correct results. A positive margin on GPU time alone
does not establish a service margin. The caller must document costs and verify
the declarations, data separation, load and scoring method independently.

The process returns zero only for at least 100 distinct matched cases, no
omissions, measured held-out windows, at least 95% accuracy, more correct answers
than the reference, cost at most one fifth of the reference, and both the margin
and latency targets. This describes one window. Repeat on multiple workloads
and report uncertainty before making a general claim.

For a local synchronous predictor, import `replay` from the example. Set
`rate` in requests per second, `width` as the maximum batch, `wait_ms` for
batch formation and `queue_ms` as the latest start allowed after arrival.
It accounts for arrivals while the device is busy and returns outputs in order
with nulls for missed requests. Synchronize the accelerator before returning.
This measures local service time. Time the hosted endpoint separately for
customer latency. Repeated load cases cannot count as independent quality data.

Run the same inputs twice to check whether the queue can handle bursts.
With 7,200 records, both passes cover at least 60 seconds. The second pass
sends 120 offers in the first quarter of each second. The remaining 750 ms
still count toward cost. Final batches get the full wait if they cannot fill.

```python
for peak in (120, 480):
    run = replay(records, predict, rate=120, peak_rate=peak, width=24, wait_ms=42, queue_ms=75)
    print(peak, run["missed"], run["p95_ms"], run["seconds"])
```

Use whole seconds and an integer mean rate for this schedule. Compare
misses and p95 together since latency includes only completed calls. A
longer queue deadline changes the service offered. Record it for each run.

## Plan GPU starts for scheduled batch work

Use this when the times and order of a queue of files are known ahead of
time. Keep the model, device type and batch sizes fixed. Use one authorized
workload per plan. Reserve enough time for provisioning and warm-up in
`setup_ms` and use conservative file durations. All times are integer
milliseconds relative to the start of the planning horizon. The earliest
possible start for the device is zero.

```python
from faraday_compute.serving_windows import BatchWindow, plan_serving_windows

# One file per minute with a ten-minute deadline. Illustrative inputs.
jobs = [BatchWindow(i * 60_000, 40_000, i * 60_000 + 600_000) for i in range(60)]
plan = plan_serving_windows(jobs, setup_ms=120_000, minimum_ms=60_000)
if plan is None:
    print("The queue cannot meet every deadline on one device.")
else:
    print(plan.active_ms, plan.setup_ms, plan.idle_ms, plan.minimum_topup_ms)
    print("Estimated lease cost in USD", plan.billed_ms * 0.50 / 3_600_000)
    for lease in plan.leases:
        print(lease.start_ms, lease.stop_ms, plan.starts_ms[lease.first : lease.end])
```

The planner may delay ready files to remove paid gaps. It chooses when to
start the GPU, keep it warm or release it. Each lease covers an engine start,
work and any gaps between its batches. A billing minimum can add a charge
even when the GPU is released early. At a fixed rate it minimizes billed time
and breaks ties by starting fewer engines. Jobs never move between models,
skip a deadline or use another job's data. An infeasible queue returns
`None`. Planning takes quadratic time for up to 1,024 batches.

This offline estimate assumes capacity is available on time and billing is
proportional to time above the per-lease minimum. Allow for timing variation
before using a plan. Verify actual provider rounding, shutdown delay, storage,
network, accuracy and tail latency separately. The planner does not start
instances, change live idle limits or predict arrivals for interactive traffic.


## Count repeated layouts in a structured file

When the model selects fields and a rule performs arithmetic, several rows can
have identical model inputs. Pass one bounded upload from a single tenant,
workflow, normalization version and immutable adapter to
`examples.plan_batch.resolve_slots`. Its callback receives a tuple of distinct
model inputs in first-seen order. It must return one `SlotPlan` for each.
Nothing is retained between uploads. Numbers and record IDs stay outside the
callback. Compute each result using that row's own selected quantities.

For example, these records have the same column order. The example supplies a
reviewed plan so it works without weights. In a benchmark, replace the callback
with the batched model that selects the operation and column positions.

```python
from examples.plan_batch import SlotPlan, resolve_slots


def reviewed(inputs):
    known = {"ordered|shipped": SlotPlan(0, (0, 1))}
    return [known[text] for text in inputs]


records = [("ordered|shipped", (8, 3)), ("ordered|shipped", (10, 9))]
resolved = resolve_slots(records, reviewed, width=32, arities={0: 2})
assert [ordered - shipped for _, (ordered, shipped) in resolved] == [5, 1]
```

Supply the complete input the model consumes, in order. Include units and
any other information that affects field selection. If a quantity can change
the chosen operation or fields, this optimization is unsuitable. Use direct
column lookup when a reviewed mapping already covers the workflow.

Benchmark against the same model processing every row. Report distinct
layouts, GPU wall time including grouping and reassembly, and exact output
differences on held-out records. Changing batch shape can affect model
predictions. A wrong selection can affect every row that shares it. Count
each row in the error rate. Test varied layouts separately from repeated
layouts. Under live arrivals, restrict grouping to each available microbatch
and charge for waiting and missed requests.

## Test a full Qwen3 checkpoint on one GPU

The fixed batch probe compares two greedy decoders on the same synthetic token
IDs. It measures raw generation capacity. Run it from the repository root on a
BF16 CUDA device with the training dependencies installed. It takes a local,
unmerged base snapshot in Transformers safetensors format and its reviewed
Faraday SHA-256 digest. The command does not provision an instance.

```sh
HF_HUB_OFFLINE=1 python -m examples.benchmark_fixed_batch "$MODEL_DIRECTORY" \
  --digest "$MODEL_SHA256" --hourly "$HOST_USD_PER_HOUR" \
  --control 8 --width 16 --requests 192 --prompt 1024 --output 256
```

Use equal widths first to isolate memory reuse and graph capture. Then
increase `--width` to measure their combined effect with larger batches.
Choose request counts divisible by both widths. Each path sees the same
rows in order. Each run always produces the specified number of output tokens,
including any tokens after EOS. The fixed decoder prefills in groups of four
by default. It writes keys and values into a bounded buffer and replays the
single-token step on the original CUDA stream. There is no reuse of answers.
Keep the model immutable and the probe local to one isolated benchmark.

Allow memory for weights, workspaces and both KV buffers. The BF16 KV bytes
are `4 × layers × KV heads × head dimension × width × (prompt + output)`.
Reduce width after a memory error and record unavailable sizes.

The JSON includes setup, batch latencies, time to first token, throughput,
per-million token costs and token agreement. Costs use the timed warm window,
including prefill, and exclude setup, warm-up, networking and extra idle time.
P95 is the nearest rank over batches. With fewer than 20 batches it is the
slowest batch. Small samples do not establish service latency.

The command exits with status 1 on any token difference. A changed batch
shape or attention kernel can change greedy choices. Run a separate held-out
task evaluation before changing a serving configuration, even on exact replay.
This example leaves hosted decoding and inference API defaults unchanged.

On a CUDA worker with training dependencies, run
`python -m pytest -q tests/test_fixed_batch_cuda.py` to check capture and replay
against an uncached tiny model. CPU-only machines skip this GPU test.

## Compare five candidates on one useful workflow

Start with one approved ERP exception or code-review task. These are proposed examples, not
confirmed customer requirements. Compare a Faraday candidate against the best eligible setup
on Together, Fireworks, Baseten and Bedrock. Use two separate comparisons:

- Same exact model and settings across eligible hosts, to isolate serving performance. Mark an
  unsupported model unavailable; do not substitute a different model and call it an engine win.
- Best affordable model and configuration per product, to compare the actual customer outcome.
  Give each candidate the same development data, tuning budget and time allowance. Include
  provider-native tuning, caching or batching when compatible with the task's response deadline.

Record model and adapter revisions, region, privacy restrictions, context, tools, token limits,
quantization, cache state, concurrency, availability expectations, price tier and discounts.
Keep interactive and asynchronous workloads separate. A public shared endpoint and an isolated
private deployment are different comparisons. Vendor enterprise pricing requires a quote;
public list prices cannot establish an enterprise price advantage.

## Decide what counts as a win before testing

| Measure | Required evidence |
| --- | --- |
| Quality | Independent, untouched test cases; overall and critical-slice results; failures and uncertainty; a pre-agreed non-inferiority margin. |
| Cost | Total cost per accepted task at low, expected and peak volume, with dated prices and reconciled usage. Include Faraday fees, training, data preparation, review, retries, fallback, scoring, idle/reserved capacity, storage and egress. |
| Response time | End-to-end p50/p95 under the same arrival rate and concurrency, including retrieval, tools, retries and fallback. Also record first-token latency when streaming matters. |
| Setup | Wall-clock and operator time from approved examples to the first valid comparison, then separately to a serving model and to qualified private compute. |
| Governance | Allowed-use and residency requirements hold across prompts, datasets, rewards, logs, checkpoints and outputs. Prohibited data movement cannot be traded for speed. |
| Ownership | Export the model, dataset manifest, tests and configuration; another operator must run the same evaluation outside Faraday, subject to the base-model license. |

Freeze numerical quality, cost and latency thresholds before the final test; do not pick them
after seeing a winner. Run repeated, interleaved trials and report timeout/error rates, cold and
warm behavior, sample size and variation. Bootstrap by independent entity/workflow when cases
are correlated. If the confidence interval crosses the agreed margin, label the result
inconclusive. A lower token price alone is not lower cost per accepted task.

Call Faraday both faster and cheaper only when it clears quality and governance gates and wins
both total cost and end-to-end latency against the named baseline in the stated workload. Report
tradeoffs and losses. If it only wins against one provider or at one volume, say exactly that.
Keep the best existing provider when specialization does not pay back.

## What can run now

The existing CLI supports two to five OpenAI-compatible HTTP targets in a comparison. Save a
`DecisionPolicy` with the same target identities, exact model revisions, reviewed prices and
thresholds before invoking `faraday learn compare --decision-policy POLICY_ID`. Use the commands
in [model-decisions.md](model-decisions.md), then assess the saved report. The CLI holds provider
credentials in environment variables on the operator host; Studio does not receive them.

[Provider setup](provider-comparisons.md) generates documented presets for these four providers
and custom private endpoints. No-network previews bind data, destinations and request limits to
an approved digest. Local adapter tests cover request formats and reported usage; live vendor
qualification is still required. Request ceilings are not currency billing caps.

The workbench reports per-request p50/p95, pass rate, a descriptive Wilson interval and estimated
cost per success. It blocks a recommendation when required evidence is missing, including a
policy not bound before the test. These are selection gates, not statistical proof of relative
superiority. The baseline/with-lessons arms measure prompt guidance, not weight changes; add a
separate target for a tuned artifact.

[Workflow cost plans](workflow-costs.md) add setup, monthly and per-task expenses to a
saved workflow comparison at low, expected and peak volume. They use the measured
pass rate and reviewed request charges, distinguish unknown amounts from zero, and
retain versioned assumptions. These operator-entered plans do not reconcile invoices,
verify provider prices, model capacity scaling or prove a competitive advantage.

[Paired workflow comparisons](paired-workflow-comparisons.md) now show exploratory
baseline differences in pass rate, recorded rollout p95 and estimated full cost per
passing task, with paired business-group bootstrap intervals when supported by the
sample. These are retrospective estimates, not frozen relative decision gates or
evidence of a live provider advantage. Small samples and missing costs stay explicit.

The [structured extraction benchmark](structured-extraction.md) compares saved predictions on
250 public conversations. It measures the effect of schema filtering on whole-record accuracy
and inference cost per correct record.

## Priority engineering work remaining

[Endpoint load tests](load-tests.md) now support bounded concurrency, seeded batch order,
separate warmup, repeated rounds and durable partial results. Tests use deterministic local
endpoints. Their timings do not establish real provider throughput or competitive advantages.

1. Qualify the provider adapters against approved live models and reconcile observed usage.
   Add a currency budget with conservative price estimates and provider-side spend enforcement
   where available. Include any proxy overhead and confirm data egress authorization before a
   customer-data run. Presets and bounded request previews are implemented; paid qualification
   and currency enforcement remain open.
2. Extend the endpoint harness to whole workflows, controlled arrival rates, independently
   verified cache/cold-start states and retrieval/tool/retry timing. Qualify representative
   workloads and record variation across independent runs. Endpoint batches alone cannot
   establish production workflow throughput or p95.
3. Reconcile invoices and workload volumes, model caching and batch discounts explicitly.
   Freeze relative quality/cost/latency decision margins before a representative final test.
   Exploratory paired intervals are available; a qualified relative decision remains open.
4. Optimize only the measured bottleneck. First test a smaller model, reduced context, fewer
   calls, batching or quantization; then consider distillation or more complex RL. Preserve the
   held-out set and compare again. Reuse established training and serving runtimes.

The first three items are P0 evidence work. Customer access/retention controls and spend
enforcement remain required before customer data or unattended paid operation. Provider keys,
customer datasets and paid benchmarking runs are not configured by this document.

Primary price references, checked 7 December 2026: [Together](https://www.together.ai/pricing),
[Fireworks](https://fireworks.ai/pricing), [Baseten](https://www.baseten.co/pricing/),
[Bedrock](https://aws.amazon.com/bedrock/pricing/). Capture the actual configuration's prices at
run time; this repository does not maintain a verified live price catalog.

## Running a single file with a loaded model

For a private offline worker with a preloaded vLLM engine, pass conversations
from one authorized file to `generate_packed`. The helper formats the chat with
the model tokenizer, sorts by token prefix, shares cached prefill within the
call and restores the original order. Repeated rows still get separate
generations. Each call uses a fresh cache salt. Use a runtime that honors
per-request cache salts, and keep normal workload isolation in place.

```python
from faraday_compute.packed_inference import generate_packed

# engine is a synchronous vLLM LLM with prefix caching enabled.
result = generate_packed(engine, conversations, context_limit=640, width=128, max_tokens=32)
for row in result.rows:
    if row.finish != "stop":
        raise ValueError("Review the incomplete file")
    print(row.input_tokens, row.output_tokens, row.cached_tokens)
```

For a file with mixed prompt sizes, try `batch_order="length"` in the same
call. This groups short prompts together using the model's input token
counts. Equal lengths retain arrival order. Both settings return one result
per input in the original order and use the same cache isolation. Prefix
ordering remains the default for repeated instructions. Compare the time
to finish the full file and the number of correct answers on the same
inputs. Changing batch composition can affect model outputs. The grouping
only applies within one submitted file and never waits for more requests.

Test the context limit and width against the exact model and workload. Use
a model whose chat template accepts the thinking flag. Inputs are bounded
to 1–1,024 text conversations. Supply the engine and its optional vLLM
dependency separately. The synchronous helper performs no admission control
or billing. Keep managed HTTP limits and per-tenant policy in the serving
layer. A process with capacity for 128 short rows can have much less headroom
on long conversations.

### Read a scalar from a completed reply

Use `ScalarFormat` when the application needs an integer, an ISO calendar date,
or one of a known set of labels. Declare the type and all allowed labels before
generation. The parser runs locally and makes no model calls.

```python
from faraday_compute.scalar_completion import ScalarFormat

format_for_route = ScalarFormat("choice", ("north", "south", "east", "west"))
prediction = format_for_route.parse("**Answer: South**", finish="stop")
assert prediction == "south"

quantity = ScalarFormat("integer")
assert quantity.parse("Final answer: 83", finish="stop") == "83"
assert quantity.parse("83", finish="length") is None
```

Pass `row.text` and `finish=row.finish` for a packed prediction. The result is a
string or `None`. The parser accepts whole values, an explicit answer line or
a separate final paragraph. It recognizes a limited set of Markdown wrappers
and returns choices with their declared spelling. Reject invalid dates,
unfinished answers and multiple answer markers. The parser cannot check
whether the model calculated the right value. Treat the result as untrusted.

Keep the original reply and parsed value separate during evaluation. Compare
each against the same frozen reference, count missing values as misses and
include processing time and all generated tokens in the cost. Track correct
answers lost as well as gained. Keep whole-object and free-text grades on
their original scoring rules.

### Check a flat JSON reply

Use `parse_record` for a caller-declared object. Declare fields before
generation. Apply the same declaration to all models. The optional reader
accepts a complete JSON object or a single final Markdown block with a JSON
or empty language tag. A lead-in before the block can contain prose.

```python
from faraday_compute.record_completion import parse_record
from faraday_compute.scalar_completion import ScalarFormat

fields = {
    "job": "text",
    "parts": ScalarFormat("integer"),
    "status": ScalarFormat("choice", ("ready", "pending")),
    "due": ScalarFormat("date"),
}
reply = '{"job":"W-12","parts":"3","status":"Ready","due":"2028-03-06"}'
result = parse_record(reply, finish="stop", fields=fields)
assert result == {"job": "W-12", "parts": 3, "status": "ready", "due": "2028-03-06"}
```

Pass `row.text` and `finish=row.finish` for packed inference. The reader
preserves nonblank text, checks ISO dates, returns the declared spelling
for choices and accepts JSON integers or canonical decimal strings of up to
18 digits. Each value must match in full. Invalid declarations raise
`ValueError`. Truncated replies, extra or duplicate keys, nested objects,
booleans, floating point numbers and unsupported values return `None`.

The reader only checks structure. Treat every value as untrusted. Report
the whole-reply score and the parsed score separately, using each original
reply once. Count unreadable answers as errors. A change in parsed scores
can result from formatting alone.

### Reuse the engine across short files

When many rows share a short instruction or example, the cache block size
can affect how much of that prefix the engine reuses. To try the measured
single-GPU configuration, run one dedicated offline worker per authorized
workload. Mount a trusted, pinned model directory and use an isolated
runtime with network access disabled. This example needs a compatible vLLM
installation and enough device memory for the model and its cache.

```python
from pathlib import Path
from faraday_compute.short_file_worker import ShortFileWorker

worker = ShortFileWorker(Path("/models/approved-snapshot"))
print("Engine startup (seconds)", worker.startup_seconds)
for conversations in authorized_files:
    run = worker.run(conversations)
    print("File (seconds)", run.elapsed_seconds)
    print("Prompt tokens reused", run.cached_tokens, "of", run.input_tokens)
    if any(row.finish != "stop" for row in run.result.rows):
        raise ValueError("Review incomplete output")
    # Validate each answer against the task before accepting it.
```

The worker uses 16-token blocks, eager execution, a 640-token context,
32 output tokens, and a fresh cache namespace for every file. It serializes
calls and never retries. Missing cache counts stay unknown. Stop the
process and release the GPU when your workload ends. The caller manages
idle time, spend limits, authorization and input retention.

For a control, launch a separate process using `small_blocks=False` on
the same device. This leaves block size to the runtime. Compare identical
files and check answer agreement, task accuracy, cached tokens and elapsed
time for both configurations. Include a file without shared instructions.
Smaller blocks may add overhead when there is little reuse. Startup here
includes the vLLM import and construction. File time excludes queueing.
Measure provisioning, staging, idle time and the provider bill separately.

## Find quantities in recurring text records

When a source writes short notes with familiar labels, a reviewer can
mark the numbers needed by a local calculation. Each position counts
from one and includes numbers you intend to ignore. In this example
the first number is a reference. The second and third give the order
quantity and the number already shipped.

```python
from faraday_compute.quantity_mentions import QuantityMentionIndex, ReviewedMentions

index = QuantityMentionIndex(
    [
        ReviewedMentions("Reference 113. Ordered 24. Sent 16.", (2, 3)),
        ReviewedMentions("Sent 3. Ordered 8. Reference 114.", (2, 1)),
    ]
)
rows = ["Reference 115. Ordered 19. Sent 7.", "Sent 6. Ordered 17. Reference 116."]
suggestions = index.suggest_many(rows)
assert all(row is not None for row in suggestions)
assert [row.values for row in suggestions] == [(19, 7), (17, 6)]
assert [row.positions for row in suggestions] == [(2, 3), (2, 1)]
```

The index compares nearby words, word pairs and fragments with reviewed
examples. A number, single period, line break, semicolon, vertical bar or
tilde stops the search in that direction. It assigns distinct positions
jointly and penalizes numbers
that resemble ignored ones. A batch reuses scores and positions only
within the call. Each answer copies values from its own record. Use
`index.suggest(text)` for a single record.

- Keep one private index per authorized source, workflow and version.
  It retains words from the reviews in memory. It makes no network
  calls, updates no weights and never approves a suggestion.
- Provide 1 to 512 reviews with two or three roles in the same order.
  A file can contain 1 to 1,024 short English records, each up to 2,048
  ASCII characters. Each record must have 2 to 12 unsigned whole numbers
  of at most one billion. Remove identifiers and normalize units first.
  Signed values, dates, fractions and decimals are outside this contract.
  Validate the source format before submission.
- A tie or a role without matching evidence returns `None`. A malformed
  record can raise `ValueError` for the entire file. The score gap
  compares alternatives and cannot certify correctness. A new meaning
  for familiar words can silently select the wrong value. Inspect the
  proposed positions, test on unseen wording, and count missing results
  as errors. Only use approved inputs for business calculations.

## Use completed work to suggest a result

Start with the fields on a recurring form and the quantity and decision
saved when each job closed. This example uses a shipment rule. Swapping
box size and box count has no effect on the answer. Faraday can suggest
a remaining quantity even when the history cannot tell which field is
the box count.

```python
from faraday_compute.quantity_consensus import suggest_outcomes
from faraday_compute.quantity_outcomes import RecordedOutcome
from faraday_compute.quantity_references import QuantityRow


def record(a, b, c):
    return QuantityRow((("A", a), ("B", b), ("C", c)))


def shipment(values):
    ordered, boxes, size = values
    remaining = ordered - boxes * size
    return remaining, remaining > 0


history = [
    RecordedOutcome(record(20, 2, 10), 0, False),
    RecordedOutcome(record(29, 3, 7), 8, True),
]
batch = suggest_outcomes(history, [record(18, 2, 6)], arity=3, calculate=shipment)
assert batch.consistent == 2
assert batch.results == ((6, True),)
```

The caller parses the rows, supplies a trusted local rule and separates
each authorized source, unit system and rule version. Every row must
have the same column names. Their order can change. Use 2 to 1,024
independent past outcomes and 1 to 1,024 new rows per call. History and
the new batch each have a 100,000 comparison limit. The rule must return
an integer and a boolean for every possible selection of two or three
distinct columns.

At least one selection must reproduce every past result. By default,
the check also considers every selection that would work after omitting
any one historical row. A new row gets a suggestion only if all these
selections agree on both outputs. A contradiction in history withholds
the entire batch. A missing suggestion is `None`. Count it as a miss
in evaluation. Keep test outcomes out of history.

Agreement cannot establish that the rule is still correct or that a
column still has the same meaning. Review suggestions before use and
test on fresh records. The call makes no model requests, persists
nothing and never approves a mapping.

## Reuse a batch of extracted values

For a single uniform file, `suggest_from_samples` in
`faraday_compute.quantity_samples` proposes a column assignment using
the ordered values extracted from a sample. Pass the full list of
`QuantityRow` objects, a dictionary of zero-based row indices to
extracted tuples and `arity=2` or `arity=3`. Include failed attempts
with `None`. Each role needs a strict majority. Equal numbers can
support multiple fields. When the sample is ambiguous, an optional
`valid` function checks a known invariant on every row of the file.
For example, `valid=lambda v: v[0] >= v[1]` can check that completed
repairs never exceed the total count. Use this only if the source
guarantees it. A tie or an invalid winner withholds the proposal.
Review the column names before applying them. A sample can be
systematically wrong even when its votes are unanimous.

### Check a known rule before sending any rows

Use a separate reviewed example and a rule the source guarantees. In
this example, a factory cannot clear more rejects than it recorded.
The reviewed example alone leaves two possible columns for cleared units.

```python
from faraday_compute.column_probes import candidate_columns
from faraday_compute.quantity_references import QuantityRow


def form(a, b, c):
    return QuantityRow((("rejects", a), ("cleared", b), ("other", c)))


rows = [form(8, 3, 12), form(10, 4, 17)]
choices = candidate_columns(
    rows,
    example=form(12, 5, 5),
    expected=(12, 5),
    valid=lambda amounts: amounts[0] >= amounts[1],
)
assert choices == (("rejects", "cleared"),)
```

The function returns possible orders for two or three distinct columns.
With one choice, present it for approval without calling a model. With
several choices, use probes and accept a proposal for review only if it
appears in the list. An empty result requires review. A rule that would
eliminate a mapping on just one distinct conflicting tuple stops the
entire file, since a single typo could decide the result.

Keep one authorized source, layout, unit system and rule version per call.
Use up to 1,024 rows and 100,000 comparisons, including combinations
that repeat a column. The optional function must be a trusted pure
boolean check. Omit it for rules with valid exceptions such as permitted
overshipments. Two corrupt rows or a change in meaning can still rule
out the correct column. Never auto-approve a suggestion.

### Pick rows that distinguish the columns

If one source always uses the same columns for a task, pick examples where
their values differ before running inference. A row with the same number
in every column gives no evidence about which column a model read.

```python
from faraday_compute.column_probes import plan_column_probes
from faraday_compute.quantity_references import QuantityRow

rows = [
    QuantityRow((("ordered", a), ("packed", b), ("held", c)))
    for a, b, c in [(5, 5, 5), (8, 3, 1), (12, 6, 4), (9, 2, 3)]
]
plan = plan_column_probes(rows, max_errors=1)
if plan is not None:
    assert plan.indices == (1, 2, 3)
    # Submit only those rows. Use the original indices, including failed attempts.
    replies = {1: (8, 3), 2: None, 3: (9, 2)}
    suggestion = plan.propose(replies, arity=2)
    assert suggestion == ("ordered", "packed")
```

With an error budget of one, any two columns must differ on at least
three selected rows. Two different columns cannot both agree with the same
answers except for one row each. The check counts errors across the entire
answer. Missing replies, invalid output and wrong values consume that budget.
If selection or resolution returns `None`, leave the layout for review.
There is no automatic retry or request to a different model.

Given a separate reviewed example, call
`plan.check_order(suggestion, example=example, expected=(8, 3))`
on a nonempty suggestion. Supply extracted amounts in the correct role
order. The method retains an order that matches. When it disagrees, it
can suggest a unique permutation of the same names. Equal amounts cannot
distinguish tied columns. Inspect any correction and keep the example
outside the evaluation set.

Use this only within a single authorized layout where each requested value
is copied from a distinct, stable source column. Skip value-dependent rules,
variable units and free text. A model that consistently picks the wrong
column can pass this check. Review the proposed names before applying them.
One error can affect an entire file.

Compare alternatives on the same inputs. Count the time for selection,
inference, review and application to all rows. Charge for every attempt.
Include an API baseline with the same reduction in calls. Report full-file
accuracy separately from accuracy on the selected rows.


## Selecting columns on a managed model

When the answer depends only on which columns to read, request their positions
and copy the values locally. Headers and target names still go to the model.
Only use reviewed labels, a reviewed example and a single authorized file.
If a mapping is already known, apply it in code without a model request.

```python
from faraday_compute.quantity_batch import ReviewedSelection, select_quantities
from faraday_compute.quantity_references import QuantityRow

rows = [
    QuantityRow((("shipped", 700), ("ordered", 950))),
    QuantityRow((("shipped", 122), ("ordered", 199))),
]
plan = ReviewedSelection(("ordered", "shipped"), rows[0], (2, 1))
# client is an authenticated HTTP client with the Faraday base URL.
# model_id is the pinned managed endpoint ID from the workspace.
selected = select_quantities(client, model_id, plan, rows, width=2)
# Expected after verifying the mapping: (950, 700), (199, 122).
```

The helper sends one request per distinct ordered label list. Set
`canonical_order=True` only for validated exports where order has no meaning.
All rows sharing a mapping share its request ID and any semantic error.
Check the field mapping before using the results. Syntactically valid model
answers can select the wrong fields. Skip this approach for free text,
value-dependent selection, units that vary by row or positional semantics.

Use the default width of one unless the endpoint allows explicit batches
of 2–32. For multiple groups, the final singleton uses the chat route.
Each request allows 32 generated tokens. Incomplete or malformed selections
fail the call, including out-of-range and duplicate positions. Earlier
requests may already have been billed. There is no automatic retry or
provider fallback.

Measure time for a complete file, exact answers, p50/p95 at the same batch
size, load time, paid idle time and total worker charges separately. Match
the provider's prompt and any local transformations in comparative tests.
A small number of repeated schemas can make one wrong answer affect many
rows. Measure accuracy on new schemas before broadening the rollout.

## Review a layout once and reuse it locally

For repeated exports with stable meanings, ask the managed model to propose
column names. Compare each suggestion with the source specification before
using it. The following example uses the client, model, plan and rows above.

```python
from faraday_compute.quantity_layouts import ReviewedLayout, propose_columns

(proposal,) = propose_columns(client, model_id, plan, rows)
print(proposal.request_id, list(zip(proposal.targets, proposal.suggested)))

# The operator confirms the source names for the targets in order.
binding = ReviewedLayout(plan.targets, proposal.headers, ("ordered", "shipped"))
assert binding.apply(rows) == [(950, 700), (199, 122)]

# A later file from the same approved source needs no model call.
later = [QuantityRow((("shipped", 0), ("ordered", 87)))]
assert binding.apply(later) == [(87, 0)]
```

If you already know the source names, construct the binding with the reviewed
header tuple directly. Suggestions contain names and a request ID. The local
binding stores names and the order policy. Neither stores the amounts.
The caller owns approval, storage and isolation by tenant, source, task and
schema version. Never auto-approve a model's suggested columns.

Each binding handles a single layout. A changed spelling, added or missing
column, or new order fails the entire local call. Only pass
`canonical_order=True` to both steps if a reviewer has confirmed that order
is irrelevant. Recheck the binding if units or business meaning change
under the same headers. Header equality alone cannot detect those changes.
No background service, GPU, automatic provider call or retry is required
to apply a binding.

## Check repeated headers before approval

A file can contain several layouts. For example, one layout might list
`ordered`, `shipped` and `damaged`. A second might replace `damaged` with
`returned`. If the model treats `shipped` as a quantity to send in one
layout and a quantity already sent in another, review the discrepancy.

Use this optional check only when a header has one fixed meaning across
the file, order has no meaning, and every layout contains exactly one
column for each target. Keep each call within one tenant, source version
and workflow. Never mix suppliers that might use the same term differently.

```python
from faraday_compute.quantity_consistency import check_column_consistency

proposals = propose_columns(client, model_id, plan, rows, canonical_order=True)
check = check_column_consistency(proposals)
for change in check.changes:
    print(change.original.request_id, change.original.suggested, change.alternative)
```

The checker uses only the model proposals, without another inference call.
It accepts 1–64 distinct layouts and two or three ordered targets. Each
layout gets one vote per target regardless of row count. The checker tries
to assign names consistently across layouts, maximizing agreement with
those votes. It preserves the original suggestions and request IDs.

| Status | Meaning |
| --- | --- |
| `suggestions` | A unique best assignment differs from the model's choices. Compare both with the source specification. |
| `consistent` | The choices agree across layouts. They can still be wrong. |
| `ambiguous` | Multiple assignments tied. Review the original choices. |
| `infeasible` | The layouts cannot satisfy the assumptions. Check the source definitions. |
| `limit` | The search exceeded its work limit. No partial suggestions are returned. |

Only an explicit review can establish a binding. Keep raw model accuracy
separate from the accuracy of checked suggestions and approved results.

### Check a suggestion against completed work

If a workflow records its final quantity and decision, use those results to
check a column suggestion before review. This example uses the recorded
backlog and whether any orders are still open.

```python
from faraday_compute.quantity_outcomes import RecordedOutcome, check_outcomes
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import SuggestedLayout

proposal = SuggestedLayout(("done", "ordered", "quoted"), ("quoted", "done"))
history = [
    RecordedOutcome(QuantityRow((("ordered", 9), ("quoted", 9), ("done", 5))), 4, True),
    RecordedOutcome(QuantityRow((("done", 7), ("ordered", 7), ("quoted", 10))), 0, False),
]


def backlog(values):
    remaining = values[0] - values[1]
    return remaining, remaining > 0


check = check_outcomes(proposal, history, calculate=backlog)
assert check.suggestion.suggested == ("ordered", "done")
```

Use an isolated layout, one authorized source, one workflow and one rule
version. The order of the arguments must match the order of the targets.
Supply a trusted, local, side-effect-free function that handles every
candidate tuple. Keep records used for this check out of the evaluation.

The check tries distinct columns for two or three targets, allowing at
most 100,000 comparisons and 1,024 historical rows. It counts the mappings
that reproduce **both** outputs on every record. Among them it prefers the
fewest changes to the proposal. When none fit or the closest choices tie,
`check.suggestion` is `None`. Inspect `check.consistent` and `check.closest`
to distinguish these cases.

If a recorded decision may have been reversed, pass `guard_decisions=True`.
For example, two possible limits could produce the same count but different
inspection decisions. The check withholds a unique suggestion when changing
one decision would allow an equally close or closer mapping that still
reproduces every quantity. In that case `check.decision_sensitive` is
`True`. Verify the source decision before reviewing the columns. Both
counts still describe the original records. This optional check can
withhold valid suggestions and cannot detect every recording error.

Different fields can produce the same result. Review column meanings
before using a mapping, especially when inputs are interchangeable in a
formula. This check makes no model calls and never creates a
`ReviewedLayout`. Use the file-level consistency checks for related
layouts with overlapping column names.

### Score a file using a local Qwen3 model

For a file with many repeated names, ask the model what each distinct
header means once. Use this only when column order and values do not
determine meaning, each header keeps its meaning, and every layout
contains exactly one column for each target. Keep each tenant, source,
schema version and reviewed task in a separate call.

```python
from faraday_compute.quantity_scoring import suggest_columns
from faraday_compute.qwen_header_scorer import QwenHeaderScorer

# Reuse the reviewed plan and QuantityRow list from above.
# Supply a trusted, locally loaded Qwen3 causal LM and matching tokenizer.
scorer = QwenHeaderScorer(model.eval(), tokenizer)
result = suggest_columns(plan, rows, score_headers=scorer)
for layout in result.layouts:
    print(layout.headers, dict(zip(result.targets, layout.suggested, strict=True)))
```

The scorer takes headers, target names and the approved example's matching
names. Amounts stay with the caller. It compares the next-token scores for
each target and a “none” choice, sharing the prompt prefix within batches
of up to 32 names. It uses a single device and an unquantized model with
the Transformers 5.27.1 cache interface. Serialize access to the model.
Set `reuse_prefix=False` to measure the same method without prefix reuse.

The search chooses a consistent assignment across the file. Its score gap
measures the difference between two assignments in raw model scores. It
does not estimate accuracy. The cap is 1,024 rows, 64 layouts, 128 names
and two or three targets per call. Ties, infeasible assignments and search
limits raise `ValueError`. Keep the file in review if this happens.
Verify every mapping against the source before creating a reviewed binding.
This opt-in helper never changes the source or approves training data.

### Batch related tasks in one file

When one authorized file contains several groups of layouts with different
targets, pass one reviewed selection and its rows per group. Use a local
Qwen3 or Llama causal decoder with its matching chat tokenizer and the
same single-device configuration as above.

```python
from faraday_compute.header_scorer import DecoderHeaderScorer
from faraday_compute.quantity_scoring import suggest_column_groups

scorer = DecoderHeaderScorer(model.eval(), tokenizer)
first, second = suggest_column_groups(
    [(first_selection, first_rows), (second_selection, second_rows)],
    score_batch=scorer.score_many,
)
```

Results stay in input order. The scorer batches the model calls while
keeping attention, header meanings and the assignment search separate
for each task. Prefixes expire with the batch. Never mix tenants, sources
or schema versions. Each task has the limits above, with at most eight
tasks, 1,024 rows and 256 names across the batch. A name used in two tasks
counts twice. An invalid task stops the batch. Keep all suggestions in
review. Set `brief=True` on `suggest_column_groups` to try a shorter
instruction and measure its accuracy on your own held-out files first.

### Read a large export one page at a time

Wrap a finite page reader in `ColumnPages` when one file arrives in chunks.
Supply one nonempty list of up to 1,024 parsed `QuantityRow` objects per
page. Within a task the same name must keep its meaning across every page.
Keep separate sources, schema versions and tenants in separate calls.

```python
from itertools import islice

from faraday_compute.quantity_scoring import ColumnPages, suggest_column_groups


def pages(parsed_rows):
    rows = iter(parsed_rows)
    while page := list(islice(rows, 512)):
        yield page


(suggestions,) = suggest_column_groups(
    [(selection, ColumnPages(pages(parsed_rows)))],
    score_batch=scorer.score_many,
)
```

Faraday reads the stream once and keeps the distinct header sets. A paged
task counts once per layout toward the batch's 1,024 entries. The limits of
64 layouts and 128 names per task and 256 scored names per batch still
apply across all pages. An empty stream, invalid page or read failure stops
the call before scoring. Open a fresh reader for a retry.

The model scores each unresolved name once per task. For example, four
pages with the same six unknown columns need six scores instead of 24.
The assignment uses all layouts together, so later pages can change the
suggestions for earlier ones. A file that already fits in one batch gets
the same deduplication without this wrapper. Keep the source available
for review and a second pass to apply approved mappings. This local Python
helper does not change hosted request limits.

### Preview an import while pages arrive

Use `suggest_column_stream` when a reviewer needs to see the first page
before the full file is available. The model scores the initial set of
names in each workflow. Later pages can change how the names fit
together, so Faraday checks the assignment again. If the instruction,
options and complete name set for a workflow are unchanged, it reuses
that workflow's scores. One new name triggers a full score for the
affected workflow.

```python
from faraday_compute.column_stream import suggest_column_stream


def show_progress(event):
    print(event.page, event.names_sent, event.names_reused)
    if event.proposals is None:
        print("Waiting for more evidence")


# Here, each page contains rows for one workflow.
proposals = suggest_column_stream(
    (selection,),
    ([page] for page in pages(parsed_rows)),
    score_batch=scorer.score_many,
    on_preview=show_progress,
)
```

Use a fresh call for each authorized file. Keep the tenant, source
version, field meanings, model and workflow order fixed. The scorer must
evaluate each workflow independently of the others in a batch. Each
page is a list of row lists in workflow order with 1 to 1,024 rows
total. Include all workflows on the first page. Later pages can use
empty lists for unchanged workflows. Existing limits on distinct layouts
and names apply across the file.

A tie leaves the preview pending and a final tie raises an error.
A later failure invalidates every draft. Keep previews out of downstream
writes. Only the successful return is ready for human review. If a preview
is unnecessary, use `ColumnPages` to score once at the end.

### Use one reviewed layout to narrow the next match

If a source keeps the same column meanings across layouts, pass the
operator's reviewed names along with the next file. Every reviewed name
is a constraint. A column omitted from the selection is excluded from all
targets in that task. Only reuse reviews with the same authorized tenant,
workflow, source, version and ordered targets. A change of meaning needs a
new review, even if the spelling stays the same.

```python
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_layouts import ReviewedLayout
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import ColumnTask, suggest_column_groups

selection = ReviewedSelection(
    ("arrivals", "departures"),
    QuantityRow((("incoming", 0), ("outgoing", 0))),
    (1, 2),
)
review = ReviewedLayout(
    selection.targets,
    ("new", "left", "site"),
    ("new", "left"),
    canonical_order=True,
)
rows = [QuantityRow((("site", 3), ("new", 7), ("departed", 2)))]
task = ColumnTask(selection, rows, reviewed=(review,))
(result,) = suggest_column_groups([task], score_batch=scorer.score_many)
assert result.names_scored == 0
assert result.layouts[0].suggested == ("new", "departed")
```

Here the review fixes “new” as arrivals and excludes “site”. Departures
has only one possible column. No model call is made. If there are several
possibilities, only names whose roles can change need scores. The scorer
still receives the target descriptions and example names. For one task
use `suggest_columns(selection, rows, score_headers=scorer, reviewed=(review,))`.

Supply up to 64 order-independent reviewed layouts with at most 128 distinct
names per task. Inconsistent reviews fail before scoring. The caller owns
review storage and scoping. Suggestions always need review before use.
`ReviewedLayout.apply` still rejects any layout outside its exact binding.

### Reuse a review after display names change

When your connector provides stable field IDs, attach its original and
incoming catalogs. Faraday can then reuse approved choices and exclusions
even if someone renames columns or changes their order. This example uses
`selection` and `review` from the previous section.

```python
from faraday_compute.quantity_constraints import ReviewedFields, SourceFields

scope = dict(tenant="demo", source="gate", workflow="traffic", version="v1")
before = SourceFields(**scope, columns=(("new", "f1"), ("left", "f2"), ("site", "f3")))
after = SourceFields(**scope, columns=(("exit", "f2"), ("entry", "f1"), ("depot", "f3")))
history = ReviewedFields(reviews=(review,), original=before, incoming=after)
rows = [QuantityRow((("exit", 2), ("entry", 7), ("depot", 3)))]
task = ColumnTask(selection, rows, reviewed=history)
(result,) = suggest_column_groups([task], score_batch=scorer.score_many)
assert result.names_scored == 0
assert result.layouts[0].suggested == ("entry", "exit")
```

Use the scoped IDs from a trusted connector that guarantees stable meaning.
Never derive them by comparing labels, positions or values. Each catalog
must cover exactly its side's distinct column names, including omitted
fields. Supply a new ID for a genuinely new field. A missing ID, two
columns with the same ID in one layout, changed ID for a reviewed name or
conflicting role stops the batch. Multiple names for an unreviewed ID
require a review before reuse.

The caller authorizes the source and binds reviews to the correct tenant,
source, workflow and version. When an ID changes meaning, start a new
version and collect a new review. Only unresolved names need scores. The
model sees the usual task and example labels. It does not receive catalog
metadata or values. The result still needs approval before use.

### Stop padding short headers to the longest identifier

When most headers are short and a few are much longer, try length grouping
on the same checkpoint and tokenizer used for your baseline.

```python
from faraday_compute.header_scorer import DecoderHeaderScorer

scorer = DecoderHeaderScorer(model, tokenizer, bucket_by_length=True)
suggestions = suggest_column_groups(tasks, score_batch=scorer.score_many, brief=True)
```

The scorer keeps each tokenized prompt intact. Within each existing batch,
it compares every possible length cutoff and splits at most once. A split
must remove at least 192 padded token positions and at least 20 percent of
the padded rows' token positions. With prefix reuse enabled this threshold
applies to suffixes alone. Shared prefixes run once. The smaller batch
runs first using a temporary copy of the prefix cache before expansion.
Each row keeps its own task's attention mask, positions and output codes.
Results return in input order.

Length grouping is off by default. It requires a copyable decoder cache
when prefix reuse is enabled. A second decoder pass over a smaller batch
can cost more than the padding it saves. Measure peak memory, complete
file latency and exact decisions on the target device. Different batch
shapes can change low-precision rounding on close decisions. Keep the
existing scorer if accuracy or throughput regresses.

### Tune the cost of an extra decoder pass

When the same file mixes short and long names, you can let the scorer
compare one, two and three groups for each existing batch.

```python
scorer = DecoderHeaderScorer(model, tokenizer, bucket_by_length=True, extra_pass_tokens=128)
```

The scorer adds the specified penalty to the number of padded positions
for each extra suffix pass. Here an extra pass must save more than 128
positions to beat an otherwise equivalent plan. Ties favor fewer passes.
The penalty estimates the cost of another forward pass and any cache
copy on your device. The planner keeps the input and token limit unchanged.
Actual billing depends on runtime.
Use an integer from 0 to 20,480. Zero minimizes padded positions alone.
Leaving the value unset preserves the single split rule above.

Treat 128 as a starting point. Time representative files in both orders
with weights loaded and check every selection against the original.
Fewer padded positions can still take longer on a particular GPU.

### Test a shorter prompt for each column

Set `answer_form=True` to put the repeated chat instructions in a shared
prefix. With the standard prompt, each column name is a user message.
The answer form instead starts an assistant response with the column name
and asks the model to finish a single line with a letter. This can reduce
the number of positions the decoder processes per name.

```python
from faraday_compute.header_scorer import DecoderHeaderScorer

scorer = DecoderHeaderScorer(model, tokenizer, answer_form=True)
results = suggest_column_groups(tasks, score_batch=scorer.score_many, brief=True)
```

The form accepts the plain labels allowed by `QuantityRow`. It changes the
model input and can change which columns it picks. Compare both settings
on unseen files from your source before choosing one. Keep each workflow
on one setting. The default stays off. Suggestions still require review.

For labels whose meaning depends on qualifiers such as units or approval
status, try `answer_form="strict"`. It asks the model to accept synonyms
and reject an option with a different qualifier. It uses the same label
validation and still returns a suggestion. Measure any loss on unfamiliar
layouts separately from speed. Keep the original chat prompt as a control.

### Test identifiers with word boundaries

For a file with mixed naming conventions, try the same option on a PyTorch
or MLX scorer. For example, the prompt will show `netWeightKg` as
`net weight kg` and `PARTS_USED` as `parts used`. The instruction,
reviewed example and original lookup keys stay unchanged.

```python
from dataclasses import replace

candidate = replace(scorer, normalize_headers=True)
results = suggest_column_groups(tasks, score_batch=candidate.score_many, brief=True)
```

`normalize_headers` defaults to false. It accepts the same plain labels as
`QuantityRow`. If two names in one query turn into the same text, the
scorer rejects the file before running the model. Review the ambiguous
names in the source. Separate queries can still use the same label.

Lowercasing can remove useful distinctions such as case-sensitive units.
Compare the original and normalized prompts on a separate file, holding
the model and `answer_form` constant. Measure both the number of completely
correct layouts and elapsed time. These remain suggestions for review.

### Score a shared instruction and independent columns in one pass

The PyTorch and MLX scorers can place a shared prefix and several candidate endings
in one sequence. A boolean attention mask lets each ending read only the
prefix and its own tokens up to the current position. Each branch starts
its position count at the end of the prefix. Different groups stay in
separate rows. The default scorer keeps its original cache behavior.

```python
from faraday_compute.header_scorer import DecoderHeaderScorer
from faraday_compute.quantity_scoring import suggest_column_groups

scorer = DecoderHeaderScorer(model, tokenizer, tree_attention=True)
suggestions = suggest_column_groups(tasks, score_batch=scorer.score_many, brief=True)
```

On PyTorch, use an unquantized Qwen3 or Llama decoder with full SDPA
attention. On Apple silicon, use
`MLXHeaderScorer(model, tokenizer, tree_attention=True)` with a local
MLX-LM Qwen3 model and default rotary positions. This also works with
affine 4-bit and 8-bit MLX weights. Leave prefix reuse enabled, suffix
bucketing disabled and `extra_pass_tokens` unset. Long groups split at
branch boundaries and repeat their common prefix. Each physical row fits
within 640 tokens. The padded batch still respects `max_batch_tokens`.
The dense mask takes space proportional to the square of the row width.
Measure actual peak memory for the backend and workload.

For a paired test, leave the prompt, dtype, model and layer count unchanged.
Time a full file through host retrieval after synchronization. Compare each
selected column on the same inputs. The mask can change which attention
kernel runs and small numerical differences can change close decisions.
Test new prompts or lower precision in separate runs. Never pack data
from different tenants, sources or schema versions together.

### Compare a fixed number of decoder layers

The PyTorch and MLX column scorers accept an optional `decoder_depth`.
For a checkpoint with 36 layers, this example runs the first 27 blocks,
then the original final normalization and classification head. All names
use the same depth, including the prefix and every suffix batch. There is
no confidence threshold, second model, retry or change to shared weights.

```python
from dataclasses import replace

from faraday_compute.quantity_scoring import suggest_column_groups

# scorer is an existing full-depth DecoderHeaderScorer or MLXHeaderScorer.
candidate = replace(scorer, decoder_depth=27)
suggestions = suggest_column_groups(tasks, score_batch=candidate.score_many, brief=True)
```

Leaving the option unset runs every layer. An explicit depth must be an
integer from one through the actual decoder layer count. The complete
checkpoint stays resident, so this cannot fix a model that exceeds device
memory or avoid loading its weights.

This setting can change individual column choices. Use it for experiments.
Choose a depth and prompt on development files, freeze both, then compare
them to full depth on separate files from the same workflow. Count a
layout only if all its fields are correct. Check previously correct layouts
for regressions. To measure the depth change in isolation, keep the prompt,
batch plan, checkpoint and device fixed. Record whole-file warm time and
load time separately. A reduction in layer count does not guarantee a
proportional reduction in latency or cost.

### Run the same check locally on Apple silicon

Use a local Qwen3 checkpoint with MLX-LM to compare layouts without renting
a GPU. This path uses the same scoring API, prompt settings and limits.
The optional dependencies used in testing were MLX 0.32.5 and MLX-LM 0.32.2
with Python 3.12. Install these in your local inference environment only.
Load a trusted, verified directory of safetensors and its matching
Transformers tokenizer. Use one model per worker and serialize calls.

```python
from pathlib import Path

from mlx_lm.utils import load_model
from transformers import AutoTokenizer

from faraday_compute.mlx_header_scorer import MLXHeaderScorer
from faraday_compute.quantity_scoring import suggest_column_groups

directory = Path("models/qwen3")
model, _ = load_model(directory, lazy=False, strict=True, trust_remote_code=False)
model.eval()
tokenizer = AutoTokenizer.from_pretrained(directory, local_files_only=True, trust_remote_code=False)
scorer = MLXHeaderScorer(model, tokenizer, bucket_by_length=True, extra_pass_tokens=128)
suggestions = suggest_column_groups(tasks, score_batch=scorer.score_many, brief=True)
```

Use full attention on a single device. Floating-point and affine 4-bit or
8-bit checkpoints are supported. For a quantized output layer the scorer
unpacks just the rows for the possible letters. Prefixes belong to one
task and expire at the end of the call. Lower precision may reduce memory
and still take longer. Compare whole-file accuracy first, then measure
latency and memory on the intended hardware. Apple GPU times cannot be
used to price a CUDA deployment.

### Limit the size of each decoder batch

If a file fits on the device but larger batches create memory pressure,
set `max_batch_tokens` when creating the scorer. For example, this limits
the padded context to 4,096 positions in each decoder pass.

```python
scorer = DecoderHeaderScorer(model, tokenizer, max_batch_tokens=4096)
```

The default and maximum are 20,480. Use a positive integer large enough
for the longest single tokenized prompt. The scorer checks the entire file
before running the decoder. It never truncates or drops an oversized row.
The existing per-prompt maximum of 640 tokens still applies.

The limit includes expanded prefixes and padding. With 48 rows, a 64-token
prefix and a longest suffix of 24 tokens, the padded batch would need
4,224 positions. A limit of 4,096 forces a split. Length grouping can
further divide a batch but cannot exceed the limit.

This setting controls the context size per pass. It does not cap GPU
memory in bytes, total work, or the price of the run. Weights, temporary
buffers and cache copies also need space. A smaller limit may duplicate
prefix work and increase latency. Measure on the actual serving device.

### Compare header meanings with a local encoder

For a second source of evidence, supply a local mean-pooling encoder and its
matching tokenizer. Both models must be in evaluation mode. Use right padding.
For example, with a pinned copy of all-MiniLM-L6-v2 already loaded locally:

```python
from faraday_compute.header_similarity import HeaderSimilarity

similarity = HeaderSimilarity(encoder, encoder_tokenizer, weight=10.0)
suggestions = suggest_column_groups(
    tasks, score_batch=scorer.score_many, brief=True, similarity=similarity
)
```

For each candidate, the encoder compares its name with each target and the
corresponding approved example name. It embeds those labels together in one
batch of at most 304 strings. The encoder sees candidate names split into
words. The decoder and the results retain the original spelling. Each role
gets its original logit plus the chosen weight times the average of the two
cosine similarities. The no-match logit stays unchanged. The assignment
still enforces all existing reviewed constraints. Fully determined tasks skip
both scorers. No row values, additional examples or network calls are needed.

This option is off by default. The example weight is an experimental setting.
Use raw decoder logits. Check corrections **and** regressions on independent
files, including fields with similar wording but different units. Compare the
same model and device with and without the encoder. Include encoder loading,
scoring and memory in the cost. Keep requests from different customers
separate. A suggested mapping still needs review.

### Measure repeated inputs on a local Apple GPU

Use a loaded Qwen3 text model and its matching Hugging Face tokenizer.
The optional helper uses MLX and MLX-LM on Apple silicon. The tested versions
are MLX 0.32.5 and MLX-LM 0.32.2. Keep one trusted model and caller per
worker. Pass only conversations from one authorized file in a call.

```python
from faraday_compute.mlx_batch import generate_local

settings = dict(max_tokens=28, prefill_size=32, batch_size=64)
baseline = generate_local(model, tokenizer, conversations, **settings)
shared = generate_local(model, tokenizer, conversations, reuse_prefix=True, **settings)
for run in (baseline, shared):
    print(run.elapsed_seconds, run.prefill_tokens, run.shared_groups)
for a, b in zip(baseline.rows, shared.rows, strict=True):
    if a.finish != "stop" or b.finish != "stop" or a.text != b.text:
        print("Check this pair against its reference")
```

The helper renders complete chats with thinking disabled and uses greedy
decoding. It accepts 1 to 64 chats and up to 256 generated tokens per chat.
The total input plus reserved output limit is 32,768 tokens. This bound
does not guarantee that a particular model or batch fits in GPU memory.

With sharing enabled, the planner sorts by input token IDs. It selects
disjoint spans that save the most repeated prompt tokens, breaking ties
in favor of fewer caches. Each selected group needs at least 64 identical
leading tokens and 448 repeated positions. The last input token stays
with each request. The generator receives rows in full-input length order
in both modes and returns predictions in the original order. Every row
is decoded. Keys and values stay within that call.

`prefill_tokens` counts logical prompt positions after sharing, excluding
padding. The representative row pays for the prefix once. Each other
member records the number of saved positions in `cached_tokens`. Neither
count is a bill. Wall time includes tokenization, prefix work and generation.
Completion times start with the entire batch. Warm the model first and
alternate run order. Always grade both sets, including truncated outputs.
Changes in numerical precision can affect answers, and cache copies or
padding can cost more time than the work saved. Measure the production
engine separately before using local results to estimate costs.

### Group the uncached inputs

When some requests share a long document and others are independent, the
longest full conversation can be the shortest one left to process. With
`prefill_order="remaining"` the local batch helper orders those remaining
tokens first, using full length to break ties. The default is still
`"length"`. Requests keep their original indexes in the output. Measure
prefill width separately. A smaller width may avoid padding at the cost
of extra decoding steps. A change in order can affect both peak memory
and the sampled answers.

### Constrain a known set of answers

Pass a list with one entry per conversation. Give each constrained row
a tuple of all legal responses and leave open-ended rows as `None`.
For a two-question file the caller might accept three named departments
for the first question and free text for the second.

```python
result = generate_local(
    model,
    tokenizer,
    conversations,
    max_tokens=32,
    reuse_prefix=True,
    prefill_order="remaining",
    allowed_answers=[("Field service", "Billing", "Returns"), None],
)
```

The sampler compares the model's scores for the next legal tokens at
each step. It can stop at a complete label even if a longer one shares
that prefix. This is greedy token selection. It does not rank complete
strings by joint probability. The legal choices must be known before
inference and include every valid answer, including any permitted
abstention. Otherwise this mode can force an incorrect answer. The model
can still choose the wrong member of a valid set. Check accuracy against
the original references and record the cost of constructing the choices.

Supply 2 to 256 unique, printable strings per constrained row. Each must
be at most 128 characters, with no surrounding whitespace. Each must
encode and decode exactly, use no special tokens and leave room for a stop
token within the output limit. A table can use up to 65,536 slots, counted
as the number of prefix states including the terminal state times the
largest number of possible next tokens. A malformed or oversized set
raises an error. Identical sets share read-only tables within the call.
Requests have independent positions. The model, input tokens, and
attention caches use the regular vocabulary. This is a local MLX option.

### Limit unused attention cache space on Apple silicon

For short answers, compare the engine default with a smaller allocation
increment. MLX-LM 0.32.2 grows its standard key and value caches in
increments of 256 tokens. Pass `cache_step=32` to `generate_local` to
allocate space in smaller blocks. Valid increments are 16, 32, 64, 128
and 256 tokens. Omitting this option uses the engine default.

This option applies to individual prompts, shared prefixes and the
merged batch. It keeps the full context and existing precision, and
requires ordinary empty Qwen3 KV caches. The setting is scoped to one
call. Smaller increments may increase copying for longer answers. They
cannot remove padding needed to align histories of different lengths.

On a dedicated worker, warm up first, then use `mx.synchronize()` and
`mx.reset_peak_memory()` before each measured call. Read
`mx.get_peak_memory()` immediately afterwards. Record the model, batch
sizes and output limit. Alternate the order and compare the same inputs
with both settings. Check peak memory, elapsed time and every output
including its finish status. Report a saving only for the tested load.

### Require a signed integer without a list of candidates

Use this only when an integer is the declared response type. For a batch
of three conversations, the following settings request a number, open
text and a choice respectively.

```python
run = generate_local(
    model,
    tokenizer,
    conversations,
    max_tokens=28,
    allowed_answers=["integer", None, ("yes", "no")],
)
```

The integer decoder follows the canonical format of
`ScalarFormat("integer")`. It allows zero or a nonzero decimal integer
with an optional minus sign and up to 18 digits. It rejects leading
zeros, negative zero, spaces and explanations. Each sign and digit
must be a single, reversible token. Leave at least 20 tokens for a
possible sign, all 18 digits and a stop token.

The sampler chooses among legal next tokens and never evaluates code.
A well-formed integer can still be incorrect. Keep open text for tasks
where abstention, explanations or other types are valid. Check every
answer against an independent reference before using scores to decide
whether to change an endpoint.
