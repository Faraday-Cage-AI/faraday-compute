"""Read-only model-name discovery and current release checks in Home."""

from typing import Annotated
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .. import rollout_access
from ..inference_funding import MonthlyBlock, monthly_message
from ..learning_models import Contract, Name
from ..rollout_health import blockers
from ..rollouts import Criteria
from .operator import Problem


class ReleaseQuery(Contract):
    name: Name | None = None
    after: Name | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1)

    @model_validator(mode="after")
    def scope(self):
        if (self.name and self.after) or (self.expected_revision is not None and not self.name):
            raise ValueError("Use after for a list and expected_revision for a named release")
        return self


class _Projection(BaseModel):
    # Only declared properties may cross the tool boundary. In particular omit
    # approval actors, reasons, request IDs and endpoint/budget configuration.
    model_config = ConfigDict(strict=True, allow_inf_nan=False, extra="ignore")


class _Model(_Projection):
    endpoint: Name
    name: Name
    enabled: bool
    revision: int = Field(ge=1)


class _Target(_Projection):
    endpoint: str = Field(pattern=r"^managed-[0-9a-f]{32}$")


class _Stage(_Projection):
    percent: int
    candidate: _Target
    baseline: _Target
    policy: Criteria


Count = Annotated[int, Field(ge=0)]
Millis = Annotated[float, Field(ge=0)]


class _Lane(_Projection):
    total: int = Field(ge=1)
    pending: Count
    failures: Count
    reviewed: Count
    missing_reviews: Count
    correct: Count
    timed: Count
    p95_ms: Millis | None
    # Older operators measured only dispatch.
    service_timed: Count | None = None
    service_p50_ms: Millis | None = None
    service_p95_ms: Millis | None = None

    @model_validator(mode="after")
    def consistent(self):
        completed = self.total - self.pending - self.failures
        if (
            self.reviewed + self.missing_reviews > completed
            or self.correct > self.reviewed
            or self.timed > self.total - self.pending
            or bool(self.timed) != (self.p95_ms is not None)
            or (self.service_timed or 0) > self.timed
        ):
            raise ValueError("Inconsistent counters")
        if self.service_timed == self.total:
            if (
                self.service_p50_ms is None
                or self.service_p95_ms is None
                or self.service_p50_ms > self.service_p95_ms
                or self.service_p95_ms < self.p95_ms
            ):
                raise ValueError("Inconsistent latency")
        elif self.service_p50_ms is not None or self.service_p95_ms is not None:
            raise ValueError("Partial timing")
        return self


def _directory(reply, after):
    valid = TypeAdapter(Name)
    items = []
    names = set()
    for row in reply["items"]:
        model = _Model.model_validate(row)
        names.add(model.name)
        items.append(
            {
                **model.model_dump(exclude={"endpoint"}),
                "has_rollout": row.get("rollout") is not None,
            }
        )
    for row in reply["errors"]:
        names.add(valid.validate_python(row["name"]))
    cursor = reply["next_cursor"]
    if (
        len(names) > 200
        or len(names) != len(items) + len(reply["errors"])
        or any(n <= after for n in names)
        or (cursor is not None and (not names or cursor != max(names)))
    ):
        raise Problem("Model names changed. Read the list again.")
    return dict(items=items, unverified_count=len(reply["errors"]), next_cursor=cursor)


def _status(reply, args):
    current = _Model.model_validate(reply)
    if current.name != args.name or (
        args.expected_revision is not None and current.revision != args.expected_revision
    ):
        raise Problem("Model name or revision changed. Check the current release.")
    state = current.model_dump()
    health = reply["health"]
    if reply["observed"] is None:
        if health is not None:
            raise Problem("Unexpected release measurements.")
        return dict(**state, stage="no_rollout")
    stage = _Stage.model_validate(reply["observed"])
    target = stage.candidate if stage.percent == 100 else stage.baseline
    lane = "candidate" if stage.percent else "shadow"
    if (
        stage.percent not in (0, 10, 50, 100)
        or stage.candidate == stage.baseline
        or current.endpoint != target.endpoint
        or not isinstance(health, dict)
        or not isinstance(health["metrics"], dict)
        or not set(health["metrics"]).issubset({lane, "baseline"})
        or (stage.percent == 100 and "baseline" in health["metrics"])
    ):
        raise Problem("Unexpected release route. Check the current version in Studio.")
    metrics = {}
    for key, values in health["metrics"].items():
        if values["lane"] != key:
            raise Problem("Unexpected release measurements.")
        metrics[key] = _Lane.model_validate(values).model_dump()
    policy = stage.policy.model_dump(mode="json")
    reasons = blockers(policy, metrics.get(lane, {}))
    if reasons != health["blockers"]:
        raise Problem("Release checks changed. Refresh the release in Studio.")
    # The operator checks monthly balances separately from the observed scores.
    # Never forward arbitrary server text or disclose the underlying ledger.
    if (scope := reply.get("monthly_blocker")) is not None:
        reasons.append(monthly_message(TypeAdapter(MonthlyBlock).validate_python(scope)))
    if reply.get("application_access") is not None:
        access = rollout_access.Access.model_validate(reply["application_access"])
        summary = access.summary(100 if stage.percent >= 50 else 10)
        state["application_access"] = summary
        if summary["blocked"]:
            reasons.append(rollout_access.MESSAGE)
    return dict(
        **state,
        stage={0: "shadow", 100: "full"}.get(stage.percent, "canary"),
        candidate_percent=stage.percent,
        baseline=stage.baseline.endpoint,
        candidate=stage.candidate.endpoint,
        policy=policy,
        metrics=metrics,
        blockers=reasons,
    )


async def monitor_release(op, args):
    """Read staged releases in Home. Omit name to list model names and page with after.
    Pass name and optional expected_revision for the observed split, quality, errors,
    latency, review, known caller grants and monthly funding blockers. A paused name
    accepts no traffic. Check Studio for approvals. No model calls or routing changes.
    """
    if op.workspace != "home":
        raise Problem("Release monitoring is available only in the Home workspace.")
    if not args.name:
        query = "?" + urlencode({"after": args.after}) if args.after else ""
        return _directory(await op.request("inference/aliases" + query), args.after or "")
    return _status(await op.request(f"inference/aliases/{args.name}/rollout"), args)
