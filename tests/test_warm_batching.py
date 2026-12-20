import asyncio
import threading
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from test_managed_sagemaker import aws_managed as aws_managed
from test_managed_sagemaker import packed_model as packed_model

from faraday_compute.aws_inference import AwsCompleter
from faraday_compute.inference_budget import micro
from faraday_compute.inference_coalescing import Group
from faraday_compute.inference_credentials import InferenceCredentialError, InferenceCredentialSpec
from faraday_compute.inference_models import ChatRequest, InferenceError
from faraday_compute.inference_packed import dispatch_conversations
from faraday_compute.inference_queue import InferenceQueue
from faraday_compute.portability import Completion
from faraday_compute.trace_context import TraceContext


def application(service, model, concurrency=4, *, max_usd="5", **limits):
    endpoint = service.endpoint(model)
    grant = InferenceCredentialSpec(
        request_id=uuid4(),
        name="batch-client",
        project=endpoint["budget"]["config"]["project"],
        models=[
            dict(
                endpoint=model,
                digest=endpoint["digest"],
                budget_digest=endpoint["budget"]["digest"],
            )
        ],
        approval_ref="Synthetic test",
        max_usd=max_usd,
        max_concurrency=concurrency,
        **limits,
    )
    service.credentials.issue(grant, "tester")
    return str(grant.request_id)


def offer(queue, service, batch, item, credential, *, history=(), window=12, **options):
    request = SimpleNamespace(
        state=SimpleNamespace(
            principal={"method": "inference_credential", "credential_id": credential}
        ),
        is_disconnected=AsyncMock(return_value=False),
    )
    body = ChatRequest(
        model=batch.model,
        messages=[*history, {"role": "user", "content": item.prompt}],
        max_tokens=batch.max_tokens,
    )
    return queue.complete(
        service,
        request,
        body,
        str(item.id),
        2,
        window=window,
        application=credential,
        parent=TraceContext.new(),
        expected_alias_digest=None,
        **options,
    )


@pytest.mark.parametrize("window", [12, "auto"])
def test_concurrent_chat_has_one_dispatch_and_independent_receipts(
    packed_model, window, monkeypatch
):
    service, batch, calls = packed_model
    app = application(service, batch.model, max_usd="0.04", max_requests=4, requests_per_minute=4)
    queue = InferenceQueue(threading.Event())
    summary = Mock(wraps=service.budgets.summary)
    usage = Mock(wraps=service.credentials._usage)
    guard = Mock(wraps=service.managed_guard)
    monkeypatch.setattr(service.budgets, "summary", summary)
    monkeypatch.setattr(service.credentials, "_usage", usage)
    monkeypatch.setattr(service, "managed_guard", guard)

    async def execute():
        # Start collection together. A slow route lookup can otherwise arrive after
        # the leader's deadline, which correctly results in a different dispatch.
        ready = asyncio.Barrier(len(batch.items))
        width = queue.batches.width

        async def together(*args):
            size = await width(*args)
            async with asyncio.timeout(2):
                await ready.wait()
            return size

        monkeypatch.setattr(queue.batches, "width", together)
        return await asyncio.gather(
            *(offer(queue, service, batch, i, app, window=window) for i in batch.items)
        )

    results = asyncio.run(execute())
    assert len(calls) == 1 and len(calls[0]) == 4
    assert not queue.batches.collecting
    summary.assert_called_once()
    usage.assert_called_once()
    guard.assert_called_once()
    assert guard.call_args.kwargs == {"batch_size": 4}
    for reply, item in zip(results, batch.items, strict=True):
        assert reply["id"] == str(item.id)
        assert reply["choices"][0]["message"]["content"] == item.prompt
        assert service.request(str(item.id))["batch_size"] == 4
    assert len(service.requests()) == 4
    record = service.credentials.get(app)
    assert (record["used"], record["held_usd"], record["requests_remaining"]) == (4, "0.040000", 0)
    with service.store.connection() as db:
        assert (
            db.execute(
                "SELECT window_used FROM inference_credentials WHERE id=?", (app,)
            ).fetchone()[0]
            == 4
        )


