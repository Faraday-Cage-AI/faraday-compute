# Inference benchmarks in Studio

Open **Inference → Benchmarks** on the home operator. Pick one merged
LoRA checkpoint, weight precision, KV mode, maximum batch and repeat count.
**Run locally** uses the GPU attached to that operator. It creates no cloud
resources. Compare all runs or choose one run and click a column to sort.

Start with native weights and compare three modes. Decode KV saves the attention
state during generation. Grouped KV sorts similar prompt lengths within matching
first-token groups. Shared prefix also computes the common token prefix once
per batch. Cache off recomputes previous tokens on each step. Caches end at the
batch boundary. No stored answers, label constraints or fallback model are used.

For a mix of short decisions and long replies, try **Compare mixed lengths**.
This compares Decode KV and Shared prefix with two opt-in modes.
**Drop finished rows** (`compact`) keeps input order and removes a row and
its KV state after its stop token. **Group by length and drop finished
rows** (`adaptive`) first sorts by token length, limits the longest input
to 1.5 times the shortest in each batch and shares an exact prefix of at
least 16 tokens when possible. The worker restores the input order.

**After stop** is the fraction of decoder row steps spent on already
finished answers. Prefill is excluded. A dash means no decoder steps or
a legacy run without counters. The MCP tool `inference_study` exposes
`finished_steps` and `decode_steps` for each pass. Compare measured
throughput, correctness and cost. Moving cache rows can outweigh savings.

To add compact and adaptive to a new SageMaker sweep, set `"mixed_decode": true`
in the staged `settings.json` before hashing and approving the job. This adds
12 passes (width 32, three precisions, two repetitions). The existing
time limit and spending controls still apply. Older sweeps stay unchanged.

### Extract numbers from a record

Choose **Inference → Benchmarks → Approach** on a document study. **Compare JSON and field extraction**
runs ordinary generation and a trained field reader against the same questions.
For a faster test, select **Train field extraction**. Choose all layers, or
stop after 1, 3, 6 or 15 decoder layers. A shortened run requires more layers
in the original checkpoint than the selected depth. Run the full model first
to establish accuracy. An early exit can miss meaning in unfamiliar wording.

Choose **Layer 1 · compact** to compare with **Stop at layer 1** on the same
checkpoint, precision, records and batch size. In MCP, set `document_layers=1`,
`field_kernel="compact"` and `compare_generation=false` on `quote_local_documents`.
The API also accepts `field_kernel` on a one-layer, extraction-only study.
The default is off. Both modes use the entire record body. Compact mode projects
each distinct token once per batch before restoring positions for causal attention.
It finishes the output projection and feed-forward network only at the positions
the reader uses. No state crosses batches. Numerical rounding can change predictions.
Check exact answers along with latency. This timing applies to the field reader
and excludes free-form generation.

The **Known words** and **New words** columns split the same test records by
training vocabulary. A single unseen word puts a record in the second column.
The scorer compares case-insensitive alphabetic words across all training bodies,
ignoring IDs, quantities and question text. The split flags shifts in terminology.
It cannot detect every new meaning or layout. It never changes predictions.
MCP exposes the counts as `wording.known` and `wording.new` when present.
Earlier receipts without this breakdown still display the task scores.

Use **Layer 1 · attention only** or `field_kernel="attention"` to stop at
the residual after self-attention. This skips the first feed-forward network
and fits both classifiers again. Compare this method separately on unfamiliar
words and verify the error count before selecting it for latency-sensitive work.
Both optimized paths preserve causal attention over the record body. Neither
path enables text generation or chooses a fallback.

Use **Layer 1 · phrases** or `field_kernel="phrases"` to compare two ways to
read short, labeled records. The worker encodes each training word with a
number marker in three forms using the first attention layer. It fits two ridge
classifiers on the heading, body, clauses and words near each quantity. It
stores the contributions of up to 1,024 frequent training words per precision.
Each GPU pass also keeps scores for up to 1,024 new words in memory for
that pass alone. This applies to phrases, dictionary and glossary modes.
Only individual word contributions are reused. Every record still goes
through field selection and arithmetic. Each repeat starts empty. The CPU
reader, training vocabulary and saved weights stay unchanged.

