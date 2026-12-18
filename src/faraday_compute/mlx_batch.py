"""Greedy Qwen3 inference on one local, authorized batch. MLX is optional."""

from dataclasses import dataclass
from time import perf_counter
from typing import Literal

from .mlx_choices import choice_samplers
from .packed_inference import Prediction, _validate
from .scalar_completion import ScalarFormat

_INTEGER = ScalarFormat("integer")


@dataclass(frozen=True, slots=True)
class LocalBatch:
    rows: tuple[Prediction, ...]
    completion_seconds: tuple[float, ...]
    elapsed_seconds: float
    shared_groups: int
    prefill_tokens: int


def _prefix_groups(tokens: list[list[int]]) -> list[tuple[int, list[int]]]:
    """Choose disjoint spans in token order, with at least one token left to decode.

    Score a span by repeated real tokens. Prefer fewer caches at the same score.
    A shared prefix must save enough to justify a separate prefill and KV copy.
    """
    order = sorted(range(len(tokens)), key=tokens.__getitem__)
    common = [0]
    for i, j in zip(order, order[1:], strict=False):
        a, b = tokens[i], tokens[j]
        limit = min(len(a), len(b)) - 1
        common.append(next((k for k in range(limit) if a[k] != b[k]), limit))

    # best[end] covers order[:end]. The common length within any span
    # equals the shortest match between two of its adjacent rows.
    best = [(0, 0)]
    previous = []
    for end in range(1, len(order) + 1):
        score = best[-1]
        choice = (end - 1, 0)
        width = common[end - 1]
        for start in range(end - 2, -1, -1):
            width = min(width, common[start + 1])
            if width < 64:
                break
            saved = width * (end - start - 1)
            candidate = (best[start][0] + saved, best[start][1] - 1)
            if saved >= 448 and candidate > score:
                score = candidate
                choice = (start, width)
        previous.append(choice)
        best.append(score)
    groups = []
    end = len(order)
    while end:
        start, width = previous[end - 1]
        if width:
            groups.append((width, order[start:end]))
        end = start
    return groups


def _encode(tokenizer, conversations, maximum, context):
    if type(conversations) is not list or not 1 <= len(conversations) <= 64:
        raise ValueError("Provide 1 to 64 conversations from one authorized batch")
    for messages in conversations:
        _validate(messages)
    result = []
    for messages in conversations:
        # Rendering just the common messages may change the last turn.
        text = tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
        ids = tokenizer.encode(text, add_special_tokens=False)
        if not ids or len(ids) + maximum > context:
            raise ValueError("Conversation exceeds context limit")
        result.append(ids)
    if sum(len(row) + maximum for row in result) > 32768:
        raise ValueError("Split the batch into fewer messages")
    return result


def _cache_factory(model, cache_step):
    from mlx_lm.models.cache import make_prompt_cache

    if cache_step is None:
        return lambda: make_prompt_cache(model)

    from mlx_lm.models.cache import KVCache

    original = make_prompt_cache(model)
    if not original or any(type(layer) is not KVCache or not layer.empty() for layer in original):
        raise ValueError("Cache sizing requires ordinary empty Qwen3 KV caches")
    count = len(original)

    # The engine calls merge on the first layer cache in each group. Apply
    # the same growth interval to each new batched cache, local to this call.
    class LocalCache(KVCache):
        step = cache_step

        @classmethod
        def merge(cls, caches):
            merged = super().merge(caches)
            merged.step = cls.step
            return merged

    return lambda: [LocalCache() for _ in range(count)]


def _single_token_menu(tokenizer, choices):
    """After choice_samplers validates the menu, is every path one token then stop?"""
    first = choices[0]
    if type(first) is not tuple or any(row != first for row in choices):
        return None
    paths = [tokenizer.encode(label, add_special_tokens=False) for label in first]
    if any(len(path) != 1 for path in paths):
        return None
    # The constrained decoder breaks ties on the smallest legal token ID.
    return sorted((path[0], word) for path, word in zip(paths, first, strict=True))


