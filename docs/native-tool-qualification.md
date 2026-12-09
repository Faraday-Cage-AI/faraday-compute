# Native tool-call qualification

FC-33, per Datta's product chat on 8 December 2026: make workflow RL environments, evals and
post-training easy to set up, with explicit cost and data controls. This recipe separates a protocol
check from evidence that a trained model is useful. No CUDA training or paid-provider result is claimed here.

## Run the local demonstration

```bash
uv sync --locked --dev
uv run python scripts/workflow_tool_demo.py /tmp/faraday-native-demo
```

Use a new output directory. The script builds the synthetic workflow package, starts a loopback HTTP
fixture, registers a native endpoint and a local budget, and runs three development tasks through the
real inference transport. It saves `workflow-report.json` and shuts down the fixture. Expected: three
passed tasks, six responses, zero external requests. Usage and token prices remain unknown because
the fixture does not generate tokens. The budget retains six $0.01 local test holds, not real charges.
The fixture knows the reference actions and answers; its score measures wiring, not model quality.

CI runs this demonstration. Tests also cover native HTTP round trips, AWS SigV4/private-route stubs,
bad/parallel/repeated tool calls, budget holds, content privacy and the shared reward contract. With
the optional training dependencies installed, the CPU smoke test performs actual optimizer steps
using random tiny weights. It is not a pretrained-model or GPU qualification.

## Local pretrained check, 8 December 2026

FC-34 reproduced a failure with real [Qwen2.5-0.5B-Instruct weights](https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct)
at revision `7ae557604adf67be50417f59c2c2f167def9a775`. Before the fix, two workflow GRPO steps
had zero rewards, reward variation, KL and loss, yet exported a model. The corrected run saved
`no_reward_signal`, counted four failed rollouts in two groups, and exported no candidate.

We then ran native workflow SFT and reloaded its merged checkpoint:

| Check | Measured result |
| --- | --- |
| Training input | 32 synthetic training tasks, expanded into 64 next-action examples |
| SFT settings | 16 steps, batch 1, accumulation 2, LoRA rank 8, learning rate 0.0003, seed 42 |
| Compute | Apple M1 Pro, 32 GiB; four CPU threads for training; float32 MPS generation |
| Training runtime | 118.2 seconds; 125.9 seconds including setup and export |
| Weight changes | All 168 LoRA B modules changed from their zero initialization |
| Untuned baseline | 0/10 synthetic development tasks; undeclared tool calls |
| Reloaded SFT model | 10/10 on the same development tasks, 20 model generations |
| Comparison controls | Same task IDs, prompt, schema, template hash, greedy decoding, 256 tokens per turn |
| Data separation | Zero train/dev task overlap; the 18-case test partition was not used |
| External compute | No provider calls or AWS resources; full local operating cost not measured |

[Machine-readable evidence](validation/workflow-training-qwen-2026-12-08.json) includes checkpoint file
hashes, configuration, per-task outcomes, token counts and timings. These are ten simple synthetic
ERP/code tasks using one training seed. They establish local protocol learning and artifact reload,
not enterprise generalization, a frontier-provider comparison, vLLM compatibility, CUDA training,
private AWS deployment or cost savings. FC-9 remains open.

To repeat the bounded generation check, stage a checkpoint locally first. The script never downloads
models, calls providers or loads remote model code:

```bash
uv sync --locked --extra training --dev
uv run --no-sync python scripts/workflow_model_check.py \
  --baseline /models/workflow-base --candidate /outputs/workflow-sft/merged \
  --output /tmp/faraday-model-check --cases 10 --device cpu
```

Use a new output directory. `--device mps` is optional on a supported Mac. This script deliberately
uses only the repository's synthetic development tasks and writes aggregate/per-task metadata without
raw generated text. It prepares the same prefix-preserving template in memory for both models. For
SFT, use `method: sft_env` with the existing `train.grpo.jsonl` training package and the settings above;
the ordinary worker entry point is `python -m faraday_compute.training --config CONFIG.json`.
Select your actual local paths and dataset hash. Training stays offline and saves artifacts locally.

## Qualify a representative model

