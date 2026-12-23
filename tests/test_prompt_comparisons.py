"""Reference-free review against two real loopback model handlers."""

import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from test_inference import capture_policy, config
from test_inference import wire as wire
from test_synthetic_suites import client

from faraday_compute import source_api
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget, ReconcileCharge
from faraday_compute.trace_models import TraceRevocation
from faraday_compute.traces import TraceService

PATH = "/v1/data/prompt-comparisons"
MODELS = ["writer", "helper"]
QUESTIONS = ["How do I move my delivery?", "Can I return a gift?"]


def setup(settings, wire, policies=None, budget="fixture-budget"):
    service = InferenceService(settings)
    evaluation = capture_policy(True)
    evaluation["consent"]["fields"] = ["input", "output"]
    evaluation["consent"]["policy"]["allowed_uses"] = ["evaluation"]
    for i, model in enumerate(MODELS):
        service.register(
            config(
                wire,
                name=model,
                budget=budget,
                model=f"variant-{i}",
                trace=policies[i] if policies else evaluation,
                limits={"max_requests": 50, "max_output_tokens": 64 + i},
            )
        )
    service.close()

    def responder(body):
        text = "What day works?" if body["model"] == "variant-0" else "Which date is best?"
        return {
            "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
            "usage": wire["usage"],
        }

    wire["responder"] = responder
    return {
        "run_id": str(uuid4()),
        "models": MODELS,
        "prompts": QUESTIONS,
        "evidence_kind": "synthetic",
    }


def approve(api, spec):
    response = api.post(PATH + "/preview", json=spec)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["hold_usd"] == f"{len(spec['prompts']) * 0.02:.6f}"
    assert plan["max_tokens"] == 64
    digest = plan["approval_digest"]
    response = api.post(
        PATH, json={**spec, "approval_digest": digest, "approve_evaluation_capture": True}
    )
    assert response.status_code == 201, response.text
    assert response.json()["model_requests_made"] == 0
    return digest


