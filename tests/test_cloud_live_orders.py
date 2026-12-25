"""Fail closed on ambiguous worksheets and mismatched workspace or GPU assignment."""

import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from faraday_compute import order_session
from faraday_compute.api import create_app
from faraday_compute.db import workspace_schema
from faraday_compute.inference import InferenceService
from faraday_compute.inference_budget import InferenceBudget
from faraday_compute.inference_models import InferenceEndpoint
from faraday_compute.order_import import parse_import
from faraday_compute.portability import Completion

with pytest.MonkeyPatch.context() as paths:
    from pathlib import Path

    paths.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.qualification import live_orders, raw_studio


@pytest.mark.parametrize(
    "text",
    [
        'Order qty,Stock,QA grade,Reserved\r\n200,"1,200",a,1000',
        ' {"on_hand":"1,200","reserved":1000, "ORDER":200, "qa":"A"} ',
        "Order: 200 | Stock: 1,200\nReserved: 1,000 | QA: A",
        "order: 200\n reserved: 1,000\n QA grade=A\nstock:1,200",
        "Order\tQA\tStock\tReserved\n200\tA\t1200\t1000",
        "  qa=a  | order qty: 200 | on hand 1,200 | Reserved 001000 ",
    ],
)
def test_worksheet_input(text):
    prompt = parse_import(text).inventory_facts()
    assert prompt == "Order 200 | Reserved 1000 | Stock 1200\nBalance +0 | Sign zero\nQA A"
    query = dict(orders=[prompt], binding="a" * 64, id="b" * 32)
    assert live_orders.checked(query, query["binding"]) == [prompt]
    with pytest.raises(ValueError):
        live_orders.checked(query, "c" * 64)
    for bad in [
        dict(indices=[1]),
        dict(orders=[prompt.replace("+0", "+1")]),
        dict(orders=[prompt.replace("zero", "minus")]),
        dict(orders=[prompt] * 9),
        dict(orders=["ship"]),
    ]:
        with pytest.raises(ValueError):
            live_orders.checked({**query, **bad}, query["binding"])


@pytest.mark.parametrize(
    "text",
    [
        "Order 1 | Stock 3 | QA A",
        "Order 1 | Stock 3 | QA A | Reserved 1 | QA B",
        "Order 1 | Stock 3 | QA A | On hand 9",
        "Order 1 | Stock 3 | QA A | Reserved 1 | Balance +9",
        "Order 1 | Stock 3 | QA A | Reserved -1",
        "Order 1 | Stock 3,12 | QA A | Reserved 1",
        "Order 1 | Stock 3 | QA approved | Reserved 1",
        "Order,Stock,Reserved,QA\n1,2,3,A\n1,2,3,A",
        '{"order":1,"stock":4,"stock":3,"reserved":2,"qa":"A"}',
        '{"order":1,"stock":4,"on hand":3,"reserved":2,"qa":"A"}',
        '{"order":true,"stock":3,"reserved":2,"qa":"A"}',
        '{"order":1.2,"stock":3,"reserved":2,"qa":"A"}',
        '{"order":[1],"stock":3,"reserved":2,"qa":"A"}',
        "Order 1 | Stock 3 | QA A | Reserved 1\nship",
    ],
)
def test_ambiguous(text):
    assert parse_import(text) is None


def endpoint(**override):
    config = dict(
        name="orders",
        model="orders",
        model_revision="1" * 64,
        budget="inventory",
        base_url="http://127.0.0.1:18222/v1",
        api_key_env=order_session.LOCAL_KEY,
        data_policy_ref="Synthetic orders only",
        shipment_policy="qa-stock-import-v1",
    )
    return InferenceEndpoint.model_validate({**config, **override})


def examples():
    return [
        dict(
            raw=f"Order {100 + i} | Stock {100 + i + gap} | Reserved 0 | QA {grade}",
            sha="1" * 64,
            status=200,
            answer=answer,
        )
        for i, (gap, grade, answer) in enumerate(
            [(-1, "A", "hold"), (0, "B", "ship"), (1, "A", "ship"), (5, "Z", "hold")] * 24
        )
    ]


