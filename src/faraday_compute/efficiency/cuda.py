"""Greedy decoding and optional fixed-depth classification on one CUDA worker."""

from .plan import Streams, padded


def final_state(model, rows, block, pad):
    """One Qwen3 layer, with only the final prompt position as a query."""
    import torch
    from torch.nn.functional import scaled_dot_product_attention
    from transformers.models.qwen3.modeling_qwen3 import rotate_half

    dec = model.model
    (layer,) = dec.layers
    att = layer.self_attn
    device = model.device
    b = len(block.indices)

    def embed(ids):
        return dec.embed_tokens(torch.tensor(ids, device=device))

    def kv(x):
        shape = (*x.shape[:2], -1, att.head_dim)
        return att.k_norm(att.k_proj(x).view(*shape)), att.v_proj(x).view(*shape)

    inputs = embed(padded(rows, block, pad))
    norm = layer.input_layernorm(inputs)
    k, v = kv(norm)
    if block.prefix:

        def prepend(x, tail):
            if block.sources:
                x = x.index_select(0, torch.tensor(block.sources, device=device))
            else:
                x = x.expand(b, -1, -1, -1)
            return torch.cat((x, tail), dim=1)

        pk, pv = kv(layer.input_layernorm(embed(block.initial(rows))))
        k, v = prepend(pk, k), prepend(pv, v)

    cols = torch.arange(k.shape[1], device=device)
    left = torch.tensor(block.padding, device=device)[:, None]
    mask = (cols < block.prefix) | (cols >= left + block.prefix)
    positions = mask.long().cumsum(-1).sub_(1).clamp_min_(0)
    cos, sin = dec.rotary_emb(inputs, positions)

    def rotate(x):
        # K covers every position while Q covers only the final one.
        n = x.shape[1]
        result = x * cos[:, -n:, None, :] + rotate_half(x) * sin[:, -n:, None, :]
        return result.transpose(1, 2)

    q = att.q_norm(att.q_proj(norm[:, -1:, :]).view(b, 1, -1, att.head_dim))
    context = scaled_dot_product_attention(
        rotate(q),
        rotate(k),
        v.transpose(1, 2),
        attn_mask=mask[:, None, None, :],
        scale=att.scaling,
        enable_gqa=att.num_key_value_groups != 1,
    )
    h = inputs[:, -1:, :] + att.o_proj(context.reshape(b, 1, -1))
    return dec.norm(h + layer.mlp(layer.post_attention_layernorm(h)))[:, 0, :]


class Cuda:
    def __init__(self, model, head=None):
        self.model = model
        self.head = head

    def decode(self, rows, block, pad, eos, maximum, cache, *, prefill=None, prefixes=None):
        if self.head and (maximum != 1 or prefill is None):
            raise ValueError("Expected one classifier token with a label selection")
        import torch

        model = self.model
        device = model.device
        with torch.inference_mode():
            if (
                self.head
                and len(model.model.layers) == 1
                and model.model.layers[0].self_attn.sliding_window is None
            ):
                hidden = final_state(model, rows, block, pad)
                scores = model.get_output_embeddings()(hidden)
                logits = prefill(hidden, scores, block.indices)
                return [[self.head.ids[i]] for i in logits.argmax(-1).tolist()]
            past = None
            ids = torch.tensor(padded(rows, block, pad), device=device)
            batch = ids.shape[0]
            gaps = torch.tensor(block.padding, device=device)[:, None]
            prefix = block.prefix
            if prefix:
                initial = block.initial(rows)
                state = prefixes.take(initial) if prefixes else None
                if state is None:
                    start = torch.tensor(initial, device=device)
                    past = model.model(input_ids=start, use_cache=True, return_dict=True).cache
                    if prefixes:
                        from transformers.cache_utils import DynamicCache, DynamicLayer

                        # Only dense, full-attention layers replace their tensors on
                        # gather/repeat. Other cache implementations stay block-local.
                        if type(past) is DynamicCache and all(
                            type(layer) is DynamicLayer for layer in past.layers
                        ):
                            state = tuple((layer.keys, layer.values) for layer in past.layers)
                            size = sum(x.untyped_storage().nbytes() for kv in state for x in kv)
                            prefixes.remember(initial, state, size)
                else:
                    from transformers import DynamicCache

                    past = DynamicCache(ddp_cache_data=state)
                if block.sources:
                    past.batch_select_indices(torch.tensor(block.sources, device=device))
                else:
                    past.batch_repeat_interleave(batch)
            cols = torch.arange(ids.shape[1] + prefix, device=device)
            mask = ((cols < prefix) | (cols >= gaps + prefix)).long()
            streams = Streams(block, eos)
            for step in range(maximum):
                positions = mask.cumsum(-1).sub_(1).clamp_min_(0)
                captured = []
                handle = None
                if step == 0 and prefill is not None:
                    # Capture the exact input to the Qwen unembedding. Avoid
                    # materializing the full sequence at every hidden layer.
                    handle = model.get_output_embeddings().register_forward_pre_hook(
                        lambda module, args, out=captured: out.append(args[0][:, -1, :])
                    )
                try:
                    res = model(
                        input_ids=ids,
                        attention_mask=mask,
                        position_ids=positions[:, -ids.shape[1] :],
                        cache=past,
                        use_cache=cache,
                        logits_to_keep=1,
                        return_dict=True,
                    )
                finally:
                    if handle is not None:
                        handle.remove()
                logits = res.logits[:, -1, :]
                if handle is not None:
                    (hidden,) = captured
                    logits = prefill(hidden, logits, block.indices)
                tokens = logits.argmax(-1)
                values = tokens.tolist()
                keep = streams.advance([self.head.ids[i] for i in values] if self.head else values)
                if keep == [] or step + 1 == maximum:
                    break
                past = res.cache if cache else None
                if keep is not None:
                    index = torch.tensor(keep, device=device)
                    mask = mask.index_select(0, index)
                    tokens = tokens.index_select(0, index)
                    if cache:
                        past.batch_select_indices(index)
                    else:
                        ids = ids.index_select(0, index)
                ids = tokens[:, None] if cache else torch.cat([ids, tokens[:, None]], dim=1)
                mask = torch.nn.functional.pad(mask, (0, 1), value=1)
            return streams.answers
