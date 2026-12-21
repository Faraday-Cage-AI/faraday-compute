"""TRL + PEFT training adapter. Optional dependencies; never downloads models or uploads weights."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path

from .compute_policy import require_local_compute
from .data import read_dataset
from .environment_runtime import (
    NATIVE_PROMPT_PREFIX,
    NativeReplaySession,
    ReplayTools,
    ReplayTrainingEnvironment,
    act_tool,
    native_action,
    native_rollout_reward,
    protocol_metadata,
)
from .model_snapshot import inspect_model
from .reward_artifact import verify_reward, write_manifest
from .training_artifact import TrainingBinding, binding_for, finalize
from .training_metrics import MAX_POINTS, MetricsWriter, trainer_callback
from .workflow_training import (
    NoRewardSignalError,
    WorkflowRewardSignal,
    tokenize_supervision,
    training_messages,
)


def verify_training_inputs(config: dict, *, recovery=None):
    """Validate the run binding and base snapshot without loading an ML runtime."""
    if config.get("method") not in ("sft", "sft_env", "dpo", "reward", "grpo", "grpo_env"):
        raise ValueError("Training method must be sft, sft_env, dpo, reward, grpo or grpo_env")
    recipe = config.get("order_balance")
    if recipe is not None and (
        recipe != "v1" or config["method"] != "sft" or config.get("enable_thinking") is not False
    ):
        raise ValueError("Order balance v1 requires supervised training with thinking disabled")
    binding = None
    if "artifact_binding" in config:
        binding = TrainingBinding.model_validate(config["artifact_binding"])
        contract = {k: v for k, v in config.items() if k not in {"artifact_binding", "output_path"}}
        if not config.get("base_model_sha256") or binding_for(binding.run_id, contract) != binding:
            raise ValueError(
                "Training configuration does not match its authorized artifact binding"
            )
    if recovery is not None:
        from .training_recovery import validate

        validate(recovery, binding, Path(config["output_path"]))
    # Verify pinned inputs before importing the training runtime or allocating model memory.
    model_snapshot = (
        inspect_model(Path(config["base_model_path"]), config["base_model_sha256"])
        if config.get("base_model_sha256")
        else None
    )
    return binding, model_snapshot


def _save_adapter(model, directory: Path) -> None:
    """Keep the base digest in the manifest and worker paths out of the export."""
    from huggingface_hub import ModelCard

    # PEFT may consult the original base when deciding which embeddings to save.
    # Clean only the final export, before hashing it. Keep recovery state intact.
    model.save_pretrained(directory, safe_serialization=True)
    config = directory / "adapter_config.json"
    metadata = json.loads(config.read_text(encoding="utf-8"))
    metadata["base_model_name_or_path"] = None
    config.write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    card_path = directory / "README.md"
    if card_path.exists():
        card = ModelCard.load(card_path)
        card.data.pop("base_model", None)
        # PEFT also embeds the path in a base_model:adapter:... tag.
        card.data.tags = [t for t in card.data.tags or [] if not t.startswith("base_model:")]
        card.save(card_path)


def train(config: dict, *, recovery=None) -> dict:
    require_local_compute()
    binding, model_snapshot = verify_training_inputs(config, recovery=recovery)
    from .development_samples import worker_input

    samples = worker_input(config, binding)
    if samples and recovery:
        raise ValueError("Start a new SFT run to sample development prompts")
    recipe = config.get("order_balance")
    for key, value in {
        "HF_HUB_OFFLINE": "1",
        "HF_DATASETS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "WANDB_DISABLED": "true",
        "TRL_DISABLE_TELEMETRY": "1",
    }.items():
        os.environ[key] = value
    import torch
    from datasets import Dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer
    from trl import (
        DPOConfig,
        DPOTrainer,
        GRPOConfig,
        GRPOTrainer,
        RewardConfig,
        RewardTrainer,
        SFTConfig,
        SFTTrainer,
    )

    output = Path(config["output_path"])
    if output.exists() and any(output.iterdir()):
        raise ValueError("Training output must be empty; use a new run directory")
    rows, digest = read_dataset(
        Path(config["dataset_path"]), config["method"], config["dataset_sha256"]
    )
    if recipe:
        from .local_lora.orders import require_order

        grades = set()
        for row in rows:
            order = require_order(row["prompt"])
            grades.add(order.qa)
            row["prompt"] = order.format_v1()
    method = config["method"]
    environment_rows = rows if method in ("sft_env", "grpo_env") else None
    environment_tasks = [row["task"] for row in rows] if environment_rows else None
    if method == "grpo_env":
        rows = [
            {
                "prompt": [{"role": "user", "content": NATIVE_PROMPT_PREFIX}],
                "task_id": task["id"],
            }
            for task in environment_tasks
        ]
    provenance = None
    if method == "reward" and (
        config.get("feedback_origin") not in ("human", "synthetic")
        or not isinstance(config.get("feedback_ref"), str)
        or not config["feedback_ref"].strip()
    ):
        raise ValueError("Reward training requires feedback origin and a review reference")
    if method == "grpo":
        if not config.get("reward_model_path"):
            raise ValueError("GRPO requires a local reward model")
        provenance = verify_reward(
            Path(config["reward_model_path"]), config.get("reward_model_sha256")
        )
    if method in ("grpo", "grpo_env"):
        generations = config.get("num_generations", 2)
        completion_limit = config.get("max_completion_length", 256)
        if (
            generations < 2
            or config["batch_size"] * config["gradient_accumulation_steps"] % generations
        ):
            raise ValueError("Effective batch size must be divisible by num_generations >= 2")
        if completion_limit < 1 or completion_limit >= config["max_length"]:
            raise ValueError("Completion limit must leave room for prompts")
        if not 0 < config.get("kl_beta", 0.04) <= 1:
            raise ValueError("GRPO requires a positive bounded KL penalty")
    base = Path(config["base_model_path"])
    if not base.is_dir():
        raise ValueError("Base model must already be present on local storage")
    tokenizer = AutoTokenizer.from_pretrained(
        str(base), local_files_only=True, trust_remote_code=False
    )
    if tokenizer.pad_token is None:
        if tokenizer.eos_token is None:
            raise ValueError("Tokenizer requires a padding or EOS token")
        tokenizer.pad_token = tokenizer.eos_token
    if method == "dpo":
        from .text_training import preference_rows

        rows = preference_rows(tokenizer, rows, config["max_length"], config.get("enable_thinking"))
    if method == "grpo":
        if any(
            len(tokenizer(row["prompt"])["input_ids"]) + completion_limit > config["max_length"]
            for row in rows
        ):
            raise ValueError(
                "GRPO prompt and completion exceed sequence limit; shorten prompts explicitly"
            )
    managed_workflow = bool(
        environment_tasks and config.get("workflow_protocol") == "harbor-json-v1"
    )
    if environment_tasks and not managed_workflow:
        from transformers.utils import get_json_schema
        from trl.chat_template_utils import (
            add_response_schema,
            get_training_chat_template,
            is_chat_template_prefix_preserving,
        )

        # TRL may substitute a prefix-preserving template. Check, export and hash the
        # template actually used, so serving can use it for both baseline and candidate.
        if not is_chat_template_prefix_preserving(tokenizer):
            tokenizer.chat_template = get_training_chat_template(tokenizer)
        tokenizer = add_response_schema(tokenizer)
        env = ReplayTrainingEnvironment(environment_tasks)
        tool_schema = [get_json_schema(env.act)]
        if tool_schema != [act_tool()]:
            raise ValueError("Training and benchmark tool schemas differ; update the adapter")
        if method == "sft_env":
            rows = tokenize_supervision(environment_tasks, tokenizer, config["max_length"])
        for task in environment_tasks if method == "grpo_env" else []:
            reference = NativeReplaySession(task)
            messages = reference.messages
            try:
                prompt_tokens = tokenizer.apply_chat_template(
                    messages,
                    tools=tool_schema,
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                )
            except (ValueError, TypeError):
                raise ValueError(
                    "Environment RL requires a tool-calling chat template on the local model"
                ) from None
            actions = [
                {"tool": call["name"], "arguments": call["arguments"]} for call in task["calls"]
            ] + [{"final": task["expected"]}]
            for index, value in enumerate(actions):
                reference.step(native_action(value, f"call-{index}"))
            # HF templates consume parsed arguments; the HTTP API carries their JSON string.
            messages = training_messages(reference.messages)
            try:
                tokens = tokenizer.apply_chat_template(
                    messages,
                    tools=tool_schema,
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                )
            except (ValueError, TypeError):
                raise ValueError(
                    "Environment RL requires a tool-calling chat template on the local model"
                ) from None
            # TRL counts tool observations inside its total completion budget. Reject a run
            # whose reviewed path cannot fit instead of silently training on truncated rollouts.
            if len(tokens) - len(prompt_tokens) > completion_limit:
                raise ValueError("Recorded workflow exceeds the completion token budget")
            if len(prompt_tokens) + completion_limit > config["max_length"]:
                raise ValueError("Workflow prompt and completion exceed the sequence limit")
    # Validate workflow token lengths before loading large weights or allocating GPU memory.
    model_class = AutoModelForSequenceClassification if method == "reward" else AutoModelForCausalLM
    model = model_class.from_pretrained(
        str(base),
        local_files_only=True,
        trust_remote_code=False,
        # New Transformers releases enable Hub kernels by default, including
        # when train() changes the kernel mode. Isolated workers use packaged ops.
        use_kernels=False,
        attn_implementation="eager",
        **({"use_safetensors": True} if model_snapshot else {}),
        dtype=torch.bfloat16
        if torch.cuda.is_available() and torch.cuda.is_bf16_supported()
        else torch.float32,
        **({"num_labels": 1} if method == "reward" else {}),
    )
    model.config.pad_token_id = tokenizer.pad_token_id
    common = dict(
        output_dir=str(output),
        max_steps=config["max_steps"],
        per_device_train_batch_size=config["batch_size"],
        gradient_accumulation_steps=config["gradient_accumulation_steps"],
        learning_rate=config["learning_rate"],
        max_length=config["max_length"],
        report_to="none",
        save_strategy="no",
        logging_strategy="steps",
        logging_steps=math.ceil(config["max_steps"] / MAX_POINTS),
        logging_nan_inf_filter=False,
        disable_tqdm=True,
        seed=42,
        data_seed=42,
        bf16=torch.cuda.is_available() and torch.cuda.is_bf16_supported(),
        use_cpu=not torch.cuda.is_available(),
    )
    if recovery is not None:
        recovery.directory.mkdir(mode=0o700, exist_ok=False)
        common.update(
            output_dir=str(recovery.directory),
            save_strategy="steps",
            save_steps=recovery.every_steps,
            save_total_limit=2,
            save_only_model=False,
        )
    adapter = LoraConfig(
        r=config["lora_rank"],
        lora_alpha=config["lora_rank"] * 2,
        target_modules="all-linear",
        task_type="SEQ_CLS" if method == "reward" else "CAUSAL_LM",
    )
    if managed_workflow:
        from types import SimpleNamespace

        from .workflow_policy import optimize

        policy, result, counts = optimize(
            model, tokenizer, adapter, environment_tasks, config, binding, output
        )
        trainer = SimpleNamespace(model=policy)
    elif method in ("sft", "sft_env"):
        if method == "sft":
            from .text_training import supervised_rows

            # Tokenize prompt and target separately. Joining their strings can turn
            # "result" + "good" into one token and train on the wrong answer.
            rows = supervised_rows(
                tokenizer, rows, config["max_length"], config.get("enable_thinking")
            )
        args = SFTConfig(**common, completion_only_loss=True, packing=False)
        trainer = SFTTrainer(
            model=model,
            args=args,
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    elif method == "dpo":
        args = DPOConfig(**common)
        trainer = DPOTrainer(
            model=model,
            args=args,
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    elif method == "reward":
        trainer = RewardTrainer(
            model=model,
            args=RewardConfig(**common),
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    elif method == "grpo_env":
        common.pop("max_length")
        tasks_by_id = {task["id"]: task for task in environment_tasks}
        signal = WorkflowRewardSignal(generations)

        def workflow_reward(completions, task_id, **kwargs):
            rewards = [
                native_rollout_reward(tasks_by_id[identifier], completion)
                for identifier, completion in zip(task_id, completions, strict=True)
            ]
            signal.observe(rewards, task_id)
            return rewards

        trainer = GRPOTrainer(
            model=model,
            environment_factory=lambda: ReplayTools(environment_tasks),
            reward_funcs=workflow_reward,
            args=GRPOConfig(
                **common,
                num_generations=generations,
                max_completion_length=completion_limit,
                max_tool_calling_iterations=max(len(t["calls"]) + 1 for t in environment_tasks),
                beta=config.get("kl_beta", 0.04),
                use_vllm=False,
            ),
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    else:  # read_dataset has already rejected unknown methods.
        common.pop("max_length")
        reward_path = config["reward_model_path"]
        reward_tokenizer = AutoTokenizer.from_pretrained(
            reward_path, local_files_only=True, trust_remote_code=False
        )
        reward = AutoModelForSequenceClassification.from_pretrained(
            reward_path,
            local_files_only=True,
            trust_remote_code=False,
            use_kernels=False,
            attn_implementation="eager",
        )
        if reward.config.num_labels != 1:
            raise ValueError("Reward model must have exactly one score output")
        # Reward tokenization may differ; never allow its context window to overflow silently.
        reward_limit = getattr(reward.config, "max_position_embeddings", config["max_length"])
        if reward_limit < config["max_length"]:
            raise ValueError("Reward model context must cover the configured sequence length")
        if reward_tokenizer.get_vocab() != tokenizer.get_vocab():
            raise ValueError("Initial GRPO adapter requires matching policy and reward tokenizers")
        trainer = GRPOTrainer(
            model=model,
            reward_funcs=reward,
            args=GRPOConfig(
                **common,
                num_generations=generations,
                max_completion_length=completion_limit,
                beta=config.get("kl_beta", 0.04),
                use_vllm=False,
            ),
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            reward_processing_classes=reward_tokenizer,
            peft_config=adapter,
        )
    if not managed_workflow:
        trainer.add_callback(trainer_callback(MetricsWriter(output, config, binding)))
        if samples:
            from .sample_worker import sample_callback

            trainer.add_callback(sample_callback(tokenizer, samples, config, binding))
        if recovery is not None:
            from .training_recovery import train_with_recovery

            result = train_with_recovery(trainer, binding, recovery)
        else:
            result = trainer.train()
    if result.global_step < 1 or not math.isfinite(result.training_loss):
        raise ValueError("Training produced no valid optimization result; no model exported")
    if method == "grpo_env" and not managed_workflow and trainer.chat_template is not None:
        tokenizer.chat_template = trainer.chat_template
    report = {
        "method": config["method"],
        "dataset_sha256": digest,
        "rows": len(rows),
        "steps": result.global_step,
        "training_loss": result.training_loss,
        "status": "completed_pending_evaluation",
    }
    if recipe:
        report["order_balance"] = recipe
        report["order_grades"] = "".join(sorted(grades))
    if model_snapshot:
        report["base_model_sha256"] = model_snapshot["sha256"]
    if provenance:
        report.update(
            reward_model_sha256=config["reward_model_sha256"],
            feedback_origin=provenance["feedback_origin"],
            feedback_ref=provenance["feedback_ref"],
            learning_kind="rlhf"
            if provenance["feedback_origin"] == "human"
            else "synthetic_reward_rl",
        )
    if environment_rows:
        report.update(
            learning_kind="workflow_supervision" if method == "sft_env" else "verifiable_reward_rl",
            training_tasks=len(environment_tasks),
            environment_spec_sha256=environment_rows[0]["environment_spec_sha256"],
            evidence_kind=environment_rows[0]["evidence_kind"],
            environment_runtime="recorded-path-v1",
            protocol_contract=protocol_metadata(
                "json_actions" if managed_workflow else "native_tools"
            ),
            chat_template_sha256=hashlib.sha256(tokenizer.get_chat_template().encode()).hexdigest(),
        )
    if managed_workflow:
        report["workflow_counts"] = {key: n for key, n in counts.items() if type(n) is int}
    elif method == "grpo_env":
        report.update(
            reward_signal=signal.report(),
            generation={
                "max_completion_length": completion_limit,
                "max_length": config["max_length"],
                "max_tool_calling_iterations": trainer.max_tool_calling_iterations,
                "temperature": trainer.args.temperature,
                "top_p": trainer.args.top_p,
                "top_k": trainer.args.top_k,
            },
        )
        if not signal.groups_with_contrast:
            report.update(
                status="no_reward_signal",
                next_action=(
                    "Check baseline tool calls, use workflow SFT, then rerun a bounded RL pilot."
                ),
                exported=False,
            )
            output.mkdir(parents=True, exist_ok=True)
            (output / "training-report.json").write_text(json.dumps(report, indent=2))
            raise NoRewardSignalError(
                "Workflow RL produced no within-task reward contrast; no model exported. "
                "Read training-report.json, check the baseline and try workflow SFT first."
            )
    _save_adapter(trainer.model, output / "adapter")
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(output / "merged", safe_serialization=True)
    tokenizer.save_pretrained(output / "merged")
    report.update(
        exported=True, adapter_path=str(output / "adapter"), model_path=str(output / "merged")
    )
    if method == "reward":
        report["reward_model_sha256"] = write_manifest(
            output / "merged", digest, config["feedback_origin"], config["feedback_ref"]
        )
        report["feedback_origin"] = config["feedback_origin"]
        report["feedback_ref"] = config["feedback_ref"]
    if binding is not None:
        artifact = finalize(output, binding, report)
        report.update(artifact_sha256=artifact["sha256"], model_sha256=artifact["model"]["sha256"])
    (output / "training-report.json").write_text(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(train(json.loads(args.config.read_text())), sort_keys=True))
    except NoRewardSignalError as exc:
        parser.exit(2, f"{exc}\n")


if __name__ == "__main__":
    main()
