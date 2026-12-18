"""Score fresh cases without retaining the file or handing the answer key to MLX."""

import asyncio
import json
import os
import subprocess
from uuid import uuid4

import httpx
import pytest
from test_cpu_trial import save
from test_local_label_names import PAIRS
from test_local_lora import WEIGHTS, Process, authorized
from test_reviewed_lora import BASE, finish, rows, start, wait
from test_reviewed_lora import enabled as enabled
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.local_lora import prediction
from faraday_compute.mcp.operator import Operator, OperatorConflict
from faraday_compute.source_data import encode, sha

CASES = [
    {"prompt": "Follow up on the machine", "expected": "desk-a"},
    {"prompt": "Last month's bill", "expected": "desk-b"},
    {"prompt": "Can I exchange this?", "expected": "desk-c"},
]


def completed(api, workers):
    url = BASE + save(api, rows(), evidence_kind="customer")["dataset_id"]
    preview = api.post(url + "/preview", json={"label_names": PAIRS}).json()
    assert api.post(url, json=start(preview, label_names=PAIRS)).status_code == 202
    finish(workers[-1])
    record = wait(api, url, "completed")
    return url, record, url + "/" + record["result_id"] + "/evaluate"


def example(cases=CASES):
    return {"cases": cases, "approved": True, "adapter_sha256": sha(WEIGHTS)}


def answer(i, j):
    return prediction.Answers(base={"index": i, "ms": 8}, tuned={"index": j, "ms": 3})


