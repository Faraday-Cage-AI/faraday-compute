import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_telemetry_instrumentation import policy
from test_trace_outcomes import credential

from faraday_compute.api import create_app
from faraday_compute.portable_runtime import content_digest
from faraday_compute.store import Conflict
from faraday_compute.telemetry import TraceClient, TraceContext
from faraday_compute.trace_models import TraceCapture, TraceRevocation
from faraday_compute.trace_relationships import related
from faraday_compute.traces import TraceService

HEADER = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


@pytest.mark.parametrize(
    "value",
    [
        None,
        5,
        "",
        HEADER.upper(),
        "ff" + HEADER[2:],
        HEADER + "-extra",
        HEADER[:-1],
        HEADER.replace("4bf92f3577b34da6a3ce929d0e0e4736", "0" * 32),
        HEADER.replace("00f067aa0ba902b7", "0" * 16),
        HEADER + "," + HEADER,
        HEADER + "\r\n",
        "01" + HEADER[2:] + "x",
        "01" + HEADER[2:] + "-" + "x" * 513,
    ],
)
def test_invalid_or_ambiguous_traceparent_is_ignored(value):
    assert TraceContext.from_traceparent(value) is None


def test_parent_headers_are_bounded_case_insensitive_and_strip_all_other_data():
    parent = TraceContext.from_headers(
        {
            "TraceParent": HEADER,
            "Authorization": "private-canary",
            "baggage": "private=canary",
            "tracestate": "private=canary",
        }
    )
    assert parent.headers() == {"traceparent": HEADER}
    assert parent.parent_span_id is None
    assert TraceContext.from_headers({"traceparent": HEADER, "TRACEPARENT": HEADER}) is None
    assert TraceContext.from_headers({"baggage": HEADER}) is None
    assert TraceContext.from_headers(None) is None
    future = TraceContext.from_traceparent("01" + HEADER[2:-2] + "09-future")
    assert future.headers() == parent.headers()
    unsampled = TraceContext.from_traceparent(HEADER[:-2] + "fe")
    assert unsampled.headers()["traceparent"].endswith("-00")
    child = parent.child()
    assert child.trace_id == parent.trace_id and child.parent_span_id == parent.span_id
    assert child.span_id != parent.span_id
    with pytest.raises(ValueError):
        parent.span_id = child.span_id
    with pytest.raises(ValueError):
        TraceContext(
            trace_id=parent.trace_id, span_id=parent.span_id, parent_span_id=parent.span_id
        )


def test_nested_workloads_and_explicit_service_boundary_preserve_context_without_permissions():
    delivered = []
    with (
        TraceClient(transport=lambda p: delivered.append(json.loads(p))) as client,
        TraceClient(transport=lambda p: delivered.append(json.loads(p))) as other_client,
    ):
        orders = client.workload(**policy(()))
        tools = client.workload(**{**policy(()), "workflow": "inventory-check"})
        other_project = client.workload(**{**policy(()), "project": "separate"})
        customer = client.workload(**{**policy(()), "evidence_kind": "customer"})
        remote = other_client.workload(**policy(()))
        assert orders.propagation_headers() == {}
        with orders.trace() as root:
            headers = tools.propagation_headers()
            assert TraceContext.from_headers(headers).span_id == root.context.span_id
            with tools.trace() as child:
                assert child.context.parent_span_id == root.context.span_id
            for independent in (other_project, customer, remote):
                assert independent.propagation_headers() == {}
                with independent.trace() as separate:
                    assert separate.context.trace_id != root.context.trace_id
            with remote.trace(parent=TraceContext.from_headers(headers)) as receiving:
                assert receiving.context.parent_span_id == root.context.span_id
                assert receiving.context.trace_id == root.context.trace_id
            with tools.trace(parent=None) as reset:
                assert reset.context.parent_span_id is None
                assert reset.context.trace_id != root.context.trace_id
        assert orders.propagation_headers() == tools.propagation_headers() == {}
        assert client.flush() and other_client.flush()
    assert len(delivered) == 7
    assert all(item["content"] is None and item["consent"] is None for item in delivered)


