import hashlib
import json
import math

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


@pytest.mark.parametrize("method", ["sft", "dpo", "reward"])
def test_real_trl_training_on_tiny_local_model(tmp_path, method):
    pytest.importorskip("trl")
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Whitespace
    from transformers import GPT2Config, GPT2LMHeadModel, PreTrainedTokenizerFast

    from faraday_compute.model_snapshot import inspect_model
    from faraday_compute.training import train

    base = tmp_path / "base"
    base.mkdir()
    vocab = {word: i for i, word in enumerate(["<pad>", "<eos>", "<unk>", "hello", "good", "bad"])}
    raw = Tokenizer(WordLevel(vocab, unk_token="<unk>"))
    raw.pre_tokenizer = Whitespace()
    tokenizer = PreTrainedTokenizerFast(
        tokenizer_object=raw, pad_token="<pad>", eos_token="<eos>", unk_token="<unk>"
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
    if method == "reward":
        config.update(feedback_origin="synthetic", feedback_ref="local randomized CPU smoke test")
    report = train(config)
    assert report["steps"] == 2 and math.isfinite(report["training_loss"])
    assert report["base_model_sha256"] == config["base_model_sha256"]
    assert (tmp_path / "output/merged/config.json").exists()
    assert (tmp_path / "output/adapter/adapter_model.safetensors").exists()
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
        rl_report = train(rl_config)
        assert rl_report["steps"] == 2 and math.isfinite(rl_report["training_loss"])
        assert rl_report["learning_kind"] == "synthetic_reward_rl"
        assert (tmp_path / "rl-output/merged/model.safetensors").exists()
