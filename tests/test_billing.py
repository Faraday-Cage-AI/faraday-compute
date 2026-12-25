"""Exercise the real Stripe SDK with an in-memory HTTP transport and signed Studio sessions."""

import json
from dataclasses import replace
from urllib.parse import parse_qs, urlsplit

import pytest
import stripe
from fastapi.testclient import TestClient
from test_access import access as access
from test_workspaces import login

from faraday_compute.api import create_app
from faraday_compute.db import CONTROL
from faraday_compute.store import Store

BILLING = "/v1/billing"
PORTAL = BILLING + "/portal"
DOCUMENT = BILLING + "/document"
HOSTED = "https://invoice.stripe.com/i/acct_sample/test_current?s=em"
PDF = "https://pay.stripe.com/invoice/acct_test/test_example/pdf?s=ap"
RECEIPT = "https://pay.stripe.com/receipts/payment/test_example"
SETUP = {"action": "payment_method"}
CONFIG = "bpc_fixture"
URL = "https://billing.stripe.com/p/session/test_fixture"


class Processor:
    def __init__(self):
        self.customers = {}
        self.calls = []
        self.url = URL
        self.lose_response = False
        self.invoices = []
        self.payments = []
        self.enabled = True
        self.before_return = None

    def respond(self, method, url, headers, data, **kwargs):
        parts = urlsplit(url)
        assert parts.netloc == "api.stripe.com"
        route = parts.path
        args = parse_qs(data or parts.query)
        self.calls.append((route, args))
        if route == "/v1/billing_portal/configurations/" + CONFIG:
            result = {
                "object": "billing_portal.configuration",
                "id": CONFIG,
                "active": True,
                "livemode": False,
                "login_page": {"enabled": False},
                "features": {
                    "customer_update": {"enabled": True, "allowed_updates": ["email"]},
                    "invoice_history": {"enabled": True},
                    "payment_method_update": {"enabled": self.enabled},
                    "subscription_update": {"enabled": False},
                    "subscription_cancel": {"enabled": False},
                },
            }
        elif route == "/v1/customers":
            ref = args["metadata[faraday_reference]"][0]
            assert headers["Idempotency-Key"] == ref
            assert args == {"metadata[faraday_reference]": [ref]}
            result = self.customers.setdefault(
                ref,
                {
                    "object": "customer",
                    "id": "cus_" + ref,
                    "livemode": False,
                    "metadata": {"faraday_reference": ref},
                    "email": "private@example.org",
                    "invoice_credit_balance": {"usd": -300, "eur": 25},
                    "invoice_settings": {"default_payment_method": "pm_private"},
                },
            )
            if self.lose_response:
                raise stripe.APIConnectionError("PRIVATE-ERROR")
        elif route == "/v1/customers/search":
            result = {
                "object": "search_result",
                "data": list(self.customers.values()),
                "has_more": False,
            }
        elif route.startswith("/v1/customers/cus_"):
            result = self.customers[route.split("_")[-1]]
        elif route == "/v1/billing_portal/sessions":
            assert args["configuration"] == [CONFIG]
            assert args["customer"][0].removeprefix("cus_") in self.customers
            result = {
                "object": "billing_portal.session",
                "id": "bps_private",
                "customer": args["customer"][0],
                "configuration": CONFIG,
                "return_url": args["return_url"][0],
                "livemode": False,
                "url": self.url,
            }
            if self.before_return:
                self.before_return()
        elif route in ("/v1/payment_intents", "/v1/invoices"):
            assert args["customer"][0].removeprefix("cus_") in self.customers
            rows = self.invoices if route == "/v1/invoices" else self.payments
            assert method.lower() == "get" and args["limit"] == ["10"]
            if "status" in args:
                assert route == "/v1/invoices" and args["status"] == ["open"]
                rows = [v for v in rows if v["status"] == "open"]
            if "starting_after" in args:
                (after,) = args["starting_after"]
                offset = next((i + 1 for i, row in enumerate(rows) if row["id"] == after), None)
                if offset is None:
                    raise stripe.InvalidRequestError("Missing entry", "starting_after")
                rows = rows[offset:]
            result = {"object": "list", "data": rows[:10], "has_more": len(rows) > 10, "url": route}
            if self.before_return:
                self.before_return()
        else:
            pytest.fail(f"Unplanned processor operation {method} {route}")
        return json.dumps(result), 200, {}


@pytest.fixture
def processor(monkeypatch, tmp_path):
    fake = Processor()
    key = tmp_path / "test-key"
    key.write_text("rk_test_" + "x" * 24)
    monkeypatch.setenv("FARADAY_STRIPE_TEST_KEY_FILE", str(key))
    monkeypatch.setenv("FARADAY_STRIPE_PORTAL_CONFIG", CONFIG)
    monkeypatch.setattr(stripe.RequestsClient, "request", fake.respond)
    return fake


