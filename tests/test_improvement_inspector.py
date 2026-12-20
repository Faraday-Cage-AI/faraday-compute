"""Two checkpoints, one failed action. Use real scoring and no provider calls."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from test_improvement import Candidates, approved_plan
from test_improvement import workspace as workspace

from faraday_compute.api import create_app
from faraday_compute.improvement import scoring
from faraday_compute.improvement.api import Improvements
from faraday_compute.improvement.contracts import LostCase, Run
from faraday_compute.improvement.inspector import describe_step, public_fixtures
from faraday_compute.improvement.search import optimize
from faraday_compute.improvement.worker import write
from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call
from faraday_compute.store import Conflict
from faraday_compute.training_drafts import TrainingDrafts


def test_two_checkpoints_one_wrong_tool_and_withdrawal(settings, monkeypatch, workspace):
    monkeypatch.setattr(scoring, "prompt_ids", lambda *_: [42])
    private = dict(
        name="canary",
        arguments={"key": "canary"},
        result={"secret": "canary"},
        description="canary",
    )
    first = dict(name="stock", arguments={}, result="full", description="Read status")
    task = dict(
        id="4" * 64, input="canary", expected="canary", metric="exact_match", calls=[first, private]
    )
    evidence = {}
    bad = '{"tool":"stock","arguments":{}}'
    reason, step = scoring.replay_verdict(task, lambda _: bad, None, evidence=evidence)
    assert (reason, step, evidence) == ("wrong_tool", 2, {"selected_call": 1})
    unknown = {}
    scoring.replay_verdict(
        task, lambda _: '{"tool":"canary2","arguments":{}}', None, evidence=unknown
    )
    assert unknown == {"selected_call": 0}
    loss = LostCase(position=1, reason=reason, step=step, **evidence)

    class Replay(Candidates):
        def measure(self, number, *, confirmation):
            result = super().measure(number, confirmation=confirmation)
            return replace(result, failures=(loss,)) if number == 2 else result

    run = optimize(
        Run(
            plan=approved_plan(
                workspace[1], method="sft_env", metric="replay", min_accuracy_pct=90, trials=2
            )
        ),
        Replay(["0000", "1100", "0111"]),
        lambda _: None,
    )
    assert run.history[-1].parent == 1
    folder = Improvements(TrainingDrafts(settings)).root / run.plan.run_id
    folder.mkdir(parents=True)
    write(folder, run)
    assert "canary" not in (folder / "progress.json").read_text()
    data = SimpleNamespace(plan=run.plan, search=[task] * 4)
    monkeypatch.setattr(Improvements, "inputs", lambda *_: data)
    app = create_app(settings)
    params = dict(trial=2, stage="search", position=1, case_id=task["id"])
    path = "/v1/improvements/" + run.plan.run_id + "/case"

    async def inspect():
        op = Operator(
            "http://127.0.0.1", settings.token, "home", transport=httpx.ASGITransport(app=app)
        )
        async with op.http:
            return await call(
                op, "inspect_improvement_case", dict(run_id=run.plan.run_id, **params)
            )

    with TestClient(app, headers={"Authorization": "Bearer " + settings.token}) as api:
        detail = api.get(path, params=params).json()
        assert "canary" not in json.dumps(detail) and "secret" not in json.dumps(detail)
        assert detail["failure"] == loss.model_dump() and "token" not in detail["failure"]
        assert detail["reference_trial"] == 1 and detail["trial"] == 2
        assert detail["reference"]["correct"] == 2 and detail["candidate"]["correct"] == 3
        assert detail["steps"][0]["fixture"] == "stock-full"
        assert detail["steps"][1] == dict(
            step=2, tool=2, arguments=1, result="object", fixture=None
        )
        reply = asyncio.run(inspect())
        assert not reply.is_error and reply.structured_content == {
            **detail,
            "compute_target": "default",
            "workspace_id": "home",
        }

        def withdrawn(*args):
            raise Conflict("withdrawn canary")

        monkeypatch.setattr(Improvements, "inputs", withdrawn)
        blocked = api.get(path, params=params)
        assert blocked.status_code == 409 and "canary" not in blocked.text
        revoked = asyncio.run(inspect())
        assert (
            revoked.is_error
            and not revoked.structured_content
            and "canary" not in revoked.content[0].text
        )


def test_only_exact_public_calls_reveal_fixture_values():
    for i, c in enumerate(public_fixtures()):
        assert describe_step([c], 1).public_fields.startswith(f"id = sample-{i:03d} → ")
        assert describe_step([{**c, "result": "canary"}], 1).fixture is None
        assert describe_step([{**c, "arguments": {"id": "canary"}}], 1).fixture is None


def test_non_replay_losses_cannot_supply_a_freeform_tool_or_a_fake_probability():
    with pytest.raises(ValueError):
        LostCase(position=1, reason="wrong_tool", step=2, selected_call="secret")
    with pytest.raises(ValueError):
        LostCase(position=1, reason="wrong_tool", step=2, token={"index": 1, "probability": 1.001})
    with pytest.raises(ValueError):
        LostCase(position=1, reason="incorrect", step=2, selected_call=3)
