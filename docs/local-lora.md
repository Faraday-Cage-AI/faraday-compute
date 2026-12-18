# Train Qwen3-4B on a Mac

Choose [your own label dataset](#train-on-a-reviewed-file) or start with the 150-order example.

## Built-in order example

In **Studio → Training → Runs**, open **View training examples**, then **Train and compare**.
The operator uses its own Apple GPU. You can leave the page and return without starting over.
A stop discards the partial run. No endpoint stays running.

## What the comparison tells you

The exercise fits a rank-8 adapter on 150 synthetic order decisions. It then reloads the
base, scores 48 separate orders, applies the saved adapter, and checks the same 48 orders
again. Both passes use the same greedy choice of `hold` or `release`. Neither receives
the expected answer. The operator computes the scores after the worker exits.

- **False releases** shows orders that should have been held.
- **Regressions** shows decisions the base got right that the adapter got wrong.
- **Fixed** shows the reverse. **All** includes unchanged decisions.
- **Save report** exports the recipe, digests, predictions, expected labels and timings.
  **Download adapter** saves the matching MLX safetensors file. Keep both before rerunning.
  The operator retains the last verified pair when a run fails or is stopped. A successful
  run replaces it. The adapter needs the same revision, quantization and LoRA layers
  described in the report. It does not contain the base weights.

This is a repeatable exercise with a known test set. Keep independent acceptance data for a
release decision. Latency measures one local generation at a time after loading, including
tokenization. The median and nearest-rank p95 exclude startup, training and HTTP.
Provider charges are zero. Local hardware and electricity still have costs.

## Operator setup

This feature is off by default. It runs only in the home workspace of an operator configured
for [local qualification](managed-runs.md). The standard managed CPU profile is unchanged.
Use an Apple silicon Mac with Metal and sufficient free memory. The exercise was checked on a
32 GB M1 Pro. Keep a trusted local copy of `Qwen/Qwen3-4B` at revision
`1cfa9a7208912126459214e8b04321603b3df60c` in the operator user's default Hugging Face cache.
The worker runs offline. It never fetches missing files or changes providers.

Install the same Faraday wheel in the operator and in a separate Python environment with MLX.
For a source checkout with the operator already installed, the following creates the worker.

```sh
uv venv --python 3.12 .venv-local-lora
uv pip install --python .venv-local-lora/bin/python -e . \
  'mlx==0.32.5' 'mlx-lm==0.32.2' 'transformers==5.27.1' 'tokenizers==0.23.3'
export FARADAY_LOCAL_LORA_PYTHON="$PWD/.venv-local-lora/bin/python"
faraday serve --host 127.0.0.1
```

Use a trusted absolute interpreter path. The operator strips inherited credentials, starts one
worker, and enforces a 10-minute deadline. The built-in example accepts only the two packaged order files. Model paths, shell
commands and cloud targets are outside this API.
Removing the environment variable and restarting disables the feature.

## API and MCP

1. Check `local_lora` on `GET /v1/managed-runs/catalog`. Use authenticated
   `GET /v1/local-lora` to read readiness, the recipe, the latest attempt and the last
   verified comparison. Reading starts no work.
2. To start, post a new UUID as `run_id`, the last attempt's UUID as `previous_id` (null
   initially), `recipe_sha256` from the preview and explicit `approved: true` to
   `POST /v1/local-lora`. On a conflict or uncertain response read status before proceeding.
3. Poll the same GET. Stop an active attempt with `POST /v1/local-lora/{run_id}/stop`.
   Download the verified file with `GET /v1/local-lora/{result_id}/adapter`.
4. With [workspace MCP](workspace-mcp.md), call `list_compute_targets` first. Keep the same
   target throughout. Check `training_catalog`, then call `quote_local_lora`. Show the
   preview and replacement notice. After approval, call `start_local_lora` with the quoted
   run ID and approval digest, `approved: true` and `max_hold_usd: "0.00"`. The MCP host
   must allow zero holds. Use `local_lora_status` for progress and scores. A confirmed
   `stop_local_lora` requires the run ID, `confirm_workspace` and approval. The status
   summary keeps individual orders and weights in Studio.

## Train on a reviewed file

