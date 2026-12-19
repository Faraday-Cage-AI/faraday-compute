"""Greedy, completion-aware development checks on real local checkpoints."""

import math
import time

from ..environment_runtime import ReplaySession, parse_action
from ..evaluator import score_answer
from ..text_training import prompt_tokens
from ..workflow_policy import prompt_ids
from .contracts import LostCase
from .search import Measurement


def decoder(path, profile, metric):
    import torch
    from transformers import AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer

    opts = dict(local_files_only=True, trust_remote_code=False)
    tokenizer = AutoTokenizer.from_pretrained(path, **opts)
    if tokenizer.eos_token_id is None:
        raise ValueError("Evaluation needs an EOS token")
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    cls = AutoModelForSequenceClassification if metric == "preference" else AutoModelForCausalLM
    cuda = torch.cuda.is_available()
    model = (
        cls.from_pretrained(
            path,
            **opts,
            use_safetensors=True,
            use_kernels=False,
            attn_implementation="eager",
            dtype=torch.bfloat16 if cuda and torch.cuda.is_bf16_supported() else torch.float32,
        )
        .to("cuda" if cuda else "cpu")
        .eval()
    )
    limit = min(
        profile.max_length, getattr(model.config, "max_position_embeddings", profile.max_length)
    )

    def generate(prompt, *, usage=None):
        if not prompt or len(prompt) + profile.max_completion_length > limit:
            raise ValueError("A development example exceeds the reviewed context limit")
        ids = torch.tensor([prompt], device=model.device)
        answer = model.generate(
            input_ids=ids,
            attention_mask=torch.ones_like(ids),
            do_sample=False,
            num_beams=1,
            max_new_tokens=profile.max_completion_length,
            pad_token_id=tokenizer.pad_token_id,
            eos_token_id=tokenizer.eos_token_id,
            use_cache=True,
        )[0, len(prompt) :].tolist()
        if usage is not None:
            usage["input_tokens"] += len(prompt)
            usage["output_tokens"] += len(answer)
        if not answer or answer[-1] != tokenizer.eos_token_id:
            return None
        return tokenizer.decode(
            answer[:-1], skip_special_tokens=True, clean_up_tokenization_spaces=False
        )

    def reward(prompt, answer):
        if not answer.endswith(tokenizer.eos_token):
            answer += tokenizer.eos_token
        ids = tokenizer(prompt + answer)["input_ids"]
        if not ids or len(ids) > limit:
            raise ValueError("Preference does not fit")
        value = model(input_ids=torch.tensor([ids], device=model.device)).logits.item()
        if not math.isfinite(value):
            raise ValueError("Invalid reward")
        return value

    return tokenizer, generate, reward


def text_ids(tokenizer, method, prompt):
    # TRL consumes plain prompts for DPO and learned-reward GRPO.
    if method == "sft":
        return prompt_tokens(tokenizer, prompt, False)
    return tokenizer(prompt)["input_ids"]


def replay_verdict(row, generate, tokenizer):
    """Return only the first failed action, without echoing its arguments or result."""
    session = ReplaySession(row)
    for step in range(1, 2 + len(row["calls"])):
        answer = generate(prompt_ids(tokenizer, session.messages))
        if answer is None:
            return "truncated", step
        try:
            action = parse_action(answer)
            session.step(action)
        except (TypeError, ValueError, RecursionError):
            return "invalid_action", step
        if session.status == "out_of_coverage":
            if session.position >= len(row["calls"]):
                return "extra_tool", step
            expected = row["calls"][session.position]["name"]
            return ("wrong_tool" if action["tool"] != expected else "wrong_arguments"), step
        if session.status != "running":
            return (None if session.status == "passed" else session.status), step
    return "step_limit", step


def score(path, profile, metric, rows, *, required_count=0, explain=False):
    import torch

    tokenizer, generate, reward = decoder(path, profile, metric)

    def check(row):
        if metric == "preference":
            win = reward(row["input"], row["expected"]) > reward(row["input"], row["rejected"])
            return (None if win else "preference"), None
        if metric == "replay":
            return replay_verdict(row, generate, tokenizer)
        ids = text_ids(tokenizer, profile.method, row["input"])
        answer = generate(ids)
        if answer is None:
            return "truncated", None
        return (None if score_answer(answer, row["expected"], metric) else "incorrect"), None

    passed, latencies, failures = [], [], []
    count = len(rows) - required_count
    with torch.inference_mode():
        for i, row in enumerate(rows, 1):
            started = time.perf_counter()
            reason, step = check(row)
            passed.append(reason is None)
            latencies.append((time.perf_counter() - started) * 1000)
            if explain and reason and i <= count:
                failures.append(LostCase(position=i, reason=reason, step=step))
    # Share the model load, never the denominators or timing windows.
    regular = Measurement.collect(passed[:count], latencies[:count])
    required = Measurement.collect(passed[count:], latencies[count:]) if required_count else None
    return Measurement(
        regular.passed, regular.score, required.score if required else None, tuple(failures)
    )