def test_admin_scope_and_forbidden_overrides(access, processor):
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        assert api.get(BILLING).status_code == 401
        token = {"Authorization": "Bearer " + access[0].token}
        assert api.get(BILLING, headers=token).status_code == 403
        assert api.get(BILLING, headers=owner).json() == {"state": "unlinked"}
        assert (
            api.post(
                PORTAL,
                headers=owner,
                json={**SETUP, "customer": "cus_other", "return_url": "https://example.org"},
            ).status_code
            == 422
        )
        assert (
            api.post(
                PORTAL,
                headers={k: v for k, v in owner.items() if "csrf" not in k.lower()},
                json=SETUP,
            ).status_code
            == 403
        )
        space = api.post("/v1/workspaces", headers=owner, json={"name": "Lab"}).json()["id"]
        people = "/v1/workspaces/" + space
        prefix = "/w/" + space
        invite = api.post(
            people + "/invitations",
            headers=owner,
            json={"email": "guest@example.com", "role": "operator"},
        ).json()["id"]
        api.post(people + "/invitations/" + invite + "/accept", headers=guest).raise_for_status()
        assert api.get(prefix + BILLING, headers=guest).status_code == 403
        assert api.post(prefix + PORTAL, headers=guest, json=SETUP).status_code == 403
        assert [path for path, _ in processor.calls] == [
            "/v1/billing_portal/configurations/" + CONFIG
        ]

        link = api.post(prefix + PORTAL, headers=owner, json=SETUP)
        assert link.json() == {"url": URL} and link.headers["cache-control"] == "no-store"
        args = processor.calls[-1][1]
        assert args["return_url"] == [
            "https://studio.example.com/studio/billing?workspace=" + space
        ]
        assert args["flow_data[type]"] == ["payment_method_update"]
        assert args["flow_data[after_completion][type]"] == ["redirect"]
        assert args["flow_data[after_completion][redirect][return_url]"] == args["return_url"]
        assert api.get(BILLING, headers=owner).json() == {"state": "unlinked"}
        assert api.post(PORTAL, headers=owner, json={"action": "manage"}).status_code == 200
        args = processor.calls[-1][1]
        assert args["return_url"] == ["https://studio.example.com/studio/billing?workspace=home"]
        assert not any(key.startswith("flow_data") for key in args)
        assert len(processor.customers) == 2
        assert api.get(prefix + BILLING, headers=guest).status_code == 403

        def demote():
            api.patch(
                people + "/members/" + invite, headers=owner, json={"role": "viewer"}
            ).raise_for_status()

        api.patch(
            people + "/members/" + invite, headers=owner, json={"role": "admin"}
        ).raise_for_status()
        processor.before_return = demote
        assert api.post(prefix + PORTAL, headers=guest, json=SETUP).status_code == 403
        assert api.get(prefix + BILLING, headers=guest).status_code == 403


@pytest.mark.parametrize(
    "revoke_after", ["/v1/billing_portal/configurations/" + CONFIG, "/v1/customers"]
)
def test_revocation_during_setup_stops_the_next_write(access, processor, monkeypatch, revoke_after):
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        space = api.post("/v1/workspaces", headers=owner, json={"name": "Lab"}).json()["id"]
        people = "/v1/workspaces/" + space
        invite = api.post(
            people + "/invitations",
            headers=owner,
            json={"email": "guest@example.com", "role": "admin"},
        ).json()["id"]
        api.post(people + "/invitations/" + invite + "/accept", headers=guest).raise_for_status()

        def revoke(*args, **kwargs):
            response = processor.respond(*args, **kwargs)
            if processor.calls[-1][0] == revoke_after:
                api.patch(
                    people + "/members/" + invite, headers=owner, json={"role": "viewer"}
                ).raise_for_status()
            return response

        monkeypatch.setattr(stripe.RequestsClient, "request", staticmethod(revoke))
        route = "/w/" + space + PORTAL
        assert api.post(route, headers=guest, json=SETUP).status_code == 403
        assert processor.calls[-1][0] == revoke_after
        assert api.post(route, headers=owner, json=SETUP).json() == {"url": URL}
        assert len(processor.customers) == 1


def test_no_method_decline_and_recovery_use_only_current_processor_data(access, processor):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))
        customer["invoice_settings"]["default_payment_method"] = None
        assert api.get(BILLING, headers=headers).json()["has_payment_method"] is False
        payment = {
            "object": "payment_intent",
            "id": "pi_private",
            "customer": customer["id"],
            "currency": "usd",
            "livemode": False,
            "created": 100,
            "status": "requires_payment_method",
            "amount_received": 0,
            "amount_capturable": 0,
            "latest_charge": None,
        }
        processor.payments = [payment]
        assert "declined" not in api.get(BILLING, headers=headers).json()["payments"][0]
        payment["last_payment_error"] = {"code": "card_declined", "message": "private details"}
        failed = api.get(BILLING, headers=headers)
        assert failed.json()["payments"][0]["declined"] is True
        assert "private" not in failed.text and "card_declined" not in failed.text
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer["invoice_settings"]["default_payment_method"] = "pm_replaced"
        updated = api.get(BILLING, headers=headers).json()
        assert updated["has_payment_method"] is True
        assert updated["payments"][0]["declined"] is True
        payment.update(status="succeeded", amount_received=650)
        recovered = api.get(BILLING, headers=headers).json()["payments"][0]
        assert "declined" not in recovered and recovered["amount_received"] == 650
        assert len(processor.customers) == 1


