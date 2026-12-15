"""Local scoring for Qwen3 on Apple silicon with optional MLX dependencies."""

from dataclasses import dataclass

from .header_scorer import _HeaderScorer
from .header_tree import _padded, _tree_batches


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


def _tree_attention(mx, attention, inputs, offsets, mask):
    """Apply the Qwen3 projections with an independent rotary position for each token."""
    batch, width, _ = inputs.shape

    def rotate(states):
        # MLX RoPE takes one offset per sequence. A length-one sequence per
        # token lets each branch start where the shared instruction ended.
        flat = states.reshape(batch * width, states.shape[2], 1, -1)
        return attention.rope(flat, offset=offsets).reshape(states.shape).transpose(0, 2, 1, 3)

    queries = attention.q_proj(inputs).reshape(batch, width, attention.n_heads, -1)
    keys = attention.k_proj(inputs).reshape(batch, width, attention.n_kv_heads, -1)
    values = attention.v_proj(inputs).reshape(batch, width, attention.n_kv_heads, -1)
    attended = mx.fast.scaled_dot_product_attention(
        rotate(attention.q_norm(queries)),
        rotate(attention.k_norm(keys)),
        values.transpose(0, 2, 1, 3),
        scale=attention.scale,
        mask=mask,
    )
    return attention.o_proj(attended.transpose(0, 2, 1, 3).reshape(batch, width, -1))


def _tree_scores(mx, decoder, trees, head, pad, depth):
    width = max(len(tree[0]) for tree in trees)
    ids = mx.array(_padded(trees, width, 0, pad))
    offsets = mx.array(_padded(trees, width, 1)).reshape(-1)
    owners = mx.array(_padded(trees, width, 2, -1))
    # Zero denotes this row's shared instruction. Causality also prevents
    # real tokens from seeing any right padding.
    same = owners[:, :, None] == owners[:, None, :]
    mask = mx.tril(same | (owners[:, None, :] == 0))[:, None]
    ends = mx.array([i * width + j for i, tree in enumerate(trees) for j in tree[3]])
    hidden = decoder.embed_tokens(ids)
    for block in decoder.layers[:depth]:
        inputs = block.input_layernorm(hidden)
        hidden = hidden + _tree_attention(mx, block.self_attn, inputs, offsets, mask)
        hidden = hidden + block.mlp(block.post_attention_layernorm(hidden))
    last = decoder.norm(hidden.reshape(len(trees) * width, -1)[ends])
    return (last.astype(mx.float32) @ head.T).tolist()


@dataclass(frozen=True, slots=True)
class MLXHeaderScorer(_HeaderScorer):
    """Score letters with an already loaded, unsharded MLX-LM Qwen3 decoder.

    Supply a model in eval mode and the checkpoint's Transformers tokenizer.
    Supports floating point and affine 4-bit and 8-bit weight quantization.
    A fixed decoder_depth is opt-in. It changes predictions and keeps the
    full model resident. Validate on held-out layouts before using it.
    With tree_attention, score a shared instruction and its isolated
    continuations in one masked pass. Compare timing and decisions on
    your device before enabling this in place of the prefix cache.
    Call serially. No model inputs, logits or cache survive in this scorer.
    """

    tree_attention: bool = False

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
        if type(self.tree_attention) is not bool:
            raise ValueError("Use a boolean tree_attention setting")
        if self.tree_attention:
            if not self.reuse_prefix or self.bucket_by_length:
                raise ValueError("Tree scoring needs prefix reuse and no suffix bucketing")
            scaling = model.args.rope_scaling or {}
            if scaling.get("rope_type", scaling.get("type", "default")) != "default":
                raise ValueError("Tree scoring requires default Qwen3 rotary positions")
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
            if self.tree_attention:
                for trees in _tree_batches(pack, self.max_batch_tokens):
                    scores.extend(_tree_scores(mx, model.model, trees, head, pad, depth))
            else:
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
