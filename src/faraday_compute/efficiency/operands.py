"""One decoder pass selects an operation and distinct integer fields.

The backbone includes the existing merged LoRA. Fit the two small linear
readouts on annotated training rows only. Keep raw integers out of the fit.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from itertools import permutations
from time import perf_counter

from . import field_kernel, phrases, record_cpu
from .records import GLOSSARY_KERNELS, OPERATIONS, ROLE_KERNELS, Record, supported_depth

# The states after a quantity also encode short right-hand descriptions.
_OFFSETS = (0, 2, 5)


@dataclass(frozen=True)
class EarlyReadout:
    """Trim the verified merged model before materializing decoder weights.

    Read raw intermediate states, without applying an end-of-model norm
    to a different layer. This model is never used for generation.
    """

    depth: int
    kernel: str | None = None

    def trim(self, net):
        if self.kernel not in (
            None,
            "compact",
            "attention",
            "phrases",
            "dictionary",
            *GLOSSARY_KERNELS,
        ):
            raise ValueError("Unknown field kernel")
        if not supported_depth(self.kernel, self.depth):
            raise ValueError("Unsupported layer count for this field reader")
        total = len(net.model.layers)
        if not 1 <= self.depth < total:
            raise ValueError("Expected an intermediate layer")
        net.model.layers = net.model.layers[: self.depth]
        info = dict(document_layers=self.depth, total_layers=total)
        if self.kernel:
            info["field_kernel"] = self.kernel
        return info

    def metal(self, net):
        import mlx.nn as nn

        info = self.trim(net)
        net.model.norm = nn.Identity()
        net.lm_head = None
        return info

    def torch(self, net):
        import torch

        info = self.trim(net)
        net.config.num_hidden_layers = self.depth
        if getattr(net.config, "layer_types", None):
            net.config.layer_types = net.config.layer_types[: self.depth]
        net.model.norm = torch.nn.Identity()
        net.set_output_embeddings(None)
        return info


def render(tok, records):
    inputs = tok(
        [r.template for r in records],
        add_special_tokens=False,
        return_attention_mask=False,
        return_offsets_mapping=True,
    )
    ids = inputs["input_ids"]
    n = max(map(len, ids))
    if n > 512:
        raise ValueError("Record exceeds context")
    points = []
    for row, spans, record in zip(ids, inputs["offset_mapping"], records, strict=True):
        markers = [i for i, (a, b) in enumerate(spans) if "0" in record.template[a:b]]
        if len(markers) != len(record.numbers):
            raise ValueError("Expected distinct number tokens")
        last = len(row) - 1
        points.append([last] + [min(last, i + j) for i in markers for j in _OFFSETS])
    return [row + [0] * (n - len(row)) for row in ids], points, sum(map(len, ids))


def extract(engine, tok, records, backend):
    """Right padding follows every read position, so the causal mask suffices."""
    import numpy as np

    tokens, positions, count = render(tok, records)
    ii = [i for i, p in enumerate(positions) for _ in p]
    jj = [j for p in positions for j in p]
    model = engine.model
    kernel = engine.head.kernel if isinstance(engine.head, EarlyReadout) else None
    if backend == "metal":
        import mlx.core as mx

        if kernel:
            selected = field_kernel.metal(
                model, tokens, ii, jj, attention_only=kernel == "attention"
            )
        else:
            states = model.model(mx.array(tokens))
            selected = states[mx.array(ii), mx.array(jj)]
        values = np.asarray(selected.astype(mx.float32))
    elif backend == "cuda":
        import torch

        with torch.inference_mode():
            if kernel:
                selected = field_kernel.cuda(
                    model, tokens, ii, jj, attention_only=kernel == "attention"
                )
            else:
                states = model.model(
                    input_ids=torch.tensor(tokens, device=model.device), use_cache=False
                ).last_hidden_state
                selected = states[ii, jj]
            values = selected.float().cpu().numpy()
    else:
        raise ValueError("Unknown backend")
    if not np.isfinite(values).all():
        raise ValueError("Non-finite document states")
    return values, count, len(tokens) * len(tokens[0]) - count


def features(records, states):
    import numpy as np

    sizes = np.asarray([len(r.numbers) for r in records])
    starts = np.cumsum(np.r_[0, (sizes * len(_OFFSETS) + 1)[:-1]])
    keep = np.ones(len(states), dtype=bool)
    keep[starts] = False
    spans = states[keep].reshape(sizes.sum(), len(_OFFSETS), -1)
    pooled = np.add.reduceat(spans[:, -1, :], np.cumsum(np.r_[0, sizes[:-1]]), axis=0)
    documents = np.hstack([states[starts], pooled / sizes[:, None]]).astype(np.float32)
    return documents, spans.reshape(len(spans), -1), sizes


def _ridge(x, y):
    import numpy as np

    center = x.mean(axis=0)
    scale = np.maximum(x.std(axis=0), 1e-5)
    normalized = np.clip((x - center) / scale, -5, 5) / np.float32(np.sqrt(x.shape[1]))
    kernel = normalized @ normalized.T
    kernel.flat[:: len(kernel) + 1] += 0.1
    weights = normalized.T @ np.linalg.solve(kernel, y)
    if not np.isfinite(weights).all():
        raise ValueError("Invalid fit")
    return center, scale, weights


def _apply(x, model):
    import numpy as np

    center, scale, weights = model
    return (np.clip((x - center) / scale, -5, 5) / np.float32(np.sqrt(x.shape[1]))) @ weights


def fit(examples, states):
    import numpy as np

    records, ops, slots = zip(*examples, strict=True)
    docs, spans, sizes = features(records, states)
    target = np.eye(len(OPERATIONS), dtype=np.float32)[[OPERATIONS.index(op) for op in ops]]
    labels = np.zeros((len(spans), 3), dtype=np.float32)
    start = 0
    for size, indices in zip(sizes, slots, strict=True):
        for j, pos in enumerate(indices):
            labels[start + pos, j] = 1
        start += size
    return _ridge(docs, target), _ridge(spans, labels)


@lru_cache(maxsize=16)
def _assignments(n, size):
    import numpy as np

    return np.array(list(permutations(range(n), size)))


def predict(model, records, states):
    import numpy as np

    docs, spans, sizes = features(records, states)
    ids = _apply(docs, model[0]).argmax(axis=-1)
    scores = _apply(spans, model[1])
    if not np.isfinite(scores).all():
        raise ValueError("Invalid field scores")
    result = []
    pos = 0
    for record, index, n in zip(records, ids, sizes, strict=True):
        op = OPERATIONS[index]
        count = 2 if op == "repair" else 3
        choices = _assignments(int(n), count)
        if len(choices):
            totals = scores[pos + choices, np.arange(count)].sum(axis=-1)
            result.append(record.execute(op, choices[totals.argmax()].tolist()))
        else:
            result.append(None)
        pos += n
    return result


def train(engine, tok, examples, backend):
    import numpy as np

    kernel = getattr(getattr(engine, "head", None), "kernel", None)
    if kernel in (
        "phrases",
        "dictionary",
        *GLOSSARY_KERNELS,
    ):
        return phrases.fit(engine, tok, examples, backend, by_operation=kernel in ROLE_KERNELS)
    records = [x[0] for x in examples]
    blocks = [batch[0] for batch in _blocks(engine, tok, records, backend, 16)]
    return fit(examples, np.vstack(blocks))


def _blocks(engine, tok, records, backend, width):
    for i in range(0, len(records), width):
        yield extract(engine, tok, records[i : i + width], backend)


def measure(engine, tok, prompts, width, model, backend):
    start = perf_counter()
    batches, answers = [], []
    real = 0
    # Bound each activation batch at 8192 positions, including padding.
    # A new cache for each pass, including repeats of the same set. No changes
    # to the fitted reader, the export, or other tenants' vocabulary.
    memo = phrases.PassMemo() if isinstance(model, phrases.Reader) else None
    step = min(width, 16)
    for i in range(0, len(prompts), step):
        at = perf_counter()
        records = [Record.parse(p) for p in prompts[i : i + step]]
        if memo is not None:
            pairs, count, pad = phrases.batch(engine, tok, records, model, backend, memo=memo)
            outputs = [record_cpu.decode_phrases(r, p) for r, p in zip(records, pairs, strict=True)]
        else:
            x, count, pad = extract(engine, tok, records, backend)
            outputs = predict(model, records, x)
        real += count
        for obj in outputs:
            out = json.dumps(obj, separators=(",", ":"))
            answers.append(dict(output=out, tokens=0, stop=True, batch=len(batches)))
        batches.append(
            dict(seconds=perf_counter() - at, rows=len(records), kv_reuse=0, padding=pad)
        )
    return dict(
        seconds=perf_counter() - start,
        batches=batches,
        answers=answers,
        prompt_tokens=real,
        width=width,
        mode="operands",
        **(dict(encoded_words=memo.encoded, reused_words=memo.reused) if memo is not None else {}),
    )
