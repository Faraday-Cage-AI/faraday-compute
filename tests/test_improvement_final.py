"""One final test per source, including between Studio, MCP and workflow comparisons."""

import asyncio
import json
import subprocess
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient
from test_improvement import score
from test_improvement import workspace as workspace

from faraday_compute.api import create_app
from faraday_compute.improvement.api import Improvements
from faraday_compute.improvement.contracts import Confirmation, Run
from faraday_compute.improvement.final import (
    FinalTests,
)
from faraday_compute.improvement.final import (
    TestApproval as Approval,
)
from faraday_compute.improvement.final import (
    TestReport as Report,
)
from faraday_compute.improvement.inputs import resolve
from faraday_compute.improvement.worker import write
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call
from faraday_compute.store import Conflict
from faraday_compute.workflow_evaluations import WorkflowEvaluations


@pytest.fixture
def recommended(workspace):
    drafts, req, _, _ = workspace
    service = Improvements(drafts)
    plan = resolve(drafts, req).plan
    result = Run(
        plan=plan,
        phase="finished",
        state="recommended",
        recommended_trial=2,
        artifact_sha256="a" * 64,
        confirmation=Confirmation(
            challenger=2,
            baseline=score("010").score,
            candidate=score("111").score,
            regressions=0,
            decision="improved",
        ),
    )
    path = service.root / plan.run_id
    path.mkdir(mode=0o700, parents=True)
    write(path, result)
    return FinalTests(service), result


def test_unavailable_kept_or_changed_source(workspace, recommended):
    finals, run = recommended
    key = run.plan.run_id
    path = finals.service.root / key
    for changed in [
        run.model_copy(update=dict(state="kept")),
        run.model_copy(update=dict(artifact_sha256=None)),
        run.model_copy(update=dict(recommended_trial=1)),
    ]:
        write(path, changed)
        with pytest.raises(Conflict, match="recommended"):
            finals.preview(key, False)
    write(path, run)
    plan = finals.preview(key, True)
    _, _, profile, profiles = workspace
    profiles.write_text(json.dumps([{**profile, "max_length": 2048, "batch_size": 2}]))
    with pytest.raises(Conflict):
        finals.start(key, Approval(approved_test_id=plan["test_id"]), True, "test")
    assert finals.status(key) is None


def test_approval_timeout_and_consumption(settings, recommended, monkeypatch):
    finals, run = recommended
    key = run.plan.run_id
    path = "/v1/improvements/" + key + "/final-test"
    launched = []
    gate = Event()
    killed = Event()

    class Process:
        def __init__(self, *args, **kwargs):
            launched.append(args)

        def wait(self, timeout=None):
            if timeout:
                gate.wait(10)
                raise subprocess.TimeoutExpired("worker", timeout)

        def kill(self):
            killed.set()

    app = create_app(settings)
    with TestClient(app) as client:
        assert client.post(path + "/preview").status_code in (401, 403)
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.get(path).json() == {"test": None}
        review = client.post(path + "/preview").json()
        assert "private-canary" not in str(review)
        assert review["plan"]["cases"] == 54
        assert review["plan"]["trial"] == 2
        assert review["plan"]["artifact_sha256"] == run.artifact_sha256
        assert client.post(path, json={}).status_code == 422
        assert client.post(path, json={"approved_test_id": "f" * 64}).status_code == 409
        assert client.get(path).json() == {"test": None}
        body = {"approved_test_id": review["test_id"]}
        monkeypatch.setattr(subprocess, "Popen", Process)
        try:
            first = client.post(path, json=body)
            assert first.status_code == 202 and first.json()["state"] == "running"
            assert client.post(path, json=body).json() == first.json()
            assert client.get(path).json()["test"] == first.json()
            assert len(launched) == 1
        finally:
            gate.set()
        assert killed.wait(5)
        for _ in range(100):
            status = client.get(path).json()["test"]
            if status["state"] != "running":
                break
        assert status["state"] == "timed_out"
        assert client.post(path, json=body).json() == status and len(launched) == 1
        assert client.post(path + "/preview").status_code == 409
        assert client.post(path, json={"approved_test_id": "b" * 64}).status_code == 409
        with finals.store.connection() as db:
            assert WorkflowEvaluations.used(db, run.plan.source_id)
        assert finals.service.status(key) == run


def test_previous_workflow_comparison_blocks_final_test(settings, recommended):
    finals, run = recommended
    plan = finals.preview(run.plan.run_id, False)
    create_app(settings)
    with finals.store.connection() as db:
        db.execute(
            "INSERT INTO environment_benchmarks VALUES (?,?)",
            (
                "other",
                json.dumps(
                    dict(plan=dict(environment_id=run.plan.source_id, spec={"split": "test"}))
                ),
            ),
        )
    with pytest.raises(Conflict, match="already used"):
        finals.start(run.plan.run_id, Approval(approved_test_id=plan["test_id"]), False, "reviewer")
    assert finals.status(run.plan.run_id) is None


