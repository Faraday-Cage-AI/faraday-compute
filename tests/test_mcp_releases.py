"""Monitor a staged release through the same stdio boundary as a workspace client."""

import asyncio
from copy import deepcopy

import httpx
from test_rollouts import ROOT, grade, replay, send, transition
from test_rollouts import aws_managed as aws_managed
from test_rollouts import pair as pair
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.mcp.operator import Operator
from faraday_compute.mcp.server import call


def test_monitor_release_uses_observed_state_with_no_mutations(pair):
    api, runs, primary, candidate, calls = pair
    stage = transition(api, candidate, "shadow")
    check = replay(api, stage).json()
    assert check["passed"]
    shadow = api.get(ROOT, params={"shadow_request_id": check["request_id"]}).json()
    assert shadow["shadow_check"] == shadow["recent_shadow_checks"][0]
    projected, _ = probe(shadow, {"name": "orders"})
    assert projected.structured_content["metrics"]["shadow"]["correct"] == 1
    assert check["request_id"] not in str(projected)
    assert "recent_shadow_checks" not in str(projected)
    stage = transition(api, candidate)
    rid, response = send(api, stage, "candidate")
    assert response.status_code == 200
    before = api.get(ROOT).json()

    async def read():
        async with stdio(remote, runs.settings) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["monitor_release"].annotations.read_only_hint
            cap = await tool(client, "capabilities")
            assert "monitor_release" not in cap["requires_approval"]
            directory = await tool(client, "monitor_release")
            assert directory["items"] == [
                dict(name="orders", enabled=True, revision=stage["revision"], has_rollout=True)
            ]
            query = dict(name="orders", expected_revision=stage["revision"])
            result = await tool(client, "monitor_release", **query)
            assert result["baseline"] == primary and result["candidate"] == candidate
            assert result["stage"] == "canary" and result["candidate_percent"] == 10
            assert result["workspace_id"] == "home" and result["compute_target"] == "default"
            assert result["metrics"]["candidate"]["service_timed"] == 1
            status = await tool(client, "inference_status", request_id=rid)
            assert result["metrics"]["candidate"]["service_p95_ms"] == status["service_ms"]
            assert result["blockers"] == ["More reviewed outcomes needed"]
            for item in [
                rid,
                "private example",
                "customer question",
                "operator-token",
                "Isolated deployment check",
                "approval_sha256",
                "approval_ref",
            ]:
                assert item not in str(result) and item not in str(directory)
            for bad in [
                {"expected_revision": 1},
                {"name": "orders", "expected_revision": 1},
                {"name": "../other"},
                {"name": "orders", "after": "a"},
                {"name": "orders", "action": "advance"},
                {"compute_target": "another"},
            ]:
                await refused(client, "monitor_release", **bad)
            assert api.get(ROOT).json() == before and len(calls) == 2
            assert grade(api, stage, rid).json()["passed"]
            updated = await tool(client, "monitor_release", **query)
            assert not updated["blockers"] and updated["metrics"]["candidate"]["correct"] == 1
            rolled = transition(api, candidate, "rollback")
            await refused(client, "monitor_release", **query)
            state = await tool(client, "monitor_release", name="orders")
            assert state["stage"] == "no_rollout" and state["endpoint"] == primary
            assert state["revision"] == rolled["revision"] and "metrics" not in state
            assert len(calls) == 2

    with operator(runs.settings, active_app=api.app) as remote:
        asyncio.run(read())


def probe(record, args, workspace="home", *, private=False):
    paths = []

    def handle(request):
        paths.append((request.method, request.url.raw_path.decode()))
        if request.url.path.endswith("/session"):
            return httpx.Response(
                200, json=dict(tenant=workspace, role="operator", method="operator_token")
            )
        return httpx.Response(200, json=record)

    async def run():
        op = Operator(
            "http://127.0.0.1",
            "x" * 40,
            workspace,
            transport=httpx.MockTransport(handle),
            private_studio=private,
        )
        async with op.http:
            return await call(op, "monitor_release", args)

    reply = asyncio.run(run())
    assert all(method == "GET" for method, _ in paths)
    assert "private-canary" not in str(reply)
    return reply, [path for _, path in paths]