def test_order_qualification():
    with pytest.raises(ValueError):
        endpoint(api_key_env="BYPASS")
    for bad in [
        {"sha": "2" * 64},
        {"status": 409},
        {"answer": "ship"},
        {"raw": examples()[1]["raw"]},
    ]:
        rows = examples()
        rows[0].update(bad)
        with pytest.raises(ValueError):
            order_session.qualify("1" * 64, rows)
    with pytest.raises(ValueError):
        order_session.qualify("1" * 64, examples()[:95])


def test_lease_and_envelope():
    from faraday_compute import order_relay as relay

    assignment = relay.manifest("ws-" + "a" * 16, "b" * 64, "c" * 64)
    prompts = [parse_import(examples()[0]["raw"]).inventory_facts()]

    def ask(states=(True, True), **change):
        seq = iter(states)

        def send(q):
            assert live_orders.checked(q, relay.digest(assignment)) == prompts
            return (
                dict(
                    id=q["id"],
                    binding=q["binding"],
                    inputs=relay.digest(prompts),
                    answers=["hold"],
                    tokens=[13],
                    ms=11,
                )
                | change
            )

        return relay.classify(prompts, assignment=assignment, owns=lambda a: next(seq), send=send)

    assert ask()[0]["choices"][0]["message"]["content"] == "hold"
    for bad in [
        dict(states=(False,)),
        dict(states=(True, False)),
        dict(id="b" * 32),
        dict(binding="c" * 64),
        dict(inputs="a" * 64),
        dict(tokens=[True]),
        dict(ms=float("nan")),
        dict(answers=["bad"]),
    ]:
        with pytest.raises(ValueError):
            ask(**bad)


def test_local_key(tmp_path, monkeypatch):
    monkeypatch.setattr(order_session, "ROOT", tmp_path)
    cfg = endpoint()
    ws = "ws-" + "1" * 16
    for bad in [{"base_url": "https://example.org/v1"}, {"model_revision": None}, {"budget": None}]:
        with pytest.raises(ValueError):
            endpoint(**bad)
    with order_session.active_key(ws, cfg, lifetime=90, evidence=examples()) as key:
        assert order_session.read_key(ws, cfg).get_secret_value() == key
        assert order_session.read_key("ws-" + "2" * 16, cfg) is None
        assert order_session.read_key(ws, endpoint(model_revision="3" * 64)) is None
        with (
            pytest.raises(FileExistsError),
            order_session.active_key(ws, cfg, lifetime=90, evidence=examples()),
        ):
            pass
        path = next(tmp_path.iterdir())
        path.chmod(0o644)
        assert order_session.read_key(ws, cfg) is None
        path.chmod(0o600)
        path.write_text(json.dumps({"key": key, "expires": 1}))
        assert order_session.read_key(ws, cfg) is None
    assert not list(tmp_path.iterdir())


