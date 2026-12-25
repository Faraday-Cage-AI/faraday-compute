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


def quantize_decoder(model, bits):
    """Replace decoder projections in place once. Call only before accepting traffic."""
    import torch
    from torch import nn

    if (
        bits not in (4, 8)
        or model.training
        or model.config.model_type != "qwen3"
        or model.device.type != "cuda"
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
            if bits == 4:
                packed, scale = groups_of_64(layer.weight)
                weight = torch._convert_weight_to_int4pack(packed, 8)
            else:
                weight, scale = symmetric(layer.weight)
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
        for owner, name in targets:
            layer = getattr(owner, name)
            if layer.weight.device.type != "cuda":
                raise ValueError("Packed inference requires CUDA weights on every layer")
            with torch.cuda.device(layer.weight.device):
                setattr(owner, name, PackedLinear(layer).eval())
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
