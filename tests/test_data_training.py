import hashlib
import json
import math
from uuid import uuid4

import pytest

from faraday_compute.data import check_overlap, prepare_feedback, read_dataset


def test_examples_are_valid_and_separate():
    from pathlib import Path

    for name, kind in [("train", "sft"), ("preferences", "dpo"), ("sentiment", "evaluation")]:
        rows, digest = read_dataset(Path(f"examples/datasets/{name}.jsonl"), kind)
        assert rows and len(digest) == 64
    report = check_overlap(
        Path("examples/datasets/train.jsonl"), Path("examples/datasets/sentiment.jsonl")
    )
    assert report["passed"]


def test_only_approved_feedback_is_exported_and_never_overwritten(tmp_path):
    from pathlib import Path

    destination = tmp_path / "train.jsonl"
    report = prepare_feedback(Path("examples/datasets/feedback.jsonl"), destination)
    assert report["exported"] == 1 and report["skipped"] == 1
    with pytest.raises(FileExistsError):
        prepare_feedback(Path("examples/datasets/feedback.jsonl"), destination)


@pytest.mark.parametrize(
    ("method", "chat_template"),
    [("sft", False), ("sft", True), ("dpo", False), ("dpo", True), ("reward", False)],
)
def test_real_trl_training_on_tiny_local_model(
    tmp_path, method, chat_template, offline_model_kernels, monkeypatch
):
    pytest.importorskip("trl")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import (
        AutoModelForCausalLM,
        AutoModelForSequenceClassification,
        GPT2Config,
        GPT2LMHeadModel,
        PreTrainedTokenizerFast,
    )

    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.training import train
    from faraday_compute.training_artifact import TrainingBinding, binding_for, verify

    def authorize(config):
        config = {**config, "tenant": "demo"}
        config.pop("artifact_binding", None)
        contract = {k: v for k, v in config.items() if k != "output_path"}
        return {**config, "artifact_binding": binding_for(uuid4().hex, contract).model_dump()}

    base = tmp_path / "base"
    base.mkdir()
    vocab = {word: i for i, word in enumerate(["<pad>", "<eos>", "<unk>", "hello", "good", "bad"])}
    chat_dpo = chat_template and method == "dpo"
    if chat_dpo:
        vocab.update(assistant=6, think=7)
    raw = Tokenizer(WordLevel(vocab, unk_token="<unk>"))
    raw.pre_tokenizer = Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
    )
    if chat_dpo:
        from trl import DPOTrainer

        tokenizer.chat_template = (
            "{{ messages[0].content | trim }} assistant "
            "{% if enable_thinking is not false %}think {% endif %}"
            "{% if messages | length > 1 %}{{ messages[1].content }}{% endif %}"
        )
        original_train = DPOTrainer.train
        processed = []

        def record_tokens(trainer, *args, **kwargs):
            processed.append(trainer.train_dataset[0])
            return original_train(trainer, *args, **kwargs)

        monkeypatch.setattr(DPOTrainer, "train", record_tokens)
    elif chat_template:
        tokenizer.chat_template = (
            "{% for message in messages %}{{ message['content'] }}{% endfor %}"
        )
    tokenizer.save_pretrained(base)
    GPT2LMHeadModel(
        GPT2Config(
            vocab_size=len(vocab),
            n_positions=32,
            n_embd=16,
            n_layer=1,
            n_head=2,
            eos_token_id=1,
            pad_token_id=0,
        )
    ).save_pretrained(base)
    path = tmp_path / "training.jsonl"
    row = (
        {"prompt": "hello ", "completion": "good <eos>"}
        if method == "sft"
        else {
            "prompt": "hello ",
            "chosen": "good <eos>",
            "rejected": "bad <eos>",
        }
    )
    path.write_text(json.dumps(row) + "\n")
    config = {
        "method": method,
        "base_model_path": str(base),
        "base_model_sha256": inspect_model(base)["sha256"],
        "dataset_path": str(path),
        "dataset_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "output_path": str(tmp_path / "output"),
        "max_steps": 2,
        "max_length": 32,
        "lora_rank": 2,
        "learning_rate": 0.0002,
        "batch_size": 1,
        "gradient_accumulation_steps": 1,
    }
    if chat_template:
        config["enable_thinking"] = False
    if method == "reward":
        config.update(feedback_origin="synthetic", feedback_ref="local randomized CPU smoke test")
    config = authorize(config)
    report = train(config)
    if chat_dpo:
        (pair,) = processed
        assert pair["prompt_ids"] == [vocab["hello"], vocab["assistant"]]
        assert pair["chosen_ids"] == [vocab["good"], tokenizer.eos_token_id]
        assert pair["rejected_ids"] == [vocab["bad"], tokenizer.eos_token_id]
    from faraday_compute.training_metrics import collect_metrics

    metrics = collect_metrics(tmp_path / "output", config["artifact_binding"])
    assert metrics["state"] == "reported"
    assert metrics["snapshot"]["steps"] == 2 and metrics["snapshot"]["optimizer_finished"]
    assert [p["step"] for p in metrics["snapshot"]["points"]] == [1, 2]
    assert all("loss" in p["values"] for p in metrics["snapshot"]["points"])
    assert report["steps"] == 2 and math.isfinite(report["training_loss"])
    assert report["base_model_sha256"] == config["base_model_sha256"]
    assert (tmp_path / "output/merged/config.json").exists()
    assert (tmp_path / "output/adapter/adapter_model.safetensors").exists()
    artifact = verify(
        tmp_path / "output",
        TrainingBinding.model_validate(config["artifact_binding"]),
        report["artifact_sha256"],
    )
    assert artifact["model"]["sha256"] == report["model_sha256"]
    assert artifact["training"]["method"] == method
    assert artifact["state"] == "requires_evaluation"
    model_class = AutoModelForSequenceClassification if method == "reward" else AutoModelForCausalLM
    restored = model_class.from_pretrained(
        tmp_path / "output/merged",
        local_files_only=True,
        trust_remote_code=False,
        use_safetensors=True,
        use_kernels=False,
    )
    inputs = tokenizer("hello", return_tensors="pt")
    if method == "reward":
        assert artifact["kind"] == "reward-model"
        assert restored(**inputs).logits.shape == (1, 1)
    else:
        assert artifact["kind"] == "causal-lm"
        assert restored.generate(**inputs, max_new_tokens=1, do_sample=False).shape[1] == 2
    with pytest.raises(ValueError, match="empty"):
        train(config)
    if method == "reward":
        from faraday_compute.reward_artifact import verify_reward

        reward = tmp_path / "output/merged"
        manifest = verify_reward(reward, report["reward_model_sha256"])
        assert manifest["dataset_sha256"] == config["dataset_sha256"]
        prompts = tmp_path / "prompts.jsonl"
        prompts.write_text(json.dumps({"prompt": "hello "}) + "\n")
        rl_config = {
            **config,
            "method": "grpo",
            "output_path": str(tmp_path / "rl-output"),
            "dataset_path": str(prompts),
            "dataset_sha256": hashlib.sha256(prompts.read_bytes()).hexdigest(),
            "reward_model_path": str(reward),
            "reward_model_sha256": report["reward_model_sha256"],
            "gradient_accumulation_steps": 2,
            "num_generations": 2,
            "max_completion_length": 4,
            "kl_beta": 0.04,
        }
        rl_config = authorize(rl_config)
        rl_report = train(rl_config)
        rl_metrics = collect_metrics(tmp_path / "rl-output", rl_config["artifact_binding"])
        assert rl_metrics["snapshot"]["steps"] == 2
        assert rl_metrics["snapshot"]["optimizer_finished"]
        assert all("reward" in p["values"] for p in rl_metrics["snapshot"]["points"])
        assert rl_report["steps"] == 2 and math.isfinite(rl_report["training_loss"])
        assert rl_report["learning_kind"] == "synthetic_reward_rl"
        assert (tmp_path / "rl-output/merged/model.safetensors").exists()
        rl_artifact = verify(
            tmp_path / "rl-output",
            TrainingBinding.model_validate(rl_config["artifact_binding"]),
            rl_report["artifact_sha256"],
        )
        assert rl_artifact["kind"] == "causal-lm"
        assert rl_artifact["training"]["learning_kind"] == "synthetic_reward_rl"
        assert rl_artifact["training"]["reward_model_sha256"] == report["reward_model_sha256"]
