"""TRL + PEFT training adapter. Optional dependencies; never downloads models or uploads weights."""

import argparse
import json
import os
from pathlib import Path

from .data import read_dataset


def train(config: dict) -> dict:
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
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from trl import DPOConfig, DPOTrainer, SFTConfig, SFTTrainer

    output = Path(config["output_path"])
    if output.exists() and any(output.iterdir()):
        raise ValueError("Training output must be empty; use a new run directory")
    rows, digest = read_dataset(
        Path(config["dataset_path"]), config["method"], config["dataset_sha256"]
    )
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
    model = AutoModelForCausalLM.from_pretrained(
        str(base),
        local_files_only=True,
        trust_remote_code=False,
        attn_implementation="eager",
        dtype=torch.bfloat16
        if torch.cuda.is_available() and torch.cuda.is_bf16_supported()
        else torch.float32,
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
        task_type="CAUSAL_LM",
    )
    if config["method"] == "sft":
        args = SFTConfig(**common, completion_only_loss=True, packing=False)
        trainer = SFTTrainer(
            model=model,
            args=args,
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    elif config["method"] == "dpo":
        args = DPOConfig(**common)
        trainer = DPOTrainer(
            model=model,
            args=args,
            train_dataset=Dataset.from_list(rows),
            processing_class=tokenizer,
            peft_config=adapter,
        )
    else:
        raise ValueError("Training method must be sft or dpo")
    result = trainer.train()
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
    (output / "training-report.json").write_text(json.dumps(report, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(train(json.loads(args.config.read_text())), sort_keys=True))


if __name__ == "__main__":
    main()