@pytest.mark.parametrize("expired", [True, False])
def test_lost_response_recovers_after_restart_without_charging(access, processor, expired):
    headers = login(access)
    processor.lose_response = True
    with TestClient(create_app(access[0])) as api:
        failure = api.post(PORTAL, headers=headers, json=SETUP)
        assert failure.status_code == 502 and "PRIVATE" not in failure.text
    if expired:
        with Store(access[0], schema=CONTROL).connection() as db:
            db.execute("UPDATE billing_accounts SET started=0")
    processor.lose_response = False
    with TestClient(create_app(access[0])) as api:
        assert api.post(PORTAL, headers=headers, json=SETUP).json() == {"url": URL}
        assert api.post(PORTAL, headers=headers, json=SETUP).json() == {"url": URL}
        assert len(processor.customers) == 1
        assert sum(path == "/v1/customers" for path, _ in processor.calls) == (1 if expired else 2)
        assert api.get(BILLING, headers=headers).json()["state"] == "linked"


def test_latest_invoice_auth_and_refund_without_payment_data_or_internal_holds(access, processor):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))
        common = {"customer": customer["id"], "currency": "usd", "livemode": False, "created": 100}
        processor.invoices = [
            {
                **common,
                "object": "invoice",
                "number": "0001",
                "status": "open",
                "total": 650,
                "amount_remaining": 650,
                "invoice_pdf": "PRIVATE",
            }
        ]
        payment = {
            **common,
            "object": "payment_intent",
            "id": "pi_private",
            "status": "requires_capture",
            "amount_received": 0,
            "amount_capturable": 650,
            "latest_charge": None,
            "client_secret": "PRIVATE",
        }
        processor.payments = [payment]
        first = api.get(BILLING, headers=headers)
        assert first.json()["credits"] == {"eur": 25}
        assert first.json()["next_invoice_debits"] == {"usd": 300}
        assert first.json()["payments"][0]["amount_capturable"] == 650
        assert first.json()["invoices"][0]["amount_remaining"] == 650
        assert "private" not in first.text.lower() and "cus_" not in first.text
        payment.update(
            amount_received=650,
            amount_capturable=0,
            status="succeeded",
            latest_charge={
                **common,
                "object": "charge",
                "id": "ch_exact",
                "amount_refunded": 100,
                "refunds": _refunds(customer["id"], "pi_private", ("succeeded", 100)),
                "payment_intent": "pi_private",
                "receipt_url": "PRIVATE",
            },
        )
        second = api.get(BILLING, headers=headers)
        assert second.json()["payments"][0]["amount_refunded"] == 100
        assert second.json()["payments"][0]["amount_capturable"] == 0
        assert "private" not in second.text.lower()
        payment["latest_charge"]["customer"] = "cus_other"
        assert api.get(BILLING, headers=headers).status_code == 502
        payment["latest_charge"] = None
        processor.invoices[0]["customer"] = "cus_other"
        assert api.get(BILLING, headers=headers).status_code == 502
        customer["metadata"].clear()
        assert api.post(PORTAL, headers=headers, json=SETUP).status_code == 502


def test_next_invoice_balances_do_not_use_default_currency_sign_or_open_invoices(access, processor):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))
        customer.update(balance=-300, invoice_credit_balance={"usd": 300, "jpy": -50, "eur": 0})
        result = api.get(BILLING, headers=headers).raise_for_status().json()
        assert result["credits"] == {"usd": 300}
        assert result["next_invoice_debits"] == {"jpy": 50}
        assert result["invoices"] == []
        customer.update(balance=100, invoice_credit_balance={"usd": -100})
        refreshed = api.get(BILLING, headers=headers).raise_for_status().json()
        assert refreshed["credits"] == {}
        assert refreshed["next_invoice_debits"] == {"usd": 100}
        customer.update(invoice_credit_balance={})
        cleared = api.get(BILLING, headers=headers).raise_for_status().json()
        assert cleared["credits"] == cleared["next_invoice_debits"] == {}


def test_unconfigured_live_or_unsafe_portal_fails_closed(access, processor, monkeypatch, tmp_path):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        processor.enabled = False
        assert api.get(BILLING, headers=headers).status_code == 502
        assert api.post(PORTAL, headers=headers, json=SETUP).status_code == 502
        assert not processor.customers
        processor.enabled = True
        processor.url = "https://billing.stripe.com.example.org/p/session/test"
        assert api.post(PORTAL, headers=headers, json=SETUP).status_code == 502
        processor.calls.clear()
        (tmp_path / "test-key").write_text("rk_live_" + "x" * 24)
        assert api.post(PORTAL, headers=headers, json=SETUP).status_code == 503
        monkeypatch.delenv("FARADAY_STRIPE_TEST_KEY_FILE")
        assert api.get(BILLING, headers=headers).json() == {"state": "disabled"}
        assert api.post(PORTAL, headers=headers, json=SETUP).status_code == 503
        assert not processor.calls


