"""Hosted test billing for company admins. Only Stripe can supply payment activity."""

import hashlib
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlencode
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field

from .billing_events import revision
from .learning_models import Contract
from .workspaces import WorkspaceDirectory


class ContactChange(Contract):
    member: str | None = Field(pattern=r"^[a-f0-9]{32}$")
    expected_revision: int = Field(ge=0, strict=True)


class PortalRequest(Contract):
    action: Literal["manage", "payment_method"]


class DocumentRequest(Contract):
    kind: Literal["invoice", "receipt", "hosted_invoice"]
    invoice_status: Literal["open"] | None = None
    reference: str = Field(pattern=r"^[a-f0-9]{64}$")


# Stripe URLs grant access to the document. Only expose one on explicit request.
_DOCUMENTS = {
    "hosted_invoice": re.compile(
        r"https://invoice\.stripe\.com/i/acct_[a-zA-Z0-9]+/test_[a-zA-Z0-9_=-]+"
        r"(?:\?[a-zA-Z0-9_=&%-]+)?"
    ),
    "invoice": re.compile(
        r"https://(?:pay\.stripe\.com/invoice|invoice\.stripe\.com/i)/"
        r"[a-zA-Z0-9_-]+/[a-zA-Z0-9_=-]+/pdf(?:\?[a-zA-Z0-9_=&%-]+)?"
    ),
    "receipt": re.compile(
        r"https://pay\.stripe\.com/receipts/(?:payment/)?[a-zA-Z0-9_=-]+(?:\?[a-zA-Z0-9_=&%-]+)?"
    ),
}


def _check(valid):
    if not valid:
        raise HTTPException(502, "Could not verify this billing account. Contact support.")


@contextmanager
def _provider():
    """Lazy so a local operator or training worker needs no billing dependencies."""
    try:
        import stripe

        with Path(os.environ["FARADAY_STRIPE_TEST_KEY_FILE"]).open("rb") as f:
            key = f.read(512).strip().decode("ascii")
        config = os.environ["FARADAY_STRIPE_PORTAL_CONFIG"]
        if not re.fullmatch(r"[sr]k_test_[a-zA-Z0-9]{16,256}", key) or not re.fullmatch(
            r"bpc_[a-zA-Z0-9]{1,120}", config
        ):
            raise ValueError
    except (KeyError, OSError, ImportError, ValueError):
        raise HTTPException(503, "Ask the operator to check the test billing setup.") from None
    try:
        client = stripe.StripeClient(
            key, max_network_retries=0, http_client=stripe.RequestsClient(timeout=5)
        )
        yield client.v1, config
    except (stripe.StripeError, KeyError, TypeError, ValueError, AttributeError):
        # Never surface processor errors, links, payment details or credentials.
        raise HTTPException(502, "Billing is temporarily unavailable. Try again.") from None


def _account(directory, space, *, enroll=False):
    with directory.store.connection() as db:
        if enroll:
            # Commit before contacting Stripe. Two admins (or a retry after a lost
            # response) must submit identical parameters with the same key.
            db.execute(
                "INSERT INTO billing_accounts(space, realm, reference, started) "
                "VALUES(?,?,?,?) ON CONFLICT DO NOTHING",
                (space, directory.realm, uuid4().hex, int(time.time())),
            )
        account = db.execute("SELECT * FROM billing_accounts WHERE space=?", (space,)).fetchone()
    if account:
        _check(account["realm"] == directory.realm)
    return account


def _verify(customer, account):
    _check(
        customer["livemode"] is False
        and customer["metadata"]["faraday_reference"] == account["reference"]
        and re.fullmatch(r"cus_[a-zA-Z0-9]{1,120}", customer["id"])
        and account["customer"] in (None, customer["id"])
    )
    return customer["id"]


def _enroll(client, directory, space):
    account = _account(directory, space, enroll=True)
    ref = account["reference"]
    if account["customer"]:
        customer = client.customers.retrieve(account["customer"])
    elif 0 <= time.time() - account["started"] < 23 * 3600:
        customer = client.customers.create(
            {"metadata": {"faraday_reference": ref}}, {"idempotency_key": ref}
        )
    else:
        # Stripe can prune idempotency keys after a day. Recover a single matching
        # record or require manual reconciliation. Never repeat an expired create.
        found = client.customers.search(
            {"query": f"metadata['faraday_reference']:'{ref}'", "limit": 2}
        )
        _check(not found.has_more and len(found.data) == 1)
        customer = found.data[0]
    customer_id = _verify(customer, account)
    if not account["customer"]:
        with directory.store.connection() as db:
            db.execute(
                # A customer already linked to another account keeps that link.
                "UPDATE billing_accounts SET customer=? WHERE reference=? AND customer IS NULL "
                "AND NOT EXISTS (SELECT 1 FROM billing_accounts WHERE customer=?)",
                (customer_id, ref, customer_id),
            )
        _check(_account(directory, space)["customer"] == customer_id)
    return customer_id


