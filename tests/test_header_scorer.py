"""Batched scoring must preserve separate prompts, headers and decisions."""

import string
from itertools import combinations
from random import Random

import pytest

from faraday_compute.header_scorer import (
    DecoderHeaderScorer,
    _costed_batches,
    _packs,
    _suffix_batches,
)
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import (
    HeaderQuery,
    suggest_column_groups,
    suggest_columns,
)
from faraday_compute.qwen_header_scorer import QwenHeaderScorer

pytestmark = pytest.mark.benchmark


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


@pytest.mark.parametrize("limit", [None, True, 0, -1, 2.5, 32 * 640 + 1, "4096"])
def test_reject_invalid_batch_limits(limit):
    with pytest.raises(ValueError, match="batch token limit"):
        list(_packs([[[1]]], True, limit))


def test_reject_an_oversized_final_row_before_yielding_any_work():
    tasks = ([[[1], [2]]] * 3) + [[[1, 2, 3]]]
    with pytest.raises(ValueError, match="prompt exceeds"):
        next(_packs(iter(tasks), False, 2))


def test_each_pack_including_expanded_cached_positions_respects_limit():
    rng = Random(218)
    for _ in range(90):
        limit = rng.randint(1, 32 * 640)
        longest = min(640, limit)
        rows = []
        for i in range(rng.randint(1, 6)):
            prefix = [i] * rng.randrange(longest)
            group = [
                prefix + [j] * rng.randint(1, longest - len(prefix))
                for j in range(rng.randint(1, 40))
            ]
            rows.append(group)
        for share in (False, True):
            packed = list(_packs(map(iter, rows), share, limit))
            assert [r for p in packed for n, g in p for r in g] == sum(rows, [])
            for p in packed:
                width = max(n for n, _ in p)
                suffix = max(len(r) - n for n, g in p for r in g)
                assert (width + suffix) * sum(len(g) for n, g in p) <= limit
                assert width + suffix <= 640
                assert all(1 <= len(g) <= 32 for n, g in p)


def test_suffix_plan_charges_for_extra_forward_and_minimum_saving():
    def plan(sizes, enabled=True):
        groups = _suffix_batches([range(n) for n in sizes], enabled)
        return [list(g) for g in groups]

    assert plan([3, 5, 55]) == [[0, 1, 2]]  # 100 positions
    assert plan([64] * 24 + [74]) == [list(range(25))]  # 240 positions but below 20%
    assert plan([2, 50, 2, 2, 2]) == [[1], [0, 2, 3, 4]]  # exactly 192
    assert plan([3] * 4 + [50]) == [list(range(5))]
    assert plan([30] * 32) == [list(range(32))]
    assert plan([1, 500], enabled=False) == [[0, 1]]


def test_suffix_plan_minimizes_padding_across_all_possible_cuts():
    rng = Random(782)
    for _ in range(100):
        sizes = [rng.randint(1, 80) for _ in range(rng.randint(1, 256))]
        groups = _suffix_batches([range(n) for n in sizes], True)
        assert sorted(i for group in groups for i in group) == list(range(len(sizes)))
        assert 1 <= len(groups) <= 2 and len(groups[0]) <= len(groups[-1])
        cost = sum(len(group) * max(sizes[i] for i in group) for group in groups)
        original = len(sizes) * max(sizes)
        ordered = sorted(sizes)
        best = min(
            i * ordered[i - 1] + (len(ordered) - i) * ordered[-1]
            for i in range(1, len(ordered) + 1)
        )
        if original - best >= 192 and 5 * (original - best) >= original:
            assert cost == best
        else:
            assert cost == original


def test_costed_suffix_plan_restores_every_row_and_matches_exhaustive_partitions():
    rng = Random(591)
    for _ in range(120):
        sizes = [rng.randint(1, 16) for _ in range(rng.randint(1, 26))]
        extra = rng.randint(0, 40)
        groups = _costed_batches([range(n) for n in sizes], extra)
        assert 1 <= len(groups) <= 3
        assert list(map(len, groups)) == sorted(map(len, groups))
        assert all(group and group == sorted(group) for group in groups)
        assert sorted(i for group in groups for i in group) == list(range(len(sizes)))
        work = sum(len(group) * max(sizes[i] for i in group) for group in groups)
        # Independently try all sorted splits, including those inside runs of equal lengths.
        costs = []
        ordered = sorted(sizes)
        for n in range(3):
            for split in combinations(range(1, len(sizes)), n):
                spans = zip((0, *split), (*split, len(sizes)), strict=True)
                padded = sum(max(ordered[a:b]) * (b - a) for a, b in spans)
                costs.append((padded + n * extra, n + 1))
        assert (work + extra * (len(groups) - 1), len(groups)) == min(costs)


