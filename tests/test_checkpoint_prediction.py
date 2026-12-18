"""Admission and privacy checks for a private post-test prediction."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_improvement import score
from test_improvement import workspace as workspace
from test_improvement_final import recommended as recommended
from test_workspaces import access as access
from test_workspaces import login

from faraday_compute.api import create_app
from faraday_compute.improvement.final import TestReport as Report
from faraday_compute.improvement.predict import (
    CheckpointApproval,
    CheckpointInput,
    CheckpointPredictions,
    PredictionRequest,
    Predictions,
)
from faraday_compute.improvement.predict_worker import predict_one
from faraday_compute.store import Conflict

FRESH = {"evidence_kind": "synthetic", "examples": [{"prompt": "lot-canary low"}]}


def complete(finals, run, improved=True):
    plan = finals.preview(run.plan.run_id, True)["plan"]
    report = Report(
        plan=plan,
        state="completed",
        baseline=score("0" * plan.cases).score,
        candidate=score(("1" if improved else "0") * plan.cases).score,
        regressions=0,
        decision="improved" if improved else "no_gain",
    )
    with finals.store.connection() as db:
        db.execute(
            "INSERT INTO improvement_final_tests VALUES(?,?,?,?,?,?,?,?)",
            (
                finals.tenant,
                plan.source_id,
                plan.test_sha256,
                plan.run_id,
                plan.digest(),
                "test",
                "then",
                report.model_dump_json(),
            ),
        )
    return report


def test_prediction_requires_own_improved_final(recommended):
    finals, run = recommended
    service = CheckpointPredictions(finals.service)
    for had_test in (False, True):
        if had_test:
            complete(finals, run, False)
        with pytest.raises(Conflict, match="improved"):
            service.preview(run.plan.run_id, PredictionRequest(**FRESH), True, "test")
    assert not service.pending


def test_inference_readiness_is_not_a_viewer_permission(access):
    with TestClient(create_app(access[0])) as api:
        owner, viewer = login(access), login(access, "guest@example.com")
        spaces = "/v1/workspaces"
        key = api.post(spaces, json={"name": "QA"}, headers=owner).json()["id"]
        invite = spaces + "/" + key + "/invitations"
        ref = api.post(
            invite, json={"email": "guest@example.com", "role": "viewer"}, headers=owner
        ).json()["id"]
        assert api.post(invite + "/" + ref + "/accept", headers=viewer).status_code == 200
        path = f"/w/{key}/v1/improvements/" + "a" * 64 + "/predict"
        for suffix in ["/preview", ""]:
            response = api.post(path + suffix, json=FRESH, headers=viewer)
            assert (
                response.status_code == 403 and response.headers["X-Faraday-Permission"] == "role"
            )


def test_preview_checks_all_splits_and_hides_inputs(recommended, settings):
    finals, run = recommended
    complete(finals, run)
    path = f"/v1/improvements/{run.plan.run_id}/predict/preview"
    with TestClient(create_app(settings)) as client:
        assert client.post(path, json=FRESH).status_code in {401, 403}
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.post(path, json={**FRESH, "evidence_kind": "customer"}).status_code == 409
        bad = [
            {"prompt": "lot-canary@example.com"},
            {"prompt": "Bearer private-canary"},
            {"prompt": "<|lot-canary|>"},
            {"prompt": "lot-canary", "expected": "ship"},
            {
                "prompt": "lot-canary",
                "calls": [
                    {
                        "name": "stock",
                        "arguments": {"secret": "canary"},
                        "description": "Read",
                        "result": "low",
                    }
                ],
            },
        ]
        for record in bad:
            res = client.post(path, json={**FRESH, "examples": [record]})
            assert res.status_code == 422 and "canary" not in res.text
        # Include one row from each split and compare only the safe error.
        dataset = finals.service.drafts.artifacts._folder("datasets", run.plan.source_id)
        examples = []
        for file, field in (("train.sft", "prompt"), ("dev.eval", "input"), ("test.eval", "input")):
            item = json.loads((dataset / (file + ".jsonl")).read_text().splitlines()[0])
            examples.append([{"prompt": item[field].upper()}])
        examples.append([{"prompt": "lot-canary LOW"}, {"prompt": "  Lot-canary   low"}])
        for rows in examples:
            res = client.post(path, json={**FRESH, "examples": rows})
            assert res.status_code == 409 and res.json() == {
                "detail": "Use distinct new inputs outside the reviewed examples"
            }
        res = client.post(path, json=FRESH)
        assert res.status_code == 200 and "canary" not in res.text
        assert res.json()["plan"]["timeout_seconds"] == 60


def test_exact_approval_one_use_even_when_lost(recommended, monkeypatch, workspace):
    finals, run = recommended
    complete(finals, run)
    svc = CheckpointPredictions(finals.service)
    key = run.plan.run_id

    def approved():
        review = svc.preview(key, PredictionRequest(**FRESH), True, "owner")
        return CheckpointApproval(
            **FRESH,
            approved=True,
            review_id=review["plan"].review_id,
            approved_prediction_id=review["prediction_id"],
        )

    def run_prediction(body, actor="owner"):
        return svc.predict(key, body, True, actor)

    launches = []

    def timeout(command, **kw):
        launches.append(command)
        assert kw["timeout"] == 60 and b"lot-canary" in kw["input"]
        assert "canary" not in str(command) + str(kw["env"])
        assert kw["stderr"] == subprocess.DEVNULL
        raise subprocess.TimeoutExpired(command, 60)

    monkeypatch.setattr(subprocess, "run", timeout)
    approval = approved()
    assert "canary" not in str(svc.pending)
    with pytest.raises(Conflict):
        run_prediction(approval, actor="other")
    for change in (
        {"approved": False},
        {"approved_prediction_id": "d" * 64},
        {"examples": [CheckpointInput(prompt="lot-canary full")]},
    ):
        with pytest.raises(Conflict):
            run_prediction(approval.model_copy(update=change))
    with finals.service.lock(), pytest.raises(Conflict):
        run_prediction(approval)
    assert launches == []
    with pytest.raises(Conflict, match="timed out"):
        run_prediction(approval)
    with pytest.raises(Conflict, match="again"):
        run_prediction(approval)
    expired = approved()
    digest, actor, _ = svc.pending[expired.review_id]
    svc.pending[expired.review_id] = (digest, actor, 0)
    with pytest.raises(Conflict, match="again"):
        run_prediction(expired)
    changed = approved()
    _, _, profile, profiles = workspace
    profiles.write_text(json.dumps([{**profile, "batch_size": 3}]))
    with pytest.raises(Conflict):
        run_prediction(changed)
    assert len(launches) == 1


def test_model_cannot_invent_a_lookup_or_skip_a_recorded_step():
    plan = SimpleNamespace(checkpoint=SimpleNamespace(metric="replay"))
    item = CheckpointInput(
        prompt="new lot", calls=[dict(name="stock", description="Read", arguments={}, result="low")]
    )
    tokenizer = SimpleNamespace(apply_chat_template=lambda messages, **kw: [1])
    for output, expected in [
        ('{"tool":"write","arguments":{}}', "unrecorded_action"),
        ('{"tool":"stock","arguments":{"id":"wrong"}}', "unrecorded_action"),
        ('{"final":"ship"}', "incomplete"),
        ("not JSON", "invalid_output"),
        (None, "incomplete"),
    ]:

        def generate(ids, usage, answer=output):
            usage.update(input_tokens=1, output_tokens=2)
            return answer

        answer = predict_one(plan, item, tokenizer, generate)
        assert answer.status == expected and answer.output is None and answer.replayed_calls == 0


def test_worker_cannot_substitute_a_receipt_or_publish_partial_sensitive_output(recommended):
    finals, run = recommended
    complete(finals, run)
    svc = CheckpointPredictions(finals.service)
    info = svc.preview(run.plan.run_id, PredictionRequest(**FRESH), True, "test")
    answer = dict(
        status="answered", output="hold", input_tokens=2, output_tokens=1, ms=4, replayed_calls=0
    )
    data = dict(
        prediction_id=info["prediction_id"],
        predictions=[answer],
        seconds=1,
        retained=False,
        provider_requests=0,
    )
    assert Predictions(**data).check(info["plan"])
    for change in (
        {"prediction_id": "1" * 64},
        {"retained": True},
        {"provider_requests": 1},
        {"predictions": [answer, answer]},
        {"predictions": [{**answer, "output": "Bearer private-canary"}]},
        {"predictions": [{**answer, "status": "incomplete"}]},
        {"predictions": [{**answer, "replayed_calls": 1}]},
        {"predictions": [{**answer, "output_tokens": 100000}]},
    ):
        with pytest.raises(ValueError):
            Predictions(**{**data, **change}).check(info["plan"])
