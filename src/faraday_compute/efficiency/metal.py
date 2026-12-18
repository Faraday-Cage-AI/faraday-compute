"""Optional local Apple GPU runner for merged Qwen3 and Nemotron LoRA inference."""

from .plan import Streams, padded


def load(base, adapter, bits, *, head=None):
    import json

    import mlx.core as mx
    import mlx.nn as nn
    import mlx_lm
    from mlx.utils import tree_flatten
    from mlx_lm.utils import load_model

    if not mx.metal.is_available() or mx.default_device().type != mx.gpu:
        raise RuntimeError("The Metal experiment requires a GPU")
    mx.set_cache_limit(768 * 1024 * 1024)
    net, _ = load_model(base, lazy=True, strict=True, trust_remote_code=False)
    if net.model_type not in ("qwen3", "nemotron") or bits not in (4, 8, 16):
        raise ValueError("Unsupported model or precision")
    # The MLX Nemotron block uses squared ReLU regardless of the config.
    if net.model_type == "nemotron" and net.args.hidden_act != "relu2":
        raise ValueError("Expected a squared-ReLU Nemotron decoder")
    from .operands import EarlyReadout
    from .records import GLOSSARY_KERNELS

    # Deep marker states can overflow FP16 before normalization, even on a single
    # ordinary word. Use the CUDA reader's exponent range through merge and fit.
    deep = isinstance(head, EarlyReadout) and head.kernel in GLOSSARY_KERNELS and head.depth > 1
    dtype = mx.bfloat16 if deep else mx.float16
    net.set_dtype(dtype)
    cfg = json.loads((adapter / "adapter_config.json").read_text())
    params = mx.load(str(adapter / "adapter_model.safetensors"))
    if (
        not params
        or not cfg.get("r")
        or cfg["peft_type"] != "LORA"
        or cfg.get("use_rslora")
        or cfg.get("use_dora")
        or cfg.get("fan_in_fan_out")
        or cfg.get("bias") != "none"
        or cfg.get("rank_pattern")
        or cfg.get("alpha_pattern")
    ):
        raise ValueError("Expected a conventional LoRA adapter")
    for name, layer in net.named_modules():
        key = "base_model.model." + name + ".lora_"
        if key + "A.weight" in params:
            a, b = (params.pop(key + x + ".weight") for x in "AB")
            if (
                a.shape[0] != cfg["r"]
                or b.shape[1] != cfg["r"]
                or (b.shape[0], a.shape[1]) != layer.weight.shape
            ):
                raise ValueError("LoRA dimension mismatch")
            diff = b.astype(mx.float32) @ a.astype(mx.float32)
            layer.weight = (layer.weight + diff * (cfg["lora_alpha"] / cfg["r"])).astype(dtype)
    if params:
        raise ValueError("Unmapped LoRA weights")
    # Verify the complete adapter before discarding any lazy decoder weights.
    info = head.metal(net) if head else {}
    if bits < 16:
        nn.quantize(
            net,
            group_size=64,
            bits=bits,
            class_predicate=lambda k, layer: (
                k.startswith("model.layers.") and isinstance(layer, nn.Linear)
            ),
        )
    net.eval()
    weights = [v for _, v in tree_flatten(net.parameters())]
    size = sum(x.nbytes for x in weights)
    budget = mx.device_info().get("max_recommended_working_set_size")
    if budget and size > budget:
        raise ValueError("Weights exceed the recommended Metal working set")
    # Lazy loads retain unquantized shards until evaluation. Materialize one
    # tensor at a time to keep large merges within the device memory budget.
    for weight in weights:
        mx.eval(weight)
    mx.synchronize()
    return Metal(net, head), dict(
        **info,
        device=mx.device_info()["device_name"],
        framework="mlx-lm " + mlx_lm.__version__,
        weight_bytes=size,
        compute="bfloat16" if deep else "float16",
    )


class Layer:
    """One layer in a batch-local cache. The mask always excludes the per-row gap."""

    def __init__(self, prefix, left, offset=0, kv=None):
        self.prefix = prefix
        self.left = left
        self.width = offset
        self.offset = offset - left
        self.kv = kv

    def make_mask(self, n, **kwargs):
        import mlx.core as mx

        pos = mx.arange(self.width + n)
        visible = (pos < self.prefix) | (pos >= self.prefix + self.left[:, None])
        causal = pos <= (self.width + mx.arange(n))[:, None]
        return visible[:, None, None, :] & causal

    def update_and_fetch(self, k, v):
        import mlx.core as mx

        if self.kv is not None:
            k, v = (
                mx.concatenate((mx.broadcast_to(old, (x.shape[0], *old.shape[1:])), x), axis=2)
                for old, x in zip(self.kv, (k, v), strict=True)
            )
        self.width = k.shape[2]
        self.offset = self.width - self.left
        self.kv = (k, v)
        return self.kv


