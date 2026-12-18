"""One prompt-only worker for two verified models on the same independent cases."""

import asyncio
import os
from uuid import uuid4

import pytest
from test_local_evaluation import CASES, answer, completed, example
from test_local_lora import Process, authorized
from test_local_model_selection import EXTRA, choice, pair
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.local_lora import prediction as p
from faraday_compute.source_data import encode, sha


def comparison(state, **overrides):
    return {**example(), "compare_to": state["review"]["sha256"], **overrides}


def replies():
    # Same original codes but in different index orders. Earlier uses friendly names.
    return p.PairedOutput(
        earlier=[answer(0, 2), answer(0, 1), answer(0, None)],
        predictions=[answer(0, 1), answer(1, 1), answer(2, None)],
    )


def test_one_worker_with_separate_index_maps_and_no_expected_values(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def spawn(python, directory, lease, *, payload, pin, prediction_fd):
        batch = p.PairedInput.model_validate_json(os.read(payload, 100000))
        calls.append(batch)
        assert sha(encode(batch.model_dump(mode="json"))) == pin
        assert batch.evaluate and batch.prompts == [r["prompt"] for r in CASES]
        assert set(batch.model_dump()) == {
            "evaluate",
            "adapter_sha256",
            "prompts",
            "labels",
            "earlier",
        }
        assert set(batch.earlier.model_dump()) == {"run_id", "adapter_sha256", "labels"}
        assert batch.labels == ("desk-a", "desk-b", "desk-c")
        assert batch.earlier.labels == ("Accounting", "Returns", "Support")
        assert batch.earlier.run_id.hex == workers[0].folder.name
        assert directory == workers[1].folder
        with pytest.raises(p.Conflict), p.gpu_lease(directory.parents[2]):
            pass
        child = Process(directory)
        os.write(prediction_fd, replies().model_dump_json().encode())
        child.done.set()
        return child

    monkeypatch.setattr(p, "start_worker", spawn)
    with authorized(settings) as api:
        url, state = pair(api, workers)
        latest = state["result_id"]
        response = api.post(f"{url}/{latest}/evaluate", json=comparison(state))
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert len(calls) == 1
        result = response.json()
        old, new = result["earlier"], result["latest"]
        assert result["review_sha256"] == state["review"]["sha256"]
        assert old["run_id"] == state["review"]["active_id"]
        assert new["run_id"] == latest
        assert old["seconds"] == new["seconds"]
        assert old["cases_sha256"] == new["cases_sha256"] == p.Evaluation(**example()).case_digest
        assert old["scores"] == dict(base_correct=1, tuned_correct=1, fixed=1, regressions=1)
        assert new["scores"] == dict(base_correct=3, tuned_correct=1, fixed=0, regressions=2)
        assert [v["tuned"]["label"] for v in old["predictions"]] == ["desk-a", "desk-c", None]
        assert [v["tuned"]["label"] for v in new["predictions"]] == ["desk-b", "desk-b", None]
        assert all(r["prompt"] not in response.text for r in CASES)
        assert all(
            r["prompt"].encode() not in item.read_bytes()
            for r in CASES
            for item in workers[0].folder.parent.rglob("*")
            if item.is_file()
        )
        assert api.get(url).json() == state


def test_only_the_reviewed_pair_with_independent_cases_can_run(enabled, monkeypatch):
    settings, workers = enabled
    calls = []
    monkeypatch.setattr(p, "invoke", lambda *args: calls.append(args))
    with authorized(settings) as api:
        _, single, path = completed(api, workers)
        assert api.post(path, json=comparison(single)).status_code == 409
        url, state = pair(api, workers)
        path = f"{url}/{state['result_id']}/evaluate"
        old = f"{url}/{state['review']['active_id']}/evaluate"
        assert api.post(old, json=comparison(state)).status_code == 409
        for field in [
            {"approved": False},
            {"adapter_sha256": "5" * 64},
            {"compare_to": "9" * 64},
            {"cases": [*CASES, dict(prompt=EXTRA[0]["prompt"], expected="desk-a")]},
        ]:
            assert api.post(path, json=comparison(state, **field)).status_code == 409
        assert api.post(path, json=comparison(state, earlier_id=str(uuid4()))).status_code == 422
        for _ in range(2):
            now = api.get(url).json()
            target = now["review"]["alternative_id"]
            assert api.post(f"{url}/{target}/select", json=choice(now)).status_code == 200
            assert api.post(path, json=comparison(state)).status_code == 409
        assert not calls


def test_never_return_one_side_of_a_failed_or_changed_pair(enabled, monkeypatch):
    settings, workers = enabled
    with authorized(settings) as api:
        url, state = pair(api, workers)
        path = f"{url}/{state['result_id']}/evaluate"
        for side in ("predictions", "earlier"):
            for bad in [[answer(0, 0)], [answer(0, 3)] * len(CASES)]:
                value = replies().model_copy(update={side: bad})
                monkeypatch.setattr(p, "invoke", lambda *args, value=value: value)
                result = api.post(path, json=comparison(state))
                assert result.status_code == 503 and "predictions" not in result.text

        def changed(*args):
            (workers[0].folder / "adapter.safetensors").write_bytes(b"changed")
            return replies()

        monkeypatch.setattr(p, "invoke", changed)
        result = api.post(path, json=comparison(state))
        assert result.status_code == 503 and "predictions" not in result.text


def test_mcp_pair_reports_changes_from_earlier_to_latest_even_after_switch(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def invoke(*args):
        calls.append(args[-1])
        if len(calls) == 3:
            return p.PairedOutput(
                earlier=[answer(0, None)] * len(CASES),
                predictions=[answer(0, 1)] * len(CASES),
            )
        return replies()

    monkeypatch.setattr(p, "invoke", invoke)

    async def exercise():
        async with stdio(api, settings) as client:
            args = dict(
                **comparison(state),
                confirm_workspace="home",
                run_id=state["result_id"],
                dataset_id=state["recipe"]["dataset_id"],
            )
            for invalid in [
                {"approved": False},
                {"confirm_workspace": "elsewhere"},
                {"compare_to": "f" * 64},
                {"run_id": state["review"]["active_id"]},
            ]:
                await refused(client, "evaluate_local_lora", **{**args, **invalid})
            assert not calls
            for i in range(2):
                current = api.get(url).json()
                if i:
                    await refused(client, "evaluate_local_lora", **args)
                args["compare_to"] = current["review"]["sha256"]
                result = await tool(client, "evaluate_local_lora", **args)
                assert result["active_id"] == current["review"]["active_id"]
                assert "prediction_warnings" not in result
                assert result["case_numbers"] == {
                    "fixed": [2],
                    "regressions": [1],
                    "both_missed": [3],
                }
                assert result["latest"]["run_id"] == state["result_id"]
                assert result["earlier"]["run_id"] == state["review"]["active_id"]
                assert "predictions" not in result and "desk-" not in str(result)
                assert all(r["prompt"] not in str(result) for r in CASES)
                assert len(calls) == i + 1 and isinstance(calls[-1], p.PairedInput)
                if not i:
                    target = state["result_id"]
                    assert api.post(f"{url}/{target}/select", json=choice(state)).status_code == 200
            result = await tool(client, "evaluate_local_lora", **args)
            assert result["prediction_warnings"] == {
                "earlier": "no_valid_answers",
                "latest": "single_label",
            }
            assert "desk-" not in str(result) and len(calls) == 3

    with operator(settings) as api:
        url, state = pair(api, workers)
        asyncio.run(exercise())
