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


def test_local_key(tmp_path, monkeypatch):
    monkeypatch.setattr(order_session, "ROOT", tmp_path)
    cfg = endpoint()
    ws = "ws-" + "1" * 16
    for bad in [{"base_url": "https://example.org/v1"}, {"model_revision": None}, {"budget": None}]:
        with pytest.raises(ValueError):
            endpoint(**bad)
    with order_session.active_key(ws, cfg, lifetime=90) as key:
        assert order_session.read_key(ws, cfg).get_secret_value() == key
        assert order_session.read_key("ws-" + "2" * 16, cfg) is None
        assert order_session.read_key(ws, endpoint(model_revision="3" * 64)) is None
        with pytest.raises(FileExistsError), order_session.active_key(ws, cfg, lifetime=90):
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
        with order_session.active_key(ws, endpoint(), lifetime=90) as key:
            assert ask(valid + " | Balance +1").status_code == 422
            assert ask(valid).status_code == 200
            assert ask(valid.replace("QA A", "QA c")).status_code == 409
            assert ask(valid.replace("Stock 10", "Stock 9")).status_code == 409
        assert seen == [
            parse_import(s).inventory_facts()
            for s in [valid, valid.replace("QA A", "QA c"), valid.replace("Stock 10", "Stock 9")]
        ]
        assert ask(valid).status_code == 503