def final_state(model, rows, block, pad):
    """A final query needs every visible key and value but only one residual."""
    import mlx.core as mx

    dec = model.model
    (layer,) = dec.layers
    att = layer.self_attn
    b = len(block.indices)
    left = mx.array(block.padding)

    def kv(x, offset):
        n, length = x.shape[:2]
        shape = (n, length, att.n_kv_heads, -1)
        k = att.k_proj(x).reshape(shape)
        if model.model_type == "qwen3":
            k = att.k_norm(k)
        v = att.v_proj(x).reshape(shape)
        return att.rope(k.transpose(0, 2, 1, 3), offset=offset), v.transpose(0, 2, 1, 3)

    inputs = dec.embed_tokens(mx.array(padded(rows, block, pad)))
    norm = layer.input_layernorm(inputs)
    length = inputs.shape[1]
    # The masked gap sits after the prefix. Its width must never enter RoPE.
    k, v = kv(norm, block.prefix - left)
    if block.prefix:
        earlier = layer.input_layernorm(dec.embed_tokens(mx.array(block.initial(rows))))

        def prepend(x, rest):
            prefix = (
                mx.take(x, mx.array(block.sources), axis=0)
                if block.sources
                else mx.broadcast_to(x, (b, *x.shape[1:]))
            )
            return mx.concatenate((prefix, rest), axis=2)

        pk, pv = kv(earlier, 0)
        k, v = prepend(pk, k), prepend(pv, v)
    q = att.q_proj(norm[:, -1:, :]).reshape(b, 1, att.n_heads, -1)
    if model.model_type == "qwen3":
        q = att.q_norm(q)
    q = att.rope(q.transpose(0, 2, 1, 3), offset=block.prefix + length - 1 - left)
    mask = None
    if any(block.padding):
        col = mx.arange(block.prefix + length)
        mask = ((col < block.prefix) | (col >= block.prefix + left[:, None]))[:, None, None, :]
    context = mx.fast.scaled_dot_product_attention(q, k, v, scale=att.scale, mask=mask)
    h = inputs[:, -1:, :] + att.o_proj(context.reshape(b, 1, -1))
    return dec.norm(h + layer.mlp(layer.post_attention_layernorm(h)))[:, 0, :]


class Metal:
    def __init__(self, model, head=None):
        self.model = model
        self.head = head

    def decode(self, rows, block, pad, eos, maximum, cache, *, prefill=None, prefixes=None):
        if self.head and (maximum != 1 or prefill is None):
            raise ValueError("Expected one classifier token with a label selection")
        import mlx.core as mx

        net = self.model
        decoder = net.model
        if self.head and len(decoder.layers) == 1:
            hidden = final_state(net, rows, block, pad)
            logits = prefill(hidden, net.lm_head(hidden), block.indices)
            return [[self.head.ids[i]] for i in mx.argmax(logits, axis=-1).tolist()]
        left = mx.array(block.padding)
        prefix = block.prefix
        ids = mx.array(padded(rows, block, pad))
        history = ids
        layers = [Layer(0, left) for _ in decoder.layers]
        if prefix:
            initial = block.initial(rows)
            state = prefixes.take(initial) if prefixes else None
            if state is None:
                zero = mx.zeros((len(initial),), dtype=mx.int32)
                shared = [Layer(0, zero) for _ in decoder.layers]
                decoder(mx.array(initial), cache=shared)
                state = tuple(layer.kv for layer in shared)
                if prefixes:
                    size = sum(x.nbytes for pair in state for x in pair)
                    prefixes.remember(initial, state, size)
            if block.sources:
                index = mx.array(block.sources)
                state = tuple(tuple(mx.take(x, index, axis=0) for x in pair) for pair in state)
            layers = [Layer(prefix, left, prefix, kv) for kv in state]
        streams = Streams(block, eos)
        for step in range(maximum):
            hidden = decoder(ids, cache=layers)[:, -1, :]
            logits = (
                decoder.embed_tokens.as_linear(hidden)
                if net.args.tie_word_embeddings and self.head is None
                else net.lm_head(hidden)
            )
            if step == 0 and prefill is not None:
                logits = prefill(hidden, logits, block.indices)
            if (
                net.model_type == "nemotron"
                and self.head is None
                and not mx.isfinite(logits).all().item()
            ):
                raise ValueError("Non-finite Nemotron logits")
            tokens = mx.argmax(logits, axis=-1)
            values = tokens.tolist()
            keep = streams.advance([self.head.ids[i] for i in values] if self.head else values)
            if keep == [] or step + 1 == maximum:
                break
            if keep is not None:
                index = mx.array(keep)
                tokens = mx.take(tokens, index, axis=0)
                left = mx.take(left, index, axis=0)
                if cache:
                    layers = [
                        Layer(
                            prefix,
                            left,
                            layer.width,
                            tuple(mx.take(x, index, axis=0) for x in layer.kv),
                        )
                        for layer in layers
                    ]
                else:
                    history = mx.take(history, index, axis=0)
            ids = tokens[:, None]
            if not cache:
                history = mx.concatenate((history, ids), axis=1)
                ids = history
                layers = [Layer(0, left) for _ in decoder.layers]
        return streams.answers
