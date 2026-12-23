import json
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_environments import benchmark as benchmark
from test_environments import environment as environment
from test_trace_environments import build_request
from test_trace_environments import inbox as inbox
from test_traces import withdraw
from test_training_drafts import choice, planning

from faraday_compute.api import create_app
from faraday_compute.environment_activity import EnvironmentActivity
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.training_draft_models import TrainingDraftCreate, TrainingDraftUpdate
from faraday_compute.training_drafts import TrainingDrafts


def save_draft(drafts, manifest, **changes):
    return drafts.create(TrainingDraftCreate(spec=choice({"environments": manifest}, **changes)))


def test_exact_source_reports_drafts_and_earlier_plans_survive_reopen(
    benchmark, service, training, driver
):
    env, manifest, calls, _ = benchmark
    drafts = TrainingDrafts(service.settings, service)
    draft = save_draft(drafts, manifest)
    plan = drafts.plan(draft["id"], planning(draft, training))
    service.approve(plan["id"], plan["digest"])
    report = env.run(
        manifest["id"],
        EnvironmentBenchmark(models=["baseline"], max_cases=1, protocol="json_actions"),
    )
    updated = drafts.update(
        draft["id"],
        TrainingDraftUpdate(
            expected_digest=draft["digest"], spec=choice({"environments": manifest}, max_steps=25)
        ),
    )
    activity = EnvironmentActivity(
        EnvironmentService(service.settings), TrainingDrafts(service.settings)
    )
    before = len(calls)
    for _ in range(2):
        result = activity.get(manifest["id"])
        assert [r["id"] for r in result["comparisons"]["items"]] == [report["id"]]
        assert result["comparisons"]["items"][0]["summary"][0]["passed"] == 1
        assert result["drafts"]["items"][0]["revision"] == updated["revision"] == 2
        assert result["drafts"]["items"][0]["plan_id"] is None
        assert result["plans"]["items"][0]["draft_revision"] == 1
        assert result["plans"]["items"][0]["status"] == "approved"
        assert result["compute"]["live_status_checked"] is False
        assert result["source_eligibility"]["usable"]
    assert len(calls) == before and driver.applies == driver.deletes == 0
    assert len(service.store.events(plan["id"])) == 2
    assert "messages" not in json.dumps(result)


def test_source_filter_precedes_limits_and_does_not_match_names(environment, service, training):
    env, manifest, spec, content = environment
    drafts = TrainingDrafts(service.settings, service)
    first = save_draft(drafts, manifest)
    first_plan = drafts.plan(first["id"], planning(first, training))
    other = env.create(spec.model_copy(update={"source_ref": "different-version"}), content)
    # Same display names are intentionally not identity. More than the global list
    # limit of unrelated records must not hide this version's existing work.
    for _ in range(201):
        save_draft(drafts, other)
    result = EnvironmentActivity(env, drafts).get(manifest["id"])
    assert [r["id"] for r in result["drafts"]["items"]] == [first["id"]]
    assert [r["id"] for r in result["plans"]["items"]] == [first_plan["id"]]
    assert not result["drafts"]["truncated"]
    newer = drafts.update(
        first["id"],
        TrainingDraftUpdate(expected_digest=first["digest"], spec=choice({"environments": other})),
    )
    result = EnvironmentActivity(env, drafts).get(manifest["id"])
    assert not result["drafts"]["items"]
    assert result["plans"]["items"][0]["id"] == first_plan["id"]
    assert newer["source"]["id"] == other["id"]


def test_recent_limit_is_explicit(environment, service):
    env, manifest, _, _ = environment
    drafts = TrainingDrafts(service.settings, service)
    saved = [save_draft(drafts, manifest) for _ in range(51)]
    result = EnvironmentActivity(env, drafts).get(manifest["id"])["drafts"]
    assert result["truncated"] and len(result["items"]) == 50
    assert result["items"][0]["id"] == saved[-1]["id"]


