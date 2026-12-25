"""Private order protocol shared by Studio and its leased GPU controller."""

import hashlib
import json
import math
import re
import uuid


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def manifest(tenant, checkpoint, config):
    if not re.fullmatch("ws-[0-9a-f]{16}", tenant) or not all(
        re.fullmatch("[0-9a-f]{64}", value) for value in (checkpoint, config)
    ):
        raise ValueError("Invalid worker assignment")
    return dict(scope=digest(tenant), sha=checkpoint, config=config)


def classify(prompts, *, assignment, owns, send):
    """Called on the trusted controller. Recheck the device lease after the reply."""
    binding = digest(assignment)
    request = dict(id=uuid.uuid4().hex, binding=binding, orders=list(prompts))
    if not 1 <= len(prompts) <= 8 or not owns(assignment):
        raise ValueError("Missing private GPU lease")
    inputs = digest(request["orders"])
    identifier = request["id"]
    output = send(request)
    if not owns(assignment) or digest(assignment) != binding:
        raise ValueError("GPU lease changed")
    return completions(output, binding, identifier, inputs, len(prompts))


def completions(output, binding, identifier, inputs, size):
    """One private worker batch to individual non-streaming chat completions."""
    if (
        not isinstance(output, dict)
        or output.get("id") != identifier
        or output.get("inputs") != inputs
        or output.get("binding") != binding
        or type(output.get("answers")) is not list
        or type(output.get("tokens")) is not list
        or len(output["answers"]) != size
        or len(output["tokens"]) != size
        or not all(label in ("ship", "hold") for label in output["answers"])
        or not all(type(n) is int and 0 < n <= 4096 for n in output["tokens"])
        or type(output.get("ms")) not in (int, float)
        or not 0 < output["ms"] <= 30000
        or not math.isfinite(output["ms"])
    ):
        raise ValueError("Mismatched or invalid private worker reply")
    return [
        dict(
            choices=[dict(message=dict(role="assistant", content=label), finish_reason="stop")],
            usage=dict(prompt_tokens=n, completion_tokens=1),
        )
        for label, n in zip(output["answers"], output["tokens"], strict=True)
    ]
