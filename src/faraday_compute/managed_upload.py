"""Operator recovery for a completed SageMaker upload that outlived the controller timer."""

import re
from decimal import Decimal

from .managed_models import ManagedRunCreate
from .managed_sagemaker import SageMakerBackend
from .store import Conflict


def _review(runs, db, identifier, revision, cap, count, request_cap):
    run = runs.journal.get(identifier, db)
    runs.profile_matches(run, db)
    request = ManagedRunCreate.model_validate(run["request"])
    result = run["result"]
    if (
        run["revision"] != revision
        or run["phase"] != "failed"
        or run["stop_requested"]
        or result.get("reason") != "Training deadline reached"
        or result.get("final_phase") != "failed"
        or result.get("cleanup_complete") is not True
        or result.get("provider_status") != "saving_weights"
        or "serving_from" in run
        or "learning_draft" in run
        or request.recipe.method != "sft"
        or request.source.kind != "datasets"
        or request.serving_requests != count
        or request.id.hex != identifier
        or run["source"].get("evidence_kind") != "synthetic"
        or run.get("gpu_rates") != runs.rates
        or run.get("serving_digest") != runs.serving_digest
        or set(result)
        - {
            "training_input",
            "training_deadline",
            "training_operations",
            "training_metrics",
            "provider_status",
            "cleanup_complete",
            "final_phase",
            "reason",
        }
    ):
        raise Conflict("Only an untouched, timed-out synthetic SFT upload can resume evaluation")
    runs.current_source(run, db)
    if _approved_model(runs, request) != run["model"]:
        raise Conflict("Training model changed")
    budget = runs.require_inference_budget(db)
    if count:
        # Compute remains held. Inference is reserved at dispatch, so recheck
        # the entire request allowance under the final transaction lock too.
        workflow = run["workflow"]
        if (
            workflow["serving_requests"] != count
            or Decimal(workflow["limits_usd"]["requests"]) != request_cap
            or Decimal(budget["config"]["reserve_per_request_usd"]) * count != request_cap
        ):
            raise Conflict("Confirm the original serving request allowance")
        for issue in runs.funding_blocks(db, Decimal(0), budget, count):
            raise issue
    runs.journal.check_capacity(db, runs.profile, Decimal(0))
    holds = {r["stage"]: r for r in run["compute"]}
    expected = runs._amounts(
        request.training_timeout_seconds, request.serving_seconds, instance=request.instance_type
    )
    if (
        cap != request.max_training_usd + request.max_serving_usd
        or set(holds) != {"training", "serving"}
        or any(
            row["revision"] != 0
            or row["recorded_charge_usd"] is not None
            or row["held_usd"] != row["reserved_usd"]
            or Decimal(row["held_usd"]) != getattr(request, f"max_{stage}_usd")
            or Decimal(row["held_usd"]) < expected[stage]
            for stage, row in holds.items()
        )
    ):
        raise Conflict("Recovery requires the exact original, unsettled compute holds")
    names = {
        r[0]
        for r in db.execute("SELECT name FROM managed_operations WHERE run_id=?", (identifier,))
    }
    if names != {"training/Schedule", "training/Inputs", "training/Job"}:
        raise Conflict("Unexpected operation or prior evaluation")
    for name in sorted(names):
        op = runs.journal.operation(db, identifier, name)
        if op["state"] != "observed" or not op["receipt"]:
            raise Conflict("Training operation has no confirmed receipt")
    return run, runs.journal.operation(db, identifier, "training/Job")


def _approved_model(runs, request):
    for model in runs.profile.models:
        if model.name == request.model and request.recipe.method in model.methods:
            return model.model_dump(mode="json")
    raise Conflict("Training model unavailable")


def recover_upload(
    runs,
    identifier,
    *,
    revision,
    cap,
    artifact_sha256,
    confirm_evaluation,
    confirm_serving_requests=0,
    confirm_request_hold_usd=Decimal(0),
):
    """Resume evaluation with optional, explicitly reconfirmed original serving limits."""
    count, request_cap = confirm_serving_requests, confirm_request_hold_usd
    if (
        type(count) is not int
        or count < 0
        or not isinstance(request_cap, Decimal)
        or not request_cap.is_finite()
        or request_cap < 0
        or bool(count) != bool(request_cap)
    ):
        raise Conflict("Confirm both the serving request count and its original USD allowance")
    backend = getattr(runs.controller, "backend", None)
    if (
        confirm_evaluation is not True
        or not isinstance(cap, Decimal)
        or not cap.is_finite()
        or not isinstance(artifact_sha256, str)
        or not re.fullmatch("[a-f0-9]{64}", artifact_sha256)
        or not runs.settings.apply_enabled
        or not isinstance(backend, SageMakerBackend)
        or not backend.aws.use_training_archive
        or runs.placement_blocked()
    ):
        raise Conflict("Confirm evaluation on the original managed SageMaker operator")
    with runs.store.connection() as db:
        db.execute("BEGIN")
        run, operation = _review(runs, db, identifier, revision, cap, count, request_cap)
    backend.preflight()
    receipt = operation["receipt"]
    job = backend.read(receipt)
    if not job or job["TrainingJobStatus"] != "Completed":
        raise Conflict("SageMaker has no completed training job")
    backend.owned(receipt, job, receipt["uid"])
    deadline = run["result"]["training_deadline"]
    if not job.get("EnableNetworkIsolation") or not any(
        phase["Status"] == "Uploading"
        and phase.get("StartTime")
        and phase.get("EndTime")
        and phase["StartTime"].timestamp() <= deadline <= phase["EndTime"].timestamp()
        for phase in job.get("SecondaryStatusTransitions", [])
    ):
        raise Conflict("The deadline did not occur during isolated output upload")

    # Use the normal archive reader, IAM checks and full binding verification. Do not
    # keep the database write lock over network I/O or hashing multi-GB model files.
    observation = backend.observe(identifier, "training", receipt)
    archive = observation.get("training_archive")
    usage = observation.get("training_usage")
    if (
        observation["phase"] != "succeeded"
        or not archive
        or archive.get("artifact_sha256") != artifact_sha256
        or not usage
        or usage["seconds"]
        > run["request"]["training_timeout_seconds"] + backend.aws.cleanup_seconds
    ):
        raise Conflict("Training output, fingerprint or metered usage is unverified")
    runs.files.artifact(run, artifact_sha256)
    runs.files.held_out(run)
    backend.storage.checked_output(
        run, identifier, archive["sha256"], archive["bytes"], archive["output_etag"]
    )
    with runs.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        latest, current = _review(runs, db, identifier, revision, cap, count, request_cap)
        if latest != run or operation != current:
            raise Conflict("Run changed during archive verification")
        return runs.journal._resume_verified_upload(
            db, latest, archive, usage, serving_requests=count, request_cap=request_cap
        )
