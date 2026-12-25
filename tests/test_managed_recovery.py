"""Managed training step receipts stay private, bound and separate from launches."""

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_checkpoint_comparison import update_record
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import staged
from test_workspace_mcp import operator, stdio, tool

from faraday_compute import api
from faraday_compute.managed_recovery import (
    StepChoice,
    StepCleanupRequest,
    list_steps,
    operator_archive,
    preview_step_cleanup,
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

    def save(step, *, scaler=False):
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
        if scaler:
            (folder / "scaler.pt").write_bytes(b"scaled")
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


def stopped(training_run):
    runs, run, _, _, cloud = training_run
    runs.stop(run, "test")
    for _ in range(4):
        runs.controller.tick(run)
    record = runs.journal.get(run)
    assert record["phase"] == "stopped" and record["result"]["cleanup_complete"]
    cloud.calls.clear()


def test_cleanup_review_in_http_and_stdio_protects_running_and_latest(
    training_run, settings, monkeypatch
):
    runs, run, archive, save, cloud = training_run
    for step in (3, 5, 6, 9):
        save(step, scaler=step == 5)
    monkeypatch.setattr(api, "ManagedRuns", lambda *args: runs)
    monkeypatch.setattr(api, "ManagedController", lambda *args: runs.controller)
    monkeypatch.setattr(runs.controller, "start", lambda: None)
    monkeypatch.setattr(runs.controller, "close", lambda: None)
    path = f"/v1/managed-runs/{run}/training-steps/cleanup-preview"
    request = {"saved_before": "2099-01-01", "keep_latest": 2, "keep_steps": [3]}
    with operator(settings) as http:
        active = http.post(path, json=request)
        assert active.status_code == 200
        assert active.json()["eligible"] == {"count": 0, "bytes": 0}
        assert all(item["reason"] == "active" for item in active.json()["items"])
        assert not cloud.calls
        stopped(training_run)
        before = runs.journal.get(run)
        previous = {**request, "review_sha256": active.json()["review_sha256"]}
        assert http.post(path, json=previous).status_code == 409
        for invalid in [
            {"confirm": True},
            {"keep_latest": 0},
            {"keep_steps": [3, 3]},
            {"saved_before": "2026-02-29"},
            {"keep_steps": [True]},
            {"before_step": 3},
        ]:
            assert http.post(path, json={**request, **invalid}).status_code == 422
        assert http.post(path, json={**request, "keep_steps": [8]}).status_code == 409
        result = http.post(path, json=request)
        assert result.status_code == 200
        data = result.json()
        assert data["run_id"] == run and data["preview_only"] and data["compute_reserved"] is False
        assert (
            data["verified_latest"]["step"] == 9
            and data["verified_latest"]["remaining_steps"] == 31
        )
        assert data["eligible"] == {"count": 1, "bytes": archive.receipt(5).bytes}
        assert data["total"] == {"count": 4, "bytes": sum(x.bytes for x in archive.steps())}
        assert [item["reason"] for item in data["items"]] == [
            "latest",
            "latest",
            "eligible",
            "selected",
        ]
        assert "scaler.pt" not in data["items"][0]["files"]
        assert "scaler.pt" in data["items"][2]["files"]
        assert "optimizer.pt" in data["items"][2]["files"]
        for private in [
            "private-fixture",
            "training-state",
            "binding",
            "contract_sha256",
            str(archive.roots[0]),
        ]:
            assert private not in result.text

        async def exercise():
            async with stdio(http, settings) as client:
                response = await tool(
                    client,
                    "training_status",
                    run_id=run,
                    preview_step_cleanup={**request, "review_sha256": data["review_sha256"]},
                )
                preview = response["step_cleanup_preview"]
                assert preview["review_sha256"] == data["review_sha256"]
                assert preview["items"] == data["items"] and preview["eligible"] == data["eligible"]

        asyncio.run(exercise())
        assert not cloud.calls and before == runs.journal.get(run)
        for step in (3, 5, 6, 9):
            assert archive.select(step).step == step


def test_cleanup_review_is_pinned_across_pages_and_midnight_utc(training_run):
    runs, run, archive, save, cloud = training_run
    for n in range(1, 28):
        save(n)
    stopped(training_run)
    for step, saved_at in [(1, "2026-12-10T00:59:59+01:00"), (2, "2026-12-09T19:00:00-05:00")]:
        file = archive.roots[1] / archive.namespace / f"step-{step}" / "step.json"
        file.write_text(json.dumps({**json.loads(file.read_text()), "saved_at": saved_at}))
    request = StepCleanupRequest(saved_before="2026-12-10", keep_steps=[5])
    first = preview_step_cleanup(runs, run, request)
    assert first.offset == 0 and first.next_before == 3 and first.total.count == 27
    assert first.eligible.bytes == sum(
        s.bytes
        for s in archive.steps()
        if s.step not in (27, 5) and s.saved_at < datetime(2026, 12, 10, tzinfo=UTC)
    )
    follow = StepCleanupRequest(
        **{
            **request.model_dump(),
            "before_step": first.next_before,
            "review_sha256": first.review_sha256,
        }
    )
    second = preview_step_cleanup(runs, run, follow)
    assert second.offset == 25
    assert [(row.step, row.reason) for row in second.items] == [(2, "recent"), (1, "eligible")]
    assert (
        second.total == first.total
        and second.eligible == first.eligible
        and second.next_before is None
    )
    for change in [
        {"keep_steps": []},
        {"keep_latest": 2},
        {"before_step": 5},
        {"saved_before": "2099-01-01"},
    ]:
        with pytest.raises(Conflict):
            preview_step_cleanup(runs, run, follow.model_copy(update=change))
    save(28)
    with pytest.raises(Conflict):
        preview_step_cleanup(runs, run, follow)
    assert not cloud.calls


@pytest.mark.parametrize("change", ["new", "source", "missing", "unknown", "tampered", "cleanup"])
def test_cleanup_review_fails_closed_when_saves_or_permissions_change(
    training_run, monkeypatch, change
):
    runs, run, archive, save, cloud = training_run
    save(1)
    save(2)
    stopped(training_run)
    request = StepCleanupRequest(saved_before="2099-01-01")
    checked = preview_step_cleanup(runs, run, request)
    original = type(archive).select

    def changed(self, step):
        point = original(self, step)
        if change == "new":
            save(4)
        if change == "source":

            def deny(*args, **kwargs):
                raise Conflict("withdrawn")

            monkeypatch.setattr(runs.drafts.eligibility, "require", deny)
        return point

    if change == "missing":
        (archive.select(1).directory / "scheduler.pt").unlink()
    elif change == "unknown":
        (archive.select(1).directory / "private-label").write_bytes(b"unknown")
    elif change == "tampered":
        file = archive.select(2).directory / "optimizer.pt"
        file.write_bytes(b"X" * file.stat().st_size)
    elif change == "cleanup":
        update_record(runs, run, lambda body: body["result"].update(cleanup_complete=False))
        assert preview_step_cleanup(runs, run, request).eligible.count == 0
    monkeypatch.setattr(type(archive), "select", changed)
    with pytest.raises(Conflict):
        preview_step_cleanup(
            runs, run, request.model_copy(update={"review_sha256": checked.review_sha256})
        )
    assert not cloud.calls


def test_cleanup_mcp_rejects_wrong_review_and_conflicting_checks(training_run):
    runs, run, _, save, cloud = training_run
    save(2)
    request = StepCleanupRequest(saved_before="2099-01-01")
    preview = preview_step_cleanup(runs, run, request)
    args = RunStatus(run_id=run, preview_step_cleanup=request)

    class Operator:
        async def request(self, path, body=None):
            if body is None:
                return runs.get(run)
            assert path.endswith("/training-steps/cleanup-preview")
            assert body == request.model_dump()
            return {**preview.model_dump(), "request": {**body, "keep_latest": 2}}

    with pytest.raises(Problem, match="selection"):
        asyncio.run(training_status(Operator(), args))
    with pytest.raises(Problem, match="separately"):
        asyncio.run(training_status(None, args.model_copy(update={"verify_aws_usage": True})))
    assert not cloud.calls