def test_contact_is_local_versioned_and_loses_eligibility_with_admin_access(access, processor):
    headers = login(access)
    path = BILLING + "/contact"
    with TestClient(create_app(access[0])) as api:
        people = api.get(path, headers=headers).json()
        member = next(iter(people["admins"]))
        update = {"member": member, "expected_revision": 0}
        assert api.post(path, headers=headers, json=update).json()["member"] == member
        assert api.post(path, headers=headers, json=update).status_code == 409
        space = api.post("/v1/workspaces", headers=headers, json={"name": "Other"}).json()["id"]
        target = f"/w/{space}" + path
        assert api.get(target, headers=headers).json()["member"] is None
        assert api.post(target, headers=headers, json=update).status_code == 409
        other = login(access, "other@example.com")
        base = f"/v1/workspaces/{space}"
        invite = api.post(
            base + "/invitations",
            headers=headers,
            json={"email": "other@example.com", "role": "admin"},
        ).json()["id"]
        update["member"] = invite
        assert api.post(target, headers=headers, json=update).status_code == 409
        api.post(base + "/invitations/" + invite + "/accept", headers=other).raise_for_status()
        assert api.post(target, headers=headers, json=update).json()["member"] == invite
        api.patch(
            base + "/members/" + invite, headers=headers, json={"role": "operator"}
        ).raise_for_status()
        assert api.get(target, headers=other).status_code == 403
        assert api.post(target, headers=other, json=update).status_code == 403
        result = api.get(target, headers=headers).json()
        assert result["member"] is None and result["revision"] == 2
        assert invite not in result["admins"]
        assert (
            api.post(
                path, headers={"Authorization": "Bearer " + access[0].token}, json=update
            ).status_code
            == 403
        )
    with TestClient(create_app(access[0])) as api:
        assert api.get(path, headers=headers).json()["member"] == member
        cleared = api.post(path, headers=headers, json={"member": None, "expected_revision": 1})
        assert cleared.json()["member"] is None
    assert not processor.calls


def test_removed_seed_admin_does_not_regain_contact_on_reconfiguration(access):
    primary = access[0]
    both = replace(primary, access_emails=(*primary.access_emails, "billing@example.org"))
    headers = login(access)
    path = BILLING + "/contact"
    with TestClient(create_app(both)) as api:
        members = api.get(path, headers=headers).json()["admins"]
        member = next(k for k, email in members.items() if email == "billing@example.org")
        assert (
            api.post(path, headers=headers, json={"member": member, "expected_revision": 0}).json()[
                "revision"
            ]
            == 1
        )
    with TestClient(create_app(primary)) as api:
        result = api.get(path, headers=headers).json()
        assert result["revision"] == 2 and result["member"] is None
    with TestClient(create_app(both)) as api:
        result = api.get(path, headers=headers).json()
        assert member in result["admins"]
        assert result["revision"] == 2 and result["member"] is None


def _refunds(customer, intent, *items):
    return {
        "object": "list",
        "has_more": False,
        "url": "/v1/refunds",
        "data": [
            dict(
                object="refund",
                id=f"re_private{i}",
                charge="ch_exact",
                customer=customer,
                payment_intent=intent,
                currency="usd",
                status=state,
                amount=amount,
                reason="private",
            )
            for i, (state, amount) in enumerate(items)
        ],
    }


def _documents(processor, customer):
    common = {"customer": customer, "currency": "usd", "livemode": False, "created": 100}
    invoice = dict(
        common,
        object="invoice",
        id="in_exact",
        number="INV-27",
        status="paid",
        total=650,
        amount_remaining=0,
        invoice_pdf=PDF,
    )
    charge = dict(
        common,
        object="charge",
        id="ch_exact",
        status="succeeded",
        amount_refunded=50,
        payment_intent="pi_test",
        receipt_url=RECEIPT,
    )
    payment = dict(
        common,
        object="payment_intent",
        id="pi_test",
        status="succeeded",
        amount_received=650,
        amount_capturable=0,
        latest_charge=charge,
    )
    processor.invoices = [invoice]
    processor.payments = [payment]
    return invoice, charge


def test_only_settled_refunds_count_and_a_failed_refund_can_recover(access, processor):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        _, charge = _documents(processor, customer)
        refunds = _refunds(
            customer,
            "pi_test",
            ("succeeded", 50),
            ("pending", 100),
            ("pending", 25),
            ("requires_action", 75),
            ("canceled", 12),
            ("failed", 10),
        )
        charge.update(refunds=refunds, amount_refunded=250)
        processor.calls.clear()
        response = api.get(BILLING, headers=headers).raise_for_status()
        payment = response.json()["payments"][0]
        assert payment["amount_refunded"] == 50
        assert payment["refund_activity"] == {
            "pending": 125,
            "requires_action": 75,
            "canceled": 12,
            "failed": 10,
        }
        assert "private" not in response.text and "ch_exact" not in response.text
        payment_calls = [args for path, args in processor.calls if path == "/v1/payment_intents"]
        assert len(payment_calls) == 1
        assert payment_calls[0]["expand[0]"] == ["data.latest_charge.refunds"]
        assert not any(path.startswith("/v1/refunds") for path, _ in processor.calls)
        refunds["data"][1]["status"] = "failed"
        charge["amount_refunded"] = 150
        failed = api.get(BILLING, headers=headers).json()["payments"][0]
        assert failed["amount_refunded"] == 50
        assert failed["refund_activity"]["failed"] == 110
        charge.update(
            amount_refunded=650, refunds=_refunds(customer, "pi_test", ("succeeded", 650))
        )
        paid = api.get(BILLING, headers=headers).json()["payments"][0]
        assert paid["amount_refunded"] == 650
        assert "refund_activity" not in paid


