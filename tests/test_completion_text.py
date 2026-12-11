from types import SimpleNamespace

import pytest

from faraday_compute.completion_text import CompletionText, completion_text

MODEL = SimpleNamespace(provider="bedrock", model="openai.gpt-oss-20b-1:0")


def test_bedrock_reasoning_never_leaks_across_any_two_chunk_boundary():
    wire = " \n<reasoning>synthetic-canary</reasoning>4 <reasoning>literal answer text"
    for split in range(len(wire) + 1):
        parser = CompletionText(MODEL)
        parts = [parser.feed(wire[:split]), parser.feed(wire[split:]), parser.finish()]
        assert "".join(parts) == "4 <reasoning>literal answer text"
        assert all("synthetic-canary" not in part for part in parts)
    parser = CompletionText(MODEL)
    assert "".join(parser.feed(c) for c in wire) + parser.finish() == (
        "4 <reasoning>literal answer text"
    )


@pytest.mark.parametrize("text", ["", " \n", "plain answer", "<reason>", "  <script>text"])
def test_plain_content_is_preserved(text):
    parser = CompletionText(MODEL)
    assert "".join(parser.feed(c) for c in text) + parser.finish() == text


@pytest.mark.parametrize("text", ["<r", "<reasoning>", "<reasoning>canary</reas"])
def test_truncated_reasoning_is_not_an_answer(text):
    parser = CompletionText(MODEL)
    assert parser.feed(text) == ""
    with pytest.raises(ValueError, match="Incomplete"):
        parser.finish()


@pytest.mark.parametrize(
    "provider,model",
    [("custom", MODEL.model), ("openai", MODEL.model), ("bedrock", "openai.other-model:0")],
)
def test_no_reasoning_rewrite_for_unqualified_provider_or_model(provider, model):
    text = "<reasoning>literal text</reasoning>answer"
    assert completion_text(SimpleNamespace(provider=provider, model=model), text) == text


def test_reasoning_buffer_remains_bounded():
    parser = CompletionText(MODEL)
    assert parser.feed("<reasoning>" + "x" * 128000) == ""
    assert len(parser.pending) <= 11
    assert parser.feed("</reasoning>answer") == "answer"
    assert parser.finish() == ""
