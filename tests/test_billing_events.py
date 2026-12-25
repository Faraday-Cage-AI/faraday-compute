"""Signed sandbox fixtures using the installed Stripe SDK and a local transport."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
import stripe
from fastapi.testclient import TestClient
from test_access import access as access
from test_billing import BILLING, PORTAL, SETUP
from test_billing import processor as processor
from test_workspaces import login
from typer.testing import CliRunner

from faraday_compute.api import create_app
from faraday_compute.billing_events import MAX_BYTES, receiver
from faraday_compute.cli import app
from faraday_compute.db import CONTROL
from faraday_compute.store import Store

SECRET = "whsec_" + "z" * 30
REVISION = BILLING + "/revision"


def delivery(customer, identifier="evt_one", **options):
    event = {
        "object": "event",
        "id": identifier,
        "created": 101,
        "livemode": False,
        "type": "invoice.paid",
        "data": {
            "object": {
                "id": "in_test",
                "object": "invoice",
                "customer": customer,
                "livemode": False,
                "number": "PRIVATE",
                "amount_remaining": 784222,
            }
        },
    }
    return json.dumps({**event, **options})


def send(hook, body, *, secret=SECRET, timestamp=None):
    signature = stripe.WebhookSignature.generate_signature_header(body, secret, timestamp)
    return hook.post("/stripe", headers={"Stripe-Signature": signature}, content=body)


@pytest.fixture
def sandbox(access, processor, monkeypatch, tmp_path):
    key = tmp_path / "signing"
    key.write_text(SECRET)
    monkeypatch.setenv("FARADAY_STRIPE_TEST_WEBHOOK_SECRET_FILE", str(key))
    monkeypatch.setenv("FARADAY_STRIPE_TEST_EVENTS", "1")
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        processor.calls.clear()
        with TestClient(receiver(access[0])) as hook:
            yield api, hook, headers, customer


def test_late_duplicate_and_concurrent_events_only_prompt_current_state(sandbox, processor, access):
    api, hook, headers, customer = sandbox
    assert api.get(REVISION, headers=headers).json() == {"revision": 0}
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: send(hook, delivery(customer)), range(6)))
    assert all(r.status_code == 204 and not r.content for r in results)
    with TestClient(receiver(access[0])) as restarted:
        send(restarted, delivery(customer)).raise_for_status()
        # Old event creation times are fine with a recent delivery signature.
        send(
            restarted, delivery(customer, "evt_late", created=1, type="invoice.payment_failed")
        ).raise_for_status()
    assert api.get(REVISION, headers=headers).json() == {"revision": 2}
    assert not processor.calls
    processor.invoices = [
        {
            "object": "invoice",
            "customer": customer,
            "created": 9,
            "livemode": False,
            "number": "0002",
            "status": "paid",
            "currency": "usd",
            "total": 334,
            "amount_remaining": 0,
        }
    ]
    result = api.get(BILLING, headers=headers).raise_for_status()
    assert result.json()["event_revision"] == 2
    assert result.json()["invoices"][0]["amount_remaining"] == 0
    assert "PRIVATE" not in result.text and "evt_" not in result.text
    with Store(access[0], schema=CONTROL).connection() as db:
        rows = db.execute("SELECT * FROM billing_event_receipts").fetchall()
        assert len(rows) == 2
        assert set(rows[0].keys()) == {"event_digest", "reference"}
        assert all(len(row["event_digest"]) == 64 and len(row["reference"]) == 32 for row in rows)
    assert not any(path == "/v1/customers" for path, _ in processor.calls)


def test_refund_events_without_object_livemode_only_refresh_the_linked_account(sandbox, processor):
    api, hook, headers, customer = sandbox
    # Refunds use the enclosing event's mode. Some older payloads have no customer.
    refund = {"object": "refund", "id": "re_private", "customer": customer, "amount": 1729}
    for i, kind in enumerate(("refund.created", "refund.updated", "refund.failed")):
        event = delivery(customer, f"evt_refund{i}", type=kind, data={"object": refund})
        for _ in range(2):
            assert send(hook, event).status_code == 204
        assert api.get(REVISION, headers=headers).json()["revision"] == i + 1
    for obj, code in (
        ({"object": "refund"}, 204),
        ({**refund, "customer": "cus_unknown"}, 204),
        ({**refund, "livemode": True}, 400),
        ({**refund, "object": "invoice"}, 400),
    ):
        event = delivery(customer, type="refund.updated", data={"object": obj})
        assert send(hook, event).status_code == code
    live = delivery(customer, type="refund.failed", livemode=True, data={"object": refund})
    assert send(hook, live).status_code == 400
    assert api.get(REVISION, headers=headers).json() == {"revision": 3}
    assert not processor.calls


def test_wrong_customer_workspace_realm_and_permissions(sandbox, access, processor):
    api, hook, headers, customer = sandbox
    space = api.post("/v1/workspaces", headers=headers, json={"name": "Other"}).json()["id"]
    prefix = "/w/" + space
    api.post(prefix + PORTAL, headers=headers, json=SETUP).raise_for_status()
    processor.calls.clear()
    for obj in [delivery("cus_unlinked"), delivery(None), delivery(customer, type="unrelated")]:
        assert send(hook, obj).status_code == 204
    with TestClient(receiver(replace(access[0], access_team="different"))) as other:
        assert send(other, delivery(customer)).status_code == 204
    assert api.get(REVISION, headers=headers).json() == {"revision": 0}
    event = delivery(
        customer,
        type="customer.updated",
        data={
            "object": {
                "id": customer,
                "object": "customer",
                "livemode": False,
                "metadata": {"workspace": space},
            }
        },
    )
    assert send(hook, event).status_code == 204
    assert api.get(REVISION, headers=headers).json() == {"revision": 1}
    assert api.get(prefix + REVISION, headers=headers).json() == {"revision": 0}
    assert api.get(REVISION).status_code == 401
    assert (
        api.get(REVISION, headers={"Authorization": "Bearer " + access[0].token}).status_code == 403
    )
    assert api.get(REVISION, headers=login(access, "guest@example.com")).status_code == 403
    assert hook.get(BILLING).status_code == 404
    assert hook.get("/docs").status_code == 404
    assert api.post("/stripe", headers=headers).status_code == 404
    assert not processor.calls


def test_no_replay_raw_body_changes_or_live_deliveries(sandbox, processor):
    api, hook, headers, customer = sandbox
    payload = delivery(customer)
    stamp = int(time.time())
    sig = stripe.WebhookSignature.generate_signature_header(payload, SECRET)
    for reply in (
        hook.post("/stripe", content=payload),
        hook.post("/stripe", content=payload + " ", headers={"stripe-signature": sig}),
        hook.post(
            "/stripe", content=payload, headers={"stripe-signature": sig + ",t=" + str(stamp)}
        ),
        hook.post("/stripe", content=payload, headers=[("stripe-signature", sig)] * 2),
        send(hook, payload, secret="another"),
        send(hook, payload, timestamp=stamp - 600),
        send(hook, payload, timestamp=stamp + 600),
        send(hook, "{bad json"),
        send(hook, delivery(customer, livemode=True)),
        send(hook, delivery(customer, account="acct_foreign")),
        send(hook, delivery(customer, context="foreign")),
        send(
            hook,
            delivery(
                customer,
                data={"object": {"object": "invoice", "livemode": True, "customer": customer}},
            ),
        ),
        send(hook, delivery(customer, type="charge.refunded")),
    ):
        assert reply.status_code == 400 and not reply.content
    assert send(hook, "x" * (MAX_BYTES + 1)).status_code == 413
    assert api.get(REVISION, headers=headers).json() == {"revision": 0}
    assert not processor.calls


def test_disabled_and_event_during_refresh(sandbox, processor, monkeypatch):
    api, hook, headers, customer = sandbox
    monkeypatch.delenv("FARADAY_STRIPE_TEST_EVENTS")
    assert api.get(REVISION, headers=headers).status_code == 404
    assert "event_revision" not in api.get(BILLING, headers=headers).json()
    monkeypatch.setenv("FARADAY_STRIPE_TEST_EVENTS", "1")
    original = stripe.RequestsClient.request

    def respond(*args, **kwargs):
        send(hook, delivery(customer)).raise_for_status()
        return original(*args, **kwargs)

    monkeypatch.setattr(stripe.RequestsClient, "request", staticmethod(respond))
    assert api.get(BILLING, headers=headers).raise_for_status().json()["event_revision"] == 0
    assert api.get(REVISION, headers=headers).json() == {"revision": 1}


def test_listener_requires_initialized_directory_and_separate_secret(access, monkeypatch, tmp_path):
    settings = access[0]
    path = tmp_path / "secret"
    monkeypatch.setenv("FARADAY_STRIPE_TEST_WEBHOOK_SECRET_FILE", str(path))
    path.write_text("invalid")
    with pytest.raises(ValueError, match="signing secret"):
        receiver(settings)
    path.write_text(SECRET)
    with pytest.raises(ValueError, match="Start Studio"):
        receiver(replace(settings, database_url=""))
    with pytest.raises(ValueError, match="company sign-in"):
        receiver(replace(settings, access_team=""))
    with TestClient(create_app(settings)):
        seen = []
        monkeypatch.setattr("faraday_compute.cli.Settings.from_env", lambda: settings)
        monkeypatch.setattr(
            "faraday_compute.cli.uvicorn.run", lambda app, **opts: seen.append(opts)
        )
        result = CliRunner().invoke(app, ["billing-events"])
        assert result.exit_code == 0, result.output
        assert (
            seen[0]["host"] == "127.0.0.1"
            and not seen[0]["proxy_headers"]
            and not seen[0]["access_log"]
        )
