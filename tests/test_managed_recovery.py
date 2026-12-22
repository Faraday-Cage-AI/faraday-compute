"""Managed training step receipts stay private, bound and separate from launches."""

import asyncio
import json
from uuid import uuid4

import pytest
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import staged
from test_workspace_mcp import operator, stdio, tool

from faraday_compute import api
from faraday_compute.managed_recovery import (
    StepChoice,
    list_steps,
    operator_archive,
    verified_checkpoint,
)
from faraday_compute.mcp.operator import Problem
from faraday_compute.mcp.training import RunStatus, training_status
from faraday_compute.store import Conflict
from faraday_compute.training_artifact import TrainingBinding
from faraday_compute.training_recovery import publish


@pytest.fixture
def training_run(aws_managed, tmp_path):
    runs, _, cloud, body = aws_managed
    body = body.model_copy(update={"recipe": body.recipe.model_copy(update={"max_steps": 40})})
    record = staged((*aws_managed[:3], body))
    run = record["id"]
    binding = TrainingBinding.model_validate(record["result"]["training_input"]["binding"])
    archive = operator_archive(runs.settings, binding)
    scope = archive.plan(tmp_path / "worker", every_steps=1)

    def save(step):
        folder = scope.directory / f"checkpoint-{step}"
        folder.mkdir(parents=True)
        for name in (
            "adapter_config.json",
            "adapter_model.safetensors",
            "optimizer.pt",
            "scheduler.pt",
            "rng_state.pth",
        ):
            (folder / name).write_bytes(b"private-fixture-" + name.encode())
        (folder / "trainer_state.json").write_text(
            json.dumps(dict(global_step=step, max_steps=binding.max_steps))
        )
        publish(scope, step, binding, {"torch": "test"})

    cloud.calls.clear()
    return runs, run, archive, save, cloud


def choose(runs, run):
    step = list_steps(runs, run).items[0]
    return StepChoice(step=step.step, review_sha256=step.review_sha256)


def test_step_access_uses_saved_prices_and_keeps_legacy_receipts(training_run):
    from faraday_compute.managed_workflow import budget_version

    runs, run, _, save, _ = training_run
    save(5)
    rates = {
        "region": "us-east-1",
        "reviewed_on": "2026-12-12",
        "training": {"ml.g5.xlarge": "1.1", "ml.g6.xlarge": "1.4"},
        "serving": {"ml.g5.xlarge": "1.2", "ml.g6.xlarge": "1.3"},
    }
    runs.rates = {**rates, "reviewed_on": "2026-12-13"}
    update_record(runs, run, lambda body: body.update(gpu_rates=rates))
    assert choose(runs, run).step == 5
    with runs.store.connection() as db:
        budget = runs.inference.budgets.summary(db, runs.profile.inference_budget)

    def bind(body):
        workflow = body["workflow"]
        request = body["request"]
        workflow["stages"]["budget"] = budget_version(
            budget,
            workflow["limits_usd"],
            request["training_timeout_seconds"],
            request["serving_seconds"],
            gpu_rates=rates,
        )

    update_record(runs, run, bind)
    assert choose(runs, run).step == 5
    update_record(runs, run, lambda body: body.update(gpu_rates=runs.rates))
    with pytest.raises(Conflict):
        choose(runs, run)


def test_only_committed_receipts_are_paged_newest_first(training_run):
    runs, run, _, save, cloud = training_run
    assert "private_steps" not in runs.get(run)
    assert list_steps(runs, run).items == []
    assert list_steps(runs, run, include_storage=True).storage.model_dump() == {
        "count": 0,
        "bytes": 0,
    }
    for i in range(1, 28):
        save(i)
    assert runs.get(run)["private_steps"] is True
    first = list_steps(runs, run)
    assert [x.step for x in first.items] == list(range(27, 2, -1)) and first.next_before == 3
    next_page = list_steps(runs, run, before=first.next_before)
    assert [x.step for x in next_page.items] == [2, 1] and next_page.next_before is None
    assert first.storage is None and next_page.storage is None
    total = sum(item.bytes for item in first.items + next_page.items)
    for before, original in [(None, first), (3, next_page), (1, None)]:
        page = list_steps(runs, run, before, include_storage=True)
        assert page.storage.model_dump() == {"count": 27, "bytes": total}
        assert page.items == (original.items if original else [])
        assert page.next_before == (original.next_before if original else None)
    assert not cloud.calls


def test_storage_scan_refuses_a_corrupt_old_receipt_without_reading_weights(
    training_run, monkeypatch
):
    runs, run, archive, save, cloud = training_run
    for n in range(1, 28):
        save(n)
    (archive.roots[1] / archive.namespace / "step-1" / "step.json").write_bytes(b"bad")
    monkeypatch.setattr(type(archive), "select", lambda *_: pytest.fail("opened optimizer"))
    assert len(list_steps(runs, run).items) == 25
    with pytest.raises(Conflict, match="private training receipts"):
        list_steps(runs, run, include_storage=True)
    assert not cloud.calls


