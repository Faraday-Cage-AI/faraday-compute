# Fresh LoRA quality qualification

Per Datta, Compute build chat, 12 December 2026 UTC: fix the observed LoRA
regression and evaluate on a fresh held-out set. This is a bounded synthetic
experiment, separate from managed training and hosting qualification.

The [completed 12 December experiment](managed-cloud-proof-2026-12-12.md#fresh-4b-quality-experiment)
passed: Qwen3-4B improved from 87/96 to 96/96 on the new final test. All cases and
timings are in the [result receipt](validation/aws-lora-quality-2026-12-12.json).
That final test is now used evidence, not an untouched set for future selection.

The earlier 20-step maintenance-triage recipes scored 3/12 for Qwen3-4B and
4/12 for Qwen3-8B, versus their base models at 8/12 and 11/12. The 4B candidate
answered `WAIT_FOR_PARTS` on all 12 cases; the 8B candidate did so on 11.
The 35 training examples contained 17 READY, 13 WAIT_FOR_PARTS and 5 SAFETY_HOLD.
These observations establish label collapse and imbalance, not a proven cause.
Those inspected test cases are retired from model selection.

`scripts/lora_quality_pilot.py prepare DIRECTORY` freezes a new deterministic
dataset and writes its protocol and SHA-256 hashes. It refuses to overwrite
an existing experiment. There are 192 training examples, 48 development cases
and 96 final-test cases, equally divided across the three labels. Feature
combinations and work-order IDs do not overlap across partitions; identifiers
do not encode answers. Part requirements exclude the earlier pilot's range.
Only synthetic records are used.

The fixed candidate uses SFT with rank-8 LoRA, 48 optimizer steps, learning rate
0.00005 and effective batch size 4. Training and evaluation use the same
non-thinking chat template. Evaluation uses greedy generation, a 16-token
output cap and exact labels with completed generation. Truncation is not a
correct answer, and responses are not rewritten to remove unwanted content.

Before any test evaluation, the candidate must match or beat the base model
both overall and on every label in development, with at least 90% accuracy
in each group. Only then are base and candidate evaluated on the fresh test.
Test acceptance requires non-regression and at least 95% accuracy overall and
on each label. A failed development gate leaves the final test unused. A failed
final gate rejects the candidate; do not tune and reuse that test for acceptance.

The worker requires externally pinned model and protocol hashes, no AWS
credentials, one CUDA device, an isolated non-root process, private compiler
caches and an 840-second alarm. It saves stages, outputs, timing, adapter
binding and nonzero LoRA-weight checks under `qualification.json`. Run it in
the pinned training image with SageMaker network isolation and independent
deadline cleanup. This script does not create cloud resources, reserve money,
register a production release or automatically promote a candidate.

Reserve the entire paid experiment before launch against the **shared** pilot
ceiling, including failed attempts and cleanup. Keep model-only generation
timing separate from hosted API latency. SageMaker billable seconds and an
estimated hourly cost do not establish a reconciled invoice. Frontier results
must use the same cases and bounds and must be identified as not run until
actual provider requests have been recorded. A small synthetic score does not
establish enterprise quality or a general price/speed advantage.

## Synthetic shipment decisions

Run `python scripts/order_posttraining.py prepare orders --seed 71532` to create
a separate offline study. A previous run can supply a JSON array of previously
used order quantities via `--exclude quantities.json`. Reusing a seed and the
same exclusions reproduces the split. Generate a new test set for each new
round of model selection.

Each example gives the model the four raw fields in a shuffled order. The
model has to subtract reservations, check the order quantity and honor the QA
grade. One field changes within each pair. This catches a model that appears
accurate by checking QA alone.

- Use `orders/worker/train.jsonl` for supervised tuning. Each of the 6,144
  examples has an `input` and an `expected` label.
- Choose the checkpoint using the 384 cases in `orders/worker/dev.jsonl`.
- Pass only the input text of each blind case to each model. Use
  `orders/worker/raw.jsonl` for the primary 64 cases and
  `orders/worker/stress.jsonl` for 512 additional cases. Keep both answer
  files outside the model worker. Record the input hashes from the manifest.
- Save one JSONL row per distinct case with `id`, `text` and `finish`. Use
  `stop` only for successful completion. Run
  `python scripts/order_posttraining.py score orders/raw-answers.json predictions.jsonl`.
  Use the corresponding stress answer file for that split.

Accuracy counts exact labels after trimming whitespace and folding case.
The report also breaks out false releases, missed shipments, invalid replies,
and the number of order quantities for which every variation was right.
Replaying an order for timing does not increase the number of test examples.
These commands generate and score files locally without starting any jobs.

### Try the same order format in Studio

Open **Data → Upload and train** and choose `orders/studio-orders.jsonl` from
`prepare`. It contains 512 examples from the training split and fits the
1,000-row import limit. Studio detects `input`, `expected` and `group`. All
four versions of one order quantity share a group, so Studio can split the
sample without putting related cases on opposite sides. Review the 128 groups
before saving. Keep the original blind tests separate for the offline comparison.

### Add practice cases from development mistakes

Use a newly prepared experiment. Send only the input text from
`orders/dev-inputs.jsonl` to the selected model. Copy
`orders/dev-receipt-template.json` to `dev-run.json` and fill in `model` and
one prediction with `id`, `text` and `finish` for each of the 384 orders.
Leave the hashes and `mode` unchanged.

```bash
python scripts/order_posttraining.py practice orders dev-run.json practice --studio
```

Each mistake produces two fresh orders with opposite decisions. A missed
reservation can yield 110 in stock, 100 requested and 10 reserved (ship)
versus 11 reserved (hold). Other pairs change QA or stock. A changed
experiment, incomplete coverage, invalid reply or a run without mistakes
produces no training file. Keep the original receipt for review.

- Review `practice/additional.jsonl` before adding it to a **copy** of
  `worker/train.jsonl`. Keep the original experiment intact. The report
  `practice/practice.json` records counts and hashes.
- With Faraday installed, `--studio` also creates `practice/studio-orders.jsonl`.
  This upload includes the original 512-row sample and up to 244 new
  pairs. Keep all rows and use the suggested group mapping so the extra
  cases land only in training. Check the split before starting a job.
- Use `--exclude practice/retired-quantities.json` on the next `prepare`
  to retire all current splits, new pairs and previous exclusions.

This is a local data preparation step. The receipt identifies the declared
model and inputs. It cannot prove what a provider actually saw. Only an
independent blind comparison can establish whether the extra cases helped.

### Compare raw order decisions before release

Use `scripts/order_posttraining.py prepare` with a fresh seed and the agreed
`--min-raw-correct N` out of 64. Without a threshold, the audit still reports
scores and blocks the candidate. Keep the manifest and its receipt template
with the evaluator. Give each model the same blind `worker/raw.jsonl`. Keep
runs with an inventory balance, restricted answers or the optional inventory
check in a separate experiment.

For each run, copy `raw-receipt-template.json` at preparation time. Fill in
a distinct `model` name, a decimal string for `cost_usd` covering all attempts
on this split, and a `predictions` array with the same `id`, `text` and `finish`
fields as the scorer. Use the same cost basis across runs. Use an empty text
and an error finish for a failed request. Keep the original hashes and include
each order once.

```bash
python scripts/order_posttraining.py audit orders base.json tuned.json comparison.json
```

The first two files are the base and candidate. Extra comparisons are optional.
The report shows correct decisions, cost per correct decision, false releases,
false holds (`missed_ship`) and invalid answers. Each breakdown counts the same
orders by QA grade, stock boundary or whether reservations caused a shortage.
With zero correct decisions, cost per correct decision is undefined (`null`).

Exit 1 means the candidate missed the threshold, has no threshold, failed to
beat the majority baseline, regressed against the base, released an unsafe
order or gave an invalid reply. Exit 2 means the evidence could not be graded.
Exit 0 passes this offline check only. The command never changes deployment.
It verifies file hashes and coverage. It relies on the operator for accurate
run costs, model identity, input mode and a fresh evaluation set.