def test_partial_or_unverified_refund_history_cannot_claim_a_refund(access, processor):
    headers = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=headers, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        _, charge = _documents(processor, customer)
        refunds = _refunds(customer, "pi_test", ("succeeded", 50))
        for details in (
            None,
            {**refunds, "has_more": True},
            _refunds(customer, "pi_test", ("new_state", 50)),
            _refunds(customer, "pi_test", ("succeeded", 25)),
            _refunds(customer, "pi_test"),
        ):
            charge["refunds"] = details
            row = api.get(BILLING, headers=headers).raise_for_status().json()["payments"][0]
            assert row["amount_refunded"] is None and "refund_activity" not in row
            assert row["document"] and row["amount_received"] == 650
        for key, value in (
            ("charge", "ch_other"),
            ("customer", "cus_other"),
            ("payment_intent", "pi_other"),
            ("currency", "eur"),
            ("livemode", True),
            ("amount", -50),
            ("amount", True),
        ):
            charge["refunds"] = _refunds(customer, "pi_test", ("succeeded", 50))
            charge["refunds"]["data"][0][key] = value
            assert api.get(BILLING, headers=headers).status_code == 502
        charge["refunds"] = _refunds(customer, "pi_test", ("succeeded", 50))
        charge["refunds"]["data"] *= 2
        assert api.get(BILLING, headers=headers).status_code == 502


