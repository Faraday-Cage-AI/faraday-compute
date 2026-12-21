"""Draft launches bind reviewed choices before admission and survive lost replies."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from test_managed_runs import managed as managed

from faraday_compute.api import create_app
from faraday_compute.managed_models import ManagedDraftRunCreate
from faraday_compute.managed_runs import ManagedRuns
from faraday_compute.store import Conflict
from faraday_compute.training_draft_models import (
    TrainingDraftCreate,
    TrainingDraftSpec,
    TrainingDraftUpdate,
)


def saved_draft(runs, request, **changes):
    return runs.drafts.create(
        TrainingDraftCreate(
            spec=TrainingDraftSpec.model_validate(
                {
                    "name": request.name,
                    "source": request.source.model_dump(),
                    "method": request.recipe.method,
                    "model_choice": request.model,
                    "max_steps": 42,
                    **changes,
                }
            )
        )
    )


def launch(draft, **changes):
    return ManagedDraftRunCreate.model_validate(
        {
            "expected_digest": draft["digest"],
            "max_training_usd": "1",
            "max_serving_usd": "1",
            **changes,
        }
    )


def untouched(runs):
    with runs.store.connection() as db:
        for table in (
            "managed_runs",
            "managed_compute_holds",
            "managed_operations",
            "managed_draft_runs",
        ):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0


def test_readiness_is_read_only_and_launch_binds_exact_choices(managed):
    runs, request = managed
    draft = saved_draft(runs, request)
    readiness = runs.draft(draft["id"])
    assert readiness["ready"] and readiness["items"] == []
    untouched(runs)
    run = runs.submit_draft(draft["id"], launch(draft), "reviewer")
    assert run["request"]["name"] == draft["spec"]["name"]
    assert run["request"]["model"] == draft["spec"]["model_choice"]
    assert run["request"]["source"] == draft["spec"]["source"]
    assert run["request"]["recipe"]["max_steps"] == 42
    assert run["learning_draft"] == {k: draft[k] for k in ("id", "digest", "revision")} | {
        "name": draft["spec"]["name"]
    }
    assert runs.draft(draft["id"])["items"] == [run]
    assert runs.drafts.events(draft["id"])[-1]["detail"]["run_id"] == run["id"]
    assert "submission_sha256" not in json.dumps(run)


def test_concurrent_retry_then_edit_and_restart_keeps_one_run_and_original_revision(managed):
    runs, request = managed
    draft = saved_draft(runs, request)
    body = launch(draft)
    with ThreadPoolExecutor(max_workers=4) as pool:
        replies = list(
            pool.map(lambda _: runs.submit_draft(draft["id"], body, "reviewer"), range(4))
        )
    assert all(reply == replies[0] for reply in replies)
    edited = runs.drafts.update(
        draft["id"],
        TrainingDraftUpdate(
            expected_digest=draft["digest"],
            spec=TrainingDraftSpec.model_validate(draft["spec"] | {"max_steps": 99}),
        ),
    )
    restarted = ManagedRuns(runs.settings)
    try:
        assert restarted.submit_draft(draft["id"], body, "reviewer") == replies[0]
        state = restarted.draft(draft["id"])
        assert state["revision"] == edited["revision"] == 2 and not state["ready"]
        assert state["items"][0]["learning_draft"]["revision"] == 1
        assert len(restarted.list()["items"]) == 1
        assert len(restarted.events(replies[0]["id"])) == 1
        assert len(restarted.drafts.events(draft["id"])) == 3
        with pytest.raises(Conflict, match="different choices"):
            restarted.submit_draft(
                draft["id"], launch(draft, id=body.id, max_training_usd="2"), "reviewer"
            )
        with pytest.raises(Conflict, match="different choices"):
            restarted.submit_draft(str(uuid4()), body, "reviewer")
    finally:
        restarted.inference.close()


def test_stale_draft_and_changed_data_never_create_holds(managed):
    runs, request = managed
    draft = saved_draft(runs, request)
    with pytest.raises(Conflict, match="draft changed"):
        runs.submit_draft(draft["id"], launch(draft, expected_digest="f" * 64), "reviewer")
    folder = runs.files.sources._folder("datasets", request.source.id)
    folder.rename(folder.with_name(folder.name + "-unavailable"))
    assert not runs.draft(draft["id"])["ready"]
    with pytest.raises((OSError, KeyError, ValueError)):
        runs.submit_draft(draft["id"], launch(draft), "reviewer")
    untouched(runs)


@pytest.mark.parametrize(
    "choices", [{"source": None}, {"model_choice": None}, {"model_choice": "not-registered"}]
)
def test_missing_or_unregistered_choices_do_not_launch(managed, choices):
    runs, request = managed
    draft = saved_draft(runs, request, **choices)
    assert not runs.draft(draft["id"])["ready"]
    with pytest.raises(Conflict):
        runs.submit_draft(draft["id"], launch(draft), "reviewer")
    untouched(runs)


@pytest.mark.parametrize(
    "override",
    [
        {"name": "replacement"},
        {"source": {"kind": "datasets", "id": "a" * 64}},
        {"model": "other"},
        {"recipe": {"method": "dpo"}},
        {"recipe": {"max_steps": 5}},
        {"worker_image": "arbitrary"},
    ],
)
def test_caller_cannot_override_bound_choices_or_operator_configuration(managed, override):
    runs, request = managed
    draft = saved_draft(runs, request)
    with pytest.raises(ValidationError):
        launch(draft, **override)
    untouched(runs)


def test_bound_recipe_still_enforces_cross_field_validation(managed):
    runs, request = managed
    draft = saved_draft(runs, request)
    body = launch(draft, recipe={"max_length": 16}, evaluation={"max_tokens": 32})
    with pytest.raises(ValidationError, match="sequence length"):
        runs.submit_draft(draft["id"], body, "reviewer")
    untouched(runs)


def test_other_tenant_and_tampered_link_fail_closed(managed):
    runs, request = managed
    draft = saved_draft(runs, request)
    run = runs.submit_draft(draft["id"], launch(draft), "reviewer")
    with pytest.raises(Conflict, match="another tenant"):
        ManagedRuns(replace(runs.settings, tenant="other"))
    from faraday_compute.managed_store import ManagedStore

    other = ManagedStore(runs.store, "other")
    with runs.store.connection() as db:
        assert other.draft_runs(db, draft["id"]) == ([], False)
    with pytest.raises(KeyError):
        other.get(run["id"])
    with runs.store.connection() as db:
        db.execute("UPDATE managed_draft_runs SET draft_revision=99")
    with pytest.raises(Conflict, match="integrity"):
        runs.draft(draft["id"])


def test_route_requires_operator_and_readiness_works_without_compute(settings):
    app = create_app(settings)
    draft = app.state.managed_runs.drafts.create(
        TrainingDraftCreate(spec=TrainingDraftSpec(name="later"))
    )
    path = f"/v1/managed-runs/drafts/{draft['id']}"
    with TestClient(app) as client:
        assert client.get(path).status_code == 401
        assert client.post(path, json=launch(draft).model_dump(mode="json")).status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        response = client.get(path)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        assert response.json()["blockers"] == [
            "Choose reviewed data",
            "Choose a base model",
            "Connect managed compute in Deployment",
        ]
        assert client.post(path, json=launch(draft).model_dump(mode="json")).status_code == 409
        assert client.get("/v1/managed-runs/drafts/" + str(uuid4())).status_code == 404
        untouched(app.state.managed_runs)


@pytest.mark.parametrize(
    "problem", ["project", "capacity", "budget", "controller", "source_snapshot"]
)
def test_readiness_does_not_authorize_admission_after_configuration_drift(managed, problem):
    runs, request = managed
    draft = saved_draft(runs, request)
    assert runs.draft(draft["id"])["ready"]
    if problem == "project":
        runs.profile = runs.profile.model_copy(update={"project": "different"})
    elif problem == "capacity":
        runs.profile = runs.profile.model_copy(update={"max_reserved_usd": Decimal("1")})
    elif problem == "budget":
        with runs.store.connection() as db:
            db.execute("UPDATE inference_budgets SET enabled=0")
    elif problem == "controller":
        runs.controller.accepting = lambda: False
    else:
        original = runs.source
        runs.source = lambda *args: {**original(*args), "name": "changed-source"}
    with pytest.raises(Conflict):
        runs.submit_draft(draft["id"], launch(draft), "reviewer")
    untouched(runs)


def test_workflow_methods_stay_explicitly_blocked(managed):
    from faraday_compute.environment_data import EnvironmentStore
    from faraday_compute.environment_demo import example

    runs, request = managed
    store = EnvironmentStore(runs.settings.data_dir / runs.settings.tenant / "sources")
    spec, content = example(runs.settings.tenant)
    environment = store.build_environment(spec, content)
    draft = saved_draft(
        runs, request, method="sft_env", source={"kind": "environments", "id": environment["id"]}
    )
    state = runs.draft(draft["id"])
    assert not state["ready"]
    assert any("Managed workflow training" in reason for reason in state["blockers"])
    with pytest.raises(Conflict):
        runs.submit_draft(draft["id"], launch(draft), "reviewer")
    untouched(runs)


def test_capture_credential_cannot_read_or_launch_drafts(settings):
    from test_trace_credentials import specification

    from faraday_compute.trace_credentials import TraceCredentials

    app = create_app(settings)
    draft = app.state.managed_runs.drafts.create(
        TrainingDraftCreate(spec=TrainingDraftSpec(name="private"))
    )
    key = TraceCredentials(settings).issue(specification(), "synthetic-test")
    with TestClient(app, headers={"Authorization": "Bearer " + key["token"]}) as client:
        path = "/v1/managed-runs/drafts/" + draft["id"]
        for method, url in (("GET", path), ("POST", path), ("POST", path + "/prepare")):
            response = client.request(method, url, json=launch(draft).model_dump(mode="json"))
            assert response.status_code == 403
            assert draft["id"] not in response.text
        untouched(app.state.managed_runs)
