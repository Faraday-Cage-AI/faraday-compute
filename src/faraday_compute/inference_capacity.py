"""Shared upper bounds for a single managed text generation."""

MAX_BATCH_SIZE = 32
MAX_PADDED_TOKENS = 8192


def batch_width(requested: int, prompt_tokens: int, output_tokens: int) -> int:
    """Allow a single long request. Reserve each batched row at its padded maximum."""
    return max(
        1, min(requested, MAX_BATCH_SIZE, MAX_PADDED_TOKENS // (prompt_tokens + output_tokens))
    )
