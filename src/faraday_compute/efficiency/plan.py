"""Partition one explicit inference request. No state survives between requests."""

from dataclasses import dataclass
from itertools import groupby
from os.path import commonprefix


@dataclass(frozen=True)
class Block:
    indices: tuple[int, ...]
    prefix: int
    padding: tuple[int, ...]
    compact: bool = False

    @property
    def reused_tokens(self):
        return (len(self.indices) - 1) * self.prefix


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
        or mode not in ("off", "decode", "sorted", "prefix", "compact", "adaptive")
    ):
        raise ValueError("Invalid batch settings")
    if any(not x or len(x) + output > limit for x in rows):
        raise ValueError("Unbatchable prompt length")
    groups = [range(len(rows))]
    if mode in ("sorted", "prefix"):
        indices = sorted(range(len(rows)), key=lambda i: (rows[i][:16], len(rows[i]), rows[i]))
        groups = [list(indices) for _, indices in groupby(indices, key=lambda i: rows[i][:16])]
    if mode == "adaptive":
        # Keep similar lengths together even when the initial tokens differ.
        groups = [sorted(range(len(rows)), key=lambda i: (len(rows[i]), rows[i]))]
    for group in groups:
        start = 0
        while start < len(group):
            stop = start + 1
            longest = len(rows[group[start]])
            while stop < min(start + width, len(group)):
                span = max(longest, len(rows[group[stop]]))
                if mode == "adaptive" and 2 * span > 3 * len(rows[group[start]]):
                    break
                if (stop + 1 - start) * (span + output) > limit:
                    break
                longest = span
                stop += 1
            ids = tuple(group[start:stop])
            prefix = 0
            if mode in ("prefix", "adaptive") and len(ids) > 1:
                # Token equality, including the rendered system instructions, is essential.
                prefix = len(commonprefix([rows[i][:-1] for i in ids]))
                if mode == "adaptive" and prefix < 16:
                    prefix = 0
            yield Block(
                ids,
                prefix,
                tuple(longest - len(rows[i]) for i in ids),
                mode in ("compact", "adaptive"),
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