@pytest.mark.parametrize(
    "limits",
    [
        {"max_usd": "0.039999"},
        {"max_requests": 3},
        {"requests_per_minute": 3},
        {"concurrency": 3},
        {"max_input_chars": 16},
    ],
)
def test_entire_group_must_fit_current_application_grant(packed_model, limits):
    service, batch, calls = packed_model
    app = application(service, batch.model, **limits)
    group = Group(app)
    rows = batch.requests()
    rows[-1] = ChatRequest(
        model=batch.model,
        max_tokens=batch.max_tokens,
        messages=[{"role": "user", "content": "longer than sixteen characters"}],
    )
    ids = [str(item.id) for item in batch.items]
    before = service.endpoint(batch.model)["budget"]
    with pytest.raises(InferenceCredentialError) as error:
        dispatch_conversations(service, ids, rows, group=group)
    assert error.value.status == (422 if "max_input_chars" in limits else 429)
    assert not calls and not group.admitted and not service.requests()
    assert service.credentials.get(app)["used"] == 0
    assert service.endpoint(batch.model)["budget"] == before
    with service.store.connection() as db:
        assert not db.execute(
            "SELECT 1 FROM inference_budget_events WHERE action='reserved'"
        ).fetchone()
        assert not db.execute(
            "SELECT window_used FROM inference_credentials WHERE id=?", (app,)
        ).fetchone()[0]


def test_group_cannot_spend_a_previous_endpoints_share(packed_model):
    service, batch, calls = packed_model
    budget = service.endpoint(batch.model)["budget"]
    name = budget["config"]["name"]
    previous = str(uuid4())
    # Leave one microdollar less than four holds in the shared budget.
    hold = micro(Decimal(budget["config"]["reserve_per_request_usd"]))
    charge = micro(Decimal(budget["available_usd"])) - 4 * hold + 1
    with service.store.connection() as db:
        db.execute(
            "INSERT INTO inference_requests VALUES (?, 'old', 'completed', '{}')", (previous,)
        )
        db.execute(
            "INSERT INTO inference_budget_reservations "
            "(request_id,budget,reserved_micro,held_micro,charge_micro) VALUES (?,?,?,0,?)",
            (previous, name, hold, charge),
        )
    ids = [str(item.id) for item in batch.items]
    before = service.budgets.get(name)
    assert before["can_dispatch"]  # One request would fit.
    with pytest.raises(InferenceError) as error:
        dispatch_conversations(service, ids, batch.requests())
    assert error.value.code == "budget_request_allowance"
    assert not calls and service.budgets.get(name) == before
    assert service.endpoint(batch.model)["requests_used"] == 0


def test_single_request_rechecks_shutdown_after_managed_guard(packed_model, monkeypatch):
    service, batch, _ = packed_model
    app = application(service, batch.model)
    draining = threading.Event()
    check = InferenceQueue(draining).admission_check({}, float("inf"))
    guard = service.managed_guard

    def begin_shutdown(*args, **kwargs):
        guard(*args, **kwargs)
        draining.set()

    monkeypatch.setattr(service, "managed_guard", begin_shutdown)
    worker = Mock(side_effect=AssertionError("Worker called while draining"))
    monkeypatch.setattr(AwsCompleter, "__call__", worker)
    with pytest.raises(HTTPException) as error:
        service.complete(batch.requests()[0], application=app, admission_check=check)
    assert draining.is_set() and error.value.status_code == 503
    worker.assert_not_called()
    assert not service.requests()
    assert service.credentials.get(app)["used"] == 0
    assert service.endpoint(batch.model)["budget"]["held_usd"] == "0.000000"


def test_final_deadline_check_rolls_back_entire_admission(packed_model):
    service, batch, calls = packed_model
    app = application(service, batch.model)
    ids = [str(item.id) for item in batch.items]
    group = Group(app)
    group.check = Mock(side_effect=[None, HTTPException(499, "caller left")])
    with pytest.raises(HTTPException) as error:
        dispatch_conversations(service, ids, batch.requests(), group=group)
    assert error.value.status_code == 499
    assert not group.admitted and not calls and not service.requests()
    assert service.credentials.get(app)["used"] == 0
    assert service.endpoint(batch.model)["budget"]["held_usd"] == "0.000000"


@pytest.mark.parametrize("window", [12, "auto"])
def test_arrivals_after_window_get_one_receipt_each(packed_model, window, monkeypatch):
    service, batch, calls = packed_model
    app = application(service, batch.model)
    queue = InferenceQueue(threading.Event())
    singles = []

    def single(client, endpoint, messages):
        text = messages[0]["content"]
        singles.append(text)
        return Completion(text=text, finish_reason="stop", prompt_tokens=2, completion_tokens=2)

    monkeypatch.setattr(AwsCompleter, "__call__", single)

    async def execute():
        for item in batch.items[:2]:
            reply = await offer(queue, service, batch, item, app, window=window)
            assert reply["id"] == str(item.id)
            assert reply["choices"][0]["message"]["content"] == item.prompt
            receipt = service.request(str(item.id))
            assert receipt["status"] == "completed" and not receipt.get("batch_id")
            assert not queue.batches.collecting

    asyncio.run(execute())
    assert singles == [item.prompt for item in batch.items[:2]] and not calls
    assert len(service.requests()) == service.credentials.get(app)["used"] == 2


