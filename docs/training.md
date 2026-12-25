# Post-training

Start with a [learning draft](learning-drafts.md) to save your method, data version
and model choice before configuring infrastructure. The same revision can later
become one unapproved, budgeted compute job plan through Studio, the API or CLI.

The first adapter uses [TRL](https://github.com/huggingface/trl) and
[PEFT](https://github.com/huggingface/peft). SFT, DPO, reward-model training, learned-reward GRPO
and recorded-workflow SFT/GRPO run with LoRA. Successful runs export adapter weights, merged
weights, tokenizer files and a JSON training report. Workflow GRPO without reward contrast exports
only a diagnostic report and exits unsuccessfully.
Reward outputs are scalar classifiers, not serving language models. The training image reads local
model/data artifacts and has no workload network access.

## Data formats

SFT uses explicit prompt/completion text. Completion tokens receive the training loss:

```json
{"prompt":"Classify sentiment: It works well.\nAnswer:","completion":"positive"}
```

DPO and reward-model training use a prompt and a meaningful preference pair:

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
# Prepare foundation and storage, then review/approve/apply as in customer-cluster.md.
```

One GPU is requested per training Job. Hyperparameters and LoRA rank are bounded in the spec.
Submitting training also requires an approved `compute_budget`:

```yaml
compute_budget:
  gpu_hourly_usd: 2   # Example only: replace with your actual quoted GPU rate.
  max_compute_usd: 4
  price_ref: "Your approved quote"
timeout_seconds: 7200
```

The plan rejects a GPU-rate × deadline estimate above the ceiling. A draft may omit this until
the setup is chosen, but it cannot be submitted without a budget. Older approved training plans
without budgets must be recreated and approved. This is a gate on declared job compute estimates,
not a cloud billing cap: storage, idle nodes, termination delays, taxes and other infrastructure
charges require provider-side budgets and lifecycle controls. Full operating-cost comparisons
belong in the [decision workbench](model-decisions.md).
The fixed seed improves reproducibility but does not promise bitwise GPU determinism.
Numerical behavior, model architecture compatibility, memory footprint, and CUDA support
must be qualified on the selected hardware. A model can need more memory than available even
with LoRA; no universal model-size-to-GPU guarantee is made.

## Outputs and serving

Each run writes to `/outputs/PLAN_ID/`:

- `adapter/`: PEFT adapter artifacts. New exports omit the worker's local base path
  from the adapter config and model card. For a managed run, verify the local base
  snapshot against `binding.base_model_sha256` in the manifest, then load the adapter
  on that explicit base with `PeftModel.from_pretrained`. Existing exports keep their
  original bytes. A reviewed SageMaker adapter may contain the fixed label
  `/opt/ml/input/data/model` from an older worker. Faraday never resolves that
  label. Review uses the saved run’s explicit base. Import checks the complete
  local base and both files against the approved checkpoint digest. Other
  non-null base paths and model names still fail the layout check.
- `merged/`: merged model and tokenizer files for serving.
- `training-report.json`: method, dataset hash, row count, steps, training loss and explicit status.
  Exported models have `completed_pending_evaluation`, not a quality or deployment approval.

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
steps for SFT, DPO, reward training and learned-reward GRPO, and verify exported artifacts.
The GRPO test loads the reward checkpoint exported by the reward-training test. It is labeled
`synthetic_reward_rl`, not human-feedback training. Tests do not download a pretrained model
or validate customer model quality, GPU execution, or the training Docker image.

## SFT, preferences and RLHF

Choose the least expensive method that addresses a measured failure:

| Method | Input | Result |
| --- | --- | --- |
| `sft` | Prompt and reviewed completion | Language-model adapter and merged model |
| `sft_env` | Reviewed training-only workflow package | Native tool-call and final-answer supervision |
| `dpo` | Prompt, preferred and rejected answer | Preference-tuned language model; no reward model |
| `reward` | Prompt, preferred and rejected answer | Scalar reward classifier and provenance manifest |
| `grpo` | Training-only prompts and a verified reward model | Language model optimized against learned rewards |
| `grpo_env` | Reviewed training-only workflow package | Language model optimized against recorded task rewards |

For a reward plan, set `feedback_origin: human` only for reviewed human preferences and provide
`feedback_ref` linking the review record. Use `synthetic` for generated labels and test fixtures.
These are explicit operator declarations, not proof that a human performed the review.
The reward export includes `merged/reward-manifest.json`, hashing every model/tokenizer file,
the preference dataset hash and feedback provenance. The report gives its `reward_model_sha256`.

For GRPO, stage that complete reward directory on `reward_model_pvc`, set `reward_model_path`
under `/rewards/`, and set `reward_model_sha256` to the manifest hash. The runtime rejects changed,
extra or symlinked reward files before loading. The reward PVC mounts read-only. Use the SFT
model as the policy base where appropriate. Prompt-only data has this format:

```json
{"prompt":"Review this new training example.\nAnswer:"}
```

Dataset builds export `train.rl.jsonl` from the training split only. Existing datasets can be
rebuilt to add this file; dev/test labels never enter it. `max_completion_length` plus each
tokenized prompt must fit `max_length`. Effective batch size (`batch_size * gradient_accumulation_steps`)
must divide evenly by `num_generations` (default 2). A positive `kl_beta` (default 0.04) constrains
policy drift. The first adapter requires matching policy/reward vocabularies and compatible context
lengths, and uses the same prepared text formatting. It does not provide arbitrary Python reward
execution or distributed rollout workers. Recorded workflow tasks use the separate `grpo_env` adapter.

GRPO reports `learning_kind: rlhf` only when the verified reward manifest declares human feedback;
otherwise it reports `synthetic_reward_rl`. Never use training loss or that label as proof of improvement.
Evaluate independent preference accuracy for the reward model and frozen task evals for the policy,
inspect reward hacking, then use the existing release gate. GPU memory must fit the policy, reward
model and optimization state. This is a single-GPU starter adapter, not a distributed RL service.

We use [TRL 1.19 GRPO](https://huggingface.co/docs/trl/v1.19.0/grpo_trainer) and
[RewardTrainer](https://huggingface.co/docs/trl/v1.19.0/reward_trainer). GRPO avoids a separate critic;
the actual memory/cost tradeoff still requires measurement. PPO is not implemented by this adapter.

## Workflow RL

See [workflow environments](workflow-environments.md) for reviewed traffic/tool imports,
reference checks, budgeted comparisons and the TRL environment adapter. Its deterministic task
rewards are labeled `verifiable_reward_rl`, separately from learned human-feedback rewards.
Run `uv run --extra training pytest tests/test_environments.py -q` to include its real tiny CPU smoke test.

Start with **Teach this workflow** in Studio (`method: sft_env`) when the base model cannot use the
workflow protocol. It consumes the same reviewed `train.grpo.jsonl` package as workflow RL, so existing
environments need no rebuild. Each recorded action and final answer becomes a separate next-call
example. Instructions, prior actions and tool observations are masked out of the loss; future results
never appear in the prompt. The model learns native `act` calls with the same prompt, schema and
resolved chat template as RL. Unsupported templates and examples over `max_length` fail before model
weights load; no examples are silently truncated. Plain `sft` remains answer/text training.

Workflow RL records training-only rollout counts and reward contrast **within each task's generation
group**. If every group has identical rewards (including all-zero or all-one rewards), GRPO has no
task-reward advantage signal. The run writes `status: no_reward_signal`, `exported: false` and counts
to `training-report.json`, exits with code 2 and does not create `adapter/` or `merged/`. Review baseline
tool use, task coverage and token limits; use workflow SFT for protocol failures. If all sampled
rollouts already pass, the base may be sufficient. Do not just increase the paid run budget.

This gate checks whether reward contrast was observed, not whether gradients improved a model. It is
currently specific to workflow GRPO in the single-process adapter. A successful SFT/RL export still
needs an unchanged held-out comparison. See the [pretrained local check](native-tool-qualification.md)
for a reproducible synthetic check that does not require cloud setup.
