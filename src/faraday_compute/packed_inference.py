"""Greedy offline text inference on one already loaded vLLM model.

The caller owns the model, resource limits and input authorization. Each call
covers exactly one customer's file and creates a fresh cache namespace.
"""

import secrets
from dataclasses import dataclass
from time import perf_counter
from typing import Literal

_MAX_MESSAGES = 20


@dataclass(frozen=True, slots=True)
class Prediction:
    text: str
    finish: str
    input_tokens: int
    output_tokens: int
    cached_tokens: int | None


@dataclass(frozen=True, slots=True)
class PackedResult:
    rows: tuple[Prediction, ...]
    batch_seconds: tuple[float, ...]
    preparation_seconds: float


def _validate(chat):
    if type(chat) is not list or not 1 <= len(chat) <= _MAX_MESSAGES:
        raise ValueError("Expected a bounded text conversation")
    expected = "user"
    for i, msg in enumerate(chat):
        if type(msg) is not dict or msg.keys() != {"role", "content"}:
            raise ValueError("Expected role and text content")
        text = msg["content"]
        if type(text) is not str or len(text) > 128000 or not text.strip():
            raise ValueError("Expected nonblank text within the message limit")
        if i == 0 and msg["role"] == "system":
            continue
        if msg["role"] != expected:
            raise ValueError("Expect alternating user and assistant messages")
        expected = "assistant" if expected == "user" else "user"
    if expected != "assistant":
        raise ValueError("End each conversation with a user message")


def _prediction(out, tokens):
    if list(out.prompt_token_ids) != tokens or len(out.outputs) != 1 or not out.finished:
        raise ValueError("Unexpected completion in packed inference")
    item = out.outputs[0]
    if item.finish_reason not in ("stop", "length") or type(item.text) is not str:
        raise ValueError("Invalid completion from the model")
    cached = getattr(out, "num_cached_tokens", None)
    return Prediction(item.text, item.finish_reason, len(tokens), len(item.token_ids), cached)


def generate_packed(
    engine,
    conversations: list[list[dict[str, str]]],
    *,
    width: int = 128,
    max_tokens: int = 32,
    context_limit: int,
    enable_thinking: bool = False,
    batch_order: Literal["prefix", "length"] = "prefix",
) -> PackedResult:
    """Group by shared prefix or input token count and restore input order.

    Requires the synchronous vLLM LLM interface with cache salt support.
    Try length ordering for mixed files with little prefix reuse. Measure
    throughput and check outputs before changing the scheduling policy.
    Every input is evaluated, including duplicate prompts. No retries, tenant
    mixing, answer memoization, truncation, or model fallback. Caller must
    check finish status before using the predictions.
    """
    started = perf_counter()
    if type(conversations) is not list or not 1 <= len(conversations) <= 1024:
        raise ValueError("Supply 1 to 1024 conversations from one file")
    if type(width) is not int or not 1 <= width <= 512:
        raise ValueError("Invalid scheduling width")
    if type(batch_order) is not str or batch_order not in ("prefix", "length"):
        raise ValueError("Expected prefix or length batch order")
    if (
        type(max_tokens) is not int
        or type(context_limit) is not int
        or not 1 <= max_tokens < context_limit
        or type(enable_thinking) is not bool
    ):
        raise ValueError("Invalid request limits")
    for chat in conversations:
        _validate(chat)
    tokenizer = engine.get_tokenizer()
    prompts = [
        tokenizer.apply_chat_template(
            chat, tokenize=False, add_generation_prompt=True, enable_thinking=enable_thinking
        )
        for chat in conversations
    ]
    ids = tokenizer(prompts, add_special_tokens=False, return_attention_mask=False)["input_ids"]
    if len(ids) != len(conversations) or any(
        not x or len(x) + max_tokens > context_limit for x in ids
    ):
        raise ValueError("File exceeds the model context or did not tokenize correctly")

    from vllm import SamplingParams

    params = SamplingParams(temperature=0, max_tokens=max_tokens)
    if batch_order == "length":
        order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
    else:
        order = sorted(range(len(ids)), key=ids.__getitem__)
    salt = secrets.token_hex(32)
    prepared = perf_counter() - started
    batches = []
    results = {}
    for first in range(0, len(order), width):
        t = perf_counter()
        block = order[first : first + width]
        inputs = [dict(prompt_token_ids=ids[i], cache_salt=salt) for i in block]
        outputs = engine.generate(inputs, params, use_tqdm=False)
        for i, out in zip(block, outputs, strict=True):
            results[i] = _prediction(out, ids[i])
        batches.append(perf_counter() - t)
    return PackedResult(tuple(results[i] for i in range(len(order))), tuple(batches), prepared)