def send(api, spec, digest, i, **extra):
    return api.post(
        f"{PATH}/{spec['run_id']}/requests",
        json={
            "position": i,
            "prompt": spec["prompts"][i // 2],
            "approval_digest": digest,
            "approve_one_request": True,
            **extra,
        },
    )


def vote(api, spec, choice=None, **changes):
    return api.post(
        f"{PATH}/{spec['run_id']}/reply-review", json={"models": MODELS, "vote": choice, **changes}
    )


def test_blind_comparison_without_expected_answers(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        assert not wire["requests"]
        for i in range(4):
            response = send(api, spec, digest, i)
            assert response.status_code == 200, response.text
            assert response.json()["completed"] == i + 1
        assert len(wire["requests"]) == 4
        for i, (_, body, _) in enumerate(wire["requests"]):
            assert body["messages"] == [{"role": "user", "content": QUESTIONS[i // 2]}]
            assert body["model"] == f"variant-{i % 2}"
            assert body["max_tokens"] == 64
        history = api.get(PATH).json()
        assert history["items"][0]["completed"] == 4
        assert QUESTIONS[0] not in json.dumps(history)
        card = vote(api, spec).json()
        assert card["total"] == 2 and card["reviewed"] == 0
        pair = card["pair"]
        assert pair["prompt"] == QUESTIONS[0]
        assert vote(api, spec, models=MODELS[::-1]).json() == card
        choice = "a" if pair["a"] == "What day works?" else "b"
        second = vote(api, spec, {"id": pair["id"], "choice": choice}).json()
        done = vote(api, spec, {"id": second["pair"]["id"], "choice": "tie"}).json()
        assert done == vote(api, spec).json()
        models = done["summary"]["models"]
        assert done["summary"]["exact_match_conflicts"] == 1
        assert [m["accepted"] for m in models] == [2, 1]
        assert all(m["p50_ms"] >= 0 and m["usd_per_accepted"] is None for m in models)
        assert len(wire["requests"]) == 4


def test_exact_match_conflicts_follow_retained_votes(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        for i in range(4):
            send(api, spec, digest, i).raise_for_status()
        one = vote(api, spec).json()["pair"]
        two = vote(api, spec, {"id": one["id"], "choice": "tie"}).json()["pair"]
        result = vote(api, spec, {"id": two["id"], "choice": "neither"}).json()
        assert result["summary"]["exact_match_conflicts"] == 1
        service = InferenceService(settings)
        try:
            with service.store.connection() as db:
                db.execute(
                    "UPDATE traces SET expires_at='2000-01-01' WHERE id IN "
                    "(SELECT first_trace FROM prompt_reply_reviews WHERE id=?)",
                    (one["id"],),
                )
        finally:
            service.close()
        saved = vote(api, spec).raise_for_status().json()
        assert saved["excluded"] == 1 and saved["summary"]["neither"] == 1
        assert saved["summary"]["ties"] == saved["summary"]["exact_match_conflicts"] == 0
        assert saved["model_requests_made"] == 0 and len(wire["requests"]) == 4


def test_ratings_follow_the_answer_skip_unrated_pairs_and_do_not_change_acceptance(
    settings, wire, monkeypatch
):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        for i in range(4):
            send(api, spec, digest, i).raise_for_status()
        flips = iter([1, 0])
        monkeypatch.setattr(
            "faraday_compute.environment_reply_review.secrets.randbelow", lambda n: next(flips)
        )
        first = vote(api, spec).raise_for_status().json()["pair"]
        assert first["b"] == "What day works?"
        decision = {
            "id": first["id"],
            "choice": "a",
            "criteria": {"next_step": "b", "grounding": "tie", "instructions": "neither"},
        }
        for invalid in [{"custom": "a"}, {"tone": "wrong"}, {"relevance": 1}]:
            assert vote(api, spec, {**decision, "criteria": invalid}).status_code == 422
        card = vote(api, spec, decision).raise_for_status().json()
        assert "summary" not in card and "criteria" not in json.dumps(card)
        assert card["pair"]["a"] == "What day works?"
        same = {**decision, "criteria": dict(reversed(decision["criteria"].items()))}
        assert vote(api, spec, same).json() == card
        assert vote(api, spec, {**decision, "criteria": {"tone": "a"}}).status_code == 409
        assert vote(api, spec, {**decision, "criteria": {}}).status_code == 409
        last = {"id": card["pair"]["id"], "choice": "neither", "criteria": {"next_step": "a"}}
        done = vote(api, spec, last).raise_for_status().json()
        assert done == vote(api, spec, models=MODELS[::-1]).json()
        assert done["model_requests_made"] == 0 and len(wire["requests"]) == 4
        left, right = done["summary"]["models"]
        # A tie on one checklist criterion does not imply acceptance of both replies.
        assert done["summary"]["exact_match_conflicts"] == 0
        assert [left["accepted"], right["accepted"]] == [0, 1]
        for model, met in [(left, 2), (right, 0)]:
            assert model["criteria"] == {
                "next_step": {"met": met, "rated": 2},
                "grounding": {"met": 1, "rated": 1},
                "instructions": {"met": 0, "rated": 1},
            }
        assert "criteria" not in api.get(PATH).text


def test_inspect_only_my_misses_after_voting_without_replaying_or_mutating(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        for i in range(4):
            send(api, spec, digest, i).raise_for_status()
        query = {"model": "writer", "review_digest": "0" * 64}
        assert vote(api, spec, inspect_miss=query).status_code == 409
        start = vote(api, spec).raise_for_status().json()
        assert "review_digest" not in start
        one = start["pair"]
        decision = {
            "id": one["id"],
            "choice": "a" if one["a"] == "What day works?" else "b",
            "criteria": {"grounding": "tie", "tone": "neither"},
        }
        assert vote(api, spec, decision, inspect_miss=query).status_code == 422
        assert vote(api, spec).json() == start
        second = vote(api, spec, decision).raise_for_status().json()
        assert "review_digest" not in second
        assert vote(api, spec, inspect_miss=query).status_code == 409
        revision = "I can check the gift return policy for you."
        last = {"id": second["pair"]["id"], "choice": "neither", "revision": revision}
        done = vote(api, spec, last).raise_for_status().json()
        assert "miss" not in done and "What day works?" not in json.dumps(done)
        assert vote(api, spec, inspect_miss=query).status_code == 409
        query["review_digest"] = done["review_digest"]
        for change in [{"model": "third"}, {"index": -1}, {"index": True}, {"criterion": "text"}]:
            assert vote(api, spec, inspect_miss={**query, **change}).status_code == 422
        for criterion in ("grounding", "instructions"):
            assert (
                vote(api, spec, inspect_miss={**query, "criterion": criterion}).status_code == 409
            )
        selected = {**query, "criterion": "tone"}
        detail = vote(api, spec, models=MODELS[::-1], inspect_miss=selected).raise_for_status()
        assert detail.headers["cache-control"] == "no-store"
        assert "Which date is best?" not in detail.text
        assert detail.json() == {
            **done,
            "miss": {
                "model": "writer",
                "criterion": "tone",
                "index": 0,
                "total": 1,
                "task_id": "1",
                "repetition": 1,
                "prompt": QUESTIONS[0],
                "observations": [],
                "reply": "What day works?",
                "accepted": True,
                "criteria": {"grounding": True, "tone": False},
                "revision": None,
            },
        }
        # The second pair was rejected but tone was skipped.
        assert vote(api, spec, inspect_miss={**selected, "index": 1}).status_code == 409
        miss = vote(api, spec, inspect_miss=query).raise_for_status().json()["miss"]
        assert miss["revision"] == revision and not miss["accepted"] and miss["total"] == 1
        assert miss["prompt"] == QUESTIONS[1] and miss["criterion"] is None
        other = {**query, "model": "helper"}
        for index, question in enumerate(QUESTIONS):
            miss = vote(api, spec, inspect_miss={**other, "index": index}).json()["miss"]
            assert miss["index"] == index and miss["total"] == 2
            assert miss["prompt"] == question and miss["reply"] == "Which date is best?"
        assert vote(api, spec).json() == done
        assert len(wire["requests"]) == 4


def test_unmatched_or_changed_approval_makes_no_calls(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        for change in [
            {"models": ["writer", "writer"]},
            {"prompts": ["One", " ONE "]},
            {"prompts": ["Do not repeat someone@example.org"]},
            {"prompts": ["x"] * 26},
            {"expected": "never accept a reference"},
            {"evidence_kind": "customer"},
        ]:
            response = api.post(PATH + "/preview", json=spec | change)
            assert response.status_code in {409, 422}
            assert "someone@example.org" not in response.text
        plan = api.post(PATH + "/preview", json=spec).json()
        body = {
            **spec,
            "approval_digest": plan["approval_digest"],
            "approve_evaluation_capture": True,
        }
        assert api.post(PATH, json=body | {"prompts": QUESTIONS[::-1]}).status_code == 409
        assert api.post(PATH, json=body | {"approve_evaluation_capture": False}).status_code == 409
        assert api.get(PATH).json() == {"items": []}
        digest = approve(api, spec)
        assert api.post(PATH, json=body).status_code == 409
        for patch in [
            {"prompt": "changed"},
            {"approval_digest": "b" * 64},
            {"approve_one_request": False},
            {"position": 1},
        ]:
            assert send(api, spec, digest, 0, **patch).status_code == 409
        assert api.get(PATH).json()["items"][0]["claimed"] == 0
        api.app.state.synthetic_only = True
        assert send(api, spec, digest, 0).status_code == 403
        assert not wire["requests"]


@pytest.mark.parametrize(
    "problem", ["off", "metadata", "missing-input", "different", "no-evaluation", "shared-limit"]
)
def test_preflight_requires_matching_permission_and_total_funds(settings, wire, problem):
    policy = capture_policy(True)
    if problem == "off":
        policy = None
    elif problem == "metadata":
        policy = capture_policy()
    elif problem == "missing-input":
        policy["consent"]["fields"] = ["output"]
    elif problem == "different":
        policy["consent"]["policy"]["rights_ref"] = "Another approval"
    elif problem == "no-evaluation":
        policy["consent"]["policy"]["allowed_uses"] = ["training"]
    elif problem == "shared-limit":
        service = InferenceService(settings)
        service.budgets.create(
            InferenceBudget(
                name="shared",
                project="fixture",
                max_usd="0.03",
                reserve_per_request_usd="0.01",
                max_concurrency=2,
                approval_ref="Synthetic comparison",
            )
        )
        service.close()
    spec = setup(
        settings,
        wire,
        [capture_policy(True), policy],
        budget="shared" if problem == "shared-limit" else "fixture-budget",
    )
    with client(settings) as api:
        assert api.post(PATH + "/preview", json=spec).status_code == 409
        assert api.get(PATH).json() == {"items": []}
        assert not wire["requests"]


def test_repeated_approval_and_interrupted_run_cannot_respend(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda i: send(api, spec, digest, i).status_code, [0, 0]))
        assert sorted(results) == [200, 409]
        assert send(api, spec, digest, 1).status_code == 200
        wire["responder"] = lambda body: {
            "choices": [{"message": {"content": "Partial"}, "finish_reason": "length"}],
            "usage": wire["usage"],
        }
        assert send(api, spec, digest, 2).status_code == 409
        assert send(api, spec, digest, 2).status_code == 409
        assert send(api, spec, digest, 3).status_code == 409
        assert not api.get(PATH).json()["items"][0]["can_resume"]
        assert api.post(PATH + "/resume-preview", json=spec).status_code == 409
        assert len(wire["requests"]) == 3
        result = vote(api, spec).json()
        assert result["total"] == 1 and result["excluded"] == 1
        assert result["pair"]["prompt"] == QUESTIONS[0]
        assert "Partial" not in json.dumps(result)


def test_repeated_request_in_journal_cannot_resume_review_or_spend(settings, wire):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        send(api, spec, digest, 0).raise_for_status()
        with TraceService(settings).store.connection() as db:
            record = json.loads(db.execute("SELECT body FROM prompt_comparisons").fetchone()[0])
            record["requests"][1] = record["requests"][0]
            db.execute("UPDATE prompt_comparisons SET body=?", (json.dumps(record),))
        assert not api.get(PATH).json()["items"][0]["can_resume"]
        assert send(api, spec, digest, 1).status_code == 409
        assert vote(api, spec).status_code == 409
        assert len(wire["requests"]) == 1


def test_full_review_fetches_current_evidence_together(settings, wire, monkeypatch):
    from contextvars import ContextVar

    from faraday_compute.db import Connection

    spec = setup(settings, wire)
    spec["prompts"] = [f"Can I move delivery to desk {n}?" for n in range(25)]
    with client(settings) as api:
        digest = approve(api, spec)
        for n in range(50):
            send(api, spec, digest, n).raise_for_status()
        first = vote(api, spec).raise_for_status().json()
        assert first["total"] == 25 and first["pair"]["prompt"] == spec["prompts"][0]
        execute, reads = Connection.execute, []
        # TestClient propagates this context to the request handler. Independent
        # workers can poll their queues during the vote without counting as review reads.
        measuring = ContextVar("measuring_review", default=False)

        def count(db, query, params=None):
            if measuring.get() and query.lstrip().upper().startswith(("SELECT", "WITH")):
                reads.append(query)
            return execute(db, query, params)

        with monkeypatch.context() as patch:
            patch.setattr(Connection, "execute", count)
            choice = {"id": first["pair"]["id"], "choice": "tie"}
            token = measuring.set(True)
            try:
                card = vote(api, spec, choice).raise_for_status().json()
            finally:
                measuring.reset(token)
        # Journal, retained evidence including current charges, reviewer decisions.
        # Also fail if the request stopped inheriting the measurement context.
        assert 1 <= len(reads) <= 3
        assert card["total"] == 25 and card["reviewed"] == 1
        assert card["pair"]["prompt"] == spec["prompts"][1]
        assert card["model_requests_made"] == 0 and len(wire["requests"]) == 50


@pytest.mark.parametrize("loss", ["ambiguous", "bad-source", "wrong-receipt", "unconfirmed"])
def test_review_rechecks_both_captures_after_opening(settings, wire, loss):
    spec = setup(settings, wire)
    traces = TraceService(settings)
    with client(settings) as api:
        digest = approve(api, spec)
        for n in range(4):
            send(api, spec, digest, n).raise_for_status()
        pair = vote(api, spec).raise_for_status().json()["pair"]
        with traces.store.connection() as db:
            rid = db.execute(
                "SELECT trace_id FROM traces ORDER BY rowid LIMIT 1 OFFSET 1"
            ).fetchone()[0]
            if loss == "ambiguous":
                # Even an ineligible second host capture makes the request ambiguous.
                db.execute(
                    """INSERT INTO traces
                    (id,project,trace_id,digest,status,created_at,expires_at,body,redactions)
                    SELECT 'extra','other',trace_id,digest,'revoked',created_at,expires_at,'{}',0
                    FROM traces WHERE trace_id=?""",
                    (rid,),
                )
                traces._event(db, "extra", "captured", "host-inference")
            elif loss == "bad-source":
                db.execute(
                    "UPDATE comparison_trace_sources SET digest='bad' WHERE request_id=?", (rid,)
                )
            elif loss == "wrong-receipt":
                db.execute(
                    "UPDATE inference_requests SET body=(body::jsonb - 'id')::text WHERE id=?",
                    (rid,),
                )
            else:
                db.execute("UPDATE inference_requests SET status='pending' WHERE id=?", (rid,))

        assert vote(api, spec, {"id": pair["id"], "choice": "a"}).status_code == 409
        card = vote(api, spec).raise_for_status().json()
        assert card["total"] == 1 and card["excluded"] == 1 and card["reviewed"] == 0
        assert card["pair"]["prompt"] == QUESTIONS[1]
        assert QUESTIONS[0] not in json.dumps(card)
        assert len(wire["requests"]) == 4


def test_missing_provenance_disables_both_training_and_review(settings, wire):
    # Even if a general-purpose profile allows training, these requests never do.
    spec = setup(settings, wire, [capture_policy(True), capture_policy(True)])
    service = InferenceService(settings)
    try:
        with client(settings) as api:
            digest = approve(api, spec)
            for i in range(4):
                send(api, spec, digest, i).raise_for_status()
            assert vote(api, spec).json()["total"] == 2
            with service.store.connection() as db:
                row = db.execute("SELECT id,trace_id FROM traces ORDER BY rowid LIMIT 1").fetchone()
                db.execute(
                    "DELETE FROM comparison_trace_sources WHERE request_id=?", (row["trace_id"],)
                )
            guard = TraceService(settings).get(row["id"])["comparison"]
            assert guard["state"] == "unavailable" and guard["training_allowed"] is False
            assert vote(api, spec).json()["total"] == 1
    finally:
        service.close()


@pytest.mark.parametrize("disable_cleanup", [False, True])
def test_review_uses_reconciled_charges_and_expires_with_either_source(
    settings, wire, disable_cleanup
):
    spec = setup(settings, wire)
    service = InferenceService(settings)
    with client(settings) as api:
        digest = approve(api, spec)
        for i in range(4):
            assert send(api, spec, digest, i).status_code == 200
        pair = vote(api, spec).json()["pair"]
        decision = {
            "id": pair["id"],
            "choice": "neither",
            "revision": "Can you share two possible dates?",
            "criteria": {"tone": "tie"},
        }
        last = vote(api, spec, decision).json()["pair"]
        vote(api, spec, {"id": last["id"], "choice": "tie"}).raise_for_status()
        for request in service.requests():
            service.budgets.reconcile(
                request["id"],
                ReconcileCharge(
                    charge_usd="0.005",
                    evidence_ref="Synthetic billing fixture",
                    expected_revision=request["budget"]["revision"],
                ),
            )
        summary = vote(api, spec).json()["summary"]
        inspected = {"review_digest": vote(api, spec).json()["review_digest"], "model": "writer"}
        assert vote(api, spec, inspect_miss=inspected).json()["miss"]["prompt"] == QUESTIONS[0]
        assert summary["revisions"][0]["revision"] == decision["revision"]
        for model in summary["models"]:
            assert model["recorded_usd"] == model["usd_per_accepted"] == 0.01
            assert model["criteria"] == {"tone": {"met": 1, "rated": 1}}
        with service.store.connection() as db:
            record = db.execute("SELECT body FROM prompt_comparisons").fetchone()[0]
            assert QUESTIONS[0] not in record and "What day works?" not in record
            trace_id = db.execute(
                "SELECT first_trace FROM prompt_reply_reviews WHERE id=?", (pair["id"],)
            ).fetchone()[0]
            if disable_cleanup:
                # Simulate a restore error after the operator opened its pool.
                db.execute("ALTER TABLE traces DISABLE TRIGGER remove_ineligible_prompt_reviews")
        traces = TraceService(settings)
        trace = traces.get(trace_id)
        assert trace["comparison"]["training_allowed"] is False
        assert trace["comparison"]["run_id"] == spec["run_id"]
        traces.revoke(trace_id, TraceRevocation(digest=trace["digest"], reason="consent_withdrawn"))
        assert vote(api, spec, decision).status_code == 409
        stale = vote(api, spec, inspect_miss=inspected)
        assert stale.status_code == 409 and QUESTIONS[0] not in stale.text
        result = vote(api, spec).json()
        assert result["review_digest"] != inspected["review_digest"]
        assert (
            result["total"] == 1
            and result["excluded"] == 1
            and result["summary"]["revisions"] == []
            and all("criteria" not in row for row in result["summary"]["models"])
        )
        with service.store.connection() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM prompt_reply_reviews "
                    "WHERE revision IS NOT NULL OR criteria IS NOT NULL"
                ).fetchone()[0]
                == 0
            )
        assert len(wire["requests"]) == 4
    service.close()


@pytest.fixture
def exact_budget(settings):
    service = InferenceService(settings)
    service.budgets.create(
        InferenceBudget(
            name="exact",
            project="fixture",
            max_usd="0.04",
            reserve_per_request_usd="0.01",
            max_concurrency=2,
            approval_ref="Four synthetic replies",
        )
    )
    service.close()
    return "exact"


def test_resume_rechecks_shared_budget_spent_by_another_run(settings, wire, exact_budget):
    spec = setup(settings, wire, budget=exact_budget)
    other = spec | {"run_id": str(uuid4())}
    with client(settings) as api:
        digest = approve(api, spec)
        other_digest = approve(api, other)
        send(api, spec, digest, 0).raise_for_status()
        api.post(PATH + "/resume-preview", json=spec).raise_for_status()
        send(api, other, other_digest, 0).raise_for_status()
        assert api.post(PATH + "/resume-preview", json=spec).status_code == 409
        assert len(wire["requests"]) == 2


@pytest.mark.parametrize("completed", range(4))
def test_resume_only_quotes_unsent_requests_and_keeps_votes(
    settings, wire, completed, exact_budget
):
    spec = setup(settings, wire, budget=exact_budget)
    with client(settings) as api:
        digest = approve(api, spec)
        for i in range(completed):
            send(api, spec, digest, i).raise_for_status()
        if completed >= 2:
            pair = vote(api, spec).json()["pair"]
            vote(api, spec, {"id": pair["id"], "choice": "tie"}).raise_for_status()

    with client(settings) as api:
        before = api.get(PATH).json()
        assert before["items"][0]["can_resume"]
        response = api.post(PATH + "/resume-preview", json=spec)
        assert response.status_code == 200, response.text
        quote = response.json()
        assert quote["approval_digest"] == digest
        assert quote["completed"] == completed
        assert quote["remaining_requests"] == 4 - completed
        assert quote["remaining_hold_usd"] == f"0.0{4 - completed}0000"
        assert quote["hold_usd"] == "0.040000"
        assert QUESTIONS[0] not in response.text
        assert before == api.get(PATH).json()
        assert len(wire["requests"]) == completed
        for i in range(completed, 4):
            send(api, spec, digest, i).raise_for_status()
        assert send(api, spec, digest, completed).status_code == 409
        assert api.post(PATH + "/resume-preview", json=spec).status_code == 409
        history = api.get(PATH).json()["items"]
        assert len(history) == 1 and not history[0]["can_resume"]
        card = vote(api, spec).json()
        assert card["total"] == 2 and card["reviewed"] == int(completed >= 2)
        assert [req["model"] for _, req, _ in wire["requests"]] == ["variant-0", "variant-1"] * 2


def test_resume_requires_original_approval_and_access(settings, wire, monkeypatch):
    spec = setup(settings, wire)
    path = PATH + "/resume-preview"
    with client(settings) as api:
        digest = approve(api, spec)
        send(api, spec, digest, 0).raise_for_status()
        for patch in (
            {"prompts": QUESTIONS[::-1]},
            {"prompts": [QUESTIONS[0], "Changed context"]},
            {"prompts": QUESTIONS[:1]},
            {"models": MODELS[::-1]},
            {"evidence_kind": "customer"},
        ):
            result = api.post(path, json=spec | patch)
            assert result.status_code == 409
            assert digest not in result.text and QUESTIONS[0] not in result.text
        with monkeypatch.context() as context:
            context.setattr(source_api, "review_actor", lambda request: "other-operator")
            run = api.get(PATH).json()["items"][0]
            assert not run["can_resume"] and run["resume_blocked"] == "operator"
            assert api.post(path, json=spec).status_code == 409
            assert send(api, spec, digest, 1).status_code == 409
        with monkeypatch.context() as context:
            context.setattr(source_api, "profile_header", lambda *args, **kw: "b" * 64)
            assert api.post(path, json=spec).status_code == 409
        real_endpoint = InferenceService.endpoint

        def changed(self, name, **kwargs):
            profile = real_endpoint(self, name, **kwargs)
            if name == MODELS[0]:
                profile["config"]["base_url"] = "https://changed.example"
            return profile

        with monkeypatch.context() as context:
            context.setattr(InferenceService, "endpoint", changed)
            assert api.post(path, json=spec).status_code == 409
        api.app.state.synthetic_only = True
        assert api.post(path, json=spec).status_code == 403
        assert len(wire["requests"]) == 1


@pytest.mark.parametrize("loss", ["revoked", "expired", "missing-source"])
def test_resume_checks_consent_again_before_sending_second_half(settings, wire, loss):
    spec = setup(settings, wire)
    with client(settings) as api:
        digest = approve(api, spec)
        send(api, spec, digest, 0).raise_for_status()
        api.post(PATH + "/resume-preview", json=spec).raise_for_status()
        traces = TraceService(settings)
        with traces.store.connection() as db:
            trace_id = db.execute("SELECT id FROM traces").fetchone()[0]
        assert api.get(PATH).json()["items"][0]["can_resume"]
        if loss == "revoked":
            trace = traces.get(trace_id)
            traces.revoke(
                trace_id, TraceRevocation(digest=trace["digest"], reason="consent_withdrawn")
            )
        else:
            with traces.store.connection() as db:
                if loss == "expired":
                    db.execute(
                        "UPDATE traces SET expires_at=? WHERE id=?",
                        ("2000-01-01T00:00:00Z", trace_id),
                    )
                else:
                    db.execute("DELETE FROM comparison_trace_sources")
        history = api.get(PATH)
        current = history.json()["items"][0]
        assert not current["can_resume"] and current["resume_blocked"] == "missing_reply"
        assert QUESTIONS[0] not in history.text and "What day works?" not in history.text
        assert api.post(PATH + "/resume-preview", json=spec).status_code == 409
        assert send(api, spec, digest, 1).status_code == 409
        assert api.get(PATH).json()["items"][0]["claimed"] == 1
        assert len(wire["requests"]) == 1