def _check_configuration(client, configuration):
    config = client.billing_portal.configurations.retrieve(configuration)
    features = config.features
    _check(
        config.id == configuration
        and config.active
        and config.livemode is False
        and not config.login_page.enabled
        and features.customer_update.enabled
        and "email" in features.customer_update.allowed_updates
        and features.invoice_history.enabled
        and features.payment_method_update.enabled
        and not features.subscription_update.enabled
        and not features.subscription_cancel.enabled
        and not features.to_dict().get("subscription_pause", {}).get("enabled")
    )


def _portal(client, configuration, customer, action, return_url):
    params = {
        "customer": customer,
        "configuration": configuration,
        "return_url": return_url,
    }
    if action == "payment_method":
        # Completion and early exit both return to a fresh, authorized read.
        # No outcome or customer identifier is accepted from the browser.
        params["flow_data"] = {
            "type": "payment_method_update",
            "after_completion": {"type": "redirect", "redirect": {"return_url": return_url}},
        }
    session = client.billing_portal.sessions.create(params)
    _check(
        session.livemode is False
        and session.customer == customer
        and session.configuration == configuration
        and session.return_url == params["return_url"]
        and re.fullmatch(r"https://billing\.stripe\.com/p/session[/?][!-~]+", session.url)
    )
    return {"url": session.url}


def _attach_document(row, documents, customer, source, kind, link):
    if not isinstance(link, str) or not _DOCUMENTS[kind].fullmatch(link):
        return
    _check(source.id and source.object == ("charge" if kind == "receipt" else "invoice"))
    # Bind to an exact invoice or charge, never a position or an expiring URL.
    # Changes to the balance or payment schedule invalidate the review selection.
    identity = f"{kind}:{customer}:{source.id}"
    if kind == "hosted_invoice":
        identity += f":{source.currency}:{source.total}:{source.amount_remaining}"
        identity += f":{row.get('due_date')}:{row.get('next_payment_attempt')}"
    reference = hashlib.sha256(identity.encode()).hexdigest()
    _check((kind, reference) not in documents)
    row["review" if kind == "hosted_invoice" else "document"] = reference
    documents[kind, reference] = link


def _activity(client, customer, kind, invoice_status=None):
    # Restrict every read to the linked customer. Never look up a Stripe object
    # using an identifier supplied by the browser.
    if kind == "invoice":
        params = {"customer": customer, "limit": 10}
        if invoice_status:
            params["status"] = invoice_status
        page = client.invoices.list(params)
        fields = ("number", "created", "status", "currency", "total", "amount_remaining")
    else:
        page = client.payment_intents.list(
            {"customer": customer, "limit": 10, "expand": ["data.latest_charge"]}
        )
        fields = ("created", "status", "currency", "amount_received", "amount_capturable")
    rows, documents = [], {}
    for obj in page.data:
        _check(obj.customer == customer and obj.livemode is False)
        row = {field: obj[field] for field in fields}
        link = None
        source = obj
        if kind == "invoice":
            _check(not invoice_status or obj.status == invoice_status)
            if obj.status in {"open", "paid", "void", "uncollectible"}:
                details = obj.to_dict()
                link = details.get("invoice_pdf")
                if obj.status == "open" and obj.amount_remaining > 0:
                    # Keep invoice timing separate from unrelated payment attempts.
                    for field in ("due_date", "next_payment_attempt"):
                        when = details.get(field)
                        if when is not None:
                            _check(type(when) is int and 0 < when <= 253402300799)
                            row[field] = when
                    _attach_document(
                        row,
                        documents,
                        customer,
                        obj,
                        "hosted_invoice",
                        details.get("hosted_invoice_url"),
                    )
        else:
            if obj.status == "requires_payment_method":
                error = obj.to_dict().get("last_payment_error") or {}
                if error.get("code") == "card_declined":
                    row["declined"] = True
            charge = obj.latest_charge
            if charge:
                _check(
                    charge.customer == customer
                    and charge.livemode is False
                    and charge.payment_intent == obj.id
                    and charge.currency == obj.currency
                )
                details = charge.to_dict()
                if obj.amount_received > 0 and details.get("status") == "succeeded":
                    link = details.get("receipt_url")
                    source = charge
            row["amount_refunded"] = charge.amount_refunded if charge else 0
        _attach_document(row, documents, customer, source, kind, link)
        rows.append(row)
    return rows, page.has_more, documents


