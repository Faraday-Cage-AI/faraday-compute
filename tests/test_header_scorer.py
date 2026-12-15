"""Batched scoring must preserve separate prompts, headers and decisions."""

import string

import pytest

from faraday_compute.header_scorer import DecoderHeaderScorer, _packs
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import (
    HeaderQuery,
    suggest_column_groups,
    suggest_columns,
)
from faraday_compute.qwen_header_scorer import QwenHeaderScorer


def row(*headers):
    return QuantityRow(tuple((name, 7100 + i) for i, name in enumerate(headers)))


pair = ReviewedSelection(("sold", "stock"), row("available", "delivered", "omit"), (2, 1))
trio = ReviewedSelection(
    ("warehouse", "ordered", "sold"), row("location", "needed", "shipped"), (1, 2, 3)
)
source = row("units", "on hand", "site", "other")


@pytest.mark.parametrize("brief", [False, True])
def test_same_names_can_mean_different_things_in_separate_groups(brief):
    calls = []

    def batch(requests):
        calls.append(requests)
        return (
            {"units": [9, 0, 0], "on hand": [0, 9, 0], "site": [0, 0, 9], "other": [0, 0, 9]},
            {
                "units": [0, 8, 0, 0],
                "on hand": [0, 0, 0, 8],
                "site": [8, 0, 0, 0],
                "other": [0, 0, 8, 0],
            },
        )

    tasks = [(pair, [source, source]), (trio, [source])]
    one, two = suggest_column_groups(tasks, score_batch=batch, brief=brief)
    assert len(calls) == 1
    a, b = calls[0]
    assert a.names == b.names and a.codes == "ABC" and b.codes == "ABCD"
    assert "710" not in repr(calls) and "omit" not in a.instruction
    assert ("Only output its letter" in a.instruction) is brief
    assert "delivered" in a.instruction and "shipped" in b.instruction
    assert len(one.layouts) == 1 and one.layouts[0].suggested == ("units", "on hand")
    assert two.layouts[0].suggested == ("site", "units", "other")

    def single(prompt, names, codes):
        if not brief:
            assert HeaderQuery(prompt, names, codes) == a
        return batch((a, b))[0]

    assert one == suggest_columns(pair, [source], score_headers=single)


def test_validate_whole_file_before_sharing_headers():
    def unexpected(*args):
        pytest.fail("invalid input reached the model")

    many = [
        row("first " + c, "second " + c, "third " + c, "fourth " + c)
        for c in string.ascii_lowercase
    ]
    for invalid in (
        [],
        [(pair, [source])] * 9,
        [(pair, [source]), (trio, [])],
        [(pair, [source] * 520)] * 2,
        [(pair, many)] * 3,
        [(pair, [source]), ("broken",)],
    ):
        with pytest.raises(ValueError):
            suggest_column_groups(invalid, score_batch=unexpected)
    with pytest.raises(ValueError):
        suggest_column_groups([(pair, [source])], score_batch=unexpected, brief=1)
    with pytest.raises(ValueError, match="one set"):
        suggest_column_groups([(pair, [source])], score_batch=lambda _: [])
    with pytest.raises(ValueError, match="Ambiguous"):
        suggest_column_groups(
            [(pair, [source])], score_batch=lambda req: [dict.fromkeys(req[0].names, [1, 1, 1])]
        )


def test_packing_limits_and_row_order():
    # Short prefix/long suffix followed by long prefix/short suffix would
    # exceed the budget if independently padded to their maxima.
    rows = [[[1] * p + [i] + [2] * (639 - p) for i in range(64)] for p in (3, 600)]
    rows.extend([rows[0][:2], rows[1][:2]])
    rows.extend([[[i] for i in range(12)], [[1, 2, 3]]])
    for share in (False, True):
        packed = list(_packs(rows, share))
        assert [r for pack in packed for n, group in pack for r in group] == sum(rows, [])
        for pack in packed:
            prefix = max(n for n, _ in pack)
            suffix = max(len(r) - n for n, group in pack for r in group)
            count = sum(len(g) for _, g in pack)
            assert prefix + suffix <= 640
            assert count * (prefix + suffix) <= 32 * 640
            assert all(bool(n) == bool(prefix) for n, _ in pack)


@pytest.mark.parametrize("family", ["qwen3", "llama"])
@pytest.mark.parametrize("reuse", [False, True])
def test_padded_batches_match_full_decoder_and_never_mix_tasks(
    offline_model_kernels, family, reuse
):
    import torch
    from transformers import LlamaConfig, LlamaForCausalLM, Qwen3Config, Qwen3ForCausalLM

    config, model_class = (
        (LlamaConfig, LlamaForCausalLM) if family == "llama" else (Qwen3Config, Qwen3ForCausalLM)
    )
    spec = config(
        vocab_size=96,
        hidden_size=32,
        head_dim=8,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=192,
        pad_token_id=0,
        eos_token_id=1,
        attn_implementation="sdpa",
    )
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(308)
        model = model_class(spec).eval()

    class Tokenizer:
        pad_token_id = None
        eos_token_id = 1

        def apply_chat_template(self, messages, **kwargs):
            return messages[0]["content"] + " | " + messages[1]["content"] + "!"

        def __call__(self, texts, **kwargs):
            return {"input_ids": [[ord(c) % 90 + 2 for c in s] for s in texts]}

    tok = Tokenizer()
    tasks = (
        HeaderQuery("red", ("one", "two", "many more", "different"), "ABC"),
        HeaderQuery("a much longer instruction", ("one", "two", "three"), "ABCD"),
        HeaderQuery("red", ("one",), "ABCD"),
        HeaderQuery("other", tuple("a" * i + "b" for i in range(1, 34)), "ABC"),
    )
    worker = DecoderHeaderScorer(model, tok, reuse)
    calls = []
    handle = model.model.register_forward_pre_hook(
        lambda m, a, k: calls.append(tuple(k["input_ids"].shape)), with_kwargs=True
    )
    try:
        output = worker.score_many(tasks)
    finally:
        handle.remove()
    if reuse:
        assert calls[0][0] == 2 and calls[1][0] == 7
    with torch.inference_mode():
        for query, result in zip(tasks, output, strict=True):
            assert list(result) == list(query.names)
            ids = [v[0] for v in tok(query.codes)["input_ids"]]
            for name in query.names:
                text = query.instruction + " | " + name + "!"
                expected = model(input_ids=torch.tensor(tok([text])["input_ids"])).logits[
                    0, -1, ids
                ]
                assert result[name] == pytest.approx(expected.tolist(), abs=1e-5)
    assert output[0]["one"] != output[1]["one"][:3]
    if family == "llama":
        with pytest.raises(ValueError, match="evaluation"):
            QwenHeaderScorer(model, tok).score_many(tasks)
    for invalid in [(), tasks * 3, (None,)]:
        with pytest.raises(ValueError):
            worker.score_many(invalid)
