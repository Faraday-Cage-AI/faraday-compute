"""A synthetic regression, an interrupted paid submission and the same evidence over MCP."""

import asyncio
import json
from dataclasses import replace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_improvement import Candidates, plan
from test_improvement import aws_workspace as aws_workspace
from test_improvement import workspace as workspace

from faraday_compute.api import create_app
from faraday_compute.improvement import dispatch, scoring
from faraday_compute.improvement.api import Improvements, read
from faraday_compute.improvement.contracts import (
    MAX_LOSSES,
    LostCase,
    Run,
    Start,
)
from faraday_compute.improvement.inputs import plan_digest, resolve
from faraday_compute.improvement.report import report
from faraday_compute.improvement.search import optimize
from faraday_compute.improvement.worker import write
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call
from faraday_compute.store import Conflict


def test_regressing_trial_compares_to_previous_winner_and_protects_customer_cases():
    # A better aggregate hides a lost pass. The comparison is against trial 2.
    def run(evidence):
        candidates = Candidates(["0000", "1000", "1100", "1011"])
        return optimize(
            Run(plan=plan(min_accuracy_pct=75, evidence_kind=evidence)), candidates, lambda _: None
        )

    synthetic = run("synthetic")
    last = synthetic.history[-1]
    assert last.parent == 2 and last.regressions == 1 and last.losses[0].position == 2
    assert report(synthetic)["diagnosis"]["trial"] == 2
    assert synthetic.confirmation is None
    customer = run("customer")
    assert customer.history[-1].regressions == 1
    assert "losses" not in customer.model_dump_json()
    bad = customer.model_dump()
    bad["history"][-1]["losses"] = last.losses
    with pytest.raises(ValueError, match="development evidence"):
        Run.model_validate(bad)


def test_large_loss_sample_preserves_total_and_rejects_untrusted_positions():
    count = 60
    run = optimize(
        Run(plan=plan(search_count=count + 1)),
        Candidates(["1" * count + "0"] + ["0" * (count + 1)] * 3),
        lambda _: None,
    )
    assert not run.confirmation
    row = run.history[-1]
    assert row.regressions == count and len(row.losses) == MAX_LOSSES
    assert row.losses[-1].position == MAX_LOSSES
    assert Run.model_validate_json(run.model_dump_json()) == run
    assert len(run.model_dump_json().encode()) < 128 * 1024
    for key, value in (("position", 1), ("position", True), ("reason", "canary"), ("position", 62)):
        data = run.model_dump()
        data["history"][-1]["losses"][-1][key] = value
        with pytest.raises(ValueError):
            Run.model_validate(data)


@pytest.mark.parametrize(
    "output,reason",
    [
        ('{"tool":"other","arguments":{}}', "wrong_tool"),
        ('{"tool":"count","arguments":{"stock":0}}', "wrong_arguments"),
        ('{"final":"canary"}', "incomplete_tools"),
        ('{"final":"ok","final":"ok"}', "invalid_action"),
        (None, "truncated"),
    ],
)
def test_replay_marks_the_bad_step_without_saving_arguments(output, reason, monkeypatch):
    monkeypatch.setattr(scoring, "prompt_ids", lambda *args: [1])

    def lookup(name):
        return dict(name=name, arguments={}, result="canary", description="canary")

    task = dict(
        input="canary", expected="ok", metric="exact_match", calls=[lookup("read"), lookup("count")]
    )

    def check(second):
        answers = iter(['{"tool":"read","arguments":{}}', second, '{"final":"ok"}'])
        return scoring.replay_verdict(task, lambda _: next(answers), None)

    assert check('{"tool":"count","arguments":{}}') == (None, 3)
    assert check(output) == (reason, 2)

    class Replay(Candidates):
        def measure(self, number, *, confirmation):
            measured = super().measure(number, confirmation=confirmation)
            if confirmation and number:
                return replace(measured, failures=(LostCase(position=1, reason=reason, step=2),))
            return measured

    run = optimize(
        Run(plan=plan(metric="replay", method="sft_env")),
        Replay(["1000", "1111"], {0: "100", 1: "011"}),
        lambda _: None,
    )
    details = report(run)
    assert details["diagnosis"]["stage"] == "confirmation"
    assert details["confirmation"]["losses"] == [dict(position=1, step=2, reason=reason)]
    assert "canary" not in json.dumps(details)
    if reason == "wrong_tool":
        assert "tool sequence" in details["diagnosis"]["proposal"]


