"""Real workflow behavior and review eligibility, with synthetic data only."""

import asyncio
import inspect
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from faraday_compute.api import create_app
from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.store import Conflict
from faraday_compute.telemetry import TraceClient
from faraday_compute.trace_models import TraceCapture, TraceReview
from faraday_compute.traces import TraceService


def policy(fields=("input", "output", "calls")):
    value = dict(
        project="synthetic",
        workflow="shipment-review",
        evidence_kind="synthetic",
        source_kind="code",
        source_ref="synthetic:order-service",
        code_revision="fixture-revision",
    )
    if fields:
        value["consent"] = dict(
            fields=list(fields),
            retention_days=1,
            redaction_ref="Synthetic fixture",
            policy=dict(
                tenant="demo",
                project="synthetic",
                principals=["operator"],
                approved_by="fixture-owner",
                rights_ref="Synthetic fixture",
                allowed_uses=["training", "evaluation"],
            ),
        )
    return value


@pytest.fixture
def delivered():
    items = []
    with TraceClient(transport=lambda payload: items.append(json.loads(payload))) as client:
        yield client, items


def tool(work, **selectors):
    return work.tool(
        name="erp.get_order",
        description="Read the selected order state",
        arguments=selectors.get("arguments", lambda order_id: {"order_id": order_id}),
        result=selectors.get("result", lambda order: {"credit_hold": order["credit_hold"]}),
    )


def test_selected_sync_workflow_snapshots_calls_and_preserves_behavior(delivered):
    client, items = delivered
    work = client.workload(**policy())
    executed = []
    state = {"credit_hold": True, "private_customer_note": object()}

    @tool(work)
    def lookup(order_id):
        """Return existing application state."""
        executed.append(order_id)
        return state

    @work.observe(
        input=lambda order_id: f"Can order {order_id} ship?", output=lambda answer: answer
    )
    def check_order(order_id):
        answer = "No, credit hold" if lookup(order_id)["credit_hold"] else "Yes"
        return answer

    assert check_order("1") == "No, credit hold"
    state["credit_hold"] = False
    assert lookup.__name__ == "lookup" and lookup.__doc__
    assert str(inspect.signature(lookup)) == "(order_id)"
    assert client.flush()
    assert executed == ["1"] and len(items) == 1
    assert items[0]["content"] == dict(
        input="Can order 1 ship?",
        output="No, credit hold",
        calls=[
            dict(
                name="erp.get_order",
                description="Read the selected order state",
                arguments={"order_id": "1"},
                result={"credit_hold": True},
            )
        ],
    )
    assert "private_customer_note" not in json.dumps(items)


@pytest.mark.parametrize("fields", [(), ("input",), ("output",), ("calls",)])
def test_only_selected_fields_evaluate_callbacks(delivered, fields):
    client, items = delivered
    work = client.workload(**policy(fields))
    selected = []
    opaque = object()

    def choose(field, value):
        selected.append(field)
        return value

    @tool(
        work,
        arguments=lambda obj: choose("arguments", {}),
        result=lambda obj: choose("result", None),
    )
    def action(obj):
        return obj

    @work.observe(
        input=lambda obj: choose("input", "Request"), output=lambda obj: choose("output", "Answer")
    )
    def workflow(obj):
        return action(obj)

    assert workflow(opaque) is opaque
    assert action(opaque) is opaque  # Outside an observed workflow: no selectors or new trace.
    assert client.flush() and len(items) == 1
    expected = ["input"] if "input" in fields else []
    expected += ["arguments", "result"] if "calls" in fields else []
    expected += ["output"] if "output" in fields else []
    assert selected == expected


@pytest.mark.parametrize("field", ["input", "output", "arguments", "result"])
def test_bad_selector_omits_all_content_without_retrying_application(delivered, field):
    client, items = delivered
    work = client.workload(**policy())
    executed = []

    def broken(*args, **kwargs):
        raise ValueError("private-selector-error")

    @tool(work, **({field: broken} if field in {"arguments", "result"} else {}))
    def lookup(order_id):
        executed.append(order_id)
        return {"credit_hold": True}

    @work.observe(
        input=broken if field == "input" else lambda key: "Request",
        output=broken if field == "output" else lambda answer: "Answer",
    )
    def workflow(key):
        return lookup(key)

    assert workflow("1") == {"credit_hold": True}
    assert executed == ["1"] and client.flush()
    assert items[0]["outcome"] == "completed" and items[0]["content"] is None
    assert client.stats()["suppressed_content"] == 1
    assert "private-selector-error" not in json.dumps(items)


