"""Uploaded tasks can use two evaluation-only endpoints without broadening capture."""

import asyncio
from uuid import uuid4

import pytest
from test_environment_runs import finished
from test_inference import config
from test_inference import wire as wire
from test_reviewed_uploads import upload
from test_source_api import client_for
from test_workspace_mcp import approval, operator, refused, stdio, tool

from faraday_compute.dataset_environment import from_dataset
from faraday_compute.environment_checks import ComparisonBlocked
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.environment_service import EnvironmentService
from faraday_compute.reviewed_uploads import ReviewedUpload, build_reviewed
from faraday_compute.workflow_evaluation_models import WorkflowFinalComparison

MODELS = ["first", "second"]
SPEC = {
    "models": MODELS,
    "protocol": "direct_answer",
    "blind_review": True,
    "max_cases": 2,
    "max_requests": 4,
}


def register(service, wire, name, **changes):
    data = upload()
    policy = {
        "project": data["project"],
        "workflow": "reply-review",
        "source_kind": "inference",
        "source_ref": "synthetic:reply-review",
        "evidence_kind": "synthetic",
        "consent": {
            "policy": {
                "tenant": service.tenant,
                "project": data["project"],
                "principals": data["principals"],
                "approved_by": data["approved_by"],
                "rights_ref": data["rights_ref"],
                "allowed_uses": ["evaluation"],
                **changes,
            },
            "fields": ["input", "output"],
            "retention_days": 1,
            "redaction_ref": "Synthetic fixtures",
        },
    }
    service.inference.register(
        config(wire, name=name, model=name, model_revision=name + "-v1", trace=policy)
    )


@pytest.fixture
def dataset(settings, wire):
    service = EnvironmentService(settings)
    try:
        body = {**upload(), "evidence_kind": "synthetic"}
        for row in body["rows"]:
            row["answer"] = f"Private reference {row['row']}"
        _, saved = build_reviewed(ReviewedUpload.model_validate(body), settings, service.artifacts)
        register(service, wire, "first")
        register(service, wire, "second")
        yield service, saved["id"]
    finally:
        service.inference.close()