def test_async_contexts_do_not_cross_requests_and_survive_task_handoff():
    captured = []
    with TraceClient(transport=lambda p: captured.append(json.loads(p))) as client:
        work = client.workload(**policy(()))

        @work.observe
        async def child():
            await asyncio.sleep(0)
            return work.current_context()

        @work.observe
        async def parent():
            context = work.current_context()
            one, two = await asyncio.gather(child(), child())
            assert one.parent_span_id == two.parent_span_id == context.span_id
            return context.trace_id

        async def run():
            ids = await asyncio.gather(*(parent() for _ in range(20)))
            assert len(set(ids)) == 20 and work.current_context() is None
            ready = asyncio.Event()

            async def later():
                await ready.wait()
                return await child()

            with work.trace() as root:
                task = asyncio.create_task(later())
            ready.set()
            result = await task
            assert result.parent_span_id == root.context.span_id
            assert work.current_context() is None

        asyncio.run(run())
        assert client.flush()
    assert len(captured) == 62


def test_exception_parent_selector_and_stream_yields_restore_the_callers_context():
    captured, executed = [], []
    with TraceClient(transport=lambda p: captured.append(json.loads(p))) as client:
        work = client.workload(**policy(()))

        @work.observe(parent=lambda headers: TraceContext.from_headers(headers))
        def handler(headers):
            executed.append(1)
            assert work.current_context().parent_span_id == "00f067aa0ba902b7"
            raise LookupError("private-business-error")

        @work.observe(parent=lambda value: 123)
        def invalid_selector(value):
            executed.append(2)
            return value

        with work.trace() as root:
            with pytest.raises(LookupError):
                handler({"traceparent": HEADER})
            assert work.current_context() == root.context
            assert invalid_selector("unchanged") == "unchanged"

            def source():
                yield work.current_context()
                yield work.current_context()

            stream = work.stream(source())
            first = next(stream)
            assert first.parent_span_id == root.context.span_id
            assert work.current_context() == root.context
            assert next(stream) == first
            stream.close()
            assert work.current_context() == root.context
        assert work.current_context() is None and client.flush()
    assert executed == [1, 2] and len(captured) == 3
    assert "private-business-error" not in json.dumps(captured)


def test_manual_trace_scopes_capture_only_selected_tools():
    captured = []
    with TraceClient(transport=lambda p: captured.append(json.loads(p))) as client:
        work = client.workload(**policy())

        @work.tool(
            name="erp.lookup",
            description="Recorded fixture",
            arguments=lambda: {},
            result=lambda value: value,
        )
        def lookup():
            return {"ok": True}

        with work.trace():
            lookup()
        lookup()
        assert client.flush()
    assert len(captured) == 1 and len(captured[0]["content"]["calls"]) == 1


def capture(context=None, **changes):
    return TraceCapture.model_validate(
        {**policy(()), "trace_id": str(uuid4()), "context": context, **changes}
    )


def test_async_stream_restores_parent_on_yield_and_cancellation_without_tool_capture():
    captured, selected = [], []
    with TraceClient(transport=lambda p: captured.append(json.loads(p))) as client:
        work = client.workload(**policy())

        @work.tool(
            name="fixture.lookup",
            description="Synthetic lookup",
            arguments=lambda: selected.append("arguments") or {},
            result=lambda value: selected.append("result") or value,
        )
        def lookup():
            return {"ok": True}

        async def run():
            with work.trace() as outer:
                entered, ids = asyncio.Event(), []

                async def source():
                    ids.append(work.current_context().span_id)
                    lookup()
                    yield "first"
                    entered.set()
                    await asyncio.Event().wait()

                stream = work.astream(source())
                assert await anext(stream) == "first"
                assert work.current_context() == outer.context
                task = asyncio.create_task(anext(stream))
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
                await stream.aclose()
                assert work.current_context() == outer.context
                assert ids[0] != outer.context.span_id
            assert work.current_context() is None

        asyncio.run(run())
        assert client.flush()
    assert selected == [] and len(captured) == 2
    stream_capture, root_capture = captured
    assert stream_capture["outcome"] == "interrupted"
    assert stream_capture["content"] is None
    assert stream_capture["context"]["parent_span_id"] == root_capture["context"]["span_id"]


def test_legacy_payload_retry_keeps_the_pre_context_canonical_digest(settings):
    legacy = {
        **policy(()),
        "trace_id": "11111111-1111-4111-8111-111111111111",
        "request_id": None,
        "model": None,
        "release": None,
        "consent": None,
        "outcome": "completed",
        "duration_ms": None,
        "input_tokens": None,
        "output_tokens": None,
        "client_redactions": 0,
        "content": None,
    }
    body = TraceCapture.model_validate(legacy)
    assert body.model_dump(mode="json") == legacy
    service = TraceService(settings)
    first = service.record(body)
    assert first["digest"] == content_digest(legacy)
    # Upgrading an existing operator creates the index without rewriting old rows.
    with service.store.connection() as db:
        db.execute("DROP TABLE trace_contexts")
    restarted = TraceService(settings)
    assert restarted.record(TraceCapture.model_validate(legacy)) == first
    assert related(restarted, first["id"])["context"] is None


