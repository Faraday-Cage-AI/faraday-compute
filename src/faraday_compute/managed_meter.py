"""Recheck a finished training receipt using the controller's read-only AWS calls."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import AwareDatetime, Field

from .managed_cancellation import canceled
from .managed_charge_review import _resource
from .managed_sagemaker import SageMakerBackend, final_training_usage
from .managed_sagemaker_contracts import check_run, resource_name
from .managed_sagemaker_models import SageMakerInstance
from .managed_store import TERMINAL
from .managed_wait import ProviderWait
from .models import StrictModel
from .store import Conflict


class MeterRequest(StrictModel):
    revision: int = Field(strict=True, ge=1)


class TrainingMeter(MeterRequest):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    instance: SageMakerInstance
    billable_seconds: int = Field(strict=True, gt=0)
    checked_at: AwareDatetime
    status: Literal["usage_verified"]


class PendingStop(MeterRequest):
    """Exact wait time only. A missing meter never means zero billable time."""

    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    pending_ms: int = Field(strict=True, ge=0, le=2**53 - 1)
    checked_at: AwareDatetime
    status: Literal["stopped_pending"]


def _pending_ms(job):
    resource = job.get("ResourceConfig", {})
    if (
        job.get("TrainingJobStatus") != "Stopped"
        or job.get("SecondaryStatus") != "Stopped"
        or job.get("EnableNetworkIsolation") is not True
        or job.get("EnableManagedSpotTraining") is not False
        or type(resource.get("InstanceCount")) is not int
        or resource["InstanceCount"] != 1
        or any(
            key in job
            for key in (
                "TrainingStartTime",
                "TrainingTimeInSeconds",
                "BillableTimeInSeconds",
                "WarmPoolStatus",
            )
        )
        or any(
            key in resource
            for key in (
                "SelectedInstanceType",
                "SelectedInstanceCount",
                "KeepAlivePeriodInSeconds",
                "TrainingPlanArn",
            )
        )
    ):
        return None
    # Only display the Pending interval from a complete, contiguous timeline.
    try:
        transitions = job["SecondaryStatusTransitions"]
        if [entry["Status"] for entry in transitions] != ["Starting", "Pending", "Stopped"]:
            return None
        at = job["CreationTime"]
        for entry in transitions:
            if not isinstance(at, datetime) or at.tzinfo is None or entry["StartTime"] != at:
                return None
            end = entry["EndTime"]
            if not isinstance(end, datetime) or end.tzinfo is None or end < at:
                return None
            at = end
        if at != job["TrainingEndTime"]:
            return None
        pending = transitions[1]
        return (pending["EndTime"] - pending["StartTime"]) // timedelta(milliseconds=1)
    except (KeyError, TypeError, ValueError):
        return None


def _snapshot(runs, identifier, revision):
    with runs.store.connection() as db:
        db.execute("BEGIN")
        run = runs.journal.get(identifier, db)
        runs.profile_matches(run, db)
        check_run(runs.controller.backend, run)
        hold = next((h for h in run["compute"] if h["stage"] == "training"), None)
        if (
            run["revision"] != revision
            or run["phase"] not in TERMINAL
            or run["result"].get("cleanup_complete") is not True
            or ("training_usage" not in run["result"] and not canceled(run))
            or not hold
            or hold["revision"] != 0
            or hold["recorded_charge_usd"] is not None
            or hold["held_usd"] != hold["reserved_usd"]
            or Decimal(hold["held_usd"]) <= 0
        ):
            raise Conflict("Refresh the run and check for a finished, held AWS training job")
        job = runs.journal.operation(db, identifier, "training/Job")
        if not job or job["state"] != "observed":
            raise Conflict("Missing AWS training receipt")
        aws = runs.profile.compute.aws
        _resource(aws, run, "training", job)
        # Only look up the exact resources that this run committed before dispatch.
        cleanup = []
        for role, kind in (
            ("training", "Schedule"),
            ("candidate", "Schedule"),
            ("candidate", "Job"),
            ("candidate", "EndpointConfig"),
            ("candidate", "Model"),
        ):
            operation = runs.journal.operation(db, identifier, f"{role}/{kind}")
            if not operation:
                if role == "training":
                    raise Conflict("Missing AWS training shutdown contract")
                continue
            contract = operation["contract"]
            key = {"Schedule": "Name", "Job": "EndpointName"}.get(kind, kind + "Name")
            name = resource_name(aws, identifier, role)
            if (
                contract["kind"] != kind
                or contract["role"] != role
                or contract["name"] != name
                or contract["request"][key] != name
            ):
                raise Conflict("AWS cleanup contract does not match this run")
            cleanup.append(contract)
        return run, job["receipt"], cleanup


def verify_training_meter(runs, identifier, revision):
    """No billing writes, artifact collection, provider mutations or user-supplied AWS names."""
    backend = getattr(runs.controller, "backend", None)
    if not isinstance(backend, SageMakerBackend) or backend.runs is not runs:
        raise Conflict("Requires the managed SageMaker controller")
    snapshot = _snapshot(runs, identifier, revision)
    run, receipt, cleanup = snapshot
    usage = run["result"].get("training_usage")
    # Do not wait for AWS under a journal lock. Check for settlement or recovery afterwards.
    try:
        backend.identity()
        job = backend.read(receipt)
        if not job:
            raise Conflict("AWS did not confirm the training job")
        backend.owned(receipt, job, receipt["uid"])
        observed = final_training_usage(job, backend.aws.instance_types)
        # Older canceled runs could lose the meter at shutdown. Look up the
        # observed job only, without changing the sealed run or its balance.
        pending = _pending_ms(job) if "training_usage" not in run["result"] else None
        if (observed is None and pending is None) or (
            "training_usage" in run["result"]
            and (
                observed.status != run["result"].get("training_meter_status", "Completed")
                or usage != {"instance": observed.instance, "seconds": observed.seconds}
            )
        ):
            raise Conflict("AWS usage does not match the finished on-demand training receipt")
        if any(backend.read(contract) is not None for contract in cleanup):
            raise Conflict("AWS still reports a resource for this run")
    except (BotoCoreError, ClientError, ProviderWait):
        raise Conflict("AWS could not confirm training usage and cleanup") from None
    if _snapshot(runs, identifier, revision) != snapshot:
        raise Conflict("The compute receipt changed during verification")
    if pending is not None:
        return PendingStop(
            run_id=identifier,
            revision=revision,
            pending_ms=pending,
            checked_at=datetime.now(UTC),
            status="stopped_pending",
        )
    return TrainingMeter(
        run_id=identifier,
        revision=revision,
        instance=observed.instance,
        billable_seconds=observed.seconds,
        checked_at=datetime.now(UTC),
        status="usage_verified",
    )
