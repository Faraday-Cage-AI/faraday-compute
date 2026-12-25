"""Qwen3 Next 80B routed experts. Only expert weights are packed.

Quantize eight experts at a time while each layer is still on the host.
Keep per-output scales in BF16 alongside each packed weight on the GPU.
"""

import torch
import torch.nn as nn


@torch.no_grad()
def pack(w, device):
    if w.ndim != 3 or w.dtype != torch.bfloat16 or w.device.type != "cpu":
        raise ValueError("Expected a rank-three BF16 expert tensor on the host")
    result = torch.empty(w.shape, dtype=torch.int8, device=device)
    scales = torch.empty((*w.shape[:2], 1), dtype=torch.bfloat16, device=device)
    for start in range(0, len(w), 8):
        span = slice(start, start + 8)
        block = w[span].to(device=device, dtype=torch.float32)
        norm = (block.abs().amax(-1, keepdim=True).clamp_min_(1e-10) / 127).bfloat16()
        scales[span].copy_(norm)
        result[span].copy_(block.div_(norm).round_().clamp_(-127, 127))
        del block, norm
    return nn.Parameter(result, requires_grad=False), scales


class RoutedInt8(nn.Module):
    def __init__(self, experts, device):
        super().__init__()
        self.act_fn = experts.act_fn
        self.num_experts = experts.num_experts
        self.gate_up_proj, g = pack(experts.gate_up_proj, device)
        self.down_proj, d = pack(experts.down_proj, device)
        self.register_buffer("gate_scale", g)
        self.register_buffer("down_scale", d)

    def evaluate_block(self, hidden, ids):
        # BF16 multiply after dequantizing only the currently used experts.
        gate_up = (
            self.gate_up_proj.index_select(0, ids)
            .bfloat16()
            .mul_(self.gate_scale.index_select(0, ids))
        )
        gate, up = torch.bmm(hidden, gate_up.transpose(1, 2)).chunk(2, dim=-1)
        del gate_up
        down = (
            self.down_proj.index_select(0, ids)
            .bfloat16()
            .mul_(self.down_scale.index_select(0, ids))
        )
        return torch.bmm(self.act_fn(gate) * up, down.transpose(1, 2))

    def forward(self, hidden_states, top_k_index, top_k_weights):
        n, h = hidden_states.shape
        k = top_k_index.shape[-1]
        if top_k_index.shape != (n, k) or top_k_weights.shape != (n, k):
            raise ValueError("Inconsistent expert routing dimensions")
        ids = top_k_index.flatten().long()
        weights = top_k_weights.flatten().to(hidden_states.dtype)
        ans = torch.zeros_like(hidden_states)
        if n <= 8:
            pos = torch.arange(n, device=ids.device).repeat_interleave(k)
            valid = ids != self.num_experts
            weights = weights * valid
            for lo in range(0, len(ids), 32):
                s = slice(lo, lo + 32)
                x = hidden_states.index_select(0, pos[s]).unsqueeze(1)
                y = self.evaluate_block(x, ids[s].clamp_max(self.num_experts - 1)).squeeze(1)
                ans.index_add_(0, pos[s], y * weights[s, None])
            return ans
        order = ids.argsort()
        lengths = ids.bincount(minlength=self.num_experts + 1)[: self.num_experts]
        # Buckets of identical padded width, with at most 16 experts per materialization.
        cpu = lengths.tolist()
        buckets = {}
        offset = 0
        for index, num in enumerate(cpu):
            if num:
                buckets.setdefault(1 << (num - 1).bit_length(), []).append((index, num, offset))
            offset += num
        for width, entries in buckets.items():
            size = min(16, max(1, 8192 // width))
            for lo in range(0, len(entries), size):
                ix, num, starts = torch.tensor(entries[lo : lo + size], device=ids.device).T
                col = torch.arange(width, device=ids.device)[None]
                valid = col < num[:, None]
                indices = (starts[:, None] + col).masked_fill_(~valid, 0).reshape(-1)
                routed = order.index_select(0, indices)
                pos = routed // k
                x = hidden_states.index_select(0, pos).reshape(-1, width, h)
                y = self.evaluate_block(x, ix.contiguous())
                w = weights.index_select(0, routed).masked_fill_(~valid.flatten(), 0)
                ans.index_add_(0, pos, y.reshape(-1, h) * w[:, None])
                del x, y
        return ans


@torch.no_grad()
def distribute(model, placement):
    from accelerate import dispatch_model

    from ..serving_devices import decoder_map, pack_next_experts

    if (
        not pack_next_experts(model.config, torch.cuda.device_count(), "int8")
        or placement != decoder_map(model.config, 4)
        or len(model.model.layers) != 48
        or model.training
    ):
        raise ValueError("Expected an offline Qwen3 Next 80B model for four GPUs")
    for layer in model.model.layers:
        experts = layer.mlp.experts
        if (
            experts.gate_up_proj.shape != (512, 1024, 2048)
            or experts.down_proj.shape != (512, 2048, 512)
            or experts.num_experts != 512
        ):
            raise ValueError("Unsupported expert weights")
    del experts
    for i, layer in enumerate(model.model.layers):
        target = torch.device("cuda", placement["model.layers." + str(i)])
        original = layer.mlp.experts
        layer.mlp.experts = RoutedInt8(original, target)
        del original
        layer.to(target)
        if i % 6 == 5:
            torch.cuda.empty_cache()
    for key in ["model.embed_tokens", "model.rotary_emb", "model.norm", "lm_head"]:
        model.get_submodule(key).to(torch.device("cuda", placement[key]))
    model = dispatch_model(
        model,
        device_map=placement,
        force_hooks=True,
        skip_keys=getattr(model, "_skip_keys_device_placement", None),
    )
    for module in model.modules():
        if isinstance(module, RoutedInt8) and (
            module.gate_scale.device != module.gate_up_proj.device
            or module.down_scale.device != module.down_proj.device
        ):
            raise RuntimeError("Expert scales are outside the assigned GPU")
    return model.eval()
