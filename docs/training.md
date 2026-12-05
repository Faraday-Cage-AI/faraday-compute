# Post-training

The first adapter uses [TRL](https://github.com/huggingface/trl) and
[PEFT](https://github.com/huggingface/peft). SFT and DPO run with LoRA and export adapter weights,
merged model weights, tokenizer files, and a JSON training report. The training image reads local
model/data artifacts and has no workload network access.

## Data formats

SFT uses explicit prompt/completion text. Completion tokens receive the training loss:

```json
{"prompt":"Classify sentiment: It works well.\nAnswer:","completion":"positive"}
```

DPO uses a prompt and a meaningful preference pair:

```json
{"prompt":"Classify sentiment: It broke.\nAnswer:","chosen":"negative","rejected":"positive"}
```

These are plain-text formats. Prepare the model's intended prompt/chat formatting deliberately;
the adapter does not guess chat templates or convert arbitrary logs into supervision. Keep held-out
eval cases separate and review labels before training. Examples in this repository are tiny,
synthetic smoke-test material, not an adequate training corpus.

```bash
uv run faraday dataset-check examples/datasets/train.jsonl --kind sft
uv run faraday dataset-check examples/datasets/preferences.jsonl --kind dpo
uv run faraday leakage-check examples/datasets/train.jsonl examples/datasets/sentiment.jsonl
uv run faraday feedback-prepare examples/datasets/feedback.jsonl reviewed-feedback.jsonl
```

Feedback export accepts only rows with `approved: true` and a nonempty `corrected_output`.
It never overwrites an existing output file. Reconcile feedback into a versioned training set
and rerun leakage checks before creating a new training plan.

## Build the training worker

The build environment needs network access to install the locked dependencies. Runtime jobs do not.

```bash
docker build -f deploy/training.Dockerfile -t YOUR_PRIVATE_REGISTRY/faraday-training:0.1.0 .
docker push YOUR_PRIVATE_REGISTRY/faraday-training:0.1.0
```

These are operator-run publishing commands, not something the initial setup has executed.
Resolve the pushed image's immutable digest. Copy `examples/training.yaml.template` to a local
file and replace `TRAINING_IMAGE_WITH_SHA256_DIGEST` with that digest reference. Set the base
model, dataset hash, PVC names, training method, resource budget and deadline.

The template is intentionally invalid until an actual training image is supplied. Do not replace
it with the Python eval image: that image lacks the training dependencies and package.

```bash
uv run faraday plan YOUR_TRAINING_SPEC.yaml > training-plan.json
# Prepare foundation and the three PVCs, then review/approve/apply as in customer-cluster.md.
```

One GPU is requested per training Job. Hyperparameters and LoRA rank are bounded in the spec.
The fixed seed improves reproducibility but does not promise bitwise GPU determinism.
SFT/DPO numerical behavior, model architecture compatibility, memory footprint, and CUDA support
must be qualified on the selected hardware. A model can need more memory than available even
with LoRA; no universal model-size-to-GPU guarantee is made.

## Outputs and serving

Each run writes to `/outputs/PLAN_ID/`:

- `adapter/`: PEFT adapter artifacts.
- `merged/`: merged model and tokenizer files for serving.
- `training-report.json`: method, dataset hash, row count, steps and training loss.

An existing nonempty run directory causes failure rather than silent overwrite. Preserve outputs
before deleting the run namespace. Copy or restore the selected merged model into the serving
plan's PVC and set `model_path` accordingly. Train loss is not release quality: deploy a candidate,
run held-out evals, and compare it with a baseline.

## Local verification

```bash
uv sync --locked --extra training --dev
uv run --extra training pytest tests/test_data_training.py -q
```

The smoke tests create a random tiny GPT-2 model and tokenizer locally, run two real CPU training
steps for both SFT and DPO, and verify exported artifacts. They do not download a pretrained model
or validate customer model quality, GPU execution, or the training Docker image.
