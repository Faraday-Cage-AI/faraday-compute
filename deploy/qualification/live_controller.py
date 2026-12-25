"""Trusted private controller. Never load this module or ownership credentials on a GPU."""

import time
from dataclasses import asdict

from faraday_compute import order_relay

from ..aws.cloud import ownership
from . import live_orders


def owns(assignment, grant, claim, *, margin):
    """Re-read the two regional ownership records. Expiry never releases a device."""
    if (
        not claim.includes(grant)
        or grant.capacity_type != "on_demand"
        or grant.expires_at <= time.time() + margin
        or assignment["scope"] != order_relay.digest(grant.scope.workspace)
        or assignment["sha"] != grant.scope.checkpoint_sha256
    ):
        return False
    for key in (ownership.rental_key(grant), ownership.device_key(grant)):
        lock = claim.registry.read(key)
        if not lock or not (
            lock.get("claim") == {"S": claim.token}
            and lock.get("binding") == {"S": ownership.digest(asdict(grant))}
            and lock.get("state") == {"S": "active"}
            and lock.get("expires") == {"N": str(grant.expires_at)}
        ):
            return False
    return grant.expires_at > time.time() + margin


def forward(query, *, assignment, grant, claim, send):
    """Forward current validated facts to the bound worker, never example indices."""
    binding = order_relay.digest(assignment)
    prompts = live_orders.checked(query, binding)
    identifier, inputs = query["id"], order_relay.digest(prompts)
    if not owns(assignment, grant, claim, margin=18):
        raise ownership.OwnershipError("No active order device lease")
    reply = send(query)
    if not owns(assignment, grant, claim, margin=0):
        raise ownership.OwnershipError("Order device lease changed")
    order_relay.completions(reply, binding, identifier, inputs, len(prompts))
    return reply