def test_only_a_preflight_conflict_can_reject_the_start(settings, aws_workspace, monkeypatch):
    drafts, req, _, _ = aws_workspace
    service = Improvements(drafts)
    p = resolve(drafts, req).plan
    payload = Start(
        request=req, approved_run_id=p.run_id, approved_hold_cents=p.aws.hold_cents
    ).model_dump(mode="json")
    root = "/v1/improvements"
    marker = "X-Faraday-Request-Accepted"
    actions = []

    def invoke(route, plan, action):
        actions.append(action)
        if action == "preview":
            return {"state": "ready"}
        raise Conflict("Lost contact")

    monkeypatch.setattr(dispatch, "invoke", invoke)
    with TestClient(
        create_app(settings), headers={"Authorization": "Bearer " + settings.token}
    ) as api:
        with service.lock(aws=True):
            refused = api.post(root, json=payload)
        assert refused.status_code == 409 and refused.headers[marker] == "false"
        assert not actions and not (service.root / p.run_id).exists()
        accepted = api.post(root, json=payload)
        assert accepted.status_code == 202 and marker not in accepted.headers
        assert actions == ["preview", "start"]

        def uncertain(*args):
            raise Conflict("Could not verify the current job")

        monkeypatch.setattr(dispatch, "refresh", uncertain)
        repeated = api.post(root, json=payload)
        assert repeated.status_code == 409 and marker not in repeated.headers
        assert actions == ["preview", "start"]