def _score_labels(mx, model, ids, order, menu, pad, width, start):
    """One causal forward pass per group. After the first choice only stops are legal."""
    legal = mx.array([token for token, _ in menu])
    results = {}
    times = {}
    for offset in range(0, len(ids), width):
        indexes = order[offset : offset + width]
        rows = [ids[i] for i in indexes]
        size = len(rows[-1])  # Uncached prompts in increasing length order.
        # Causal attention hides right padding at every real prompt position.
        padded = mx.array([row + [pad] * (size - len(row)) for row in rows])
        hidden = model.model(padded)
        last = hidden[mx.arange(len(rows)), mx.array([len(row) - 1 for row in rows])]
        logits = (
            model.model.embed_tokens.as_linear(last)
            if model.args.tie_word_embeddings
            else model.lm_head(last)
        )
        # Use the same log-probabilities and legal tokens as BatchGenerator.
        scores = (logits - mx.logsumexp(logits, axis=-1, keepdims=True))[:, legal]
        chosen = mx.argmax(scores, axis=-1)
        finite = mx.all(mx.isfinite(scores))
        mx.eval(finite, chosen)
        if not finite.item():
            raise ValueError("Invalid local label scores")
        decisions = chosen.tolist()
        seconds = perf_counter() - start
        for i, index in zip(indexes, decisions, strict=True):
            results[i] = Prediction(menu[index][1], "stop", len(ids[i]), 1, 0)
            times[i] = seconds
    mx.synchronize()
    return LocalBatch(
        rows=tuple(results[i] for i in range(len(ids))),
        completion_seconds=tuple(times[i] for i in range(len(ids))),
        elapsed_seconds=perf_counter() - start,
        shared_groups=0,
        prefill_tokens=sum(map(len, ids)),
    )


