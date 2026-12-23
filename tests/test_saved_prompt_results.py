"""Compare previously reviewed answers across real loopback model endpoints."""

from uuid import uuid4

from test_inference import capture_policy, config
from test_inference import wire as wire
from test_prompt_comparisons import MODELS, PATH, QUESTIONS, approve, client, send, setup, vote

from faraday_compute import source_api
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import ReconcileCharge
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

RESULTS = PATH + "/results"


def complete(api, spec):
    digest = approve(api, spec)
    for index in range(2 * len(spec["prompts"])):
        send(api, spec, digest, index).raise_for_status()


def register_third_model(settings, wire):
    service = InferenceService(settings)
    policy = capture_policy(True)
    policy["consent"]["fields"] = ["input", "output"]
    policy["consent"]["policy"]["allowed_uses"] = ["evaluation"]
    service.register(
        config(
            wire,
            name="third",
            model="variant-2",
            model_revision="new-version",
            trace=policy,
            limits={"max_requests": 10, "max_output_tokens": 128},
        )
    )
    service.close()


def test_results_recheck_the_whole_set_and_only_the_current_reviewers_votes(
    settings, wire, monkeypatch
):
    a = setup(settings, wire)
    register_third_model(settings, wire)
    b = {**a, "run_id": str(uuid4()), "models": ["third", "writer"]}
    body = {"run_ids": [a["run_id"], b["run_id"]]}
    with client(settings) as api:
        actual = InferenceService(settings)

        def scores():
            response = api.post(RESULTS, json=body)
            assert response.status_code == 200, response.text
            assert all(
                text not in response.text
                for text in [*QUESTIONS, "What day works?", "Which date is best?", "My correction"]
            )
            data = response.json()
            assert data["prompts"] == 2 and data["max_tokens"] == 64
            assert data["evidence_kind"] == "synthetic" and data["model_requests_made"] == 0
            assert [item["id"] for item in data["items"]] == body["run_ids"]
            return data["items"]

        complete(api, a)
        digest = approve(api, b)
        assert [i["status"] for i in scores()] == ["needs_review", "incomplete"]
        with actual.store.connection() as db:
            assert db.execute("SELECT count(*) FROM prompt_reply_reviews").fetchone()[0] == 0
        for i in range(4):
            send(api, b, digest, i).raise_for_status()
        history = api.get(PATH).json()["items"]
        assert history[0]["comparison_key"] == history[1]["comparison_key"]

        def review(spec, choice=None):
            return vote(api, spec, choice, models=spec["models"]).raise_for_status().json()

        for index, spec in enumerate((a, b)):
            pair = review(spec)["pair"]
            entry = {"id": pair["id"], "choice": "tie", "criteria": {"tone": "tie"}}
            remaining = review(spec, entry)["pair"]
            assert "models" not in scores()[index]
            review(spec, {"id": remaining["id"], "choice": "neither", "revision": "My correction"})

        left, right = scores()
        assert [i["status"] for i in (left, right)] == ["ready", "ready"]
        assert [r["model"] for r in left["models"]] == MODELS
        assert [r["model"] for r in right["models"]] == b["models"]
        assert right["models"][0]["revision"] == "new-version"
        assert len(right["models"][0]["endpoint_digest"]) == 64
        for item in left["models"] + right["models"]:
            assert item["accepted"] == 1 and item["wins"] == 0
            assert item["recorded_usd"] is None and item["usd_per_accepted"] is None
            assert item["p95_ms"] >= item["p50_ms"] >= 0
            assert item["criteria"]["tone"] == {"met": 1, "rated": 1}

        with monkeypatch.context() as patch:
            patch.setattr(source_api, "review_actor", lambda request: "someone-else")
            for result in scores():
                assert result["status"] == "needs_review" and "models" not in result
        for request in actual.requests():
            actual.budgets.reconcile(
                request["id"],
                ReconcileCharge(
                    charge_usd="0.005",
                    evidence_ref="Synthetic billing fixture",
                    expected_revision=request["budget"]["revision"],
                ),
            )
        assert scores()[0]["models"][0]["usd_per_accepted"] == 0.01
        traces = TraceService(settings)
        with actual.store.connection() as db:
            trace_id = db.execute(
                "SELECT first_trace FROM prompt_reply_reviews WHERE id=?", (pair["id"],)
            ).fetchone()[0]
        trace = traces.get(trace_id)
        traces.revoke(trace_id, TraceRevocation(digest=trace["digest"], reason="consent_withdrawn"))
        left, right = scores()
        assert left["status"] == "ready"
        assert right["status"] == "unavailable" and "models" not in right
        assert len(wire["requests"]) == 8
        actual.close()


def test_compare_refuses_a_different_set_and_invalid_selection(settings, wire):
    a = setup(settings, wire)
    b = {**a, "run_id": str(uuid4()), "prompts": QUESTIONS[::-1]}
    with client(settings) as api:
        approve(api, a)
        approve(api, b)
        history = api.get(PATH).json()["items"]
        assert history[0]["comparison_key"] != history[1]["comparison_key"]
        ids = [a["run_id"], b["run_id"]]
        for selection in [[], ids[:1], ids * 2, [str(uuid4()) for _ in range(6)]]:
            assert api.post(RESULTS, json={"run_ids": selection}).status_code == 422
        assert api.post(RESULTS, json={"run_ids": ids}).status_code == 409
        assert api.post(RESULTS, json={"run_ids": [ids[0], str(uuid4())]}).status_code == 404
        assert not wire["requests"]


def test_identical_prompts_with_different_output_limits_cannot_be_compared(settings, wire):
    a = setup(settings, wire)
    register_third_model(settings, wire)
    b = {**a, "run_id": str(uuid4()), "models": ["helper", "third"]}
    with client(settings) as api:
        approve(api, a)
        offer = api.post(PATH + "/preview", json=b).raise_for_status().json()
        assert offer["max_tokens"] == 65
        api.post(
            PATH,
            json={
                **b,
                "approval_digest": offer["approval_digest"],
                "approve_evaluation_capture": True,
            },
        ).raise_for_status()
        left, right = api.get(PATH).json()["items"]
        assert left["prompt_set"] == right["prompt_set"]
        assert left["comparison_key"] != right["comparison_key"]
        ids = [a["run_id"], b["run_id"]]
        assert api.post(RESULTS, json={"run_ids": ids}).status_code == 409
        assert not wire["requests"]