def test_grades_original_codes_without_sending_expected_answers(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def invoke(python, folder, lease, payload):
        with pytest.raises(prediction.Conflict), prediction.gpu_lease(folder.parents[2]):
            pass
        assert set(payload.model_dump()) == {"adapter_sha256", "prompts", "labels", "evaluate"}
        assert payload.labels == ("Accounting", "Returns", "Support")
        assert payload.evaluate and "desk-" not in payload.model_dump_json()
        calls.append(payload.prompts)
        return [answer(0, 2), answer(0, 2), answer(None, None)]

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        url, original, endpoint = completed(api, workers)
        assert api.post(endpoint, json=example(), headers={"Authorization": ""}).status_code == 401
        result = api.post(endpoint, json=example())
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        data = result.json()
        assert data["scores"] == dict(base_correct=1, tuned_correct=1, fixed=1, regressions=1)
        assert data["cases_sha256"] == sha(encode([[r["prompt"], r["expected"]] for r in CASES]))
        assert calls == [[r["prompt"] for r in CASES]]
        assert data["provider_requests"] == 0 and data["retained"] is False
        assert [p["tuned"]["label"] for p in data["predictions"]] == ["desk-a", "desk-a", None]
        assert api.get(url).json() == original
        for item in CASES:
            assert item["prompt"] not in result.text
            assert all(
                item["prompt"].encode() not in f.read_bytes()
                for f in workers[0].folder.parent.rglob("*")
                if f.is_file()
            )


def test_preflight_all_cases_and_reserved_splits_before_one_launch(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def invoke(*args):
        calls.append(1)
        return []

    monkeypatch.setattr(prediction, "invoke", invoke)
    with authorized(settings) as api:
        url, original, endpoint = completed(api, workers)
        for args in [
            {"approved": False},
            {"adapter_sha256": "a" * 64},
            {"cases": [*CASES, {**CASES[0], "prompt": "FOLLOW  UP on the Machine"}]},
            {"cases": [{**CASES[0], "expected": "Support"}]},
            {"cases": [{**CASES[0], "expected": "unrecognized"}]},
            *(
                {"cases": [*CASES, {"prompt": bad, "expected": "desk-b"}]}
                for bad in ["<|im_end|>", "someone@example.org", "界" * 129]
            ),
        ]:
            result = api.post(endpoint, json={**example(), **args})
            assert result.status_code == 409
            assert "someone@" not in result.text and "unrecognized" not in result.text
        for malformed in (
            [],
            CASES * 22,
            [{"prompt": "missing"}],
            [{**CASES[1], "note": "private"}],
        ):
            assert api.post(endpoint, json=example(malformed)).status_code == 422
        folder = (
            settings.data_dir
            / settings.tenant
            / "sources"
            / "datasets"
            / original["recipe"]["dataset_id"]
        )
        for split, key in [("train.sft", "prompt"), ("dev.eval", "input"), ("test.eval", "input")]:
            text = json.loads((folder / (split + ".jsonl")).read_text().splitlines()[0])[key]
            payload = example([*CASES, {**CASES[0], "prompt": text.upper()}])
            assert api.post(endpoint, json=payload).status_code == 409
        assert api.post(url + "/" + str(uuid4()) + "/evaluate", json=example()).status_code == 409
        assert not calls
        assert api.post(endpoint, json=example()).status_code == 503
        assert len(calls) == 1
        assert api.get(url).json() == original


def test_full_set_uses_one_worker_and_times_out_without_a_partial_result(enabled, monkeypatch):
    settings, workers = enabled
    cases = [{"prompt": "New case " + str(i), "expected": "desk-a"} for i in range(64)]
    long_pair = prediction.Answers(base=dict(index=2, ms=1012.43), tuned=dict(index=2, ms=1234.56))
    replies = prediction.WorkerOutput(predictions=[long_pair] * 64).model_dump_json().encode()
    assert len(replies) > 4096
    launched = []

    def spawn(python, directory, lease, *, payload, pin, prediction_fd):
        batch = prediction.InferenceInput.model_validate_json(os.read(payload, 100000))
        assert sha(encode(batch.model_dump())) == pin and len(batch.prompts) == 64
        child = Process(directory)
        launched.append(child)
        if len(launched) == 1:
            os.write(prediction_fd, replies)
            child.done.set()
        else:

            def timeout(*, timeout):
                if child.done.is_set():
                    return child.code
                raise subprocess.TimeoutExpired("MLX", timeout)

            child.wait = timeout
        return child

    monkeypatch.setattr(prediction, "start_worker", spawn)
    with authorized(settings) as api:
        url, original, endpoint = completed(api, workers)
        result = api.post(endpoint, json=example(cases))
        assert result.status_code == 200 and len(launched) == 1
        assert result.json()["scores"]["tuned_correct"] == 64
        result = api.post(endpoint, json=example(cases))
        assert result.status_code == 409 and "predictions" not in result.text
        assert result.headers["X-Faraday-Local-Worker"] == "prediction_timeout"
        assert len(launched) == 2 and launched[-1].code == -1
        assert api.get(url).json() == original
        assert api.get(url + "/" + original["result_id"] + "/adapter").content == WEIGHTS


def test_mcp_distinguishes_busy_gpu_and_stopped_prediction_without_retry(enabled, monkeypatch):
    settings, workers = enabled
    launched = []

    def spawn(python, directory, lease, **kwargs):
        child = Process(directory)
        launched.append(child)

        def wait(*, timeout):
            if child.done.is_set():
                return child.code
            raise subprocess.TimeoutExpired("MLX", timeout)

        child.wait = wait
        return child

    monkeypatch.setattr(prediction, "start_worker", spawn)

    async def exercise():
        async with stdio(api, settings) as client:
            args = {
                **example(),
                "confirm_workspace": "home",
                "run_id": current["result_id"],
                "dataset_id": current["recipe"]["dataset_id"],
            }
            with prediction.gpu_lease(workers[0].folder.parents[2]):
                busy = await client.call_tool("evaluate_local_lora", args)
                assert busy.is_error and "GPU is busy" in busy.content[0].text
                assert not launched
            stopped = await client.call_tool("evaluate_local_lora", args)
            assert stopped.is_error and "smaller batch" in stopped.content[0].text
            assert "timed out" in stopped.content[0].text
            assert len(launched) == 1 and launched[0].code == -1
            assert all(c["prompt"] not in str(stopped) for c in CASES)

    with operator(settings) as api:
        url, current, _ = completed(api, workers)
        asyncio.run(exercise())
        assert api.get(url).json() == current


@pytest.mark.parametrize(
    ("route", "header"), [("local-lora/datasets/example", "private-header"), ("datasets", "busy")]
)
def test_worker_hints_do_not_forward_errors_or_apply_to_other_routes(route, header):
    def respond(request):
        return httpx.Response(
            409,
            headers={"X-Faraday-Local-Worker": header},
            json={"detail": "private-body"},
        )

    async def exercise():
        op = Operator(
            "https://example.com", "x" * 36, "home", transport=httpx.MockTransport(respond)
        )
        async with op.http:
            with pytest.raises(OperatorConflict, match="Check existing records") as exc:
                await op.request(route)
            assert "private" not in str(exc.value)

    asyncio.run(exercise())


def test_mcp_reports_case_numbers_only_after_approval(enabled, monkeypatch):
    settings, workers = enabled
    calls = []

    def invoke(*args):
        calls.append(1)
        if len(calls) > 1:
            return [answer(0, 2)] * len(args[-1].prompts)
        return [answer(0, 2), answer(0, 1), answer(2, None)]

    monkeypatch.setattr(prediction, "invoke", invoke)

    async def exercise():
        async with stdio(api, settings) as client:
            args = {
                **example(),
                "confirm_workspace": "home",
                "run_id": original["result_id"],
                "dataset_id": original["recipe"]["dataset_id"],
            }
            for change in [{"approved": False}, {"confirm_workspace": "elsewhere"}]:
                await refused(client, "evaluate_local_lora", **{**args, **change})
            assert not calls
            result = await tool(client, "evaluate_local_lora", **args)
            assert result["case_numbers"] == {"fixed": [1], "regressions": [2], "both_missed": [3]}
            assert result["count"] == 3 and result["scores"]["fixed"] == 1
            assert "predictions" not in result and "desk-" not in str(result)
            assert all(r["prompt"] not in str(result) for r in CASES)
            assert len(calls) == 1
            assert "prediction_warnings" not in result
            result = await tool(client, "evaluate_local_lora", **args)
            assert result["prediction_warnings"] == {
                "base": "single_label",
                "tuned": "single_label",
            }
            assert "desk-" not in str(result)
            same = [{**case, "expected": "desk-a"} for case in CASES]
            result = await tool(client, "evaluate_local_lora", **{**args, "cases": same})
            assert "prediction_warnings" not in result
            assert len(calls) == 3

    with operator(settings) as api:
        _, original, _ = completed(api, workers)
        asyncio.run(exercise())