def test_arguments_copied_before_business_mutation(delivered):
    client, items = delivered
    work = client.workload(**policy())

    @tool(work, arguments=lambda payload: payload)
    def mutate(payload):
        payload["order_id"] = "changed"
        return {"credit_hold": True}

    @work.observe
    def workflow():
        mutate({"order_id": "original"})

    workflow()
    assert client.flush()
    assert items[0]["content"]["calls"][0]["arguments"] == {"order_id": "original"}


def test_async_requests_are_isolated_and_calls_stay_in_sequence(delivered):
    client, items = delivered
    work = client.workload(**policy())

    @tool(work)
    async def lookup(order_id):
        await asyncio.sleep(0)
        return {"credit_hold": order_id.endswith("-a")}

    @work.observe(input=lambda key: key, output=lambda answer: answer)
    async def workflow(key):
        await lookup(key + "-a")
        await lookup(key + "-b")
        return key + " checked"

    async def run():
        return await asyncio.gather(*(workflow(str(i)) for i in range(25)))

    assert asyncio.run(run()) == [f"{i} checked" for i in range(25)]
    assert client.flush() and len(items) == 25
    for item in items:
        key = item["content"]["input"]
        assert [c["arguments"]["order_id"] for c in item["content"]["calls"]] == [
            key + "-a",
            key + "-b",
        ]
        assert item["content"]["output"] == key + " checked"
    assert len({item["trace_id"] for item in items}) == 25


def test_threads_do_not_cross_workflow_content(delivered):
    client, items = delivered
    work = client.workload(**policy())
    barrier = threading.Barrier(4)

    @tool(work)
    def lookup(order_id):
        barrier.wait(timeout=5)
        return {"credit_hold": True}

    @work.observe(input=lambda key: key)
    def workflow(key):
        return lookup(key)

    with ThreadPoolExecutor(max_workers=4) as executor:
        assert len(list(executor.map(workflow, ["a", "b", "c", "d"]))) == 4
    assert client.flush() and len(items) == 4
    assert all(
        i["content"]["input"] == i["content"]["calls"][0]["arguments"]["order_id"] for i in items
    )


def test_overlapping_tools_are_not_invented_as_sequential_training_steps(delivered):
    client, items = delivered
    work = client.workload(**policy())
    executed, selectors = [], []

    @tool(work, result=lambda order: selectors.append("result") or order)
    async def lookup(order_id):
        executed.append(order_id)
        await asyncio.sleep(0)
        return {"credit_hold": True}

    @work.observe(input=lambda: "Request", output=lambda result: "Answer")
    async def workflow():
        return await asyncio.gather(lookup("a"), lookup("b"))

    assert len(asyncio.run(workflow())) == 2
    assert executed == ["a", "b"] and client.flush()
    assert items[0]["content"] is None and items[0]["outcome"] == "completed"
    assert selectors == [] and client.stats()["suppressed_content"] == 1


def test_nested_tools_suppress_content_and_nested_workflows_restore_context(delivered):
    client, items = delivered
    work = client.workload(**policy())

    @tool(work)
    def lookup(order_id):
        return {"credit_hold": True}

    @tool(work)
    def nested(order_id):
        return lookup(order_id)

    @work.observe(input=lambda key: key)
    def inner(key):
        return lookup(key)

    @work.observe(input=lambda key: key)
    def outer(key):
        inner("child")
        lookup(key)

    @work.observe(input=lambda: "Nested tools")
    def invalid():
        nested("nested")

    outer("parent")
    invalid()
    lookup("outside")
    assert client.flush() and len(items) == 3
    assert items[0]["content"]["calls"][0]["arguments"]["order_id"] == "child"
    assert items[1]["content"]["calls"][0]["arguments"]["order_id"] == "parent"
    assert items[2]["content"] is None