Studio and MCP show `encoded_words` and `reused_words` for new runs.
Count each word outside training once per batch. An entry already in the
pass cache is a reuse. Once the cache fills, remaining new words are encoded
again in later batches. The prompt-token count measures fresh encodings. A
batch of familiar words can run entirely on CPU. No test word updates the fit.

The portable CPU reader keeps only the vocabulary from the first requested
precision. It ignores missing words, which can change the answer. Compare
the **New words** scores before serving. Its setup time covers writing the
vocabulary. Budget separately for loading the checkpoint and fitting the
classifiers. Neither path generates text. Use completed records per second
and cost per correct record to compare them.

Choose **Layer 1 · expanded vocabulary** or `field_kernel="dictionary"`
to add up to 24,000 words from the model tokenizer to the portable reader.
It takes the first distinct ASCII words of 2 to 20 letters in token ID order,
excluding words already compiled. Only the first precision pays this extra
setup cost, included in the CPU setup time. The reader stores 14 half-precision
scores per extra word and ignores words outside the resulting vocabulary.
The GPU pass is unchanged. Compare accuracy with **Layer 1 · phrases**,
especially on unfamiliar wording. Adding more words can hurt some tasks.

To try the example, reuse the operator's existing checkpoint manifest and
create a new directory. Run this from the repository in the operator environment.

```sh
python examples/document_study.py "$FARADAY_INFERENCE_STUDY" /private/document-study --tenant demo
export FARADAY_INFERENCE_STUDY=/private/document-study
```

To test an approved set of field names, add `--glossary /private/fields.txt`
to the preparation command. Choose these names from the synthetic schema
before generating test records. Use ASCII words separated by spaces,
line breaks, underscores or hyphens. Keep the file under 32 KiB with at most
2,048 distinct words of up to 20 letters. Single letters are ignored.
The operator pins the file in the study. Include words beyond the training
vocabulary. Leave out values, customer data and answers.

In Studio, choose **Layer 1 · approved words** or **10 layers · approved words**.
The latter uses the first ten decoder layers to encode each word during setup.
The CPU uses fixed scores for training and approved words. The GPU can also
encode unfamiliar words while reading a record. Both perform the same
four calculations. Compare their accuracy and setup times separately.
The new wording column tracks terms outside training, including approved words.

Choose **10 layers · field roles** for a second fit on the same glossary.
The reader predicts the operation from the form. It learns a common set of
field scores and a separate set for each operation, with equal weight on
each. Annotations determine how often quantities in one clause belong
together. The two factors of a shipment and the two sources of usable parts
are interchangeable. The numeric values stay out of training. The scoring
pass checks the complete result, including the integer quantity.

For unfamiliar wording, try **10 layers · expanded field roles** on the same
study. It averages two fits for annotated words, applies stronger ridge
regularization to the quantity selectors for other words and
precomputes up to 8,192 extra lowercase words from the checkpoint tokenizer.
Only training words, approved terms and tokenizer entries enter this export.
It takes longer to prepare and adds no model calls when serving. It does
not modify the glossary. Keep the original field roles option when the
reader must use just training and approved words. Check each domain for
regressions before changing readers.

Open **Compare CPU readers** to check the fitted exports on the same records.
Select a task to rank readers by correct answers for that task. Export and
per-record time still cover the whole study.
The time column measures mean in-memory prediction time. It excludes loading,
network and queueing. Use a timed serving replay to estimate margins. The
reader only supports the four synthetic operations and may misassign fields
on unfamiliar forms. Review each task before using its results.

Use your operator's tenant in place of `demo`. Restart the local operator
with the new directory. This creates 128 annotations and 48 test records.
The script copies the model pins, hourly rate and backend settings. It
doesn't copy any questions, answers or saved runs. These studies require
an attached GPU with the local Metal or CUDA training dependencies.
They don't submit a SageMaker job.

