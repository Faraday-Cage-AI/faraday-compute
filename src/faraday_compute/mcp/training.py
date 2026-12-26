"""Prepare the compact Studio recipe. Admit only the exact expanded operator request."""

import base64
import re
from decimal import Decimal
from typing import Annotated, ClassVar, Literal
from urllib.parse import urlencode
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, TypeAdapter

from ..compute_policy import CLOUD_REQUIRED, cloud_only
from ..customer_compute import CustomerCompute
from ..development_samples import Plan, schedule
from ..evaluation_cases import case_results
from ..evaluator import valid_failure_counts
from ..learning_models import Contract, Digest, Name
from ..managed_compute_budget import (
    lowest_training_cap,
    minimum_text_compute,
    serving_preview_limit,
    stage_amounts,
    stage_budget,
    training_caps,
    training_pricing,
)
from ..managed_meter import MeterRequest, PendingStop, TrainingMeter
from ..managed_models import ManagedRunCreate, ManagedRunOptions
from ..managed_recovery import (
    CheckedStep,
    StepChoice,
    StepCleanupPreview,
    StepCleanupRequest,
    StepPage,
)
from ..managed_request_fit import request_fit
from ..source_data import encode, sha
from ..trace_redaction import redact
from .operator import OperatorConflict, Problem, dollars, fields, host_limit, money

TrafficAmount = Annotated[str, Field(pattern=r"^[0-9]{1,32}\.[0-9]{4,8}$")]


class TrafficCost(Contract):
    """Only the aggregate serving receipt may cross the MCP boundary."""

    requests: Annotated[int, Field(strict=True, ge=1)]
    completed: Annotated[int, Field(strict=True, ge=0)]
    shadow_requests: Annotated[int, Field(strict=True, ge=0)]
    session_seconds: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)
    request_seconds: float | None = Field(default=None, strict=True, gt=0, allow_inf_nan=False)
    prompt_tokens: int | None = Field(default=None, strict=True, gt=0)
    completion_tokens: int | None = Field(default=None, strict=True, gt=0)
    basis: Literal["recorded", "estimated", "unpriced"]
    session_usd: TrafficAmount | None = None
    usd_per_1000_completed: TrafficAmount | None = None
    usd_per_million: TrafficAmount | None = None
    request_estimated_usd: TrafficAmount | None = None
    request_estimated_usd_per_million: TrafficAmount | None = None


class CustomerBudget(Contract):
    name: Name
    status: Literal["ready", "missing", "paused", "wrong_project", "unavailable"]


def budget_issue(catalog):
    """An active budget is required even when training saves weights without serving."""
    if catalog.get("inference_budget_unavailable"):
        return "inference_budget_unavailable"
    if "customer_compute" not in catalog:
        return None
    state = catalog.get("customer_budget", {}).get("status")
    if state and state != "ready":
        return "inference_budget_" + state
    if "inference_allowance" in catalog or state:
        allowance = catalog.get("inference_allowance")
        if not isinstance(allowance, dict) or allowance.get("enabled") is not True:
            return "inference_budget_unavailable"
    return None


class Compute(Contract):
    profile_sha256: Digest
    device: str = Field(pattern=r"^[a-z][a-z0-9-]{0,30}$")
    gpu_count: int = Field(strict=True, ge=0)
    serve_saved: StrictBool
    workflow_training: StrictBool


class Training(ManagedRunOptions):
    id: ClassVar[None] = None  # The bridge assigns a fresh idempotency key for each quote.
    inspect_only: StrictBool = False
    expected_profile_sha256: Digest | None = Field(
        default=None, description="Keep the compute profile from the Studio preview."
    )
    compare_to: UUID | None = Field(
        default=None, description="Earlier managed run to compare settings with."
    )
    instance_type: str | None = Field(
        default=None, description="Choose only from instance_choices. Omit for automatic placement."
    )


class Run(Contract):
    run_id: UUID


class SyntheticCase(Contract):
    row: int = Field(strict=True, ge=1, le=1000)
    result: Literal["correct", "incorrect", "error"]
    batch: int = Field(strict=True, ge=1, le=1000)
    latency_ms: float = Field(strict=True, ge=0, le=86400000, allow_inf_nan=False)
    estimated_call_usd: Annotated[str, Field(pattern=r"^[0-9]{1,16}\.[0-9]{12}$")] | None


def case_page(run, start):
    rows = run.get("evaluation_cases")
    if rows is None:
        return {"available": False}
    check = run.get("progress", {}).get("evaluation")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 1000 or not isinstance(check, dict):
        raise Problem("Check the evaluation rows in Studio.")
    # Reconstruct the timing groups and independently verify their positions, labels and rate.
    batches = {}
    for data in rows:
        item = SyntheticCase.model_validate(data)
        batch = batches.setdefault(item.batch, {"rows": [], "latency_ms": item.latency_ms})
        batch["rows"].append(item.row)
    timings = [batches.get(i) for i in range(1, len(batches) + 1)]
    rate = run.get("compute_estimates", {}).get("serving", {})
    if rows != case_results({**check, "synthetic_batches": timings}, rate):
        raise Problem("The case outcomes do not match the evaluation.")
    page = rows[start - 1 : start + 49]
    return {
        "available": True,
        "total": len(rows),
        "items": page,
        "next_case": start + 50 if start + 50 <= len(rows) else None,
    }


class RunStatus(Run):
    case_start: int | None = Field(default=None, strict=True, ge=1, le=1000)
    compare_to: UUID | None = None
    verify_aws_usage: StrictBool = False
    include_steps: StrictBool = False
    include_step_storage: StrictBool = False
    before_step: int | None = Field(default=None, strict=True, ge=1, le=10000)
    verify_step: StepChoice | None = None
    preview_step_cleanup: StepCleanupRequest | None = None


Stage = Literal["data", "training", "evaluation", "deployment", "budget"]
Amount = Annotated[str, Field(pattern=r"^[0-9]{1,16}\.[0-9]{6}$")]