This is an AWS/private-serving recipe to run on approved compute, not a completed cloud benchmark. A small starting checkpoint is
[Qwen2.5-1.5B-Instruct](https://huggingface.co/Qwen/Qwen2.5-1.5B-Instruct), under Apache-2.0. Freeze
revision `989aa7980e4cf806f80c7fef2b1adb7bc71aa306` (repository HEAD checked 8 December 2026). Use
the vLLM 0.34.0 image digest already pinned in `examples/model.yaml`, with the
[`hermes` parser](https://docs.vllm.ai/en/v0.34.0/features/tool_calling/#qwen-models).
Model suitability and useful quality on enterprise tasks still need measurement.

1. Stage that exact snapshot in a writable working copy such as `/models/workflow-base`, keeping
   the original checkpoint and its file manifest immutable. Use only locally staged safetensors;
   the trainer never downloads models or enables remote model code. Record the Faraday commit,
   image digest, lockfile, hardware and model-file hashes with the experiment.
2. Prepare one template for training and both serving endpoints. In the locked training environment
   (`uv sync --locked --extra training`), run the following against the working copy:

   ```python
   import hashlib
   from pathlib import Path
   from transformers import AutoTokenizer
   from trl.chat_template_utils import (
       add_response_schema,
       get_training_chat_template,
       is_chat_template_prefix_preserving,
   )

   checkpoint = Path("/models/workflow-base")
   tokenizer = AutoTokenizer.from_pretrained(
       checkpoint,
       local_files_only=True,
       trust_remote_code=False,
   )
   if not is_chat_template_prefix_preserving(tokenizer):
       tokenizer.chat_template = get_training_chat_template(tokenizer)
   tokenizer = add_response_schema(tokenizer)
   tokenizer.save_pretrained(checkpoint)
   print("chat_template_sha256:", hashlib.sha256(tokenizer.get_chat_template().encode()).hexdigest())
   ```

   This deliberately records the template TRL will use. No weights change in this preparation step.
   Keep this hash in the baseline endpoint registration. After training, require the candidate's
   `training-report.json` template hash to match before comparing. Also inspect actual server
   startup/configuration; a label in Faraday does not prove which template a server loaded.
3. Build a reviewed environment with `faraday env build`, or use `faraday env example` for initial
   compatibility testing. Keep the environment ID, group split and held-out task hashes fixed.
   Do not expose dev/test answers to training or use the fixture as a model baseline.
4. Stage only `train.grpo.jsonl` on the dataset PVC. Fill `examples/training.yaml.template` with
   the worker image digest, model/dataset/output volumes, dataset SHA-256 and `method: grpo_env`.
   Begin with bounded settings such as `max_steps: 10`, `max_length: 4096`,
   `max_completion_length: 1024`, `num_generations: 2`, `batch_size: 1`,
   `gradient_accumulation_steps: 2`, `kl_beta: 0.04` and a reviewed job deadline.
   Set `compute_budget` using the actual GPU rate, allowed spend and price reference. The planner
   rejects submission without it. Create and review the plan before submitting to the selected
   cluster. Record the output artifact, template hash, protocol contract and actual compute charges.
5. Create separate baseline and candidate model plans using `examples/model.yaml`. Set
   `tool_call_parser: hermes`; the plan adds `--enable-auto-tool-choice --tool-call-parser hermes`.
   Stage the prepared base checkpoint and the trained merged checkpoint on their respective PVCs.
   Keep model context length, image, parser, hardware and serving options equal. The internal
   service, read-only weights, API-key Secret and existing network policies stay in effect. This
   field does not provision EKS, approve AWS access or claim a model is compatible.
6. Register two immutable inference endpoint names. Start from `examples/inference-native-tools.json`;
   set actual destinations, model revisions, template references/hash and data approvals. A loopback
   URL is only for local serving or an approved port-forward; use the reviewed internal destination
   when Faraday runs inside the VPC. Attach a shared reviewed budget, set the same temperature and
   token/input limits, and record real token prices when applicable. If a provider hides its template,
   declare that explicitly and do not claim template parity with your trained model.
7. Preview before dispatch, then compare on unchanged development tasks:

   ```bash
   uv run faraday env benchmark ENV_ID --model workflow-baseline --model workflow-candidate \
     --protocol native_tools --split dev --max-cases 3 --max-requests 12
   # After reviewing destinations and the reserved allowance:
   uv run faraday env benchmark ENV_ID --model workflow-baseline --model workflow-candidate \
     --protocol native_tools --split dev --max-cases 3 --max-requests 12 --run
   uv run faraday env report RUN_ID
   ```

   Twelve requests cover three two-step synthetic tasks across two endpoints. Other recordings may
   need more; the preview computes the bound and rejects an insufficient allowance. Use `test` once
   the workflow, training choices and serving settings are fixed. Never silently retry a failed run.

Record task pass rate, coverage gaps, invalid calls, request latency, complete usage, training cost,
inference cost and idle/infrastructure costs. Repeat enough independent held-out tasks for a meaningful
comparison; three fixture tasks are not statistical evidence. Prefer the base model or a permitted
frontier endpoint if the trained model does not meet quality and full-cost requirements. FC-9 stays
open until this evidence exists for an authorized workflow. There is no automatic promotion.

Native Chat Completions uses `tool_choice: auto` and requests no parallel calls. TRL controls its own
sampling and completion budget, including tool observations. Its tool-result framing differs from the
HTTP envelope (parsed arguments and tool names instead of wire JSON and call IDs). The shared prompt,
schema and reward remove one comparison gap; verify tokenized templates, generation settings and
truncation behavior on the selected model before making performance claims.