def test_documents_are_on_demand_and_match_the_current_charge_or_invoice(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0])) as api:

        def open_doc(data):
            return api.post(DOCUMENT, headers=owner, json=data)

        assert open_doc({"kind": "invoice", "reference": "1" * 64}).status_code == 404
        assert not processor.calls
        api.post(PORTAL, headers=owner, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        invoice, charge = _documents(processor, customer)
        processor.calls.clear()
        listing = api.get(BILLING, headers=owner)
        for secret in (PDF, RECEIPT, "ch_exact", "in_exact", "pi_test", customer):
            assert secret not in listing.text
        pdf = {"kind": "invoice", "reference": listing.json()["invoices"][0]["document"]}
        receipt = {"kind": "receipt", "reference": listing.json()["payments"][0]["document"]}
        assert pdf["reference"] != receipt["reference"]
        assert open_doc({**pdf, "url": PDF}).status_code == 422
        assert open_doc({**receipt, "kind": "invoice"}).status_code == 409
        assert open_doc({**pdf, "reference": "in_exact"}).status_code == 422
        invoice["invoice_pdf"] = PDF.replace("test_example", "test_new")
        processor.invoices.insert(0, dict(invoice, id="in_new", invoice_pdf=PDF))
        current = open_doc(pdf)
        assert current.headers["cache-control"] == "no-store"
        assert current.json() == {"url": invoice["invoice_pdf"]}
        assert open_doc(receipt).json() == {"url": RECEIPT}
        # A replacement charge on the same intent must not inherit its receipt.
        charge["id"] = "ch_replaced"
        assert open_doc(receipt).status_code == 409
        processor.invoices.pop()
        assert open_doc(pdf).status_code == 409
        assert all(
            route not in ("/v1/customers", "/v1/billing_portal/sessions")
            for route, _ in processor.calls
        )


def test_draft_unpaid_and_invalid_links_have_no_document(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=owner, json=SETUP).raise_for_status()
        invoice, charge = _documents(processor, next(iter(processor.customers.values()))["id"])
        before = api.get(BILLING, headers=owner).json()
        invoice["status"] = "draft"
        charge["status"] = "failed"
        assert '"document"' not in api.get(BILLING, headers=owner).text
        invoice["status"] = "open"
        charge["status"] = "succeeded"
        for unsafe in (
            None,
            RECEIPT.replace(".com/", ".com.example.org/"),
            PDF + "/../../pay",
            RECEIPT + "#fragment",
            PDF.replace("/pdf?", "/billing?"),
            RECEIPT + "\n",
        ):
            invoice["invoice_pdf"] = unsafe
            charge["receipt_url"] = unsafe
            listing = api.get(BILLING, headers=owner)
            assert listing.status_code == 200 and '"document"' not in listing.text
        for kind, key in [("invoice", "invoices"), ("receipt", "payments")]:
            data = {"kind": kind, "reference": before[key][0]["document"]}
            assert api.post(DOCUMENT, headers=owner, json=data).status_code == 409
        charge["livemode"] = True
        assert api.post(DOCUMENT, headers=owner, json=data).status_code == 502


@pytest.mark.parametrize(("kind", "key"), [("invoice", "document"), ("hosted_invoice", "review")])
def test_billing_document_rechecks_admin_and_workspace_ownership(access, processor, kind, key):
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        space = api.post("/v1/workspaces", headers=owner, json={"name": "Other"}).json()["id"]
        other = "/w/" + space
        for prefix in ("", other):
            api.post(prefix + PORTAL, headers=owner, json=SETUP).raise_for_status()
        customers = list(processor.customers.values())
        invoice, _ = _documents(processor, customers[0]["id"])
        invoice.update(status="open", amount_remaining=650, hosted_invoice_url=HOSTED)
        ref = api.get(BILLING, headers=owner).json()["invoices"][0][key]
        data = {"kind": kind, "reference": ref}
        assert api.post(DOCUMENT, json=data).status_code == 401
        assert (
            api.post(
                DOCUMENT, json=data, headers={"Authorization": "Bearer " + access[0].token}
            ).status_code
            == 403
        )
        assert (
            api.post(
                DOCUMENT,
                json=data,
                headers={k: v for k, v in owner.items() if "csrf" not in k.lower()},
            ).status_code
            == 403
        )
        # Provider rows belonging to a different customer must fail verification.
        assert api.post(other + DOCUMENT, headers=owner, json=data).status_code == 502
        invoice, _ = _documents(processor, customers[1]["id"])
        invoice.update(status="open", amount_remaining=650, hosted_invoice_url=HOSTED)
        assert api.post(other + DOCUMENT, headers=owner, json=data).status_code == 409
        people = "/v1/workspaces/" + space
        invite = api.post(
            people + "/invitations",
            headers=owner,
            json={"role": "admin", "email": "guest@example.com"},
        ).json()["id"]
        api.post(people + "/invitations/" + invite + "/accept", headers=guest).raise_for_status()
        data["reference"] = api.get(other + BILLING, headers=guest).json()["invoices"][0][key]

        def revoke():
            api.patch(
                people + "/members/" + invite, headers=owner, json={"role": "viewer"}
            ).raise_for_status()

        processor.before_return = revoke
        denied = api.post(other + DOCUMENT, headers=guest, json=data)
        assert denied.status_code == 403 and PDF not in denied.text and HOSTED not in denied.text
        processor.calls.clear()
        assert api.post(other + DOCUMENT, headers=guest, json=data).status_code == 403
        assert not processor.calls


def test_open_balance_behind_more_recent_invoices_and_recovery(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=owner, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        invoice, _ = _documents(processor, customer)
        paid = [dict(invoice, id=f"in_paid{i}", number=f"PAID-{i}") for i in range(10)]
        invoice.update(
            status="open",
            amount_remaining=499,
            hosted_invoice_url=HOSTED,
            next_payment_attempt=1798399100,
        )
        processor.invoices = [*paid, invoice]
        processor.calls.clear()

        assert api.get(BILLING + "?invoice_status=other", headers=owner).status_code == 422
        recent = api.get(BILLING, headers=owner).json()
        assert recent["more_invoices"] and len(recent["invoices"]) == 10
        assert not any("review" in row for row in recent["invoices"])
        url = BILLING + "?invoice_status=open"
        listing = api.get(url, headers=owner)
        assert not any(v in listing.text for v in (customer, invoice["id"], HOSTED, PDF))
        assert listing.json()["invoice_status"] == "open"
        assert listing.json()["more_invoices"] is False
        (row,) = listing.json()["invoices"]
        assert row["next_payment_attempt"] == 1798399100 and "due_date" not in row
        assert row["amount_remaining"] == 499 and row["review"] != row["document"]
        review = {"kind": "hosted_invoice", "reference": row["review"], "invoice_status": "open"}

        def open_link(**overrides):
            return api.post(DOCUMENT, headers=owner, json={**review, **overrides})

        assert open_link(customer=customer).status_code == 422
        assert open_link(url=HOSTED).status_code == 422
        assert open_link(invoice_status=None).status_code == 409
        assert open_link(kind="invoice").status_code == 409
        assert open_link(reference=row["document"]).status_code == 409
        assert open_link(kind="invoice", reference=row["document"]).json() == {"url": PDF}
        invoice["hosted_invoice_url"] = HOSTED.replace("test_current", "test_renewed")
        response = open_link()
        assert response.json() == {"url": invoice["hosted_invoice_url"]}
        assert response.headers["cache-control"] == "no-store"

        for changed in (
            dict(currency="cad"),
            dict(next_payment_attempt=1798399101),
            dict(next_payment_attempt=None, due_date=1798399100),
            dict(total=800),
            dict(amount_remaining=199),
            dict(id="in_replaced"),
        ):
            processor.invoices = [{**invoice, **changed}]
            assert open_link().status_code == 409
        for changed in (
            dict(amount_remaining=0),
            dict(status="paid"),
            dict(status="void"),
            dict(status="draft"),
            dict(status="uncollectible"),
        ):
            processor.invoices = [{**invoice, **changed}]
            assert open_link().status_code == 409
            assert "review" not in api.get(BILLING, headers=owner).json()["invoices"][0]
        assert api.get(url, headers=owner).json()["invoices"] == []
        assert all(
            route not in ("/v1/customers", "/v1/billing_portal/sessions")
            for route, _ in processor.calls
        )
        assert all(
            args.get("customer") == [customer]
            for route, args in processor.calls
            if route == "/v1/invoices"
        )


def test_hosted_invoice_is_test_only_and_requires_the_exact_target(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0])) as api:
        api.post(PORTAL, headers=owner, json=SETUP).raise_for_status()
        invoice, _ = _documents(processor, next(iter(processor.customers.values()))["id"])
        invoice.update(
            status="open",
            amount_remaining=650,
            hosted_invoice_url=HOSTED,
            invoice_pdf=None,
            due_date=1798399100,
        )
        row = api.get(BILLING, headers=owner).json()["invoices"][0]
        assert "document" not in row
        assert row["due_date"] == 1798399100 and "next_payment_attempt" not in row
        data = {"kind": "hosted_invoice", "reference": row["review"]}
        for unsafe in (
            PDF,
            RECEIPT,
            None,
            HOSTED.replace("test_", "live_"),
            HOSTED.replace(".com/", ".com.example.org/"),
            HOSTED.replace("https:", "http:"),
            HOSTED + "#fragment",
            HOSTED + "\n",
            HOSTED.replace("/test_", "/../test_"),
        ):
            invoice["hosted_invoice_url"] = unsafe
            assert "review" not in api.get(BILLING, headers=owner).json()["invoices"][0]
            assert api.post(DOCUMENT, headers=owner, json=data).status_code == 409
        invoice.update(livemode=True, hosted_invoice_url=HOSTED)
        denied = api.post(DOCUMENT, headers=owner, json=data)
        assert denied.status_code == 502 and HOSTED not in denied.text