def test_warm_followups_keep_each_history_and_receipt_separate(packed_model):
    service, batch, calls = packed_model
    app = application(service, batch.model)
    queue = InferenceQueue(threading.Event())
    histories = [
        [
            {"role": "system", "content": f"Instructions {i}"},
            {"role": "user", "content": f"Order {i}"},
            {"role": "assistant", "content": f"Lookup {i}"},
        ]
        for i in range(4)
    ]

    async def execute():
        return await asyncio.gather(
            *(
                offer(queue, service, batch, item, app, history=history)
                for item, history in zip(batch.items, histories, strict=True)
            )
        )

    results = asyncio.run(execute())
    assert len(calls) == 1
    expected = {
        item.prompt: [*history, {"role": "user", "content": item.prompt}]
        for item, history in zip(batch.items, histories, strict=True)
    }
    assert {c["messages"][-1]["content"]: c["messages"] for c in calls[0]} == expected
    for reply, item in zip(results, batch.items, strict=True):
        assert reply["id"] == str(item.id)
        assert reply["choices"][0]["message"]["content"] == expected[item.prompt][0]["content"]
        assert service.request(reply["id"])["batch_size"] == 4
    assert service.credentials.get(app)["used"] == 4


def test_width_hint_does_not_cache_authorization(packed_model, monkeypatch):
    service, batch, calls = packed_model
    app = application(service, batch.model, 2)
    queue = InferenceQueue(threading.Event())
    reads = []
    original = queue.batches._width

    def count(*args):
        width = original(*args)
        reads.append(width)
        return width

    monkeypatch.setattr(queue.batches, "_width", count)

    async def execute():
        await asyncio.gather(*(offer(queue, service, batch, i, app) for i in batch.items[:2]))
        service.credentials.revoke(app, "tester")
        return await asyncio.gather(
            *(offer(queue, service, batch, i, app) for i in batch.items[2:]),
            return_exceptions=True,
        )

    errors = asyncio.run(execute())
    assert reads == [2]
    assert all(isinstance(error, InferenceCredentialError) for error in errors)
    assert len(calls) == 1 and len(calls[0]) == len(service.requests()) == 2


@pytest.mark.parametrize("scenario", ["together", "staggered", "drain"])
def test_busy_session_keeps_second_pair_together_without_holds(packed_model, monkeypatch, scenario):
    service, batch, calls = packed_model
    app = application(service, batch.model)
    queue = InferenceQueue(threading.Event())
    queue.probe_seconds = 10
    entered, release = threading.Event(), threading.Event()
    stub = AwsCompleter.evaluate_batch

    def blocked(self, endpoint, bodies, *, explicit):
        assert explicit is False
        entered.set()
        assert release.wait(5)
        return stub(self, endpoint, bodies, explicit=explicit)

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", blocked)
    monkeypatch.setattr(
        AwsCompleter, "__call__", lambda *a, **kw: pytest.fail("split into singles")
    )

    async def execute():
        first = asyncio.gather(*(offer(queue, service, batch, i, app) for i in batch.items[:2]))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            async with asyncio.timeout(1):
                third = asyncio.create_task(offer(queue, service, batch, batch.items[2], app))
                if scenario == "staggered":
                    while not queue.waiting:
                        await asyncio.sleep(0.001)
                second = asyncio.gather(
                    third, offer(queue, service, batch, batch.items[3], app), return_exceptions=True
                )
                while len(queue.waiting) < 2:
                    await asyncio.sleep(0.001)
            assert len(service.requests()) == service.credentials.get(app)["used"] == 2
            if scenario == "drain":
                queue.draining.set()
        finally:
            release.set()
        return await first, await second

    first, second = asyncio.run(execute())
    assert not queue.waiting and not queue.batches.collecting and not queue.next_probe
    if scenario == "drain":
        assert all(isinstance(e, HTTPException) and e.status_code == 503 for e in second)
        assert (
            len(calls) == 1 and len(service.requests()) == service.credentials.get(app)["used"] == 2
        )
    else:
        assert [len(items) for items in calls] == [2, 2]
        assert len(service.requests()) == service.credentials.get(app)["used"] == 4
        for reply, item in zip(first + second, batch.items, strict=True):
            assert reply["id"] == str(item.id)
            assert reply["choices"][0]["message"]["content"] == item.prompt
            assert service.request(reply["id"])["batch_size"] == 2


