import json
from uuid import UUID

import pytest

from faraday_compute.inference_packed import PromptBatch
from faraday_compute.quantity_batch import ReviewedSelection, select_quantities
from faraday_compute.quantity_references import QuantityRow

MODEL = "managed-" + "d" * 32
DEMO = QuantityRow((("requested", 812011), ("shipped", 812012), ("pending", 812013)))
SELECTION = ReviewedSelection(("ordered", "delivered"), DEMO, (1, 2))
A = QuantityRow((("required", 913111), ("sent", 135140), ("held", 913113)))
B = QuantityRow((("sent", 854831), ("required", 851845), ("held", 125101)))
C = QuantityRow((("held", 193404), ("required", 231885), ("sent", 941114)))


class Response:
    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body

    def raise_for_status(self):
        pass


class Client:
    def __init__(self, mutate=None):
        self.calls = []
        self.mutate = mutate

    def post(self, path, *, json, headers=None):
        self.calls.append((path, json, headers))
        assert json["model"] == MODEL
        assert json["max_tokens"] == 32
        if path == "/v1/inference/batches":
            assert headers is None
            batch = PromptBatch.model_validate(json)
            replies = [
                self.reply(str(item.id), req.messages[-1].content)
                for item, req in zip(batch.items, batch.requests(), strict=True)
            ]
            result = {"items": replies, "model": MODEL, "id": replies[0]["id"]}
            if self.mutate:
                self.mutate(result)
            return Response(result)
        assert path == "/v1/chat/completions"
        return Response(self.reply(headers["Idempotency-Key"], json["messages"][-1]["content"]))

    @staticmethod
    def reply(identifier, prompt):
        assert UUID(identifier).version == 4
        text = {A.prompt(): "[1,2]", B.prompt(): "[2,1]", C.prompt(): "[2,3]"}[prompt]
        return {
            "id": identifier,
            "model": MODEL,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": text},
                }
            ],
        }


def test_one_billable_request_per_label_order_and_independent_values():
    client = Client()
    changed = QuantityRow((("required", 996731), ("sent", 333555), ("held", 548234)))
    rows = [A, B, changed, C, A]
    out = select_quantities(client, MODEL, SELECTION, rows, width=2)
    assert [r.values for r in out] == [
        (913111, 135140),
        (851845, 854831),
        (996731, 333555),
        (231885, 941114),
        (913111, 135140),
    ]
    assert len(client.calls) == 2
    assert [path for path, _, _ in client.calls] == [
        "/v1/inference/batches",
        "/v1/chat/completions",
    ]
    assert out[0].request_id == out[2].request_id == out[4].request_id
    assert len({r.request_id for r in out}) == 3
    messages = client.calls[0][1]["items"][0]["messages"]
    assert [r["role"] for r in messages] == ["system", "user", "assistant", "user"]
    assert messages[2]["content"] == "[1,2]"
    for row in [*rows, DEMO]:
        for _, value in row.fields:
            assert str(value) not in json.dumps([call[1] for call in client.calls])
    again = select_quantities(client, MODEL, SELECTION, [A, A])
    assert again[0].request_id == again[1].request_id != out[0].request_id
    assert len(client.calls) == 3


@pytest.mark.parametrize(
    "mutate",
    [
        lambda x: x.pop("items"),
        lambda x: x["items"].reverse(),
        lambda x: x["items"].pop(),
        lambda x: x.update(model="wrong"),
        lambda x: x["items"][1].update(model="wrong"),
        lambda x: x["items"][1]["choices"][0].update(finish_reason="length"),
        lambda x: x["items"][1]["choices"][0]["message"].update(content="[0,1]"),
        lambda x: x["items"][1]["choices"][0]["message"].update(role="tool"),
        lambda x: x["items"][1]["choices"][0]["message"].update(tool_calls=["bad"]),
        lambda x: x["items"][1]["choices"].append(None),
    ],
)
def test_bad_or_unfinished_replies_stop_before_next_batch(mutate):
    client = Client(mutate)
    with pytest.raises(ValueError):
        select_quantities(client, MODEL, SELECTION, [A, B, C], width=2)
    assert len(client.calls) == 1


@pytest.mark.parametrize("value", [False, -1, 10**9 + 1, None, "9", 0.1])
def test_reject_unsafe_amounts(value):
    with pytest.raises(ValueError):
        QuantityRow((("one", value),))


@pytest.mark.parametrize(
    "name", ["other\nrow", "Name:", "other ]", "X9", " a", "", "A b", "a-b", "A_b", "a    b"]
)
def test_reject_ambiguous_or_invalid_names(name):
    with pytest.raises(ValueError):
        QuantityRow((("a b", 90), (name, 2)))


@pytest.mark.parametrize(
    "value",
    [
        "",
        "[]",
        "[0,1]",
        "[-1,1]",
        "[1,4]",
        "[3,3]",
        "[true,3]",
        '["2",1]',
        "[1.0,2]",
        "[1,2,3]",
        "[1,2] trailing",
        "[{},3]",
        "[2,null]",
        "[2,[]]",
        "1" * 257,
        None,
    ],
)
def test_reject_malformed_references(value):
    with pytest.raises(ValueError):
        A.restore(value, count=2)


def test_input_errors_do_not_consume_requests():
    client = Client()
    for opts in [
        {"model": "hosted", "rows": [A], "width": 1},
        {"model": MODEL, "rows": [A], "width": True},
        {"model": MODEL, "rows": [A], "width": 33},
        {"model": MODEL, "rows": [A] * 1025, "width": 2},
        {"model": MODEL, "rows": [A, B, QuantityRow((("a", 1),))], "width": 2},
    ]:
        with pytest.raises(ValueError):
            select_quantities(client, selection=SELECTION, **opts)
    for positions in [(True, 2), (1,), (1, 1), (2, 4), (0, 3)]:
        with pytest.raises(ValueError):
            ReviewedSelection(("a", "b"), DEMO, positions)
    assert not client.calls


def test_canonical_order_preserves_bindings_for_each_permutation():
    client = Client()
    result = select_quantities(client, MODEL, SELECTION, [A, B, C], canonical_order=True, width=8)
    assert len(client.calls) == 1
    assert client.calls[0][0] == "/v1/chat/completions"
    assert client.calls[0][1]["messages"][-1]["content"] == C.prompt()
    assert len({r.request_id for r in result}) == 1
    assert [r.values for r in result] == [(913111, 135140), (851845, 854831), (231885, 941114)]


@pytest.mark.parametrize("canonical", [1, None, "yes"])
def test_canonical_order_requires_an_explicit_boolean(canonical):
    client = Client()
    with pytest.raises(ValueError):
        select_quantities(client, MODEL, SELECTION, [A], canonical_order=canonical)
    assert not client.calls
