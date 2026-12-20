"""Safety and search invariants with explicit, deterministic candidate outcomes."""

import json
import subprocess
import sys
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.improvement.api import Improvements, environment, read, supervise
from faraday_compute.improvement.contracts import Plan, Request, Run, Start
from faraday_compute.improvement.demo import sources
from faraday_compute.improvement.inputs import plan_digest, resolve, split_groups
from faraday_compute.improvement.report import report
from faraday_compute.improvement.search import Measurement, compare, optimize
from faraday_compute.improvement.worker import write
from faraday_compute.store import Conflict
from faraday_compute.training_draft_models import TrainingDraftCreate, TrainingDraftUpdate
from faraday_compute.training_drafts import TrainingDrafts
from faraday_compute.workflow_training import NoRewardSignalError


def plan(**changes):
    return Plan.model_validate(
        dict(
            {
                "run_id": "1" * 64,
                "draft_id": uuid4(),
                "draft_digest": "2" * 64,
                "method": "sft",
                "source_id": "3" * 64,
                "base_model_sha256": "4" * 64,
                "profile_sha256": "5" * 64,
                "reward_model_sha256": None,
                "evidence_kind": "synthetic",
                "train_count": 7,
                "search_count": 4,
                "confirmation_count": 3,
                "steps_per_trial": 6,
                "metric": "exact_match",
                "timeout_seconds": 60,
                "start": {},
                "max_rank": 16,
                "num_generations": None,
            },
            **changes,
        )
    )


def approved_plan(request, **changes):
    fixture = plan(draft_id=request.draft_id, draft_digest=request.draft_digest, **changes)
    return fixture.model_copy(update={"run_id": plan_digest(fixture)})


def score(bits, ms=5):
    return Measurement.collect([char == "1" for char in bits], [ms] * len(bits))


class Candidates:
    last_seconds = 1

    def __init__(self, search, confirmation=None):
        self.search = search
        self.confirmation = confirmation or {}
        self.fit_settings, self.discarded, self.checked = [], [], []

    def fit(self, number, knobs):
        self.fit_settings.append(knobs)
        if self.search[number] is None:
            raise NoRewardSignalError()
        return {"training_seconds": 0.1}

    def measure(self, number, *, confirmation):
        if confirmation:
            self.checked.append(number)
        return score((self.confirmation if confirmation else self.search)[number])

    def verify(self, number):
        assert number not in self.discarded
        return "f" * 64

    def discard(self, number):
        self.discarded.append(number)


def test_recenter_on_winner_never_search_confirmation():
    c = Candidates(["1000", "1100", "1110", "0111"], {0: "100", 2: "110"})
    run = optimize(Run(plan=plan()), c, lambda _: None)
    assert [x.learning_rate for x in c.fit_settings] == [0.0002, 0.0004, 0.0008]
    assert c.checked == [0, 2] and c.discarded == [1, 3]
    assert run.recommended_trial == 2 and run.state == "recommended" and run.artifact_sha256
    assert run.history[-1].parent == 2 and run.history[-1].regressions == 1
    assert [t.decision for t in run.history] == ["baseline", "improved", "improved", "regression"]


def test_holdout_can_veto_even_a_perfect_candidate_with_higher_total_accuracy():
    c = Candidates(["1000", "1111"], {0: "100", 1: "011"})
    run = optimize(Run(plan=plan()), c, lambda _: None)
    assert run.state == "kept" and run.stop == "perfect"
    assert not run.artifact_sha256 and not run.recommended_trial
    assert run.confirmation.decision == "regression" and run.confirmation.regressions == 1
    assert len(c.fit_settings) == 1


def test_plateau_no_signal_and_latency_gates():
    missing = Candidates(["0000", None, None])
    run = optimize(
        Run(plan=plan(method="grpo_env", num_generations=4, patience=2)), missing, lambda _: None
    )
    assert run.stop == "no_reward_signal" and run.state == "kept" and not missing.checked
    assert missing.discarded == [1, 2]
    assert compare(score("10"), score("11", 21), 20) == ("too_slow", 0)
    assert compare(score("10"), score("10"), 20) == ("no_gain", 0)
    with pytest.raises(ValueError):
        compare(score("10"), score("111"), 20)
    with pytest.raises(ValueError):
        Measurement.collect([True], [])


def test_reward_baseline_is_a_real_fit_and_counts_against_limit():
    c = Candidates([None, "1000", "1000", "1100"], {1: "110", 3: "110"})
    result = optimize(Run(plan=plan(method="reward")), c, lambda _: None)
    assert c.checked == [1, 3] and result.confirmation.decision == "no_gain"
    assert len(c.fit_settings) == 3 and len(result.history) == 3 and result.state == "kept"


