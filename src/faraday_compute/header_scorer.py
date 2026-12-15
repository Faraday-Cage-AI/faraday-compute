"""Batched next-token scoring for one file of column matching tasks."""

from abc import ABC, abstractmethod
from bisect import bisect_left
from copy import copy, deepcopy
from dataclasses import dataclass, field
from typing import ClassVar, Literal

from .header_similarity import _words
from .header_tree import tree_scores
from .quantity_references import _LABEL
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


def _groups(rows, token_limit):
    # Even before sharing a prefix, every group must fit when padded to its
    # longest row. A single long name shouldn't shrink all the other groups.
    group = []
    width = 0
    for row in rows:
        if len(group) == 32 or (len(group) + 1) * max(width, len(row)) > token_limit:
            yield group
            group = []
            width = 0
        group.append(row)
        width = max(width, len(row))
    if group:
        yield group


def _packs(tasks, share, token_limit=_MAX_TOKENS):
    # Reject the complete file before the first forward pass, even when the
    # overlong prompt is in the last task.
    if type(token_limit) is not int or not 1 <= token_limit <= _MAX_TOKENS:
        raise ValueError(f"Expected a batch token limit from 1 to {_MAX_TOKENS}")
    tasks = [list(rows) for rows in tasks]
    if any(len(row) > token_limit for rows in tasks for row in rows):
        raise ValueError("A column prompt exceeds the batch token limit")
    # Only the maximum prompt and suffix lengths determine the padded sequence
    # length. Keep individual task prefixes intact when possible.
    pack = []
    count = prefix = suffix = 0
    for rows in tasks:
        for group in _groups(rows, token_limit):
            n = _prefix_length(group) if share else 0
            width = max(map(len, group)) - n
            length = max(prefix, n) + max(suffix, width)
            size = (count + len(group)) * length
            if count and (length > 640 or size > token_limit or bool(n) != bool(prefix)):
                yield pack
                pack = []
                count = prefix = suffix = 0
            pack.append((n, group))
            prefix = max(prefix, n)
            suffix = max(suffix, width)
            count += len(group)
    if pack:
        yield pack


def _costed_batches(rows, extra_pass_tokens):
    """Minimize padded positions plus a device-specific cost for each extra pass."""
    sizes = list(map(len, rows))
    ordered = sorted(sizes)
    widest = ordered[-1]
    # At fixed widths it is always cheapest to place a row in the narrowest
    # group that fits. Equal lengths can stay together. Try every one- and
    # two-cut plan over distinct lengths, with at most 256 rows to consider.
    ends = [(i, n) for i, n in enumerate(ordered[:-1], 1) if n < ordered[i]]
    best = (len(rows) * widest, 0, ())
    for j, (count, width) in enumerate(ends):
        tail = (len(rows) - count) * widest + extra_pass_tokens
        best = min(best, (count * width + tail, 1, (width,)))
        for first, narrow in ends[:j]:
            cost = first * narrow + (count - first) * width + tail + extra_pass_tokens
            best = min(best, (cost, 2, (narrow, width)))
    _, _, cuts = best
    groups = [[] for _ in range(len(cuts) + 1)]
    for index, n in enumerate(sizes):
        groups[bisect_left(cuts, n)].append(index)
    return tuple(sorted(groups, key=len))


def _suffix_batches(rows, enabled):
    """Choose at most one split. A short batch runs first to bound cache copies."""
    indexes = range(len(rows))
    if not enabled:
        return (indexes,)
    lengths = list(map(len, rows))
    widest = max(lengths)
    total = len(rows) * widest
    # For a cut at width w, rows wider than w still pay for the widest row.
    # All shorter rows save exactly (widest - w) model positions apiece.
    saved, cut = max(
        (count * (widest - width), width) for count, width in enumerate(sorted(lengths), 1)
    )
    if saved < 192 or saved * 5 < total:
        return (indexes,)
    groups = ([], [])
    for i, length in enumerate(lengths):
        groups[int(length > cut)].append(i)
    return tuple(sorted(groups, key=len))