class Limits(Contract):
    training: Amount
    evaluation_and_serving: Amount
    requests: Amount
    combined: Amount
    capacity_retry: Amount | None = None
    archive: Amount | None = None


class Workflow(Contract):
    version_sha256: Digest
    stages: dict[Stage, Digest]
    profile_sha256: Digest
    model_sha256: Digest
    training_file_sha256: Digest
    test_file_sha256: Digest | None
    harness_sha256: Digest | None
    engine: Literal["text", "harbor", "reward"]
    raw_order_check: StrictBool
    metric: Literal["exact_match", "json_match", "contains"] | None
    minimum: float | None = Field(ge=0, le=1)
    limits_usd: Limits
    development_samples: Plan | None = None
    serving_requests: int = Field(ge=0, le=10000)


class Blocker(Contract):
    reason: Literal["active_runs", "model_files", "compute", "requests", "workspace", "project"]
    available_usd: Amount | None = None
    required_usd: Amount | None = None


class NonFinancialBlock(Contract):
    reason: Literal["active_runs", "model_files"]


class BudgetBlock(Contract):
    reason: Literal["compute", "requests", "workspace", "project"]
    available_usd: Amount
    required_usd: Amount
    over_limit_usd: Amount
    shortfall_usd: Amount

    def check_amounts(self, minimum=Decimal(0)):
        available = Decimal(self.available_usd)
        excess = Decimal(self.over_limit_usd)
        required = Decimal(self.required_usd)
        gap = required - available + excess
        if (
            (available and excess)
            or required < minimum
            or gap <= 0
            or gap != Decimal(self.shortfall_usd)
        ):
            raise Problem("Inconsistent budget check. Refresh the preview.")


monthly_checks = TypeAdapter(Annotated[list[BudgetBlock], Field(max_length=2)])


def checked_monthly_blocks(raw, minimum):
    if raw is None:
        return None
    checks = monthly_checks.validate_python(raw)
    seen = set()
    for block in checks:
        if block.reason not in {"workspace", "project"} or block.reason in seen:
            raise Problem("Inconsistent monthly limits. Refresh the training catalog.")
        seen.add(block.reason)
        block.check_amounts(minimum)
    return [block.model_dump() for block in checks]


launch_checks = TypeAdapter(
    Annotated[list[NonFinancialBlock | BudgetBlock], Field(min_length=1, max_length=6)]
)


def review_blocks(preview, inspect_only, *, customer_training=False):
    """Accept first-failure responses from older operators. Never approve a blocked plan."""
    if "launch_blocked" not in preview and "launch_blockers" not in preview:
        return
    if not inspect_only:
        raise Problem("Training is unavailable. Check capacity and budgets in Studio.")
    first = Blocker.model_validate(preview.get("launch_blocked")).model_dump(exclude_none=True)
    if first["reason"] == "model_files" and (
        not customer_training or "launch_blockers" not in preview
    ):
        raise Problem("Unexpected model file check. Refresh the preview.")
    preview["launch_blocked"] = first
    if "launch_blockers" not in preview:
        return
    checks = launch_checks.validate_python(preview["launch_blockers"])
    if checks[0].model_dump(include=set(Blocker.model_fields)) != first or len(
        {block.reason for block in checks}
    ) != len(checks):
        raise Problem("Inconsistent training limits. Refresh the preview.")
    for block in checks:
        if block.reason == "model_files" and first["reason"] != "model_files":
            raise Problem("Unexpected model file check. Refresh the preview.")
        if isinstance(block, BudgetBlock):
            block.check_amounts()
    preview["launch_blockers"] = [block.model_dump() for block in checks]


class SavedModel(Contract):
    action: Literal["saved", "start", "wait", "reuse"]
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    artifact_sha256: Digest
    compute_hold_usd: Amount
    session_id: str | None = Field(None, pattern=r"^[a-f0-9]{32}$")
    serving_seconds: int | None = Field(None, strict=True, ge=1, le=86400)
    serving_requests: int | None = Field(None, strict=True, ge=1, le=9999)


def reviewed_match(data, run):
    match = SavedModel.model_validate(data)
    session = match.action in {"wait", "reuse"}
    start = match.action == "start"
    if (
        match.run_id == run.id.hex
        or (match.action == "saved") != (run.serving_requests == 0)
        or (match.session_id is not None) != session
        or (money(match.compute_hold_usd) > 0) != start
        or match.serving_seconds != (run.serving_seconds if start else None)
        or match.serving_requests != (run.serving_requests if start else None)
    ):
        raise Problem("The saved model suggestion does not match this review.")
    return match.model_dump(exclude_none=True)


class Changes(Contract):
    run_id: UUID
    version_sha256: Digest
    profile_changed: StrictBool
    changed: list[Stage] = Field(max_length=5)


def workflow_fields(record, compare_to=None):
    if "workflow" not in record and not compare_to:
        return {}
    plan = Workflow.model_validate(record["workflow"])
    action = record["next_action"]
    if not re.fullmatch("[a-z_]{1,40}", action):
        raise Problem("Unexpected workflow action.")
    result = {"workflow": plan.model_dump(exclude_unset=True), "next_action": action}
    if compare_to:
        changes = Changes.model_validate(record.get("workflow_changes"))
        if changes.run_id != UUID(str(compare_to)):
            raise Problem("The workflow comparison refers to a different run.")
        result["workflow_changes"] = {**changes.model_dump(), "run_id": changes.run_id.hex}
    return result


def compute_owner(op, catalog):
    owner = {}
    if "customer_compute" in catalog:
        binding = CustomerCompute.model_validate(catalog["customer_compute"])
        expected = "aws-sagemaker" if binding.provider == "aws" else "kubernetes"
        if binding.workspace != op.workspace or catalog.get("execution") != expected:
            raise Problem("Customer compute does not match this workspace or backend.")
        owner["customer_compute"] = binding.model_dump()
    if "customer_setup_only" in catalog:
        if (
            not owner
            or not isinstance(catalog.get("compute"), dict)
            or catalog["customer_setup_only"] is not True
            or catalog.get("available") is not False
        ):
            raise Problem("Invalid customer setup mode. Refresh the training catalog.")
        owner["customer_setup_only"] = True
    return owner


