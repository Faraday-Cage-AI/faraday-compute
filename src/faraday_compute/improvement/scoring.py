"""Greedy, completion-aware development checks on real local checkpoints."""

import math
import time

from ..environment_runtime import ReplaySession, parse_action
from ..evaluator import score_answer
from ..text_training import prompt_tokens
from ..workflow_policy import prompt_ids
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


def score(path, profile, metric, rows, *, required_count=0):
    import torch

    tokenizer, generate, reward = decoder(path, profile, metric)

    def check(row):
        if metric == "preference":
            return reward(row["input"], row["expected"]) > reward(row["input"], row["rejected"])
        if metric == "replay":
            session = ReplaySession(row)
            for _ in range(1 + len(row["calls"])):
                action = generate(prompt_ids(tokenizer, session.messages))
                if action is None:
                    return False
                try:
                    session.step(parse_action(action))
                except (TypeError, ValueError, RecursionError):
                    return False
                if session.status != "running":
                    return session.status == "passed"
            return False
        ids = text_ids(tokenizer, profile.method, row["input"])
        answer = generate(ids)
        return answer is not None and score_answer(answer, row["expected"], metric)

    passed, latencies = [], []
    with torch.inference_mode():
        for row in rows:
            started = time.perf_counter()
            passed.append(check(row))
            latencies.append((time.perf_counter() - started) * 1000)
    if not required_count:
        return Measurement.collect(passed, latencies)
    # Share the model load, never the denominators or timing windows.
    regular = Measurement.collect(passed[:-required_count], latencies[:-required_count])
    required = Measurement.collect(passed[-required_count:], latencies[-required_count:])
    return Measurement(regular.passed, regular.score, required.score)
