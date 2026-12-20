"""Check assignment against an exhaustive oracle and the decoder against full logits."""

import itertools
import random
import string

import pytest

import faraday_compute.quantity_scoring as scoring
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import suggest_columns
from faraday_compute.qwen_header_scorer import QwenHeaderScorer

pytestmark = pytest.mark.benchmark


def row(*headers):
    return QuantityRow(tuple((h, 7000 + i) for i, h in enumerate(headers)))


plan = ReviewedSelection(("requested", "sent"), row("delivered", "ordered", "unrelated"), (2, 1))


def test_global_choice_hides_values_and_avoids_repeated_calls():
    calls = []

    def score(prompt, names, codes):
        calls.append(names)
        assert codes == "ABC"
        assert "requested (example: ordered)" in prompt
        assert "sent (example: delivered)" in prompt
        assert "None of these fields" in prompt
        assert "7000" not in prompt and "unrelated" not in prompt
        return {"a": [10, 0, 0], "b": [0, 10, 0], "c": [11, 0, 0], "d": [0, 0, 9]}

    # 'c' would win over 'a' on the first layout alone. The second layout
    # constrains the choice of 'a' across both.
    items = [row("b", "a", "c"), row("a", "b", "d"), row("a", "c", "b")]
    result = suggest_columns(plan, items, score_headers=score)
    assert calls == [("a", "b", "c", "d")] and result.names_scored == 4
    assert [v.suggested for v in result.layouts] == [("a", "b"), ("a", "b")]
    assert result.layouts[0].headers == ("a", "b", "c") and result.score_gap > 0
    assert result == suggest_columns(plan, items * 17, score_headers=score)


def test_partition_disjoint_layouts():
    rows = [row(k + "one", k + "two", k + "other") for k in string.ascii_lowercase]

    def unique(prompt, names, codes):
        return {
            k: [5 if k.endswith(suffix) else 0 for suffix in ("one", "two", "other")] for k in names
        }

    answer = suggest_columns(plan, rows, score_headers=unique)
    assert len(answer.layouts) == 26 and answer.names_scored == 78
    assert all(
        z.suggested == (k + "one", k + "two")
        for z, k in zip(answer.layouts, string.ascii_lowercase, strict=True)
    )


def test_matches_exhaustive_search_including_ties_and_unsolvable_graphs():
    rng = random.Random(20261215)
    for roles in [2, 3]:
        sel = ReviewedSelection(
            tuple("xyz"[:roles]), row("one", "two", "three"), tuple(range(1, roles + 1))
        )
        for _ in range(26):
            layouts = rng.sample(list(itertools.combinations("abcde", 3)), rng.randrange(1, 5))
            names = sorted(set().union(*layouts))
            logits = {name: tuple(rng.randrange(-5, 6) for j in range(roles + 1)) for name in names}

            def scorer(prompt, requested, codes, copy=logits):
                return copy

            # A repeated header must select the same role in every layout.
            feasible = []
            for assignment in itertools.product(range(roles + 1), repeat=len(names)):
                labels = dict(zip(names, assignment, strict=True))
                if all(
                    all(sum(labels[n] == r for n in layout) == 1 for r in range(roles))
                    for layout in layouts
                ):
                    feasible.append((sum(logits[n][labels[n]] for n in names), assignment))
            feasible.sort(reverse=True)
            items = [row(*h) for h in layouts]
            if not feasible or (len(feasible) > 1 and feasible[0][0] == feasible[1][0]):
                with pytest.raises(ValueError, match="No consistent|Ambiguous"):
                    suggest_columns(sel, items, score_headers=scorer)
                continue
            result = suggest_columns(sel, items, score_headers=scorer)
            assert result.score_gap == feasible[0][0] - feasible[1][0]
            best = dict(zip(names, feasible[0][1], strict=True))
            for g in result.layouts:
                assert tuple(best[n] for n in g.suggested) == tuple(range(roles))


@pytest.mark.parametrize(
    "vector",
    [
        [],
        [1, 2],
        [True, 1, 2],
        [float("nan"), 1, 2],
        [1, 2, float("inf")],
        [1000001, 1, 2],
        "123",
        None,
    ],
)
def test_bad_model_scores_fail_the_entire_file(vector):
    with pytest.raises(ValueError, match="Invalid column scores"):
        suggest_columns(
            plan, [row("a", "b")], score_headers=lambda *_: {"a": vector, "b": [2, 3, 1]}
        )


def test_refuse_missing_scores_almost_tied_assignments_and_truncated_search(monkeypatch):
    rows = [row("a", "b")]
    with pytest.raises(ValueError, match="exactly one"):
        suggest_columns(plan, rows, score_headers=lambda *_: {"c": [4, 1, 0], "b": [2, 3, 1]})
    with pytest.raises(ValueError, match="Ambiguous"):
        suggest_columns(plan, rows, score_headers=lambda *_: {"a": [1e-7, 0, 0], "b": [0, 0, 0]})
    monkeypatch.setattr(scoring, "_MAX_SEARCH", 1)
    with pytest.raises(ValueError, match="search limit"):
        suggest_columns(plan, rows, score_headers=lambda *_: {"a": [4, 1, 0], "b": [2, 3, 1]})


def test_bad_or_excessive_input_never_starts_inference(monkeypatch):
    def reject(*args):
        pytest.fail("Scorer should not be called")

    for items in [
        [],
        [row("a")],
        [None],
        [row("a", "b")] * 1025,
        [row("a", a + b + "z") for a, b in list(itertools.product("abcdefghij", repeat=2))[:65]],
        [row(*(name + n for n in "abcdef")) for name in string.ascii_lowercase],
    ]:
        with pytest.raises(ValueError):
            suggest_columns(plan, items, score_headers=reject)
    monkeypatch.setattr(scoring, "_MAX_OPTIONS", 1)
    with pytest.raises(ValueError, match="Too many"):
        suggest_columns(plan, [row("a", "b")], score_headers=reject)


@pytest.mark.parametrize("reuse", [False, True])
def test_tiny_qwen_matches_independent_full_vocabulary_logits(offline_model_kernels, reuse):
    import torch
    from transformers import Qwen3Config, Qwen3ForCausalLM

    config = Qwen3Config(
        vocab_size=64,
        hidden_size=32,
        head_dim=8,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        max_position_embeddings=128,
        pad_token_id=0,
        eos_token_id=None,
        attn_implementation="sdpa",
    )
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(723)
        model = Qwen3ForCausalLM(config).eval()

    class Tokenizer:
        pad_token_id = 0

        def apply_chat_template(self, msgs, **kwargs):
            assert not kwargs["enable_thinking"] and kwargs["add_generation_prompt"]
            return "prefix" + msgs[1]["content"]

        def __call__(self, words, **kwargs):
            return {"input_ids": [[ord(c) % 63 + 1 for c in word] for word in words]}

    tok = Tokenizer()
    names = tuple("a" * i + "b" for i in range(1, 34))
    scorer = QwenHeaderScorer(model, tok, reuse)
    result = scorer("test", names, "ABCD")
    tokens = [s[0] for s in tok("ABCD")["input_ids"]]
    with torch.inference_mode():
        for name in names:
            full = model(input_ids=torch.tensor(tok(["prefix" + name])["input_ids"]))
            assert result[name] == pytest.approx(full.logits[0, -1, tokens].tolist(), abs=1e-5)
    with pytest.raises(ValueError, match="Invalid classification"):
        scorer("test", ("a", "a"), "ABC")
    model.train()
    with pytest.raises(ValueError, match="evaluation"):
        scorer("test", ("a",), "ABC")