def _summary(client, account, invoice_status):
    # Always read the provider's current state. No local payment ledger, webhook
    # replay or summing of invoices with payments for those same invoices.
    customer = client.customers.retrieve(
        account["customer"], {"expand": ["invoice_credit_balance"]}
    )
    cid = _verify(customer, account)
    invoices, more_invoices, _ = _activity(client, cid, "invoice", invoice_status)
    payments, more_payments, _ = _activity(client, cid, "receipt")
    balances = customer.to_dict()["invoice_credit_balance"]
    return {
        "state": "linked",
        "has_contact": bool(customer.email),
        "has_payment_method": bool(customer.invoice_settings.default_payment_method),
        "credits": {code: -value for code, value in balances.items() if value < 0},
        "invoices": invoices,
        **({"invoice_status": invoice_status} if invoice_status else {}),
        "payments": payments,
        "more_invoices": more_invoices,
        "more_payments": more_payments,
    }


def billing_router(directory: WorkspaceDirectory, space: str):
    router = APIRouter(prefix="/v1/billing", tags=["Billing"])

    def require_admin(request):
        person = request.state.principal["email"]
        if (
            not person
            or request.state.principal["expires_at"] <= time.time()
            or directory.role(space, person) != "admin"
        ):
            raise HTTPException(403, "Sign in as a workspace admin to manage billing.")

    def enabled(request):
        if not directory.settings.studio_origin:
            return False
        require_admin(request)
        return bool(os.environ.get("FARADAY_STRIPE_TEST_KEY_FILE"))

    def watching():
        return os.environ.get("FARADAY_STRIPE_TEST_EVENTS") == "1"

    @router.get("/revision")
    def current_revision(request: Request):
        if not enabled(request) or not watching():
            raise HTTPException(404, "Billing updates are disabled.")
        account = _account(directory, space)
        if not account or not account["customer"]:
            raise HTTPException(404, "No billing account is connected.")
        current = revision(directory.store, account["reference"])
        require_admin(request)
        return {"revision": current}

    @router.get("/contact")
    def contact(request: Request):
        return directory.billing_contact(space, request.state.principal["email"])

    @router.post("/contact")
    def update_contact(request: Request, body: ContactChange):
        return directory.billing_contact(space, request.state.principal["email"], body)

    @router.get("")
    def status(request: Request, invoice_status: Literal["open"] | None = None):
        if not enabled(request):
            return {"state": "disabled"}
        account = _account(directory, space)
        # Read before asking Stripe so deliveries during the read trigger
        # another refresh, even if the result was already stale on arrival.
        before = (
            revision(directory.store, account["reference"])
            if account and account["customer"] and watching()
            else None
        )
        with _provider() as (client, configuration):
            _check_configuration(client, configuration)
            summary = (
                _summary(client, account, invoice_status)
                if account and account["customer"]
                else {"state": "unlinked"}
            )
        require_admin(request)
        if before is not None:
            summary["event_revision"] = before
        return summary

    @router.post("/document")
    def open_document(request: Request, body: DocumentRequest):
        if not enabled(request):
            raise HTTPException(503, "Billing is not enabled for this installation.")
        account = _account(directory, space)
        if not account or not account["customer"]:
            raise HTTPException(404, "No billing account is connected.")
        with _provider() as (client, configuration):
            _check_configuration(client, configuration)
            cid = _verify(client.customers.retrieve(account["customer"]), account)
            category = "receipt" if body.kind == "receipt" else "invoice"
            _, _, documents = _activity(client, cid, category, body.invoice_status)
        require_admin(request)
        link = documents.get((body.kind, body.reference))
        if not link:
            raise HTTPException(409, "Refresh Billing to check the latest documents.")
        return {"url": link}

    @router.post("/portal")
    def portal(request: Request, body: PortalRequest):
        if not enabled(request):
            raise HTTPException(503, "Billing is not enabled for this installation.")
        with _provider() as (client, configuration):
            _check_configuration(client, configuration)
            require_admin(request)
            customer = _enroll(client, directory, space)
            require_admin(request)
            return_url = (
                directory.settings.studio_origin
                + "/studio/billing?"
                + urlencode({"workspace": space})
            )
            result = _portal(client, configuration, customer, body.action, return_url)
        require_admin(request)
        return result

    return router
