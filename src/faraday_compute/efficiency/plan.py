"""Partition one explicit inference request. No state survives between requests."""

from collections import Counter
from dataclasses import dataclass
from itertools import groupby, pairwise
from os.path import commonprefix


@dataclass(frozen=True)
class Block:
    indices: tuple[int, ...]
    prefix: int
    padding: tuple[int, ...]
    compact: bool = False
    # Only set for multiple distinct prefixes within this block. Each row
    # indexes one entry in the shared prefill, in first-seen order.
    sources: tuple[int, ...] = ()

    @property
    def reused_tokens(self):
        return (len(self.indices) - (len(set(self.sources)) or 1)) * self.prefix

    def initial(self, rows):
        """Select one copy of each exact prefix. Never reuse a suffix or a response."""
        if not self.sources:
            return [rows[self.indices[0]][: self.prefix]]
        initial = []
        for i, source in zip(self.indices, self.sources, strict=True):
            if source == len(initial):
                initial.append(rows[i][: self.prefix])
        return initial


class PrefixPool:
    """Exact prefill tables for one grouped call. Never store expanded rows or outputs."""

    def __init__(self, rows, plan, limit=128 * 1024 * 1024):
        self.remaining = Counter(self.key(b.initial(rows)) for b in plan if b.prefix)
        self.limit = limit
        self.entries = {}
        self.reused = 0

    @staticmethod
    def key(initial):
        # Order and shape matter. Each block applies its own gather after lookup.
        return tuple(map(tuple, initial))

    def take(self, initial):
        key = self.key(initial)
        self.remaining[key] -= 1
        if key not in self.entries:
            return None
        state, size = self.entries.pop(key)
        self.reused += len(key) * len(key[0])
        if self.remaining[key]:
            self.entries[key] = (state, size)
        return state

    def remember(self, initial, state, size):
        key = self.key(initial)
        if self.remaining[key] <= 0 or size > self.limit:
            return
        while self.entries and (
            len(self.entries) >= 4 or sum(n for _, n in self.entries.values()) + size > self.limit
        ):
            del self.entries[next(iter(self.entries))]
        self.entries[key] = (state, size)


def _grouped(rows, ids, prefix):
    """Choose a shared prefix length for a single rectangular prefill.

    Distinct prefixes can diverge only at the boundary of two adjacent
    lexicographically sorted rows. Check those lengths, including the cap
    that leaves a genuine suffix on the shortest row.
    """
    limit = min(len(rows[i]) for i in ids) - 1
    ordered = sorted(rows[i][:limit] for i in ids)
    lengths = {len(commonprefix((a, b))) for a, b in pairwise(ordered)}
    best = (len(ids) - 1) * prefix
    sources = ()
    for length in sorted(lengths):
        if length < 16 or length <= prefix:
            continue
        seen = {}
        mapping = tuple(seen.setdefault(tuple(rows[i][:length]), len(seen)) for i in ids)
        saved = (len(ids) - len(seen)) * length
        # Avoid a second model pass for mostly unique instructions.
        if saved > best and len(seen) * 2 <= len(ids):
            prefix, best, sources = length, saved, mapping
    return prefix, sources


def batches(rows, width, mode, limit=8192, *, output=0):
    """Schedule identical input IDs with optional length bucketing and exact KV sharing.

    Input order is restored by index. Retain one real token on every row so that
    even duplicate prompts compute independent next-token distributions.
    """
    if (
        type(width) is not int
        or type(output) is not int
        or output < 0
        or not 1 <= width <= 128
        or not rows
        or mode not in ("off", "decode", "sorted", "prefix", "compact", "adaptive", "grouped")
    ):
        raise ValueError("Invalid batch settings")
    if any(not x or len(x) + output > limit for x in rows):
        raise ValueError("Unbatchable prompt length")
    groups = [range(len(rows))]
    if mode in ("sorted", "prefix"):
        indices = sorted(range(len(rows)), key=lambda i: (rows[i][:16], len(rows[i]), rows[i]))
        groups = [list(indices) for _, indices in groupby(indices, key=lambda i: rows[i][:16])]
    if mode in ("adaptive", "grouped"):
        # Keep similar lengths together even when the initial tokens differ.
        groups = [sorted(range(len(rows)), key=lambda i: (len(rows[i]), rows[i]))]
    for group in groups:
        start = 0
        while start < len(group):
            stop = start + 1
            longest = len(rows[group[start]])
            while stop < min(start + width, len(group)):
                span = max(longest, len(rows[group[stop]]))
                if mode in ("adaptive", "grouped") and 2 * span > 3 * len(rows[group[start]]):
                    break
                if (stop + 1 - start) * (span + output) > limit:
                    break
                longest = span
                stop += 1
            ids = tuple(group[start:stop])
            prefix = 0
            if mode in ("prefix", "adaptive", "grouped") and len(ids) > 1:
                # Token equality, including the rendered system instructions, is essential.
                prefix = len(commonprefix([rows[i][:-1] for i in ids]))
                if mode in ("adaptive", "grouped") and prefix < 16:
                    prefix = 0
            sources = ()
            if mode == "grouped" and len(ids) > 1:
                prefix, sources = _grouped(rows, ids, prefix)
            yield Block(
                ids,
                prefix,
                tuple(longest - len(rows[i]) for i in ids),
                mode in ("compact", "adaptive", "grouped"),
                sources,
            )
            start = stop


def padded(rows, block, pad):
    """Position a masked gap after the common prefix and before each suffix."""
    return [
        [pad] * gap + rows[i][block.prefix :]
        for i, gap in zip(block.indices, block.padding, strict=True)
    ]


class Streams:
    """Track original row positions separately from shrinking decoder state."""

    def __init__(self, block, eos):
        self.active = list(range(len(block.indices)))
        self.answers = [[] for _ in self.active]
        self.compact = block.compact
        self.eos = eos

    def advance(self, tokens):
        """Return None for unchanged layout, [] for done, or indices to retain."""
        keep = []
        for pos, (row, token) in enumerate(zip(self.active, tokens, strict=True)):
            answer = self.answers[row]
            if not answer or answer[-1] != self.eos:
                answer.append(token)
                if token != self.eos:
                    keep.append(pos)
        if not keep:
            return []
        if not self.compact or len(keep) == len(self.active):
            return None
        self.active = [self.active[i] for i in keep]
        return keep


def extra_modes(settings):
    """Profile only the options explicitly requested in the signed settings."""
    mixed = settings.get("mixed_decode", False)
    grouped = settings.get("grouped_prefill", False)
    if type(mixed) is not bool or type(grouped) is not bool:
        raise ValueError("Expected boolean decode settings")
    modes = ["compact"] if mixed else []
    if mixed or grouped:
        modes.append("adaptive")
    if grouped:
        modes.append("grouped")
    return modes