@dataclass(frozen=True, slots=True)
class _HeaderScorer(ABC):
    """Common prompt construction and batch limits for letter scoring."""

    model: object
    tokenizer: object
    reuse_prefix: bool = True
    bucket_by_length: bool = False
    max_batch_tokens: int = _MAX_TOKENS
    extra_pass_tokens: int | None = None
    answer_form: bool | Literal["strict"] = False
    decoder_depth: int | None = None
    normalize_headers: bool = field(default=False, kw_only=True)

    def __post_init__(self):
        if type(self.normalize_headers) is not bool:
            raise ValueError("Expected a boolean normalize_headers setting")
        if self.decoder_depth is not None and (
            type(self.decoder_depth) is not int or self.decoder_depth < 1
        ):
            raise ValueError("Use a positive integer for decoder_depth")
        if type(self.answer_form) is not bool and not (
            type(self.answer_form) is str and self.answer_form == "strict"
        ):
            raise ValueError("Expected a boolean answer_form setting or 'strict'")
        if self.extra_pass_tokens is not None and (
            self.bucket_by_length is not True
            or type(self.extra_pass_tokens) is not int
            or not 0 <= self.extra_pass_tokens <= _MAX_TOKENS
        ):
            raise ValueError("Use bucket_by_length and a pass cost of 0 to 20480 positions")

    def __call__(self, instruction, names, codes):
        return self.score_many((HeaderQuery(instruction, names, codes),))[0]

    def _encode(self, task):
        tokenizer = self.tokenizer

        def prompt(content):
            return tokenizer.apply_chat_template(
                [
                    {"role": "system", "content": task.instruction},
                    {"role": "user", "content": content},
                ],
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )

        names = task.names
        if self.answer_form or self.normalize_headers:
            if any(not _LABEL.fullmatch(h) or h != h.strip() for h in names):
                raise ValueError("Expected plain column labels")
        if self.normalize_headers:
            # Only change prompt text. The caller still addresses scores by
            # the original names, even across differently formatted layouts.
            names = tuple(_words(h) for h in names)
            if len(set(names)) != len(names):
                raise ValueError("Distinct column labels coincide after normalization")
        if self.answer_form:
            # Keep chat delimiters and the assistant preamble in the reusable
            # prefix. Only plain field labels may follow the assistant marker.
            start = prompt(
                "Pick one letter. Only choose an option that means the SAME thing. "
                "Ignore differences in wording. Reject any option where a key qualifier differs."
                if self.answer_form == "strict"
                else "Classify the following column. Complete the line with its letter."
            )
            rendered = [f"{start}Column: {name}\nAnswer:" for name in names]
        else:
            rendered = [prompt(name) for name in names]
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
        if (
            type(tasks) is not tuple
            or not 1 <= len(tasks) <= _MAX_TASKS
            or not all(type(task) is HeaderQuery for task in tasks)
            or sum(len(q.names) for q in tasks) > _MAX_NAMES
        ):
            raise ValueError("Expected up to eight tasks and 256 header scores")
        if type(self.reuse_prefix) is not bool or type(self.bucket_by_length) is not bool:
            raise ValueError("Use a boolean cache setting and a boolean length setting")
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
        encoded = [self._encode(task) for task in tasks]
        packs = _packs(encoded, self.reuse_prefix, self.max_batch_tokens)
        values = iter(self._compute(packs, [row[0] for row in tokens], pad))
        return tuple(
            {name: next(values)[: len(task.codes)] for name in task.names} for task in tasks
        )

    def _depth(self, decoder):
        count = len(decoder.layers)
        if self.decoder_depth is None:
            return count
        if self.decoder_depth > count:
            raise ValueError("decoder_depth exceeds the available layers")
        return self.decoder_depth

    def _batches(self, rows):
        if self.extra_pass_tokens is None:
            return _suffix_batches(rows, self.bucket_by_length)
        return _costed_batches(rows, self.extra_pass_tokens)

    @abstractmethod
    def _compute(self, packs, letters, pad):
        """Return the per-column logits in input order."""