@pytest.mark.parametrize("include_storage", [False, True])
def test_steps_recheck_permission_after_scanning(training_run, monkeypatch, include_storage):
    runs, run, archive, save, cloud = training_run
    save(5)
    original = type(archive).receipts

    def deny(*args, **kwargs):
        raise Conflict("withdrawn")

    def read_then_withdraw(self, **kwargs):
        result = original(self, **kwargs)
        monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
        return result

    monkeypatch.setattr(type(archive), "receipts", read_then_withdraw)
    with pytest.raises(Conflict, match="private training receipts"):
        list_steps(runs, run, include_storage=include_storage)
    assert not cloud.calls


def test_verified_step_handoff_has_no_implicit_restart(training_run, settings, monkeypatch):
    runs, run, archive, save, cloud = training_run
    save(3)
    selection = choose(runs, run)
    save(6)
    before = runs.get(run)
    checked, point = verified_checkpoint(runs, run, selection)
    assert (
        point == archive.select(3)
        and checked.remaining_steps == 37
        and not checked.compute_reserved
    )
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    with operator(settings) as http:
        path = f"/v1/managed-runs/{run}/training-steps"
        response = http.get(path)
        assert response.status_code == 200
        assert [row["step"] for row in response.json()["items"]] == [6, 3]
        assert "storage" not in response.json() and response.json()["next_before"] is None
        sizes = {"count": 2, "bytes": sum(row["bytes"] for row in response.json()["items"])}
        scanned = http.get(path + "?include_storage=true&before=5")
        assert scanned.status_code == 200 and scanned.json()["storage"] == sizes
        assert len(scanned.json()["items"]) == 1
        for private in [
            "private-fixture",
            "optimizer.pt",
            "training-state",
            "binding",
            "contract_sha256",
            str(archive.roots[0]),
        ]:
            assert private not in response.text and private not in scanned.text
        assert (
            http.post(path + "/verify", json={**selection.model_dump(), "step": 6}).status_code
            == 409
        )
        assert (
            http.post(
                path + "/verify", json={**selection.model_dump(), "path": "/tmp/save"}
            ).status_code
            == 422
        )
        assert http.post(path + "/verify", json=selection.model_dump()).json()["step"] == 3

        async def exercise():
            async with stdio(http, settings) as client:
                result = await tool(
                    client, "training_status", run_id=run, include_steps=True, before_step=5
                )
                assert result["training_steps"]["items"][0]["step"] == 3
                assert "storage" not in result["training_steps"]
                for args in [{}, {"before_step": 5}]:
                    summary = await tool(
                        client, "training_status", run_id=run, include_step_storage=True, **args
                    )
                    assert summary["training_steps"]["storage"] == sizes
                check = await tool(
                    client, "training_status", run_id=run, verify_step=selection.model_dump()
                )
                assert (
                    check["verified_step"]["remaining_steps"] == 37
                    and not check["verified_step"]["compute_reserved"]
                )
                assert "private-fixture" not in str(check)

        asyncio.run(exercise())
    assert before == runs.get(run) and not cloud.calls


@pytest.mark.parametrize(
    "mode",
    [
        "bytes",
        "missing",
        "withdrawn",
        "mismatch",
        "budget",
        "changed-terms",
        "swapped",
        "different",
        "denied-after",
    ],
)
def test_recovery_refuses_changed_inputs_and_never_falls_back(training_run, mode, monkeypatch):
    runs, run, archive, save, cloud = training_run
    save(2)
    save(4)
    selection = choose(runs, run)

    def deny(*a, **kw):
        raise Conflict("withdrawn")

    if mode == "bytes":
        (archive.select(4).directory / "optimizer.pt").write_bytes(b"changed")
    elif mode == "missing":
        (archive.select(4).directory / "rng_state.pth").unlink()
    elif mode == "withdrawn":
        monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
    elif mode == "mismatch":
        update_record(runs, run, lambda r: r["request"]["recipe"].update(max_steps=45))
    elif mode == "budget":
        update_record(runs, run, lambda r: r["workflow"]["stages"].update(budget="f" * 64))
        assert "private_steps" not in runs.get(run)
    elif mode == "changed-terms":
        update_record(runs, run, lambda r: r["request"].update(max_training_usd="4"))
    elif mode == "swapped":
        selection = selection.model_copy(update={"step": 2})
    elif mode == "different":
        run = uuid4().hex
    else:
        original = type(archive).select

        def withdraw(self, step):
            checkpoint = original(self, step)
            monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
            return checkpoint

        monkeypatch.setattr(type(archive), "select", withdraw)
    with pytest.raises(Conflict, match="Cannot verify"):
        verified_checkpoint(runs, run, selection)
    assert not cloud.calls


@pytest.mark.parametrize("report", [None, {"count": 1, "bytes": 1}, {"count": 2, "bytes": 4096}])
def test_mcp_refuses_missing_or_inconsistent_save_totals(training_run, report):
    runs, run, _, save, cloud = training_run
    save(2)

    class Operator:
        async def request(self, path):
            if path == f"managed-runs/{args.run_id}":
                return runs.get(run)
            assert path.endswith("/training-steps?include_storage=true")
            page = list_steps(runs, run).model_dump(mode="json")
            return {**page, "storage": report}

    args = RunStatus(run_id=run, include_step_storage=True)
    with pytest.raises(Problem, match="private save total"):
        asyncio.run(training_status(Operator(), args))
    assert not cloud.calls