def _history(processor, customer):
    invoice, charge = _documents(processor, customer)
    payment = processor.payments[0]
    processor.invoices = [
        dict(
            invoice,
            id=f"in_private{i}",
            number=f"TEST-{i}",
            status="paid" if i < 3 else "open",
            amount_remaining=0 if i < 3 else 650,
            hosted_invoice_url=HOSTED.replace("current", f"i{i}"),
            invoice_pdf=PDF.replace("example", f"i{i}"),
        )
        for i in range(25)
    ]
    processor.payments = [
        dict(
            payment,
            id=f"pi_private{i}",
            amount_received=1000 + i,
            latest_charge=dict(
                charge,
                id=f"ch_private{i}",
                payment_intent=f"pi_private{i}",
                receipt_url=RECEIPT.replace("example", f"p{i}"),
            ),
        )
        for i in range(15)
    ]


def test_older_billing_documents_use_independent_customer_scoped_pages(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0]), headers=owner) as api:
        api.post(PORTAL, json=SETUP).raise_for_status()
        customer = next(iter(processor.customers.values()))["id"]
        _history(processor, customer)
        processor.calls.clear()
        first = api.get(BILLING).raise_for_status().json()
        assert first["invoices"][-1]["number"] == "TEST-9"
        inv, pay = first["next_invoice_after"], first["next_payment_after"]
        assert inv != pay
        # An insert cannot shift the next page or repeat the last invoice.
        processor.invoices.insert(0, dict(processor.invoices[0], id="in_latest", number="NEW"))
        r = api.get(BILLING, params={"invoice_after": inv, "payment_after": pay}).raise_for_status()
        second = r.json()
        assert r.headers["cache-control"] == "no-store"
        assert second["invoice_after"] == inv and second["payment_after"] == pay
        assert [x["number"] for x in second["invoices"]] == [f"TEST-{i}" for i in range(10, 20)]
        assert [x["amount_received"] for x in second["payments"]] == list(range(1010, 1015))
        assert second["more_invoices"] and not second["more_payments"]
        assert "next_payment_after" not in second
        assert not any(
            v in r.text
            for v in [
                customer,
                "in_private",
                "pi_private",
                "ch_private",
                "stripe.com",
                access[0].token,
            ]
        )
        invoice = second["invoices"][0]
        pdf = dict(kind="invoice", reference=invoice["document"], after=inv)
        receipt = dict(kind="receipt", reference=second["payments"][0]["document"], after=pay)
        assert api.post(DOCUMENT, json=pdf).json() == {"url": PDF.replace("example", "i10")}
        assert api.post(DOCUMENT, json=receipt).json() == {"url": RECEIPT.replace("example", "p10")}
        for row in (pdf, receipt):
            assert api.post(DOCUMENT, json={**row, "after": None}).status_code == 409
        processor.payments[10]["latest_charge"]["id"] = "ch_replaced"
        assert api.post(DOCUMENT, json=receipt).status_code == 409
        third = api.get(BILLING, params={"invoice_after": second["next_invoice_after"]}).json()
        assert third["invoices"][0]["number"] == "TEST-20"
        assert third["payments"][0]["amount_received"] == 1000
        assert not third["more_invoices"] and "next_invoice_after" not in third
        assert all(
            args.get("customer") == [customer] and args["limit"] == ["10"]
            for path, args in processor.calls
            if path in ("/v1/invoices", "/v1/payment_intents")
        )
        assert not any(
            path in ("/v1/customers", "/v1/billing_portal/sessions") for path, _ in processor.calls
        )


