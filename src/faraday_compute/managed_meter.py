"""Recheck a finished training receipt using the controller's read-only AWS calls."""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal

from botocore.exceptions import BotoCoreError, ClientError
from pydantic import AwareDatetime, Field

from .managed_charge_review import _resource
from .managed_sagemaker import SageMakerBackend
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
            or not run["result"].get("training_usage")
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
    usage = run["result"]["training_usage"]
    # Do not wait for AWS under a journal lock. Check for settlement or recovery afterwards.
    try:
        backend.identity()
        job = backend.read(receipt)
        if not job:
            raise Conflict("AWS did not confirm the training job")
        backend.owned(receipt, job, receipt["uid"])
        resource = job.get("ResourceConfig", {})
        instance = resource.get("SelectedInstanceType")
        seconds = job.get("BillableTimeInSeconds")
        if (
            job.get("TrainingJobStatus") != "Completed"
            or job.get("SecondaryStatus") != "Completed"
            or job.get("EnableNetworkIsolation") is not True
            or job.get("EnableManagedSpotTraining")
            or job.get("WarmPoolStatus")
            or resource.get("KeepAlivePeriodInSeconds")
            or resource.get("TrainingPlanArn")
            or resource.get("SelectedInstanceCount") != 1
            or resource.get("InstanceCount") != 1
            or instance not in backend.aws.instance_types
            or type(seconds) is not int
            or seconds < 1
            or usage != {"instance": instance, "seconds": seconds}
        ):
            raise Conflict("AWS usage does not match the completed on-demand training receipt")
        if any(backend.read(contract) is not None for contract in cleanup):
            raise Conflict("AWS still reports a resource for this run")
    except (BotoCoreError, ClientError, ProviderWait):
        raise Conflict("AWS could not confirm training usage and cleanup") from None
    if _snapshot(runs, identifier, revision) != snapshot:
        raise Conflict("The compute receipt changed during verification")
    return TrainingMeter(
        run_id=identifier,
        revision=revision,
        instance=instance,
        billable_seconds=seconds,
        checked_at=datetime.now(UTC),
        status="usage_verified",
    )
