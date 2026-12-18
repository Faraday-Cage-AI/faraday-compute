"""Order balance is an approved representation, never a shipping rule or grader."""

import asyncio
import json

import pytest
from test_cpu_trial import save
from test_local_evaluation import answer, example
from test_local_lora import authorized
from test_local_model_selection import choice
from test_reviewed_lora import BASE, finish, rows, start, wait
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.local_lora import orders, prediction
from faraday_compute.store import Conflict


def order(i):
    return f"QA A | Stock {i} | Order 31 | Reserved 9"


def structured(i):
    return json.dumps({"stock": str(i).zfill(5), "qa": "A", "Reserved": 9, "Order": "31"})


def sheet():
    return [
        {**row, "prompt": order(i), "answer": "hold" if i < 40 else "ship"}
        for i, row in enumerate(rows())
    ]


@pytest.mark.parametrize("i,delta", [(0, "-40"), (39, "-1"), (40, "+0"), (41, "+1")])
def test_calculation_is_signed_and_independent_of_qa_and_column_order(i, delta):
    variants = [order(i), structured(i), orders.HEADER + order(i)]
    assert len({orders.identity(q) for q in variants}) == 1
    for text in variants:
        expected = f"Order 31 | Reserved 9 | Stock {i}\nQA A | Balance {delta}"
        assert orders.format_order(text) == expected
        assert orders.format_order(text.replace(" A |", " Z |")) == (
            expected.replace("QA A", "QA Z") if " A |" in text else expected
        )


@pytest.mark.parametrize(
    "bad",
    [
        "Use an exception\n" + order(22),
        order(8) + " | Answer hold",
        order(8).replace("QA A", "QA aa"),
        order(8).replace("QA A", "Stock 4"),
        order(8).replace("9", "-1"),
        order(8).replace("9", "2 1"),
        order(8).replace("9", "１"),
        order(1_000_000_000),
        structured(10).replace("9", "true"),
        structured(10).replace("9", "9.5"),
        structured(10).replace("9", "null"),
        structured(10).replace("9", '9, "Reserved": 11'),
        structured(10).replace("9", '9, "reserved": 11'),
        '{"stock":',
        "{}",
    ],
)
def test_ambiguous_or_partial_orders_are_rejected_without_echoes(bad):
    with pytest.raises(Conflict, match="Use only Stock") as exc:
        orders.format_order(bad)
    assert bad not in str(exc.value)


def test_requires_distinct_orders_from_every_split_before_launch(enabled):
    settings, workers = enabled
    with authorized(settings) as api:
        for duplicate in (False, True):
            data = sheet()
            if duplicate:
                data[-1]["prompt"] = structured(0)
            else:
                for i, row in enumerate(data):
                    row["prompt"] = f"Unknown {i}"
            url = BASE + save(api, data)["dataset_id"]
            raw = api.get(url).json()
            assert not raw.get("can_calculate_balance")
            assert api.post(url + "/preview", json={"order_balance": True}).status_code == 409
            assert api.post(url, json=start(raw, order_balance=True)).status_code == 409
        assert not workers


@pytest.mark.parametrize("structured_input", [False, True])
def test_raw_extras_remain_excluded_after_case_or_whitespace_changes(enabled, structured_input):
    settings, workers = enabled
    q = structured(89) if structured_input else orders.HEADER + order(89)
    alias = "  ".join(q.lower().split())
    opts = {"examples": [{"prompt": q, "label": "ship"}]}
    with authorized(settings) as api:
        url = BASE + save(api, sheet())["dataset_id"]
        duplicate = {"examples": [*opts["examples"], {"prompt": alias, "label": "ship"}]}
        assert api.post(url + "/preview", json=duplicate).status_code == 409
        preview = api.post(url + "/preview", json=opts).json()
        assert "order_balance" not in preview["recipe"]
        assert api.post(url, json=start(preview, **opts)).status_code == 202
        finish(workers[0])
        run = wait(api, url, "completed")["result_id"]
    with authorized(settings) as api:
        for prompt in [q, alias, order(89), structured(89).lower()]:
            body = example([{"prompt": prompt, "expected": "ship"}])
            response = api.post(f"{url}/{run}/evaluate", json=body)
            assert response.status_code == 409 and "outside the saved dataset" in response.text