def test_upload_review_to_blind_votes_only_sends_development_inputs(dataset, wire):
    service, identifier = dataset
    url = f"/v1/data/datasets/{identifier}/benchmark-plan"
    with client_for(service.settings) as api:
        check = api.post(f"/v1/data/datasets/{identifier}/eval-check").raise_for_status().json()
        body = {
            "approve_retained_copy": True,
            "expected_dev_sha256": check["dev_sha256"],
            "benchmark": SPEC,
        }
        assert api.post(url, json={**body, "expected_dev_sha256": "0" * 64}).status_code == 409
        preview = api.post(url, json=body).raise_for_status().json()
        plan = preview["plan"]
        env = preview["environment_id"]
        assert not wire["requests"] and not plan["blockers"]
        assert plan["dataset_id"] == identifier
        assert plan["spec"]["blind_review"] and plan["maximum_model_requests"] == 4
        assert all(c["mode"] == "content" for c in plan["capture_contracts"].values())
        original = service.artifacts.load("environments", env)["policy"]
        assert original["allowed_uses"] == ["evaluation", "training"]
        dev = {task["input"] for task in service.artifacts.tasks(env, "dev")}
        wire["responder"] = lambda request: {
            "choices": [{"message": {"content": "Thanks for checking."}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }
        run_id = str(uuid4())
        response = api.post(
            f"/v1/environments/{env}/runs",
            json={**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]},
            headers={"Idempotency-Key": run_id},
        )
        assert response.status_code == 202, response.text
        assert finished(service, run_id)["status"] == "completed"
    with client_for(service.settings) as api:
        path = f"/v1/environments/reports/{run_id}/reply-review"
        review = api.post(path, json={"models": MODELS}).raise_for_status().json()
        assert review["total"] == 2 and review["excluded"] == 0
        for _ in range(2):
            pair = review["pair"]
            assert pair["prompt"] in dev and "summary" not in review
            assert set(pair) == {"prompt", "id", "a", "b"}
            review = (
                api.post(path, json={"models": MODELS, "vote": {"id": pair["id"], "choice": "tie"}})
                .raise_for_status()
                .json()
            )
        assert review["summary"]["ties"] == 2
        assert review["model_requests_made"] == 0
    assert len(wire["requests"]) == 4
    sent = {model: set() for model in MODELS}
    for _, request, _ in wire["requests"]:
        (message,) = request["messages"]
        assert message["role"] == "user" and message["content"] in dev
        sent[request["model"]].add(message["content"])
    assert len(sent["first"]) == 2 and sent["first"] == sent["second"]


def test_review_checks_permissions_before_holds_and_preserves_normal_comparisons(dataset, wire):
    service, identifier = dataset

    env = from_dataset(service, identifier)["id"]
    spec = EnvironmentBenchmark.model_validate(SPEC)
    assert not service.plan(env, spec)["issues"]
    normal = service.plan(env, spec.model_copy(update={"blind_review": False}))
    assert "blind_review" not in normal["spec"]
    assert normal["issues"][0]["code"] == "capture_policy_mismatch"
    for name, change in [
        ("access", {"principals": ["other"]}),
        ("approver", {"approved_by": "other"}),
        ("rights", {"rights_ref": "Other approval"}),
        ("extra", {"allowed_uses": ["reference", "training", "evaluation"]}),
        ("training", {"allowed_uses": ["training"]}),
        ("disabled", None),
    ]:
        if change is None:
            service.inference.register(config(wire, name=name))
        else:
            register(service, wire, name, **change)
        blocked = spec.model_copy(update={"models": ["first", name]})
        plan = service.plan(env, blocked)
        assert plan["issues"][0]["code"] == "reply_capture_required"
        assert plan["blockers"]
        with pytest.raises(ComparisonBlocked):
            service.run(env, blocked)
    assert not wire["requests"] and not service.inference.requests()
    assert service.inference.budgets.get("fixture-budget")["held_usd"] == "0.000000"


@pytest.mark.parametrize(
    "change",
    [
        {"split": "test"},
        {"models": ["first"]},
        {"models": ["first", "first"]},
        {"models": [*MODELS, "third"]},
        {"protocol": "json_actions"},
        {"prompt_search": True},
        {"evaluation_policy_id": uuid4()},
        {"warmup_cases": 1},
        {"repetitions": 2},
        {"blind_review": "false"},
    ],
)
def test_review_never_opens_final_tests_or_changes_the_prompts(change):
    with pytest.raises(ValueError):
        EnvironmentBenchmark.model_validate({**SPEC, **change})


def test_ordinary_approvals_and_frozen_rule_digests_keep_the_original_shape():
    for cls in (EnvironmentBenchmark, WorkflowFinalComparison):
        assert "blind_review" not in cls(models=MODELS).model_dump(mode="json")


def test_stdio_review_honors_the_quote_and_leaves_voting_in_studio(dataset, wire):
    service, identifier = dataset
    env = from_dataset(service, identifier)["id"]

    async def exercise(api):
        async with stdio(api, service.settings) as client:
            plan = await tool(client, "plan_benchmark", environment_id=env, **SPEC)
            assert plan["spec"]["blind_review"] and plan["total_hold_usd"] == "0.040000"
            await refused(client, "start_benchmark", **approval(plan, max_hold_usd="0.03"))
            assert not wire["requests"]
            result = await tool(client, "start_benchmark", **approval(plan))
            assert result["id"] == plan["run_id"] and result["blind_review"]
            assert finished(service, result["id"])["status"] == "completed"
            status = await tool(client, "benchmark_status", run_id=result["id"])
            assert status["blind_review"] and not status["active"]
            assert "private-answer-canary" not in str(status)
            assert "Private reference" not in str(status)
            assert len(wire["requests"]) == 4

    with operator(service.settings) as api:
        asyncio.run(exercise(api))
