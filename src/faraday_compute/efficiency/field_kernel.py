"""Batch-local projections for a one-layer document reader.

Before the first attention, embeddings and Q/K/V projections depend only on
the token ID. Restore every position before RoPE and causal attention. After
the last attention, the output projection and MLP are pointwise, so we can
evaluate just the states consumed by the field and operation classifiers.
The attention-only alternative trains new readouts on the residual before
the MLP. There is no cross-request cache.
"""


def indices(tokens, rows, cols):
    import numpy as np

    ids = np.asarray(tokens, dtype=np.int32)
    unique, mapping = np.unique(ids, return_inverse=True)
    positions, restore = np.unique(np.asarray(rows) * ids.shape[1] + cols, return_inverse=True)
    i, j = np.divmod(positions, ids.shape[1])
    return unique, mapping.reshape(ids.shape), i, j, restore


def metal(net, tokens, rows, cols, *, attention_only=False):
    import mlx.core as mx

    dec = net.model
    (block,) = dec.layers
    att = block.self_attn
    unique, mapping, i, j, restore = (
        mx.array(x.astype("int32")) for x in indices(tokens, rows, cols)
    )
    inputs = dec.embed_tokens(unique)
    x = block.input_layernorm(inputs)
    q = att.q_proj(x).reshape(len(unique), att.n_heads, -1)
    k = att.k_proj(x).reshape(len(unique), att.n_kv_heads, -1)
    v = att.v_proj(x).reshape(len(unique), att.n_kv_heads, -1)
    if net.model_type == "qwen3":
        q, k = att.q_norm(q), att.k_norm(k)
    elif net.model_type != "nemotron":
        raise ValueError("Unsupported field decoder")
    context = mx.fast.scaled_dot_product_attention(
        att.rope(q[mapping].transpose(0, 2, 1, 3)),
        att.rope(k[mapping].transpose(0, 2, 1, 3)),
        v[mapping].transpose(0, 2, 1, 3),
        scale=att.scale,
        mask="causal",
    )
    selected = context.transpose(0, 2, 1, 3)[i, j].reshape(len(i), -1)
    h = inputs[mapping[i, j]] + att.o_proj(selected)
    if attention_only:
        return h[restore]
    return dec.norm(h + block.mlp(block.post_attention_layernorm(h)))[restore]


def cuda(net, tokens, rows, cols, *, attention_only=False):
    import torch
    from torch.nn.functional import scaled_dot_product_attention
    from transformers.models.qwen3.modeling_qwen3 import apply_rotary_pos_emb

    dec = net.model
    (block,) = dec.layers
    att = block.self_attn
    if net.config.model_type != "qwen3" or att.sliding_window is not None:
        raise ValueError("Expected a full attention Qwen3 block")
    unique, mapping, i, j, restore = (
        torch.as_tensor(x, device=net.device) for x in indices(tokens, rows, cols)
    )
    inputs = dec.embed_tokens(unique)
    x = block.input_layernorm(inputs)
    shape = (len(unique), -1, att.head_dim)
    q = att.q_norm(att.q_proj(x).reshape(shape))[mapping].transpose(1, 2)
    k = att.k_norm(att.k_proj(x).reshape(shape))[mapping].transpose(1, 2)
    v = att.v_proj(x).reshape(shape)[mapping].transpose(1, 2)
    cos, sin = dec.rotary_emb(q, torch.arange(mapping.shape[1], device=net.device)[None, :])
    q, k = apply_rotary_pos_emb(q, k, cos, sin)
    context = scaled_dot_product_attention(
        q, k, v, is_causal=True, scale=att.scaling, enable_gqa=att.num_key_value_groups != 1
    )
    selected = context.transpose(1, 2)[i, j].reshape(len(i), -1)
    h = inputs[mapping[i, j]] + att.o_proj(selected)
    if attention_only:
        return h[restore]
    return dec.norm(h + block.mlp(block.post_attention_layernorm(h)))[restore]
