"""Workspace boundaries for current, archived, copied and interrupted runs."""

import json
import shutil
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from test_improvement import aws_workspace as aws_workspace
from test_improvement import workspace as workspace

from faraday_compute.api import create_app
from faraday_compute.improvement import dispatch
from faraday_compute.improvement.api import Improvements
from faraday_compute.improvement.contracts import Run
from faraday_compute.improvement.inputs import profiles, resolve
from faraday_compute.improvement.worker import write
from faraday_compute.store import Conflict
from faraday_compute.training_draft_models import TrainingDraftUpdate
from faraday_compute.training_drafts import TrainingDrafts


def seed(workspace):
    drafts, req, _, _ = workspace
    service = Improvements(drafts)
    inputs = resolve(drafts, req)
    plan = inputs.plan
    directory = service.root / plan.run_id
    directory.mkdir(parents=True)
    if plan.aws:
        dispatch.bind(directory, inputs)
    write(directory, Run(plan=plan))
    return service, plan, directory


def test_copied_aws_receipts_are_invisible_before_any_provider_call(
    settings, aws_workspace, monkeypatch
):
    owner, plan, src = seed(aws_workspace)
    other = replace(settings, tenant="another")
    service = Improvements(TrainingDrafts(other))
    monkeypatch.setattr(dispatch, "invoke", lambda *_: pytest.fail("polled another workspace"))
    shutil.copytree(src, service.root / plan.run_id)
    assert owner.receipt(plan.run_id).plan == plan
    with pytest.raises(KeyError):
        service.status(plan.run_id)
    with TestClient(create_app(other), headers={"Authorization": "Bearer " + other.token}) as api:
        url = "/v1/improvements/" + plan.run_id
        absent = api.get("/v1/improvements/" + "f" * 64)
        assert absent.status_code == 404
        for response in (
            api.get(url),
            api.get(url + "/final-test"),
            api.post(url + "/final-test/preview", json={}),
            api.get(
                url + "/case",
                params={"stage": "search", "trial": 1, "position": 1, "case_id": "4" * 64},
            ),
        ):
            assert response.status_code == 404 and response.content == absent.content


def test_latest_and_history_use_current_revision_but_old_run_remains_readable(workspace):
    service, plan, directory = seed(workspace)
    drafts, request, _, _ = workspace
    pointer = service.root / f"{plan.draft_id}.latest"
    pointer.write_text(plan.run_id)
    assert service.catalog(True)["items"][0]["latest_run_id"] == plan.run_id
    old = drafts.get(request.draft_id)
    drafts.update(
        request.draft_id,
        TrainingDraftUpdate(expected_digest=old["digest"], spec={**old["spec"], "max_steps": 2}),
    )
    assert service.catalog(True)["items"][0]["latest_run_id"] is None
    assert service.receipt(plan.run_id).plan == plan
    original = (directory / "progress.json").read_bytes()
    write(directory, Run(plan=plan.model_copy(update={"trials": 2})))
    with pytest.raises(KeyError):
        service.receipt(plan.run_id)
    (directory / "progress.json").write_bytes(original)
    for bad in ("../" + plan.run_id, "../another", "a" * 1000):
        pointer.write_text(bad)
        assert service.latest(old) is None
        with pytest.raises(KeyError):
            service.receipt(bad)


@pytest.mark.parametrize("target", ["run", "root", "progress", "pointer"])
def test_links_do_not_expose_a_receipt_or_pointer(workspace, target):
    service, plan, directory = seed(workspace)
    draft = service.drafts.get(plan.draft_id)
    pointer = service.root / f"{plan.draft_id}.latest"
    pointer.write_text(plan.run_id)
    item = {
        "run": directory,
        "root": service.root,
        "progress": directory / "progress.json",
        "pointer": pointer,
    }[target]
    moved = service.data / "unrelated"
    item.rename(moved)
    item.symlink_to(moved)
    assert service.latest(draft) is None
    if target != "pointer":
        with pytest.raises(KeyError):
            service.status(plan.run_id)
        assert not service.history(draft)["runs"]


def test_aws_recovery_checks_entire_preset_and_rejects_shared_dispatcher(
    aws_workspace, monkeypatch
):
    service, plan, directory = seed(aws_workspace)
    _, _, profile, path = aws_workspace
    monkeypatch.setattr(dispatch, "invoke", lambda *_: pytest.fail("unexpected provider call"))
    route = directory / "route.json"
    saved = json.loads(route.read_text())
    saved["preset"]["trials"] = 2
    route.write_text(json.dumps(saved))
    with pytest.raises(Conflict, match="routing"):
        service.status(plan.run_id)
    path.write_text(json.dumps([profile, {**profile, "tenant": "another"}]))
    for name in (profile["tenant"], "another"):
        with pytest.raises(Conflict, match="profiles"):
            profiles(name)


def test_restored_approval_rejects_same_job_in_another_account(aws_workspace, monkeypatch):
    from faraday_compute.improvement.contracts import Start

    drafts, req, _, path = aws_workspace
    service = Improvements(drafts)
    checked = resolve(drafts, req).plan

    def invoke(route, plan, action):
        return {"state": {"preview": "ready", "start": "submitted", "status": "training"}[action]}

    monkeypatch.setattr(dispatch, "invoke", invoke)
    service.start(
        Start(request=req, approved_run_id=checked.run_id, approved_hold_cents=73), True, "test"
    )
    path.unlink()
    assert service.status(checked.run_id).phase == "training"
    target = service.root / checked.run_id / "route.json"
    target.write_text(target.read_text().replace("123456789012", "123456789013"))
    monkeypatch.setattr(dispatch, "invoke", lambda *_: pytest.fail("reached wrong account"))
    with pytest.raises(Conflict, match="routing"):
        service.status(checked.run_id)