def test_related_work_handles_child_first_receipt_is_scoped_and_never_returns_content(settings):
    service = TraceService(settings)
    root_context = TraceContext.new()
    child_context = root_context.child()
    child = service.record(capture(child_context, workflow="inventory-check"))
    before = related(service, child["id"])
    assert before["missing_parents"] == [root_context.span_id]
    root = service.record(capture(root_context))
    grandchild = service.record(capture(child_context.child(), workflow="model-call"))
    service.record(capture(root_context, project="separate-project"))
    service.record(capture(root_context, evidence_kind="customer"))
    response = related(service, child["id"])
    assert response["total"] == 3 and not response["missing_parents"]
    assert {item["id"] for item in response["items"]} == {root["id"], child["id"], grandchild["id"]}
    assert all("content" not in item and "consent" not in item for item in response["items"])
    service.revoke(child["id"], TraceRevocation(digest=child["digest"], reason="not_useful"))
    result = related(service, child["id"])
    assert (
        next(item for item in result["items"] if item["id"] == child["id"])["status"] == "revoked"
    )
    assert service.get(child["id"])["body"]["content"] is None


def test_scoped_capture_and_duplicate_step_do_not_expand_permissions_or_quota(settings):
    service = TraceService(settings)
    data = capture(TraceContext.new())
    key = credential(service, data)
    with TestClient(create_app(settings)) as client:
        client.headers["Authorization"] = "Bearer " + key["token"]
        first = client.post("/v1/traces", json=data.model_dump(mode="json"))
        assert first.status_code == 201
        assert client.post("/v1/traces", json=data.model_dump(mode="json")).json() == first.json()
        duplicate = data.model_copy(update={"trace_id": uuid4()})
        assert client.post("/v1/traces", json=duplicate.model_dump(mode="json")).status_code == 409
        path = f"/v1/traces/{first.json()['id']}/related"
        assert client.get(path).status_code == 403
        client.headers.clear()
        assert client.get(path).status_code == 401
        client.headers["Authorization"] = "Bearer " + settings.token
        assert client.get(path).json()["total"] == 1
        assert client.get("/v1/trace-credentials").json()["items"][0]["used"] == 1


def test_related_metadata_reports_cycles_corruption_missing_rows_and_truncation(settings):
    service = TraceService(settings)
    root_context = TraceContext.new()
    root = service.record(capture(root_context))
    for _ in range(101):
        service.record(capture(root_context.child()))
    result = related(service, root["id"])
    assert result["total"] == 102 and result["truncated"] and len(result["items"]) == 100
    assert result["items"][0]["id"] == root["id"]
    peer_id = result["items"][1]["id"]
    with service.store.connection() as db:
        db.execute("UPDATE traces SET body='{}' WHERE id=?", (peer_id,))
    damaged = related(service, root["id"])
    assert damaged["errors"] == [
        {"id": peer_id, "error": "Trace relationship integrity check failed"}
    ]
    assert peer_id not in {item["id"] for item in damaged["items"]}
    with service.store.connection() as db:
        db.execute("DELETE FROM trace_contexts WHERE record_id=?", (root["id"],))
    with pytest.raises(Conflict, match="relationship integrity"):
        related(service, root["id"])
    a, b = TraceContext.new(), TraceContext.new()
    cycle = service.record(
        capture(TraceContext(trace_id=a.trace_id, span_id=a.span_id, parent_span_id=b.span_id))
    )
    service.record(
        capture(TraceContext(trace_id=a.trace_id, span_id=b.span_id, parent_span_id=a.span_id))
    )
    assert related(service, cycle["id"])["cycle_spans"] == sorted([a.span_id, b.span_id])


def test_concurrent_duplicate_span_commits_one_capture(settings):
    service = TraceService(settings)
    context = TraceContext.new()

    def send(_):
        try:
            return service.record(capture(context))["id"]
        except Conflict:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(send, range(8)))
    assert sum(value is not None for value in results) == 1
    assert len(service.list()["items"]) == 1
