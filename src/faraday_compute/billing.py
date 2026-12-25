"""Hosted test billing for company admins. Only Stripe can supply payment activity."""

import base64
import hashlib
import os
import re
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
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


After = Annotated[str, Field(min_length=1, max_length=512)]


class DocumentRequest(Contract):
    after: After | None = None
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
    except (stripe.StripeError, KeyError, TypeError, ValueError, AttributeError) as exc:
        if isinstance(exc, stripe.InvalidRequestError) and exc.param == "starting_after":
            raise _stale_page() from None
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


def _stale_page():
    return HTTPException(409, "This billing page changed or expired. Refresh Billing.")


class _HistoryPage:
    """An opaque position in a single account's filtered, newest-first list."""

    def __init__(self, directory, account, kind, after=None, status=None):
        self.kind = kind
        self.status = status
        self.after = after
        # Scope each cursor to the account, list and filter. Keep raw provider
        # IDs out of the browser and avoid storing page state on the server.
        info = f"faraday/billing/page/v1/{account['customer']}/{kind}/{status or 'all'}"
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=account["reference"].encode(),
            info=info.encode(),
        ).derive(directory.settings.token.encode())
        self.cipher = Fernet(base64.urlsafe_b64encode(key))
        self.params = {}
        if after:
            try:
                self.params["starting_after"] = self.cipher.decrypt(
                    after.encode(), ttl=3600
                ).decode("ascii")
            except (InvalidToken, ValueError):
                raise _stale_page() from None

    def next_after(self, page):
        if not page.data and self.after:
            raise _stale_page()
        if not page.has_more:
            return None
        _check(bool(page.data))
        last = page.data[-1]
        _check(
            last.object == ("invoice" if self.kind == "invoice" else "payment_intent")
            and re.fullmatch(r"[A-Za-z0-9_]{1,255}", last.id)
            and last.id != self.params.get("starting_after")
        )
        return self.cipher.encrypt(last.id.encode("ascii")).decode("ascii")


def _refund_summary(charge, received):
    # The aggregate on the charge doesn't tell us whether the bank is still
    # processing a refund. Use the statuses on this charge's expanded list.
    gross = charge["amount_refunded"]
    _check(type(gross) is int and gross >= 0)
    page = charge.get("refunds")
    unknown = {"amount_refunded": None}
    if page is None:
        return unknown if gross else {"amount_refunded": 0}
    _check(page["object"] == "list" and isinstance(page["data"], list))
    if page.get("has_more") is not False:
        return unknown
    totals = {}
    seen = set()
    for refund in page["data"]:
        _check(
            refund["object"] == "refund"
            and refund["id"]
            and refund["id"] not in seen
            and refund.get("livemode", False) is False
            and refund["charge"] == charge["id"]
            and refund["payment_intent"] == charge["payment_intent"]
            and refund.get("customer") in (None, charge["customer"])
            and refund["currency"] == charge["currency"]
            and type(refund["amount"]) is int
            and refund["amount"] > 0
        )
        seen.add(refund["id"])
        state = refund.get("status")
        if state not in {"succeeded", "pending", "requires_action", "failed", "canceled"}:
            return unknown
        totals[state] = totals.get(state, 0) + refund["amount"]
    settled = totals.pop("succeeded", 0)
    outstanding = totals.get("pending", 0) + totals.get("requires_action", 0)
    if not settled <= gross <= settled + outstanding <= received:
        return unknown
    return {"amount_refunded": settled, **({"refund_activity": totals} if totals else {})}


def _activity(client, customer, window):
    kind, invoice_status = window.kind, window.status
    # Restrict every read to the linked customer. Never look up a Stripe object
    # using an identifier supplied by the browser.
    if kind == "invoice":
        params = {"customer": customer, "limit": 10, **window.params}
        if invoice_status:
            params["status"] = invoice_status
        page = client.invoices.list(params)
        fields = ("number", "created", "status", "currency", "total", "amount_remaining")
    else:
        page = client.payment_intents.list(
            {
                "customer": customer,
                "limit": 10,
                "expand": ["data.latest_charge.refunds"],
                **window.params,
            }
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
                row.update(_refund_summary(details, obj.amount_received))
            else:
                row["amount_refunded"] = 0
        _attach_document(row, documents, customer, source, kind, link)
        rows.append(row)
    return rows, window.next_after(page), documents


def _summary(client, account, invoice_page, payment_page):
    # Always read the provider's current state. No local payment ledger, webhook
    # replay or summing of invoices with payments for those same invoices.
    customer = client.customers.retrieve(
        account["customer"], {"expand": ["invoice_credit_balance"]}
    )
    cid = _verify(customer, account)
    invoices, next_invoice_after, _ = _activity(client, cid, invoice_page)
    payments, next_payment_after, _ = _activity(client, cid, payment_page)
    # Stripe's per-currency invoice_credit_balance has the opposite sign
    # convention to Customer.balance. It applies to future invoices only.
    balances = customer.to_dict()["invoice_credit_balance"]
    _check(
        isinstance(balances, dict)
        and all(
            re.fullmatch(r"[a-z]{3}", code) and type(value) is int
            for code, value in balances.items()
        )
    )
    return {
        "state": "linked",
        "has_contact": bool(customer.email),
        "has_payment_method": bool(customer.invoice_settings.default_payment_method),
        "credits": {code: value for code, value in balances.items() if value > 0},
        "next_invoice_debits": {code: -value for code, value in balances.items() if value < 0},
        "invoices": invoices,
        **({"invoice_status": invoice_page.status} if invoice_page.status else {}),
        "payments": payments,
        "more_invoices": bool(next_invoice_after),
        "more_payments": bool(next_payment_after),
        **({"invoice_after": invoice_page.after} if invoice_page.after else {}),
        **({"payment_after": payment_page.after} if payment_page.after else {}),
        **({"next_invoice_after": next_invoice_after} if next_invoice_after else {}),
        **({"next_payment_after": next_payment_after} if next_payment_after else {}),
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
    def status(
        request: Request,
        invoice_status: Literal["open"] | None = None,
        invoice_after: After | None = None,
        payment_after: After | None = None,
    ):
        if not enabled(request):
            return {"state": "disabled"}
        account = _account(directory, space)
        pages = (
            (
                _HistoryPage(directory, account, "invoice", invoice_after, invoice_status),
                _HistoryPage(directory, account, "receipt", payment_after),
            )
            if account and account["customer"]
            else None
        )
        # Read before asking Stripe so deliveries during the read trigger
        # another refresh, even if the result was already stale on arrival.
        before = (
            revision(directory.store, account["reference"])
            if account and account["customer"] and watching()
            else None
        )
        with _provider() as (client, configuration):
            _check_configuration(client, configuration)
            summary = _summary(client, account, *pages) if pages else {"state": "unlinked"}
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
        category = "receipt" if body.kind == "receipt" else "invoice"
        window = _HistoryPage(directory, account, category, body.after, body.invoice_status)
        with _provider() as (client, configuration):
            _check_configuration(client, configuration)
            cid = _verify(client.customers.retrieve(account["customer"]), account)
            _, _, documents = _activity(client, cid, window)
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
