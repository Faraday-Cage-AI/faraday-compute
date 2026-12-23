"""Real MCP transport over a disposable Studio workspace with evaluation-only replies."""

import asyncio
import json
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from test_access import access as access
from test_inference import wire as wire
from test_mcp_account import OWNER, Edge, read
from test_prompt_comparisons import QUESTIONS, setup, vote
from test_saved_prompt_results import complete
from test_workspace_mcp import operator, refused, stdio, tool

from faraday_compute.api import create_app
from faraday_compute.mcp import server
from faraday_compute.mcp.account import Account
from faraday_compute.mcp.operator import Operator
from faraday_compute.traces import TraceRevocation, TraceService


def test_stdio_reads_only_saved_reviews(access, wire):
    settings, sign, *_ = access
    one = setup(settings, wire)
    two = {**one, "run_id": str(uuid4())}
    run_ids = [one["run_id"], two["run_id"]]
    query = {"run_ids": run_ids}

    async def exercise(api):
        async with stdio(api, settings, max_hold=None) as client:
            listing = {t.name: t for t in (await client.list_tools()).tools}
            for name in ("list_prompt_reviews", "compare_saved_reviews"):
                assert listing[name].annotations.read_only_hint
                assert not listing[name].annotations.destructive_hint
            first = await tool(client, "list_prompt_reviews", limit=1)
            assert first["reviewer"] == "shared_operator"
            assert first["workspace_id"] == "home" and first["next_offset"] == 1
            second = await tool(client, "list_prompt_reviews", offset=1)
            items = [second["items"][0], first["items"][0]]
            assert [r["id"] for r in items] == run_ids
            assert all(r["prompt_count"] == 2 and r["completed"] == 4 for r in items)
            assert items[0]["comparison_key"] == items[1]["comparison_key"]
            assert "prompt_set" not in json.dumps(first)
            await refused(client, "compare_saved_reviews", run_ids=run_ids[:1])
            await refused(client, "compare_saved_reviews", run_ids=run_ids * 2)
            await refused(client, "compare_saved_reviews", **query, reviewer="canary")
            await refused(client, "compare_saved_reviews", **query, expected_workspace="other")
            data = await tool(client, "compare_saved_reviews", **query)
            assert all(
                text not in json.dumps(data)
                for text in [*QUESTIONS, "What day works?", "Private revision", "fixture-v1"]
            )
            assert data["model_requests_made"] == 0
            assert data["reviewer"] == "shared_operator"
            for item in data["items"]:
                assert item["status"] == "ready"
                for entry in item["models"]:
                    assert entry["accepted"] == 1 and entry["recorded_usd"] is None
                    assert entry["p95_ms"] >= entry["p50_ms"]
                    assert entry["criteria"]["tone"] == {"met": 1, "rated": 1}
            traces = TraceService(settings)
            with traces.store.connection() as db:
                identifier = db.execute(
                    "SELECT first_trace FROM prompt_reply_reviews WHERE run_id=? LIMIT 1",
                    (run_ids[0],),
                ).fetchone()[0]
            trace = traces.get(identifier)
            traces.revoke(
                identifier, TraceRevocation(digest=trace["digest"], reason="consent_withdrawn")
            )
            changed = await tool(client, "compare_saved_reviews", **query)
            removed, retained = changed["items"]
            assert removed["status"] == "unavailable" and removed["models"] is None
            assert retained == data["items"][1]

    async def check_company(app):
        owner = Account(
            settings.studio_origin,
            sign(),
            email=OWNER,
            transport=Edge(app=app),
            read_only=True,
        )
        try:
            await read(owner, "list_workspaces")
            personal = await read(owner, "compare_saved_reviews", workspace_id="home", **query)
            assert personal["reviewer"] == "company_sign_in"
            assert OWNER not in json.dumps(personal)
            assert all(
                r["status"] == "needs_review" and r["models"] is None for r in personal["items"]
            )
        finally:
            await owner.close()

    with TestClient(create_app(settings)) as api:
        api.headers["Authorization"] = "Bearer " + settings.token
        for spec in (one, two):
            complete(api, spec)
            pair = vote(api, spec).json()["pair"]
            choice = {"id": pair["id"], "choice": "neither", "revision": "Private revision"}
            next_pair = vote(api, spec, choice).json()["pair"]
            vote(
                api, spec, {"id": next_pair["id"], "choice": "tie", "criteria": {"tone": "tie"}}
            ).raise_for_status()
        asyncio.run(check_company(api.app))
        with operator(settings, active_app=api.app) as http:
            asyncio.run(exercise(http))
        assert len(wire["requests"]) == 8


@pytest.mark.parametrize(
    "bad",
    [
        "none",
        "wrong_id",
        "ineligible",
        "counts",
        "model_calls",
        "cost",
        "missing_cost",
        "latency",
        "partial",
    ],
)
def test_untrusted_operator_reply_is_filtered(settings, bad):
    ids = [str(uuid4()), str(uuid4())]
    score = dict(
        endpoint_digest="d" * 64,
        accepted=1,
        wins=0,
        p50_ms=2,
        p95_ms=2,
        recorded_usd=0.03,
        usd_per_accepted=0.03,
        criteria={"tone": {"met": 1, "rated": 1, "note": "canary"}},
        revision="canary",
    )
    data = dict(
        prompts=1,
        max_tokens=50,
        evidence_kind="synthetic",
        model_requests_made=0,
        notes="canary",
        items=[
            {
                "id": i,
                "created_at": "2026-12-20T10:00:00Z",
                "status": "ready",
                "prompt": "canary",
                "models": [dict(model=model, **score) for model in ("left", "right")],
            }
            for i in ids
        ],
    )
    first = data["items"][0]["models"][0]
    if bad == "cost":
        first["usd_per_accepted"] = 0.02
    if bad == "missing_cost":
        first["recorded_usd"] = None
    if bad == "latency":
        first["p95_ms"] = 1
    if bad == "partial":
        first["p50_ms"] = None
    if bad == "wrong_id":
        data["items"].reverse()
    if bad == "ineligible":
        data["items"][0]["status"] = "unavailable"
    if bad == "counts":
        data["items"][0]["models"][0]["accepted"] = 2
    if bad == "model_calls":
        data["model_requests_made"] = 1

    async def exercise():
        def respond(request):
            if request.url.path == "/v1/session":
                return httpx.Response(
                    200, json=dict(method="operator_token", role="operator", tenant=settings.tenant)
                )
            assert request.url.path == "/v1/data/prompt-comparisons/results"
            assert json.loads(request.content) == dict(run_ids=ids)
            return httpx.Response(200, json=data)

        op = Operator(
            "https://studio.example.com",
            settings.token,
            "home",
            transport=httpx.MockTransport(respond),
        )
        try:
            answer = await server.call(op, "compare_saved_reviews", dict(run_ids=ids))
            assert bool(answer.is_error) == (bad != "none")
            assert "canary" not in answer.content[0].text
        finally:
            await op.http.aclose()

    asyncio.run(exercise())