@dataclass(frozen=True, slots=True)
class DecoderHeaderScorer(_HeaderScorer):
    """Score several reviewed tasks in one forward batch on one trusted local model.

    Set decoder_depth only after validating a fixed earlier exit on held-out
    layouts. Fewer layers change the predictions and leave all weights resident.
    Supply an unquantized Qwen3 or Llama decoder in eval mode with its matching
    tokenizer. The caller serializes access. No cache survives a batch.
    The batch limit counts padded positions including expanded prefixes.
    It does not bound model memory in bytes or total tokens across batches.

    With tree_attention, use full SDPA attention to score the shared prefix
    and the isolated branches in one pass. This replaces suffix bucketing.
    The 4D mask can change kernel selection and floating-point results.
    """

    tree_attention: bool = False
    _families: ClassVar[tuple[str, ...]] = ("qwen3", "llama")

    def _decoder(self):
        decoder = self.model.model
        if self.decoder_depth is None:
            return decoder
        depth = self._depth(decoder)
        if depth == len(decoder.layers):
            return decoder
        # A shallow copy alone shares the nn.Module child registry. Clone
        # that mapping before replacing the stack. The read-only blocks,
        # final norm and embeddings continue to use their original weights.
        view = copy(decoder)
        view._modules = {**decoder._modules, "layers": decoder.layers[:depth]}
        view.config = copy(decoder.config)
        view.config.num_hidden_layers = depth
        if getattr(view.config, "layer_types", None) is not None:
            view.config.layer_types = decoder.config.layer_types[:depth]
        return view

    def _compute(self, packs, letters, pad):
        import torch

        model = self.model
        if (
            model.config.model_type not in self._families
            or model.training
            or getattr(model, "is_quantized", False)
        ):
            raise ValueError(
                "Use a compatible unquantized model in evaluation mode and a boolean cache setting"
            )
        if type(self.tree_attention) is not bool:
            raise ValueError("Use a boolean tree_attention setting")
        if self.tree_attention and (
            not self.reuse_prefix
            or self.bucket_by_length
            or getattr(model.config, "_attn_implementation", None) != "sdpa"
            or getattr(model.config, "sliding_window", None)
            or any(
                t != "full_attention" for t in (getattr(model.config, "layer_types", None) or ())
            )
        ):
            raise ValueError("Tree scoring needs full SDPA, prefix reuse and no suffix bucketing")
        decoder = self._decoder()
        output = model.get_output_embeddings()
        if output.bias is not None or output.weight.device != model.device:
            raise ValueError("Use an unsharded model with a bias-free output layer")
        with torch.inference_mode():
            # Project only the letter logits. Avoid allocating a full vocabulary
            # for every prompt position, including padding.
            indices = torch.tensor(letters, device=model.device)
            head = output.weight.index_select(0, indices).float()
            scores = []
            for pack in packs:
                if self.tree_attention:
                    scores.extend(
                        tree_scores(torch, decoder, pack, head, pad, self.max_batch_tokens)
                    )
                else:
                    scores.extend(self._forward(torch, decoder, pack, head, pad))
        return scores

    def _forward(self, torch, decoder, pack, head, pad):
        device = self.model.device
        width = max(n for n, _ in pack)
        rows = [row[n:] for n, group in pack for row in group]
        cache = mask = None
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
            opts = {}
            if any(n != width for n, _ in pack):
                # Left padding aligns cache lengths. Mask it on both passes and
                # count positions from zero for each actual prefix.
                mask = torch.tensor(masks, device=device)
                opts["attention_mask"] = mask
                opts["position_ids"] = (mask.cumsum(1) - 1).clamp_min(0)
            cache = decoder(
                input_ids=torch.tensor(prefixes, device=device),
                use_cache=True,
                return_dict=True,
                **opts,
            ).cache
        groups = self._batches(rows)
        scores = [None] * len(rows)
        for batch, indices in enumerate(groups):
            subset = [rows[i] for i in indices]
            args = {}
            if cache is not None:
                # Selection and decoding mutate the cache. Each smaller batch
                # gets its own copy of the original, unexpanded prefixes.
                active = cache if batch == len(groups) - 1 else deepcopy(cache)
                parent = torch.tensor([owners[i] for i in indices], device=device)
                active.batch_select_indices(parent)
                args["cache"] = active
                if mask is not None:
                    visible = mask.index_select(0, parent)
                    span = max(map(len, subset))
                    suffix_mask = visible.new_ones((len(subset), span))
                    args["attention_mask"] = torch.cat((visible, suffix_mask), dim=1)
                    args["position_ids"] = visible.sum(dim=1, keepdim=True) + torch.arange(
                        span, device=device
                    )
            values = self._score_rows(torch, decoder, subset, head, pad, args)
            for index, score in zip(indices, values, strict=True):
                scores[index] = score
        return scores

    def _score_rows(self, torch, decoder, rows, head, pad, args):
        device = self.model.device
        span = max(map(len, rows))
        # The last real token precedes right padding, so the causal decoder
        # cannot see any padded suffix tokens at the positions we score.
        ids = torch.tensor([r + [pad] * (span - len(r)) for r in rows], device=device)
        state = decoder(input_ids=ids, use_cache="cache" in args, return_dict=True, **args)
        pos = torch.tensor([len(r) - 1 for r in rows], device=device)
        last = state.last_hidden_state[torch.arange(len(rows), device=device), pos]
        return (last.float() @ head.T).cpu().tolist()