To work on the same saved datasets from a trusted agent, see
[Private Studio MCP](workspace-mcp.md#connect-to-the-open-private-studio-on-a-mac).

For company examples, use a standalone home operator on a trusted Mac with the MLX
worker above. This is a separate opt-in. Use a private data directory, a fresh operator
token and no managed profile. Keep access to operator credentials and local storage
restricted to the people allowed to see the data and adapter.

```bash
export FARADAY_LOCAL_DATASET_LORA=true
export FARADAY_LOCAL_LORA_PYTHON="$PWD/.venv-local-lora/bin/python"
export FARADAY_DATA_DIR="$HOME/.faraday-private-labels"
umask 077
mkdir -p "$FARADAY_DATA_DIR"
faraday serve --host 127.0.0.1
```

1. In **Data → Upload and train**, choose a CSV, TSV, JSON or JSONL file. Map the
   input, approved answer and group. Use a common ID for related records. The group
   stays in one split. Check exclusions, remove private fields and approve both
   training and evaluation before saving. The checks cannot identify all sensitive data.
2. Choose **Save and build evals**. Inspect the split counts and **Label coverage**.
   The local card supports a single reviewed supervised dataset with exact-match
   labels. It needs 2–32 labels in training and at least twice as many training rows
   as labels. Limits are 300 training rows, 96 development cases, 384 UTF-8 bytes per
   input and 32 bytes per training label. Longer or unsupported data needs another
   workflow. The operator never samples silently to fit these limits.
   For internal codes, select **Train with label names** and enter a short,
   distinct name for every training label. For example, use Billing for B04
   and Shipping for S08. Both models choose between the names. Studio returns
   the original codes for grading and prediction. Your upload and splits stay
   unchanged. Use plain names of up to 32 UTF-8 bytes without private details.
3. **Train and compare** fits a rank-8 adapter. The number of epochs follows the
   training count alone, targeting roughly 100 updates within 2–6 epochs. A fixed
   seed and input-based ordering keep upload metadata out of the learning process.
   The worker receives training examples and unlabelled development inputs through
   an anonymous file descriptor. Only the operator grades them. Both models choose
   from the training labels. Unseen answers count as misses. No final test is scored.
4. Reopen the saved dataset from **Data → Datasets**. Review misses, fixes and
   regressions. After a successful rerun, **Previous run** compares the two
   adapters on the same development inputs. **Base model** compares the latest
   adapter with its untrained base using the same label vocabulary. The filters
   follow your selection. In standalone Studio, retraining keeps the model
   you already use. The new model is available for review and file checks.
   A failed or stopped attempt leaves both models intact.
   Treat the adapter as sensitive. Exported reports include development inputs
   and labels. Check coverage and errors before considering any deployment.
5. **Try a new input** compares the base and current adapter on a fresh example.
   Select **One per line** to compare up to eight approved inputs in one model load.
   Blank lines are skipped in this mode. Leave it off for a single multiline prompt.
   Studio shows each result in input order and marks changed decisions. Clear the
   text and results with **Clear**. The workspace saves neither. These predictions
   have no reference answers and do not change the development score.
6. For inputs with reviewed answers, use **Test a new file**. Choose a CSV, TSV,
   JSON array or JSONL with 1–64 new cases. Check the input and expected label
   columns. Use the original codes even when training used descriptive names.
   Extra columns stay in the browser. A bad row blocks the entire request.
7. With two models, select **Compare on … cases**. Studio scores both models
   together and shows what changed from the earlier version to the new one.
   Open **Regressions** and **Filter decisions** by label. Select **Base model**
   to compare the new adapter with its untrained baseline. You can save each
   version’s scores separately. Both files show the same total time.
   Predictions keep using the current model until you approve a switch.

   When cases need different labels, Studio flags a model that gives the same
   answer every time. It also flags a set with no valid answers. **Review misses**
   clears any label filter and shows the latest model’s mistakes across the
   full set. This check uses the existing predictions and runs no inference.

   With a single model, or if you uncheck the comparison, use **Score** and
   **Save scores**. You can load a different run’s JSON in **Compare with saved
   scores**. The browser checks the dataset, ordered input/answer digest, run IDs,
   counts and predicted labels. Files are editable and unsigned. Only compare
   files whose source you trust. When **Score the same … cases** is available,
   Studio reuses the last scores from this view and only runs the latest check.

   A scores file includes identifiers, a digest of the cases, predicted labels
   and timings. It omits request text and the expected column. Treat the file
   as sensitive. **Clear file** removes the local preview and results.
   These checks never modify training data or replace the development report.
   Choose independent cases. Matching normalized inputs are blocked across
   training, development and reserved test splits. Rephrased inputs and related
   business records still need your review.

Each request loads the model once, runs the base on each input in its own context,
repeats the same inputs for each selected adapter and exits. Total time includes
startup. For **Try a new input**, a single input shows generation time. With multiple
inputs, each label time includes the wait from the start of its base or adapter pass.
The base runs first and may incur extra warmup. Average time per input divides
total time by the number of inputs.
All answers return together. Use a separate benchmark for sustained serving.

The fixed example keeps its own history. A local-qualification profile can opt into
dataset trials for synthetic rows only. It still refuses company uploads and custom
predictions. These routes are unavailable to viewers, child workspaces and managed
cloud targets. GPU jobs within the installation share an exclusive lease. The
training worker exits within 10 minutes and a prediction has a 60-second deadline.

### Calculate order balance

In standalone Private Studio, open a reviewed dataset with four fields per
input. Select **Calculate order balance** before **Train and compare**. This
keeps all four values and adds the signed quantity left after reservations
and the order. QA stays independent. The adapter learns which label to use
from your examples. No shipping rule runs during prediction.

For example, `{"Stock":40,"Reserved":9,"Order":31,"QA":"B"}` and
`QA B | Stock 40 | Order 31 | Reserved 9` produce this exact model input.

```text
Order 31 | Reserved 9 | Stock 40
QA B | Balance +0
```

Use one JSON object or a pipe-separated row per example. Field names are
case insensitive. Quantities are unsigned integers or strings of one to
nine digits. QA is one uppercase A–Z letter. Extra fields, instructions or
supplied balances are refused. Only the exact legacy order instruction in
`local_lora.orders.HEADER` is also recognized. Reordering fields and padding
quantities do not make a new order. Resolve equivalent rows before training.

For the dataset API, check `can_calculate_balance`, then send
`{"order_balance":true}` to `/preview`. Confirm `recipe.order_balance` is
`"v1"` and use the same flag and that recipe hash when starting the trial.
Omit the flag in both requests to train on original text. The dataset,
split and review rows remain unchanged. The base model sees the same
formatted inputs as its adapter. Each adapter keeps its own format during
paired evaluation, selection and rollback. For a standalone exported
adapter trained with this option, apply `local_lora.orders.format_order`
to each raw input before inference.

Reports count predictions of either `ship` or `release` on a `hold` example
under **False releases**. Studio flags orders with a QA grade absent from
that adapter’s training rows, including its additional examples. Check the
decision by hand before using it. Predictions and scores always include
these orders, even if the model answers every unfamiliar grade incorrectly.
Added examples contribute only dataset-specific grade hashes to this check.
The small grade alphabet makes those hashes guessable, so keep the local
run directory private. Always check new orders before replacing a model.
If a company already has an exact shipping policy, a direct policy check can
serve as a simple baseline without a GPU.

### Improve a label with new examples

On a standalone Mac, open a completed dataset and score an independent file.
Choose **Add examples for** the label with the most misses, or open **Add
training examples** to choose another label. The shortcut selects a label only.
It never copies a failed evaluation input into the training form.

- Import CSV, TSV, JSON or JSONL with `prompt` and `label` columns, or enter one
  new request per line. Context is optional. Two contexts and three requests
  produce six combinations. Keep a row only if the label is right for the whole
  request. For example, a repair can be complete when someone asks about pickup.
- Review the staged rows. **Save examples** downloads their text as JSON. Keep
  that file private if you want to repeat the experiment. Approve the examples
  and select **Train with examples**. Export the current adapter and report first
  if you need to keep them. Each fit starts from the base weights.
- Stay in this view and select **Score the same cases** after training. Studio
  reuses the selected inputs and expected labels in memory and compares the
  last two scores. Clear the file or close the view to discard it. The app
  never automatically runs another evaluation. For another session, use the
  original evaluation file and a trusted saved score file.
- Inspect fixes and regressions. Treat a file that informed changes as a
  development check. Reserve a separate, independently collected set for the
  next decision. Leave the original final tests untouched.

The operator rejects normalized duplicate inputs within the extra rows and
matches against any existing split. Studio also checks the last scored file
in the open view. The operator has no archive of earlier evaluation files.
Check for paraphrases and shared business records yourself. An observation
from an evaluation is a reason to collect new examples, never a training row.

### Choose the model for predictions

The first completed run becomes current. On your next run, compare the two
development scores in **Choose a model**. **Test a new file** checks both
models by default. **Try a new input** uses the current model. You can download either
adapter. The development report always describes the most recent training run.

1. Choose **Review switch**. Check the cases that the new model would get
   wrong after the current model got them right. A higher overall score can
   still hide a costly new error.
2. If you accept those changes, acknowledge the regressions and choose **Use
   new model**. This changes local predictions for this dataset only. There
   is no training job or cloud deployment.
3. Choose **Review rollback** and **Restore earlier model** to switch back.
   Switching back can also cause regressions. Check them before confirming.
4. Before training again, save the inactive adapter if you need it. Confirm
   which copy to replace. Only a successful run removes the inactive adapter.
   The current model remains in use and becomes the reference for the new run.

The operator stores up to two adapters, their label mappings, training input
fingerprints and decision indices. The binding also covers the development
decisions and adapter hashes. Treat both copies as sensitive. Older runs with
only a previous score have no previous weights to restore.

### Dataset routes

Use the operator's authenticated `/v1/local-lora/datasets/{dataset_id}` as the
prefix. GET previews a saved dataset and reads progress. Compare `recipe.audit_sha256`
with the evaluation's `dev_sha256`. POST the same approval fields as the built-in
example using the returned recipe digest and previous attempt ID. Append
`/{run_id}/stop` to stop a running trial or `/{run_id}/adapter` to download either
verified export. Add `?summary_only=true` to the dataset status, preview, start,
select or stop route to exclude individual rows, label values and predictions.

#### Keep the current adapter during retraining

On a standalone dataset with a completed run, copy `review.sha256` into
`compare_to` on the start request. If `review.alternative_id` is present,
show it before approval and include it as `replace_id`. Studio and MCP do
this by default. With just one saved model, older direct API clients that
omit both fields still replace the only export. Both fields are required
once a pair exists. Refresh the preview if either model or selection changes.

`result_id` and `result` describe the newest completed training run.
`review.active_id` identifies the adapter for predictions. When it differs
from `result_id`, use `result.previous` and `earlier_names` for that adapter.
To change the selection, POST to `/{review.alternative_id}/select` with
`approved: true`, `review_sha256` set to the latest `review.sha256`, and
`regressions` set to the number of development cases that would become
incorrect. Use `result.previous.regressions` to switch to the new model
and `result.previous.fixed` to restore the earlier one. Check the returned
`review.active_id`. Approval expires on every switch, including a round trip.

#### Use names for labels

In a standalone workspace, POST `/preview` with the complete training vocabulary.

```json
{
  "label_names": [
    { "label": "B04", "name": "Billing" },
    { "label": "R17", "name": "Repairs" },
    { "label": "S08", "name": "Shipping" }
  ]
}
```

This only previews the recipe. Include the same `label_names` in the start body
with the preview's `recipe_sha256`. The approval binds each label to its name.
Omit names on start to use the original labels after previewing with
`{"label_names": null}`. A GET returns the active mapping during training and the
verified mapping once idle. Save the report with the adapter. A separate runtime
needs that mapping to turn generated names back into codes. The mapping is
specific to this local trial and does not modify managed training jobs.

The JSON report includes both comparisons when available. `result.previous`
on the API contains the previous run's ID, score, hashes, fixes and regressions.
In each row, `previous` and `previous_ms` refer to that run. Only the current
model can serve new predictions. Summary responses omit all raw rows,
codes and names.

#### Add examples to one run

For a standalone reviewed dataset, POST to `/preview` with the original codes
and optional label mapping. Use `null` for the original vocabulary.

```json
{
  "label_names": null,
  "examples": [
    {"prompt": "The service is finished. Can our driver collect it on Friday?", "label": "S08"},
    {"prompt": "The replacement works. Please send an itemized receipt.", "label": "B04"}
  ]
}
```

Pass the same fields to the start request alongside the approved recipe hash,
run ID and previous attempt ID. Supply 1–64 new examples with existing labels,
at most 300 training rows in total. The recipe covers the ordered examples,
the original training rows, label mapping and development split. Extra rows
can change the training step count. They never change the saved dataset or
its development and test splits.

A run with additions includes `recipe.added_examples` with the count, hash of
ordered input and mapped-label pairs, and a verification digest. The operator
keeps prompt fingerprints and label indices with the local run history to
verify the adapter and reject its training inputs on subsequent comparisons.
Treat fingerprints, adapters and exports as sensitive. Extra text goes to the
worker through a temporary file and stays out of history and the score report.
The next preview starts with the original data. To drop previous additions,
preview without `examples` and use that new recipe digest at start.

#### Predict

When `can_predict` is true, POST `/{review.active_id}/predict` with `approved: true`,
`prompt` and the selected model's `adapter_sha256`. Use only inputs you have permission
to process locally. This reads the saved adapter and cannot launch a training job.

Pass a string for the existing single response with `base` and `tuned`, or send
a list of 2–8 strings in the same `prompt` field. For example, set
`"prompt": ["Please credit our extra charge.", "Can the truck arrive on Friday?"]`.
The worker batches the list once per model pass and returns `predictions` in input
order, each with `base` and `tuned`. Each `ms` includes waiting within that pass.
The shared `seconds` covers the whole comparison. All inputs must pass the same
384-byte, privacy and saved-split checks before the worker starts. Normalized
duplicates and incomplete results fail the full request. All inputs share the
same 60-second worker deadline.

On HTTP 409, `X-Faraday-Local-Worker: busy` means another worker holds the
local GPU. Wait for it to finish. A `prediction_timeout` means the worker
hit its deadline and stopped. Check `local_lora_status`, keep the same
adapter and review a smaller batch before trying again. Neither condition
automatically repeats a request. MCP recognizes only these fixed hints on
local LoRA routes and never forwards the operator error body.

#### Score a file of new cases

With `can_predict` true, POST `/{run_id}/evaluate` under the dataset prefix.
Either verified model can score a file. Use that run's hash for `adapter_sha256`.
The operator checks for training overlap with both models. An example body follows.

```json
{
  "approved": true,
  "adapter_sha256": "<adapter SHA-256>",
  "cases": [
    {"prompt": "Can you move the delivery to Friday?", "expected": "S08"},
    {"prompt": "Could you correct the duplicate charge?", "expected": "B04"}
  ]
}
```

Each input follows the same privacy, uniqueness and size checks as prediction.
Every expected answer must be a training label. The operator holds the answer
key in memory. MLX receives the prompts, training vocabulary and adapter
identity. It makes a base pass, applies LoRA and repeats the batch in the
same worker. Both passes share the 60-second limit. Use a smaller file if
long inputs time out. No partial results or automatic retries are returned.

For file evaluations on the local Qwen3 worker, when all labels use one token,
the model can score the choices directly at the last prompt position. Only
a stop token is legal afterward. The worker uses the same allowed labels and
tie order as constrained decoding. Longer labels, shared label prefixes and
unsupported model configurations keep the existing decoder. Timing includes
the wait for other examples in the same group. Small numerical differences
between batch shapes can affect very close scores.

The response contains the dataset, run and adapter IDs, `seconds`, `retained`,
`provider_requests`, `cases_sha256`, ordered `predictions` and `scores`
(`base_correct`, `tuned_correct`, `fixed`, `regressions`). The digest covers
the ordered array of trimmed `[prompt, expected]` pairs encoded as compact
UTF-8 JSON. A missing prediction counts as an error. Incomplete batches fail.

When `review.alternative_id` is present, use the latest `result_id` and its
adapter hash, and add `"compare_to": "<review.sha256>"` to the same POST.
The operator verifies both runs before and after scoring, including the active
selection. The response has `review_sha256` and two complete evaluation
receipts, `earlier` and `latest`. Both cover the same cases. Count `seconds`
once for the whole request. Each receipt's `scores` compares its own base and
adapter. For changes between adapters, compare their `tuned` labels in order.

One worker loads the base weights once. It shares the base pass only for identical
label vocabularies. Otherwise it runs a base pass for each vocabulary before
loading either adapter. Each set of indices is decoded with that run’s own
mapping. Both models share the deadline. A failed check discards both results.

In a scored batch, each `ms` measures elapsed time from the start of that
model's pass to that answer's completion, including waiting in the batch.
P50 and P95 summarize those finish times. Total seconds include startup and
all passes. Dividing the total by the case count gives amortized time per
case. Measure single-input latency with one string in `/predict`.