def test_uncertain_job_then_regression_one_submission_across_api_and_mcp(
    settings, aws_workspace, monkeypatch
):
    drafts, req, profile, file = aws_workspace
    profile["aws"]["job"]["hourly_usd"] = "2.03"
    file.write_text(json.dumps([profile]))
    inputs = resolve(drafts, req)
    p = inputs.plan
    root = Improvements(drafts).root
    directory = root / p.run_id
    approval = Start(request=req, approved_run_id=p.run_id, approved_hold_cents=p.aws.hold_cents)
    n = p.confirmation_count
    result = optimize(
        Run(plan=p),
        Candidates(
            ["0" * p.search_count, "1" * p.search_count],
            {0: "1" + "0" * (n - 1), 1: "0" + "1" * (n - 1)},
        ),
        lambda _: None,
    )
    assert result.state == "kept" and result.confirmation.decision == "regression"
    result.billable_seconds = 120
    actions = []
    replies = iter(
        [
            {"state": "unconfirmed"},
            {"state": "unconfirmed"},
            {"state": "training"},
            {"state": "completed", "result": result.model_dump(mode="json")},
        ]
    )

    def invoke(route, plan, action):
        assert plan == p
        actions.append(action)
        if action == "preview":
            return {"state": "ready"}
        if action == "start":
            raise Conflict("lost worker response")
        return next(replies)

    monkeypatch.setattr(dispatch, "invoke", invoke)
    assert Improvements(drafts).start(approval, True, "canary").phase == "checking"
    # Longer than the old 180-second heuristic. A missing response never means failed.
    (directory / "approval.json").write_text('{"at":"2026-01-02T03:04:05+00:00","actor":"canary"}')
    saved = (directory / "progress.json").read_bytes()
    assert Improvements(drafts).start(approval, True, "canary").status_issue == "aws_unconfirmed"
    app = create_app(settings)

    async def through_mcp(tool, **args):
        op = Operator(
            "http://127.0.0.1", settings.token, "home", transport=httpx.ASGITransport(app=app)
        )
        async with op.http:
            reply = await call(op, tool, args)
            assert not reply.is_error
            return reply.structured_content

    def status():
        return asyncio.run(through_mcp("improvement_status", run_id=p.run_id))

    assert status()["status_issue"] == "aws_unconfirmed"
    assert (directory / "progress.json").read_bytes() == saved
    assert status()["phase"] == "training"
    verified = status()
    assert verified["case_refs"] == [
        dict(stage="confirmation", position=1, case_id=inputs.confirmation[0]["id"])
    ]
    selection = dict(run_id=p.run_id, trial=1, **verified["case_refs"][0])
    inspection = asyncio.run(through_mcp("inspect_improvement_case", **selection))
    assert inspection["case_id"] == inputs.confirmation[0]["id"]
    assert inspection["reference_trial"] == 0 and inspection["steps"] == []
    assert inspection["failure"]["position"] == 1 and inspection["model_requests_made"] == 0
    assert verified["diagnosis"]["spend"]["estimate_usd"] == "0.067667"
    assert verified["diagnosis"]["spend"]["previous_hold_cents"] == 73
    assert verified["diagnosis"]["suggested_change"] == {
        "parameter": "learning_rate",
        "from": 0.0002,
        "to": 0.0001,
    }
    assert "900 seconds" in verified["diagnosis"]["stop_rule"]
    assert "canary" not in json.dumps(verified)
    assert "case_refs" not in read(directory).model_dump()
    assert not verified["artifact_sha256"]
    with TestClient(app, headers={"Authorization": "Bearer " + settings.token}) as client:
        url = "/v1/improvements/" + p.run_id
        case = url + "/case"
        args = {k: v for k, v in selection.items() if k != "run_id"}
        assert {
            **client.get(case, params=args).json(),
            "compute_target": "default",
            "workspace_id": "home",
        } == inspection
        for change in (
            dict(case_id="a" * 64),
            dict(trial=2),
            dict(position=2),
            dict(stage="search"),
        ):
            assert client.get(case, params={**args, **change}).status_code == 409
        assert client.get(case, params={**args, "stage": "test"}).status_code == 422
        response = client.get(url + "?explain=true").json()
        for field in ("case_refs", "diagnosis", "confirmation"):
            assert response[field] == verified[field]
        assert "diagnosis" not in client.get(url).json()
        # A new profile revision must not attach its IDs to a previous trial.
        profile["step_limit"] += 1
        file.write_text(json.dumps([profile]))
        assert "case_refs" not in client.get(url + "?explain=true").json()
        assert client.get(case, params=args).status_code == 409
    assert "case_refs" not in status()
    assert actions == ["preview", "start", "status", "status", "status", "status"]
    assert not (root / "final-tests").exists()


def test_history_is_read_only_and_scoped_to_the_saved_revision(
    aws_workspace, settings, monkeypatch
):
    drafts, req, _, _ = aws_workspace
    service = Improvements(drafts)
    p = resolve(drafts, req).plan

    ids = {}

    def seed(number, **changes):
        modified = p.model_copy(update=dict(min_accuracy_pct=number, **changes))
        run_id = ids[number] = plan_digest(modified)
        directory = service.root / run_id
        directory.mkdir(parents=True)
        write(directory, Run(plan=modified.model_copy(update={"run_id": run_id})))
        (directory / "approval.json").write_text(
            json.dumps({"at": f"2026-10-21T00:00:{number:02d}+00:00", "actor": "canary"})
        )

    for i in range(31):
        seed(i)
    seed(32, draft_digest="b" * 64)
    seed(33, source_id="f" * 64)
    seed(34, draft_id=plan().draft_id)
    (service.root / ("e" * 64)).mkdir()
    monkeypatch.setattr(dispatch, "invoke", lambda *_: pytest.fail("reconciled history on list"))

    async def query():
        op = Operator(
            "http://127.0.0.1",
            settings.token,
            "home",
            transport=httpx.ASGITransport(app=create_app(settings)),
        )
        async with op.http:
            reply = await call(op, "improvement_drafts", dict(draft_id=str(req.draft_id)))
            assert not reply.is_error
            return reply.structured_content["items"][0]

    data = asyncio.run(query())
    assert data["has_older_runs"] and len(data["runs"]) == 30
    assert data["latest_run_id"] == ids[30]
    assert [r["run_id"] for r in data["runs"]] == [ids[i] for i in range(30, 0, -1)]
    assert "canary" not in json.dumps(data)
