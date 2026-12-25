"""Plan and track comparisons through the operator's approved endpoint and budget contracts."""

from decimal import Decimal
from typing import ClassVar, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import TypeAdapter

from ..environment_models import EnvironmentReview
from ..environment_runs import ACTIVE
from ..learning_models import Digest, Name
from . import training
from .operator import Page, Problem, dollars, fields, money


class Benchmark(EnvironmentReview):
    environment_id: Digest
    protocol: Literal["direct_answer", "json_actions", "native_tools"] = "direct_answer"
    # Only workspace-funded endpoints. Neither headers nor provider keys are tool inputs.
    personal_providers: ClassVar[tuple] = ()
    prompt_search: ClassVar[bool] = False


class History(Page):
    kind: Literal["training", "benchmark"]
    dataset_id: Digest | None = None


class Compare(training.Run):
    baseline: Name
    dataset_id: Digest | None = None
    candidate_run_id: UUID | None = None
    candidate: Name | None = None


def destination(config):
    target = urlsplit(config["base_url"])
    if (
        target.scheme not in {"http", "https"}
        or not target.hostname
        or target.username is not None
        or target.query
        or target.fragment
    ):
        raise Problem("Review the endpoint address in Studio.")
    return {
        **fields(
            config,
            "name provider model model_revision tool_calling limits "
            "temperature reasoning_effort completion_limit_parameter",
        ),
        "origin": f"{target.scheme}://{target.netloc}",
        "pricing": fields(
            config.get("pricing") or {},
            "input_usd_per_million output_usd_per_million cached_input_usd_per_million reviewed_on",
        ),
    }


async def list_endpoints(op, args):
    """List registered endpoints.
    funded_requests is the current number of holds covered by all limits.
    """
    endpoints = await op.request("inference/endpoints")
    items = []
    for entry in endpoints:
        budget = entry.get("budget") or {}
        items.append(
            {
                **destination(entry["config"]),
                **fields(
                    entry,
                    "enabled requests_remaining credential_configured "
                    "funded_requests funding_limit monthly_available_usd",
                ),
                "budget": {
                    **fields(budget, "enabled available_usd"),
                    **fields(budget.get("config", {}), "name reserve_per_request_usd"),
                },
            }
        )
    return {**args.select(items), "operator_limit": 200}


async def plan_benchmark(op, args):
    """Quote up to four endpoint names on the same tasks with no model calls.
    Use max_cases="all" for a full split. Keep the total within max_requests (at most 256).
    Set requests_per_minute by endpoint for a provider quota. It covers this run only.
    Pacing counts in latency and never retries a call. Allow headroom for other traffic.
    To continue an interrupted full direct-answer comparison, supply resume_run_id and
    exactly the same settings. To retry confirmed development timeouts only, also set
    retry_timeouts=true. Original holds remain. Review the new hold and get fresh approval.
    Use direct_answer for datasets or json_actions for recorded tools with frontier endpoints.
    For two models on a dataset, blind_review=true requires output capture for human review
    in Studio. Use direct_answer on dev with no repeats or warm-ups.
    Review destinations, capture, partition, request limit and holds. Final tests are single use.
    """
    spec = args.model_dump(mode="json", exclude={"environment_id"})
    if not args.retry_timeouts:
        spec.pop("retry_timeouts")
    if args.resume_run_id is None:
        spec.pop("resume_run_id")
    if args.task_deadline_ms is None:
        spec.pop("task_deadline_ms")  # The operator omits unused optional deadlines.
    plan = await op.request(f"environments/{args.environment_id}/benchmark-plan", spec)
    if (
        plan["environment_id"] != args.environment_id
        or plan["spec"] != spec
        or (plan.get("resume") or {}).get("run_id") != spec.get("resume_run_id")
        or bool((plan.get("resume") or {}).get("retry_timeouts")) != args.retry_timeouts
        or plan["model_requests_made"] != 0
        or not 0 < plan["maximum_model_requests"] <= args.max_requests
        or set(plan["model_contracts"]) != set(args.models)
    ):
        raise Problem("Review an unexpected comparison contract in Studio.")
    digest = TypeAdapter(Digest).validate_python(plan["approval_digest"])
    result = {
        **fields(
            plan,
            "environment_id evidence_kind spec partition_size unique_tasks_per_model "
            "cases_per_model "
            "measured_cases_per_model maximum_model_requests budgets capture_contracts "
            "regrade_capture "
            "model_requests_made blockers issues approval_digest test_used resume",
        ),
        "model_contracts": {k: destination(v) for k, v in plan["model_contracts"].items()},
        "worker": fields(plan["worker"], "accepting running available_slots queued"),
        "consumes_final_test": args.split == "test" and not args.resume_run_id,
    }
    if (
        plan["blockers"]
        or plan["issues"]
        or (plan.get("test_used") and not args.resume_run_id)
        or plan["worker"]["accepting"] is not True
    ):
        return {**result, "run_id": None, "total_hold_usd": None}
    if not plan["budgets"] or not all(
        plan["budget_contracts"][name]["name"] in plan["budgets"] for name in args.models
    ):
        raise Problem("Missing comparison budget. Check Studio.")
    total = sum((money(b["reserved_usd"]) for b in plan["budgets"].values()), Decimal(0))
    entry = {
        "environment_id": args.environment_id,
        "spec": spec,
        "approval_digest": digest,
        "total_hold_usd": dollars(total),
    }
    return {**result, **entry, "run_id": op.remember("benchmark", entry, args.resume_run_id)}