def test_development_partition_respects_whole_groups_and_rejects_overlap():
    rows = [dict(id=str(i)) for i in range(4)]
    lineage = [dict(row, group=str(i // 2), split="dev") for i, row in enumerate(rows)]
    a, b = split_groups(rows, lineage)
    assert len(a) == len(b) == 2 and (a == rows[:2] or b == rows[:2])
    assert split_groups(rows, list(reversed(lineage))) == (a, b)
    with pytest.raises(Conflict, match="two independent"):
        split_groups(rows[:2], lineage[:2])
    with pytest.raises(Conflict, match="crosses"):
        split_groups(rows, [*lineage, dict(group="1", split="train", id="new")])
    with pytest.raises(Conflict, match="lineage"):
        split_groups(rows[1:], lineage)


@pytest.fixture
def workspace(settings, monkeypatch):
    drafts = TrainingDrafts(settings)
    data, _ = sources(settings.data_dir, EnvironmentStore(drafts.artifacts.directory))
    draft = drafts.create(
        TrainingDraftCreate(
            spec=dict(
                name="stock",
                method="sft",
                model_choice="tiny",
                max_steps=3,
                source=dict(id=data["id"], kind="datasets"),
            )
        )
    )
    profile = dict(
        tenant=settings.tenant,
        project="workflow-example",
        method="sft",
        model_choice="tiny",
        base_model_path="/private-canary",
        base_model_sha256="2" * 64,
        trial_limit=3,
        step_limit=4,
    )
    path = settings.data_dir / "profiles.json"
    path.write_text(json.dumps([profile]))
    monkeypatch.setenv("FARADAY_IMPROVEMENT_PROFILES", str(path))
    return drafts, Request(draft_id=draft["id"], draft_digest=draft["digest"]), profile, path


def test_api_limits_scope_and_approval(settings, workspace, monkeypatch):
    drafts, req, p, path = workspace
    root = "/v1/improvements"
    args = req.model_dump(mode="json")
    with TestClient(create_app(settings)) as client:
        assert client.get(root).status_code in (401, 403)
        client.headers["Authorization"] = "Bearer " + settings.token
        catalog = client.get(root, params={"draft_id": str(req.draft_id)}).json()
        assert len(catalog["items"]) == 1
        preview = client.post(root + "/preview", json=args)
        assert preview.status_code == 200 and "private-canary" not in preview.text
        assert "batch-" not in preview.text and preview.json()["confirmation_count"] > 0
        approve = dict(request=args, approved_run_id=preview.json()["run_id"])
        assert client.post(root + "/preview", json={**args, "path": "/tmp"}).status_code == 422
        assert client.post(root + "/preview", json={**args, "trials": 4}).status_code == 409
        assert (
            client.post(root, json={**approve, "request": {**args, "trials": 2}}).status_code == 409
        )
        for key, value in (
            ("step_limit", 2),
            ("tenant", "other"),
            ("project", "other"),
            ("base_model_sha256", "3" * 64),
        ):
            path.write_text(json.dumps([{**p, key: value}]))
            assert client.post(root, json=approve).status_code == 409
        path.write_text(json.dumps([p]))
        old = drafts.get(req.draft_id)
        drafts.update(
            req.draft_id,
            TrainingDraftUpdate(
                expected_digest=old["digest"], spec={**old["spec"], "max_steps": 2}
            ),
        )
        assert client.post(root, json=approve).status_code == 409
        assert not Improvements(drafts).root.exists()
        monkeypatch.delenv("FARADAY_IMPROVEMENT_PROFILES")
        assert not client.get(root).json()["items"]


def test_timeout_and_interruption_prune_checkpoints(workspace, monkeypatch):
    drafts, req, _, _ = workspace
    service = Improvements(drafts)
    plan = resolve(drafts, req).plan
    directory = service.root / plan.run_id
    directory.mkdir(parents=True)
    (directory / "trial-1").mkdir()
    write(directory, Run(plan=plan))
    lock = service.lock()
    with pytest.raises(Conflict):
        service.lock()
    assert service.status(plan.run_id).state == "running"
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
    supervise(process, directory, lock, 0.05)
    assert read(directory).state == "timed_out" and not (directory / "trial-1").exists()
    write(directory, Run(plan=plan))
    assert service.status(plan.run_id).stop == "worker_error"
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "never-forward")
    monkeypatch.setenv("FARADAY_API_TOKEN", "never-forward")
    assert "never-forward" not in environment(service.settings).values()


def test_same_approval_cannot_launch_twice(workspace, monkeypatch):
    drafts, req, _, _ = workspace
    service = Improvements(drafts)
    plan = resolve(drafts, req).plan
    approval = Start(request=req, approved_run_id=plan.run_id)
    launched = []
    go = Event()

    class Process:
        def wait(self, timeout):
            go.wait(5)
            return 1

    def start(*args, **kwargs):
        launched.append(args)
        return Process()

    monkeypatch.setattr(subprocess, "Popen", start)
    try:
        assert service.start(approval, False, "actor").state == "running"
        assert service.start(approval, False, "actor").state == "running"
        with pytest.raises(Conflict, match="already active"):
            other = req.model_copy(update={"trials": 2})
            service.start(
                Start(request=other, approved_run_id=resolve(drafts, other).plan.run_id),
                False,
                "actor",
            )
        assert len(launched) == 1
    finally:
        go.set()


def test_target_can_block_search_or_confirmation_without_rounding():
    c = Candidates(["1000", "1100", "1100"])
    result = optimize(Run(plan=plan(trials=2, min_accuracy_pct=75)), c, lambda _: None)
    assert result.state == "kept" and result.stop == "below_target" and not c.checked
    c = Candidates(["1000", "1100", "1111"], {0: "100", 2: "110"})
    result = optimize(Run(plan=plan(min_accuracy_pct=67)), c, lambda _: None)
    assert result.state == "kept" and result.confirmation.decision == "below_target"
    assert c.checked == [0, 2] and not result.artifact_sha256
    assert report(result)["accuracy_gap"] == {
        "stage": "confirmation",
        "trial": 2,
        "correct": 2,
        "total": 3,
        "required": 3,
        "short_by": 1,
        "unused_confirmation_cases": 0,
    }
    result.confirmation.decision = "regression"
    assert "accuracy_gap" not in report(result)


def test_shortfall_uses_last_accepted_score_not_higher_regressing_score():
    c = Candidates(["0000", "1000", "1100", "0111"])
    run = optimize(Run(plan=plan(min_accuracy_pct=75)), c, lambda _: None)
    assert run.history[-1].decision == "regression"
    assert report(run)["accuracy_gap"] == {
        "stage": "search",
        "trial": 2,
        "correct": 2,
        "total": 4,
        "required": 3,
        "short_by": 1,
        "unused_confirmation_cases": 3,
    }
    run.history[2].score.total = 3
    assert "accuracy_gap" not in report(run)
    run.history[2].score.total = 4
    run.state = "failed"
    assert "accuracy_gap" not in report(run)


def test_explained_replay_returns_prior_result_without_starting_training(
    settings, workspace, monkeypatch
):
    drafts, req, _, _ = workspace
    req = req.model_copy(update={"min_accuracy_pct": 100, "trials": 2})
    checked = resolve(drafts, req).plan
    assert checked.search_count >= 2
    hit = "1" * (checked.search_count - 1) + "0"
    run = optimize(
        Run(plan=checked), Candidates(["0" * checked.search_count, hit, hit]), lambda _: None
    )
    path = Improvements(drafts).root / checked.run_id
    path.mkdir(parents=True)
    write(path, run)
    monkeypatch.setattr(subprocess, "Popen", lambda *args, **kw: pytest.fail("unexpected start"))
    body = Start(request=req, approved_run_id=checked.run_id).model_dump(mode="json")
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = "Bearer " + settings.token
        plain = client.post("/v1/improvements", json=body)
        assert plain.status_code == 202 and plain.json() == run.model_dump(mode="json")
        explained = client.post("/v1/improvements?explain=true", json=body)
        assert explained.status_code == 202 and explained.json()["accuracy_gap"]["short_by"] == 1
        denied = client.post(
            "/v1/improvements?explain=true", json={**body, "approved_run_id": "a" * 64}
        )
        assert denied.status_code == 409


def test_accuracy_gap_for_existing_runs_through_api_and_mcp(settings, workspace):
    import asyncio

    import httpx

    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    drafts, req, _, _ = workspace
    hit = "1" * 20 + "0" * 12
    c = Candidates(["0" * 32, hit, hit, hit])
    run = optimize(
        Run(plan=approved_plan(req, min_accuracy_pct=80, search_count=32, confirmation_count=16)),
        c,
        lambda _: None,
    )
    path = Improvements(drafts).root / run.plan.run_id
    path.mkdir(parents=True)
    write(path, run)
    initial = (path / "progress.json").read_bytes()
    url = "/v1/improvements/" + run.plan.run_id
    expected = dict(
        stage="search",
        trial=1,
        correct=20,
        total=32,
        required=26,
        short_by=6,
        unused_confirmation_cases=16,
    )
    app = create_app(settings)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.get(url).json() == run.model_dump(mode="json")
        assert client.get(url + "?explain=true").json()["accuracy_gap"] == expected

    async def status():
        op = Operator(
            "http://127.0.0.1", settings.token, "home", transport=httpx.ASGITransport(app=app)
        )
        async with op.http:
            result = await call(op, "improvement_status", dict(run_id=run.plan.run_id))
            assert result.structured_content["accuracy_gap"] == expected

    asyncio.run(status())
    assert (path / "progress.json").read_bytes() == initial
    assert not c.checked


def test_mcp_requires_the_exact_unconsumed_preview_and_enabled_starts(settings, workspace):
    import asyncio

    import httpx

    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    drafts, req, _, _ = workspace
    service = Improvements(drafts)

    async def exercise():
        op = Operator(
            "http://127.0.0.1",
            settings.token,
            "home",
            transport=httpx.ASGITransport(app=create_app(settings)),
        )
        async with op.http:
            found = await call(op, "improvement_drafts", {})
            assert found.structured_content["items"][0]["draft_digest"] == req.draft_digest
            preview = await call(op, "preview_improvement", req.model_dump(mode="json"))
            assert not preview.is_error and "private-canary" not in preview.content[0].text
            result = preview.structured_content
            key = result["plan"]["run_id"]
            args = dict(review_id=result["review_id"], approved_run_id=key, approved=True)
            assert (await call(op, "start_improvement", args)).is_error
            op.max_hold = 1
            for change in ({"approved": False}, {"approved_run_id": "1" * 64}, {"trials": 4}):
                assert (await call(op, "start_improvement", {**args, **change})).is_error
            assert not service.root.exists()
            # Re-open an already completed exact plan. No model dependencies required.
            path = service.root / key
            path.mkdir(parents=True)
            write(
                path,
                Run(
                    plan=Plan.model_validate(result["plan"]),
                    state="kept",
                    phase="finished",
                    stop="patience",
                ),
            )
            replay = await call(op, "start_improvement", args)
            assert replay.structured_content["state"] == "kept"
            assert (await call(op, "start_improvement", args)).is_error
            status = await call(op, "improvement_status", dict(run_id=key))
            assert status.structured_content == replay.structured_content

    asyncio.run(exercise())


@pytest.fixture
def aws_workspace(workspace):
    drafts, req, profile, path = workspace
    name = "fc-auto-" + "f" * 20
    # An AWS test workspace must also load on an operator that forbids local training.
    profile.update(
        source_id=drafts.get(req.draft_id)["source"]["id"],
        base_model_path="/opt/ml/input/data/model",
        aws=dict(
            function_arn=f"arn:aws:lambda:us-east-1:123456789012:function:{name}:1",
            job=dict(region="us-east-1", job_name=name, hold_cents=73, runtime_seconds=1050),
            preset=req.model_dump(mode="json"),
        ),
    )
    path.write_text(json.dumps([profile]))
    return drafts, req, profile, path


def test_interrupted_aws_sign_in_preserves_progress_across_api_and_mcp(
    settings, aws_workspace, monkeypatch
):
    import asyncio
    from io import BytesIO
    from unittest.mock import Mock

    import httpx
    from botocore.exceptions import ClientError, TokenRetrievalError

    from faraday_compute.improvement import dispatch
    from faraday_compute.improvement.contracts import RunStatus
    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    drafts, req, _, _ = aws_workspace
    service = Improvements(drafts)
    inputs = resolve(drafts, req)
    plan = inputs.plan
    directory = service.root / plan.run_id
    directory.mkdir(parents=True)
    dispatch.bind(directory, inputs)
    write(directory, Run(plan=plan, phase="downloading"))
    checkpoint = directory / "progress.json"
    original = checkpoint.read_bytes()
    sdk = Mock()
    monkeypatch.setattr(
        dispatch.botocore.session.Session, "create_client", lambda *args, **kwargs: sdk
    )
    sdk.invoke.side_effect = TokenRetrievalError(provider="sso", error_msg="private-canary")
    app = create_app(settings)
    root = "/v1/improvements/"
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + settings.token
        denied = client.post(root + "preview", json=req.model_dump(mode="json"))
        assert denied.status_code == 409 and "private-canary" not in denied.text
        response = client.get(root + plan.run_id + "?explain=true")
        assert response.status_code == 200 and "private-canary" not in response.text
        stale = response.json()
        assert stale["phase"] == "downloading" and stale["status_issue"] == "aws_access_required"
        assert stale["billable_seconds"] is None and "estimated_compute_usd" not in stale
        with pytest.raises(ValueError):
            Run.model_validate(stale)
        with pytest.raises(ValueError, match="pending AWS"):
            RunStatus.model_validate(dict(stale, state="kept"))

    async def status():
        op = Operator(
            "http://127.0.0.1", settings.token, "home", transport=httpx.ASGITransport(app=app)
        )
        async with op.http:
            result = await call(op, "improvement_status", dict(run_id=plan.run_id))
            assert not result.is_error
            assert result.structured_content == dict(
                stale, compute_target="default", workspace_id="home"
            )

    sdk.invoke.side_effect = ClientError({"Error": {"Code": "ExpiredTokenException"}}, "Invoke")
    asyncio.run(status())
    sdk.invoke.side_effect = ClientError({"Error": {"Code": "ThrottlingException"}}, "Invoke")
    with pytest.raises(Conflict, match="verify the private"):
        service.status(plan.run_id)
    assert checkpoint.read_bytes() == original
    sdk.invoke.side_effect = None
    payload = json.dumps(
        dict(state="training", run_id=plan.run_id, job=plan.aws.model_dump(mode="json"))
    )
    sdk.invoke.return_value = dict(
        ExecutedVersion="1", StatusCode=200, Payload=BytesIO(payload.encode())
    )
    fresh = Improvements(drafts).status(plan.run_id)
    assert fresh.phase == "training" and "status_issue" not in report(fresh)
    assert read(directory) == fresh
    events = [json.loads(c.kwargs["Payload"]) for c in sdk.invoke.call_args_list]
    assert [e["action"] for e in events] == ["preview", "status", "status", "status", "status"]
    assert {e["run_id"] for e in events} == {plan.run_id}


def test_aws_access_lost_after_review_never_blindly_resubmits(aws_workspace, monkeypatch):
    from faraday_compute.improvement import dispatch

    drafts, req, _, _ = aws_workspace
    service = Improvements(drafts)
    plan = resolve(drafts, req).plan
    start = Start(request=req, approved_run_id=plan.run_id, approved_hold_cents=plan.aws.hold_cents)
    calls = []

    def invoke(route, plan, action):
        calls.append(action)
        if action == "preview":
            return dict(state="ready")
        if action == "status" and len(calls) > 3:
            return dict(state="queued", phase="pending")
        raise dispatch.AWSAccessRequired()

    monkeypatch.setattr(dispatch, "invoke", invoke)
    paused = service.start(start, True, "operator")
    assert paused.status_issue == "aws_access_required" and paused.phase == "checking"
    assert Improvements(drafts).start(start, True, "operator") == paused
    assert "status_issue" not in read(service.root / plan.run_id).model_dump()
    assert Improvements(drafts).status(plan.run_id).phase == "pending"
    assert calls == ["preview", "start", "status", "status"]


def test_paid_preview_bound_to_draft_and_cost_and_recovered_after_restart(
    aws_workspace, monkeypatch
):
    from faraday_compute.improvement import dispatch

    drafts, req, profile, path = aws_workspace
    calls = []

    def invoke(route, plan, action):
        calls.append(action)
        assert route.preset == req
        if action == "preview":
            return {"state": "ready"}
        if action == "start":
            raise Conflict("Lost acknowledgement")
        return {"state": "training"}

    monkeypatch.setattr(dispatch, "invoke", invoke)
    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **kw: pytest.fail("AWS fell through to local")
    )
    service = Improvements(drafts)
    assert service.catalog(True)["items"][0]["aws_preset"] == req.model_dump(mode="json")
    with pytest.raises(Conflict):
        service.plan(req.model_copy(update={"min_accuracy_pct": 1}), True)
    plan = service.plan(req, True)
    assert "arn:" not in plan.model_dump_json() and plan.aws.hold_cents == 73
    start = Start(request=req, approved_run_id=plan.run_id)
    for cost in (None, 72, 74):
        with pytest.raises(Conflict):
            service.start(start.model_copy(update={"approved_hold_cents": cost}), True, "tester")
    assert calls == ["preview"]
    start.approved_hold_cents = 73
    assert service.start(start, True, "tester").phase == "checking"
    with service.lock():
        # A long local fit must not leave remote trial scores stale.
        assert Improvements(drafts).start(start, True, "tester").phase == "training"
    assert calls.count("start") == 1
    final = optimize(Run(plan=plan), Candidates(["0" * plan.search_count] * 4), lambda _: None)
    final.billable_seconds = 111

    def completed(*_):
        return {"state": "completed", "result": final.model_dump(mode="json")}

    monkeypatch.setattr(dispatch, "invoke", completed)
    final.plan = final.plan.model_copy(update={"run_id": "a" * 64})
    with pytest.raises(Conflict):
        service.status(plan.run_id)
    final.plan = plan
    assert service.status(plan.run_id) == final
    monkeypatch.setattr(dispatch, "invoke", lambda *_: pytest.fail("re-polled final"))
    assert Improvements(drafts).status(plan.run_id) == final
    profile["aws"]["job"]["hold_cents"] = 79
    path.write_text(json.dumps([profile]))
    with pytest.raises(Conflict):
        service.start(start, True, "tester")


@pytest.mark.parametrize("l4", [True, False])
def test_aws_job_package_contains_no_test_rows_or_start_override(
    aws_workspace, tmp_path, monkeypatch, l4
):
    from io import BytesIO
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import Mock

    from botocore.session import get_session
    from botocore.validate import validate_parameters

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.improvement.build import Deployment, build
    from deploy.aws.improvement.dispatcher import dispatch

    drafts, req, profile, path = aws_workspace
    if l4:
        req = order_request(drafts, path.parent)
        profile.update(
            source_id=drafts.get(req.draft_id)["source"]["id"],
            timeout_seconds=395,
            required_cases=[required_order()],
        )
        profile["aws"]["preset"] = req.model_dump(mode="json")
        profile["aws"]["job"].update(
            instance_type="ml.g6.2xlarge", hold_cents=26, runtime_seconds=460, hourly_usd="1.222"
        )
        path.write_text(json.dumps([profile]))
        with pytest.raises(Conflict, match="exact synthetic"):
            resolve(drafts, req.model_copy(update={"order_balance": None}))
    inputs = resolve(drafts, req)
    account = "123456789012"
    options = Deployment(
        bucket="private-test",
        prefix="pilot/",
        model_prefix="staged/model/",
        image=f"{account}.dkr.ecr.us-east-1.amazonaws.com/training@sha256:" + "5" * 64,
        training_role=f"arn:aws:iam::{account}:role/training",
        hourly_usd="1.222" if l4 else "2.03",
    )
    package = tmp_path / "faraday_compute"
    (package / "improvement").mkdir(parents=True)
    (package / "improvement/search.py").write_text("# verified training module")
    (package / "sensitive.env").write_text("exclude")
    target = tmp_path / "build"
    if l4:
        with pytest.raises(ValueError, match="Hourly rate"):
            build(inputs, options.model_copy(update={"hourly_usd": 1}), package, target)
    with pytest.raises(ValueError, match="Hourly rate" if l4 else "reservation"):
        build(inputs, options.model_copy(update={"hourly_usd": 5}), package, target)
    spec = build(inputs, options, package, target)
    job = spec["request"]
    assert job["ResourceConfig"]["InstanceType"] == ("ml.g6.2xlarge" if l4 else "ml.g5.4xlarge")
    assert job["EnableNetworkIsolation"] and job["ResourceConfig"]["InstanceCount"] == 1
    shape = get_session().get_service_model("sagemaker").operation_model("CreateTrainingJob")
    validate_parameters(job, shape.input_shape)
    template = (target / "template.json").read_text()
    assert "AWS::Lambda::Url" not in template and '"Resource":"*"' not in template
    assert "iam:PassRole" in template and "sagemaker:NetworkIsolation" in template
    artifacts = target / "objects"
    payload = json.loads(next(artifacts.rglob("inputs.json")).read_text())
    assert payload["plan"].get("order_balance") == ("v1" if l4 else None)
    if l4:
        assert payload["profile"]["required_cases"] == [required_order()]
        assert payload["plan"]["required_count"] == 1
        assert "Stock 200" not in json.dumps(spec)
        inputs.profile.required_cases[0].expected = "hold"
        with pytest.raises(ValueError, match="synthetic AWS preset"):
            build(inputs, options, package, tmp_path / "changed")
        profile["required_cases"][0]["evidence_kind"] = "customer"
        path.write_text(json.dumps([profile]))
        with pytest.raises(Conflict, match="profiles"):
            resolve(drafts, req)
    assert payload["search"] == inputs.search and payload["confirmation"] == inputs.confirmation
    assert "test" not in payload and "function_arn" not in json.dumps(payload)

    def get_object(*, Bucket, Key):
        blob = (artifacts / Key).read_bytes()
        return {"Body": BytesIO(blob), "ContentLength": len(blob)}

    storage = SimpleNamespace(get_object=get_object)
    sm = Mock()
    event = {"action": "preview", "run_id": inputs.plan.run_id}
    assert dispatch(event, spec, sm, storage)["state"] == "ready"
    start = dict(event, action="start", approved_hold_cents=inputs.plan.aws.hold_cents)
    for change in (dict(approved_hold_cents=72), dict(role="custom"), dict(run_id="x" * 64)):
        with pytest.raises(ValueError):
            dispatch({**start, **change}, spec, sm, storage)
    sm.create_training_job.assert_not_called()
    status = dict(event, action="status")
    identity = dict(run_id=inputs.plan.run_id, job=inputs.plan.aws.model_dump(mode="json"))
    for raw, expected in [
        ("Pending", "pending"),
        ("Starting", "starting"),
        ("Downloading", "downloading"),
        ("Training", "training"),
        ("Uploading", "uploading"),
        ("Restarting", "restarting"),
        ("private detail", "queued"),
    ]:
        sm.describe_training_job.return_value = dict(
            job, TrainingJobStatus="InProgress", SecondaryStatus=raw
        )
        assert dispatch(status, spec, sm, storage) == {
            **identity,
            "state": "training" if raw == "Training" else "queued",
            "phase": expected,
        }
    sm.describe_training_job.return_value = dict(
        job,
        TrainingJobStatus="Stopped",
        SecondaryStatus="MaxRuntimeExceeded",
        BillableTimeInSeconds=110,
    )
    assert dispatch(status, spec, sm, storage) == {
        **identity,
        "state": "timed_out",
        "billable_seconds": 110,
    }
    sm.create_training_job.return_value = {"TrainingJobArn": "test/" + job["TrainingJobName"]}
    assert dispatch(start, spec, sm, storage)["state"] == "submitted"
    sm.create_training_job.assert_called_once_with(**job)
    next(artifacts.rglob("train.sft.jsonl")).write_text("changed")
    with pytest.raises(ValueError):
        dispatch(start, spec, sm, storage)
    assert sm.create_training_job.call_count == 1


@pytest.mark.parametrize("reduction", [None, 20])
def test_aws_mcp_requires_exact_cents_and_server_limit(
    settings, aws_workspace, monkeypatch, reduction
):
    import asyncio

    import httpx

    from faraday_compute.improvement import dispatch
    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    _, req, profile, path = aws_workspace
    req = req.model_copy(update={"min_latency_reduction_pct": reduction})
    profile["aws"]["preset"] = req.model_dump(mode="json")
    profile["aws"]["job"]["hourly_usd"] = "2.03"
    path.write_text(json.dumps([profile]))
    calls = []

    def invoke(route, plan, action):
        calls.append(action)
        return {"state": "ready" if action == "preview" else "submitted"}

    monkeypatch.setattr(dispatch, "invoke", invoke)

    async def exercise():
        op = Operator(
            "http://127.0.0.1",
            settings.token,
            "home",
            max_hold="0.01",
            transport=httpx.ASGITransport(app=create_app(settings)),
        )
        async with op.http:
            catalog = await call(op, "improvement_drafts", {})
            args = catalog.structured_content["items"][0]["aws_preset"]
            assert args == req.model_dump(mode="json")
            preview = (await call(op, "preview_improvement", args)).structured_content
            assert preview["plan"]["aws"]["hourly_usd"] == "2.03"
            assert preview["plan"].get("min_latency_reduction_pct") == reduction
            start = dict(
                review_id=preview["review_id"],
                approved_run_id=preview["plan"]["run_id"],
                approved=True,
                approved_hold_cents=73,
            )
            assert (await call(op, "start_improvement", start)).is_error
            op.max_hold = 1
            assert (
                await call(op, "start_improvement", dict(start, approved_hold_cents=72))
            ).is_error
            assert calls == ["preview"]
            assert not (await call(op, "start_improvement", start)).is_error
            assert (await call(op, "start_improvement", start)).is_error
            assert calls.count("start") == 1

    asyncio.run(exercise())


def order_request(drafts, root, *, duplicate=False, rare=False):
    from faraday_compute.environment_demo import example
    from faraday_compute.source_data import jsonl
    from faraday_compute.source_models import DatasetSpec, SourceSpec

    rows = [
        dict(
            id=str(n),
            group=str(n),
            prompt=f"Stock {n} | Reserved 1 | Order 2 | QA B",
            answer="ship" if n >= 3 else "hold",
        )
        for n in range(96)
    ]
    if rare:
        # With the fixed split seed group 1 is in training.
        rows[1]["prompt"] = "Stock 1 | Reserved 1 | Order 2 | QA Q"
    if duplicate:
        rows.extend(
            dict(
                id=f"alias-{n}",
                group=str(n),
                prompt=json.dumps(dict(stock=n, reserved=1, order=2, qa="B")),
                answer="ship",
            )
            for n in range(3, 96)
        )
    source = root / "orders.jsonl"
    source.write_bytes(jsonl(rows))
    store = drafts.artifacts
    snap = store.snapshot(
        SourceSpec(
            name="orders",
            kind="erp_jsonl",
            path=str(source),
            policy=example("demo")[0].policy,
            evidence_kind="synthetic",
        )
    )
    data = store.build(
        DatasetSpec(
            name="orders",
            snapshot_ids=[snap["id"]],
            input_field="prompt",
            target_field="answer",
            group_field="group",
        )
    )
    draft = drafts.create(
        TrainingDraftCreate(
            spec=dict(
                name="orders",
                method="sft",
                model_choice="tiny",
                max_steps=2,
                source=dict(kind="datasets", id=data["id"]),
            )
        )
    )
    return Request(draft_id=draft["id"], draft_digest=draft["digest"], order_balance="v1")


class CheckedCandidates(Candidates):
    def __init__(self, checks):
        super().__init__(["1000", "1111"], {0: "000", 1: "111"})
        self.checks = checks

    def measure(self, number, *, confirmation):
        result = super().measure(number, confirmation=confirmation)
        if confirmation and number and self.checks:
            return Measurement(result.passed, result.score, score(self.checks, ms=211).score)
        return result


@pytest.mark.parametrize("checks,expected", [("111", "recommended"), ("110", "kept")])
def test_required_cases_can_veto_a_perfect_confirmation(checks, expected):
    c = CheckedCandidates(checks)
    run = optimize(Run(plan=plan(required_count=3, max_p95_ms=20)), c, lambda _: None)
    assert c.checked == [0, 1] and run.state == expected
    assert run.confirmation.candidate == score("111").score
    assert run.confirmation.required == score(checks, ms=211).score
    assert Run.model_validate_json(run.model_dump_json()) == run
    if expected == "kept":
        assert run.confirmation.decision == "required_miss"
        assert run.recommended_trial is None and run.artifact_sha256 is None
    else:
        assert run.confirmation.decision == "improved"
        assert run.recommended_trial == 1 and run.artifact_sha256
    # The same validation runs on results returned by the AWS dispatcher.
    for evidence in [None, score("11").score, score("110").score]:
        bad = run.model_dump()
        bad["state"] = "recommended"
        bad["confirmation"].update(required=evidence, decision="improved")
        with pytest.raises(ValueError, match="required|Required"):
            Run.model_validate(bad)
    bad = run.model_dump()
    bad["confirmation"].update(required=score("111").score, decision="required_miss")
    with pytest.raises(ValueError, match="required miss"):
        Run.model_validate(bad)


@pytest.mark.parametrize("count,checks", [(3, None), (2, "111"), (None, "111")])
def test_required_checks_must_match_approval(count, checks):
    with pytest.raises(ValueError, match="Incomplete required"):
        optimize(Run(plan=plan(required_count=count)), CheckedCandidates(checks), lambda _: None)


def required_order(grade="B", stock=200):
    return dict(
        input=f"Stock {stock} | Reserved 1 | Order 2 | QA {grade}",
        expected="ship",
        evidence_kind="synthetic",
    )


def test_required_cases_bound_to_source_and_review(workspace):
    from faraday_compute.improvement.local import Local

    drafts, _, profile, path = workspace
    req = order_request(drafts, path.parent)
    plain = resolve(drafts, req)
    assert "required_count" not in plain.plan.model_dump()
    profile.update(required_cases=[required_order()])
    path.write_text(json.dumps([profile]))
    with pytest.raises(Conflict, match="profiles"):
        resolve(drafts, req)
    profile.update(source_id=plain.plan.source_id)
    path.write_text(json.dumps([profile]))
    approved = resolve(drafts, req)
    assert approved.plan.required_count == 1 and approved.plan.run_id != plain.plan.run_id
    assert "Stock 200" not in approved.plan.model_dump_json()
    assert approved.search == plain.search and approved.confirmation == plain.confirmation
    approved.profile.required_cases[0].expected = "hold"
    with pytest.raises(ValueError, match="after review"):
        Local(approved, path.parent, lambda: None)
    profile["required_cases"][0]["expected"] = "hold"
    path.write_text(json.dumps([profile]))
    assert resolve(drafts, req).plan.run_id != approved.plan.run_id
    with pytest.raises(Conflict):
        Improvements(drafts).start(
            Start(request=req, approved_run_id=approved.plan.run_id), True, "tester"
        )
    assert not Improvements(drafts).root.exists()
    for cases, match in [
        ([], "profiles"),
        ([dict(required_order(), expected="  ")], "profiles"),
        ([required_order()] * 65, "profiles"),
        ([dict(required_order(), evidence_kind="customer")], "evidence kind"),
        ([required_order("D")], "no training examples"),
        (
            [
                required_order(),
                dict(required_order(), input='{"qa":"B","order":2,"stock":200,"reserved":1}'),
            ],
            "duplicate",
        ),
    ]:
        path.write_text(json.dumps([dict(profile, required_cases=cases)]))
        with pytest.raises(Conflict, match=match):
            resolve(drafts, req)


def test_required_cases_cannot_overlap_any_split(workspace):
    from faraday_compute.local_lora.orders import require_order

    drafts, _, profile, path = workspace
    req = order_request(drafts, path.parent)
    data = resolve(drafts, req)
    profile.update(source_id=data.plan.source_id)
    for filename, key in (
        ("train.sft.jsonl", "prompt"),
        ("dev.eval.jsonl", "input"),
        ("test.eval.jsonl", "input"),
    ):
        raw = json.loads((data.training.parent / filename).read_bytes().splitlines()[0])[key]
        alias = json.dumps(dict(qa="B", order=2, stock=require_order(raw).stock, reserved=1))
        profile.update(required_cases=[dict(required_order(), input=alias)])
        path.write_text(json.dumps([profile]))
        with pytest.raises(Conflict, match="separate from the dataset"):
            resolve(drafts, req)


def test_order_recipe_is_explicit_and_preflight_validates_raw_inputs(workspace):
    drafts, plain, _, file = workspace
    assert "order_balance" not in plain.model_dump()
    with pytest.raises(Conflict, match="Stock"):
        resolve(drafts, plain.model_copy(update={"order_balance": "v1"}))
    req = order_request(drafts, file.parent)
    data = resolve(drafts, req)
    assert data.plan.order_balance == "v1"
    assert data.plan.order_grades == "B"
    assert data.order_coverage.model_dump() == {
        "single_example_grades": "",
        "missing_confirmation_grades": "",
    }
    assert (
        data.plan.run_id
        != resolve(drafts, req.model_copy(update={"order_balance": None})).plan.run_id
    )
    assert all("Balance" not in r["input"] for r in data.search + data.confirmation)
    assert "Balance" not in data.training.read_text()


def test_order_coverage_explains_the_exact_split_without_changing_approval(workspace, settings):
    import asyncio

    import httpx

    from faraday_compute.mcp.operator import Operator
    from faraday_compute.mcp.server import call

    drafts, _, profile, path = workspace
    req = order_request(drafts, path.parent, rare=True)
    args = req.model_dump(mode="json")
    inputs = resolve(drafts, req)
    assert inputs.plan.order_grades == "BQ"
    gaps = {"single_example_grades": "Q", "missing_confirmation_grades": "Q"}
    assert inputs.order_coverage.model_dump() == gaps
    run = Run(plan=inputs.plan, state="kept", phase="finished")
    key = inputs.plan.run_id
    root = Improvements(drafts).root / key
    root.mkdir(parents=True, exist_ok=True)
    write(root, run)
    receipt = (root / "progress.json").read_bytes()
    app = create_app(settings)

    async def exercise():
        op = Operator(
            "http://127.0.0.1",
            settings.token,
            "home",
            transport=httpx.ASGITransport(app=app),
        )
        async with op.http:
            preview = (await call(op, "preview_improvement", args)).structured_content
            assert preview["order_coverage"] == gaps
            assert preview["plan"] == inputs.plan.model_dump(mode="json")
            status = (await call(op, "improvement_status", {"run_id": key})).structured_content
            assert status["order_coverage"] == gaps

    asyncio.run(exercise())
    endpoint = "/v1/improvements"
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + settings.token
        plain = client.post(endpoint + "/preview", json=args).json()
        assert plain == inputs.plan.model_dump(mode="json")
        preview = client.post(endpoint + "/preview?coverage=true", json=args).json()
        assert preview == {**plain, "order_coverage": gaps}
        url = endpoint + "/" + key
        assert client.get(url).json() == run.model_dump(mode="json")
        explained = client.get(url + "?explain=true").json()
        assert explained == {**report(run), "order_coverage": gaps}
        # A changed profile must not explain a previous run with today's inputs.
        profile["step_limit"] += 1
        path.write_text(json.dumps([profile]))
        assert client.get(url + "?explain=true").json() == report(run)
        path.unlink()
        assert client.get(url + "?coverage=true").json() == run.model_dump(mode="json")
    assert (root / "progress.json").read_bytes() == receipt


@pytest.mark.parametrize("bad", ["QA", "Z", "AA", "a", "A B"])
def test_coverage_requires_canonical_subsets_of_trained_grades(bad):
    from faraday_compute.improvement.contracts import ReviewPlan, RunStatus

    order = plan(order_balance="v1", order_grades="AQ")
    invalid = {"single_example_grades": bad, "missing_confirmation_grades": ""}
    with pytest.raises(ValueError):
        ReviewPlan(**order.model_dump(), order_coverage=invalid)
    with pytest.raises(ValueError):
        RunStatus(plan=order, order_coverage=invalid)


def test_order_recipe_rejects_canonical_duplicates(workspace):
    drafts, _, _, file = workspace
    with pytest.raises(Conflict, match="distinct orders"):
        resolve(drafts, order_request(drafts, file.parent, duplicate=True))


def test_trained_order_receipt_replays_the_same_inputs(workspace, offline_model_kernels):
    import time

    from faraday_compute.improvement.demo import tiny_model
    from faraday_compute.improvement.local import Local
    from faraday_compute.local_lora.orders import format_order
    from faraday_compute.text_training import prompt_tokens
    from faraday_compute.trained_serving import ServingLimits, ServingRequest, TrainedModel

    pytest.importorskip("trl")
    drafts, _, profile, file = workspace
    base = file.parent / "tiny"
    profile.update(
        base_model_path=str(base),
        base_model_sha256=tiny_model(base),
        max_length=96,
        max_completion_length=4,
    )
    req = order_request(drafts, file.parent)
    profile.update(
        source_id=drafts.get(req.draft_id)["source"]["id"], required_cases=[required_order()]
    )
    file.write_text(json.dumps([profile]))
    inputs = resolve(drafts, req)
    runner = Local(inputs, file.parent, lambda: None)
    runner.fit(1, inputs.plan.start)
    assert runner.measure(0, confirmation=True).required is None
    assert runner.measure(1, confirmation=False).required is None
    confirmed = runner.measure(1, confirmation=True)
    assert confirmed.required.total == 1
    assert confirmed.score.total == inputs.plan.confirmation_count
    digest = runner.verify(1)
    binding = runner.receipts[1][0]
    assert binding.order_balance == "v1"
    runtime = TrainedModel(
        runner.path(1),
        binding,
        digest,
        ServingLimits(
            model="candidate",
            expires_at=int(time.time()) + 120,
            max_input_tokens=96,
            max_output_tokens=4,
        ),
    )
    try:
        raw = inputs.search[0]["input"]
        request = ServingRequest(model="candidate", messages=[dict(role="user", content=raw)])
        expected = prompt_tokens(runtime.tokenizer, format_order(raw), False)
        assert runtime._inputs(request)["input_ids"][0].tolist() == expected
        assert runtime.artifact["training"]["order_balance"] == "v1"
        assert runtime.artifact["training"]["order_grades"] == inputs.plan.order_grades == "B"
        assert runtime.order_grades == "B"
        from fastapi import HTTPException

        with pytest.raises(HTTPException) as rejected:
            runtime._inputs(
                ServingRequest(
                    model="candidate",
                    messages=[dict(role="user", content=raw.replace("QA B", "QA Z"))],
                )
            )
        assert rejected.value.status_code == 422
    finally:
        runtime.close()


def test_aws_status_reconciles_phases_and_reports_only_pinned_costs(aws_workspace, monkeypatch):
    from faraday_compute.improvement import dispatch

    drafts, req, profile, path = aws_workspace
    legacy = resolve(drafts, req).plan
    assert "hourly_usd" not in legacy.aws.model_dump()
    assert "estimated_compute_usd" not in report(Run(plan=legacy, billable_seconds=100))
    profile["aws"]["job"]["hourly_usd"] = "2.03"
    path.write_text(json.dumps([profile]))
    plan = resolve(drafts, req).plan
    assert plan.run_id != legacy.run_id
    service = Improvements(drafts)
    reply = {"state": "submitted"}
    from io import BytesIO
    from unittest.mock import Mock

    client = Mock()

    def invoke(*, FunctionName, Payload):
        assert FunctionName == profile["aws"]["function_arn"]
        action = json.loads(Payload)["action"]
        response = {"state": "ready"} if action == "preview" else reply
        data = dict(response, run_id=plan.run_id, job=profile["aws"]["job"])
        data["job"] = {**data["job"], "instance_type": "ml.g5.4xlarge"}
        return dict(ExecutedVersion="1", StatusCode=200, Payload=BytesIO(json.dumps(data).encode()))

    client.invoke.side_effect = invoke
    session = Mock()
    session.create_client.return_value = client
    monkeypatch.setattr(dispatch.botocore.session, "Session", lambda **kwargs: session)
    run = service.start(
        Start(request=req, approved_run_id=plan.run_id, approved_hold_cents=73), True, "tester"
    )
    assert run.phase == "queued" and "estimated_compute_usd" not in report(run)
    for phase in ("starting", "pending", "downloading", "training", "uploading", "stopping"):
        reply = {"state": "training" if phase == "training" else "queued", "phase": phase}
        assert Improvements(drafts).status(plan.run_id).phase == phase
    for invalid in [
        {"state": "queued", "phase": "finished"},
        {"state": "failed", "billable_seconds": True},
    ]:
        reply = invalid
        with pytest.raises(Conflict):
            service.status(plan.run_id)
    reply = {"state": "timed_out", "billable_seconds": 40}
    final = Improvements(drafts).status(plan.run_id)
    assert final.state == "timed_out" and final.billable_seconds == 40
    assert report(final)["estimated_compute_usd"] == "0.022556"
    assert (
        report(final.model_copy(update={"state": "recommended", "billable_seconds": 0}))[
            "estimated_compute_usd"
        ]
        == "0.000000"
    )
    assert Improvements(drafts).status(plan.run_id) == final


def test_order_development_cannot_grant_grade_coverage(workspace, monkeypatch):
    from faraday_compute.improvement import inputs

    drafts, _, _, file = workspace
    req = order_request(drafts, file.parent)
    original = inputs._rows

    def extra_grade(folder, manifest, name):
        assert "test." not in name
        rows = original(folder, manifest, name)
        if name == "dev.eval.jsonl":
            rows[0]["input"] = rows[0]["input"].replace("QA B", "QA Z")
        return rows

    monkeypatch.setattr(inputs, "_rows", extra_grade)
    with pytest.raises(Conflict, match="grade"):
        resolve(drafts, req)


def test_persist_intent_before_aws_and_block_dispatch_on_conflict(aws_workspace, monkeypatch):
    from faraday_compute.improvement import dispatch

    drafts, req, _, _ = aws_workspace
    service = Improvements(drafts)
    plan = resolve(drafts, req).plan
    start = Start(request=req, approved_run_id=plan.run_id, approved_hold_cents=plan.aws.hold_cents)
    calls = []

    def invoke(route, plan, action):
        calls.append(action)
        return {"state": "ready"}

    def conflict():
        record = service.root / plan.run_id
        assert read(record).phase == "checking"
        assert (record / "approval.json").is_file() and (record / "route.json").is_file()
        raise Conflict("Newer snapshot")

    monkeypatch.setattr(dispatch, "invoke", invoke)
    with pytest.raises(Conflict, match="Newer snapshot"):
        service.start(start, True, "tester", persist_intent=conflict)
    assert calls == ["preview"]


@pytest.mark.parametrize(
    "confirmation, expected",
    [
        (("111", 80), "improved"),
        (("111", 81), "no_gain"),
        (("110", 10), "regression"),
    ],
)
def test_perfect_search_tries_smaller_rank_then_checks_speed_again(confirmation, expected):
    class Timed(Candidates):
        def measure(self, number, *, confirmation):
            if confirmation:
                self.checked.append(number)
                return score(*self.confirmation[number])
            return score(*self.search[number])

    c = Timed([("1111", 100), ("1111", 98), ("1111", 80)], {0: ("111", 100), 2: confirmation})
    result = optimize(Run(plan=plan(trials=2, min_latency_reduction_pct=20)), c, lambda _: None)
    assert c.checked == [0, 2]
    assert [k.lora_rank for k in c.fit_settings] == [8, 4]
    assert result.confirmation.decision == expected
    assert (result.recommended_trial == 2) == (expected == "improved")
    assert bool(result.artifact_sha256) == (expected == "improved")
    assert result.stop == "trial_limit"


def test_ties_require_both_clocks_and_every_previous_success():
    initial = score("1011", 100)
    for candidate in [
        Measurement.collect(initial.passed, [90, 80, 70, 70]),
        Measurement.collect(initial.passed, [80, 80, 80, 80.01]),
        score("1011", 0),
    ]:
        assert compare(initial, candidate, None, 20) == ("no_gain", 0)
    # p95 improves, but total time does not.
    uneven = Measurement.collect(initial.passed, [10, 10, 10, 100])
    faster = score("1011", 80)
    assert compare(uneven, faster, None, 20) == ("no_gain", 0)
    assert compare(initial, faster, None) == ("no_gain", 0)
    assert compare(initial, faster, None, 20) == ("improved", 0)
    assert compare(initial, faster, 79, 20) == ("too_slow", 0)
    assert compare(initial, score("0111", 10), None, 20) == ("regression", 1)
    assert compare(score("0000", 100), score("0000", 5), None, 20) == ("no_gain", 0)
    assert compare(initial, score("1111", 99), None, 20) == ("improved", 0)


def test_time_target_changes_review_and_never_overrides_the_spend_limit(workspace):
    drafts, req, _, _ = workspace
    base = resolve(drafts, req).plan
    assert plan_digest(base) == base.run_id
    assert "min_latency_reduction_pct" not in base.model_dump()
    for value in (0, 100, True, "10", 1.5):
        with pytest.raises(ValueError):
            Request.model_validate({**req.model_dump(), "min_latency_reduction_pct": value})
    updated = req.model_copy(update={"min_latency_reduction_pct": 20})
    checked = resolve(drafts, updated).plan
    assert checked.run_id != base.run_id and checked.run_id == plan_digest(checked)
    assert (checked.trials, checked.timeout_seconds) == (base.trials, base.timeout_seconds)
    with pytest.raises(Conflict):
        Improvements(drafts).start(
            Start(request=updated, approved_run_id=base.run_id), True, "test"
        )
