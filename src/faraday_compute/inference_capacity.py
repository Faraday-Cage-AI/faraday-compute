"""Shared upper bounds for a single managed text generation."""

MAX_BATCH_SIZE = 32
MAX_PADDED_TOKENS = 8192


def batch_width(
    requested: int, prompt_tokens: int, output_tokens: int, *, page_admission: bool = False
) -> int:
    """Bound callers separately from live KV pages on opted-in continuous workers."""
    padded = max(
        1, min(requested, MAX_BATCH_SIZE, MAX_PADDED_TOKENS // (prompt_tokens + output_tokens))
    )
    if page_admission and padded > 1:
        return min(requested, MAX_BATCH_SIZE)
    return padded


def prompt_groups(lengths: list[int], maximum: int) -> tuple[tuple[int, ...], ...]:
    """Split once at the largest padding saving. The oldest row goes first."""
    whole = (tuple(range(len(lengths))),)
    if len(lengths) < 2:
        return whole
    # A cut after n short prompts removes n * (longest - cutoff) padded positions.
    # Only pay for a second decode when that saving is substantial.
    width = max(lengths)
    saved, cutoff = max((n * (width - size), size) for n, size in enumerate(sorted(lengths), 1))
    if saved < max(1024, 16 * maximum) or saved * 4 < len(lengths) * width:
        return whole
    first, rest = [], []
    short_first = lengths[0] <= cutoff
    for i, size in enumerate(lengths):
        (first if (size <= cutoff) == short_first else rest).append(i)
    return tuple(first), tuple(rest)