def test_equal_cost_keeps_fewer_passes_and_full_file_bound():
    rows = [range(n) for n in (1, 1, 11)]
    assert _costed_batches(rows, 20) == ([0, 1, 2],)
    assert _costed_batches(rows, 19) == ([2], [0, 1])
    assert _costed_batches([range(5)] * 256, 0) == (list(range(256)),)
    lengths = [23, 13, 16] * 64
    groups = _costed_batches([range(n) for n in lengths], 128)
    assert [len(group) for group in groups] == [64, 64, 64]
    assert [lengths[group[0]] for group in groups] == [13, 16, 23]


@pytest.mark.parametrize("cost", [-1, True, False, "128", 1.0, float("nan"), 20481])
def test_bad_pass_cost_is_rejected_before_tokenization(cost):
    with pytest.raises(ValueError, match="pass cost"):
        DecoderHeaderScorer(None, None, bucket_by_length=True, extra_pass_tokens=cost)
    with pytest.raises(ValueError, match="bucket_by_length"):
        DecoderHeaderScorer(None, None, extra_pass_tokens=128)


@pytest.mark.parametrize("bucket", [False, True])
@pytest.mark.parametrize("family", ["qwen3", "llama"])
@pytest.mark.parametrize("reuse", [False, True])
def test_padded_batches_match_full_decoder_and_never_mix_tasks(
    offline_model_kernels, family, reuse, bucket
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
    # Two tasks share names but have different instructions and output codes.
    # The long outliers are interleaved and belong to both cache owners.
    if bucket:
        headers = ("x", "y" * 60, "dd", "ddd", "w", "t")
        tasks = (
            HeaderQuery("one", headers, "ABC"),
            HeaderQuery("a much longer instruction", tuple(reversed(headers)), "ABCD"),
            *tasks,
        )
    worker = DecoderHeaderScorer(model, tok, reuse, bucket_by_length=bucket)
    calls = []
    handle = model.model.register_forward_pre_hook(
        lambda m, a, k: calls.append(tuple(k["input_ids"].shape)), with_kwargs=True
    )
    try:
        output = worker.score_many(tasks)
    finally:
        handle.remove()
    if bucket:
        if reuse:
            assert calls[0][0] == 4 and calls[1][0] == 2 and calls[2][0] == 17
        else:
            assert len(calls) == 2
    elif reuse:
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
    name = "x" if bucket else "one"
    assert output[0][name] != output[1][name][:3]
    if bucket:
        costed = DecoderHeaderScorer(model, tok, reuse, bucket, extra_pass_tokens=0)
        calls.clear()
        handle = model.model.register_forward_pre_hook(
            lambda m, a, k: calls.append(tuple(k["input_ids"].shape)), with_kwargs=True
        )
        try:
            three = costed.score_many(tasks)
        finally:
            handle.remove()
        if reuse:
            # Only the first pack shares these four prefixes. Singleton
            # groups and the 32-row group start separate packs after it.
            assert calls[:4] == [(4, 28), (2, 61), (3, 10), (14, 4)]
            assert len(calls) == 10
        else:
            assert len(calls) == 3
        for baseline, candidate in zip(output, three, strict=True):
            assert list(candidate) == list(baseline)
            for key in baseline:
                assert candidate[key] == pytest.approx(baseline[key], abs=1e-5)
        # Force several smaller batches, without assuming a particular split.
        cap = 180
        limited = DecoderHeaderScorer(model, tok, reuse, bucket, max_batch_tokens=cap)
        calls.clear()

        def record(m, a, kw):
            size, width = kw["input_ids"].shape
            previous = kw["cache"].get_seq_length() if "cache" in kw else 0
            calls.append(size * (width + previous))

        handle = model.model.register_forward_pre_hook(record, with_kwargs=True)
        try:
            split = limited.score_many(tasks)
            assert len(calls) > 3 and max(calls) <= cap
            for first, second in zip(output, split, strict=True):
                assert list(first) == list(second)
                for key, values in first.items():
                    assert second[key] == pytest.approx(values, abs=1e-5)
            calls.clear()
            with pytest.raises(ValueError, match="exceeds"):
                limited.score_many(tasks + (HeaderQuery("x" * cap, ("late",), "ABC"),))
            assert not calls
        finally:
            handle.remove()
    with pytest.raises(ValueError, match="boolean"):
        DecoderHeaderScorer(model, tok, bucket_by_length=1).score_many(tasks)
    if family == "llama":
        with pytest.raises(ValueError, match="evaluation"):
            QwenHeaderScorer(model, tok).score_many(tasks)
    for invalid in [(), tasks * 3, (None,)]:
        with pytest.raises(ValueError):
            worker.score_many(invalid)