Each synthetic record has one ID like `AB-18493` and 2 to 9 unsigned whole
numbers up to nine digits each. The body after the last line containing
`---` must be ASCII and fit in 750 characters. The field reader uses the
body alone. Generation gets the full prompt. The four calculations are fixed.

| Operation | Slots in order | Units | Yes |
| --- | --- | --- | --- |
| repair | corrected, passed | corrected − passed | units > 0 |
| shipment | demand, boxes, per box | demand − boxes × per box | units > 0 |
| inspection | rejects, false positives, limit | rejects − false positives | units > limit |
| parts | needed, free, returned | max(0, needed − free − returned) | units > 0 |

To make your own study, hash `operations.jsonl` into `operations_sha256`
in the manifest. Provide 16 to 512 examples across all four operations.
Slots are zero-based positions among the numbers, skipping the ID.
For example, the original quantity below is a distractor.

```json
{"id":"fit-1","input":"Order AB-18493 original 25 revised 20 shipped 3 boxes of 4","operation":"shipment","slots":[1,2,3]}
```

Keep evaluation rows in `prompts.jsonl` with just `id` and `input`. Put
`id`, `task` (the operation name) and `expected` (a JSON string with exactly
`id`, `units` and `yes_no`) in `answers.jsonl`. The row ID joins the two
files. The ID in the result must match the business record. Use separate
row IDs, records and references for training and evaluation. Keep some styles
entirely out of training to measure format changes.

The backbone includes the installed LoRA. Two ridge regressions learn the
calculation and the roles of number positions from hidden states. The worker
replaces identifiers and quantities before computing the states, then uses
the original values for arithmetic. It fits these projections per precision
and discards them after benchmarking. This step leaves the LoRA unchanged.
Only complete, correctly typed answers count. Invalid selections and negative
balances fail. Extraction produces no generated tokens, so use cost per correct
record. Warm costs exclude fitting, startup, idle time and networking.

