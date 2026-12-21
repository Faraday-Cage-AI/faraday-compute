"""Bind the managed checkpoint, evaluation, source and live deployment to one review."""

from .inference_models import InferenceEndpoint
from .portable_runtime import content_digest
from .release_gates import comparison_gate, require_customer_evidence
from .store import Conflict


def binding(record):
    return {k: record[k] for k in ("endpoint", "endpoint_digest", "budget_digest")}


def evidence(runs, db, target, project):
    profile = runs.inference.aliases._target(
        db, {**target, "project": project}, require_available=True
    )
    config = InferenceEndpoint.model_validate(profile["config"])
    name = config.name
    managed = db.execute(
        "SELECT run_id FROM managed_endpoints WHERE endpoint=?", (name,)
    ).fetchone()
    if (
        not managed
        or name != "managed-" + managed["run_id"]
        or not config.aws
        or config.aws.service != "sagemaker"
        or not config.aws.deployment
        or not config.aws.deployment.deployment_sha256
        or config.trace
        or config.tool_calling != "disabled"
    ):
        raise Conflict("Choose a managed SageMaker endpoint without tools or content recording")
    run = runs.journal.get(managed["run_id"], db)
    result = run["result"]
    artifact = result.get("artifact", {})
    review = result.get("evaluation", {})
    source = run["source"]
    if run.get("serving_from", {}).get("checkpoint_share"):
        raise Conflict("A project share cannot authorize a production release")
    require_customer_evidence(
        source["evidence_kind"],
        review.get("gate_passed") is True,
        message="A release requires approved customer evidence for both models",
    )
    operation = runs.journal.operation(db, run["id"], "evaluation")
    if (
        not operation
        or not review.get("dataset_sha256")
        or operation["receipt"] != review
        or operation["contract"]
        != {
            "dataset_sha256": review["dataset_sha256"],
            "artifact_sha256": artifact.get("sha256"),
            **run["request"]["evaluation"],
        }
        or not review.get("total")
        or review.get("errors", 0) != 0
        or result.get("endpoint", {}).get("model") != name
        or artifact.get("kind") != "causal-lm"
        or not artifact.get("sha256")
        or artifact.get("model_sha256") != config.model_revision
        or result.get("deployment_sha256") != config.aws.deployment.deployment_sha256
        or not runs.profile
        or config.data_policy_ref != runs.profile.approval_ref
    ):
        raise Conflict("Evaluation, policy or deployment no longer matches the managed endpoint")
    # inference_guard has checked current permissions and lease. Re-read the
    # actual split at each approval so changed files cannot reuse an old score.
    _, digest = runs.files.held_out(run)
    if digest != review["dataset_sha256"]:
        raise Conflict("The held-out data changed. Evaluate again.")
    return dict(
        **binding(target),
        run_id=run["id"],
        artifact_sha256=artifact["sha256"],
        weights_sha256=config.model_revision,
        source_sha256=content_digest(source),
        dataset_sha256=digest,
        benchmark_sha256=operation["digest"],
        policy_sha256=content_digest([source["policies"], config.data_policy_ref]),
        deployment_sha256=result["deployment_sha256"],
        metric=review["metric"],
        score=review["score"],
        total=review["total"],
        gate_passed=True,
        lease_expires_at=result["lease_expires_at"],
        max_input_chars=config.limits.max_input_chars,
        max_output_tokens=config.limits.max_output_tokens,
        reserve_usd=profile["budget"]["config"]["reserve_per_request_usd"],
    ), config


def pair(runs, db, current, candidate, policy):
    baseline, live = evidence(runs, db, current, current["project"])
    challenger, new = evidence(runs, db, candidate, current["project"])
    if baseline["endpoint"] == challenger["endpoint"]:
        raise Conflict("Choose a different candidate")
    if (
        baseline["policy_sha256"] != challenger["policy_sha256"]
        or baseline["source_sha256"] != challenger["source_sha256"]
    ):
        raise Conflict("Both endpoints must use the same approved data and policy")
    # Alias previews have no request ID. Keep the same per-request hold and
    # request limits across lanes so the preview remains valid for either one.
    if any(
        baseline[key] != challenger[key]
        for key in ("max_input_chars", "max_output_tokens", "reserve_usd")
    ):
        raise Conflict("Choose endpoints with matching context limits and per-request holds")
    if comparison_gate(challenger, baseline) or challenger["score"] < policy["min_score"]:
        raise Conflict("The candidate must pass the release minimum and match the baseline")
    return baseline, challenger, [live, new]


def verify(deployments):
    from .aws_inference import AwsConnection, AwsFailure

    for config in deployments:
        try:
            connection = AwsConnection(config)
            connection.identity()
            actual = connection.model_access()
            if (
                actual.get("status") != "available"
                or actual.get("network_isolation") is not True
                or actual.get("deployment_sha256") != config.aws.deployment.deployment_sha256
            ):
                raise Conflict("The live deployment differs from the approved release")
        except (AwsFailure, OSError, ValueError) as exc:
            raise Conflict("Could not verify the reviewed SageMaker deployment") from exc
