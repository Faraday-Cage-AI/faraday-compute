import json

import pytest

from faraday_compute.inference import InferenceService
from faraday_compute.inference_economics import inference_economics
from faraday_compute.mcp.training import status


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


@pytest.mark.parametrize("provider", ["azure", "gcp", "kubernetes"])
def test_checkpoint_cost_uses_customer_cluster_timing_without_request_history(session, provider):
    from faraday_compute.managed_runs import compute_estimates

    serving = compute_estimates(
        {
            "customer_compute": {"provider": provider},
            "updated_at": "2026-12-21T01:00:00Z",
            "result": {
                "cleanup_complete": True,
                "serving_usage": {
                    "basis": "kubernetes_job",
                    "created_at": "2026-12-21T00:00:00Z",
                    "ready_at": "2026-12-21T00:00:30Z",
                    "hourly_usd": "1.20",
                },
            },
        }
    )
    session["compute_estimates"] = serving
    del session["progress"]["endpoint_startup_ms"]
    session["progress"]["evaluation"].update(
        total=4, passed=2, errors=1, evaluation_elapsed_ms=6000
    )
    # No request database. Six seconds of evaluation plus thirty seconds of
    # startup cost $0.012 across two successes, regardless of later idle time.
    graded = inference_economics(None, session, evaluation_only=True)["graded"]
    assert graded["usd_per_1000_passed"] == "1.00000000"
    assert graded["usd_per_1000_passed_with_startup"] == "6.00000000"


def test_graded_cost_uses_passed_cases_and_includes_failed_time(inference, session):
    evaluation = session["progress"]["evaluation"]
    evaluation.update(total=4, passed=2, errors=1, model_requests=12, usage_incomplete=True)
    with inference.store.connection() as db:
        receipt(db, evaluation["model"], 1, 300)
        costs = inference_economics(db, session)
        assert "evaluation" not in costs
        assert costs["graded"] == {
            "total": 4,
            "passed": 2,
            "errors": 1,
            "estimated_usd": "0.00139675",
            "usd_per_1000_passed": "0.69837387",
            "usd_per_1000_passed_with_startup": "58.09295164",
        }
        # Before cleanup only the timed evaluation and recorded startup are known.
        del session["compute_estimates"]["serving"]["seconds"]
        del session["progress"]["endpoint_startup_ms"]
        current = inference_economics(db, session)["graded"]
        assert current["usd_per_1000_passed"] == "0.69837387"
        assert current["usd_per_1000_passed_with_startup"] is None
        session["progress"]["endpoint_startup_ms"] = 0
        current = inference_economics(db, session)["graded"]
        assert current["usd_per_1000_passed_with_startup"] == "0.69837387"
        evaluation["passed"] = 0
        zero = inference_economics(db, session)["graded"]
        assert zero["estimated_usd"] == "0.00139675"
        assert zero["usd_per_1000_passed"] is None
        assert zero["usd_per_1000_passed_with_startup"] is None


@pytest.mark.parametrize(
    "patch",
    [
        {"passed": True},
        {"passed": -1},
        {"passed": 2, "errors": 1},
        {"total": 0},
        {"evaluation_elapsed_ms": 0},
        {"evaluation_elapsed_ms": float("nan")},
        {"evaluation_elapsed_ms": False},
    ],
)
def test_no_graded_rate_from_inconsistent_measurements(inference, session, patch):
    session["progress"]["evaluation"].update({"total": 2, "passed": 1, **patch})
    with inference.store.connection() as db:
        assert "graded" not in inference_economics(db, session)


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


@pytest.fixture
def published(session):
    model = session["progress"]["evaluation"]["model"]
    session["progress"]["endpoint"] = {"model": model}
    session["request"] = {"recipe": {"method": "sft"}}
    session["updated_at"] = "2026-12-01T00:10:00+00:00"
    session["compute_estimates"]["serving"] = {"hourly_usd": "3.60", "seconds": 600}
    return session


def request(db, run, start, finish, status="completed", lane=None):
    db.execute(
        "INSERT INTO inference_requests VALUES (?, ?, ?, ?)",
        (
            start,
            run["progress"]["endpoint"]["model"],
            status,
            json.dumps(
                {
                    "usage": {"prompt_tokens": 30, "completion_tokens": 20},
                    "started_at": "2026-12-01T" + start,
                    "finished_at": "2026-12-01T" + finish,
                    "rollout_lane": lane,
                    "batch_id": "private",
                    "budget_snapshot": {"name": "private"},
                }
            ),
        ),
    )