def compute_amount(value):
    """Operator balances are decimal strings. Unknown is distinct from a verified zero."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,16}(?:\.[0-9]{1,6})?", value):
        return None
    try:
        return money(value)
    except ValueError:
        return None


def _known_cleanup(record, cleanup):
    if type(cleanup) is not int:
        return False
    if record.get("execution") == "aws-sagemaker":
        return 1800 <= cleanup <= 3600
    return (
        record.get("execution") == "kubernetes"
        and record.get("customer_compute") is not None
        and isinstance(record.get("compute"), dict)
        and record["compute"].get("serve_saved") is True
        and cleanup == 0
    )


def _pinned_caps(rate):
    prices = rate.get("gpu_rates")
    if not prices or "pinned_training_hourly_usd" not in prices:
        return {}
    try:
        return training_caps(prices, rate["instance_types"], money(rate["hourly_usd"]))
    except (KeyError, ArithmeticError, TypeError, ValueError):
        raise Problem("Check the pinned GPU limits in the training catalog.") from None


async def training_catalog(op, args):
    """Discover managed methods, compatible models, GPUs, rates and limits.
    If inference_budget_unavailable, review active runs and contact the operator.
    For new text runs check minimum_text_budget_blocks before upload. Missing on older
    operators, null if accounting needs review. A lower pinned_text_minimum requires
    selecting its exact instance_type. No hardware fallback. Recheck with quote_training.
    """
    catalog = await op.request("managed-runs/catalog")
    if cloud_only():
        # Older operators may still advertise a local GPU or omit placement.
        if catalog.get("execution") != "aws-sagemaker":
            return {"available": False, "reason": CLOUD_REQUIRED, "models": []}
        catalog = {**catalog, "local_lora": False, "local_dataset_lora": False}
    rate = fields(
        catalog.get("compute_rate", {}),
        "instance_types hourly_usd run_overhead_usd cleanup_seconds scope gpu_rates",
    )
    # Earlier operators advertise the rate but lack a pre-upload minimum. Recompute
    # it from the same two-stage pricing used to verify a quote.
    floor = {}
    caps = _pinned_caps(rate)
    cleanup = rate.get("cleanup_seconds")
    if (
        catalog.get("save_after_evaluation") is True
        and _known_cleanup(catalog, cleanup)
        and "hourly_usd" in rate
        and "run_overhead_usd" in rate
        and isinstance(catalog.get("training_options"), list)
        and any(
            isinstance(item, dict) and item.get("method") in ("sft", "dpo") and item.get("models")
            for item in catalog["training_options"]
        )
    ):
        minimum = minimum_text_compute(
            rate=money(rate["hourly_usd"]),
            overhead=money(rate["run_overhead_usd"]),
            cleanup=cleanup,
        )
        if (
            "minimum_text_compute_usd" in catalog
            and money(catalog["minimum_text_compute_usd"]) != minimum
        ):
            raise Problem("Compute rates changed. Refresh the training catalog.")
        floor = {"minimum_text_compute_usd": dollars(minimum)}
        if "minimum_text_budget_blocks" in catalog:
            floor["minimum_text_budget_blocks"] = checked_monthly_blocks(
                catalog["minimum_text_budget_blocks"], minimum
            )
        if (pin := catalog.get("pinned_text_minimum")) is not None:
            name = lowest_training_cap(caps, money(rate["hourly_usd"]))
            if (
                not name
                or catalog["execution"] != "aws-sagemaker"
                or not isinstance(pin, dict)
                or pin.get("instance_type") != name
            ):
                raise Problem("The minimum GPU selection changed. Refresh the training catalog.")
            pinned = minimum_text_compute(
                rate=caps[name], overhead=money(rate["run_overhead_usd"]), cleanup=cleanup
            )
            if money(pin.get("minimum_text_compute_usd")) != pinned:
                raise Problem("The minimum GPU hold changed. Refresh the training catalog.")
            floor["pinned_text_minimum"] = {
                "instance_type": name,
                "minimum_text_compute_usd": dollars(pinned),
                "minimum_text_budget_blocks": checked_monthly_blocks(
                    pin.get("minimum_text_budget_blocks"), pinned
                ),
            }
    seconds = (catalog.get("time_limits") or {}).get("serving_seconds")
    balance = compute_amount((catalog.get("compute_allowance") or {}).get("available_usd"))
    if (
        type(seconds) is int
        and 1 <= seconds <= 86400
        and balance is not None
        and _known_cleanup(catalog, cleanup)
        and (catalog.get("compute") or {}).get("serve_saved") is True
        and "hourly_usd" in rate
        and "run_overhead_usd" in rate
    ):
        preview = serving_preview_limit(
            available=balance,
            seconds=seconds,
            rate=money(rate["hourly_usd"]),
            overhead=money(rate["run_overhead_usd"]),
            cleanup=cleanup,
        )
        if preview:
            floor["serving_preview_seconds"] = preview
    instances = rate.get("instance_types", [])
    # The operator owns placement validation. MCP only accepts advertised opaque IDs.
    if (
        not isinstance(instances, list)
        or any(
            not isinstance(x, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", x)
            for x in instances
        )
        or "auto" in instances
        or len(set(instances)) != len(instances)
    ):
        raise Problem("Unexpected managed instance catalog. Check Studio.")
    return {
        **compute_owner(op, catalog),
        **(
            {"inference_budget_unavailable": True}
            if catalog.get("inference_budget_unavailable")
            else {}
        ),
        **(
            {
                "customer_budget": CustomerBudget.model_validate(
                    catalog["customer_budget"]
                ).model_dump()
            }
            if "customer_compute" in catalog and "customer_budget" in catalog
            else {}
        ),
        **fields(
            catalog,
            "available reason profile execution project synthetic_only customer_sft_only "
            "customer_preferences customer_uploads reviewed_sft_only reviewed_dpo training_options "
            "reward_models time_limits compute_allowance "
            "compute_holds inference_allowance short_answers auto_recipe session_defaults "
            "idle_limit_seconds "
            "save_after_evaluation evaluation_only local_lora local_dataset_lora",
        ),
        "models": [fields(m, "name sha256 kind methods repository") for m in catalog["models"]],
        "compute_rate": rate,
        "instance_choices": ["auto", *instances],
        **floor,
        **(
            {"compute": Compute.model_validate(catalog["compute"]).model_dump()}
            if "compute" in catalog
            else {}
        ),
    }


def require_profile(catalog, expected):
    if expected is not None and catalog.get("compute", {}).get("profile_sha256") != expected:
        raise Problem("Compute settings changed. Reopen the selection on the reviewed operator.")


def review_training_pricing(catalog, preview, run, selected):
    """Ignore omitted estimates on older operators and verify every new price row."""
    rate = catalog["compute_rate"]
    if cap := _pinned_caps(rate).get(selected):
        amounts = stage_amounts(
            run.training_timeout_seconds,
            run.serving_seconds,
            rate=cap,
            overhead=money(rate["run_overhead_usd"]),
            cleanup=rate["cleanup_seconds"],
        )
        if (
            "training_pricing" not in preview
            or amounts["training"] != run.max_training_usd
            or (run.recipe.method != "reward" and amounts["serving"] != run.max_serving_usd)
        ):
            raise Problem("The pinned GPU hold changed. Request a new quote.")
    if "training_pricing" not in preview:
        return
    try:
        expected = training_pricing(
            run, execution=catalog["execution"], rate=catalog["compute_rate"], selected=selected
        )
        if expected is not None and encode(expected) == encode(preview["training_pricing"]):
            return
    except (ArithmeticError, KeyError, TypeError, ValueError):
        pass
    raise Problem("The training estimate changed. Refresh the catalog and review a new quote.")


async def prepare(op, options):
    catalog = await training_catalog(op, None)
    require_profile(catalog, options.get("expected_profile_sha256"))
    if catalog.get("customer_setup_only"):
        raise Problem(
            "Customer compute is in setup mode. Verify the connection before enabling jobs."
        )
    if catalog["available"] is not True:
        raise Problem("Managed compute unavailable in this workspace. Check training_catalog.")
    if budget_issue(catalog):
        raise Problem("Check the inference budget for this compute profile in Studio → Budgets.")
    pin = options.get("instance_type")
    if pin and pin not in catalog["instance_choices"]:
        raise Problem("Choose an advertised instance type from training_catalog or omit it.")
    try:
        body = options.copy()
        body.pop("expected_profile_sha256", None)
        compare_to = body.pop("compare_to", None)
        query = {"compare_to": str(UUID(compare_to))} if compare_to else {}
        if body.pop("inspect_only", False):
            query["include_blocked"] = "true"
        suffix = "?" + urlencode(query) if query else ""
        preview = await op.request("managed-runs/prepare" + suffix, body)
    except OperatorConflict as exc:
        # A conflict can also mean capacity or permissions. Only report the catalog fact.
        allowance = catalog.get("compute_allowance")
        if not isinstance(allowance, dict):
            raise
        balance = compute_amount(allowance.get("available_usd"))
        if balance is None:
            raise
        available = dollars(balance)
        raise OperatorConflict(
            f"{exc} Available compute allowance at preview: USD {available}. "
            "No reservation was made. Use inspect_only to review all limits before retrying."
        ) from exc
    if preview.pop("customer_compute", None) != catalog.get("customer_compute") or (
        ("customer_compute" in catalog or options.get("expected_profile_sha256"))
        and not preview.get("profile_sha256")
    ):
        raise Problem("Compute ownership changed. Review training_catalog again.")
    if "profile_sha256" in preview and preview["profile_sha256"] != catalog.get("compute", {}).get(
        "profile_sha256"
    ):
        raise Problem("Compute settings changed. Check training_catalog and request a new quote.")
    prices = catalog["compute_rate"].get("gpu_rates")
    if prices != preview.get("gpu_rates") or (prices and "workflow" not in preview):
        raise Problem("GPU prices changed. Check training_catalog and request a new quote.")
    # Recompute any suggestion from the reviewed plan and local host cap.
    # Never sign or forward a server's proposed alternative.
    preview.pop("request_fit", None)
    preview.pop("stage_budget", None)
    review_blocks(
        preview, options.get("inspect_only", False), customer_training="customer_compute" in catalog
    )
    request = preview["request"]
    # Operators predating instance selection omit this field entirely.
    run = ManagedRunCreate.model_validate(
        {k: v for k, v in request.items() if k != "instance_type"}
    )
    selected = next((m for m in catalog["models"] if m["name"] == run.model), None)
    limit = options.get("stage_limit_seconds")
    if limit is not None and (
        run.training_timeout_seconds != limit
        or run.serving_seconds != limit
        or run.serving_requests != 0
        or run.recipe.method not in {"sft", "dpo", "grpo"}
    ):
        raise Problem("The operator did not confirm the stage limits. Request a new quote.")
    if options.get("full_test_split"):
        counts = preview.get("counts")
        total = counts.get("test") if isinstance(counts, dict) else None
        if (
            type(total) is not int
            or run.recipe.method not in {"sft", "dpo", "grpo"}
            or run.evaluation.max_samples != total
        ):
            raise Problem("The operator did not confirm full test coverage. Request a new quote.")
    if (
        not selected
        or preview["reserved"] is not False
        or (run.capacity_retry_usd is not None) != options.get("retry_on_capacity", False)
        or str(run.id) != options["id"]
        or run.source.id != options["dataset"]
        or run.name != options["name"]
        or run.recipe.sample_every_steps != options.get("sample_every_steps")
        or run.serving_requests != options.get("serving_requests", run.serving_requests)
        or run.model != options.get("model", run.model)
        or options["method"] not in {"auto", run.recipe.method}
        or (
            not options.get("start_from")
            and bool(run.recipe.order_balance) != bool(options.get("order_balance"))
        )
        or (options.get("order_balance") and run.recipe.order_balance != "v1")
        or request.get("instance_type") != pin
        or money(preview["compute_hold_usd"]) != run.max_training_usd + run.max_serving_usd
    ):
        raise Problem("Operator returned a different run or allowance. Request a new quote.")
    total = money(preview["compute_hold_usd"]) + money(preview["inference_hold_usd"])
    reviewed = workflow_fields(preview, compare_to)
    plan = reviewed.get("workflow") or {}
    extra = plan.get("limits_usd", {}).get("capacity_retry")
    if run.capacity_retry_usd is not None:
        # Recompute the separate serving-only ceiling, including cleanup and overhead.
        # This amount is conditional, but it must fit even the tighter client limit.
        rates = catalog["compute_rate"]
        if (
            catalog["execution"] != "aws-sagemaker"
            or catalog.get("customer_compute")
            or run.recipe.method != "sft"
            or preview.get("data_origin") != "synthetic"
            or (
                plan.get("raw_order_check") is not False
                and (
                    plan.get("raw_order_check") is not True
                    or plan.get("metric") != "exact_match"
                    or plan.get("minimum") is None
                    or preview.get("raw_order_review") != {"min_score": plan["minimum"]}
                )
            )
            or plan.get("engine") != "text"
            or not _known_cleanup(catalog, rates.get("cleanup_seconds"))
            or not extra
            or money(extra) != run.capacity_retry_usd
            or stage_amounts(
                0,
                run.serving_seconds,
                serving_only=True,
                rate=money(rates["hourly_usd"]),
                overhead=money(rates["run_overhead_usd"]),
                cleanup=rates["cleanup_seconds"],
            )["serving"]
            != run.capacity_retry_usd
        ):
            raise Problem("The AWS retry terms changed. Request a new quote.")
        total += run.capacity_retry_usd
    elif extra is not None:
        raise Problem("Unexpected AWS retry in the training review.")
    samples = reviewed.get("workflow", {}).get("development_samples")
    interval = run.recipe.sample_every_steps
    if bool(samples) != bool(interval) or (
        samples
        and (
            samples["every_steps"] != interval
            or samples["steps"] != schedule(run.recipe.max_steps, interval)
            or samples["max_new_tokens"] > run.recipe.max_length // 2
        )
    ):
        raise Problem("The development checks changed. Request a new quote.")
    if reviewed and "archive" in reviewed["workflow"]["limits_usd"]:
        total += money(reviewed["workflow"]["limits_usd"]["archive"])
    review_training_pricing(catalog, preview, run, pin)
    snapshot = selected["sha256"]
    start = run.weights_from
    if options.get("start_from"):
        expected = UUID(options["start_from"]).hex
        saved = await op.request(f"trained-models/{expected}")
        if (
            not start
            or not reviewed
            or start.run_id != expected
            or start.catalog_sha256 != snapshot
            or saved.get("id") != expected
            or saved.get("model_sha256") != start.model_sha256
            or saved.get("artifact_sha256") != start.artifact_sha256
            or saved.get("source", {}).get("id") != run.source.id
            or saved.get("access", {}).get("allowed") is not True
            or saved.get("evaluation", {}).get("dataset_sha256") != start.test_sha256
            or saved["evaluation"].get("gate_passed") is not True
            or reviewed["workflow"]["test_file_sha256"] != start.test_sha256
            or run.serving_requests != 0
        ):
            raise Problem("The preview does not match the selected checkpoint.")
        snapshot = start.model_sha256
    elif start:
        raise Problem("Unexpected checkpoint in the training preview.")
    if reviewed and (
        reviewed["workflow"]["model_sha256"] != snapshot
        or reviewed["workflow"]["profile_sha256"] != preview.get("profile_sha256")
        or money(reviewed["workflow"]["limits_usd"]["combined"]) != total
        or money(reviewed["workflow"]["limits_usd"]["requests"])
        != money(preview["inference_hold_usd"])
        or reviewed["workflow"]["serving_requests"]
        != (0 if run.recipe.method == "reward" else run.serving_requests)
    ):
        raise Problem("Unexpected model or budget. Review the workflow again.")
    # An existing session may change while the user reviews training. It
    # can only be started under a separate serving approval.
    suggestion = {}
    if "saved_model" in preview:
        suggestion["saved_model"] = reviewed_match(preview.pop("saved_model"), run)
    contract = {
        "workspace": op.workspace,
        "compute_target": op.target,
        "tenant": op.tenant,
        **fields(catalog, "profile project execution compute_rate compute customer_compute"),
        "base_model": selected,
        **preview,
        **reviewed,
    }
    return {
        **contract,
        **suggestion,
        "run_id": options["id"],
        "approval_digest": sha(encode(contract)),
        "total_hold_usd": dollars(total),
    }


def studio_training_review(op, args, quote):
    """Return a review link, never a grant. Keep names, data and approvals out of the URL."""
    plan = quote.get("workflow")
    request = quote["request"]
    if (
        not plan
        or plan["engine"] != "text"
        or request["recipe"]["method"] not in {"sft", "dpo"}
        or args.start_from
        or request.get("instance_type")
        or not op.tenant
        or op.target != "default"
        or quote.get("saved_model")
        or quote.get("execution") not in {"aws-sagemaker", "kubernetes"}
    ):
        return None
    # The Studio tab resolves only datasets visible in its own workspace. A fresh
    # operator preview must match the entire workflow before the user can confirm.
    source = sha(encode([op.tenant, op.workspace, plan["profile_sha256"], args.dataset]))
    options = args.model_dump(
        mode="json",
        exclude_unset=True,
        exclude_none=True,
        include={
            "method",
            "metric",
            "max_steps",
            "lora_rank",
            "batch_size",
            "gradient_accumulation_steps",
            "sample_every_steps",
            "short_answers",
            "retry_on_capacity",
            "serving_requests",
            "order_balance",
            "full_test_split",
            "stage_limit_seconds",
        },
    )
    link = {
        "id": quote["run_id"],
        "source": source,
        "model": plan["model_sha256"],
        "version": plan["version_sha256"],
        "options": options,
    }
    fragment = base64.urlsafe_b64encode(encode(link)).decode().rstrip("=")
    return op.studio_path("training") + "#review=" + fragment


async def quote_training(op, args):
    """Preview a managed LoRA job and holds. Use dataset ID, or environment ID for *_env.
    training_pricing compares full compute windows before credits, including cleanup.
    Compare the training and serving options separately. total_hold_usd is the approval limit.
    For synthetic text SFT, retry_on_capacity adds one AWS capacity retry from saved weights
    to the approval limit. With zero serving requests the retry can only evaluate privately.
    Set order_balance for SFT on release worksheets with reserved inventory.
    Optional sample_every_steps checks SFT on up to three fixed development prompts.
    Takes extra time inside the training limit. No additional worker or requests.
    Set full_test_split for all held-out text cases on a new SFT, DPO or GRPO run.
    With serving_requests=0, set stage_limit_seconds to cap each stage independently.
    Shortening time can interrupt a run. It never reduces the cleanup reserve.
    For a new SFT optimizer on the same dataset, set start_from to the saved run ID.
    This uses its merged weights and held-out cases with zero serving requests.
    No reservation. Review the request, stages and limits. Use compare_to for changes
    against a saved run. For saved_model, use model_status with its run_id or
    quote_serving with its run_id, serving_seconds and serving_requests for action
    start. Never start training to reuse a model. Training approval always retrains.
    inspect_only also shows available saved models if fresh training needs files or budget.
    launch_blockers lists overlapping limits. Never add shortfalls. Ask admins about
    workspace/project caps, operators about compute/requests, or wait for a run slot.
    request_fit suggests fewer serving_requests with the same evaluation and training.
    Zero means save after evaluation. Quote again with that count before approval.
    stage_budget gives the minimum hold and gap for 60 seconds per stage. If it offers
    stage_limit_seconds, preview again with that limit and serving_requests=0.
    Shortening time can interrupt training or evaluation. No data or tests are dropped.
    Open studio_path for funding blocks. This cannot approve or change the plan.
    Check host_limit before seeking approval. A blocked plan has no approval digest.
    review_policy means the operator must set a raw order minimum before launch.
    With review_in_studio, open studio_path on this operator for a fresh review.
    A disabled MCP host alone does not require adding funds. Never auto-submit.
    """
    options = args.model_dump(mode="json", exclude_unset=True, exclude_none=True)
    if options.get("instance_type") == "auto":
        options.pop("instance_type")
    if "instance_type" in options and not options["instance_type"]:
        raise Problem("Omit instance_type for automatic placement.")
    if redact(options.get("feedback_ref", ""))[1]:
        raise Problem("Remove credentials from the feedback reference.")
    run_id = uuid4()
    options["id"] = str(run_id)
    quote = await prepare(op, options)
    limit = host_limit(op.max_hold, quote["total_hold_usd"])
    blocked = limit["status"] != "within_limit"
    review = quote.get("raw_order_review")
    workflow = quote.get("workflow")
    if workflow and (
        workflow["raw_order_check"] != (review is not None)
        or (review is not None and review.get("min_score") != workflow["minimum"])
    ):
        raise Problem("The raw order policy changed. Review the workflow again.")
    needs_minimum = review is not None and review.get("min_score") is None
    handoff = None
    if args.inspect_only or blocked:
        quote.pop("approval_digest")
        quote["inspect_only"] = True
        if needs_minimum:
            # The client cap must never hide the operator's order policy.
            quote["next_action"] = "review_policy"
        elif blocked and "launch_blocked" not in quote:
            if limit["status"] == "starts_disabled":
                handoff = studio_training_review(op, args, quote)
            quote["next_action"] = "review_in_studio" if handoff else "review_host_limit"
        elif quote.get("next_action", "").startswith("approve_"):
            quote["next_action"] = "request_quote"
    else:
        if needs_minimum:
            raise Problem(
                "The workspace needs an approved raw order minimum score. No GPU reserved."
            )
        op.remember("training", {**quote, "options": options}, run_id)
    # Use only the client's validated workspace. A slot or client-only cap has
    # no remedy on the Budgets page. Never pass through a server-provided URL.
    blocks = quote.get("launch_blockers") or [quote.get("launch_blocked")]
    funding = any(
        block and block["reason"] not in {"active_runs", "model_files"} for block in blocks
    )
    fit = timing = None
    if (
        quote.get("inspect_only")
        and (
            quote.get("execution") == "aws-sagemaker"
            or _known_cleanup(quote, quote.get("compute_rate", {}).get("cleanup_seconds"))
        )
        and quote.get("workflow")
        and not args.retry_on_capacity
        and limit["status"] != "starts_disabled"
        and ("launch_blocked" not in quote or "launch_blockers" in quote)
        and not needs_minimum
    ):
        fit = request_fit(quote["workflow"], quote.get("launch_blockers", []), host_cap=op.max_hold)
        # Recompute from the reviewed prices so a server suggestion cannot ignore
        # a tighter client cap or inject unreviewed request options.
        rates = quote.get("compute_rate", {})
        run = quote["request"]
        cleanup = rates.get("cleanup_seconds")
        if (
            not fit
            and not args.start_from
            and _known_cleanup(quote, cleanup)
            and "hourly_usd" in rates
            and "run_overhead_usd" in rates
        ):
            timing = stage_budget(
                quote["workflow"],
                quote.get("launch_blockers", []),
                rate=_pinned_caps(rates).get(run.get("instance_type"), money(rates["hourly_usd"])),
                overhead=money(rates["run_overhead_usd"]),
                cleanup=cleanup,
                training=run["training_timeout_seconds"],
                serving=run["serving_seconds"],
                host_cap=op.max_hold,
            )
    return {
        **({"request_fit": fit} if fit else {}),
        **({"stage_budget": timing} if timing else {}),
        **({"studio_path": op.budget_path} if funding else {}),
        **({"studio_path": handoff} if handoff else {}),
        **fields(
            quote,
            "profile project execution compute_rate compute customer_compute "
            "base_model adapter recommendation training_pricing "
            "training_file idle_seconds serving_weights save_after_evaluation counts data_origin "
            "raw_order_review workflow workflow_changes saved_model next_action launch_blocked "
            "launch_blockers inspect_only "
            "reserved run_id approval_digest compute_hold_usd inference_hold_usd total_hold_usd",
        ),
        "host_limit": limit,
        "request": {k: v for k, v in quote["request"].items() if k != "feedback_ref"},
    }


def summary(run):
    return {
        **fields(
            run,
            "id phase request_state created_at updated_at stop_requested "
            "serving_from evaluation_only",
        ),
        **fields(run["request"], "name model source instance_type weights_from"),
        "method": run["request"]["recipe"]["method"],
    }


def _valid_test_rows(report):
    """Only pass through one-based positions that agree with the managed score."""
    rows = report.get("synthetic_test_rows")
    if not isinstance(rows, dict) or set(rows) != {"incorrect", "errors"}:
        return False
    total, passed, errors = (report.get(k) for k in ("total", "passed", "errors"))
    if not all(type(n) is int for n in (total, passed, errors)) or not 0 <= passed < total <= 1000:
        return False
    for key, size in (("errors", errors), ("incorrect", total - passed - errors)):
        group = rows[key]
        if not isinstance(group, list) or len(group) != size:
            return False
        if not all(type(n) is int and 1 <= n <= total for n in group):
            return False
        if group != sorted(set(group)):
            return False
    return set(rows["incorrect"]).isdisjoint(rows["errors"])


def evaluation_fields(report, *, timings=False):
    keys = "metric total passed errors score min_score gate_passed"
    result = fields(report, keys + (" latency_ms tokens" if timings else ""))
    if isinstance(report.get("raw_orders"), dict):
        result["raw_orders"] = fields(
            report["raw_orders"], "total checked false_release missed_ship invalid min_score"
        )
    if valid_failure_counts(report):
        result["failure_counts"] = report["failure_counts"]
    if _valid_test_rows(report):
        result["synthetic_test_rows"] = report["synthetic_test_rows"]
    return result


class RetrySession(Contract):
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class RetryBlocked(Contract):
    blocked: Literal["expired", "budget", "stopped", "review"]


retry_status = TypeAdapter(RetrySession | RetryBlocked)


def recheck_fields(parent, child, score):
    """Only display a well-formed result tied to the separate session in this response."""
    if (
        not isinstance(score, dict)
        or not isinstance(child, str)
        or not re.fullmatch("[0-9a-f]{32}", child)
        or child != score.get("run_id")
        or child == parent
        or not isinstance(score.get("gate_passed"), bool)
        or any(type(score.get(k)) is not int for k in ("passed", "total", "max_tokens"))
        or not 0 <= score["passed"] <= score["total"] <= 1000
        or score["total"] == 0
        or not 1 <= score["max_tokens"] <= 8192
    ):
        return {}
    return {"recheck_score": fields(score, "run_id passed total gate_passed max_tokens")}


def _checkpoint_recovery(run, target):
    recovery = run.get("checkpoint_recovery")
    progress = run["progress"]
    if (
        not isinstance(recovery, dict)
        or recovery.get("parent_run_id") != run["id"]
        or run.get("phase") != "failed"
        or run.get("serving_from")
        or run.get("evaluation_only")
        or progress.get("provider_status") != "capacity_unavailable"
        or progress.get("evaluation") is not None
        or (progress.get("artifact") or {}).get("kind") != "causal-lm"
    ):
        return {}
    state = recovery.get("state")
    if state == "graded":
        child = recovery.get("evaluation_run_id")
        score = recheck_fields(run["id"], child, recovery.get("recheck_score"))
        if not score:
            return {}
        return {
            "state": state,
            "evaluation_run_id": child,
            **score,
            "check_result": {
                "tool": "training_status",
                "arguments": {"run_id": child, "compute_target": target},
            },
        }
    if state in ("review_evaluation", "review_retry") and not (
        "evaluation_run_id" in recovery or "recheck_score" in recovery
    ):
        return {
            "state": state,
            "review_model": {
                "tool": "model_status",
                "arguments": {"run_id": run["id"], "compute_target": target},
            },
        }
    return {}


def status(run, compare_to=None):
    progress = run["progress"]
    retry = progress.get("capacity_retry")
    if retry is not None:
        retry = retry_status.validate_python(retry).model_dump()
    traffic = run.get("inference_cost", {}).get("traffic")
    return {
        **summary(run),
        **workflow_fields(run, compare_to),
        **({"capacity_retry": retry} if retry else {}),
        **fields(run, "compute compute_estimates idle_seconds"),
        **(
            {
                "inference_cost": {
                    "traffic": TrafficCost.model_validate(traffic).model_dump(exclude_none=True)
                }
            }
            if traffic
            else {}
        ),
        **(
            {
                "customer_compute": CustomerCompute.model_validate(
                    run["customer_compute"]
                ).model_dump()
            }
            if "customer_compute" in run
            else {}
        ),
        **fields(
            progress,
            "artifact lease_expires_at provider_status endpoint_startup_ms training_metrics reason",
        ),
        "endpoint": fields(progress.get("endpoint", {}), "model max_concurrency"),
        "evaluation": evaluation_fields(progress.get("evaluation") or {}, timings=True),
    }


async def start_training(op, args):
    """May spend money. Require human approval of the exact quote and combined USD hold first."""
    quote = op.approve("training", args)
    fresh = await prepare(op, quote["options"])
    if fresh["approval_digest"] != args.approval_digest:
        raise Problem("Quote changed. Review a new quote before approving.")
    result = await op.request(
        "managed-runs",
        quote["request"],
        profile_sha256=quote.get("compute", {}).get("profile_sha256"),
        workflow_sha256=quote.get("workflow", {}).get("version_sha256"),
    )
    if UUID(result["id"]) != args.run_id:
        raise Problem("Training receipt mismatch.")
    return status(result)


async def training_status(op, args):
    """Read progress, costs and release checks. Use include_steps to list private SFT saves.
    On GPU capacity failure, follow checkpoint_recovery.check_result for a separate grade or
    review_model for saved weights before proposing another run. These are read-only calls.
    The original run remains ungraded. A separate score never grants serving permission.
    For a preapproved AWS capacity retry, check capacity_retry.run_id for the separate session.
    After cleanup, inference_cost.traffic reports the full session per million delivered
    input + output tokens when priced. Unpriced sessions report usage only. Request-only
    estimates count overlapping time once.
    Only the recorded basis reflects a reconciled charge. Do not add the estimates.
    Admins can set verify_aws_usage to recheck a finished, held SageMaker training job.
    This checks billable seconds and cleanup only. stopped_pending reports only time
    waiting for a GPU. Never infer zero cost. No hold release or invoice confirmation.
    If present, synthetic_test_rows lists one-based test positions before batching.
    Keep incorrect answers separate from errors. Missing positions are not a passing score.
    Set case_start=1 for a page of up to 50 synthetic results in original test order.
    Use evaluation_cases.next_case for the next page. Rows in a batch share latency.
    estimated_call_usd divides one timed call among its rows and excludes startup and idle time.
    Set include_step_storage for the total count and bytes from all private save receipts.
    Use before_step for older saves or verify_step with the exact step and review_sha256
    from a listing to check its files. Verification cannot start a worker or spend funds.
    File verification and cleanup previews require an operator or admin.
    For a cleanup preview, send preview_step_cleanup alone with saved_before (YYYY-MM-DD
    exclusive UTC), optional keep_latest (default 1) and keep_steps. To page, repeat the
    selection with review_sha256 and next_before as before_step. No files are deleted.
    """
    preview = args.preview_step_cleanup
    if preview and (
        args.include_steps
        or args.include_step_storage
        or args.before_step is not None
        or args.verify_step
        or args.verify_aws_usage
        or args.case_start
        or args.compare_to
    ):
        raise Problem("Preview private saves separately from other training checks.")
    prior = args.compare_to
    params = {"compare_to": str(prior)} if prior else {}
    if args.case_start is not None:
        params["include_cases"] = "true"
    suffix = "?" + urlencode(params) if params else ""
    run = await op.request(f"managed-runs/{args.run_id}" + suffix)
    if UUID(run["id"]) != args.run_id:
        raise Problem("Unexpected training run. Check the workspace and run ID.")
    result = status(run, prior)
    if run.get("checkpoint_recovery") and (recovery := _checkpoint_recovery(run, op.target)):
        result["checkpoint_recovery"] = recovery
    if args.case_start is not None:
        result["evaluation_cases"] = case_page(run, args.case_start)
    if args.verify_aws_usage:
        check = MeterRequest(revision=run["revision"])
        meter = TypeAdapter(TrainingMeter | PendingStop).validate_python(
            await op.request(
                f"managed-runs/{args.run_id}/training-meter/verify", check.model_dump()
            )
        )
        if meter.run_id != args.run_id.hex or meter.revision != check.revision:
            raise Problem("Training usage does not match the requested run and revision.")
        result["training_meter"] = meter.model_dump(mode="json")
    if run.get("private_steps") is True:
        result["private_steps"] = True
    root = f"managed-runs/{args.run_id}/training-steps"
    if preview:
        review = StepCleanupPreview.model_validate(
            await op.request(root + "/cleanup-preview", preview.model_dump(mode="json"))
        )
        if review.run_id != args.run_id.hex or review.request != preview:
            raise Problem("The cleanup preview differs from your selection.")
        result["step_cleanup_preview"] = review.model_dump(mode="json")
    if args.include_steps or args.include_step_storage or args.before_step is not None:
        query = {}
        if args.before_step is not None:
            query["before"] = str(args.before_step)
        if args.include_step_storage:
            query["include_storage"] = "true"
        page = StepPage.model_validate(
            await op.request(root + ("?" + urlencode(query) if query else ""))
        )
        if page.run_id != args.run_id.hex:
            raise Problem("Training steps do not match this run.")
        if args.include_step_storage:
            storage = page.storage
            records = len(page.items)
            size = sum(item.bytes for item in page.items)
            if (
                storage is None
                or storage.count >= page.max_steps
                or storage.count < records
                or storage.bytes < size + (storage.count - records)
                or (storage.count == records and storage.bytes != size)
                or (page.next_before is not None and storage.count == records)
                or (
                    args.before_step is None
                    and page.next_before is None
                    and storage.count != records
                )
            ):
                raise Problem("Could not verify the private save total. Refresh the training run.")
        result["training_steps"] = page.model_dump(mode="json", exclude_unset=True)
    if args.verify_step is not None:
        selection = args.verify_step
        checked = CheckedStep.model_validate(
            await op.request(root + "/verify", selection.model_dump(mode="json"))
        )
        if (
            checked.run_id != args.run_id.hex
            or checked.step != selection.step
            or checked.review_sha256 != selection.review_sha256
            or checked.compute_reserved is not False
        ):
            raise Problem("The verified step differs from the selection.")
        result["verified_step"] = checked.model_dump(mode="json")
    return result


async def stop_training(op, args):
    """Request a managed job stop. This can interrupt training or disable a serving endpoint.
    Stopping the original also stops its automatic capacity retry, if present.
    Require explicit approval of this run ID and workspace. Poll training_status for cleanup.
    """
    args.check(op)
    return status(await op.request(f"managed-runs/{args.run_id}/stop", {}))
