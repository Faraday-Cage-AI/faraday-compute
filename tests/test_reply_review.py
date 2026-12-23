"""Exercise the authenticated review route with two real loopback HTTP responders."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_evaluation_recovery import setup_orders
from test_inference import wire as wire
from test_source_api import client_for
from test_workflow_costs import reconcile
from test_workspaces import login

from faraday_compute.api import create_app
from faraday_compute.environment_demo import example
from faraday_compute.environment_models import EnvironmentBenchmark
from faraday_compute.source_data import jsonl
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

MODELS = ["orders", "second"]


def run_pair(settings, wire, *, split="dev", capture=True, count=3, repeats=1, same=False):
    service, env = setup_orders(settings, wire, capture=capture, paired=True)

    def reply(body):
        answer = "Thanks, I'll check today." if same or body["model"] == "second" else "Later."
        return {
            "choices": [{"message": {"content": answer}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = reply
    try:
        report = service.run(
            env,
            EnvironmentBenchmark(
                models=MODELS,
                protocol="direct_answer",
                split=split,
                max_cases=count,
                repetitions=repeats,
                max_requests=2 * count * repeats,
            ),
        )
        assert service.inference.traces.client.flush(5)
        return service, report, f"/v1/environments/reports/{report['id']}/reply-review"
    finally:
        service.inference.close()


def review(client, path, vote=None, models=MODELS, headers=None):
    body = {"models": models}
    if vote:
        body["vote"] = vote
    return client.post(path, json=body, headers=headers)


def decide(pair, choice, **extra):
    return {"id": pair["id"], "choice": choice, **extra}


def test_blind_review_resumes_and_keeps_the_original_report(settings, wire):
    service, run, path = run_pair(settings, wire)
    with client_for(settings) as api:
        first = review(api, path)
        assert first.status_code == 200, first.text
        assert first.headers["cache-control"] == "no-store"
        card = first.json()
        assert set(card) == {
            "pair",
            "run_id",
            "total",
            "reviewed",
            "excluded",
            "model_requests_made",
        }
        assert card["total"] == 3 and card["reviewed"] == card["excluded"] == 0
        pair = card["pair"]
        assert set(pair) == {"id", "a", "b", "prompt"}
        assert pair["prompt"].startswith("Review order ")
        assert review(api, path, models=MODELS[::-1]).json() == card
        choice = "a" if pair["a"] == "Later." else "b"
        vote = decide(pair, choice)
        second = review(api, path, vote).raise_for_status().json()
        assert second["reviewed"] == 1 and second["pair"]["id"] != pair["id"]
        assert review(api, path, vote).json() == second
        assert review(api, path, decide(pair, "tie")).status_code == 409
        third = review(api, path, decide(second["pair"], "tie")).raise_for_status().json()
        assert third["reviewed"] == 2 and "summary" not in third
        revision = "Let me confirm with shipping this afternoon."
        vote = decide(third["pair"], "neither", revision=revision)
        done = review(api, path, vote).raise_for_status().json()
        assert done["reviewed"] == done["total"] == 3 and "pair" not in done
        assert review(api, path).json() == done
        summary = done["summary"]
        assert summary["ties"] == summary["neither"] == 1
        assert summary["exact_match_conflicts"] == 1
        assert summary["agreement"] == {"matches": 0, "comparisons": 0}
        assert summary["revisions"][0]["revision"] == revision
        winner, other = summary["models"]
        assert (winner["model"], winner["wins"], winner["accepted"]) == ("orders", 1, 2)
        assert (other["model"], other["wins"], other["accepted"]) == ("second", 0, 1)
        assert winner["recorded_usd"] is None and winner["usd_per_accepted"] is None
        reconcile(service, run)
        winner, other = review(api, path).raise_for_status().json()["summary"]["models"]
        assert winner["recorded_usd"] == pytest.approx(0.03)
        assert winner["usd_per_accepted"] == pytest.approx(0.015)
        assert other["usd_per_accepted"] == pytest.approx(0.03)
        assert 0 <= other["p50_ms"] <= other["p95_ms"]
        assert "Later." not in json.dumps(summary)
        assert api.get(path.rsplit("/", 1)[0]).json()["cases"] == run["cases"]
    assert len(wire["requests"]) == 6
    with service.store.connection() as db:
        rows = [dict(r) for r in db.execute("SELECT * FROM environment_reply_reviews")]
        assert len(rows) == 3 and "Later." not in json.dumps(rows)


def test_separate_reviewers_compare_decisions_with_opposite_sides(access, wire, monkeypatch):
    settings, token, *_ = access
    _, _, path = run_pair(settings, wire, count=1)
    first = {
        "Origin": settings.studio_origin,
        "X-Faraday-CSRF": "1",
        "Cf-Access-Jwt-Assertion": token(),
    }
    second = {"Authorization": "Bearer " + settings.token}
    with TestClient(create_app(settings)) as api:
        assert review(api, path).status_code == 401
        with monkeypatch.context() as patch:
            flips = iter([0, 1])
            patch.setattr(
                "faraday_compute.environment_reply_review.secrets.randbelow", lambda n: next(flips)
            )
            one = review(api, path, headers=first).raise_for_status().json()["pair"]
            two = review(api, path, headers=second).raise_for_status().json()["pair"]
        assert one["id"] != two["id"] and one["a"] == two["b"] and one["b"] == two["a"]
        assert review(api, path, decide(two, "b"), headers=first).status_code == 409
        my_vote = decide(one, "a", criteria={"relevance": "b"})
        saved = review(api, path, my_vote, headers=first).raise_for_status().json()
        assert saved["summary"]["models"][1]["criteria"]["relevance"] == {"met": 1, "rated": 1}
        assert saved["summary"]["agreement"]["comparisons"] == 0
        assert "summary" not in review(api, path, headers=second).json()
        result = review(api, path, decide(two, "b"), headers=second).raise_for_status().json()
        assert result["summary"]["agreement"] == {"matches": 1, "comparisons": 1}
        assert all("criteria" not in row for row in result["summary"]["models"])
        refreshed = review(api, path, headers=first).json()["summary"]
        assert refreshed["agreement"] == result["summary"]["agreement"]
        assert refreshed["models"] == saved["summary"]["models"]
        inspect = {
            "review_digest": saved["review_digest"],
            "model": MODELS[0],
            "criterion": "relevance",
        }
        request = {"models": MODELS, "inspect_miss": inspect}
        assert api.post(path, json=request, headers=second).status_code == 409
        mine = api.post(path, json=request, headers=first).raise_for_status().json()
        assert mine["miss"]["reply"] == one["a"] == two["b"]
        assert mine["miss"]["accepted"] and not mine["miss"]["criteria"]["relevance"]
        inspect["review_digest"] = result["review_digest"]
        assert api.post(path, json=request, headers=second).status_code == 409
        assert "operator@example" not in json.dumps(result)
        assert result["summary"]["models"][1]["usd_per_accepted"] is None


@pytest.mark.parametrize("disable_cleanup", [False, True])
def test_withdrawal_hides_results_invalidates_ballot_and_clears_edits(
    settings, wire, disable_cleanup
):
    service, run, path = run_pair(settings, wire, count=1, repeats=2)
    with client_for(settings) as api:
        one = review(api, path).raise_for_status().json()
        assert one["total"] == 2
        edit = decide(one["pair"], "neither", revision="I can check tomorrow.")
        two = review(api, path, edit).raise_for_status().json()
        assert two["reviewed"] == 1
        with service.store.connection() as db:
            trace_id = db.execute(
                "SELECT second_trace FROM environment_reply_reviews WHERE id=?", (edit["id"],)
            ).fetchone()[0]
            if disable_cleanup:
                # Simulate a restore error after the operator opened its pool.
                db.execute("ALTER TABLE traces DISABLE TRIGGER remove_ineligible_reply_reviews")
        traces = TraceService(settings)
        record = traces.get(trace_id)
        traces.revoke(
            trace_id, TraceRevocation(digest=record["digest"], reason="consent_withdrawn")
        )
        assert review(api, path, edit).status_code == 409
        with service.store.connection() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM environment_reply_reviews WHERE revision IS NOT NULL"
                ).fetchone()[0]
                == 0
            )
            db.execute(
                "UPDATE traces SET expires_at='2000-01-01' WHERE id IN "
                "(SELECT first_trace FROM environment_reply_reviews)"
            )
        assert review(api, path, decide(two["pair"], "tie")).status_code == 409
        card = review(api, path).raise_for_status().json()
        assert card["total"] == 0 and card["excluded"] == 2
        assert "pair" not in card and "summary" not in card
        traces.purge()
        with service.store.connection() as db:
            assert db.execute("SELECT count(*) FROM environment_reply_reviews").fetchone()[0] == 0
    assert len(wire["requests"]) == 4


def test_only_development_pairs_with_permission_can_be_reviewed(settings, wire):
    service, run, path = run_pair(settings, wire, capture=False, count=1)
    with client_for(settings) as api:
        response = review(api, path)
        assert response.status_code == 200 and response.json()["total"] == 0
        assert "Later." not in response.text
        assert review(api, path, models=["orders", "orders"]).status_code == 409
        assert review(api, path, models=["orders", "other"]).status_code == 409
        assert api.post(path, json={"models": MODELS, "reviewer": "other"}).status_code == 422


def test_final_split_cannot_be_unblinded(settings, wire):
    _, _, path = run_pair(settings, wire, split="test", count=1)
    with client_for(settings) as api:
        response = review(api, path)
        assert response.status_code == 409 and "Later." not in response.text


def test_identical_replies_cannot_win_and_revisions_are_optional(settings, wire):
    _, _, path = run_pair(settings, wire, same=True, count=1)
    with client_for(settings) as api:
        pair = review(api, path).raise_for_status().json()["pair"]
        assert pair["a"] == pair["b"]
        assert review(api, path, decide(pair, "b")).status_code == 409
        assert review(api, path, decide(pair, "tie", criteria={"tone": "a"})).status_code == 409
        assert review(api, path, decide(pair, "neither", revision=pair["a"])).status_code == 422
        assert review(api, path, decide(pair, "tie", revision="Try again")).status_code == 422
        secret = "contact@example.org"
        blocked = review(api, path, decide(pair, "neither", revision=secret))
        assert blocked.status_code == 422 and secret not in blocked.text
        tied = review(api, path, decide(pair, "tie")).raise_for_status().json()["summary"]
        assert tied["ties"] == 1 and all(row["accepted"] == 1 for row in tied["models"])
        assert tied["exact_match_conflicts"] == 0
        assert all(row["wins"] == 0 and row["recorded_usd"] is None for row in tied["models"])


def test_matched_repetitions_and_no_orphaned_edits_after_redaction(settings, wire):
    service, run, path = run_pair(settings, wire, count=2, repeats=2)
    ids = {
        (entry["endpoint"], entry["repetition"]): entry["captured_trace"]["id"]
        for entry in service.report(run["id"])["request_evidence"]
        if entry["task_id"] == run["cases"][0]["task_id"]
    }
    with service.store.connection() as db:
        db.execute(
            "UPDATE traces SET redactions=1 WHERE id IN (?,?)", (ids["orders", 1], ids["second", 2])
        )
    with client_for(settings) as api:
        card = review(api, path).raise_for_status().json()
        assert card["total"] == card["excluded"] == 2
        vote = decide(card["pair"], "neither", revision="Synthetic evaluation edit.")
        review(api, path, vote).raise_for_status()
        with service.store.connection() as db:
            db.execute(
                "UPDATE traces SET redactions=1 WHERE id IN "
                "(SELECT first_trace FROM environment_reply_reviews WHERE revision IS NOT NULL)"
            )
            assert not db.execute(
                "SELECT 1 FROM environment_reply_reviews WHERE revision IS NOT NULL"
            ).fetchone()
        latest = review(api, path).raise_for_status().json()
        assert latest["total"] == 1 and latest["reviewed"] == 0
        assert review(api, path, vote).status_code == 409


def test_viewer_cannot_open_or_submit_reply_reviews(access):
    owner, viewer = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        space = api.post("/v1/workspaces", json={"name": "Review"}, headers=owner).json()["id"]
        invite = f"/v1/workspaces/{space}/invitations"
        ref = api.post(
            invite, json={"email": "guest@example.com", "role": "viewer"}, headers=owner
        ).json()["id"]
        assert api.post(f"{invite}/{ref}/accept", headers=viewer).status_code == 200
        path = f"/w/{space}/v1/environments/reports/{uuid4()}/reply-review"
        for vote in (None, {"id": "a" * 32, "choice": "b"}):
            denied = review(api, path, vote, headers=viewer)
            assert denied.status_code == 403 and denied.headers["X-Faraday-Permission"] == "role"


def test_concurrent_tabs_get_one_pair_and_only_one_decision(settings, wire):
    service, _, path = run_pair(settings, wire, count=1)
    with client_for(settings) as api, ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda _: review(api, path).raise_for_status().json()["pair"], range(2))
        assert a == b
        responses = list(pool.map(lambda c: review(api, path, decide(a, c)), ("tie", "neither")))
        assert sorted(r.status_code for r in responses) == [200, 409]
        saved = next(r.json() for r in responses if r.status_code == 200)
        assert review(api, path).raise_for_status().json() == saved
    with service.store.connection() as db:
        assert db.execute("SELECT count(*) FROM environment_reply_reviews").fetchone()[0] == 1
    assert len(wire["requests"]) == 2


@pytest.mark.parametrize("private", [False, True])
def test_tool_results_in_review_match_the_shared_replay_and_do_not_expose_inputs(
    settings, wire, private
):
    service, _ = setup_orders(settings, wire, paired=True)
    spec, _ = example(service.tenant)
    result = (
        {"status": "packed", "contact": "dispatch@example.org"} if private else {"status": "packed"}
    )
    calls = [
        {
            "name": "warehouse.check",
            "arguments": {"id": "internal-id"},
            "description": "Private call description",
            "result": result,
        },
        {
            "name": "shipment.date",
            "arguments": {"id": "internal-id"},
            "description": "Private call description",
            "result": {"eta": "Friday"},
        },
    ]
    content = jsonl(
        [
            {
                "id": f"task-{i}",
                "group": f"shipment-{i}",
                "input": f"Can we expect delivery this week for shipment {i}?",
                "expected": "Hidden reference",
                "calls": calls,
                "approved": True,
                "review_ref": "Internal review",
            }
            for i in range(70)
        ]
    ).decode()
    env = service.create(spec, content)["id"]

    def reply(body):
        step = len(body["messages"]) // 2
        if step < len(calls):
            message = {"tool": calls[step]["name"], "arguments": calls[step]["arguments"]}
        else:
            message = {"final": "On Monday." if body["model"] == "second" else "On Friday."}
        return {
            "choices": [{"message": {"content": json.dumps(message)}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = reply
    try:
        run = service.run(
            env,
            EnvironmentBenchmark(
                models=MODELS, protocol="json_actions", split="dev", max_cases=1, max_requests=6
            ),
        )
        assert service.inference.traces.client.flush(5)
    finally:
        service.inference.close()
    path = f"/v1/environments/reports/{run['id']}/reply-review"
    with client_for(settings) as api:
        response = review(api, path).raise_for_status()
        for hidden in (
            "Hidden reference",
            "Internal review",
            "internal-id",
            "Private call description",
            "dispatch@example.org",
        ):
            assert hidden not in response.text
        card = response.json()
        if private:
            assert card["total"] == 0 and card["excluded"] == 1 and "pair" not in card
        else:
            pair = card["pair"]
            assert {pair["a"], pair["b"]} == {"On Friday.", "On Monday."}
            assert pair["observations"] == [
                {"tool": "warehouse.check", "result": '{"status":"packed"}'},
                {"tool": "shipment.date", "result": '{"eta":"Friday"}'},
            ]
            observations = [
                f"Recorded tool result: {row['result']}" for row in pair["observations"]
            ]
            finals = [
                req["messages"] for _, req, _ in wire["requests"] if len(req["messages"]) == 5
            ]
            saved = review(api, path, decide(pair, "neither")).raise_for_status().json()
            request = {
                "models": MODELS,
                "inspect_miss": {"review_digest": saved["review_digest"], "model": MODELS[1]},
            }
            detail = api.post(path, json=request).raise_for_status()
            assert detail.json()["miss"]["observations"] == pair["observations"]
            assert "Hidden reference" not in detail.text and "Internal review" not in detail.text
            assert len(finals) == 2
            assert all(
                [m["content"] for m in messages[2::2]] == observations for messages in finals
            )
    assert len(wire["requests"]) == 6