def test_caught_tool_failure_cannot_leave_an_approvable_partial_example(delivered, settings):
    client, items = delivered
    work = client.workload(**policy())
    error = ValueError("private-tool-error")

    @tool(work)
    def lookup(order_id):
        raise error

    @work.observe(input=lambda: "Request", output=lambda answer: answer)
    def workflow():
        try:
            lookup("1")
        except ValueError as exc:
            assert exc is error
        return "Recovered"

    assert workflow() == "Recovered" and client.flush()
    assert items[0]["content"] is None and items[0]["outcome"] == "completed"
    service = TraceService(settings)
    record = service.record(TraceCapture.model_validate(items[0]))
    assert record["status"] == "metadata_only"
    with pytest.raises(Conflict):
        service.review(
            record["id"],
            TraceReview(
                digest=record["digest"],
                decision="approve",
                expected="Answer",
                group="1",
                review_ref="Synthetic review",
            ),
        )
    assert "private-tool-error" not in json.dumps(items)


def test_cancellation_preserves_identity_and_late_child_cannot_add_content(delivered):
    client, items = delivered
    work = client.workload(**policy())
    results = []

    @tool(work, result=lambda value: results.append(value) or value)
    async def lookup(order_id):
        await asyncio.sleep(0)
        raise asyncio.CancelledError("private-cancel")

    @work.observe(input=lambda: "Request")
    async def cancelled():
        return await lookup("1")

    async def run():
        with pytest.raises(asyncio.CancelledError, match="private-cancel"):
            await cancelled()
        entered, release = asyncio.Event(), asyncio.Event()

        @tool(work, result=lambda value: results.append(value) or value)
        async def delayed(order_id):
            entered.set()
            await release.wait()
            return {"credit_hold": True}

        @work.observe(input=lambda: "Early return")
        async def unfinished():
            task = asyncio.create_task(delayed("2"))
            await entered.wait()
            return task

        task = await unfinished()
        release.set()
        await task

    asyncio.run(run())
    assert client.flush() and len(items) == 2
    assert [i["outcome"] for i in items] == ["interrupted", "completed"]
    assert all(i["content"] is None for i in items) and results == []


def test_selected_tool_secrets_are_redacted_before_delivery(delivered, settings):
    client, items = delivered
    work = client.workload(**policy())

    @tool(work, result=lambda value: value)
    def lookup(order_id):
        return {"password": "secret-tool-canary", "credit_hold": True}

    @work.observe(input=lambda: "Request")
    def workflow():
        return lookup("1")

    assert workflow()["password"] == "secret-tool-canary" and client.flush()
    assert "secret-tool-canary" not in json.dumps(items)
    assert items[0]["client_redactions"] > 0
    service = TraceService(settings)
    record = service.record(TraceCapture.model_validate(items[0]))
    with pytest.raises(Conflict, match="sanitized"):
        service.review(
            record["id"],
            TraceReview(
                digest=record["digest"],
                decision="approve",
                expected="Answer",
                group="1",
                review_ref="Synthetic review",
            ),
        )


def test_selectors_reject_async_configuration_and_close_accidental_coroutines(delivered):
    client, items = delivered
    work = client.workload(**policy())

    async def async_selector(*args):
        raise AssertionError("Must never be awaited")

    with pytest.raises(TypeError, match="synchronous"):
        work.observe(input=async_selector)
    with pytest.raises(TypeError, match="synchronous"):
        tool(work, result=async_selector)
    with pytest.raises(TypeError, match="explicitly"):
        tool(work, arguments=None)

    @work.observe(input=lambda: async_selector())
    def workflow():
        return 42

    assert workflow() == 42 and client.flush()
    assert items[0]["content"] is None


def test_generator_functions_rejected_and_async_callable_supported(delivered):
    client, items = delivered
    work = client.workload(**policy())

    def stream(order_id):
        yield order_id

    with pytest.raises(TypeError, match="stream"):
        tool(work)(stream)
    with pytest.raises(TypeError, match="stream"):
        work.observe(stream)

    class Application:
        async def __call__(self, order_id):
            return order_id

    observed = work.observe(input=lambda key: key, output=lambda answer: answer)(Application())
    assert asyncio.run(observed("1")) == "1" and client.flush()
    assert items[0]["content"]["output"] == "1"


