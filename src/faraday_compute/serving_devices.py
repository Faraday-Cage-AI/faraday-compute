"""Single-host decoder sharding for verified text checkpoints on CUDA."""

# Count physical cards, never model replicas. The instance rate includes every card.
# https://docs.aws.amazon.com/ec2/latest/instancetypes/ac.html
SHARDED_HOSTS = {
    "ml.g5.12xlarge": 4,
    "ml.g6.12xlarge": 4,
    "ml.g7e.12xlarge": 2,
    "ml.g6e.12xlarge": 4,
}


def decoder_map(config, count: int) -> dict[str, int]:
    """Keep each residual block intact. Give the last card the output projection."""
    depth = getattr(config, "num_hidden_layers", None)
    if (
        count not in (2, 4)
        or type(depth) is not int
        or depth < count
        or config.model_type not in {"qwen3", "qwen3_next", "llama"}
        or getattr(config, "quantization_config", None) is not None
    ):
        raise ValueError("Sharding needs a supported uncompressed text decoder")
    # Explicit placement avoids Accelerate spilling to host RAM or a local folder.
    return {
        "model.embed_tokens": 0,
        "model.rotary_emb": 0,
        **{f"model.layers.{i}": i * count // depth for i in range(depth)},
        "model.norm": count - 1,
        "lm_head": 0 if config.tie_word_embeddings else count - 1,
    }


def verify_shards(model, count: int) -> None:
    """Check real parameters, including every layer, before accepting traffic."""
    expected = decoder_map(model.config, count)
    devices = set()
    for name, param in model.named_parameters():
        prefix = name.rsplit(".", 1)[0]
        if name.startswith("model.layers."):
            prefix = ".".join(name.split(".")[:3])
        if (
            param.device.type != "cuda"
            or prefix not in expected
            or param.device.index != expected[prefix]
        ):
            raise RuntimeError("Decoder weights are outside the approved GPU placement")
        if prefix.startswith("model.layers."):
            devices.add(param.device.index)
    if devices != set(range(count)):
        raise RuntimeError("Each GPU must hold decoder layers")


def pack_next_experts(config, count: int, precision: str) -> bool:
    """Only the reviewed 80B-A3B layout supports host-side expert packing."""
    if config.model_type != "qwen3_next" or precision == "native":
        return False
    dimensions = {
        "num_hidden_layers": 48,
        "hidden_size": 2048,
        "moe_intermediate_size": 512,
        "num_experts": 512,
        "num_experts_per_tok": 10,
        "decoder_sparse_step": 1,
    }
    if (
        count != 4
        or precision != "int8"
        or getattr(config, "mlp_only_layers", None) != []
        or getattr(config, "tie_word_embeddings", True) is not False
        or any(getattr(config, k, None) != v for k, v in dimensions.items())
    ):
        raise ValueError("Qwen3 Next expert packing requires the 80B-A3B layout and four GPUs")
    return True
