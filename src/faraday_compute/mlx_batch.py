"""Greedy Qwen3 inference on one local, authorized batch. MLX is optional."""

from dataclasses import dataclass
from time import perf_counter

from .packed_inference import Prediction, _validate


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


def generate_local(
    model,
    tokenizer,
    conversations: list[list[dict[str, str]]],
    *,
    max_tokens: int,
    reuse_prefix: bool = False,
    prefill_size: int = 8,
    batch_size: int = 48,
) -> LocalBatch:
    """Run one bounded call on a loaded MLX-LM Qwen3 model and its HF tokenizer.

    Use one trusted model and caller per worker. No prefix, answer or token
    history is retained across calls. Timings include tokenization and assembly.
    """
    if any(type(v) is not int for v in (max_tokens, prefill_size, batch_size)) or not (
        1 <= max_tokens <= 256 and 1 <= prefill_size <= batch_size <= 64
    ):
        raise ValueError("Invalid output limit or batch sizes")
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
    from mlx_lm.models.cache import make_prompt_cache

    mx.synchronize()
    start = perf_counter()
    ids = _encode(tokenizer, conversations, max_tokens, context)
    groups = _prefix_groups(ids) if reuse_prefix else []
    pending = list(ids)
    skipped = [0] * len(ids)
    caches = [None] * len(ids)
    for width, members in groups:
        prefix = ids[members[0]][:width]
        cache = make_prompt_cache(model)
        model(mx.array([prefix]), cache=cache)
        mx.eval([layer.state for layer in cache])
        for j, index in enumerate(members):
            if ids[index][:width] != prefix or len(ids[index]) <= width:
                raise RuntimeError("Invalid token prefix")
            pending[index] = ids[index][width:]
            caches[index] = cache
            # Count the shared work once against the representative.
            skipped[index] = width if j else 0

    order = sorted(range(len(ids)), key=lambda i: len(ids[i]))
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
            caches=[caches[i] for i in order] if groups else None,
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
                replies[i] = Prediction(
                    tokenizer.decode(outputs[i]), finish, len(ids[i]), len(outputs[i]), skipped[i]
                )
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
