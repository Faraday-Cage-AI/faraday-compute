"""Partition one explicit inference request. No state survives between requests."""

from dataclasses import dataclass
from itertools import groupby
from os.path import commonprefix


@dataclass(frozen=True)
class Block:
    indices: tuple[int, ...]
    prefix: int
    padding: tuple[int, ...]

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
        or mode not in ("off", "decode", "sorted", "prefix")
    ):
        raise ValueError("Invalid batch settings")
    if any(not x or len(x) + output > limit for x in rows):
        raise ValueError("Unbatchable prompt length")
    groups = [range(len(rows))]
    if mode in ("sorted", "prefix"):
        indices = sorted(range(len(rows)), key=lambda i: (rows[i][:16], len(rows[i]), rows[i]))
        groups = [list(indices) for _, indices in groupby(indices, key=lambda i: rows[i][:16])]
    for group in groups:
        start = 0
        while start < len(group):
            stop = start + 1
            longest = len(rows[group[start]])
            while stop < min(start + width, len(group)):
                span = max(longest, len(rows[group[stop]]))
                if (stop + 1 - start) * (span + output) > limit:
                    break
                longest = span
                stop += 1
            ids = tuple(group[start:stop])
            prefix = 0
            if mode == "prefix" and len(ids) > 1:
                # Token equality, including the rendered system instructions, is essential.
                prefix = len(commonprefix([rows[i][:-1] for i in ids]))
            yield Block(ids, prefix, tuple(longest - len(rows[i]) for i in ids))
            start = stop


def padded(rows, block, pad):
    """Position a masked gap after the common prefix and before each suffix."""
    return [
        [pad] * gap + rows[i][block.prefix :]
        for i, gap in zip(block.indices, block.padding, strict=True)
    ]