def test_status_recovers_interrupted_job_without_relaunch(recommended):
    finals, run = recommended
    key = run.plan.run_id
    plan = finals.preview(key, False)["plan"]
    prior = Report(plan=plan, state="running")
    with finals.store.connection() as db:
        db.execute(
            "INSERT INTO improvement_final_tests VALUES(?,?,?,?,?,?,?,?)",
            (
                finals.tenant,
                plan.source_id,
                plan.test_sha256,
                key,
                plan.digest(),
                "test",
                "then",
                prior.model_dump_json(),
            ),
        )
    assert finals.status(key).state == "failed"
    assert (
        finals.start(key, Approval(approved_test_id=plan.digest()), False, "test").state == "failed"
    )


def test_reject_inconsistent_scores(recommended):
    finals, run = recommended
    spec = finals.preview(run.plan.run_id, False)["plan"]
    body = dict(
        plan=spec,
        state="completed",
        baseline=score("1" + "0" * 53).score,
        candidate=score("0" + "1" * 53).score,
        regressions=1,
        decision="regression",
    )
    assert Report(**body).regressions == 1
    for change in (
        {"decision": "improved"},
        {"state": "failed"},
        {"regressions": 2},
        {"baseline": score("1").score},
        {"candidate": score("1" * 54).score},
    ):
        with pytest.raises(ValueError):
            Report(**{**body, **change})


def test_mcp_requires_review_and_checks_saved_result(settings, recommended, monkeypatch):
    finals, run = recommended
    key = run.plan.run_id
    transport = httpx.ASGITransport(app=create_app(settings))
    launched = []

    def fail(*args, **kwargs):
        launched.append(args)
        raise OSError("do not disclose private details")

    async def exercise():
        op = Operator("http://127.0.0.1", settings.token, "home", transport=transport)
        async with op.http:
            preview = await call(op, "preview_final_test", {"run_id": key})
            assert not preview.is_error
            info = preview.structured_content
            args = dict(
                review_id=info["review_id"], approved_test_id=info["test_id"], approved=True
            )
            assert (await call(op, "start_final_test", args)).is_error
            op.max_hold = 1
            for update in (dict(approved=False), dict(approved_test_id="b" * 64)):
                assert (await call(op, "start_final_test", {**args, **update})).is_error
            assert not launched and finals.status(key) is None
            result = await call(op, "start_final_test", args)
            assert not result.is_error and result.structured_content["state"] == "failed"
            assert (await call(op, "start_final_test", args)).is_error
            status = await call(op, "final_test_status", {"run_id": key})
            assert status.structured_content["test"]["state"] == "failed"
            assert "private" not in status.content[0].text and len(launched) == 1

    monkeypatch.setattr(subprocess, "Popen", fail)
    asyncio.run(exercise())


@pytest.mark.parametrize("variant", [False, True])
def test_later_improvement_keeps_earlier_scores_separate(workspace, recommended, variant):
    finals, run = recommended
    key = run.plan.run_id
    plan = finals.preview(key, False)["plan"]
    if variant:
        # The earlier training source had a different ID but the same test file.
        plan = plan.model_copy(update={"source_id": "d" * 64})
    prior = Report(
        plan=plan,
        state="completed",
        baseline=score("0" * 54).score,
        candidate=score("1" * 54).score,
        regressions=0,
        decision="improved",
    )
    with finals.store.connection() as db:
        db.execute(
            "INSERT INTO improvement_final_tests VALUES(?,?,?,?,?,?,?,?)",
            (
                finals.tenant,
                plan.source_id,
                plan.test_sha256,
                key,
                plan.digest(),
                "test",
                "then",
                prior.model_dump_json(),
            ),
        )
    drafts, req, _, _ = workspace
    p = resolve(drafts, req.model_copy(update={"trials": 2})).plan
    later = run.model_copy(update={"plan": p, "artifact_sha256": "c" * 64})
    directory = finals.service.root / p.run_id
    directory.mkdir()
    write(directory, later)
    assert finals.history(key) == {"test": prior}
    assert finals.history(p.run_id) == {"test": None, "test_used": True, "previous_test": prior}
    with pytest.raises(Conflict, match="already used"):
        finals.preview(p.run_id, False)
    assert finals.status(p.run_id) is None


def test_reserved_scores_require_the_same_approved_time_target(recommended):
    finals, run = recommended
    original = finals.preview(run.plan.run_id, False)
    spec = {**original["plan"].model_dump(), "min_latency_reduction_pct": 20}
    body = dict(
        plan=spec,
        state="completed",
        baseline=score("1" * 54, 100).score,
        candidate=score("1" * 54, 80).score,
        regressions=0,
        decision="improved",
    )
    assert Report(**body).plan.digest() != original["test_id"]
    for change in (
        {"plan": original["plan"]},
        {"candidate": score("1" * 54, 81).score},
        {"decision": "no_gain"},
    ):
        with pytest.raises(ValueError):
            Report(**{**body, **change})
