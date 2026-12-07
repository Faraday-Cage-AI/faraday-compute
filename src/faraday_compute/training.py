"""TRL + PEFT training adapter. Optional dependencies; never downloads models or uploads weights."""

import argparse
import json
import math
import os
from pathlib import Path

from .data import read_dataset
from .reward_artifact import verify_reward, write_manifest


def train(config: dict) -> dict:
    if config.get("method") not in ("sft", "dpo", "reward", "grpo"):
        raise ValueError("Training method must be sft, dpo, reward or grpo")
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
    method = config["method"]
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
    # Eager attention keeps the initial adapter portable; qualify fused kernels separately.
    model_class = AutoModelForSequenceClassification if method == "reward" else AutoModelForCausalLM
    model = model_class.from_pretrained(
        str(base),
        local_files_only=True,
        trust_remote_code=False,
        attn_implementation="eager",
        dtype=torch.bfloat16
        if torch.cuda.is_available() and torch.cuda.is_bf16_supported()
        else torch.float32,
        **({"num_labels": 1} if method == "reward" else {}),
    )
    model.config.pad_token_id = tokenizer.pad_token_id
    if method == "grpo":
        if any(
            len(tokenizer(row["prompt"])["input_ids"]) + completion_limit > config["max_length"]
            for row in rows
        ):
            raise ValueError(
                "GRPO prompt and completion exceed sequence limit; shorten prompts explicitly"
            )
    common = dict(
        output_dir=str(output),
        max_steps=config["max_steps"],
        per_device_train_batch_size=config["batch_size"],
        gradient_accumulation_steps=config["gradient_accumulation_steps"],
        learning_rate=config["learning_rate"],
        max_length=config["max_length"],
        report_to="none",
        save_strategy="no",
        logging_strategy="no",
        disable_tqdm=True,
        seed=42,
        data_seed=42,
        bf16=torch.cuda.is_available() and torch.cuda.is_bf16_supported(),
        use_cpu=not torch.cuda.is_available(),
    )
    adapter = LoraConfig(
        r=config["lora_rank"],
        lora_alpha=config["lora_rank"] * 2,
        target_modules="all-linear",
        task_type="SEQ_CLS" if method == "reward" else "CAUSAL_LM",
    )
    if method == "sft":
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
    result = trainer.train()
    if result.global_step < 1 or not math.isfinite(result.training_loss):
        raise ValueError("Training produced no valid optimization result; no model exported")
    trainer.model.save_pretrained(output / "adapter", safe_serialization=True)
    merged = trainer.model.merge_and_unload()
    merged.save_pretrained(output / "merged", safe_serialization=True)
    tokenizer.save_pretrained(output / "merged")
    report = {
        "method": config["method"],
        "dataset_sha256": digest,
        "rows": len(rows),
        "steps": result.global_step,
        "training_loss": result.training_loss,
        "adapter_path": str(output / "adapter"),
        "model_path": str(output / "merged"),
    }
    if method == "reward":
        report["reward_model_sha256"] = write_manifest(
            output / "merged", digest, config["feedback_origin"], config["feedback_ref"]
        )
        report["feedback_origin"] = config["feedback_origin"]
        report["feedback_ref"] = config["feedback_ref"]
    if provenance:
        report.update(
            reward_model_sha256=config["reward_model_sha256"],
            feedback_origin=provenance["feedback_origin"],
            feedback_ref=provenance["feedback_ref"],
            learning_kind="rlhf"
            if provenance["feedback_origin"] == "human"
            else "synthetic_reward_rl",
        )
    (output / "training-report.json").write_text(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(train(json.loads(args.config.read_text())), sort_keys=True))


if __name__ == "__main__":
    main()
