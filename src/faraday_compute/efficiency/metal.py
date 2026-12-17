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
    net.set_dtype(mx.float16)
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
            layer.weight = (layer.weight + diff * (cfg["lora_alpha"] / cfg["r"])).astype(mx.float16)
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
        compute="float16",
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


class Metal:
    def __init__(self, model, head=None):
        self.model = model
        self.head = head

    def decode(self, rows, block, pad, eos, maximum, cache, *, prefill=None):
        if self.head and (maximum != 1 or prefill is None):
            raise ValueError("Expected one classifier token with a label selection")
        import mlx.core as mx

        net = self.model
        decoder = net.model
        left = mx.array(block.padding)
        prefix = block.prefix
        ids = mx.array(padded(rows, block, pad))
        history = ids
        layers = [Layer(0, left) for _ in decoder.layers]
        if prefix:
            initial = mx.array(block.initial(rows))
            zero = mx.zeros((initial.shape[0],), dtype=mx.int32)
            shared = [Layer(0, zero) for _ in decoder.layers]
            decoder(initial, cache=shared)
            if block.sources:
                index = mx.array(block.sources)
                for layer in shared:
                    layer.kv = tuple(mx.take(x, index, axis=0) for x in layer.kv)
            layers = [Layer(prefix, left, prefix, layer.kv) for layer in shared]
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