def summary(report):
    plan = report["plan"]
    return {
        **fields(report, "id status created_at updated_at"),
        "active": (report.get("execution") or {}).get("state") in ACTIVE,
        **fields(plan, "environment_id evidence_kind maximum_model_requests"),
        **fields(plan["spec"], "models protocol split evaluation_policy_id blind_review"),
        "execution": fields(
            report.get("execution") or {},
            "state submitted_at started_at finished_at stop_requested_at reason",
        ),
    }


async def start_benchmark(op, args):
    """May spend money and send task data to providers. Require human approval first."""
    plan = op.approve("benchmark", args)
    # /runs rechecks the digest (including endpoint and budget digests) and all admission gates.
    report = await op.request(
        f"environments/{plan['environment_id']}/runs",
        {**plan["spec"], "approved": True, "approved_plan": plan["approval_digest"]},
        key=args.run_id,
    )
    return summary(report)


async def benchmark_status(op, args):
    """Read progress, accuracy, latency and costs. While active, status can be incomplete.
    Poll until active is false before interpreting the final outcome or comparing results.
    """
    report = await op.request(f"environments/reports/{args.run_id}")
    return {
        **summary(report),
        "comparison_metrics": report["comparison_metrics"],
        **fields(report, "responses_received resume continuation_available retryable_timeouts"),
        "request_accounting": fields(
            report.get("request_accounting") or {},
            "reserved_attempts pending failed completed unknown not_reserved",
        ),
        "evaluation": fields(report.get("evaluation") or {}, "state production_changed"),
    }


async def compare_results(op, args):
    """Read paired differences within one run. For fixes, regressions and shared misses,
    also supply dataset_id, candidate_run_id and candidate from list_runs. The candidate
    can be in the same or a different matching run. No prompts, answers or model calls.
    """
    if any((args.dataset_id, args.candidate_run_id, args.candidate)):
        if not all((args.dataset_id, args.candidate_run_id, args.candidate)):
            raise Problem("Provide dataset_id, candidate_run_id and candidate together.")
        result = await op.request(
            f"environments/datasets/{args.dataset_id}/benchmarks/changes"
            f"?run_id={args.run_id}&baseline={args.baseline}"
            f"&candidate_run_id={args.candidate_run_id}&candidate={args.candidate}"
        )
        if result.get("model_requests_made") != 0 or any(
            result.get(k) != v for k, v in args.model_dump(mode="json").items()
        ):
            raise Problem("Check the selected runs in Studio.")
        return {
            **fields(
                result,
                "dataset_id run_id baseline candidate_run_id candidate "
                "comparison_group counts trials unique_tasks model_requests_made",
            ),
            "items": [
                fields(item, "task_id repetition category before after") for item in result["items"]
            ],
        }

    result = await op.request(
        f"environments/reports/{args.run_id}/paired-comparison?baseline={args.baseline}"
    )
    return fields(
        result,
        "run_id baseline models environment_id partition evidence_kind scope "
        "exploratory state reason groups trials_per_model rows method",
    )


async def list_runs(op, args):
    """Find saved training jobs or benchmarks. For benchmarks pass dataset_id for all pages
    of model scores, latency, tokens and reviewed charges. Compare only matching non-null
    comparison_group values. No model calls.
    """
    if args.dataset_id:
        if args.kind != "benchmark":
            raise Problem("Use the dataset filter with benchmark history.")
        page = await op.request(
            f"environments/datasets/{args.dataset_id}/benchmarks?offset={args.offset}&limit={args.limit}"
        )
        if page["dataset_id"] != args.dataset_id or page["model_requests_made"] != 0:
            raise Problem("Check the dataset history in Studio.")
        return page
    if args.kind == "training":
        records = await op.request("managed-runs")
        rows = [training.summary(r) for r in records["items"]]
    else:
        rows = [summary(r) for r in await op.request("environments/reports")]
    return {**args.select(rows), "operator_limit": 100}


async def stop_benchmark(op, args):
    """Request a comparison stop. In-flight calls may still finish and incur charges.
    Require explicit approval of this run ID and workspace. Poll benchmark_status until inactive.
    """
    args.check(op)
    return summary(await op.request(f"environments/reports/{args.run_id}/stop", {}))
