"""IAM Invoke only. The API sends a run ID and approval, never credentials or rows."""

import os

import botocore.session
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    CredentialRetrievalError,
    NoCredentialsError,
    PartialCredentialsError,
    ProfileNotFound,
    SSOError,
    TokenRetrievalError,
)

from ..connectors import strict_json
from ..source_data import encode, sha
from ..store import Conflict
from .contracts import AWSRoute, Request, Run, RunStatus
from .inputs import profile_digest, profiles
from .search import gained
from .worker import fail, write


class AWSAccessRequired(Conflict):
    def __init__(self):
        super().__init__("Restore AWS access on the operator host and check this job again.")


def _last_known(run):
    # This response is never written to progress.json. The next read checks AWS again.
    return RunStatus(**run.model_dump(), status_issue="aws_access_required")


def invoke(route, plan, action):
    event = {"action": action, "run_id": plan.run_id}
    if action == "start":
        event["approved_hold_cents"] = plan.aws.hold_cents
    try:
        session = botocore.session.Session(profile=os.getenv("FARADAY_IMPROVEMENT_AWS_PROFILE"))
        client = session.create_client(
            "lambda",
            region_name=plan.aws.region,
            config=Config(
                connect_timeout=4,
                read_timeout=35,
                retries={"total_max_attempts": 1},
                ignore_configured_endpoint_urls=True,
            ),
        )
        response = client.invoke(FunctionName=route.function_arn, Payload=encode(event))
        if (
            response.get("FunctionError")
            or response.get("StatusCode") != 200
            or response.get("ExecutedVersion") != "1"
        ):
            raise ValueError
        with response["Payload"] as stream:
            reply = strict_json(stream.read(131073).decode())
        if (
            not isinstance(reply, dict)
            or reply.get("run_id") != plan.run_id
            or reply.get("job") != plan.aws.model_dump(mode="json")
        ):
            raise ValueError
        return reply
    except (
        SSOError,
        TokenRetrievalError,
        NoCredentialsError,
        PartialCredentialsError,
        ProfileNotFound,
        CredentialRetrievalError,
    ):
        raise AWSAccessRequired() from None
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {
            "ExpiredToken",
            "ExpiredTokenException",
            "InvalidClientTokenId",
            "UnrecognizedClientException",
            "AccessDenied",
            "AccessDeniedException",
        }:
            raise AWSAccessRequired() from None
    except (ValueError, KeyError, OSError, RecursionError, BotoCoreError):
        pass
    raise Conflict("Could not verify the private AWS dispatcher. Check AWS access.")


def preview(inputs):
    reply = invoke(inputs.profile.aws, inputs.plan, "preview")
    if reply.get("state") != "ready":
        raise Conflict("This AWS job is unavailable. Check the dispatcher.")


def bind(directory, inputs):
    route = inputs.profile.aws.model_dump(mode="json")
    (directory / "route.json").write_bytes(encode(route))
    return sha(encode([inputs.profile.tenant, inputs.plan.run_id, route]))


def route_for(directory, plan, tenant):
    path = directory / "route.json"
    approval = directory / "approval.json"
    if path.is_symlink() or approval.is_symlink():
        raise Conflict("AWS routing changed")
    route = AWSRoute.model_validate_json(path.read_bytes())
    request = Request.model_validate(plan.model_dump(include=set(Request.model_fields)))
    if route.job != plan.aws or route.preset != request:
        raise Conflict("AWS routing changed")
    saved = strict_json(approval.read_text()) if approval.exists() else {}
    if "route_sha256" in saved:
        if saved["route_sha256"] != sha(
            encode([tenant, plan.run_id, route.model_dump(mode="json")])
        ):
            raise Conflict("AWS routing changed")
    elif not any(
        p.aws == route and profile_digest(p) == plan.profile_sha256 for p in profiles(tenant)
    ):
        # Older approvals have no separate routing fingerprint. Require the original profile.
        raise Conflict("Restore the approved AWS profile to verify this run")
    return route


def submit(directory, run, tenant):
    # The intent is durable before Invoke. A lost acknowledgement never causes
    # a second write. Status reconciles the exact job after an operator restart.
    try:
        result = invoke(route_for(directory, run.plan, tenant), run.plan, "start")
    except AWSAccessRequired:
        return _last_known(run)
    except Conflict:
        return run
    if result.get("state") == "submitted":
        run.phase = "queued"
        write(directory, run)
    return run


def refresh(directory, run, tenant):
    if run.state != "running":
        return run
    try:
        reply = invoke(route_for(directory, run.plan, tenant), run.plan, "status")
    except AWSAccessRequired:
        return _last_known(run)
    state = reply.get("state")
    if state == "unconfirmed":
        # A delayed job lookup cannot establish that a paid job stopped. Keep the
        # durable approval and last verified phase for the next read-only poll.
        return RunStatus(**run.model_dump(), status_issue="aws_unconfirmed")
    if state in ("queued", "training"):
        phase = reply.get("phase", state)
        if (state == "training" and phase != "training") or (
            state == "queued"
            and phase
            not in (
                "queued",
                "starting",
                "pending",
                "downloading",
                "uploading",
                "stopping",
                "restarting",
            )
        ):
            raise Conflict("Could not verify this AWS phase. Check the job in SageMaker.")
        if run.phase != phase:
            run.phase = phase
            write(directory, run)
        return run
    if state in ("failed", "timed_out"):
        billable = reply.get("billable_seconds")
        if billable is not None:
            if type(billable) is not int or billable < 0:
                raise Conflict("Could not verify AWS billing time. Check the job in SageMaker.")
            run.billable_seconds = billable
        fail(directory, run, "timeout" if state == "timed_out" else "worker_error")
        return run
    try:
        final = Run.model_validate(reply["result"])
        if (
            state != "completed"
            or final.plan != run.plan
            or final.phase != "finished"
            or final.state not in ("recommended", "kept")
            or not final.history
            or final.billable_seconds is None
            or final.history[0].number != 0
        ):
            raise ValueError
        if final.state == "recommended" and not (
            final.confirmation
            and final.confirmation.decision == "improved"
            and final.confirmation.regressions == 0
            and final.confirmation.candidate.total == final.plan.confirmation_count
            and final.confirmation.candidate.correct <= final.plan.confirmation_count
            and gained(
                final.confirmation.baseline,
                final.confirmation.candidate,
                final.plan.min_latency_reduction_pct,
            )
            and (
                final.plan.max_p95_ms is None
                or final.confirmation.candidate.p95_ms <= final.plan.max_p95_ms
            )
            and 100 * final.confirmation.candidate.correct
            >= final.plan.min_accuracy_pct * final.plan.confirmation_count
            and final.artifact_sha256
            and final.recommended_trial == final.confirmation.challenger
        ):
            raise ValueError
    except (ValueError, KeyError):
        raise Conflict("Could not verify this AWS result. Check the job in SageMaker.") from None
    write(directory, final)
    return final