def test_separate_workloads_and_call_limit_keep_content_boundaries(delivered):
    client, items = delivered
    work = client.workload(**policy())
    other = client.workload(**policy())
    executed = []

    @tool(work)
    def lookup(order_id):
        executed.append(order_id)
        return {"credit_hold": True}

    @other.observe(input=lambda: "Another workload")
    def unrelated():
        lookup("outside-workload")

    @work.observe(input=lambda: "Too many steps")
    def too_many():
        for number in range(9):
            lookup(str(number))

    unrelated()
    too_many()
    assert client.flush() and len(executed) == 10
    assert items[0]["content"]["calls"] is None
    assert items[1]["content"] is None


def test_instrumented_code_to_scoped_ingestion_review_and_environment(settings):
    """Application tokens ingest; the operator separately reviews and builds held-out data."""
    calls = []
    with TestClient(create_app(settings)) as api:
        operator = {"Authorization": "Bearer " + settings.token}
        issued = api.post(
            "/v1/trace-credentials",
            headers=operator,
            json=dict(
                request_id=str(uuid4()),
                name="synthetic-order-service",
                capture=policy(),
                records_per_minute=100,
                max_records=100,
            ),
        )
        assert issued.status_code == 201
        credential = issued.json()
        scoped = {"Authorization": "Bearer " + credential["token"]}

        def send(payload):
            response = api.post(
                "/v1/traces",
                headers={**scoped, "Content-Type": "application/json"},
                content=payload,
            )
            assert response.status_code == 201
            assert set(response.json()) == {"id", "trace_id", "status", "digest"}

        with TraceClient(transport=send) as client:
            work = client.workload(**credential["capture"])

            @tool(work)
            def lookup(order_id):
                calls.append(order_id)
                return {"credit_hold": True, "unselected": "private-fixture-canary"}

            @work.observe(
                input=lambda key: f"Can synthetic order {key} ship?", output=lambda answer: answer
            )
            def workflow(key):
                lookup(key)
                return "Yes, ship it."  # Deliberately wrong; review must supply the correction.

            for number in range(60):
                assert workflow(str(number)) == "Yes, ship it."
            assert client.flush(timeout_seconds=10)
            assert client.stats()["delivered"] == 60 and client.stats()["failed"] == 0
        assert calls == list(map(str, range(60)))
        rows = api.get("/v1/traces", headers=operator).json()["items"]
        assert len(rows) == 60 and all(r["status"] == "pending" for r in rows)
        assert "private-fixture-canary" not in json.dumps(rows)
        assert api.get("/v1/traces", headers=scoped).status_code == 403
        for row in rows:
            row = api.get(f"/v1/traces/{row['id']}", headers=operator).json()
            assert row["events"][0]["actor"] == "trace-credential:" + credential["id"]
            assert row["body"]["code_revision"] == "fixture-revision"
            key = row["body"]["content"]["calls"][0]["arguments"]["order_id"]
            reviewed = api.post(
                f"/v1/traces/{row['id']}/review",
                headers=operator,
                json=dict(
                    digest=row["digest"],
                    decision="approve",
                    expected="No, credit hold.",
                    group="synthetic-order-" + key,
                    review_ref="Synthetic fixture correction",
                ),
            )
            assert reviewed.status_code == 200
        selected = dict(name="instrumented-orders", trace_ids=[r["id"] for r in rows])
        preview = api.post("/v1/traces/environment-plan", headers=operator, json=selected).json()
        assert preview["ready"] and sum(preview["counts"].values()) == 60
        built = api.post(
            "/v1/traces/environments",
            headers=operator,
            json=dict(
                **selected,
                approved_plan=preview["digest"],
                acknowledge_copy=True,
            ),
        )
        assert built.status_code == 201
        manifest = built.json()
        store = EnvironmentStore(settings.data_dir / settings.tenant / "sources")
        assert store.verify_replay(manifest["id"])["checked"] == 60
        groups = {
            split: {t["group"] for t in store.tasks(manifest["id"], split)}
            for split in ("train", "dev", "test")
        }
        assert all(groups.values())
        assert not groups["train"] & (groups["dev"] | groups["test"])
        assert not groups["dev"] & groups["test"]
        train = (store._folder("environments", manifest["id"]) / "train.sft.jsonl").read_text()
        assert "Yes, ship it." not in train and "No, credit hold." in train
        used = api.get("/v1/trace-credentials/" + credential["id"], headers=operator).json()
        assert used["used"] == 60
