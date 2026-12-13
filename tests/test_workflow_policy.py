"""Small real LoRA gradients with deterministic action sampling for reward coverage."""

import json

import pytest

from faraday_compute.workflow_policy import optimize
from faraday_compute.workflow_training import NoRewardSignalError

ACTIONS = ['{"arguments":{},"tool":"erp.read"}', '{"final":"hold"}', '{"final":"release"}']


class Tokens:
    eos_token_id = 1
    pad_token_id = 0

    def apply_chat_template(self, messages, **kwargs):
        assert kwargs["enable_thinking"] is False
        return [6] if len(messages) == 1 else [6, 2, 7]

    def encode(self, action, **kwargs):
        return [ACTIONS.index(action) + 2]

    def decode(self, tokens, **kwargs):
        return ACTIONS[tokens[0] - 2]


@pytest.mark.parametrize("mode", ["sft_env", "grpo_env", "no_signal"])
def test_workflow_updates_and_signal_gate(tmp_path, monkeypatch, mode):
    torch = pytest.importorskip("torch")
    pytest.importorskip("peft")
    from peft import LoraConfig, PeftModelForCausalLM
    from transformers import GPT2Config, GPT2LMHeadModel

    torch.manual_seed(7)
    model = GPT2LMHeadModel(
        GPT2Config(
            vocab_size=8,
            n_positions=16,
            n_embd=16,
            n_layer=1,
            n_head=2,
            bos_token_id=1,
            eos_token_id=1,
            pad_token_id=0,
        )
    )
    adapter = LoraConfig(r=2, lora_alpha=4, target_modules="all-linear", task_type="CAUSAL_LM")
    case = {
        "id": "order",
        "input": "Status?",
        "calls": [
            {
                "name": "erp.read",
                "arguments": {},
                "result": {"status": "hold"},
                "description": "Read order",
            }
        ],
        "expected": "hold",
        "metric": "exact_match",
    }
    config = dict(
        method="sft_env" if mode == "sft_env" else "grpo_env",
        max_steps=2,
        batch_size=2,
        gradient_accumulation_steps=1,
        num_generations=2,
        max_length=16,
        max_completion_length=4,
        learning_rate=0.0002,
        kl_beta=0.001,
    )
    samples = []

    def sample(self, *, input_ids, **kw):
        assert kw["do_sample"]
        samples.append(input_ids.shape[1])
        # First request must use the tool. On the second branch, vary only the final answer.
        next_ids = [2, 2] if input_ids.shape[1] == 1 else [3, 3 if mode == "no_signal" else 4]
        return torch.cat(
            [input_ids, torch.tensor([[k, 1] for k in next_ids], device=input_ids.device)], dim=1
        )

    monkeypatch.setattr(PeftModelForCausalLM, "generate", sample)
    if mode == "no_signal":
        with pytest.raises(NoRewardSignalError):
            optimize(model, Tokens(), adapter, [case], config, None, tmp_path)
        assert not (tmp_path / "adapter").exists()
        return

    trained, result, counts = optimize(model, Tokens(), adapter, [case], config, None, tmp_path)
    assert result.global_step == 2
    assert any(torch.count_nonzero(p) for name, p in trained.named_parameters() if "lora_B" in name)
    if mode == "grpo_env":
        assert samples == [1, 3]
        assert (
            counts["supervised_steps"]
            == counts["groups_with_reward_contrast"]
            == counts["policy_updates"]
            == 1
        )
        assert counts["rollouts"] == 2 and counts["passed_rollouts"] == 1
    else:
        assert not samples and counts["policy_updates"] == 0 and counts["supervised_steps"] == 2
    metrics = json.loads((tmp_path / "training-metrics.json").read_text())
    assert metrics["optimizer_finished"] and metrics["steps"] == 2
