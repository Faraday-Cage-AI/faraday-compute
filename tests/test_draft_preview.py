"""An operator can rehearse a saved revision, then submit exactly that review once."""

from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_managed_drafts import launch, saved_draft, untouched
from test_managed_sagemaker import aws_managed as aws_managed
from test_workspaces import login

from faraday_compute.api import create_app
from faraday_compute.training_draft_models import TrainingDraftSpec, TrainingDraftUpdate

PROFILE = "X-Faraday-Profile-SHA256"
WORKFLOW = "X-Faraday-Workflow-SHA256"


@pytest.fixture
def review(access, aws_managed, tmp_path):
    fixture, _, _, request = aws_managed
    path = tmp_path / "profile.json"
    path.write_text(fixture.profile.model_dump_json())
    app = create_app(replace(access[0], managed_profile=path, apply_enabled=True))
    runs = app.state.managed_runs
    runs.controller.start = lambda: None
    runs.controller.accepting = lambda: True
    draft = saved_draft(runs, request)
    body = launch(
        draft,
        max_training_usd="2",
        max_serving_usd="2",
        training_timeout_seconds=600,
        serving_seconds=900,
        instance_type="ml.g5.xlarge",
    ).model_dump(mode="json")
    headers = login(access) | {PROFILE: runs.profile_sha256()}
    with TestClient(app, headers=headers) as api:
        yield api, runs, draft, "/v1/managed-runs/drafts/" + draft["id"], body


def test_review_then_submit_with_the_same_id_and_workflow(review):
    api, runs, draft, path, body = review
    assert api.get(path).json()["ready"]
    check = path + "/prepare?include_blocked=true"
    reply = api.post(check, json=body)
    assert reply.status_code == 200, reply.text
    quote = reply.json()
    assert quote["reserved"] is False and "launch_blocked" not in quote
    assert quote["profile_sha256"] == runs.profile_sha256()
    assert quote["learning_draft"] == {k: draft[k] for k in ("id", "revision", "digest")}
    assert quote["compute_hold_usd"] == "4.000000"
    assert quote["request"]["id"] == body["id"]
    assert quote["request"]["recipe"]["max_steps"] == 42
    assert quote["request"]["source"] == draft["spec"]["source"]
    assert quote["request"]["instance_type"] == body["instance_type"]
    assert "expected_digest" not in quote["request"]
    headers = {WORKFLOW: quote["workflow"]["version_sha256"]}
    for wrong in ({WORKFLOW: "bad"}, {WORKFLOW: "a" * 64}, {PROFILE: "f" * 64}):
        assert api.post(check, headers=wrong, json=body).status_code == 409
        assert api.post(path, headers=wrong, json=body).status_code == 409
    assert api.post(check, headers=headers, json=body).json() == quote
    direct = "/v1/managed-runs/prepare"
    assert api.post(direct, headers=headers, json=quote["request"]).status_code == 200
    assert api.post(direct, headers={WORKFLOW: "0" * 64}, json=quote["request"]).status_code == 409
    changed = api.post(path, headers=headers, json=body | {"max_training_usd": "2.01"})
    assert changed.status_code == 409 and "workflow changed" in changed.text
    untouched(runs)
    assert len(runs.drafts.events(draft["id"])) == 1
    started = api.post(path, json=body, headers=headers)
    assert started.status_code == 202, started.text
    run = started.json()
    assert run["workflow"] == quote["workflow"]
    assert run["id"] == body["id"].replace("-", "")
    assert run["learning_draft"]["digest"] == draft["digest"]
    assert api.post(path, json=body, headers=headers).json() == run
    assert api.post(path, json=body, headers={WORKFLOW: "0" * 64}).status_code == 409
    assert api.post(check, json=body).status_code == 409
    assert len(api.get(path).json()["items"]) == 1
    with runs.store.connection() as db:
        rows = db.execute("SELECT run_id, stage, held_micro FROM managed_compute_holds")
        assert sorted(tuple(row) for row in rows) == [
            (run["id"], "serving", 2_000_000),
            (run["id"], "training", 2_000_000),
        ]


def test_draft_preview_rejects_overrides_stale_data_and_reports_limits(review):
    api, runs, draft, path, body = review
    check = path + "/prepare"
    assert api.post(check, json=body | {"model": "other"}).status_code == 422
    assert api.post(check, json=body, headers={PROFILE: "a" * 64}).status_code == 409
    assert api.post(f"/v1/managed-runs/drafts/{uuid4()}/prepare", json=body).status_code == 404
    expensive = body | {"max_training_usd": "5000"}
    assert api.post(check, json=expensive).status_code == 409
    response = api.post(check + "?include_blocked=true", json=expensive)
    assert response.status_code == 200, response.text
    blocked = response.json()
    assert blocked["launch_blockers"] and blocked["reserved"] is False
    assert api.post(path, json=expensive).status_code == 409
    assert api.post(check, json=body).status_code == 200
    runs.drafts.update(
        draft["id"],
        TrainingDraftUpdate(
            expected_digest=draft["digest"],
            spec=TrainingDraftSpec.model_validate(draft["spec"] | {"max_steps": 99}),
        ),
    )
    for route in (check, path):
        stale = api.post(route, json=body)
        assert stale.status_code == 409 and "draft changed" in stale.text
    untouched(runs)
