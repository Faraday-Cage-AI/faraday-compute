"""Read-only recovery from the original run across the Studio API and account MCP."""

import asyncio

import pytest
from test_base_check import failed_endpoint, start
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import evaluating
from test_mcp_account import OWNER, Edge, read
from test_mcp_account import access as access

from faraday_compute import api
from faraday_compute.mcp.account import Account
from faraday_compute.mcp.training import _checkpoint_recovery
from faraday_compute.store import Conflict


def test_account_follows_a_separate_grade_and_loses_it_with_consent(
    aws_managed, access, monkeypatch
):
    runs, cloud, parent = failed_endpoint(aws_managed)
    settings, sign, *_ = access
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    app = api.create_app(settings)
    scope = {"workspace_id": "home", "compute_target": "default"}

    async def exercise():
        reader = Account(
            settings.studio_origin,
            sign(),
            email=OWNER,
            transport=Edge(app=app),
            read_only=True,
        )
        try:
            await read(reader, "list_workspaces")
            plan = await read(reader, "next_step", goal="runs", run_id=parent, **scope)
            (call,) = plan["calls"]
            assert call["tool"] == "training_status"

            async def status():
                return await read(reader, call["tool"], **call["arguments"])

            first = await status()
            assert first["next_action"] == "review_evaluation"
            assert first["reason"] == "AWS had no GPU for the original evaluation."
            pending = first.pop("checkpoint_recovery")
            assert pending == {
                "state": "review_evaluation",
                "review_model": {"tool": "model_status", "arguments": {"run_id": parent, **scope}},
            }
            assert not cloud.calls
            child = start(runs, parent, "checkpoint")
            without_receipt = await status()
            assert "checkpoint_recovery" not in without_receipt
            assert without_receipt["next_action"] == "inspect_failure"
            assert without_receipt["phase"] == "failed"
            _, endpoint = evaluating(
                aws_managed, monkeypatch, True, prepared=(runs.journal.get(child), None)
            )
            runs.controller.tick(child)
            runs.controller.tick(child)
            cloud.objects.pop(endpoint)
            for _ in range(5):
                runs.controller.tick(child)
            cloud.calls.clear()
            original = await status()
            recovery = original.pop("checkpoint_recovery")
            assert original == {**first, "next_action": "view_recheck"}
            assert original["phase"] == "failed"
            assert not original["evaluation"]
            assert recovery["state"] == "graded"
            assert recovery["evaluation_run_id"] == child
            assert recovery["check_result"] == {
                "tool": "training_status",
                "arguments": {"run_id": child, **scope},
            }
            check = await read(reader, "training_status", **recovery["check_result"]["arguments"])
            assert check["serving_from"] == parent and check["phase"] == "stopped"
            assert "checkpoint_recovery" not in check
            assert recovery["recheck_score"]["total"] == check["evaluation"]["total"]
            assert recovery["recheck_score"]["passed"] == check["evaluation"]["passed"]
            assert recovery["recheck_score"]["gate_passed"] is True
            assert not cloud.calls

            allow = runs.artifact_access
            for blocked in (parent, child):

                def revoked(run, blocked=blocked, **kwargs):
                    if run["id"] == blocked:
                        raise Conflict("consent revoked")
                    return allow(run, **kwargs)

                monkeypatch.setattr(runs, "artifact_access", revoked)
                assert await status() == without_receipt
            assert not cloud.calls
        finally:
            await reader.close()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(parent_run_id="d" * 32),
        lambda r: r.update(evaluation_run_id="c" * 32),
        lambda r: r.update(evaluation_run_id="a" * 32),
        lambda r: r.update(state="review_evaluation"),
        lambda r: r["recheck_score"].update(gate_passed="yes"),
        lambda r: r["recheck_score"].update(passed=True),
        lambda r: r["recheck_score"].update(total=0),
        lambda r: r["recheck_score"].update(max_tokens=0),
    ],
)
def test_recovery_rejects_detached_or_malformed_evidence(edit):
    parent, child = "a" * 32, "b" * 32
    run = {
        "id": parent,
        "phase": "failed",
        "progress": {
            "provider_status": "capacity_unavailable",
            "artifact": {"kind": "causal-lm"},
        },
        "checkpoint_recovery": {
            "state": "graded",
            "parent_run_id": parent,
            "evaluation_run_id": child,
            "recheck_score": {
                "run_id": child,
                "passed": 1,
                "total": 3,
                "gate_passed": False,
                "max_tokens": 32,
            },
        },
    }
    recovery = _checkpoint_recovery(run, "private")
    assert recovery["check_result"]["arguments"] == {"run_id": child, "compute_target": "private"}
    edit(run["checkpoint_recovery"])
    assert not _checkpoint_recovery(run, "private")
