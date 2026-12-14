import json

import pytest

from faraday_compute.inference import InferenceService
from faraday_compute.inference_economics import inference_economics


@pytest.fixture
def inference(settings):
    service = InferenceService(settings)
    yield service
    service.close()


@pytest.fixture
def session():
    return {
        "id": "a" * 32,
        "compute_estimates": {"serving": {"hourly_usd": "1.408", "seconds": 373.470647}},
        "progress": {
            "endpoint_startup_ms": 293495,
            "evaluation": {
                "model": "managed-" + "a" * 32,
                "errors": 0,
                "evaluation_elapsed_ms": 3571.23,
                "tokens": {"prompt": 252, "completion": 20},
            },
        },
    }


def receipt(db, endpoint, number, tokens=None, status="completed"):
    usage = {"prompt_tokens": tokens, "completion_tokens": 2} if tokens else None
    db.execute(
        "INSERT INTO inference_requests VALUES (?, ?, ?, ?)",
        (str(number), endpoint, status, json.dumps({"usage": usage, "elapsed_ms": 808})),
    )


def test_cost_is_time_based_and_counts_each_batch_token_once(inference, session):
    endpoint = session["progress"]["evaluation"]["model"]
    with inference.store.connection() as db:
        receipt(db, "other", 0, 5000)
        receipt(db, endpoint, 1, 25)
        receipt(db, endpoint, 2, 26)
        costs = inference_economics(db, session)
        assert costs["startup_estimated_usd"] == "0.11478916"
        assert costs["evaluation"]["estimated_usd"] == "0.00139675"
        assert costs["evaluation"]["effective_usd_per_million"] == "5.1351"
        full = costs["session"]
        assert (full["prompt_tokens"], full["completion_tokens"]) == (303, 24)
        assert full["effective_usd_per_million"] == "446.6927"
        assert costs["delivery"] == {
            "requests": 2,
            "completed": 2,
            "estimated_usd_per_1000_completed": "73.03425986",
        }
        for n in range(3, 65):
            receipt(db, endpoint, n, 1)
        assert inference_economics(db, session)["session"]["served_requests"] == 64
        for n, status in enumerate(["completed", "failed", "pending"], start=65):
            receipt(db, endpoint, n, status=status)
            assert "session" not in inference_economics(db, session)


def test_cost_does_not_invent_missing_rates_or_tokens(inference, session):
    with inference.store.connection() as db:
        assert "delivery" not in inference_economics(db, session)
        receipt(db, session["progress"]["evaluation"]["model"], 1, 42)
        del session["compute_estimates"]["serving"]["seconds"]
        assert not {"session", "delivery"} & inference_economics(db, session).keys()
        session["progress"]["evaluation"]["usage_incomplete"] = True
        assert set(inference_economics(db, session)) == {"startup_estimated_usd"}
        del session["compute_estimates"]["serving"]["hourly_usd"]
        assert inference_economics(db, session) is None


def test_request_cost_includes_failed_time_without_counting_failures_or_evals(inference, session):
    endpoint = session["progress"]["evaluation"]["model"]
    session["progress"]["evaluation"]["usage_incomplete"] = True
    with inference.store.connection() as db:
        receipt(db, endpoint, 1, status="failed")
        receipt(db, endpoint, 2, status="unknown")
        costs = inference_economics(db, session)
        assert costs["delivery"]["estimated_usd_per_1000_completed"] is None
        receipt(db, endpoint, 3)
        costs = inference_economics(db, session)
        assert "session" not in costs and "evaluation" not in costs
        assert costs["delivery"] == {
            "requests": 3,
            "completed": 1,
            "estimated_usd_per_1000_completed": "146.06851972",
        }
        receipt(db, endpoint, 4, status="pending")
        assert "delivery" not in inference_economics(db, session)