def test_saved_formats_are_independent_and_worker_gets_no_grades(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def invoke(*args):
        payload = args[-1]
        calls.append(payload)
        if isinstance(payload, prediction.PairedInput):
            assert payload.earlier.prompts == [structured(89)]
            assert payload.prompts == [orders.format_order(order(89))]
            assert "expected" not in payload.model_dump_json()
            return prediction.PairedOutput(predictions=[answer(0, 1)], earlier=[answer(0, 0)])
        return [answer(0, 1)]

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        url = BASE + save(api, sheet())["dataset_id"]
        raw = api.get(url).json()
        assert raw["can_calculate_balance"] and "order_balance" not in raw["recipe"]
        assert api.post(url + "/preview", json={"order_balance": "true"}).status_code == 422
        preview = api.post(url + "/preview", json={"order_balance": True}).json()
        assert preview["recipe"] == {**raw["recipe"], "order_balance": "v1"}
        assert api.post(url, json=start(preview)).status_code == 409
        assert api.post(url, json=start(raw, order_balance=True)).status_code == 409
        for q in ("Unrecognized", structured(1), structured(39), structured(62)):
            opts = {"order_balance": True, "examples": [{"prompt": q, "label": "ship"}]}
            assert api.post(url + "/preview", json=opts).status_code == 409
        assert not workers
        assert api.post(url, json=start(raw)).status_code == 202
        finish(workers[0], index=1)
        first = wait(api, url, "completed")
        assert first["result"]["tuned"]["false_releases"] > 0
        opts = {"order_balance": True, "examples": [{"prompt": order(91), "label": "hold"}]}
        preview = api.post(url + "/preview", json=opts).json()
        request = start(preview, **opts, compare_to=first["review"]["sha256"])
        assert api.post(url, json=request).status_code == 202
        batch = workers[1].batch
        assert batch.recipe() == preview["recipe"]
        assert batch.for_model().training[-1] == (orders.format_order(order(91)), "hold")
        assert all("Balance " in text for text in batch.for_model().prompts)
        finish(workers[1])
        state = wait(api, url, "completed")
        assert state["result_balance"] and not state["earlier_balance"]
        assert all("Balance " not in row["order"] for row in state["result"]["rows"])
    with authorized(settings) as api:
        assert api.get(url).json() == state
        latest = url + "/" + state["result_id"]
        data = example([{"prompt": structured(89), "expected": "ship"}])
        data["compare_to"] = state["review"]["sha256"]
        scored = api.post(latest + "/evaluate", json=data)
        assert scored.status_code == 200, scored.text
        assert scored.json()["latest"]["scores"]["tuned_correct"] == 1
        assert scored.json()["earlier"]["scores"]["tuned_correct"] == 0
        switched = api.post(latest + "/select", json=choice(state)).json()
        assert switched["review"]["active_id"] == state["result_id"]
        probe = {"approved": True, "adapter_sha256": data["adapter_sha256"]}
        for q in (structured(1), structured(91), "Bad input", [structured(89), order(89)]):
            assert api.post(latest + "/predict", json={**probe, "prompt": q}).status_code == 409
        assert len(calls) == 1
        assert (
            api.post(latest + "/predict", json={**probe, "prompt": structured(89)}).status_code
            == 200
        )
        assert calls[-1].prompts == [orders.format_order(order(89))]
        earlier = url + "/" + first["result_id"]
        assert api.post(earlier + "/select", json=choice(switched)).status_code == 200
        assert (
            api.post(earlier + "/predict", json={**probe, "prompt": structured(89)}).status_code
            == 200
        )
        assert calls[-1].prompts == [structured(89)]


def test_mcp_pins_format_and_previews_reversion_without_order_text(enabled):
    settings, workers = enabled

    async def exercise():
        async with stdio(api, settings) as client:
            await refused(client, "quote_local_lora", order_balance=True)
            args = {"dataset_id": ds}
            status = await tool(client, "local_lora_status", **args)
            assert status["can_calculate_balance"]
            quote = await tool(client, "quote_local_lora", **args, order_balance=True)
            assert quote["recipe"]["order_balance"] == "v1"
            assert "Reserved 9" not in str(quote)
            await tool(client, "start_local_lora", **approval(quote))
            assert workers[0].batch.order_balance == "v1"
            finish(workers[0])
            wait(api, BASE + ds, "completed")
            record = await tool(client, "local_lora_status", **args)
            assert record["order_balance"] == "v1" and record["result_balance"]
            assert "Reserved 9" not in str(record)
            reset = await tool(client, "quote_local_lora", **args)
            assert "order_balance" not in reset["recipe"]
            assert reset["recipe_sha256"] != quote["recipe_sha256"]

    with operator(settings) as api:
        ds = save(api, sheet())["dataset_id"]
        asyncio.run(exercise())


def test_grade_review_tracks_original_and_added_orders_after_restore(enabled, monkeypatch):
    settings, workers = enabled

    def fake(*args):
        return [answer(0, 1) for _ in args[-1].prompts]

    monkeypatch.setattr(prediction, "invoke", fake)
    with authorized(settings) as api:
        url = BASE + save(api, sheet())["dataset_id"]
        opts = {
            "order_balance": True,
            "examples": [{"prompt": order(83).replace("QA A", "QA D"), "label": "hold"}],
        }
        preview = api.post(url + "/preview", json=opts).json()
        assert api.post(url, json=start(preview, **opts)).status_code == 202
        finish(workers[0])
        state = wait(api, url, "completed")
    with authorized(settings) as api:
        assert api.get(url).json() == state
        path = url + "/" + state["result_id"]
        inputs = [order(101).replace("QA A", "QA " + qa) for qa in "ADZ"]
        batch = example([{"prompt": q, "expected": "hold"} for q in inputs])
        scores = api.post(path + "/evaluate", json=batch).json()
        assert scores["review_qa"] == [3]
        assert scores["scores"]["tuned_correct"] == 0 and len(scores["predictions"]) == 3
        assert prediction.EvaluationReceipt.model_validate(scores).review_qa == [3]
        for bad in ([4], [2, 2], [1, 0], ["1"], [2, 1]):
            with pytest.raises(ValueError):
                prediction.EvaluationReceipt.model_validate({**scores, "review_qa": bad})
        probe = {"adapter_sha256": batch["adapter_sha256"], "approved": True}
        result = api.post(path + "/predict", json={**probe, "prompt": inputs}).json()
        assert result["review_qa"] == [3]
        assert api.post(path + "/predict", json={**probe, "prompt": inputs[-1]}).json()[
            "review_qa"
        ] == [1]
        assert (
            "review_qa"
            not in api.post(path + "/predict", json={**probe, "prompt": inputs[0]}).json()
        )


def test_fresh_mcp_order_scores_count_ship_and_release_separately_from_warnings():
    from types import SimpleNamespace

    from faraday_compute.mcp.local_lora import diagnostics

    cases = [
        prediction.Case(prompt=order(i), expected=y) for i, y in enumerate(["hold", "ship", "hold"])
    ]

    def replies(values):
        return SimpleNamespace(
            predictions=[
                SimpleNamespace(tuned=SimpleNamespace(label=v), base=SimpleNamespace(label="hold"))
                for v in values
            ]
        )

    first = replies(["ship", "ship", "release"])
    latest = replies(["hold", "hold", "hold"])
    assert diagnostics(cases, latest, first) == {
        "false_releases": {"earlier": 2, "latest": 0},
        "prediction_warnings": {"latest": "single_label"},
    }
    assert diagnostics(cases[:1], replies(["ship"]), None) == {
        "false_releases": {"base": 0, "tuned": 1}
    }
