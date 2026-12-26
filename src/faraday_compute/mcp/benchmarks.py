"""Plan and track comparisons through the operator's approved endpoint and budget contracts."""

from decimal import Decimal
from typing import ClassVar, Literal
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from pydantic import Field, StrictBool, TypeAdapter, model_validator

from ..environment_models import EnvironmentReview, development_only
from ..environment_runs import ACTIVE
from ..learning_models import Digest, Name
from . import data, serving, training
from .operator import Page, Problem, dollars, fields, money


class Benchmark(EnvironmentReview):
    environment_id: Digest | None = None
    dataset_id: Digest | None = None
    expected_dev_sha256: Digest | None = None
    protocol: Literal["direct_answer", "json_actions", "native_tools"] = "direct_answer"
    # Only workspace-funded endpoints. Neither headers nor provider keys are tool inputs.
    personal_providers: ClassVar[tuple] = ()
    prompt_search: ClassVar[bool] = False

    @model_validator(mode="after")
    def source(self):
        if bool(self.environment_id) == bool(self.dataset_id):
            raise ValueError("Choose dataset_id for an estimate or environment_id for a run plan")
        if self.dataset_id:
            development_only(self)
            if self.resume_run_id:
                raise ValueError("Resume with the original environment_id")
        elif self.expected_dev_sha256:
            raise ValueError("Pin development tasks only when estimating from dataset_id")
        return self


class History(Page):
    kind: Literal["training", "benchmark", "recorded"]
    dataset_id: Digest | None = None
    include_checkpoints: StrictBool = Field(
        False,
        description="Add recent training scores to the first dataset benchmark page.",
    )


class SavedCandidate(training.Run):
    endpoint: Name


class Compare(training.Run):
    baseline: Name
    dataset_id: Digest | None = None
    candidate_run_id: UUID | None = None
    candidate: Name | None = None
    candidates: list[SavedCandidate] | None = Field(
        default=None,
        min_length=1,
        max_length=12,
        description="For a summary, use run_id and endpoint pairs from one comparison group.",
    )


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


async def dataset_estimate(op, args, spec):
    body = {"benchmark": spec}
    if args.expected_dev_sha256:
        body["expected_dev_sha256"] = args.expected_dev_sha256
    report = await op.request(f"data/datasets/{args.dataset_id}/benchmark-preview", body)
    estimate = report["estimate"]
    dev = TypeAdapter(Digest).validate_python(report["dev_sha256"])
    n = report["counts"]["dev"]
    tasks = n if args.max_cases == "all" else min(n, args.max_cases)
    requests = len(args.models) * (tasks * args.repetitions + min(tasks, args.warmup_cases))
    controls = report["controls"]
    if (
        report["dataset_id"] != args.dataset_id
        or report["split"] != "dev"
        or (args.expected_dev_sha256 and dev != args.expected_dev_sha256)
        or report["model_requests"] != 0
        or report["practice"] is not False
        or any(key in report for key in ("environment_id", "plan", "approval_digest", "run_id"))
        or any(controls[k] != n for k in ("checked", "correct_accepted", "wrong_rejected"))
        or any(key in estimate for key in ("environment_id", "approval_digest", "run_id"))
        or estimate["spec"] != spec
        or estimate["partition_size"] != n
        or estimate["unique_tasks_per_model"] != tasks
        or estimate["maximum_model_requests"] != requests
        or not 0 < requests <= args.max_requests
        or estimate["retained"] is not False
        or estimate["reserved"] is not False
        or not isinstance(estimate["worker_accepting"], bool)
        or not isinstance(estimate["issues"], list)
    ):
        raise Problem("Check the dataset and development estimate in Studio.")
    total = estimate["maximum_hold_usd"]
    if (total is None) != any(item["code"] == "missing_budget" for item in estimate["issues"]):
        raise Problem("Check the model budgets in Studio.")
    return {
        **data.assessment(report),
        "estimate": {
            **fields(
                estimate,
                "partition_size unique_tasks_per_model maximum_model_requests "
                "worker_accepting reserved retained",
            ),
            "spec": spec,
            "maximum_hold_usd": None if total is None else dollars(money(total)),
            "issues": [
                fields(item, "code endpoint budget message next_step")
                for item in estimate["issues"]
            ],
        },
        "consumes_final_test": False,
        "next_step": "Provider access was not tested. Resolve issues and check endpoint_readiness. "
        "After copy approval, call retain_evaluation with dev_sha256 as expected_dev_sha256. "
        "Requote with the returned environment_id.",
    }


