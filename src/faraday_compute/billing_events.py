"""Optional loopback receiver for signed Stripe test events.

Events tell an admin's open Billing page to re-read Stripe. No amount or
accounting status from a delivery is ever written to the workspace.
"""

import hashlib
import os
import re
import time
from pathlib import Path

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool

from .db import CONTROL, DatabaseError
from .store import Store
from .workspaces import workspace_realm

MAX_BYTES = 512 * 1024
TOLERANCE = 300
KINDS = {
    "customer.updated",
    "invoice.created",
    "invoice.updated",
    "invoice.finalized",
    "invoice.voided",
    "invoice.paid",
    "invoice.payment_failed",
    "invoice.marked_uncollectible",
    "payment_intent.succeeded",
    "payment_intent.payment_failed",
    "payment_intent.amount_capturable_updated",
    "payment_intent.canceled",
    "payment_intent.processing",
    "charge.refunded",
    "refund.created",
    "refund.updated",
    "refund.failed",
    "setup_intent.succeeded",
}


def revision(store, reference):
    with store.connection() as db:
        return db.execute(
            "SELECT COUNT(*) FROM billing_event_receipts WHERE reference=?", (reference,)
        ).fetchone()[0]


def _target(stripe, raw, signature, secret):
    # Stripe checks the signed timestamp for age. Reject ambiguous headers and
    # future clock skew too, without comparing the event creation timestamp.
    timestamps = [part[2:] for part in signature.split(",") if part.startswith("t=")]
    if len(timestamps) != 1 or abs(int(timestamps[0]) - time.time()) > TOLERANCE:
        raise ValueError
    event = stripe.Webhook.construct_event(raw, signature, secret, tolerance=TOLERANCE).to_dict()
    if (
        event["object"] != "event"
        or event["livemode"] is not False
        or "account" in event
        or event.get("context")
        or not re.fullmatch(r"evt_[a-zA-Z0-9]{1,200}", event["id"])
    ):
        raise ValueError
    kind = event["type"]
    if kind not in KINDS:
        return None
    obj = event["data"]["object"]
    if obj["object"] != kind.split(".", 1)[0]:
        raise ValueError
    if obj["object"] == "refund":
        # Refund snapshots can omit livemode and customer. The signed event
        # above must be in test mode. Never guess the workspace from a charge.
        if obj.get("livemode", False) is not False:
            raise ValueError
        customer = obj.get("customer")
    else:
        if obj["livemode"] is not False:
            raise ValueError
        customer = obj["id"] if kind == "customer.updated" else obj["customer"]
    if customer is None:
        return None
    if not re.fullmatch(r"cus_[a-zA-Z0-9]{1,120}", customer):
        raise ValueError
    return customer, hashlib.sha256(event["id"].encode()).hexdigest()


def _record(store, realm, customer, digest):
    # Resolve the customer and deduplicate in a single write. Unknown
    # customers receive the same response. Never create a billing account.
    with store.connection(timeout=2) as db:
        db.execute(
            """INSERT INTO billing_event_receipts(event_digest,reference)
               SELECT ?,reference FROM billing_accounts
               WHERE customer=? AND realm=?
               ON CONFLICT(event_digest) DO NOTHING""",
            (digest, customer, realm),
        )


def receiver(settings):
    """Start separately from Studio. This listener has no operator or payment routes."""
    if not (settings.studio_origin and settings.access_team and settings.access_audience):
        raise ValueError("Use the same company sign-in settings as Studio.")
    try:
        import stripe

        path = Path(os.environ["FARADAY_STRIPE_TEST_WEBHOOK_SECRET_FILE"])
        with path.open("rb") as stream:
            secret = stream.read(512).strip().decode("ascii")
        if not re.fullmatch(r"whsec_[a-zA-Z0-9]{16,256}", secret):
            raise ValueError
    except (ImportError, OSError, ValueError, KeyError):
        raise ValueError(
            "Install the billing extra and configure the test signing secret."
        ) from None

    realm = workspace_realm(settings)
    try:
        # Do not initialize a workspace or change memberships in a helper process.
        store = Store(settings, schema=CONTROL)
        with store.connection() as db:
            db.execute("SELECT 1 FROM billing_event_receipts LIMIT 1")
    except (DatabaseError, RuntimeError):
        raise ValueError("Start Studio first and use its database.") from None

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)

    @app.post("/stripe")
    async def accept(request: Request):
        signature = request.headers.getlist("stripe-signature")
        if len(signature) != 1 or len(signature[0]) > 4096:
            return Response(status_code=400)
        body = bytearray()
        async for block in request.stream():
            if len(body) + len(block) > MAX_BYTES:
                return Response(status_code=413)
            body.extend(block)
        try:
            target = _target(stripe, bytes(body), signature[0], secret)
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            RecursionError,
            stripe.StripeError,
        ):
            return Response(status_code=400)
        if target is not None:
            try:
                await run_in_threadpool(_record, store, realm, *target)
            except DatabaseError:
                # Allow the provider to retry a busy or unavailable database.
                return Response(status_code=503)
        return Response(status_code=204)

    return app
