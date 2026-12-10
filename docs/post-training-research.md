# Open-source post-training stack

Reviewed December 4, 2026. Sources are the maintainers' repositories and documentation.
Versions below are the latest GitHub releases observed during this review, not a compatibility
matrix or a recommendation to upgrade every component together.

## Recommended foundation

Use **TRL + PEFT** for the initial training backend, **vLLM** for private serving, and a small
task evaluation runner for customer-specific acceptance tests. Keep the training adapter
replaceable. Faraday owns the workflow around these tools: data provenance, deployment plans,
run records, evaluation comparisons, review, and the customer-cloud installation.

| Project | Role | Observed release / license | Decision for Faraday |
| --- | --- | --- | --- |
| [TRL](https://github.com/huggingface/trl) | SFT, DPO, GRPO and reward-model training | v1.19.0 / Apache-2.0 | Integrated SFT and DPO adapter; exact TRL pin in the lockfile |
| [PEFT](https://github.com/huggingface/peft) | Parameter-efficient adaptation, including LoRA | Installed v0.22.0 / Apache-2.0 | Integrated LoRA; retain adapters and export merged weights |
| [Axolotl](https://github.com/axolotl-ai-cloud/axolotl) | YAML-driven fine-tuning, preprocessing, preferences and RL | v0.21.1 / Apache-2.0 | Strong alternative when recipe breadth matters more than a small Python adapter |
| [Unsloth](https://github.com/unslothai/unsloth) | Optimized fine-tuning and RL tooling | v0.1.929-beta / Apache-2.0 for the core repo | Benchmark on target hardware before choosing it for customer deployments |
| [verl](https://github.com/verl-project/verl) | Distributed RL post-training | v0.10.0 / Apache-2.0 | Future backend for substantial rollout/training workloads |
| [OpenRLHF](https://github.com/OpenRLHF/OpenRLHF) | Distributed RLHF with Ray and vLLM | v0.12.0 / Apache-2.0 | Alternative to evaluate alongside verl when RL becomes necessary |
| [lm-evaluation-harness](https://github.com/EleutherAI/lm-evaluation-harness) | Standard language-model benchmarks and reusable task definitions | v0.4.13 / MIT | Add a benchmark adapter; the current customer task runner is separate |
| [vLLM](https://github.com/vllm-project/vllm) | OpenAI-compatible model serving | v0.34.0 / Apache-2.0 | Kubernetes serving manifests use a resolved immutable image digest |

Licenses above describe the named repositories. Base models, datasets, optional kernels, and
container dependencies can have different terms; retain their attribution and deployment terms.
No third-party source trees have been copied into this repository.

## Which method to use

1. **SFT first** when there are reviewed examples of the desired answer. TRL accepts prompt/completion
   datasets; our wrapper trains on completion tokens with LoRA and saves both adapter and merged
   model artifacts. [TRL SFT](https://huggingface.co/docs/trl/sft_trainer)
2. **DPO** when there are meaningful chosen/rejected answers to the same prompt. The initial adapter
   supports this format. A thumbs-up signal alone is not a preference pair.
   [TRL DPO](https://huggingface.co/docs/trl/dpo_trainer)
3. **GRPO or another RL method** when task success can be scored reliably and rollout cost is
   justified. Faraday now includes learned-reward and recorded-workflow GRPO adapters with
   tiny local CPU checks; live GPU and quality qualification remain unfinished. Build the
   grader and held-out evaluation set before enabling optimization against that reward.
   [TRL GRPO](https://huggingface.co/docs/trl/grpo_trainer)

LoRA is an adaptation technique, not a competing objective: it can be used with SFT or DPO.
[PEFT quicktour](https://huggingface.co/docs/peft/quicktour)

## Why this choice

TRL exposes small Python interfaces that fit a replaceable Kubernetes worker. This is our engineering
judgment, not evidence that it is universally faster or cheaper. Axolotl is attractive for broad
model-specific recipes and already documents local data, LoRA merging, and distributed training.
[Axolotl quickstart](https://docs.axolotl.ai/docs/getting-started.html)

Unsloth's throughput and memory claims need a benchmark on the exact model, GPU, sequence length,
precision, and batch size we intend to support. Distributed RL tools add rollout infrastructure,
reward design, and scheduling complexity; they do not replace customer task definitions or evals.

## Product reference

[Interlock's public product](https://getinterlock.ai/) describes data preparation, post-training,
evaluation, staged release, and improvement inside a customer's cloud. That is the lifecycle
reference, not evidence of Interlock's internal implementation or an affiliation.
Faraday's initial code implements several underlying primitives; autonomous experiment selection,
generated graders, production feedback ingestion and canary routing remain roadmap work.

## Useful next integrations

- Standard benchmark execution through lm-evaluation-harness, with tasks and datasets pinned.
- Model-specific SFT/DPO templates and GPU qualification results for a small supported model set.
- An experiment planner that proposes bounded configurations and requires the existing review step.
- A private model registry with immutable artifact manifests and lineage to training/evaluation runs.
- Reviewed grader authoring, optional LLM judges in the customer's cloud, and held-out test management.
- GRPO after a workflow has a trusted reward function and an explicit compute budget.
