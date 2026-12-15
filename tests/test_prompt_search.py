"""Exercise the approved dataset -> development benchmark -> bounded search API."""

from uuid import uuid4

import pytest
from test_environment_runs import finished
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_reviewed_uploads import upload
from test_source_api import client_for

from faraday_compute import dataset_checks, prompt_search
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.portability import Completion
from faraday_compute.reviewed_uploads import ReviewedUpload, build_reviewed


@pytest.fixture
def setup(benchmark):
    service, _, calls, _ = benchmark
    with client_for(service.settings) as client:
        data = {**upload(), "evidence_kind": "synthetic"}
        for index, row in enumerate(data["rows"]):
            row["answer"] = f"unique answer {index}"
        _, built = build_reviewed(
            ReviewedUpload.model_validate(data), service.settings, service.artifacts
        )
        dataset = built["id"]
        url = f"/v1/data/datasets/{dataset}/benchmark-plan"
        body = {
            "approve_retained_copy": True,
            "benchmark": {
                "models": ["baseline"],
                "max_cases": 3,
                "max_requests": 9,
                "protocol": "direct_answer",
                "prompt_search": True,
            },
        }
        yield service, calls, client, url, body


def test_retention_and_grader_are_gated_before_any_environment_write(setup, monkeypatch):
    service, calls, client, url, body = setup
    initial = service.list()
    for value in [False, "true", 1]:
        assert client.post(url, json={**body, "approve_retained_copy": value}).status_code == 422
    for override in [{"split": "test"}, {"protocol": "json_actions"}]:
        assert (
            client.post(
                url,
                json={
                    **body,
                    "benchmark": {**body["benchmark"], **override, "prompt_search": False},
                },
            ).status_code
            == 422
        )
    mismatch = {**body, "expected_dev_sha256": "0" * 64}
    assert client.post(url, json=mismatch).status_code == 409
    monkeypatch.setattr(dataset_checks, "grade", lambda *_: 1)
    assert client.post(url, json=body).status_code == 409
    assert service.list() == initial and not calls
    client.headers.clear()
    assert client.post(url, json=body).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"split": "test"},
        {"models": ["baseline", "candidate"]},
        {"protocol": "json_actions"},
        {"repetitions": 2},
        {"warmup_cases": 1},
        {"evaluation_policy_id": uuid4()},
        {"prompt_search": 1},
    ],
)
def test_search_cannot_use_test_or_mix_protocols(change):
    with pytest.raises(ValueError):
        EnvironmentBenchmark.model_validate(
            {"models": ["baseline"], "protocol": "direct_answer", "prompt_search": True} | change
        )


