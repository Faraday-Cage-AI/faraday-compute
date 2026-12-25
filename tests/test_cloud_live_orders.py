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