async def plan_benchmark(op, args):
    """Quote up to four endpoint names on the same tasks with no model calls.
    Choose dataset_id for a dev estimate without saving tasks or reserving funds.
    Optionally pin expected_dev_sha256 from check_dataset. Only environment_id produces
    a plan for a run. Never supply both IDs.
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
    spec = args.model_dump(
        mode="json", exclude={"environment_id", "dataset_id", "expected_dev_sha256"}
    )
    if not args.retry_timeouts:
        spec.pop("retry_timeouts")
    if args.resume_run_id is None:
        spec.pop("resume_run_id")
    if args.task_deadline_ms is None:
        spec.pop("task_deadline_ms")  # The operator omits unused optional deadlines.
    if args.dataset_id:
        return await dataset_estimate(op, args, spec)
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


def _pair_metrics(result):
    return {
        name: fields(values, "baseline candidate delta")
        for name, values in fields(
            result["metrics"],
            "pass_rate p50_ms p95_ms tokens recorded_usd usd_per_correct "
            "warmup_usd measured_usd measured_usd_per_correct",
        ).items()
    }


async def _compare_candidates(op, args):
    if not args.dataset_id or args.candidate_run_id or args.candidate:
        raise Problem("Provide dataset_id and candidates instead of a single candidate.")
    pairs = [(str(c.run_id), c.endpoint) for c in args.candidates]
    reference = str(args.run_id), args.baseline
    if reference in pairs or len(set(pairs)) != len(pairs):
        raise Problem("Choose distinct saved results.")
    params = [("run_id", reference[0]), ("baseline", reference[1])]
    for run, name in pairs:
        params.extend([("candidate_run_id", run), ("candidate", name)])
    result = await op.request(
        f"environments/datasets/{args.dataset_id}/benchmarks/baseline?{urlencode(params)}"
    )
    rows = result.get("rows")
    if (
        result.get("dataset_id") != args.dataset_id
        or (result.get("run_id"), result.get("baseline")) != reference
        or not result.get("comparison_group")
        or result.get("model_requests_made") != 0
        or result.get("cost_scope") != "recorded_model_charges"
        or result.get("includes_full_operating_cost") is not False
        or result.get("provider_verified") is not False
        or not isinstance(rows, list)
        or [(r.get("candidate_run_id"), r.get("candidate")) for r in rows] != pairs
    ):
        raise Problem("Check the selected runs in Studio.")
    return {
        **fields(
            result,
            "dataset_id run_id baseline comparison_group trials unique_tasks model_requests_made "
            "warmup_trials_per_model cost_scope baseline_requests_per_minute "
            "includes_full_operating_cost provider_verified",
        ),
        "rows": [
            {
                **fields(row, "candidate_run_id candidate candidate_requests_per_minute"),
                "metrics": _pair_metrics(row),
                "counts": fields(row["counts"], "both_passed both_missed fixed regressed"),
            }
            for row in rows
        ],
    }


async def compare_results(op, args):
    """Read paired differences within one run. For task outcomes and measured changes,
    also supply dataset_id, candidate_run_id and candidate from list_runs. Compare matching
    saved results within or across runs. Metrics are candidate minus baseline. Null means
    unknown. Latency includes waits for configured request limits. Charges cover recorded
    model requests only. For warm-up runs, usd_per_correct includes warm-up charges.
    Use measured_usd_per_correct for scored requests alone. A missing split is unknown.
    For up to 12 scores against one baseline use dataset_id and candidates instead of
    candidate_run_id and candidate. Results follow input order with no task IDs. Compare
    p95 only at equal request limits. No GPU startup isolation, prompts, answers or model calls.
    """
    if args.candidates is not None:
        return await _compare_candidates(op, args)
    if any((args.dataset_id, args.candidate_run_id, args.candidate)):
        if not all((args.dataset_id, args.candidate_run_id, args.candidate)):
            raise Problem("Provide dataset_id, candidate_run_id and candidate together.")
        result = await op.request(
            f"environments/datasets/{args.dataset_id}/benchmarks/changes"
            f"?run_id={args.run_id}&baseline={args.baseline}"
            f"&candidate_run_id={args.candidate_run_id}&candidate={args.candidate}"
        )
        if result.get("model_requests_made") != 0 or any(
            result.get(k) != v
            for k, v in args.model_dump(mode="json", exclude={"candidates"}).items()
        ):
            raise Problem("Check the selected runs in Studio.")
        comparison = fields(
            result,
            "dataset_id run_id baseline candidate_run_id candidate "
            "comparison_group counts trials unique_tasks model_requests_made",
        )
        # Older operators can still provide the matched task outcomes.
        if "metrics" in result:
            comparison.update(
                fields(
                    result,
                    "warmup_trials_per_model cost_scope "
                    "baseline_requests_per_minute candidate_requests_per_minute "
                    "includes_full_operating_cost provider_verified",
                )
            )
            comparison["metrics"] = _pair_metrics(result)
        return {
            **comparison,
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


async def _checkpoint_history(op, dataset_id):
    """Equal dataset IDs and counts alone cannot prove that two tests match."""
    query = serving.Inventory(dataset_id=dataset_id, kind="causal-lm", limit=4)
    inventory = await serving.list_models(op, query)
    rows = []
    seen = set()
    cursor = inventory["next_cursor"]
    if cursor is not None and (type(cursor) is not int or not 0 < cursor < 2**63):
        raise Problem("Refresh checkpoint history in Studio.")
    for model in inventory["items"]:
        key = model["id"]
        if (
            model.get("kind") != query.kind
            or UUID(key).hex != key
            or key in seen
            or len(rows) >= query.limit
        ):
            raise Problem("Refresh checkpoint history in Studio.")
        seen.add(key)
        row = fields(model, "id name base_model method created_at evaluation_run_id recheck_score")
        grade = model["evaluation"]
        passed, total = grade.get("passed"), grade.get("total")
        row["original_evaluation"] = (
            fields(grade, "metric passed total gate_passed")
            if type(passed) is int
            and type(total) is int
            and 0 <= passed <= total
            and total > 0
            and isinstance(grade.get("gate_passed"), bool)
            else None
        )
        rows.append(row)

    scores = {
        "items": rows,
        "next_cursor": cursor,
        "integrity_errors": inventory["integrity_errors"],
    }
    result = {"training_scores": scores}
    if cursor is not None:
        result["checkpoint_lookup"] = {
            "tool": "list_models",
            "arguments": {
                "dataset_id": dataset_id,
                "kind": query.kind,
                "before": cursor,
                "compute_target": op.target,
            },
        }
    elif len(rows) == 2 and not scores["integrity_errors"]:
        newest, older = rows
        result["checkpoint_comparison"] = {
            "tool": "compare_models",
            "arguments": {
                "baseline": older["id"],
                "candidate": newest["id"],
                "compute_target": op.target,
            },
        }
    return result


async def list_runs(op, args):
    """Find saved training jobs, benchmarks or recorded cloud training evidence.
    Recorded runs are read-only and cannot be served. For benchmarks pass dataset_id for all pages
    of model scores, latency, tokens and reviewed charges. Compare only matching non-null
    comparison_group values. For runs with warm-ups use measured_usd_per_correct to
    exclude warm-up requests, usd_per_correct to include them. Unknown is not free.
    Set include_checkpoints on the first dataset page for up to four checkpoint scores.
    A recheck_score is independent. The original_evaluation stays empty for these runs.
    Use compare_models to check settings before ranking. Use latest=true for rechecks.
    An empty first page includes a list_models lookup. No model calls.
    """
    if args.include_checkpoints and (not args.dataset_id or args.offset != 0):
        raise Problem("Include checkpoints only on the first benchmark page for one dataset.")
    if args.dataset_id:
        if args.kind != "benchmark":
            raise Problem("Use the dataset filter with benchmark history.")
        page = await op.request(
            f"environments/datasets/{args.dataset_id}/benchmarks?offset={args.offset}&limit={args.limit}"
        )
        if page["dataset_id"] != args.dataset_id or page["model_requests_made"] != 0:
            raise Problem("Check the dataset history in Studio.")
        # Training evaluations live in the checkpoint inventory. Empty benchmark
        # history alone says nothing about the presence of graded checkpoints.
        for key in ("checkpoint_lookup", "checkpoint_comparison", "training_scores"):
            page.pop(key, None)
        if args.offset == 0 and page["items"] == [] and page["next_offset"] is None:
            page["checkpoint_lookup"] = {
                "tool": "list_models",
                "arguments": {
                    "dataset_id": args.dataset_id,
                    "kind": "causal-lm",
                    "compute_target": op.target,
                },
            }
        if args.include_checkpoints:
            page.update(await _checkpoint_history(op, args.dataset_id))
        return page
    if args.kind == "recorded":
        page = await op.request("training-records?limit=100")
        rows = []
        for item in page["items"]:
            spec = item["spec"]
            rows.append(
                {
                    **fields(
                        item, "id origin controller_managed serving_available release_eligible"
                    ),
                    **fields(
                        spec,
                        "name model method adapter evidence_kind accelerator optimizer_steps "
                        "completed_at train_examples test_examples billable_seconds "
                        "training_compute_estimate_usd hosting_outcome",
                    ),
                    "measurements": [
                        fields(
                            row,
                            "benchmark observed_at compute_seconds compute_estimate_usd "
                            "cost_basis startup_seconds worker_http earlier_placements",
                        )
                        for row in item.get("measurements", [])
                    ],
                    "measurement_error": item.get("measurement_error", False),
                    "evaluation": fields(
                        spec["evaluation"],
                        "metric total baseline_passed trained_passed errors benchmarks",
                    ),
                }
            )
        return {
            **args.select(rows),
            "operator_limit": 100,
            "invalid_records": len(page["errors"]),
            "truncated": page["next_cursor"] is not None,
        }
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
