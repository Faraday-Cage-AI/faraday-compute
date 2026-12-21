"""Choose one lane for a request and bind it to the same version at admission."""

import hashlib
from uuid import UUID

from .inference_models import InferenceError
from .store import Conflict


def select_lane(rollout, request_id, shadow=False):
    if shadow:
        if rollout["percent"] != 0:
            raise Conflict("Shadow replay is available only during the shadow stage")
        return "shadow"
    # Canonical UUIDs keep queue retries and admission in the same lane.
    bucket = (
        int.from_bytes(
            hashlib.sha256(UUID(rollout["id"]).bytes + UUID(request_id).bytes).digest()[:8], "big"
        )
        % 100
    )
    return "candidate" if bucket < rollout["percent"] else "baseline"


def select_endpoint(alias, request_id, *, shadow=False):
    rollout = alias.get("rollout") if alias else None
    if not rollout:
        if shadow:
            raise Conflict("Start a reviewed shadow stage first")
        return alias["endpoint"] if alias else None
    if request_id is None:
        # An alias preview has no request ID. Never manufacture a candidate request.
        return alias["endpoint"]
    lane = select_lane(rollout, request_id, shadow)
    return rollout["baseline" if lane == "baseline" else "candidate"]["endpoint"]


def observation(alias, request_id, endpoint, profile, *, shadow=False):
    rollout = alias.get("rollout")
    if not rollout:
        return {}
    if select_endpoint(alias, request_id, shadow=shadow) != endpoint.name:
        raise InferenceError(409, "The reviewed destination changed. Refresh the model name.")
    lane = select_lane(rollout, request_id, shadow)
    approved = rollout["baseline" if lane == "baseline" else "candidate"]
    budget = profile["budget"]
    if (
        profile["digest"] != approved["endpoint_digest"]
        or not budget
        or budget["digest"] != approved["budget_digest"]
        or budget["config"]["project"] != alias["project"]
        or endpoint.trace
        or endpoint.tool_calling != "disabled"
    ):
        raise InferenceError(
            409, "The selected endpoint or its budget changed. Review the release."
        )
    return {"rollout_stage": rollout["stage_id"], "rollout_lane": lane}