Outside the phrase, dictionary and glossary modes, the CPU reader is an averaged perceptron trained
separately on the same annotations. **Try a synthetic record** runs it locally. To send up to 32
records in order, use the authenticated operator endpoint
`POST /v1/operator/inference-study/predict-documents` or the
[workspace MCP tools](workspace-mcp.md#inspect-a-studio-inference-study).

```json
{
  "evidence_kind": "synthetic",
  "run_id": "<completed local run UUID>",
  "sha256": "<reader.sha256 from that run>",
  "prompts": ["Order XY-23870 revised demand 20 shipped 3 boxes of 4"]
}
```

The response binds predictions to the run and weights. A null entry indicates
an invalid calculation. A valid result can still be wrong. Test predictions
on reviewed synthetic examples before making any operational decisions.
This endpoint runs on the home operator. It never calls a provider.

### Repeated instructions

For a mix of tasks in one request, select **Compare repeated instructions**.
This runs `adaptive` and `grouped` on identical prompts. With `grouped`,
the worker finds repeated leading token sequences at least 16 tokens long.
It prefills the distinct sequences in one pass, expands their KV rows by
index and processes every suffix separately. It keeps at least one input
token per row, even for identical prompts. A batch uses this path only when
at most half the rows have distinct prefixes and the layout avoids more
prefill work than the common prefix alone.

When several blocks in one grouped generation need exactly the same ordered
table of prefix tokens, the worker can read it once. It retains at most four
tables and 128 MiB of their key and value tensors. Each block expands its own
rows, applies its own padding mask and decodes independently. The worker
drops the tables after their last use or at the end of the call. The reuse
count includes saved prefill positions across blocks. The prompt count
still includes every input token. This optimization skips calibration and
custom classifier passes. Neither mode shares data across calls or constrains
generated tokens. Check output tokens, stopping, peak memory and elapsed
time per correct answer at each precision and batch width.

For a new SageMaker job, stage `"grouped_prefill": true` before approval.
It requests adaptive and grouped at width 32 for three precisions and two
repetitions. With `mixed_decode` already enabled it adds only the six grouped
passes. Use a worker containing the matching version of efficiency/plan.py.
A receipt missing any requested pass remains partial.

Test 8- and 4-bit weights separately. Faster throughput is useful only at an
acceptable accuracy and latency. The live service keeps its own admission limits
and defaults. The 64 and 128 settings exercise offline workloads with an 8,192
padded-token budget. A short dataset can form smaller batches. Compare baseline
and candidate on fresh cases before promoting either one.

## Install a private study

Use an operator-owned directory on a local POSIX filesystem with advisory locks.
Keep the files outside the web root. The operator and worker need read access to
the two model directories and write access to this study. Use a separate folder
for each workspace. Install the ordinary Faraday operator and its training
runtime in the same Python environment. CUDA requires BF16 support, a compatible
PyTorch build and an already allocated GPU. Apple GPUs also require MLX and
mlx-lm. GPU availability is checked on the worker. This feature is off by default.

Both backends support Qwen3. The Apple GPU worker also accepts conventional
LoRA adapters for squared-ReLU Nemotron checkpoints such as Luciole 23B.
Start with 4-bit on a 32 GiB Mac. The worker checks weight size against
Metal’s recommended working set before materializing them. Leave additional
room for attention state, activations and other apps. Reject a faster
precision if the measured accuracy drops. The SageMaker sweep still
requires Qwen3.

1. Export **synthetic** prompts as `prompts.jsonl` with exactly `id` and
   `input` strings. Put `id` and `expected` strings in `answers.jsonl`.
   IDs must be unique and match across files. Keep the checkpoint selection
   data separate. Limit a study to 1,024 cases. Verify the data before use.
2. Save the following as a small Python script and adjust the three paths,
   workspace, model name and backend. Run it once for a reviewed snapshot.
   Add a checkpoint entry for each model. Set `hourly_usd` only when the rate
   for the attached device is known.

```python
import json
from pathlib import Path
from faraday_compute.efficiency.study import digest, labels, load_study
from faraday_compute.model_snapshot import inspect_model

folder = Path("/private/study")
base = Path("/private/models/qwen3-4b")
adapter = Path("/private/adapter")
tenant = "demo"
model = dict(
    name="qwen3-4b",
    base=str(base),
    adapter=str(adapter),
    base_sha256=inspect_model(base)["sha256"],
    weights_sha256=digest(adapter / "adapter_model.safetensors"),
    config_sha256=digest(adapter / "adapter_config.json"),
)
manifest = dict(
    tenant=tenant,
    evidence_kind="synthetic",
    backend="cuda",
    hourly_usd=None,
    checkpoints=[model],
    max_tokens=8,
    prompts_sha256=digest(folder / "prompts.jsonl"),
    answers_sha256=digest(folder / "answers.jsonl"),
)
with (folder / "study.json").open("x") as file:
    json.dump(manifest, file)
labels(folder, load_study(folder, tenant)[0])
```

3. Set `FARADAY_INFERENCE_STUDY` to that directory and start the operator with
   the same tenant and existing authentication. Only an administrator or
   operator token can start runs. The API accepts a model name and validated
   settings. It exposes aggregate scores. It has no file upload, command field
   or credential input.

`GET /v1/operator/inference-study` returns the current study digest and latest
runs. Use `?run_id=<uuid>` to open a saved result in the current study even
if it has left the 48 most recent runs. This read omits queued offers. The
[workspace MCP tools](workspace-mcp.md#inspect-a-studio-inference-study) also
support that lookup and approval of a prepared AWS job.

`POST` at the same path takes a new UUID as `id`, that digest as `study`,
`model`, `approved: true`, `repeats` from 1 to 5 and up to 12 unique variants,
each with `bits` (16, 8 or 4), `width` (1, 4, 8, 16, 32, 64 or 128) and
`mode` (decode, sorted, prefix, compact, adaptive, grouped or off). A 202 acknowledges dispatch. Poll
the GET for completion. A second submission while busy or with a used ID
returns 409. A child runs for up to 30 minutes per precision. The operator
keeps private per-case receipts and worker errors under `runs/`. Apply the
same storage and retention policy to these files as to the input dataset.

## Compare numeric calibration

For a binary decision with integer fields, Studio can fit a small correction
to the first-token scores of an existing LoRA checkpoint. Both passes use
the same prompts, full output vocabulary, precision, batch mode and token
limit. This is a separate post-training step. It leaves the saved adapter
unchanged. Use an operator with the training dependencies and NumPy installed.

1. Choose two distinct lowercase single-token labels, for example `hold` and
   `ship`. The tokenizer must encode each as one ordinary token.
2. Place the record on the last line of each prompt. Use a flat JSON object
   or fields separated by pipes, such as
   `Reserved 3 | QA B | Stock 11 | Order 9`. The named numeric columns
   must be signed or unsigned decimal integers of at most ten digits.
3. Put 16 to 512 synthetic fitting examples into a separate
   `calibration.jsonl` with `id`, `input` and `expected` on each row. Include both
   labels. Reserve independent evaluation cases in the two existing files.
   Repeated IDs or repeated field maps are rejected, even across splits.
   Split related cases and source groups before installation. Field matching
   alone cannot detect semantically equivalent records.
4. Add a `numeric` entry in `study.json` with the digest and one to five
   field names. For example, before saving the manifest, run

```python
manifest["numeric"] = dict(
    sha256=digest(folder / "calibration.jsonl"),
    fields=["Stock", "Reserved", "Order"],
    labels=["hold", "ship"],
)
```

5. In **Inference → Benchmarks**, select **Compare numeric calibration** and
   **Run locally**. Client integrations set `calibrate` to `true` on the
   local study request. This doubles the number of passes. Each precision
   fits once. Repetitions alternate which variant runs first. A missing
   comparison pass prevents a completed result.

By default the worker chooses a linear split using integer coefficients from −1 to 1
and a threshold from −2 to 2. Each side needs at least four training rows.
It fits a ridge regression on the model’s hidden states on each side. At
the first generated position the correction changes the difference between
the two label logits. Other tokens and the stop token remain available.
A different model, precision or study requires a new fit. Validate on
fresh, representative tasks before considering production use.

If an order also depends on a field like its QA grade, set
`manifest["numeric"]["category"] = "QA"` before saving. Studio then offers
**Compare numeric and category calibration**. The worker learns a separate
offset for each grade on each side of the split. Grades must be short text
values (1–64 characters) in a column distinct from the numeric fields.
Use 2–12 grades with at least four examples of each grade on each side.
The worker checks those counts before collecting hidden states. Unseen grades
in the evaluation or transfer split fail validation. For CPU distillation, also
list that column in `transfer.categories`. Omitting `category` preserves the
numeric-only fit. Compare on independent records with changed values and field
order before choosing a precision.

### Classify with one token

For a fixed binary task, set `manifest["numeric"]["single_token"] = True`
and `manifest["max_tokens"] = 1` before saving the study. Studio requires
a paired run for this mode. Each label must encode to one distinct,
non-special token and decode back to the exact label. By default, the original and
calibrated models each generate one token from the full vocabulary. This
removes the extra decoding step for a stop token. It does not measure the
ability to generate a complete text response or stop after a label.

Only the exact label counts. Whitespace, case changes, other tokens and
an immediate stop are invalid. Studio shows the invalid count in place of
truncations. Check the `single_token` flag from `inference_study` when
reading the API field `truncated`. The CPU trainer rejects the entire transfer
pass if any label is invalid. The original text mode still requires a stop
token. Keep the two modes separate in comparisons. Single-token runs require
the local operator worker. SageMaker archives do not support this contract.

### Test a two-label classifier

Use **Inference → Benchmarks → Output** on an installed single-token study.
Keep **Full vocabulary** as the control. Test **Two labels · all layers**
to isolate the change in output choices. Then try **Two labels · first 1
layer** or a deeper cut. The layer count stays fixed across all requests.
Each run scores both uncalibrated and calibrated passes with the same output
choices and depth. The first pass is a restricted classifier too.

The local run API accepts `classifier_layers` set to `"all"` or an integer
from 1 through 128 within the installed model depth. Set `calibrate: true`
and omit `distill`. Omit `classifier_layers` for the full vocabulary.
The worker checks the full checkpoint and adapter, then retains the initial
decoder blocks, final normalization and output rows for all installed labels.
It keeps the full input embedding. Each input selects only its task's pair
after batching. No expected answer is passed to the worker for a test case.
With tied embeddings the output projection has separate storage.

For a one-layer classifier on Qwen3 or Metal Nemotron, the last prompt
position attends to every visible key and value. Earlier positions need no
query, output projection or feed-forward pass. The standard decoder handles
deeper classifiers and sliding-window CUDA attention.

New classifier runs also show a **CPU baseline**. It uses each learned numeric
split, including category thresholds, and predicts the most frequent training
label in each group. Ties use lexical order. It uses no hidden states at
prediction time. The reported CPU time covers all in-memory predictions on
the same held-out inputs, excluding fitting, networking and queueing. If this
baseline matches a model, try a harder independent test before paying for a GPU.

Results show `classifier_layers`, `total_layers` and `label_count` (the
number of distinct output tokens across the study). Report the parent model
and the fraction actually executed. A one-layer classifier cannot demonstrate
full-model cost or text quality. Recheck each domain on unseen data. Compare
with a CPU classifier trained on the same quantities since the learned
thresholds alone can sometimes explain every decision. The setting applies
only to this local benchmark. It leaves live endpoints and prepared AWS jobs
unchanged.

### Share one GPU between tasks

For a local study with two to eight binary tasks, install a `tasks` map in
place of `numeric` and set `max_tokens` to 1. Each value uses the same
numeric specification as a single task and requires `single_token: true`.
For example, given previously prepared fit files, use

```python
manifest["max_tokens"] = 1
manifest["tasks"] = {
    name: dict(
        fields=fields,
        labels=labels,
        single_token=True,
        learn_cutoffs=True,
        sha256=digest(folder / f"calibration-{name}.jsonl"),
    )
    for name, fields, labels in [
        ("release", ["Stock", "Order"], ["hold", "ship"]),
        ("quote", ["Price", "Cost"], ["no", "yes"]),
    ]
}
```

The unlabeled prompt file adds a task name per row. For example, use
`{"id":"r1","task":"release","input":"Stock 6 | Order 4"}` and
`{"id":"q1","task":"quote","input":"Cost 82 | Price 90"}`. Supply the
actual task instruction as part of each input if required. The final line
contains the fields. The task name selects the correction and never enters
the tokenizer. Keep the answer file in its original format. Every task must
occur in the holdout. Give each task 16 or more fit rows in its own
`calibration-<task>.jsonl`, with up to 512 examples combined. Use distinct
IDs and distinct records across all splits and tasks. Each fit file needs
both labels. The worker checks every digest before fitting.

Choose **Compare repeated instructions** to compare the original and
calibrated outputs in both cache modes. One checkpoint serves the whole
batch. Each correction uses only its task's fit split and can change two
token scores per row. A token valid only for a different task counts as
invalid. Studio and the MCP `inference_study` tool expose `task_count`
and aggregate results. The API reports `worst_task_accuracy` as a fraction
from 0 to 1. Studio displays the lowest task accuracy across all repeats
as a percentage so that improvements on frequent tasks cannot hide a drop
on rare ones. Evaluate each task separately before rollout.
CPU distillation and SageMaker archives require separate studies.



### Learn a limit from examples

Set `manifest["numeric"]["learn_cutoffs"] = True` before saving the study to
fit thresholds outside −2 to 2. For example, a support queue may use elapsed
minutes minus paused minutes with different deadlines per tier. Supply
`fields=["Elapsed", "Paused"]`, `category="Tier"`, and independent examples
near each deadline, including exactly on the boundary. The worker searches
the same signed combinations of the fields and minimizes total weighted
Gini impurity across categories. It learns a separate integer threshold for
each category. With no category it fits a single threshold.

Tied quantities stay together. Each side needs at least four fit examples
per category. When several integer cutoffs give the same partition, the fit
prefers zero if possible, then the midpoint of the gap. A cutoff inferred
across a gap may miss rare cases. Check these on the held-out set. For a
known, fixed policy compare the model against implementing the rule directly.

The `inference_study` MCP tool reports `can_calibrate`, `category_calibration`,
`learn_cutoffs` and the paired
results. Calibrated rows include `fit_examples`, `fit_s` and `fit_usd`.
This setup cost is repeated for context on each fitted row. Count it once
per precision per run. Warm cost excludes loading and fitting. The fitted
parameters and training examples remain local. The separate SageMaker
sweep does not accept a local calibration split.


## Test a CPU classifier on a fixed decision

For a synthetic binary decision with stable structured inputs, a small tree can learn
from the calibrated model. Select **Compare numeric calibration** and **Train a CPU
classifier** in **Inference → Benchmarks**. The original model and calibrated model
still run on every test case. The classifier is an independent third measurement.
It cannot generate open-ended text. Selecting it never changes inference routing.

Install a disjoint `transfer.jsonl` with 16 to 512 synthetic inputs in the same format
as `prompts.jsonl`. Include only `id` and `input`, with no labels. Add the following
field to the numeric study before saving the manifest.

```python
manifest["transfer"] = dict(sha256=digest(folder / "transfer.jsonl"), categories=["QA"])
```

Declare all columns in every split. Use one to four integer fields and up to four
text categories, with at most 16 columns after one-hot encoding. Include each
category value in the transfer examples. The GPU labels the entire transfer set
once per precision. A missing, truncated or unknown label fails the run. Each
class needs at least three responses. The CPU tree fits those predictions only. The trainer also tests splitting
on a category first. It keeps such a tree only when it has fewer leaves or
the same number of leaves at less depth, with no additional training errors.
The operator grades the three paths against the same independent answers.
Compare accuracy and mistakes before considering any savings.

The local run API requires `calibrate: true` and `distill: true`. Read the
`students` array from the completed run or call MCP `inference_study` with its
`run_id`. Pass the run ID and the selected student's precision and digest to
`POST /v1/operator/inference-study/predict-student` or `predict_distilled_batch`.

```json
{
  "run_id": "<local run UUID>",
  "bits": 8,
  "sha256": "<student SHA-256>",
  "evidence_kind": "synthetic",
  "rows": [{"Stock": 120, "Reserved": 33, "Order": 89, "QA": "A"}]
}
```

After checking a case in Studio, open **Use this classifier in Python** for
a [batching example](decision-client.md) pinned to the same run.

Predictions preserve input order for 1 to 32 synthetic records. Unknown categories
or fields fail the entire request. The operator checks the current study and model
digest on every call. These trials make no business decisions or provider calls.
GPU labeling time is extra setup cost. The CPU per-case figure covers encoding and
tree scoring only. To price a service, measure the authenticated request path with
arrivals, idle time, network, capacity and setup amortization.

## Read the measurements

Each pass includes tokenization, planning, decoding, synchronization and text
conversion, after one warm-up. Accuracy requires exact text after trimming and
case folding, with a stop token. Truncations fail. False ship counts a predicted
`ship` on a reference `hold` in an order workload. Other domains should define
their own error costs. Warm dollars equal total measured seconds times the
reviewed hourly rate divided by 3,600. Normalize by total requests, correct
requests or combined input and generated tokens including stop tokens. Missing
prices remain blank. The per-case latency sample is time within the case's
batch. The table displays average pass median and worst pass p95. Queue wait,
provisioning, idle time, network overhead and the business cost of mistakes are
separate.

## Import a trusted SageMaker run

The isolated entry point is `efficiency/sagemaker.py`, installed as `train.py`
beside the `efficiency` module tree on the code channel. Run it in a pinned
Faraday training image with network isolation and a bounded lifetime. Supply
the verified base snapshot as the model channel, and the adapter, unlabeled
prompts, separate warm-up row and pinned `settings.json` as the data channel.
The program performs inference only. It does not load reference answers.
Verify the job identity, artifact origin, configuration digest, hardware and
billable time against the original approved job before importing.

```sh
python -m faraday_compute.efficiency.archive /private/study demo qwen3-4b \
  /private/job/settings.json /private/job/replay.json "$HOURLY_USD" "$BILLABLE_SECONDS"
```

Import verifies model, adapter, workload and output cap against the installed
study. The job amount uses AWS billable seconds at the supplied rate. It covers
the whole sweep including multiple precisions. It is neither a per-pass
estimate nor a reconciled invoice. Repeated imports of the same receipt fail.

## Launch an approved AWS sweep from Studio

Use this for a fixed, operator-reviewed benchmark on a SageMaker training
instance. It consumes a single approval. The local runner and hosted inference
deployment are independent. Studio can display several prepared runs for
different devices or checkpoints.

1. Reserve funds for the complete job in the workspace budget **before**
   staging. Include model and image transfer, startup and storage. The displayed
   reservation is operator supplied. AWS bills the account separately.
   Use a dedicated worker identity, a tightly scoped execution role and
   immutable input prefixes. Keep all launch files out of version control.
2. Prepare the three read-only input channels described above. The code
   channel needs `train.py` and `efficiency/{__init__,measure,plan,cuda,precision}.py`.
   In the data channel use `prompts.jsonl`, one disjoint `warm.jsonl` row,
   `adapter_config.json`, `adapter_model.safetensors` and `settings.json`.
   Settings has the snapshot's `base_sha256`, the study's `max_tokens` and a
   `digests` object mapping the other four data filenames to SHA-256 strings.
3. Install the exact settings file and `launch.json` under
   `STUDY/sagemaker/JOB/` on the private operator volume. JOB is a new,
   lowercase job name. Use an integer Unix expiry. The launch object contains
   `study` (manifest digest), `model`, `settings` (settings digest), `region`,
   `expires`, `hourly_usd`, `reserved_cents` and `request`. The last field is
   the complete administrator-reviewed CreateTrainingJob request. Never use
   user-supplied requests or secrets. Pin the image by digest, entrypoint
   to `["python", "/opt/ml/input/data/code/train.py"]`, isolation to true,
   a single G5, G6 or G6e instance up to 4xlarge, a volume up to 100 GiB,
   runtime up to 900 seconds and maximum pending time of 1,800 seconds.
   The worker role and infrastructure policy must permit that exact job.
4. Start a worker with access to this directory and its own AWS SDK identity.

```sh
python -m faraday_compute.efficiency.dispatch "$STUDY" "$TENANT" "$JOB" --wait
```

5. In **Inference → Benchmarks**, review the model, device, reservation and
   time limit under **Prepared AWS runs**. Choose **Run on AWS** and confirm.
   The browser sends only job name, launch digest and explicit approval to
   `POST /v1/operator/inference-study/sagemaker`. The server acknowledges
   the queue. The worker claims the exact plan, submits once, checks AWS
   status and imports the result. The local settings controls have no effect
   on this fixed cloud job. Only the AWS worker needs AWS credentials.

If submission is uncertain, use the same command with `--resume` to inspect
the original job. This path cannot launch a job. Reconcile the AWS bill,
retire the approval and clean staged data according to the retention policy.
For another paid run, create a new reviewed plan and budget reservation.