def generate_local(
    model,
    tokenizer,
    conversations: list[list[dict[str, str]]],
    *,
    max_tokens: int,
    reuse_prefix: bool = False,
    prefill_size: int = 8,
    batch_size: int = 48,
    prefill_order: Literal["length", "remaining"] = "length",
    allowed_answers: list[tuple[str, ...] | Literal["integer"] | None] | None = None,
    cache_step: int | None = None,
    direct_labels: bool = False,
) -> LocalBatch:
    """Run one bounded call on a loaded MLX-LM Qwen3 model and its HF tokenizer.

    Use one trusted model and caller per worker. No prefix, answer or token
    history is retained across calls. Timings include tokenization and assembly.
    With "remaining", group by the length left after prefix sharing. Both
    schedules return rows and timings in the original caller order.
    Supply exact allowed strings per row for greedy constrained decoding, or
    "integer" to restrict a row to a signed integer of up to 18 digits.
    Pass None for ordinary greedy text. Labels are sequences of token IDs.
    cache_step sets the KV allocation increment in tokens. It does not
    truncate history or change the precision of any stored keys or values.
    With direct_labels, evaluate a shared single-token menu in one forward
    pass per group when possible. Other constraints use the regular decoder.
    """
    if any(type(v) is not int for v in (max_tokens, prefill_size, batch_size)) or not (
        1 <= max_tokens <= 256 and 1 <= prefill_size <= batch_size <= 64
    ):
        raise ValueError("Invalid output limit or batch sizes")
    if cache_step is not None and (
        type(cache_step) is not int or cache_step not in (16, 32, 64, 128, 256)
    ):
        raise ValueError("Expected cache step of 16, 32, 64, 128 or 256 tokens")
    if type(prefill_order) is not str or prefill_order not in ("length", "remaining"):
        raise ValueError("Expected length or remaining prefill order")
    if type(direct_labels) is not bool:
        raise ValueError("Expected a boolean label scoring option")
    if type(reuse_prefix) is not bool:
        raise ValueError("Expected a boolean prefix option")
    if getattr(model, "model_type", None) != "qwen3":
        raise ValueError("Use a local Qwen3 text model")
    args = getattr(model, "args", None)
    context = getattr(args, "max_position_embeddings", None)
    if type(context) is not int or context <= max_tokens:
        raise ValueError("Missing or invalid model context")
    stops = {
        tokenizer.eos_token_id,
        tokenizer.convert_tokens_to_ids("<|im_end|>"),
        tokenizer.convert_tokens_to_ids("<|endoftext|>"),
    }
    vocab = getattr(args, "vocab_size", None)
    if (
        type(vocab) is not int
        or len(stops) < 2
        or getattr(tokenizer, "unk_token_id", None) in stops
        or any(type(i) is not int or i < 0 or i >= vocab for i in stops)
    ):
        raise ValueError("Expected Qwen3 stop tokens")

    import mlx.core as mx
    from mlx_lm.generate import BatchGenerator

    mx.synchronize()
    start = perf_counter()
    ids = _encode(tokenizer, conversations, max_tokens, context)
    groups = _prefix_groups(ids) if reuse_prefix else []
    pending = list(ids)
    skipped = [0] * len(ids)
    caches = [None] * len(ids)
    for width, members in groups:
        prefix = ids[members[0]][:width]
        for j, index in enumerate(members):
            if ids[index][:width] != prefix or len(ids[index]) <= width:
                raise RuntimeError("Invalid token prefix")
            pending[index] = ids[index][width:]
            # Count the shared work once against the representative.
            skipped[index] = width if j else 0

    # Only the suffix needs prefill. Equal suffix lengths with similar cache
    # sizes also reduce left padding when the engine merges the key/value caches.
    order = sorted(
        range(len(ids)),
        key=lambda i: (
            len(pending[i]) if prefill_order == "remaining" else len(ids[i]),
            len(ids[i]),
        ),
    )
    options = {}
    if allowed_answers is not None:
        options["samplers"] = choice_samplers(
            mx, tokenizer, allowed_answers, order, stops, vocab, max_tokens
        )
        if direct_labels and not reuse_prefix:
            from mlx_lm.models.qwen3 import Model

            pad = getattr(tokenizer, "pad_token_id", None)
            if (
                type(model) is Model
                and not model.training
                and not getattr(args, "sliding_window", None)
                and type(pad) is int
                and 0 <= pad < vocab
                and max(map(len, ids)) <= 512
                and (menu := _single_token_menu(tokenizer, allowed_answers))
            ):
                width = min(prefill_size, 16, 2048 // max(map(len, ids)))
                return _score_labels(mx, model, ids, order, menu, pad, width, start)
    new_cache = _cache_factory(model, cache_step)
    for width, members in groups:
        cache = new_cache()
        model(mx.array([ids[members[0]][:width]]), cache=cache)
        mx.eval([layer.state for layer in cache])
        for index in members:
            caches[index] = cache
    if cache_step is not None:
        # Passing None would create an engine default for an unshared row.
        for i in order:
            if caches[i] is None:
                caches[i] = new_cache()
    generator = BatchGenerator(
        model,
        stop_tokens=[[t] for t in sorted(stops)],
        prefill_batch_size=prefill_size,
        completion_batch_size=batch_size,
    )
    replies = {}
    times = {}
    outputs = [[] for _ in ids]
    try:
        tickets = generator.insert(
            [pending[i] for i in order],
            [max_tokens] * len(ids),
            caches=[caches[i] for i in order] if groups or cache_step is not None else None,
            **options,
        )
        positions = dict(zip(tickets, order, strict=True))
        while events := generator.next_generated():
            for event in events:
                i = positions[event.uid]
                finish = event.finish_reason
                if finish != "stop":
                    outputs[i].append(event.token)
                if finish is None:
                    continue
                if finish not in ("stop", "length") or i in replies:
                    raise RuntimeError("Unexpected generation result")
                text = tokenizer.decode(outputs[i])
                choices = None if allowed_answers is None else allowed_answers[i]
                if choices == "integer":
                    if finish != "stop" or _INTEGER.match_literal(text) is None:
                        raise RuntimeError("Generation failed the integer answer constraint")
                elif choices is not None and (finish != "stop" or text not in choices):
                    raise RuntimeError("Generation failed the literal answer constraint")
                replies[i] = Prediction(text, finish, len(ids[i]), len(outputs[i]), skipped[i])
                times[i] = perf_counter() - start
    finally:
        generator.close()
    mx.synchronize()
    if len(replies) != len(ids):
        raise RuntimeError("Incomplete generation")
    return LocalBatch(
        rows=tuple(replies[i] for i in range(len(ids))),
        completion_seconds=tuple(times[i] for i in range(len(ids))),
        elapsed_seconds=perf_counter() - start,
        shared_groups=len(groups),
        prefill_tokens=sum(map(len, ids)) - sum(skipped),
    )