def test_paging_stays_scoped_and_only_projects_verified_names():
    page = dict(
        items=[
            dict(
                name="orders",
                enabled=False,
                endpoint="v2",
                revision=4,
                actor="private-canary",
                reason="private-canary",
                target=dict(config="private-canary"),
            )
        ],
        errors=[dict(name="payments", detail="private-canary")],
        next_cursor="payments",
    )
    reply, paths = probe(page, {"after": "billing"})
    assert paths == ["/v1/session", "/v1/inference/aliases?after=billing"]
    assert reply.structured_content["next_cursor"] == "payments"
    assert reply.structured_content["unverified_count"] == 1
    assert reply.structured_content["items"] == [
        dict(name="orders", enabled=False, revision=4, has_rollout=False)
    ]
    assert probe(page, {"after": "payments"})[0].is_error
    assert probe(dict(page, next_cursor="elsewhere"), {})[0].is_error
    assert probe(page, {}, private=True)[1] == []
    other, paths = probe(page, {"name": "orders"}, "ws-" + "a" * 16)
    assert other.is_error and paths == ["/w/ws-" + "a" * 16 + "/v1/session"]


def test_old_dispatch_only_results_and_unknown_release_evidence():
    target = "managed-" + "a" * 32
    candidate = "managed-" + "b" * 32
    snapshot = dict(
        name="orders",
        enabled=False,
        revision=3,
        endpoint=target,
        observed=dict(
            percent=0,
            candidate=dict(endpoint=candidate),
            baseline=dict(endpoint=target),
            policy=dict(min_samples=1, min_score=1.0, max_error_rate=0.0, max_p95_ms=100),
        ),
        attempts=[dict(actor="private-canary", desired=dict(percent=50))],
        health=dict(
            metrics=dict(
                shadow=dict(
                    lane="shadow",
                    total=1,
                    failures=0,
                    pending=0,
                    reviewed=1,
                    missing_reviews=0,
                    correct=1,
                    timed=1,
                    p95_ms=36.1,
                )
            ),
            blockers=[],
            needs_review=[],
        ),
    )
    args = {"name": "orders"}
    status = probe(snapshot, args)[0].structured_content
    assert status["candidate_percent"] == 0 and not status["enabled"]
    assert status["metrics"]["shadow"]["service_p95_ms"] is None
    assert status["stage"] == "shadow" and "attempts" not in status
    blocked = probe(dict(snapshot, monthly_blocker="project"), args)[0].structured_content
    assert blocked["blockers"] == [
        "Monthly project budget cannot cover one request. Review Budgets."
    ]
    assert probe(dict(snapshot, monthly_blocker="private-canary"), args)[0].is_error
    delayed = deepcopy(snapshot)
    delayed["observed"]["policy"]["max_service_p95_ms"] = 500
    delayed["health"]["blockers"] = ["Server timing including queue time is incomplete"]
    assert probe(delayed, args)[0].structured_content["blockers"] == delayed["health"]["blockers"]
    timing = delayed["health"]["metrics"]["shadow"]
    timing.update(service_timed=1, service_p50_ms=1300, service_p95_ms=1300)
    delayed["health"]["blockers"] = ["Server p95 including queue time exceeds the limit"]
    measured = probe(delayed, args)[0].structured_content
    assert measured["blockers"] == delayed["health"]["blockers"]
    assert measured["metrics"]["shadow"]["service_p95_ms"] == 1300
    assert measured["metrics"]["shadow"]["p95_ms"] == 36.1
    delayed["observed"]["percent"] = 100
    delayed["endpoint"] = candidate
    timing["lane"] = "candidate"
    delayed["health"]["metrics"] = {"candidate": timing}
    assert probe(delayed, args)[0].structured_content["stage"] == "full"
    delayed["health"]["metrics"]["baseline"] = dict(timing, lane="baseline")
    assert probe(delayed, args)[0].is_error
    for key, value in [
        ("name", "another"),
        ("revision", True),
        ("endpoint", candidate),
        ("health", None),
    ]:
        assert probe(dict(snapshot, **{key: value}), args)[0].is_error
    for patch in [
        dict(reviewed=2),
        dict(lane="baseline"),
        dict(p95_ms=-1),
        dict(service_timed=1),
        dict(service_p50_ms=0, service_p95_ms=0, service_timed=1),
        dict(timed=0),
        dict(pending=1, reviewed=0, correct=0),
    ]:
        broken = deepcopy(snapshot)
        broken["health"]["metrics"]["shadow"].update(patch)
        assert probe(broken, args)[0].is_error
    snapshot["health"]["blockers"] = ["private-canary"]
    assert probe(snapshot, args)[0].is_error
