"""Timed greedy decoding, without labels, fallback models or cached answers."""

from time import perf_counter

from .plan import PrefixPool, batches


def render(tok, prompts, maximum):
    text = tok.apply_chat_template(
        [[{"role": "user", "content": p}] for p in prompts],
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    rows = tok(text, add_special_tokens=False, return_attention_mask=False)["input_ids"]
    if len(rows) != len(prompts) or any(not row or len(row) + maximum > 2048 for row in rows):
        raise ValueError("Unexpected prompt length")
    return rows


def measure(engine, tok, prompts, width, mode, maximum=8, *, prefill=None, calibration=None):
    t0 = perf_counter()
    if calibration is not None:
        prefill = calibration.bind(prompts)
    extra = {} if prefill is None else {"prefill": prefill}
    ids = render(tok, prompts, maximum)
    prep = perf_counter() - t0
    plan = list(batches(ids, width, mode, output=maximum))
    pool = None
    if mode == "grouped" and len(plan) > 1 and prefill is None:
        pool = PrefixPool(ids, plan)
        if max(pool.remaining.values(), default=0) > 1:
            extra["prefixes"] = pool
    answers = [None] * len(ids)
    spans = []
    eos = tok.eos_token_id
    pad = tok.pad_token_id if tok.pad_token_id is not None else eos
    for block in plan:
        at = perf_counter()
        reused = pool.reused if pool else 0
        seqs = engine.decode(ids, block, pad, eos, maximum, mode != "off", **extra)
        texts = tok.batch_decode(seqs, skip_special_tokens=True)
        duration = perf_counter() - at
        spans.append(
            {
                "seconds": duration,
                "rows": len(block.indices),
                "kv_reuse": block.reused_tokens + (pool.reused - reused if pool else 0),
                "padding": sum(block.padding),
            }
        )
        for index, text, tokens in zip(block.indices, texts, seqs, strict=True):
            if not tokens or len(tokens) > maximum or eos in tokens[:-1]:
                raise ValueError("Invalid token stream")
            answers[index] = {
                "batch": len(spans) - 1,
                "output": text,
                "tokens": len(tokens),
                "stop": tokens[-1] == eos,
            }
    if any(x is None for x in answers):
        raise ValueError("Incomplete model response")
    return {
        "seconds": perf_counter() - t0,
        "encode_s": prep,
        "batches": spans,
        "answers": answers,
        "prompt_tokens": sum(map(len, ids)),
        "width": width,
        "mode": mode,
    }
