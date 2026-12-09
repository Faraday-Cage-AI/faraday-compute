"""Explicit connection preflight. No queue, capture, model call or permission grant."""

from .portable_runtime import content_digest
from .telemetry import DeliveryError, HTTPTraceTransport
from .trace_access_models import TraceAccessStatus
from .trace_models import TracePolicy

MESSAGES = {
    "ready": "Connection and capture policy checked. The application has capacity now.",
    "invalid_configuration": (
        "Check the policy file, operator origin and credential environment variables."
    ),
    "redirected": (
        "The origin redirected the check. Verify approved machine access; no redirect was followed."
    ),
    "not_authorized": (
        "Access was not accepted. Check the application credential, its expiry/revocation "
        "and any service-access credentials."
    ),
    "not_supported": (
        "The connection-check route was not found. Check the origin and upgrade the operator."
    ),
    "temporarily_unavailable": (
        "The operator or access gateway is temporarily unavailable. Try the check again later."
    ),
    "invalid_response": (
        "The origin did not return a valid Faraday access receipt. "
        "Check the origin and operator version."
    ),
    "network_error": (
        "Could not complete the connection. Check DNS, TLS, the approved network route "
        "and operator health."
    ),
    "policy_mismatch": (
        "The local policy does not match this credential. "
        "Download its approved capture policy from Studio."
    ),
    "exhausted": (
        "This credential has no captures remaining. Ask the operator to review or replace it."
    ),
    "rate_limited": (
        "The credential's current minute allowance is full. "
        "Wait for the reported retry time, then check again."
    ),
}


def result(code, access=None):
    value = {"ready": code == "ready", "code": code, "message": MESSAGES[code]}
    if access is not None:
        value["access"] = access.model_dump(mode="json")
    return value


def check_trace_connection(
    base_url,
    capture,
    *,
    token_env="FARADAY_TRACE_TOKEN",
    timeout_seconds=2,
    access_client_id_env=None,
    access_client_secret_env=None,
):
    """Check from the service host. A receipt neither reserves capacity nor proves delivery."""
    try:
        policy = TracePolicy.model_validate(capture)
        expected = content_digest(policy.model_dump(mode="json"))
        transport = HTTPTraceTransport(
            base_url, token_env, timeout_seconds, access_client_id_env, access_client_secret_env
        )
    except (ValueError, TypeError, AttributeError):
        return result("invalid_configuration")
    try:
        body = transport.access_status()
    except DeliveryError as exc:
        if exc.status is None:
            return result("network_error")
        if 300 <= exc.status <= 399:
            return result("redirected")
        if exc.status in {401, 403}:
            return result("not_authorized")
        if exc.status == 404:
            return result("not_supported")
        if exc.status == 429 or 500 <= exc.status <= 599:
            return result("temporarily_unavailable")
        return result("invalid_response")
    try:
        access = TraceAccessStatus.model_validate_json(body)
    except ValueError:
        return result("invalid_response")
    if access.policy_sha256 != expected:
        return result("policy_mismatch", access)
    if not access.records_remaining:
        return result("exhausted", access)
    if not access.minute_remaining:
        return result("rate_limited", access)
    return result("ready", access)