@pytest.mark.parametrize("kind", ["draft", "plan", "comparison", "unparseable"])
def test_partial_corruption_is_visible_without_echoing_private_content(
    environment, service, training, kind
):
    env, manifest, _, _ = environment
    drafts = TrainingDrafts(service.settings, service)
    draft = save_draft(drafts, manifest)
    plan = drafts.plan(draft["id"], planning(draft, training))
    with service.store.connection() as db:
        if kind == "draft":
            body = dict(draft, digest="bad", canary="private-canary")
            db.execute(
                "UPDATE training_drafts SET body=? WHERE id=?", (json.dumps(body), draft["id"])
            )
            category = "drafts"
        elif kind == "plan":
            body = dict(plan, digest="private-canary")
            db.execute("UPDATE plans SET body=? WHERE id=?", (json.dumps(body), plan["id"]))
            category = "plans"
        else:
            body = (
                json.dumps(
                    {"plan": {"environment_id": manifest["id"]}, "private": "private-canary"}
                )
                if kind == "comparison"
                else "private-canary"
            )
            db.execute("INSERT INTO environment_benchmarks VALUES(?,?)", (str(uuid4()), body))
            category = "comparisons"
    result = EnvironmentActivity(env, drafts).get(manifest["id"])
    assert result[category]["errors"] or result[category]["unreadable_records"]
    assert "private-canary" not in json.dumps(result)


def test_withdrawal_is_current_and_does_not_erase_historical_work(
    inbox, settings, service, training
):
    traces, builder, records, selection = inbox
    manifest = builder.build(build_request(selection, builder.preview(selection)))
    env = EnvironmentService(settings)
    drafts = TrainingDrafts(settings, service)
    draft = save_draft(drafts, manifest)
    plan = drafts.plan(draft["id"], planning(draft, training))
    traces.revoke(records[0]["id"], withdraw(records[0]))
    result = EnvironmentActivity(env, drafts).get(manifest["id"])
    assert result["source_eligibility"]["usable"] is False
    assert "withdrawn" in result["drafts"]["items"][0]["missing"][0]
    assert result["plans"]["items"][0]["id"] == plan["id"]
    assert result["plans"]["items"][0]["status"] == "draft"


def test_api_is_authenticated_read_only_and_exposes_no_source_payload(
    environment, service, monkeypatch
):
    env, manifest, _, _ = environment
    settings = replace(service.settings, context="")
    client = TestClient(create_app(settings, service))
    route = f"/v1/environments/{manifest['id']}/activity"
    assert client.get(route).status_code == 401
    monkeypatch.setattr(
        service.driver, "observe", lambda *_: pytest.fail("Unexpected cluster read")
    )
    with service.store.connection() as db:
        before = list(db.iterdump())
    for _ in range(2):
        response = client.get(route, headers={"Authorization": f"Bearer {settings.token}"})
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["comparisons"]["items"] == []
        assert not any(
            key in json.dumps(response.json()) for key in ['"tasks"', '"messages"', '"content"']
        )
    with service.store.connection() as db:
        assert list(db.iterdump()) == before


def test_missing_environment_and_unavailable_collection_are_distinct(environment, service):
    env, manifest, _, _ = environment
    activity = EnvironmentActivity(env, TrainingDrafts(service.settings, service))
    with pytest.raises(FileNotFoundError):
        activity.get("a" * 64)
    with service.store.connection() as db:
        # Simulate a missing collection while preserving foreign keys from saved reviews.
        db.execute("ALTER TABLE environment_benchmarks RENAME TO unavailable_benchmarks")
    result = activity.get(manifest["id"])
    assert result["comparisons"]["unavailable"]
    assert not result["drafts"].get("unavailable")


def test_application_credentials_cannot_read_operator_workflow(benchmark, settings):
    from test_trace_credentials import specification

    from faraday_compute.inference_credentials import InferenceCredentialSpec
    from faraday_compute.trace_credentials import TraceCredentials

    env, manifest, calls, _ = benchmark
    endpoint = env.inference.endpoint("baseline")
    inference_key = env.inference.credentials.issue(
        InferenceCredentialSpec.model_validate(
            {
                "request_id": str(uuid4()),
                "name": "workflow-app",
                "project": "workflow",
                "models": [
                    {
                        "endpoint": "baseline",
                        "digest": endpoint["digest"],
                        "budget_digest": endpoint["budget"]["digest"],
                    }
                ],
                "approval_ref": "Synthetic only",
                "max_usd": "1.00",
            }
        ),
        "local-test",
    )
    trace_key = TraceCredentials(settings).issue(specification(), "local-test")
    client = TestClient(create_app(settings))
    route = f"/v1/environments/{manifest['id']}/activity"
    for key in (inference_key, trace_key):
        response = client.get(route, headers={"Authorization": f"Bearer {key['token']}"})
        assert response.status_code == 403
        assert manifest["id"] not in response.text
    assert calls == []
