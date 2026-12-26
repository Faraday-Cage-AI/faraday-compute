"""Admitted application traffic must stay inside reviewed grants across a release."""

import json
from uuid import uuid4

from test_inference_aliases import target
from test_mcp_releases import probe
from test_rollouts import ALIAS, CHAT, ROOT, grade, propose, replay, reviewed, send, transition
from test_rollouts import aws_managed as aws_managed
from test_rollouts import pair as pair

from faraday_compute import rollout_access, rollout_evidence
from faraday_compute.inference_aliases import AliasCreate
from faraday_compute.inference_credentials import InferenceCredentialSpec


def issue(runs, *endpoints, name="receiving-app", limit=20):
    service = runs.inference
    models = []
    for endpoint in endpoints:
        profile = service.endpoint(endpoint)
        models.append(
            dict(
                endpoint=endpoint,
                digest=profile["digest"],
                budget_digest=profile["budget"]["digest"],
            )
        )
    grant = InferenceCredentialSpec.model_validate(
        dict(
            request_id=str(uuid4()),
            name=name,
            project=profile["budget"]["config"]["project"],
            models=models,
            approval_ref="Isolated application check",
            max_usd="1.00",
            max_requests=limit,
        )
    )
    credential = service.credentials.issue(grant, "test")
    return credential["id"], {"Authorization": "Bearer " + credential["token"]}


def listed(api, headers):
    response = api.get("/v1/models", headers=headers)
    assert response.status_code == 200, response.text
    return {m["id"] for m in response.json()["data"]}


def test_check_before_shifting_an_existing_application_and_after_rotation(pair):
    api, runs, primary, new, calls = pair
    identifier, auth = issue(runs, primary)
    assert send(api, api.get(ROOT).json(), "baseline", **auth)[1].status_code == 200
    issue_row = dict(id=identifier, name="receiving-app", missing="candidate")
    blocked = dict(checked=1, issues=[issue_row])
    preview = api.post(ROOT + "/preview", json=propose(api, new))
    assert preview.json()["application_access"] == blocked
    route = transition(api, new, "shadow")
    assert "orders" in listed(api, auth)
    assert replay(api, route).json()["passed"]
    before = runs.inference.requests()
    snapshot = api.get(ROOT).json()
    assert snapshot["application_access"] == blocked
    assert not snapshot["health"]["blockers"]
    assert auth["Authorization"][7:] not in json.dumps(snapshot)
    result, _ = probe(snapshot, {"name": "orders"})
    assert result.structured_content["application_access"] == dict(
        checked=1, blocked=1, rollback_risk=0
    )
    assert result.structured_content["blockers"] == [rollout_access.MESSAGE]
    assert identifier not in str(result) and "receiving-app" not in str(result)
    invalid = dict(snapshot, application_access=dict(checked=0, issues=[issue_row]))
    assert probe(invalid, {"name": "orders"})[0].is_error
    response = api.post(ROOT + "/preview", json=propose(api, new, "advance"))
    assert response.status_code == 409 and rollout_access.MESSAGE in response.text
    assert runs.inference.requests() == before and len(calls) == 2
    assert api.get(ROOT).json() == snapshot

    # The replacement must support both lanes. Issuing it doesn't disable the old app.
    _, both = issue(runs, primary, new)
    assert send(api, route, "baseline", **both)[1].status_code == 200
    assert api.get(ROOT).json()["application_access"] == dict(checked=2, issues=[issue_row])
    runs.inference.credentials.revoke(identifier, "test")
    refreshed = api.get(ROOT).json()
    assert refreshed["digest"] == route["digest"]
    assert refreshed["application_access"] == dict(checked=1, issues=[])
    assert not probe(refreshed, {"name": "orders"})[0].structured_content["blockers"]
    canary = transition(api, new)
    assert "orders" in listed(api, both)
    for lane, endpoint in (("baseline", primary), ("candidate", new)):
        response = send(api, canary, lane, **both)[1]
        assert response.status_code == 200 and response.json()["faraday"]["endpoint"] == endpoint