def test_price_only_delivered_traffic_once_even_with_overlap_and_failures(inference, published):
    with inference.store.connection() as db:
        request(db, published, "00:02:00Z", "00:02:10Z")
        request(db, published, "00:02:05Z", "00:02:20Z", lane="candidate")
        request(db, published, "00:02:20Z", "00:02:25Z", "failed")
        request(db, published, "00:03:00Z", "00:06:20Z", lane="shadow")
        cost = inference_economics(db, published)
        assert "session" not in cost
        assert cost["traffic"] == {
            "requests": 3,
            "completed": 2,
            "shadow_requests": 1,
            "basis": "estimated",
            "session_seconds": 600,
            "request_seconds": 25,
            "prompt_tokens": 60,
            "completion_tokens": 40,
            "session_usd": "0.60000000",
            "usd_per_1000_completed": "300.00000000",
            "usd_per_million": "6000.0000",
            "request_estimated_usd": "0.02500000",
            "request_estimated_usd_per_million": "250.0000",
        }
        assert status({**published, "inference_cost": cost})["inference_cost"] == {
            "traffic": cost["traffic"]
        }
        published["compute"] = [
            {"stage": "training", "recorded_charge_usd": "9"},
            {"stage": "serving", "recorded_charge_usd": "0.45"},
        ]
        measured = inference_economics(db, published)["traffic"]
        assert measured["basis"] == "recorded"
        assert measured["usd_per_million"] == "4500.0000"
        assert measured["request_estimated_usd"] == "0.02500000"
        request(db, published, "00:09:00Z", "00:09:12Z", "pending")
        assert "traffic" not in inference_economics(db, published)


def test_historical_receipts_need_cleanup_but_no_saved_gpu_timing(inference, published):
    del published["compute_estimates"]
    with inference.store.connection() as db:
        request(db, published, "00:04:00Z", "00:04:12Z")
        assert inference_economics(db, published) is None
        assert inference_economics(db, published, cleanup_complete=True) == {
            "traffic": {
                "basis": "unpriced",
                "requests": 1,
                "completed": 1,
                "shadow_requests": 0,
                "prompt_tokens": 30,
                "completion_tokens": 20,
            }
        }
        request(db, published, "00:05:00Z", "00:05:05Z", "pending")
        assert inference_economics(db, published, cleanup_complete=True) is None


def test_missing_evidence_never_prices_a_hold_or_invents_tokens(inference, published):
    with inference.store.connection() as db:
        model = published["progress"]["endpoint"]["model"]
        receipt(db, model, 1)
        receipt(db, model, 2, 10)
        traffic = inference_economics(db, published)["traffic"]
        assert "request_seconds" not in traffic and "usd_per_million" not in traffic
        assert traffic["usd_per_1000_completed"] == "300.00000000"
        del published["compute_estimates"]["serving"]["hourly_usd"]
        unpriced = inference_economics(db, published)
        assert status({**published, "inference_cost": unpriced})["inference_cost"]["traffic"] == {
            "basis": "unpriced",
            "session_seconds": 600,
            "requests": 2,
            "completed": 2,
            "shadow_requests": 0,
        }
        del published["compute_estimates"]
        published["compute"] = [{"stage": "serving", "recorded_charge_usd": None, "held_usd": "9"}]
        assert inference_economics(db, published) is None
        published["compute"][0]["recorded_charge_usd"] = "0"
        assert inference_economics(db, published)["traffic"] == {
            "requests": 2,
            "completed": 2,
            "shadow_requests": 0,
            "basis": "recorded",
            "session_usd": "0.00000000",
            "usd_per_1000_completed": "0.00000000",
        }
        del published["progress"]["endpoint"]
        assert inference_economics(db, published) is None


@pytest.mark.parametrize("finish", ["00:01:59Z", "00:02:05", "invalid", "00:11:00Z"])
def test_bad_timing_withholds_request_estimate_only(inference, published, finish):
    with inference.store.connection() as db:
        request(db, published, "00:02:00Z", finish)
        traffic = inference_economics(db, published)["traffic"]
        assert "request_seconds" not in traffic and "request_estimated_usd" not in traffic
        assert traffic["usd_per_million"] == "12000.0000"


def test_failed_only_and_shadow_only_traffic_never_manufacture_unit_prices(inference, published):
    with inference.store.connection() as db:
        request(db, published, "00:02:10Z", "00:02:14Z", lane="shadow")
        assert "traffic" not in inference_economics(db, published)
        request(db, published, "00:02:00Z", "00:02:12Z", "failed")
        traffic = inference_economics(db, published)["traffic"]
        assert "usd_per_million" not in traffic and "usd_per_1000_completed" not in traffic
        assert traffic["request_seconds"] == 12 and traffic["completed"] == 0
