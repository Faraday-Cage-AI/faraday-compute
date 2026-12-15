"""Qwen3-specific entry point for local column scoring."""

from .header_scorer import DecoderHeaderScorer


class QwenHeaderScorer(DecoderHeaderScorer):
    """Only accept Qwen3 checkpoints. See DecoderHeaderScorer for batch scoring."""

    __slots__ = ()
    _families = ("qwen3",)
