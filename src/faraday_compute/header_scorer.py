"""Batched next-token scoring for one file of column matching tasks."""

from dataclasses import dataclass
from typing import ClassVar

from .quantity_scoring import HeaderQuery

# Preserve the original 32 x 640 token memory bound for every forward pass.
_MAX_TOKENS = 32 * 640
_MAX_TASKS = 8
_MAX_NAMES = 256


def _prefix_length(rows):
    """Always reserve a final real token for scoring."""
    if len(rows) < 2:
        return 0
    shortest = min(map(len, rows))
    for i, column in enumerate(zip(*rows, strict=False)):
        if len(set(column)) > 1:
            return min(i, shortest - 1)
    return shortest - 1


def _packs(tasks, share):
    # Only the maximum prompt and suffix lengths determine the padded sequence
    # length. Keep individual task prefixes intact when possible.
    pack = []
    count = prefix = suffix = 0
    for rows in tasks:
        for start in range(0, len(rows), 32):
            group = rows[start : start + 32]
            n = _prefix_length(group) if share else 0
            width = max(map(len, group)) - n
            length = max(prefix, n) + max(suffix, width)
            size = (count + len(group)) * length
            if count and (length > 640 or size > _MAX_TOKENS or bool(n) != bool(prefix)):
                yield pack
                pack = []
                count = prefix = suffix = 0
            pack.append((n, group))
            prefix = max(prefix, n)
            suffix = max(suffix, width)
            count += len(group)
    if pack:
        yield pack


@dataclass(frozen=True, slots=True)
class DecoderHeaderScorer:
    """Score several reviewed tasks in one forward batch on one trusted local model.

    Supply an unquantized Qwen3 or Llama decoder in eval mode with its matching
    tokenizer. The caller serializes access. No cache survives a batch.
    """

    model: object
    tokenizer: object
    reuse_prefix: bool = True
    _families: ClassVar[tuple[str, ...]] = ("qwen3", "llama")

    def __call__(self, instruction, names, codes):
        return self.score_many((HeaderQuery(instruction, names, codes),))[0]

    def _encode(self, task):
        tokenizer = self.tokenizer
        rendered = [
            tokenizer.apply_chat_template(
                [
                    {"role": "system", "content": task.instruction},
                    {"role": "user", "content": name},
                ],
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )
            for name in task.names
        ]
        rows = tokenizer(rendered, add_special_tokens=False, return_attention_mask=False)[
            "input_ids"
        ]
        if (
            len(rows) != len(task.names)
            or any(not 1 <= len(row) <= 640 for row in rows)
            or len(set(map(tuple, rows))) != len(task.names)
        ):
            raise ValueError("Invalid, duplicate or oversized tokenized column")
        return rows

    def score_many(self, tasks: tuple[HeaderQuery, ...]) -> tuple[dict, ...]:
        import torch

        if (
            type(tasks) is not tuple
            or not 1 <= len(tasks) <= _MAX_TASKS
            or not all(type(task) is HeaderQuery for task in tasks)
            or sum(len(q.names) for q in tasks) > _MAX_NAMES
        ):
            raise ValueError("Expected up to eight tasks and 256 header scores")
        model = self.model
        if (
            model.config.model_type not in self._families
            or model.training
            or type(self.reuse_prefix) is not bool
            or getattr(model, "is_quantized", False)
        ):
            raise ValueError(
                "Use a compatible unquantized model in evaluation mode and a boolean cache setting"
            )
        pad = self.tokenizer.pad_token_id
        if pad is None:
            pad = getattr(self.tokenizer, "eos_token_id", None)
        if type(pad) is not int or pad < 0:
            raise ValueError("A single padding or end token is required")
        codes = max((t.codes for t in tasks), key=len)
        tokens = self.tokenizer(list(codes), add_special_tokens=False, return_attention_mask=False)[
            "input_ids"
        ]
        if (
            len(tokens) != len(codes)
            or any(len(x) != 1 for x in tokens)
            or len({x[0] for x in tokens}) != len(codes)
        ):
            raise ValueError("Each letter must encode to a distinct single token")
        output = model.get_output_embeddings()
        if output.bias is not None or output.weight.device != model.device:
            raise ValueError("Use an unsharded model with a bias-free output layer")
        encoded = [self._encode(task) for task in tasks]
        with torch.inference_mode():
            # Project only the letter logits. Avoid allocating a full vocabulary
            # for every prompt position, including padding.
            indices = torch.tensor([x[0] for x in tokens], device=model.device)
            head = output.weight.index_select(0, indices).float()
            scores = []
            for pack in _packs(encoded, self.reuse_prefix):
                scores.extend(self._forward(torch, pack, head, pad))
        values = iter(scores)
        return tuple(
            {name: next(values)[: len(task.codes)] for name in task.names} for task in tasks
        )

    def _forward(self, torch, pack, head, pad):
        device = self.model.device
        decoder = self.model.model
        width = max(n for n, _ in pack)
        rows = [row[n:] for n, group in pack for row in group]
        span = max(map(len, rows))
        args = {}
        if width:
            # One cache row per group. Replicate only its own keys and values
            # to its suffixes, even if two tasks share identical header names.
            prefixes = []
            masks = []
            owners = []
            for i, (n, group) in enumerate(pack):
                prefixes.append([pad] * (width - n) + group[0][:n])
                owners.extend([i] * len(group))
                masks.append([0] * (width - n) + [1] * n)
            parent = torch.tensor(owners, device=device)
            opts = {}
            if any(n != width for n, _ in pack):
                # Left padding aligns cache lengths. Mask it on both passes and
                # count positions from zero for each actual prefix.
                mask = torch.tensor(masks, device=device)
                opts["attention_mask"] = mask
                opts["position_ids"] = (mask.cumsum(1) - 1).clamp_min(0)
                visible = mask.index_select(0, parent)
                suffix_mask = visible.new_ones((len(rows), span))
                args["attention_mask"] = torch.cat((visible, suffix_mask), dim=1)
                args["position_ids"] = visible.sum(dim=1, keepdim=True) + torch.arange(
                    span, device=device
                )
            state = decoder(
                input_ids=torch.tensor(prefixes, device=device),
                use_cache=True,
                return_dict=True,
                **opts,
            )
            state.cache.batch_select_indices(parent)
            args["cache"] = state.cache
        # The last real token precedes right padding, so the causal decoder
        # cannot see any padded suffix tokens at the positions we score.
        ids = torch.tensor([r + [pad] * (span - len(r)) for r in rows], device=device)
        state = decoder(input_ids=ids, use_cache=bool(width), return_dict=True, **args)
        pos = torch.tensor([len(r) - 1 for r in rows], device=device)
        last = state.last_hidden_state[torch.arange(len(rows), device=device), pos]
        return (last.float() @ head.T).cpu().tolist()