def test_scope_and_mixed_route_discovery_follow_actual_grants(pair):
    api, runs, primary, new, calls = pair
    _, old = issue(runs, primary)
    _, candidate = issue(runs, new)
    _, both = issue(runs, primary, new)
    _, exhausted = issue(runs, primary, limit=1)
    runs.inference.aliases.create(AliasCreate(name="other", **target(runs.inference, primary)))
    for model in ("other", primary):
        body = dict(model=model, messages=[dict(role="user", content="unrelated")], max_tokens=4)
        assert api.post(CHAT, headers=old, json=body).status_code == 200
    route = transition(api, new, "shadow")
    assert send(api, route, "baseline", **exhausted)[1].status_code == 200
    assert replay(api, route).json()["passed"]
    assert api.get(ROOT).json()["application_access"] == dict(checked=0, issues=[])
    assert "orders" in listed(api, old) and "orders" not in listed(api, candidate)
    for percent in (10, 50, 100):
        route = transition(api, new)
        assert route["observed"]["percent"] == percent
        assert listed(api, old) == {primary, "other"}
        assert ("orders" in listed(api, candidate)) == (percent == 100)
        assert "orders" in listed(api, both)
        rid, reply = send(api, route, "candidate", **(candidate if percent >= 50 else both))
        assert reply.status_code == 200
        assert grade(api, route, rid).json()["passed"]
    summary = probe(api.get(ROOT).json(), {"name": "orders"})[0].structured_content
    assert summary["application_access"] == dict(checked=2, blocked=0, rollback_risk=1)
    assert not summary["blockers"]
    restored = transition(api, new, "rollback")
    assert restored["endpoint"] == primary
    assert "orders" in listed(api, old) and "orders" not in listed(api, candidate)


def test_access_is_rechecked_under_the_final_lock_and_rollback_is_independent(pair, monkeypatch):
    api, runs, primary, new, calls = pair
    identifier, old = issue(runs, primary)
    route = transition(api, new, "shadow")
    assert replay(api, route).json()["passed"]
    body = reviewed(api, propose(api, new, "advance"))

    def late_request(_):
        assert send(api, route, "baseline", **old)[1].status_code == 200

    with monkeypatch.context() as patch:
        patch.setattr(rollout_evidence, "verify", late_request)
        failed = api.post(ROOT + "/apply", json=body).json()
    assert failed["status"] == "failed" and failed["outcome"]["reason"] == rollout_access.MESSAGE
    snapshot = api.get(ROOT).json()
    assert snapshot["digest"] == route["digest"] and len(calls) == 2
    assert identifier not in json.dumps(snapshot["attempts"])
    runs.inference.credentials.revoke(identifier, "test")
    assert api.post(ROOT + "/apply", json=body).json() == failed
    split = transition(api, new)
    _, newer = issue(runs, primary)
    assert send(api, split, "baseline", **newer)[1].status_code == 200
    pause = dict(expected_digest=split["digest"], enabled=False, reason="Repair application access")
    paused = api.post(ALIAS + "/state", json=pause).json()
    resume = dict(pause, expected_digest=paused["digest"], enabled=True)
    assert api.post(ALIAS + "/state", json=resume).status_code == 409
    runs.inference.set_enabled(new, False)
    restored = transition(api, new, "rollback")
    assert not restored["enabled"] and restored["endpoint"] == primary
    assert (
        api.post(
            ALIAS + "/state", json=dict(resume, expected_digest=restored["digest"])
        ).status_code
        == 200
    )
    assert send(api, api.get(ROOT).json(), "baseline", **newer)[1].status_code == 200
    assert len(calls) == 4


def test_bad_grant_is_never_trusted_or_used_to_block_rollback(pair):
    api, runs, primary, new, calls = pair
    identifier, both = issue(runs, primary, new)
    stage = transition(api, new, "shadow")
    assert send(api, stage, "baseline", **both)[1].status_code == 200
    assert replay(api, stage).json()["passed"]
    with runs.store.connection() as db:
        db.execute("UPDATE inference_credentials SET digest=? WHERE id=?", ("0" * 64, identifier))
    snapshot = api.get(ROOT).json()
    assert snapshot["application_access"]["issues"] == [
        dict(id=identifier, name=None, missing="unverified")
    ]
    assert api.post(ROOT + "/preview", json=propose(api, new, "advance")).status_code == 409
    assert transition(api, new, "rollback")["endpoint"] == primary
    assert len(calls) == 2
