"""Portable, bounded training state for a three-hop synthetic Qwen LoRA exercise.

Only the two rank-eight matrices on the last attention value projection change.
Persist their FP32 values and both Adam moments, in fixed order. Never unpickle
data from a worker. Each segment is a pure function of its parent and cursor.
"""

import base64
import hashlib
import math
import sys

STEPS = 4
SEGMENTS = 3
BATCH = 8
LIMIT = 1024 * 1024
RECIPE = "qwen3-4b-last-v-r8-adamw-v1"
EPOCH = "qwen3-4b-last-v-r8-adamw-epoch-v1"
STRIDE = {RECIPE: STEPS, EPOCH: 32}


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def unpack(state, *, adapter, fixture, step, recipe=RECIPE):
    stride = STRIDE[recipe]
    if (
        not isinstance(state, dict)
        or set(state) != {"adapter", "training", "recipe", "step", "sha256", "payload"}
        or state["recipe"] != recipe
        or state["adapter"] != adapter
        or state["training"] != fixture
        or type(state["step"]) is not int
        or state["step"] != step
        or step not in range(stride, stride * SEGMENTS + 1, stride)
        or not isinstance(state["payload"], str)
        or not 0 < len(state["payload"]) < LIMIT
    ):
        raise ValueError("Unexpected resume point")
    data = base64.b64decode(state["payload"], validate=True)
    if not data or len(data) % 12 or digest(data) != state["sha256"]:
        raise ValueError("Damaged training state")
    return data


def validate(request):
    if (
        not isinstance(request, dict)
        or set(request) != {"drill", "step", "parent"}
        or request["drill"] not in (RECIPE, EPOCH)
        or type(request["step"]) is not int
        or request["step"]
        not in range(0, STRIDE[request["drill"]] * SEGMENTS, STRIDE[request["drill"]])
        or (request["step"] == 0) != (request["parent"] is None)
    ):
        raise ValueError("Invalid training request")


def advance(request, net, token, train, fixture, adapter, predict, *, score_update=False):
    """Update the fixed projection. Always restore the serving parameters before returning."""
    import torch

    validate(request)
    start = request["step"]
    recipe = request["drill"]
    steps = STRIDE[recipe]
    last = net.config.num_hidden_layers - 1
    keys = [f".layers.{last}.self_attn.v_proj.lora_{k}.default.weight" for k in "AB"]
    named = dict(net.named_parameters())
    params = [next(p for name, p in named.items() if name.endswith(key)) for key in keys]
    if (
        sys.byteorder != "little"
        or any(p.requires_grad for p in net.parameters())
        or not all(p.is_cuda and p.dtype == torch.float32 for p in params)
    ):
        raise ValueError("Expected frozen CUDA model with FP32 LoRA parameters")
    original = [p.detach().clone() for p in params]

    def raw(t):
        return t.detach().contiguous().cpu().numpy().tobytes()

    optimizer = torch.optim.AdamW(params, lr=1e-4, weight_decay=0, foreach=False)
    parent = request["parent"]
    losses = []
    try:
        if start:
            buf = unpack(parent, adapter=adapter, fixture=fixture, step=start, recipe=recipe)
            if len(buf) != 12 * sum(p.numel() for p in params):
                raise ValueError("Unexpected tensor sizes")
            off = 0

            def restore(p):
                nonlocal off
                count = p.numel()
                t = torch.frombuffer(bytearray(buf[off : off + 4 * count]), dtype=torch.float32)
                off += 4 * count
                if not torch.isfinite(t).all():
                    raise ValueError("Nonfinite tensor")
                return t.view_as(p).to(p.device)

            for p in params:
                p.detach().copy_(restore(p))
                optimizer.state[p] = dict(
                    step=torch.tensor(float(start)), exp_avg=restore(p), exp_avg_sq=restore(p)
                )

        def encode():
            return b"".join(
                raw(t)
                for p in params
                for t in (p, optimizer.state[p]["exp_avg"], optimizer.state[p]["exp_avg_sq"])
            )

        restored = digest(encode()) if start else adapter
        if start and restored != parent["sha256"]:
            raise ValueError("GPU resume verification failed")
        before = digest(b"".join(map(raw, params)))
        for p in params:
            p.requires_grad_(True)
        for step in range(start, start + steps):
            offset = (step * BATCH) % len(train)
            block = train[offset : offset + BATCH]
            if len(block) != BATCH:
                raise ValueError("Missing training samples")
            samples = []
            for row in block:
                ids = token.apply_chat_template(
                    [dict(role="user", content=row["prompt"])],
                    tokenize=True,
                    add_generation_prompt=True,
                    return_dict=False,
                    enable_thinking=False,
                )
                suffix = token.encode(row["answer"], add_special_tokens=False) + [
                    token.eos_token_id
                ]
                samples.append((ids + suffix, [-100] * len(ids) + suffix))
            width = max(len(x) for x, _ in samples)
            pad = token.pad_token_id
            x = torch.tensor([a + [pad] * (width - len(a)) for a, _ in samples], device="cuda")
            y = torch.tensor([b + [-100] * (width - len(b)) for _, b in samples], device="cuda")
            optimizer.zero_grad(set_to_none=True)
            # LoRA dropout is zero. Keep inference mode settings fixed across devices.
            loss = net(input_ids=x, attention_mask=x.ne(pad).long(), labels=y, use_cache=False).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(params, 1, error_if_nonfinite=True)
            optimizer.step()
            losses.append(loss.item())
        after = digest(b"".join(map(raw, params)))
        if (
            after == before
            or not all(math.isfinite(v) and v >= 0 for v in losses)
            or any(optimizer.state[p]["step"].item() != start + steps for p in params)
            or not all(
                torch.isfinite(t).all()
                for p in params
                for t in (p, optimizer.state[p]["exp_avg"], optimizer.state[p]["exp_avg_sq"])
            )
        ):
            raise ValueError("Invalid optimizer update")
        data = encode()
        state = dict(
            recipe=recipe,
            step=start + steps,
            adapter=adapter,
            training=fixture,
            sha256=digest(data),
            payload=base64.b64encode(data).decode(),
        )
        result = dict(
            restored=restored, before=before, after=after, losses=losses, checkpoint=state
        )
        # Evaluate the actual checkpoint while both trained projections are still loaded.
        if score_update or (recipe == EPOCH and start + steps == steps * SEGMENTS):
            result["held_out"] = [x for i in range(0, 96, 16) for x in predict(range(i, i + 16))[0]]
        return result
    finally:
        for p, old in zip(params, original, strict=True):
            p.requires_grad_(False)
            p.grad = None
            p.copy_(old)
        if any(not torch.equal(p, old) for p, old in zip(params, original, strict=True)):
            raise RuntimeError("Serving weights changed")
