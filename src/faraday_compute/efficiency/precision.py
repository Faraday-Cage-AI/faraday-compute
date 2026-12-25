"""Optional CUDA inference kernels for a merged Qwen3 decoder.

Load the ordinary checkpoint first. Keep embeddings, normalization and the language
head at the original precision. Never retry a failed request at another precision.
"""


def symmetric(x):
    """One scale per activation row or output channel."""
    import torch

    scale = x.abs().amax(-1, keepdim=True).float().clamp_min_(1e-8) / 127
    return (x.float() / scale).round().clamp_(-127, 127).to(torch.int8), scale


def groups_of_64(weight):
    """Unsigned nibbles with affine scale and midpoint for the PyTorch CUDA kernel."""
    import torch

    n, k = weight.shape
    blocks = weight.reshape(n, k // 64, 64).float()
    lo, hi = torch.aminmax(blocks, dim=-1, keepdim=True)
    scale = ((hi - lo) / 15).clamp_min_(1e-8)
    codes = ((blocks - lo) / scale).round().clamp_(0, 15).to(torch.uint8).view(n, k)
    packed = (codes[:, ::2] << 4) | codes[:, 1::2]
    params = torch.cat((scale, lo + 8 * scale), dim=-1).transpose(0, 1).to(torch.bfloat16)
    return packed.contiguous(), params.contiguous()


# One 32B MLP projection can need 500 MiB for a single FP32 intermediate.
# Limit the working set independently of the width of the decoder.
_PACK_ELEMENTS = 2**21


def pack_projection(weight, bits):
    """Build final row-aligned codes and scales without full-size float temporaries."""
    import torch

    n, k = weight.shape
    if bits not in (4, 8) or not n or not k or k % 64:
        raise ValueError("Expected a nonempty projection with complete groups")
    rows = max(1, _PACK_ELEMENTS // k)
    pack = groups_of_64 if bits == 4 else symmetric
    if n <= rows:
        return pack(weight)
    if bits == 4:
        values = weight.new_empty((n, k // 2), dtype=torch.uint8)
        scales = weight.new_empty((k // 64, n, 2), dtype=torch.bfloat16)
    else:
        values = weight.new_empty((n, k), dtype=torch.int8)
        scales = weight.new_empty((n, 1), dtype=torch.float32)
    for start in range(0, n, rows):
        r = slice(start, start + rows)
        encoded, scale = pack(weight[r])
        values[r].copy_(encoded)
        if bits == 4:
            scales[:, r].copy_(scale)
        else:
            scales[r].copy_(scale)
    return values, scales


def prepare_decoder(model, bits):
    """Place the already merged decoder without copying oversized weights to CUDA."""
    import torch

    model.eval()
    if bits != 16 and model.device.type == "cpu" and torch.cuda.device_count() == 1:
        # Keep the existing fast path for small models. Reserve space for the
        # temporary quantization buffers when using the resident-weight path.
        weight_bytes = sum(p.numel() * p.element_size() for p in model.parameters())
        free, _ = torch.cuda.mem_get_info(0)
        if weight_bytes + 1024**3 >= free:
            quantize_decoder(model, bits, stage_from_host=True)
            return model
    model = model.to("cuda")
    if bits != 16:
        quantize_decoder(model, bits)
    return model


def quantize_decoder(model, bits, *, stage_from_host=False):
    """Replace decoder projections in place once. Call only before accepting traffic."""
    import gc

    import torch
    from torch import nn

    if (
        bits not in (4, 8)
        or model.training
        or model.config.model_type != "qwen3"
        or model.device.type != ("cpu" if stage_from_host else "cuda")
        or (stage_from_host and torch.cuda.device_count() != 1)
        or not torch.cuda.is_bf16_supported()
    ):
        raise ValueError("Packed inference requires a merged, BF16 CUDA Qwen3 model")

    class PackedLinear(nn.Module):
        def __init__(self, layer):
            super().__init__()
            n, k = layer.weight.shape
            self.in_features = k
            self.out_features = n
            if layer.bias is not None or layer.weight.dtype != torch.bfloat16 or k % 128 or n % 16:
                raise ValueError("Incompatible decoder projection")
            weight, scale = pack_projection(layer.weight, bits)
            if bits == 4:
                weight = torch._convert_weight_to_int4pack(weight, 8)
            else:
                weight = weight.t()
                scale = scale.t()
            self.register_buffer("packed", weight)
            self.register_buffer("scales", scale)

        def forward(self, x):
            flat = x.reshape(-1, self.in_features).contiguous()
            if bits == 4:
                y = torch._weight_int4pack_mm(flat, self.packed, 64, self.scales)
            else:
                values, scales = symmetric(flat)
                n = len(flat)
                # CUDA int8 GEMM needs at least 17 rows and aligned dimensions.
                aligned = max(32, (n + 15) // 16 * 16)
                if n != aligned:
                    values = torch.nn.functional.pad(values, (0, 0, 0, aligned - n))
                accum = torch._int_mm(values, self.packed)[:n]
                y = (accum.float() * scales * self.scales).to(x.dtype)
            return y.reshape(*x.shape[:-1], self.out_features)

    targets = []
    for block in model.model.layers:
        for owner in (block.self_attn, block.mlp):
            targets.extend(
                (owner, k) for k, v in owner.named_children() if isinstance(v, nn.Linear)
            )
    if not targets or len(targets) != len(model.model.layers) * 7:
        raise ValueError("Unexpected Qwen3 projection layout")
    with torch.no_grad():
        for index, (owner, name) in enumerate(targets, start=1):
            layer = getattr(owner, name)
            # A 32B checkpoint can fit after packing even when its BF16 copy
            # cannot. Move one projection at a time and release it before the next.
            if stage_from_host:
                if layer.weight.device.type != "cpu":
                    raise ValueError("Expected host-resident decoder projections")
                layer.to("cuda:0")
            if layer.weight.device.type != "cuda":
                raise ValueError("Packed inference requires CUDA weights on every layer")
            with torch.cuda.device(layer.weight.device):
                setattr(owner, name, PackedLinear(layer).eval())
            # Dispatch hooks can keep a cycle around the old BF16 module.
            # Collect once per decoder block before packing the next one.
            del layer
            if index % 7 == 0:
                gc.collect()
    if stage_from_host:
        # Only residual weights, embeddings, norms and the head still need copying.
        torch.cuda.empty_cache()
        model.to("cuda:0")
        if any(t.device.type != "cuda" for t in (*model.parameters(), *model.buffers())):
            raise ValueError("Packed model placement failed")
    # Fail startup if this build cannot execute the selected kernel.
    with torch.inference_mode():
        checked = set()
        for owner, name in targets:
            layer = getattr(owner, name)
            key = (layer.packed.device, layer.in_features, layer.out_features)
            if key in checked:
                continue
            with torch.cuda.device(layer.packed.device):
                zeros = torch.zeros(
                    (1, layer.in_features), device=layer.packed.device, dtype=torch.bfloat16
                )
                if not torch.isfinite(layer(zeros)).all().item():
                    raise ValueError("CUDA projection failed its startup check")
            checked.add(key)
    return len(targets)