def test_operator_review_before_dispatch(settings, tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(order_session, "ROOT", tmp_path)

    def transport(spec, request_key):
        def reply(target, messages, **kwargs):
            assert request_key.get_secret_value() == key
            seen.append(messages[0]["content"])
            return Completion("ship", 5, 1, True, finish_reason="stop")

        return reply

    monkeypatch.setattr("faraday_compute.inference.HTTPCompleter", transport)
    with TestClient(create_app(settings)) as client:
        ws = raw_studio.issue(client, settings, "Import test")
        service = InferenceService(
            replace(
                settings,
                tenant=ws,
                database_schema=workspace_schema(ws),
                data_dir=settings.data_dir / "workspaces" / ws,
            )
        )
        try:
            service.budgets.create(
                InferenceBudget(
                    name="inventory",
                    project="orders",
                    max_usd="1",
                    reserve_per_request_usd="0.01",
                    max_concurrency=8,
                    approval_ref="Import qualification",
                )
            )
            service.register(endpoint())
        finally:
            service.close()

        def ask(text):
            return client.post(
                f"/w/{ws}/v1/chat/completions",
                headers=raw_studio.bearer(settings.token),
                json=dict(model="orders", messages=[dict(role="user", content=text)]),
            )

        valid = "Order 4 | Stock 10 | Reserved 6 | QA A"
        assert ask(valid).status_code == 503
        with order_session.active_key(ws, endpoint(), lifetime=90, evidence=examples()) as key:
            assert ask(valid + " | Balance +1").status_code == 422
            assert ask(valid).status_code == 200
            assert ask(valid.replace("QA A", "QA c")).status_code == 409
            assert ask(valid.replace("Stock 10", "Stock 9")).status_code == 409
        assert seen == [
            parse_import(s).inventory_facts()
            for s in [valid, valid.replace("QA A", "QA c"), valid.replace("Stock 10", "Stock 9")]
        ]
        assert ask(valid).status_code == 503


def test_controller_requires_both_live_locks(monkeypatch):
    import time
    from dataclasses import asdict

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from deploy.aws.cloud import live, ownership
    from deploy.qualification import live_controller
    from faraday_compute import order_relay as relay

    ws = "ws-" + "1" * 16
    assignment = relay.manifest(ws, "b" * 64, "c" * 64)
    grant = live.Allocation(
        live.Scope(ws, "orders", "trial", assignment["sha"]),
        "modal",
        "app-1",
        "3" * 64,
        int(time.time()) + 120,
        device_sha256="a" * 64,
        capacity_type="on_demand",
    )
    binding = relay.digest(assignment)
    query = dict(
        id="1" * 32, binding=binding, orders=[parse_import(examples()[0]["raw"]).inventory_facts()]
    )
    locks = {}

    class Records:
        def read(self, key):
            return locks.get(key)

    claim = ownership.Claim(Records(), "token", (grant,))
    keys = (ownership.rental_key(grant), ownership.device_key(grant))

    def invoke(send):
        return live_controller.forward(
            query, assignment=assignment, grant=grant, claim=claim, send=send
        )

    for key in keys:
        with pytest.raises(ownership.OwnershipError):
            invoke(lambda q: pytest.fail("Sent before ownership check"))
        locks[key] = dict(
            state={"S": "active"},
            claim={"S": claim.token},
            binding={"S": ownership.digest(asdict(grant))},
            expires={"N": str(grant.expires_at)},
        )

    def answer(q):
        return dict(
            id=q["id"],
            inputs=relay.digest(q["orders"]),
            binding=binding,
            answers=["hold"],
            tokens=[42],
            ms=20,
        )

    assert invoke(answer) == answer(query)

    def invalidate(q):
        locks.pop(keys[1])
        return answer(q)

    with pytest.raises(ownership.OwnershipError):
        invoke(invalidate)


def test_inventory_views_keep_the_decision_independent():
    for text in [
        "Order 1985 | Reserved 1226 | Stock 4122\nBalance +911 | Sign plus\nQA A",
        "Order 999999999 | Reserved 0 | Stock 999999999\nBalance +0 | Sign zero\nQA B",
        "Order 0 | Reserved 12 | Stock 0\nBalance -12 | Sign minus\nQA A",
        "Order 8 | Reserved 999999999 | Stock 0\nBalance -1000000007 | Sign minus\nQA Z",
        "Order 1 | Reserved 0 | Stock 999999999\nBalance +999999998 | Sign plus\nQA B",
    ]:
        views = live_orders.inventory_views(text)
        assert len(views) == 3 and views[0] == text
        assert all(
            live_orders.valid(v)
            and v.split(" |")[0] == text.split(" |")[0]
            and v.split(" | Sign ")[1] == text.split(" | Sign ")[1]
            for v in views
        )
        direction = live_orders.FORM.fullmatch(text)[5]
        expected = {"zero": "+0", "minus": "-1", "plus": "+1"}[direction]
        assert all(live_orders.FORM.fullmatch(v)[4] == expected for v in views[1:])
    assert live_orders.combine(["hold", "ship", "ship", "ship", "hold", "hold"]) == ["ship", "hold"]
    with pytest.raises(ValueError):
        live_orders.combine(["ship", "hold"])


def test_one_shot_request(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from faraday_compute import order_activation as gate

    monkeypatch.setattr(order_session, "ROOT", tmp_path)
    ws = "ws-" + "3" * 16
    ep = endpoint()
    with gate.arm(ws, ep, "app", lifetime=80, evidence=examples()) as requested:
        assert not requested()
        assert gate._status(ws, ep, "app", start=False)["state"] == "armed"
        for bad in [
            (ws, ep, "second"),
            ("ws-" + "4" * 16, ep, "app"),
            (ws, endpoint(model_revision="4" * 64), "app"),
        ]:
            with pytest.raises((OSError, ValueError)):
                gate._status(*bad, start=True)
        assert not requested()
        with ThreadPoolExecutor(4) as pool:
            assert all(
                x["state"] == "starting"
                for x in pool.map(lambda _: gate._status(ws, ep, "app", start=True), range(12))
            )
        assert requested()
        assert len(list(tmp_path.glob("*.lease/*"))) == 2
        with order_session.active_key(ws, ep, lifetime=70, evidence=examples()):
            assert gate._status(ws, ep, "app", start=True)["state"] == "ready"
        monkeypatch.setattr(gate, "time", type("Clock", (), {"time": lambda: 10**12}))
        assert not requested()
        with pytest.raises(ValueError):
            gate._status(ws, ep, "app", start=True)
    assert not list(tmp_path.iterdir())


def test_operator_review_public_activation(settings, tmp_path, monkeypatch):
    from uuid import uuid4

    from faraday_compute import order_activation as gate
    from faraday_compute.access import OperatorAuthentication

    monkeypatch.setattr(order_session, "ROOT", tmp_path)
    with TestClient(create_app(settings)) as client:
        ws = raw_studio.issue(client, settings, "Activation")
        api = f"/w/{ws}/v1"
        ep = endpoint(name="orders-qa", model="orders-qa")
        svc = InferenceService(
            replace(
                settings,
                tenant=ws,
                database_schema=workspace_schema(ws),
                data_dir=settings.data_dir / "workspaces" / ws,
            )
        )
        try:
            svc.budgets.create(
                InferenceBudget(
                    name="inventory",
                    project="orders",
                    max_usd="1",
                    reserve_per_request_usd="0.01",
                    max_concurrency=4,
                    approval_ref="Import qualification",
                )
            )
            reg = svc.register(ep)
            staff = raw_studio.bearer(settings.token)
            r = client.post(
                api + "/inference/credentials",
                headers=staff,
                json=dict(
                    name="sample-app",
                    request_id=str(uuid4()),
                    project="orders",
                    approval_ref="Import qualification",
                    models=[
                        dict(
                            endpoint=ep.name,
                            digest=reg["digest"],
                            budget_digest=reg["budget"]["digest"],
                        )
                    ],
                    max_usd="1",
                    max_output_tokens=4,
                    max_concurrency=4,
                ),
            )
            assert r.status_code == 201
            app = r.json()
            url = api + "/models/" + ep.name + "/activate"
            body = dict(checkpoint_sha256=ep.model_revision)
            h = {"X-Faraday-Application-Key": app["token"]}
            assert client.post(url, headers=staff, json=body).status_code == 403
            assert client.post(url, headers=h, json=body).status_code == 401
            assert client.post(url, headers={**staff, **h}, json=body).status_code == 401

            def member(self, request):
                request.state.workspace_role = "admin"
                return dict(method="cloudflare_access", expires_at=4102444800)

            monkeypatch.setattr(OperatorAuthentication, "access_identity", member)
            assert client.post(url, headers=h, json=body).status_code == 409
            with gate.arm(ws, ep, app["id"], lifetime=60, evidence=examples()) as requested:
                assert (
                    client.post(url, headers=h, json={"checkpoint_sha256": "2" * 64}).status_code
                    == 409
                )
                assert (
                    client.post(
                        url, headers=h, json={**body, "url": "http://localhost"}
                    ).status_code
                    == 422
                )
                assert not requested()
                for _ in range(2):
                    assert client.post(url, headers=h, json=body).status_code == 202
                assert requested()
                with order_session.active_key(ws, ep, lifetime=40, evidence=examples()):
                    assert (
                        client.get(api + "/models/orders-qa/activation", headers=h).json()["state"]
                        == "ready"
                    )
                    assert client.post(url, headers=h, json=body).status_code == 200
                assert svc.endpoint(ep.name)["requests_used"] == 0
                with monkeypatch.context() as busy:
                    busy.setattr(
                        "faraday_compute.inference_credentials.InferenceCredentials._usage",
                        staticmethod(lambda *_: {"requests_remaining": 0, "available_usd": "0"}),
                    )
                    assert client.post(url, headers=h, json=body).status_code == 202
                svc.credentials.revoke(app["id"], "test")
                assert client.post(url, headers=h, json=body).status_code == 401
        finally:
            svc.close()


def test_automatic_delivery_is_per_approval(monkeypatch, tmp_path):
    from threading import Event

    from faraday_compute import order_activation as gate

    monkeypatch.setattr(order_session, "ROOT", tmp_path)
    ws = "ws-" + "e" * 16
    ep = endpoint()
    called = Event()
    jobs = []

    def launch(sha, expires):
        jobs.append(sha)
        called.set()

    with gate.arm(ws, ep, "service", lifetime=60, evidence=examples(), on_request=launch):
        with (
            pytest.raises(FileExistsError),
            gate.arm(ws, ep, "other", lifetime=60, evidence=examples()),
        ):
            pass
        assert not called.is_set()
        for _ in range(4):
            gate._status(ws, ep, "service", start=True)
        assert called.wait(2)
    assert jobs == [ep.model_revision]
    assert not list(tmp_path.iterdir())


def test_private_batch_sends_only_normalized_inputs():
    import io
    from types import SimpleNamespace

    from faraday_compute import order_batch
    from faraday_compute.portable_runtime import content_digest

    ep = endpoint()
    sent = []

    def send(request, timeout):
        assert request.full_url == ep.base_url + "/order-batch"
        assert timeout == ep.limits.timeout_seconds
        body = json.loads(request.data)
        sent.append(body)
        reply = {"items": [{}, {}], "binding": content_digest(sent[0])}
        return io.BytesIO(json.dumps(reply).encode())

    client = SimpleNamespace(opener=SimpleNamespace(open=send), keys={ep.name: "temporary"})
    rows = [{"messages": [{"role": "user", "content": r["raw"]}]} for r in examples()[:2]]
    assert order_batch.evaluate(client, ep, rows) == [{}, {}]
    assert sent[0]["orders"] == [parse_import(r["raw"]).inventory_facts() for r in examples()[:2]]
    with pytest.raises(ValueError, match="Mismatched"):
        order_batch.evaluate(client, ep, list(reversed(rows)))
    with pytest.raises(ValueError, match="Invalid order"):
        order_batch.evaluate(
            client, ep, [rows[0], {"messages": [{"role": "user", "content": "unreviewed"}]}]
        )
    assert len(sent) == 2


def test_private_siblings_regroup_but_never_expand_a_mixed_queue():
    import asyncio
    import time

    from fastapi import HTTPException

    from faraday_compute.inference_queue import InferenceQueue, _Waiter

    async def burst():
        queue = InferenceQueue(asyncio.Event())

        def sibling(key="A"):
            return _Waiter("app", "orders-a", batch_key=(key, 4), private_width=4)

        deadline = time.monotonic() + 2
        slots = [sibling() for _ in range(4)]
        tasks = [asyncio.create_task(queue.pause(slot, deadline)) for slot in slots[:2]]
        await asyncio.sleep(0)
        with pytest.raises(HTTPException) as mixed:
            await queue.pause(sibling("B"), deadline)
        assert mixed.value.status_code == 429
        tasks.extend(asyncio.create_task(queue.pause(slot, deadline)) for slot in slots[2:])
        await asyncio.sleep(0)
        with pytest.raises(HTTPException) as full:
            await queue.pause(sibling(), deadline)
        assert full.value.status_code == 429
        assert full.value.headers["X-Faraday-Request-Accepted"] == "false"
        queue.notify("orders-a")
        await asyncio.gather(*tasks)
        assert all(s.regroup and s.wake.is_set() for s in slots)
        assert not queue.waiting

    asyncio.run(burst())
