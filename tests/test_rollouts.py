"""Run real admission, accounting and router logic with isolated SageMaker doubles."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_inference_aliases import target
from test_managed_sagemaker import aws_managed as _aws
from test_managed_sagemaker import evaluating, exported
from test_workspace_budget import change
from test_workspace_mcp import managed_operator_settings

from faraday_compute.api import create_app
from faraday_compute.inference_aliases import AliasCreate
from faraday_compute.portability import Completion

aws_managed = _aws
ROOT = "/v1/inference/aliases/orders/rollout"
ALIAS = "/v1/inference/aliases/orders"
CHAT = "/v1/chat/completions"


@pytest.fixture
def pair(aws_managed, settings, tmp_path, monkeypatch, request):
    from test_reviewed_uploads import upload

    from faraday_compute import aws_inference, inference
    from faraday_compute.reviewed_uploads import ReviewedUpload, save_reviewed

    company = getattr(request, "param", True)
    runs, backend, cloud, request = aws_managed
    if company:
        # Fictional orders in a disposable database exercise the real reviewed-upload
        # path and policy validation. No external calls or actual customer records.
        backend.aws.customer_sft_only = True
        _, dataset = save_reviewed(
            ReviewedUpload.model_validate(upload()), settings, runs.profile, runs.files.sources
        )
        request = request.model_copy(
            update={"source": request.source.model_copy(update={"id": dataset["id"]})}
        )
    runs.profile.max_active_runs = 2
    runs.profile.max_reserved_usd = Decimal("25")
    destinations = []
    for i in range(2):
        job = request.model_copy(update={"id": uuid4(), "serving_requests": 200})
        fixture = runs, backend, cloud, job
        result, _ = evaluating(
            fixture, monkeypatch, prepared=exported(fixture, weights=f"isolated weights {i}")
        )
        runs.controller.tick(result["id"])
        saved = runs.journal.get(result["id"])
        assert saved["phase"] == "serving"
        destinations.append(saved["result"]["endpoint"]["model"])
    cfg = managed_operator_settings(settings, aws_managed, tmp_path, monkeypatch)
    with TestClient(
        create_app(replace(cfg, apply_enabled=True)),
        headers={"Authorization": "Bearer " + settings.token},
    ) as api:
        managed = api.app.state.managed_runs
        monkeypatch.setattr(backend, "runs", managed)
        service = managed.inference
        service.aliases.create(AliasCreate(name="orders", **target(service, destinations[0])))
        deliveries = []

        def answer(endpoint, messages):
            deliveries.append((endpoint.name, messages[0]["content"]))
            return Completion("answer", prompt_tokens=2, completion_tokens=1, usage_reported=True)

        monkeypatch.setattr(inference, "AwsCompleter", lambda _: answer)
        monkeypatch.setattr(
            aws_inference.AwsConnection,
            "model_access",
            lambda self: dict(
                deployment_sha256="d" * 64, status="available", network_isolation=True
            ),
        )
        yield api, managed, *destinations, deliveries


def propose(api, candidate, action="shadow"):
    result = api.get(ROOT)
    assert result.status_code == 200, result.text
    body = dict(
        id=uuid4().hex,
        action=action,
        expected_digest=result.json()["digest"],
        reason="Isolated deployment check",
    )
    if action == "shadow":
        body.update(
            endpoint=candidate,
            policy=dict(min_samples=1, min_score=0.9, max_error_rate=0, max_p95_ms=1000),
        )
    return body


@pytest.mark.parametrize("pair", [False], indirect=True)
def test_synthetic_never_approves(pair):
    api, runs, primary, new, calls = pair
    plan = propose(api, new)
    res = api.post(ROOT + "/preview", json=plan)
    assert res.status_code == 409 and "customer" in res.text, res.text
    assert not calls
    assert api.get(ALIAS).json()["endpoint"] == primary


def reviewed(api, body):
    res = api.post(ROOT + "/preview", json=body)
    assert res.status_code == 200, res.text
    return {**body, "approval_sha256": res.json()["approval_sha256"]}


def transition(api, new, action="advance"):
    body = reviewed(api, propose(api, new, action))
    res = api.post(ROOT + "/apply", json=body)
    assert res.status_code == 200 and res.json()["status"] == "applied", res.text
    assert api.post(ROOT + "/apply", json=body).json() == res.json()
    return api.get(ROOT).json()


def replay(api, route):
    return api.post(
        ROOT + "/shadow",
        json=dict(
            id=uuid4().hex,
            expected_digest=route["digest"],
            prompt="private example",
            expected="answer",
            max_tokens=4,
        ),
    )


def test_rollout(pair):
    api, runs, primary, new, calls = pair
    route = transition(api, new, "shadow")
    assert route["observed"]["percent"] == 0
    assert not calls
    result = replay(api, route)
    assert result.status_code == 200, result.text
    assert result.json()["passed"] and "answer" not in result.text
    assert calls == [(new, "private example")]
    route = transition(api, new)
    assert route["observed"]["percent"] == 10
    final = transition(api, new, "rollback")
    assert final["endpoint"] == primary and final["observed"] is None


def test_monthly_cap_blocks_shadow_before_verification_and_without_a_hold(pair, monkeypatch):
    from faraday_compute import rollout_evidence

    api, runs, primary, new, calls = pair
    proposal = propose(api, new)
    approved = reviewed(api, proposal)
    change(runs.store, "0")
    monkeypatch.setattr(rollout_evidence, "verify", lambda _: pytest.fail("unexpected AWS check"))
    for action, data in (("preview", proposal), ("apply", approved)):
        res = api.post(f"{ROOT}/{action}", json=data)
        assert res.status_code == 409 and "Monthly workspace" in res.text
    state = api.get(ROOT).json()
    assert state["endpoint"] == primary and state["observed"] is None and not state["attempts"]
    assert not calls and not runs.inference.requests()


def test_monthly_cut_during_verification_preserves_the_route_and_retry_receipt(pair, monkeypatch):
    from faraday_compute import rollout_evidence

    api, runs, primary, new, calls = pair
    shadow = transition(api, new, "shadow")
    assert replay(api, shadow).json()["passed"]
    approved = reviewed(api, propose(api, new, "advance"))
    before = runs.inference.requests()
    with monkeypatch.context() as mp:
        mp.setattr(rollout_evidence, "verify", lambda _: change(runs.store, "0"))
        failed = api.post(ROOT + "/apply", json=approved).json()
    assert failed["status"] == "failed" and "Monthly workspace" in failed["outcome"]["reason"]
    blocked = api.get(ROOT).json()
    assert blocked["monthly_blocker"] == "workspace" and not blocked["health"]["blockers"]
    assert blocked["digest"] == shadow["digest"] and blocked["endpoint"] == primary
    assert blocked["observed"]["percent"] == 0
    for action in ("advance", "rollback"):
        res = api.post(ROOT + "/preview", json=propose(api, new, action))
        assert res.status_code == 409 and "Monthly workspace" in res.text
    change(runs.store, "100", expected_revision=1)
    assert api.post(ROOT + "/apply", json=approved).json() == failed
    assert api.get(ROOT).json()["monthly_blocker"] is None
    assert transition(api, new)["observed"]["percent"] == 10
    assert runs.inference.requests() == before and len(calls) == 1


def send(api, route, lane, **headers):
    from faraday_compute.release_routing import select_lane

    stage = route["observed"]
    rid = str(uuid4())
    for _ in range(1000):
        if not stage or select_lane(stage, rid) == lane:
            break
        rid = str(uuid4())
    else:
        pytest.fail("No request assigned to the expected lane")
    response = api.post(
        CHAT,
        headers={
            "Idempotency-Key": rid,
            "X-Faraday-Queue-Seconds": "1",
            "X-Faraday-Alias-Digest": route["digest"],
            **headers,
        },
        json=dict(
            model="orders", messages=[dict(role="user", content="customer question")], max_tokens=4
        ),
    )
    return rid, response


def grade(api, route, rid, passed=True):
    return api.post(
        ROOT + "/reviews", json=dict(expected_digest=route["digest"], request_id=rid, passed=passed)
    )


def test_routing_and_quality_requirements_at_every_stage(pair):
    api, runs, primary, new, calls = pair
    route = transition(api, new, "shadow")
    _, res = send(api, route, "baseline")
    assert res.status_code == 200 and res.json()["faraday"]["endpoint"] == primary, res.text
    assert calls == [(primary, "customer question")]
    assert api.post(ROOT + "/preview", json=propose(api, new, "advance")).status_code == 409
    assert replay(api, route).json()["passed"]
    for percent in (10, 50, 100):
        last = route
        route = transition(api, new)
        assert route["observed"]["percent"] == percent
        assert (
            send(api, last, "baseline" if last["observed"]["percent"] < 100 else "candidate")[
                1
            ].status_code
            == 409
        )
        if percent < 100:
            other, res = send(api, route, "baseline")
            assert res.status_code == 200 and res.json()["faraday"]["endpoint"] == primary, res.text
            assert grade(api, route, other).status_code == 409
        rid, res = send(api, route, "candidate")
        assert res.status_code == 200 and res.json()["model"] == "orders", res.text
        assert res.json()["faraday"]["endpoint"] == new
        assert calls[-1] == (new, "customer question")
        health = api.get(ROOT).json()["health"]
        assert health["needs_review"][0]["request_id"] == rid
        assert health["metrics"]["candidate"]["p95_ms"] is not None
        assert api.post(ROOT + "/preview", json=propose(api, new, "advance")).status_code == 409
        assert grade(api, route, rid).json()["passed"]
        assert grade(api, route, rid).json()["passed"]
        assert grade(api, route, rid, False).status_code == 409
    final = transition(api, new)
    assert final["observed"] is None and final["endpoint"] == new
    assert send(api, final, None)[1].json()["faraday"]["endpoint"] == new
    assert (
        api.post(
            ALIAS + "/rollback",
            json=dict(
                expected_digest=final["digest"], to_revision=3, reason="Try to restore the canary"
            ),
        ).status_code
        == 409
    )
    assert "customer question" not in str(final) and "private example" not in str(final)
    assert all(a["actor"] == "operator-token" for a in final["attempts"])


def test_failed_apply_never_routes_and_repeated_attempt_cannot_overwrite(pair, monkeypatch):
    from faraday_compute.aws_inference import AwsConnection

    api, runs, primary, new, calls = pair
    approval = reviewed(api, propose(api, new))
    for mutation in (
        {"reason": "Changed reason"},
        {"policy": dict(approval["policy"], min_samples=2)},
    ):
        assert api.post(ROOT + "/apply", json={**approval, **mutation}).status_code == 409
    with monkeypatch.context() as mp:
        mp.setattr(
            AwsConnection,
            "model_access",
            lambda _: dict(status="available", deployment_sha256="f" * 64, network_isolation=True),
        )
        res = api.post(ROOT + "/apply", json=approval)
    assert res.json()["status"] == "failed", res.text
    assert api.post(ROOT + "/apply", json=approval).json() == res.json()
    view = api.get(ROOT).json()
    assert view["revision"] == 1 and view["observed"] is None and view["endpoint"] == primary
    assert view["attempts"] == [res.json()] and not calls
    assert transition(api, new, "shadow")["revision"] == 2


def test_racing_pause_and_broken_candidate_allow_rollback(pair, monkeypatch):
    from faraday_compute import rollout_evidence
    from faraday_compute.inference_aliases import AliasState

    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    assert replay(api, stage).json()["passed"]
    stage = transition(api, new)
    assert (
        api.post(
            ALIAS + "/promote",
            json=dict(expected_digest=stage["digest"], **target(runs.inference, new)),
        ).status_code
        == 409
    )
    rid, _ = send(api, stage, "candidate")
    assert grade(api, stage, rid).json()["passed"]
    approval = reviewed(api, propose(api, new, "advance"))

    def pause(_):
        runs.inference.aliases.change(
            "orders",
            AliasState(expected_digest=stage["digest"], enabled=False, reason="Emergency pause"),
        )

    with monkeypatch.context() as mp:
        mp.setattr(rollout_evidence, "verify", pause)
        result = api.post(ROOT + "/apply", json=approval)
        assert result.json()["status"] == "failed", result.text
    assert api.get(ROOT).json()["observed"]["percent"] == 10
    runs.inference.set_enabled(new, False)
    paused = api.get(ROOT).json()
    resume = dict(expected_digest=paused["digest"], enabled=True, reason="Check both targets")
    assert api.post(ALIAS + "/state", json=resume).status_code == 409
    assert api.get(ROOT).json()["digest"] == paused["digest"]
    final = transition(api, new, "rollback")
    assert final["observed"] is None and final["endpoint"] == primary and not final["enabled"]
    assert send(api, final, None)[1].status_code == 403


def test_failed_quality_blocks_more_traffic(pair):
    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    assert replay(api, stage).json()["passed"]
    stage = transition(api, new)
    rid, _ = send(api, stage, "candidate")
    assert not grade(api, stage, rid, False).json()["passed"]
    res = api.post(ROOT + "/preview", json=propose(api, new, "advance"))
    assert res.status_code == 409 and "quality" in res.text
    runs.inference.set_enabled(new, False)
    final = transition(api, new, "rollback")
    assert send(api, final, None)[1].json()["faraday"]["endpoint"] == primary


def test_denied_candidate_never_consumes_a_hold_and_failures_count(pair, monkeypatch):
    from faraday_compute import inference
    from faraday_compute.inference_credentials import InferenceCredentialSpec

    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    assert replay(api, stage).json()["passed"]
    stage = transition(api, new)
    service = runs.inference
    profile = service.endpoint(primary)
    grant = InferenceCredentialSpec.model_validate(
        dict(
            request_id=str(uuid4()),
            name="limited-app",
            project=profile["budget"]["config"]["project"],
            models=[
                dict(
                    endpoint=primary,
                    digest=profile["digest"],
                    budget_digest=profile["budget"]["digest"],
                )
            ],
            approval_ref="Isolated application check",
            max_usd="1.00",
        )
    )
    credential = service.credentials.issue(grant, "test")
    auth = {"Authorization": "Bearer " + credential["token"]}
    assert api.get(ROOT, headers=auth).status_code in {401, 403}
    assert send(api, stage, "candidate", **auth)[1].status_code == 403
    assert not api.get(ROOT).json()["health"]["metrics"]
    _, reply = send(api, stage, "baseline", **auth)
    assert reply.status_code == 200
    receipt = reply.json()["faraday"]
    assert receipt["service_ms"] >= receipt["elapsed_ms"] and "rollout_lane" not in receipt
    assert calls == [(new, "private example"), (primary, "customer question")]

    def failed(*args, **kwargs):
        raise OSError("No reply")

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: failed)
    rid, res = send(api, stage, "candidate")
    assert res.status_code == 502, res.text
    assert grade(api, stage, rid).status_code == 409
    health = api.get(ROOT).json()["health"]
    metrics = health["metrics"]["candidate"]
    assert metrics["failures"] == 1
    assert metrics["service_timed"] == 1 and metrics["service_p95_ms"] >= metrics["p95_ms"]
    assert "Error rate exceeds the limit" in health["blockers"]
    assert transition(api, new, "rollback")["endpoint"] == primary


def test_operator_demotion_during_verification_cancels_switch(pair, monkeypatch):
    from faraday_compute import rollout_evidence
    from faraday_compute.rollouts import Approval, Proposal, Rollouts
    from faraday_compute.workspaces import HOME, workspace_realm

    api, runs, primary, new, calls = pair
    member = uuid4().hex
    actor = "qualify@example.invalid"
    scope = workspace_realm(runs.settings)
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "INSERT INTO control.workspace_members VALUES (?,?,?,?,'operator','active',NULL,0)",
            (scope, HOME, actor, member),
        )
    service = Rollouts(runs, member)
    body = propose(api, new)
    plan = service.preview("orders", Proposal(**body), actor)

    def revoke(_):
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "UPDATE control.workspace_members SET role='viewer' WHERE id=? AND realm=?",
                (member, scope),
            )

    monkeypatch.setattr(rollout_evidence, "verify", revoke)
    result = service.apply(
        "orders", Approval(**body, approval_sha256=plan["approval_sha256"]), actor
    )
    assert result["status"] == "failed" and result["actor"] == actor
    assert api.get(ROOT).json()["revision"] == 1


def test_lost_verification_resumes_only_while_review_is_current(pair, monkeypatch):
    from faraday_compute import rollout_evidence
    from faraday_compute.inference_aliases import AliasState

    api, runs, primary, new, calls = pair

    class Interrupted(BaseException):
        pass

    def crash(_):
        raise Interrupted()

    approval = reviewed(api, propose(api, new))
    with monkeypatch.context() as mp:
        mp.setattr(rollout_evidence, "verify", crash)
        from faraday_compute.rollouts import Approval, Rollouts

        with pytest.raises(Interrupted):
            Rollouts(runs).apply("orders", Approval(**approval), "operator-token")
    assert api.get(ROOT).json()["attempts"][0]["status"] == "checking"
    runs.inference.aliases.change(
        "orders",
        AliasState(
            expected_digest=approval["expected_digest"], enabled=False, reason="Hold deployment"
        ),
    )
    assert api.post(ROOT + "/apply", json=approval).json()["status"] == "failed"
    assert api.get(ROOT).json()["observed"] is None


def test_later_success_cannot_replace_unreviewed_first_request(pair):
    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    assert replay(api, stage).json()["passed"]
    stage = transition(api, new)
    first, _ = send(api, stage, "candidate")
    later, _ = send(api, stage, "candidate")
    assert grade(api, stage, later).json()["passed"]
    health = api.get(ROOT).json()["health"]
    assert health["metrics"]["candidate"]["missing_reviews"] == 1
    assert "More reviewed outcomes needed" in health["blockers"]
    assert grade(api, stage, first).json()["passed"]
    assert transition(api, new)["observed"]["percent"] == 50


def test_held_out_file_and_latency_are_checked_at_apply(pair, monkeypatch):
    import time

    from faraday_compute import inference

    api, runs, primary, new, calls = pair
    proposal = propose(api, new)
    proposal["policy"]["max_p95_ms"] = 1
    approval = reviewed(api, proposal)
    with monkeypatch.context() as mp:
        held_out = runs.files.held_out
        mp.setattr(runs.files, "held_out", lambda run: (held_out(run)[0], "0" * 64))
        denied = api.post(ROOT + "/apply", json=approval)
        assert denied.status_code == 409 and "held-out" in denied.text
    assert api.get(ROOT).json()["observed"] is None
    assert api.post(ROOT + "/apply", json=approval).json()["status"] == "applied"
    stage = api.get(ROOT).json()

    def slow(*args, **kwargs):
        time.sleep(0.015)
        return Completion("answer", prompt_tokens=2, completion_tokens=1, usage_reported=True)

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: slow)
    assert replay(api, stage).json()["passed"]
    assert any("Latency" in msg for msg in api.get(ROOT).json()["health"]["blockers"])
    assert api.post(ROOT + "/preview", json=propose(api, new, "advance")).status_code == 409
    assert transition(api, new, "rollback")["endpoint"] == primary


def test_late_failure_after_preview_blocks_approval(pair, monkeypatch):
    from faraday_compute import inference

    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    assert replay(api, stage).json()["passed"]
    approval = reviewed(api, propose(api, new, "advance"))

    def bad(*args, **kwargs):
        return Completion("incorrect", prompt_tokens=2, completion_tokens=1, usage_reported=True)

    monkeypatch.setattr(inference, "AwsCompleter", lambda _: bad)
    assert not replay(api, stage).json()["passed"]
    assert api.post(ROOT + "/apply", json=approval).status_code == 409
    assert api.get(ROOT).json()["observed"]["percent"] == 0


def test_shadow_verdict_and_settlement_are_atomic(pair, monkeypatch):
    from faraday_compute import rollout_health
    from faraday_compute.store import Conflict

    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    rid = str(uuid4())
    request = dict(
        id=rid,
        expected_digest=stage["digest"],
        prompt="private input",
        expected="private reference",
        max_tokens=4,
    )
    save = rollout_health.record_grade

    def interrupted(*args):
        assert save(*args)["passed"] is False
        raise Conflict("Interrupted before commit")

    with monkeypatch.context() as mp:
        mp.setattr(rollout_health, "record_grade", interrupted)
        response = api.post(ROOT + "/shadow", json=request)
        assert response.status_code == 409 and "Interrupted" in response.text
    record = runs.inference.request(rid)
    assert record["status"] == "pending" and record["budget"]
    assert "private input" not in str(record) and "private reference" not in str(record)
    with runs.store.connection() as db:
        assert (
            db.execute(
                "SELECT verdict FROM rollout_observations WHERE request_id=?", (rid,)
            ).fetchone()["verdict"]
            is None
        )
    view = api.get(ROOT, params={"shadow_request_id": rid}).json()
    receipt = view["shadow_check"]
    assert receipt == view["recent_shadow_checks"][0]
    assert receipt["request_id"] == rid and receipt["status"] == "pending"
    assert receipt["passed"] is None
    health = view["health"]
    assert health["metrics"]["shadow"]["pending"] == 1 and health["blockers"]
    assert api.post(ROOT + "/shadow", json=request).status_code == 409
    assert calls == [(new, "private input")]


def test_shadow_commit_survives_a_lost_reply(pair, monkeypatch):
    from faraday_compute.store import Conflict

    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    rid = str(uuid4())
    request = dict(
        id=rid,
        expected_digest=stage["digest"],
        prompt="private input",
        expected="answer",
        max_tokens=4,
    )
    complete = runs.inference.complete

    def lost(*args, **kwargs):
        assert complete(*args, **kwargs)["passed"]
        raise Conflict("Lost reply")

    with monkeypatch.context() as mp:
        mp.setattr(runs.inference, "complete", lost)
        response = api.post(ROOT + "/shadow", json=request)
        assert response.status_code == 409 and "Lost reply" in response.text
    assert api.post(ROOT + "/shadow", json=request).status_code == 409
    assert runs.inference.request(rid)["status"] == "completed"
    view = api.get(ROOT, params={"shadow_request_id": rid}).json()
    assert view["shadow_check"]["passed"] is True
    assert view["shadow_check"] == dict(
        request_id=rid,
        stage_id=stage["observed"]["stage_id"],
        started_at=runs.inference.request(rid)["started_at"],
        status="completed",
        passed=True,
    )
    assert view["health"]["metrics"]["shadow"]["correct"] == 1
    assert view["health"]["blockers"] == []
    assert transition(api, new)["observed"]["percent"] == 10
    assert calls == [(new, "private input")]


def test_shadow_receipts_match_one_paid_check_even_after_other_traffic_and_rollback(pair):
    api, runs, primary, new, calls = pair
    stage = transition(api, new, "shadow")
    first = uuid4()
    response = api.post(
        ROOT + "/shadow",
        json=dict(
            id=first.hex,
            expected_digest=stage["digest"],
            prompt="private prompt",
            expected="private reference",
            max_tokens=4,
        ),
    )
    assert response.json()["passed"] is False
    live_id, live = send(api, stage, "baseline")
    assert live.status_code == 200
    ids = [replay(api, stage).json()["request_id"] for _ in range(5)]
    runs.inference.aliases.create(AliasCreate(name="other", **target(runs.inference, primary)))
    before = runs.inference.requests()
    active = api.get(ROOT).json()
    assert active["shadow_check"] is None
    assert [r["request_id"] for r in active["recent_shadow_checks"]] == ids[::-1]
    assert all(r["passed"] is True for r in active["recent_shadow_checks"])
    query = {"shadow_request_id": first.hex}
    view = api.get(ROOT, params=query).json()
    receipt = view["shadow_check"]
    assert receipt["request_id"] == str(first) and receipt["passed"] is False
    assert receipt["stage_id"] == stage["observed"]["stage_id"]
    assert view["health"] == active["health"]
    assert "private prompt" not in str(view) and "private reference" not in str(view)
    assert api.get(ROOT.replace("orders", "other"), params=query).json()["shadow_check"] is None
    for other in (uuid4().hex, live_id):
        assert api.get(ROOT, params={"shadow_request_id": other}).json()["shadow_check"] is None
    assert api.get(ROOT, params={"shadow_request_id": "bad"}).status_code == 422
    rollback = transition(api, new, "rollback")
    assert rollback["recent_shadow_checks"] == []
    assert api.get(ROOT, params=query).json()["shadow_check"] == receipt
    assert len(calls) == 7 and runs.inference.requests() == before