def test_open_invoice_history_revalidates_amount_and_scope(access, processor):
    owner = login(access)
    with TestClient(create_app(access[0]), headers=owner) as api:
        api.post(PORTAL, json=SETUP).raise_for_status()
        _history(processor, next(iter(processor.customers.values()))["id"])
        filters = {"invoice_status": "open"}
        first = api.get(BILLING, params=filters).json()
        after = first["next_invoice_after"]
        params = {**filters, "invoice_after": after}
        second = api.get(BILLING, params=params).raise_for_status().json()
        invoice = second["invoices"][0]
        assert invoice["number"] == "TEST-13"
        review = dict(kind="hosted_invoice", reference=invoice["review"], after=after, **filters)
        assert api.post(DOCUMENT, json=review).json() == {"url": HOSTED.replace("current", "i13")}
        assert api.post(
            DOCUMENT, json={**review, "kind": "invoice", "reference": invoice["document"]}
        ).json() == {"url": PDF.replace("example", "i13")}
        processor.invoices[13]["amount_remaining"] = 100
        assert api.post(DOCUMENT, json=review).status_code == 409
        processor.invoices[13]["status"] = "paid"
        assert api.post(DOCUMENT, json=review).status_code == 409
        processor.invoices[14]["customer"] = "cus_someone_else"
        assert api.get(BILLING, params=params).status_code == 502
        processor.invoices = processor.invoices[:13]
        assert api.get(BILLING, params=params).status_code == 409
        processor.invoices = []
        assert api.get(BILLING, params=params).status_code == 409


def test_billing_page_is_bound_to_workspace_list_filter_and_lifetime(
    access, processor, monkeypatch
):
    from cryptography.fernet import Fernet

    owner = login(access)
    with TestClient(create_app(access[0]), headers=owner) as api:
        api.post(PORTAL, json=SETUP).raise_for_status()
        _history(processor, next(iter(processor.customers.values()))["id"])
        first = api.get(BILLING).raise_for_status().json()
        after = first["next_invoice_after"]
        other = "/w/" + api.post("/v1/workspaces", json={"name": "Other"}).json()["id"]
        api.post(other + PORTAL, json=SETUP).raise_for_status()
        processor.calls.clear()
        for query in (
            {"invoice_after": after[:-8] + "abcdabcd"},
            {"invoice_after": "in_private9"},
            {"invoice_after": after, "invoice_status": "open"},
            {"payment_after": after},
        ):
            assert api.get(BILLING, params=query).status_code == 409
        wrong = {"invoice_after": after}
        assert api.get(other + BILLING, params=wrong).status_code == 409
        document = dict(kind="invoice", reference="a" * 64, after=after)
        assert api.post(other + DOCUMENT, json=document).status_code == 409
        assert api.post(DOCUMENT, json={**document, "kind": "receipt"}).status_code == 409
        assert api.get(BILLING, params={"invoice_after": "x" * 2048}).status_code == 422
        token = {"Authorization": "Bearer " + access[0].token}
        assert api.get(BILLING, params=wrong, headers=token).status_code == 403
        assert not processor.calls
        # Simulate a signed, outdated page without expiring the Studio session.
        with monkeypatch.context() as mp:
            mp.setattr(Fernet, "encrypt", lambda self, data: self.encrypt_at_time(data, 1))
            expired = api.get(BILLING).json()["next_invoice_after"]
        processor.calls.clear()
        assert api.get(BILLING, params={"invoice_after": expired}).status_code == 409
        assert not processor.calls


def test_page_rechecks_admin_after_reading_older_entries(access, processor):
    owner, guest = login(access), login(access, "guest@example.com")
    with TestClient(create_app(access[0])) as api:
        space = api.post("/v1/workspaces", headers=owner, json={"name": "Other"}).json()["id"]
        people = "/v1/workspaces/" + space
        other = "/w/" + space
        api.post(other + PORTAL, headers=owner, json=SETUP).raise_for_status()
        _history(processor, next(iter(processor.customers.values()))["id"])
        invite = api.post(
            people + "/invitations",
            headers=owner,
            json={"role": "admin", "email": "guest@example.com"},
        ).json()["id"]
        api.post(people + "/invitations/" + invite + "/accept", headers=guest).raise_for_status()
        first = api.get(other + BILLING, headers=guest).raise_for_status().json()

        def revoke():
            processor.before_return = None
            api.patch(
                people + "/members/" + invite, headers=owner, json={"role": "viewer"}
            ).raise_for_status()

        processor.before_return = revoke
        query = {
            "invoice_after": first["next_invoice_after"],
            "payment_after": first["next_payment_after"],
        }
        denied = api.get(other + BILLING, headers=guest, params=query)
        assert denied.status_code == 403 and "TEST-10" not in denied.text
        processor.calls.clear()
        assert api.get(other + BILLING, headers=guest, params=query).status_code == 403
        assert not processor.calls