def test_no_replay_after_worker_error(packed_model, monkeypatch):
    service, batch, _ = packed_model
    queue = InferenceQueue(threading.Event())
    app = application(service, batch.model)
    calls = []

    def fail(*args, explicit):
        assert explicit is False
        calls.append(1)
        raise ValueError("unusable output")

    monkeypatch.setattr(AwsCompleter, "evaluate_batch", fail)
    monkeypatch.setattr(service, "complete", lambda *a, **kw: pytest.fail("replayed"))

    async def execute():
        return await asyncio.gather(
            *(offer(queue, service, batch, i, app) for i in batch.items), return_exceptions=True
        )

    errors = asyncio.run(execute())
    assert calls == [1]
    for error, item in zip(errors, batch.items, strict=True):
        assert isinstance(error, InferenceError) and error.request_id == str(item.id)
        assert service.request(str(item.id))["status"] == "failed"


@pytest.mark.parametrize("separate", [True, False])
def test_never_mix_apps_or_bypass_per_app_concurrency(packed_model, monkeypatch, separate):
    service, batch, calls = packed_model
    queue = InferenceQueue(threading.Event())
    app = application(service, batch.model, 4 if separate else 1)
    other = application(service, batch.model) if separate else app
    singles = []

    def fallback(body, identifier, **kwargs):
        singles.append(identifier)
        return {"faraday": {"endpoint": body.model}}

    monkeypatch.setattr(service, "complete", fallback)

    async def execute():
        await asyncio.gather(
            offer(queue, service, batch, batch.items[0], app),
            offer(queue, service, batch, batch.items[1], other),
        )

    asyncio.run(execute())
    assert len(singles) == 2 and not calls and not service.requests()
    assert not queue.batches.collecting


def test_one_bad_order_does_not_suppress_another_callers_reply(packed_model, monkeypatch):
    from faraday_compute.local_lora.orders import HEADER
    from faraday_compute.managed_orders import ShipmentReview

    service, batch, calls = packed_model
    app = application(service, batch.model, max_requests=4)
    queue = InferenceQueue(threading.Event())
    guard = service.managed_guard
    original = AwsCompleter.evaluate_batch
    exact = HEADER + "QA A | Order 10 | Stock 15 | Reserved 5"
    short = HEADER + "QA B | Order 10 | Stock 15 | Reserved 6"
    items = [
        item.model_copy(update={"prompt": text})
        for item, text in zip(batch.items, [exact, short, exact, short], strict=True)
    ]

    def review(*args, **kwargs):
        guard(*args, **kwargs)
        return ShipmentReview(orders_only=True)

    def unsafe(self, endpoint, bodies, *, explicit):
        assert not explicit
        replies = original(self, endpoint, bodies, explicit=explicit)
        for reply in replies:
            reply["choices"][0]["message"]["content"] = "ship"
        return replies

    monkeypatch.setattr(service, "managed_guard", review)
    monkeypatch.setattr(AwsCompleter, "evaluate_batch", unsafe)

    async def execute():
        ready = asyncio.Barrier(len(items))
        width = queue.batches.width

        async def together(*args):
            size = await width(*args)
            async with asyncio.timeout(2):
                await ready.wait()
            return size

        monkeypatch.setattr(queue.batches, "width", together)
        return await asyncio.gather(
            *(offer(queue, service, batch, item, app) for item in items), return_exceptions=True
        )

    replies = asyncio.run(execute())
    assert len(calls) == 1 and len(calls[0]) == 4
    assert service.endpoint(batch.model)["pending"] == 0
    for item, reply in zip(items, replies, strict=True):
        identifier = str(item.id)
        receipt = service.request(identifier)
        if item.prompt == short:
            assert isinstance(reply, InferenceError)
            assert reply.request_id == identifier and reply.code == "order_review"
            assert receipt["status"] == "failed" and receipt["usage"]["completion_tokens"] == 2
        else:
            assert reply["id"] == identifier and receipt["status"] == "completed"
            assert reply["choices"][0]["message"]["content"] == "ship"
