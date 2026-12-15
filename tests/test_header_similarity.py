"""Similarity must never read row amounts, approvals from another task or stale evidence."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from faraday_compute.header_similarity import HeaderSimilarity
from faraday_compute.quantity_batch import ReviewedSelection
from faraday_compute.quantity_layouts import ReviewedLayout
from faraday_compute.quantity_references import QuantityRow
from faraday_compute.quantity_scoring import ColumnTask, suggest_column_groups


def row(*names):
    return QuantityRow(tuple((n, 7001 + i) for i, n in enumerate(names)))


fields = ("incoming", "outgoing")
approved = ReviewedSelection(fields, row("unused", "sent", "received"), (3, 2))
closed = ColumnTask(
    approved,
    [row("old", "site", "left")],
    (ReviewedLayout(fields, ("old", "site", "left"), ("old", "left"), canonical_order=True),),
)
source = row("unitsIn", "XML_OUT", "site")
task = (approved, [source])


@pytest.mark.parametrize("weight", [0, -1, 101, True, "10", float("nan"), float("inf")])
def test_strength_must_be_finite_bounded_and_positive(weight):
    with pytest.raises(ValueError, match="weight"):
        HeaderSimilarity(None, None, weight)


def unexpected(*args, **kwargs):
    pytest.fail("Unexpected scoring call")


def test_fully_reviewed_and_invalid_tasks_skip_both_models():
    sim = HeaderSimilarity(None, None, 1)
    (result,) = suggest_column_groups([closed], score_batch=unexpected, similarity=sim)
    assert result.names_scored == 0 and result.layouts[0].suggested == ("old", "left")
    with pytest.raises(ValueError, match="Invalid column scores"):
        suggest_column_groups(
            [task, task],
            score_batch=lambda qs: [
                {n: [x, 1, 2] for n in q.names} for x, q in zip([0, float("nan")], qs, strict=True)
            ],
            similarity=sim,
        )
    with pytest.raises(ValueError, match="configuration"):
        suggest_column_groups([task], score_batch=unexpected, similarity=True)
    with pytest.raises(ValueError):
        suggest_column_groups([task, (approved, [])], score_batch=unexpected, similarity=sim)


@pytest.fixture
def models():
    torch = pytest.importorskip("torch")

    class Tokenizer:
        padding_side = "right"
        width = 2

        def __init__(self):
            self.calls = []

        def __call__(self, text, **opts):
            assert opts == {"padding": True, "return_tensors": "pt", "truncation": False}
            self.calls.append(text)
            index = dict.fromkeys(("incoming", "received", "units in"), 0)
            index.update(dict.fromkeys(("outgoing", "sent", "xml out"), 1))
            index.update(dict.fromkeys(("location", "site"), 2))
            ids = torch.zeros((len(text), self.width), dtype=torch.long)
            ids[:, 0] = torch.tensor([index[t] for t in text])
            mask = torch.zeros_like(ids)
            mask[:, 0] = 1
            return {"input_ids": ids, "attention_mask": mask}

    class Encoder:
        device = "cpu"
        training = False
        error = None

        def __call__(self, input_ids, attention_mask):
            assert torch.is_inference_mode_enabled()
            h = torch.nn.functional.one_hot(input_ids, 3).float()
            h[:, 1, :] = 1000  # Must have no effect on the mean or the vector norm.
            if self.error == "size":
                h = h[:-1]
            elif self.error is not None:
                h[0, 0, :] = self.error
            return SimpleNamespace(last_hidden_state=h)

    return Encoder(), Tokenizer()


def test_task_boundaries_and_masked_pooling(models):
    enc, tok = models
    sim = HeaderSimilarity(enc, tok, 4)
    other = ReviewedSelection(
        ("outgoing", "location", "incoming"), row("received", "sent", "site"), (2, 3, 1)
    )
    saved = [
        {"XML_OUT": [0, 1, 0], "unitsIn": [0, 0, 0], "site": [1, 0, 0]},
        {"XML_OUT": [0, 0, 1, 0], "unitsIn": [0, 1, 0, 0], "site": [1, 0, 0, 0]},
    ]
    original = deepcopy(saved)
    calls = []

    def score(qs):
        calls.append(qs)
        return saved

    tasks = [task, closed, (other, [source])]
    base = suggest_column_groups(tasks, score_batch=score)
    assert base[0].layouts[0].suggested == ("site", "XML_OUT")
    one, two, three = suggest_column_groups(tasks, score_batch=score, similarity=sim)
    assert one.layouts[0].suggested == ("unitsIn", "XML_OUT")
    assert two == base[1]
    assert three.layouts[0].suggested == ("XML_OUT", "site", "unitsIn")
    assert calls[0] == calls[1] and len(calls[0]) == 2
    assert saved == original
    assert tok.calls == [
        [
            "incoming",
            "outgoing",
            "received",
            "sent",
            "xml out",
            "site",
            "units in",
            "outgoing",
            "location",
            "incoming",
            "sent",
            "site",
            "received",
            "xml out",
            "site",
            "units in",
        ]
    ]
    assert suggest_column_groups(tasks, score_batch=score) == base
    assert len(tok.calls) == 1


def test_fixed_cosine_sum_preserves_no_match_and_original_names(models):
    sim = HeaderSimilarity(*models, 10)
    groups = [(fields, ("sent", "received"), ("unitsIn", "units_in"))]
    source = [{"unitsIn": [0, -1, 7], "units_in": [3, 2, 1]}]
    assert sim._adjust(groups, source) == [{"unitsIn": [5, 4, 7], "units_in": [8, 7, 1]}]


@pytest.mark.parametrize("error", ["size", float("inf"), 0, float("nan")])
def test_reject_bad_embeddings(models, error):
    models[0].error = error
    with pytest.raises(ValueError, match="embedding"):
        HeaderSimilarity(*models, 1)._adjust([(fields, fields, ("site",))], [{"site": [0, 0, 1]}])


def test_reject_training_mode_and_oversized_tokens(models):
    enc, tok = models
    sim = HeaderSimilarity(enc, tok, 1)
    enc.training = True
    with pytest.raises(ValueError, match="eval"):
        sim._encode(["site"])
    enc.training = False
    tok.padding_side = "left"
    with pytest.raises(ValueError, match="right"):
        sim._encode(["site"])
    tok.padding_side = "right"
    tok.width = 129
    with pytest.raises(ValueError, match="tokenized"):
        sim._encode(["site"])