def test_plan_reuses_verified_environment_and_requires_approval_of_all_calls(setup):
    service, calls, client, url, body = setup
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    result = result.json()
    identifier, plan = result["environment_id"], result["plan"]
    assert service.detail(identifier)["files"]["dev.tasks.jsonl"] == result["dev_sha256"]
    assert (
        plan["maximum_model_requests"] == 9
        and plan["budgets"]["workflow"]["reserved_usd"] == "0.90"
    )
    assert result["model_requests"] == 0 and not calls
    plain = {**body, "benchmark": {**body["benchmark"], "prompt_search": False}}
    baseline = client.post(url, json={**plain, "expected_dev_sha256": result["dev_sha256"]}).json()
    assert (
        baseline["environment_id"] == identifier and baseline["plan"]["maximum_model_requests"] == 3
    )
    assert "prompt_search" not in baseline["plan"]["spec"]
    assert plan["approval_digest"] != baseline["plan"]["approval_digest"]
    denied = client.post(
        f"/v1/environments/{identifier}/runs",
        json={
            **plan["spec"],
            "approved": True,
            "approved_plan": baseline["plan"]["approval_digest"],
        },
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert denied.status_code == 409 and not calls
    body["benchmark"]["max_requests"] = 8
    assert client.post(url, json=body).status_code == 409 and not calls


@pytest.mark.parametrize(
    "scores,expected,reason",
    [
        ([{0, 1, 2}], "original", "perfect"),
        ([{0}, {0, 1, 2}], "concise", "perfect"),
        ([{0}, {1, 2}, {0, 2}], "format", "limit"),
        ([{0}, {1, 2}, {0}], None, "limit"),
        ([set(), {1}, {0}], None, "limit"),
        ([{0}, None], None, None),
    ],
)
def test_worker_improves_without_regressions_and_keeps_all_costs(
    setup, monkeypatch, scores, expected, reason
):
    service, calls, client, url, body = setup
    result = client.post(url, json=body).json()
    plan, identifier = result["plan"], result["environment_id"]
    dev = service.artifacts.tasks(identifier, "dev")[:3]

    class Synthetic:
        def __init__(self, _):
            pass

        def __call__(self, target, messages):
            index, task = divmod(len(calls), 3)
            calls.append(messages)
            assert messages == [
                {
                    "role": "user",
                    "content": plan["batches"][index]["prompt_prefix"] + dev[task]["input"],
                }
            ]
            if scores[index] is None:
                raise ValueError("failed request")
            return Completion(
                text=dev[task]["expected"] if task in scores[index] else "wrong",
                prompt_tokens=10,
                completion_tokens=5,
                usage_reported=True,
            )

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", Synthetic)
    run_id = str(uuid4())
    submit = client.post(
        f"/v1/environments/{identifier}/runs",
        json={**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]},
        headers={"Idempotency-Key": run_id},
    )
    assert submit.status_code == 202, submit.text
    report = finished(service, run_id)
    search = report["prompt_search"]
    assert search["selected"] == expected and search["reason"] == reason
    assert len(calls) == len(report["request_attempts"]) == (len(scores) * 3 if reason else 4)
    assert report["summary"][0]["passed"] == len(scores[0])
    assert not any(t["input"] in str(report) or t["expected"] in str(report) for t in dev)
    if expected:
        assert search["complete"] and search["prefix"] == next(
            b["prompt_prefix"] for b in plan["batches"] if b["variant"] == expected
        )
        row = report["comparison_metrics"]["rows"][0]
        assert row["complete"] and row["passed"] == len(scores[0])
        assert row["model_cost"]["held_usd"] == "0.300000"
        assert report["request_costs"]["held_usd"] == f"{len(calls) / 10:.6f}"
        if len(scores) == 3:
            assert search["rounds"][1]["lost"] == 1 and not search["rounds"][1]["accepted"]
    elif reason:
        assert search["complete"] and search["prefix"] is None and search["constant_ceiling"] == 1
    else:
        assert report["status"] == "stopped" and not search["complete"] and search["prefix"] is None
    assert client.get(f"/v1/environments/reports/{run_id}").json()["prompt_search"] == search


def test_format_uses_only_training_shape_and_ceiling_matches_json_semantics():
    def labels(*values, metric="exact_match"):
        return [{"expected": value, "metric": metric} for value in values]

    assert prompt_search.response_shape(labels("yes", "no", "yes")) == "one lowercase word"
    assert prompt_search.response_shape(labels("YES", "NO", "YES")) == "one uppercase word"
    assert prompt_search.response_shape(labels("YES", "no", "yes")) is None
    assert prompt_search.response_shape(labels("yes", "no")) is None
    dev = labels("ship", "ship", "ship", "hold", "hold")
    assert prompt_search.constant_ceiling(dev) == 3
    json_tasks = labels(
        '{"a":true,"b":2}', '{"b":2, "a":true}', '{"a":1,"b":2}', metric="json_match"
    )
    assert prompt_search.constant_ceiling(json_tasks) == 2
    arrays = labels("[1,2]", "[2,1]", metric="json_match")
    json_prefix = prompt_search.schedule({"model": "one"}, "json_match", arrays, arrays)[2][
        "prompt_prefix"
    ]
    assert "JSON value" in json_prefix and "object" not in json_prefix
    batches = prompt_search.schedule(
        {"model": "one"}, "exact_match", labels("canary", "other", "canary"), dev
    )
    assert all(b["constant_ceiling"] == 3 for b in batches)
    assert "lowercase" in batches[1]["prompt_prefix"]
    assert all(label not in str(batches) for label in ["canary", "other", "ship", "hold"])
