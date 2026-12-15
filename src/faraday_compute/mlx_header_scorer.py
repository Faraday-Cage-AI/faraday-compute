"""Local scoring for Qwen3 on Apple silicon with optional MLX dependencies."""

from dataclasses import dataclass

from .header_scorer import _HeaderScorer


class _Prefix:
    """One MLX-LM attention layer. A suffix can only read its own prefix."""

    def __init__(self, padding, *, parent=None, owners=None):
        self.padding = padding
        self.parent = parent
        self.owners = owners
        self.width = 0 if parent is None else parent.kv[0].shape[2]
        self.offset = self.width - padding

    def make_mask(self, length, **kwargs):
        from mlx_lm.models.base import create_causal_mask

        return create_causal_mask(length, offset=self.width, left_padding=self.padding)

    def update_and_fetch(self, keys, values):
        import mlx.core as mx

        if self.parent is None:
            self.kv = (keys, values)
            return self.kv
        # Append once without mutating the originals. Another length bucket
        # may have a different set of owners or order.
        return tuple(
            mx.concatenate((prefix[self.owners], suffix), axis=2)
            for prefix, suffix in zip(self.parent.kv, (keys, values), strict=True)
        )


def _letter_weights(mx, output, letters):
    if "bias" in output:
        raise ValueError("Use a bias-free output layer")
    weights = output.weight[letters]
    if weights.dtype == mx.uint32:
        if output.mode != "affine" or output.bits not in (4, 8):
            raise ValueError("Use 4-bit or 8-bit affine output weights")
        weights = mx.dequantize(
            weights,
            output.scales[letters],
            output.biases[letters],
            group_size=output.group_size,
            bits=output.bits,
        )
    return weights.astype(mx.float32)


@dataclass(frozen=True, slots=True)
class MLXHeaderScorer(_HeaderScorer):
    """Score letters with an already loaded, unsharded MLX-LM Qwen3 decoder.

    Supply a model in eval mode and the checkpoint's Transformers tokenizer.
    Supports floating point and affine 4-bit and 8-bit weight quantization.
    A fixed decoder_depth is opt-in. It changes predictions and keeps the
    full model resident. Validate on held-out layouts before using it.
    Call serially. No model inputs, logits or cache survive in this scorer.
    """

    def _compute(self, packs, letters, pad):
        import mlx.core as mx
        from mlx_lm.models.qwen3 import Model

        model = self.model
        if (
            type(model) is not Model
            or model.training
            or getattr(model.args, "sliding_window", None)
        ):
            raise ValueError("Expected an MLX-LM Qwen3 in evaluation mode with full attention")
        depth = self._depth(model.model)
        output = model.model.embed_tokens if model.args.tie_word_embeddings else model.lm_head
        size = model.args.vocab_size
        # Check every pack before using any IDs as MLX array indices.
        packs = tuple(packs)
        ids = (i for pack in packs for _, group in pack for row in group for i in row)
        if any(type(i) is not int or not 0 <= i < size for i in [pad, *letters]) or any(
            type(i) is not int or not 0 <= i < size for i in ids
        ):
            raise ValueError("Tokenizer IDs outside model vocabulary")
        head = _letter_weights(mx, output, mx.array(letters))
        scores = []
        for pack in packs:
            scores.extend(self._score_pack(mx, pack, head, pad, depth))
        return scores

    def _decode(self, ids, cache, depth):
        decoder = self.model.model
        if depth == len(decoder.layers):
            return decoder(ids, cache=cache)
        from mlx_lm.models.base import create_attention_mask

        # Give both the prefix and the suffix the same fixed layer count.
        # Avoid changing the shared decoder or relying on zip truncation.
        h = decoder.embed_tokens(ids)
        active = cache if cache is not None else [None] * depth
        mask = create_attention_mask(h, active[0])
        for block, kv in zip(decoder.layers[:depth], active, strict=True):
            h = block(h, mask, kv)
        return decoder.norm(h)

    def _score_pack(self, mx, pack, head, pad, depth):
        width = max(n for n, _ in pack)
        rows = [r[n:] for n, group in pack for r in group]
        if width:
            padding = mx.array([width - n for n, _ in pack])
            prefixes = [[pad] * (width - n) + group[0][:n] for n, group in pack]
            cache = [_Prefix(padding) for _ in range(depth)]
            self._decode(mx.array(prefixes), cache, depth)
            mx.eval([c.kv for c in cache])
            owners = [i for i, (_, group) in enumerate(pack) for _ in group]

        results = [None] * len(rows)
        for indices in self._batches(rows):
            active = None
            if width:
                parent = mx.array([owners[i] for i in indices])
                left = padding[parent]
                active = [_Prefix(left, parent=c, owners=parent) for c in cache]
            group = [rows[i] for i in indices]
            span = max(map(len, group))
            ids = mx.array([r + [pad] * (span - len(r)) for r in group])
            hidden = self._decode(ids, active, depth)
            last = mx.array([len(r) - 1 for r in group])
            state = hidden[mx.arange(len(group)), last].astype(mx.float32)
            for i, logits in zip(indices, (state @ head.T).tolist(), strict=True):
                results[i] = logits
        return results
