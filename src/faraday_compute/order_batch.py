"""One authenticated loopback call for a group already admitted by Studio."""

import json
import urllib.request
from uuid import uuid4

from .order_import import parse_import
from .order_session import LOCAL_KEY, read_key
from .portability import HTTPCompleter
from .portable_runtime import content_digest


def batch_client(tenant, settings):
    endpoint = settings.targets[0]
    if endpoint.api_key_env != LOCAL_KEY:
        raise ValueError("Expected an order session")
    key = read_key(tenant, endpoint)
    if key is None:
        return None
    return HTTPCompleter(settings, request_key=key)


def evaluate(client, endpoint, payloads):
    if endpoint.api_key_env != LOCAL_KEY or not 2 <= len(payloads) <= 8:
        raise ValueError("Expected one private order batch")
    orders = []
    for payload in payloads:
        messages = payload["messages"]
        if len(messages) != 1 or messages[0]["role"] != "user":
            raise ValueError("Invalid order conversation")
        order = parse_import(messages[0]["content"])
        if order is None:
            raise ValueError("Invalid order after admission")
        orders.append(order.inventory_facts())
    batch = dict(id=uuid4().hex, model=endpoint.name, orders=orders)
    request = urllib.request.Request(
        endpoint.base_url + "/order-batch",
        data=json.dumps(batch).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + client.keys[endpoint.name],
        },
    )
    with client.opener.open(request, timeout=endpoint.limits.timeout_seconds) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError("Oversized private batch")
    result = json.loads(raw)
    if (
        not isinstance(result, dict)
        or result.get("binding") != content_digest(batch)
        or not isinstance(result.get("items"), list)
        or len(result["items"]) != len(orders)
    ):
        raise ValueError("Mismatched private batch")
    return result["items"]
