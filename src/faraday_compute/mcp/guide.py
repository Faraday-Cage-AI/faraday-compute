"""Small, read-only entry point to the existing workspace tools."""

from typing import Literal
from uuid import UUID

from pydantic import Field, TypeAdapter

from ..compute_policy import CLOUD_REQUIRED, cloud_only
from ..learning_models import Contract, Digest
from ..managed_store import TERMINAL
from ..models import Slug
from . import benchmarks, data, local_lora, serving, training
from .operator import OperatorConflict, Page, Problem, fields


class Guide(Contract):
    goal: Literal[
        "auto", "sample", "train", "runs", "infer", "compare", "performance", "monitor", "budgets"
    ] = Field(
        default="auto",
        description="Auto resumes active work first. Sample needs no data or compute.",
    )
    dataset_id: Digest | None = Field(
        default=None,
        description="Choose a managed dataset for train or compare, or a Private Studio dataset.",
    )
    expected_profile_sha256: Digest | None = Field(
        default=None, description="Check the managed compute profile from Studio."
    )
    expected_dev_sha256: Digest | None = Field(
        default=None,
        description="Check the development split from Studio.",
    )
    expected_artifact_sha256: Digest | None = Field(
        default=None, description="Check the saved model artifact from Studio for inference."
    )
    run_id: UUID | None = Field(
        default=None, description="Exact run to inspect, or original training run for infer."
    )
    expected_tenant: Slug | None = Field(
        default=None, description="Optional tenant check for Studio handoffs."
    )
    expected_workspace: str | None = Field(
        default=None,
        pattern=r"^(home|ws-[0-9a-f]{16})$",
        description="Optional Studio workspace ID. Fails on mismatch, never switches workspace.",
    )


def sample():
    return (
        "Preview 60 synthetic examples",
        "Label each score at or above the minimum as pass. Review lower scores.",
        "data",
        [
            (
                "preview_synthetic",
                {
                    "task": "compare",
                    "left": "Score",
                    "right": "Minimum",
                    "yes": "pass",
                    "no": "review",
                    "count": 60,
                },
            )
        ],
    )


async def predict(op):
    page = await benchmarks.list_endpoints(op, Page(limit=50))
    enabled = [row for row in page["items"] if row["enabled"] is True]
    if page["next_offset"] is not None or len(enabled) != 1:
        return (
            "Choose an endpoint" if enabled or page["next_offset"] else "Add an endpoint in Studio",
            "Check the model, destination and budget before sending a prompt.",
            "inference",
            [("list_endpoints", {})],
        )
    only = enabled[0]
    if only.get("funding_limit") == "unavailable":
        return (
            "Check monthly usage",
            "Ask a workspace admin to verify usage in Budgets before requesting a quote.",
            "budgets",
            [("list_endpoints", {})],
        )
    if only.get("requests_remaining") == 0:
        return (
            "Review the endpoint limit",
            "This endpoint has no request slots left. Review its limits in Studio.",
            "inference",
            [("list_endpoints", {})],
        )
    scope = only.get("funding_limit")
    if (
        only.get("funded_requests") == 0
        and scope in {"workspace", "project"}
        and only["budget"].get("enabled") is not False
    ):
        return (
            f"Review the monthly {scope} budget",
            f"The {scope} balance cannot cover one request hold. "
            "Ask a workspace admin to review existing commitments and the next reset.",
            "budgets",
            [("list_budgets", {})],
        )
    if only.get("funded_requests") == 0 or only["budget"].get("enabled") is False:
        return (
            "Review the inference budget",
            "Check the shared allowance and monthly limits. A hold must fit before sending.",
            "inference",
            [("list_budgets", {})],
        )
    model = only["name"]
    return (
        "Check the enabled endpoint",
        "Check readiness first. The quote uses a synthetic prompt and sends no model request.",
        "inference",
        [
            ("endpoint_readiness", {"model": model}),
            (
                "quote_inference",
                {
                    "model": model,
                    "max_tokens": 16,
                    "prompts": [
                        "Score 12, minimum 15. Reply pass if the score qualifies, else review."
                    ],
                },
            ),
        ],
    )


async def local_trial(op, goal, dataset):
    """Read the operator's verified recipe. Never suggest a switch or spend by default."""
    source = {"dataset_id": dataset}
    status = ("local_lora_status", source)
    try:
        info = await local_lora.local_lora_status(op, local_lora.Source(**source))
    except OperatorConflict:
        return (
            "Check the saved dataset",
            "Check the labels, split and local training limits in Studio.",
            "data",
            [("check_dataset", source)],
        )
    if (info["attempt"] or {}).get("status") == "running":
        return "Follow local training", "Check the current phase and progress.", "data", [status]
    if not info["ready"]:
        return (
            "Check Private Studio",
            "Check the local MLX worker and cached model before training.",
            "data",
            [status],
        )
    if info.get("active_model"):
        detail = (
            "Use the active model ID and adapter digest with predict_local_lora after approval."
            if goal == "infer"
            else "Use evaluate_local_lora after approval to score a fresh labeled file."
        )
        if info.get("review", {}).get("alternative_id") and goal != "infer":
            detail += " Compare both versions with the review digest before switching."
        if goal == "train":
            detail = (
                "Check the active model, earlier examples and label names. "
                "Review a new quote_local_lora before approving any replacement."
            )
        return "Review the saved model", detail, "data", [status]
    if goal == "runs" or info.get("last_completed"):
        return "Check local training", "Review the last attempt and score.", "data", [status]
    detail = "Check label coverage and the exact quote. Start only after approval."
    if info.get("can_calculate_balance"):
        detail += " You can also preview training with order balance."
    return (
        "Preview Qwen3-4B LoRA on this Mac",
        detail,
        "data",
        [status, ("quote_local_lora", source)],
    )


async def private_dataset(op, goal, dataset):
    if cloud_only():
        return (
            "Check the saved dataset",
            CLOUD_REQUIRED,
            "data",
            [("check_dataset", {"dataset_id": dataset})],
        )
    return await local_trial(op, goal, dataset)


async def private_plan(op, goal, dataset):
    if goal == "sample":
        return sample()
    # Placement is a training constraint. Empty private workspaces can still
    # generate examples and check a saved split without requesting a worker.
    if cloud_only() and goal != "auto" and not (goal == "train" and dataset):
        return "Connect AWS training", CLOUD_REQUIRED, "training", [("workspace", {})]
    if dataset:
        return await private_dataset(op, goal, dataset)
    page = await data.workspace(op, Page(limit=50))
    datasets = [row["id"] for row in page["items"] if row.get("kind") == "datasets"]
    if (
        len(datasets) > 1
        or page["operator_truncated"]
        or page["next_offset"] is not None
        or page["integrity_errors"]
    ):
        return (
            "Choose a dataset",
            "Check the workspace and any errors. Pass one saved dataset_id to next_step.",
            "data",
            [("workspace", {})],
        )
    if not datasets:
        return sample()
    return await private_dataset(op, goal, datasets[0])


def setup_orders(catalog, datasets):
    """Match Studio's starter cases without using any customer records."""
    if (
        not catalog.get("customer_compute")
        or not isinstance(catalog.get("compute"), dict)
        or not catalog["compute"].get("profile_sha256")
        or catalog.get("synthetic_only") is not True
        or not catalog.get("project")
        or any(
            d.get("project") == catalog["project"] and d.get("evidence_kind") == "synthetic"
            for d in datasets
        )
    ):
        return None
    methods = {
        o["method"]
        for o in catalog.get("training_options", [])
        if isinstance(o, dict) and o.get("models") and o.get("method") in ("sft", "dpo", "reward")
    }
    if not methods:
        return None
    return (
        "preview_record_practice",
        {
            "task": "order_release",
            "seed": 42,
            "count": 60,
            "varied_wording": True,
            **({"pairs": True} if "sft" not in methods else {}),
            "profile_sha256": catalog["compute"]["profile_sha256"],
        },
    )


async def saved_plan(op, args, catalog):
    """Continue a Studio selection without choosing from a partial inventory."""
    training.require_profile(catalog, args.expected_profile_sha256)
    profile = catalog.get("compute", {}).get("profile_sha256")
    setup = catalog.get("customer_setup_only")
    if not profile or not catalog.get("project") or not (setup or catalog.get("available")):
        raise Problem("Connect managed compute for the dataset’s project in Training first.")

    # The operator checks the source eligibility, lineage, grouping and grader.
    # Bind the project to that same read rather than a cached workspace page.
    report = await data.check_dataset(op, data.Dataset(dataset_id=args.dataset_id))
    if (
        report.get("dataset_id") != args.dataset_id
        or report.get("split") != "dev"
        or report.get("model_requests") != 0
        or not report.get("dev_sha256")
        or (args.expected_dev_sha256 and report["dev_sha256"] != args.expected_dev_sha256)
    ):
        raise Problem("The development split changed. Reopen the dataset in Studio.")
    if not report.get("project"):
        raise Problem("Update the operator to verify this dataset’s project.")
    if report["project"] != catalog["project"]:
        raise Problem("Check the original dataset project and selected compute target in Studio.")
    selected = fields(report, "dataset_id project counts metric dev_sha256 split evidence_kind")
    selected["profile_sha256"] = profile
    if args.goal == "compare":
        return selected, (
            "Review this dataset’s benchmarks",
            "Check each page. Compare only scores with the same nonempty comparison_group. "
            "Keep training_scores separate. Check settings with compare_models before ranking. "
            "To estimate a new comparison without saving "
            "a copy, use plan_benchmark with dataset_id and names from list_endpoints.",
            "evals",
            [
                (
                    "list_runs",
                    {
                        "kind": "benchmark",
                        "dataset_id": args.dataset_id,
                        "include_checkpoints": True,
                    },
                )
            ],
        )

    if report.get("evidence_kind") != "synthetic" and (
        report.get("evidence_kind") != "customer"
        or catalog.get("synthetic_only") is not False
        or catalog.get("customer_uploads") is not True
    ):
        raise Problem("This compute profile does not allow training on these examples.")
    if setup:
        return selected, (
            "Verify customer compute",
            "The development split passed. Jobs are off. Verify the connection, then repeat "
            "this request after the operator enables jobs.",
            "training",
            [
                ("training_catalog", {}),
                ("verify_compute_connection", {"profile_sha256": profile}),
            ],
        )
    if training.budget_issue(catalog):
        return selected, (
            "Check the inference budget",
            "Review the inference budget in Studio, then repeat this request for the same dataset.",
            "budgets",
            [("training_catalog", {})],
        )
    return selected, (
        "Preview training for this dataset",
        "The development split passed. Review the account, recommended model, GPU and "
        "maximum hold. This preview uses the operator defaults.",
        "training",
        [
            ("training_catalog", {}),
            (
                "quote_training",
                {
                    "dataset": args.dataset_id,
                    "method": "auto",
                    "name": "first-run",
                    "inspect_only": True,
                    "expected_profile_sha256": profile,
                },
            ),
        ],
    )


async def prepare(op, goal):
    page = await data.workspace(op, Page(limit=50))
    datasets = [row for row in page["items"] if row.get("kind") == "datasets"]
    environments = [row for row in page["items"] if "eligibility" in row]
    # A partial inventory must never silently choose a dataset or environment.
    if page["operator_truncated"] or page["next_offset"] is not None or page["integrity_errors"]:
        return (
            "Review the workspace inventory",
            "The list is incomplete. Check each page and any errors before choosing data.",
            "data",
            [("workspace", {})],
        )
    if environments and (goal == "compare" or (not datasets and goal == "auto")):
        if len(environments) != 1:
            return (
                "Choose an evaluation environment",
                "Use the same development tasks for all models.",
                "environments",
                [("workspace", {})],
            )
        env = environments[0]
        calls = [("environment_status", {"environment_id": env["id"]})]
        if env["eligibility"].get("usable") is not True:
            return (
                "Check the environment source",
                "Review its eligibility before running a comparison.",
                "environments",
                calls,
            )
        return (
            "Compare on held-out tasks",
            "Choose up to four endpoints, then use plan_benchmark on the dev split to check cost.",
            "evals",
            [*calls, ("list_endpoints", {})],
        )
    catalog = None
    if goal == "train" or (goal != "compare" and len(datasets) == 1):
        catalog = await training.training_catalog(op, None)
        orders = setup_orders(catalog, datasets)
        if catalog.get("customer_setup_only"):
            detail = (
                "Training and serving are off. Check the account and model files in Training "
                "before the operator enables jobs."
            )
            if (catalog.get("customer_compute") or {}).get("provider") == "aws":
                detail += " Add gpu_quotas=true to the connection check for SageMaker limits."
            if orders:
                detail += (
                    " Preview 60 synthetic examples. Review all groups and the destination "
                    "before approving storage and an evaluation copy."
                )
            return (
                "Verify customer compute",
                detail,
                "training",
                [
                    ("training_catalog", {}),
                    (
                        "verify_compute_connection",
                        {"profile_sha256": catalog["compute"]["profile_sha256"]},
                    ),
                    *([orders] if orders else []),
                ],
            )
        if orders and catalog.get("available") and goal == "train" and not environments:
            return (
                "Review synthetic orders",
                "This profile accepts synthetic data only. Check all 15 groups and the "
                "destination before approving storage.",
                "training",
                [("training_catalog", {}), orders],
            )
        if training.budget_issue(catalog):
            return (
                "Check the inference budget",
                "Review this compute profile’s inference budget in Studio before training.",
                "budgets",
                [("training_catalog", {})],
            )
    if not datasets:
        if goal == "train" and environments:
            return (
                "Choose a workflow",
                "Check the environment and supported training methods.",
                "environments",
                [("workspace", {}), ("training_catalog", {})],
            )
        return sample()
    if len(datasets) > 1:
        return (
            "Choose a dataset",
            "Pass one dataset_id to next_step with goal train or compare on managed compute. "
            "Use check_dataset to inspect just the development split.",
            "data",
            [("workspace", {})],
        )
    dataset = datasets[0]["id"]
    check = ("check_dataset", {"dataset_id": dataset})
    if goal == "compare":
        return (
            "Check the development split",
            "Review the grader before approving a retained evaluation copy.",
            "data",
            [check],
        )
    if catalog.get("local_dataset_lora") is True and catalog["available"] is False:
        return await local_trial(op, goal, dataset)
    if catalog["available"] is not True or not catalog.get("project"):
        if cloud_only() or catalog.get("reason") == CLOUD_REQUIRED:
            return (
                "Connect AWS training",
                CLOUD_REQUIRED,
                "training",
                [check, ("training_catalog", {})],
            )
        return (
            "Check your dataset",
            "Managed training is unavailable. Check the split, then review any cpu_trial "
            "offer before approving train_cpu_trial. Use preview_cpu_revision for independent "
            "corrections, then approve the exact preview before save_cpu_revision.",
            "data",
            [check, ("training_catalog", {})],
        )
    if datasets[0].get("project") and datasets[0]["project"] != catalog.get("project"):
        return (
            "Choose training data",
            "The saved dataset belongs to another project. Check the training project first. "
            "For customer compute, select the original project in Training > Bring your "
            "own compute before connecting the operator. Recheck the same dataset ID.",
            "data",
            [("training_catalog", {}), ("workspace", {})],
        )
    return (
        "Check data and preview LoRA training",
        "Review the split, saved_model and host_limit. Only request a fresh quote without "
        "inspect_only when both the workspace and host allow the full hold.",
        "training",
        [
            check,
            (
                "quote_training",
                {"dataset": dataset, "method": "auto", "name": "first-run", "inspect_only": True},
            ),
        ],
    )


def _private_evaluation(info, catalog, args, pin):
    """Recover only the original synthetic holdout. A private grade never enables inference."""
    source = info.get("source") or {}
    if (
        info.get("phase") != "failed"
        or info.get("kind") != "causal-lm"
        or info.get("method") != "sft"
        or info.get("serving_from")
        or info.get("evaluation")
        or source.get("kind") != "datasets"
        or source.get("evidence_kind") != "synthetic"
        or catalog.get("execution") != "aws-sagemaker"
        or "customer_compute" in catalog
        or catalog.get("customer_setup_only")
    ):
        return None
    session = info["serving"]
    active = info.get("serving_session")
    child = info.get("evaluation_run_id")
    test = info.get("first_evaluation")
    if active or session.get("session_id"):
        if not active or UUID(active) == args.run_id or child:
            return None
        # The operator keeps the verified child link during cleanup, after
        # removing the active GPU details. Only suggest a status read.
        if not session.get("session_id"):
            return inspect_run(UUID(active))
        if active != session["session_id"] or session.get("evaluation_only") != "checkpoint":
            return None
        return inspect_run(UUID(active))
    if child:
        if test or UUID(child) == args.run_id:
            return None
        return (
            "Review the private evaluation",
            "Check the separate evaluation run. Its score cannot enable customer traffic.",
            "training",
            [("training_status", {"run_id": str(UUID(child))})],
        )
    if (
        not test
        or catalog.get("available") is not True
        or (catalog.get("evaluation_only") or {}).get("checkpoint") is not True
        or training.budget_issue(catalog)
    ):
        return None
    count, limit = test.get("held_out"), test.get("max_samples")
    seconds = (catalog.get("time_limits") or {}).get("serving_seconds")
    if (
        type(count) is not int
        or type(limit) is not int
        or min(count, limit) < 1
        or min(count, limit) > 1000
        or type(seconds) is not int
        or not 1 <= seconds <= 86400
        or test.get("metric") != "exact_match"
        or type(test.get("min_score")) not in (int, float)
        or not 0 <= test["min_score"] <= 1
    ):
        raise Problem("Check the saved test and compute limits in Studio.")
    TypeAdapter(Digest).validate_python(test.get("test_sha256"))
    inputs = serving.Recheck(
        run_id=args.run_id,
        target="checkpoint",
        serving_seconds=min(900, seconds),
        expected_profile_sha256=pin,
    )
    return (
        "Evaluate the saved checkpoint",
        f"Review the cost for {min(count, limit)} held-out cases. Reuse the saved weights "
        "without retraining. This test keeps customer traffic off.",
        "models",
        [("quote_recheck", inputs.model_dump(mode="json", exclude_none=True))],
    )


async def saved_inference(op, args):
    """Inspect only the selected training export. Never fall back to another endpoint."""
    catalog = await training.training_catalog(op, None)
    training.require_profile(catalog, args.expected_profile_sha256)
    compute = catalog.get("compute") or {}
    pin = compute.get("profile_sha256")
    if not pin or not compute.get("serve_saved"):
        raise Problem("Connect a compute profile that can serve saved models in Studio.")
    info = await serving.model_status(op, training.Run(run_id=args.run_id))
    if info["access"].get("allowed") is not True:
        raise Problem("Check source permissions for this checkpoint in Studio.")
    artifact = info.get("artifact_sha256")
    if not artifact or (
        args.expected_artifact_sha256 and args.expected_artifact_sha256 != artifact
    ):
        raise Problem("Saved weights changed. Reopen the model in Studio.")
    reviewed = {
        "run_id": str(args.run_id),
        "profile_sha256": pin,
        "artifact_sha256": TypeAdapter(Digest).validate_python(artifact),
        **fields(catalog, "customer_compute execution"),
    }
    if recovery := _private_evaluation(info, catalog, args, pin):
        return reviewed, recovery
    if (
        info.get("kind") != "causal-lm"
        or info.get("phase") not in {"stopped", "serving"}
        or info.get("serving_from")
        or info["evaluation"].get("gate_passed") is not True
    ):
        raise Problem("Choose a stopped or serving training run with a passing evaluation.")
    if catalog.get("customer_setup_only"):
        return reviewed, (
            "Verify customer compute",
            "Jobs are off. Verify the connection and return after activation.",
            "training",
            [("verify_compute_connection", {"profile_sha256": pin})],
        )
    if catalog.get("available") is not True:
        raise Problem("The compute operator is unavailable. Check the connection in Studio.")
    # Even a paused budget can leave a billable session to inspect and stop.
    if training.budget_issue(catalog) and not info["serving"].get("session_id"):
        return reviewed, (
            "Check the inference budget",
            "Review this account’s budget in Studio before quoting inference.",
            "budgets",
            [("training_catalog", {})],
        )
    seconds = catalog.get("time_limits", {}).get("serving_seconds")
    if type(seconds) is not int or not 1 <= seconds <= 86400:
        raise Problem("Check the operator’s serving time limit in Studio.")
    seconds = min(seconds, 900)
    preview = catalog.get("serving_preview_seconds")
    startup = info.get("original_startup_ms") or 0
    if (
        preview
        and preview * 1000 > startup
        and not info["serving"].get("session_id")
        and not info.get("serving_session")
    ):
        seconds = preview
        reviewed["suggested_seconds"] = seconds
    return reviewed, (
        "Check inference for this model",
        "Show the existing GPU session and remaining allowance, or the cost limit "
        "for a new session with one request. A hold is not a charge."
        + (
            f" Suggested {seconds} seconds based on the compute balance, including startup."
            if "suggested_seconds" in reviewed
            else ""
        ),
        "models",
        [
            (
                "quote_serving",
                {
                    "run_id": str(args.run_id),
                    "serving_seconds": seconds,
                    "serving_requests": 1,
                    "expected_artifact_sha256": artifact,
                    "expected_profile_sha256": pin,
                    "inspect_only": True,
                },
            ),
        ],
    )


def inspect_run(identifier):
    return (
        "Check this run",
        "Report the phase, evaluation score and required score, errors and serving status. "
        "Follow any saved checkpoint recheck separately before suggesting another run.",
        "training",
        [("training_status", {"run_id": str(identifier)})],
    )


async def plan(op, goal):
    if goal == "sample":
        return sample()
    if goal == "budgets":
        return (
            "Check the monthly budget",
            "Show the cap, recorded spend, holds, storage reserve, balance and next reset. "
            "Report project and shared limits separately. Only an admin can edit the monthly cap.",
            "budgets",
            [("list_budgets", {})],
        )
    if goal == "infer":
        return await predict(op)
    if goal == "monitor":
        page = await benchmarks.list_endpoints(op, Page(limit=2))
        if not page["items"]:
            return (
                "Try answer checks",
                "Inspect synthetic replies without starting a model.",
                "inference",
                [("try_answer_checks", {})],
            )
        if len(page["items"]) != 1 or page["next_offset"] is not None:
            return (
                "Choose an endpoint",
                "Use monitor_inference with one listed name.",
                "inference",
                [("list_endpoints", {})],
            )
        return (
            "Review endpoint quality",
            "Check recurring mistakes and coverage. For practice_tasks, offer "
            "preview_record_practice with a fresh seed. Preview checks before saving.",
            "inference",
            [("monitor_inference", {"model": page["items"][0]["name"]})],
        )
    if goal == "performance":
        if op.workspace == "home":
            return (
                "Inspect inference benchmarks",
                "Review recorded accuracy, latency and serving costs by model.",
                "inference",
                [("compare_inference_runs", {})],
            )
        return (
            "Inspect workspace comparisons",
            "Open a report with benchmark_status to check results.",
            "evals",
            [("list_runs", {"kind": "benchmark"})],
        )
    if goal in {"auto", "runs"}:
        history = await benchmarks.list_runs(op, benchmarks.History(kind="training", limit=50))
        active = [row for row in history["items"] if row["phase"] not in TERMINAL]
        if len(active) == 1 and history["next_offset"] is None:
            return (
                "Follow the active run",
                "Check progress and evaluation before starting another run.",
                "training",
                [("training_status", {"run_id": active[0]["id"]})],
            )
        if history["next_offset"] is None and len(history["items"]) == 1:
            only = history["items"][0]
            if goal == "runs" or only["phase"] == "evaluation_failed":
                return inspect_run(only["id"])
        if goal == "runs" and not history["items"] and history["next_offset"] is None:
            return (
                "No training runs yet",
                "Preview a dataset and review the training estimate before starting a run.",
                "training",
                [("workspace", {})],
            )
        if active or history["next_offset"] is not None or (history["items"] and goal == "runs"):
            return (
                "Review training runs",
                "Choose a run ID to inspect with training_status.",
                "training",
                [("list_runs", {"kind": "training"})],
            )
    return await prepare(op, goal)


async def next_step(op, args):
    """Start here. Get the next safe tool calls for this workspace, in order.
    No writes, reservations or model requests. Use goal to change tasks.
    Pass dataset_id with train or compare for a saved managed dataset. For inference
    on a saved checkpoint, pass infer and the original run_id. Keep every expected_*
    field from Studio. Stop if the operator, weights or split changed.
    """
    if args.expected_workspace is not None and args.expected_workspace != op.workspace:
        raise Problem("Workspace mismatch. Check FARADAY_WORKSPACE and reconnect.")
    if args.expected_tenant is not None and args.expected_tenant != op.tenant:
        raise Problem("Tenant mismatch. Check the Studio instance and compute target.")
    if args.goal == "budgets" and (args.dataset_id or op.private_studio):
        raise Problem("Use the workspace MCP server without a dataset ID to review budgets.")
    selected = None
    checkpoint = None
    inference = args.goal == "infer" and args.run_id is not None
    if args.expected_artifact_sha256 and not inference:
        raise Problem("Use infer with the original training run ID to check saved weights.")
    pinned = args.expected_profile_sha256 is not None or args.expected_dev_sha256 is not None
    managed = args.dataset_id and args.goal in {"train", "compare"} and not op.private_studio
    if inference:
        if op.private_studio or args.dataset_id or args.expected_dev_sha256:
            raise Problem("Use a managed training run ID by itself for saved model inference.")
        checkpoint, (title, detail, page, calls) = await saved_inference(op, args)
    elif pinned and not managed:
        raise Problem("Use a managed dataset ID with train or compare to check a Studio selection.")
    elif managed and not args.run_id:
        catalog = await training.training_catalog(op, None)
        if catalog.get("local_dataset_lora") is True and not pinned:
            title, detail, page, calls = await private_plan(op, args.goal, args.dataset_id)
        else:
            selected, (title, detail, page, calls) = await saved_plan(op, args, catalog)
    elif args.dataset_id or op.private_studio:
        if args.goal in {"monitor", "performance"}:
            raise Problem("Choose compare or infer for a saved Private Studio model.")
        if args.run_id or (args.dataset_id and args.goal == "sample"):
            raise Problem("For Private Studio use a saved dataset ID or choose sample.")
        if not op.private_studio:
            catalog = await training.training_catalog(op, None)
            if catalog.get("local_dataset_lora") is not True:
                raise Problem("Choose a Private Studio connection for a local dataset.")
        title, detail, page, calls = await private_plan(op, args.goal, args.dataset_id)
    elif args.run_id is not None:
        if args.goal != "runs":
            raise Problem("Choose the runs task to check a specific run.")
        title, detail, page, calls = inspect_run(args.run_id)
    else:
        title, detail, page, calls = await plan(op, args.goal)
    return {
        **({"dataset_check": selected} if selected else {}),
        **({"model_check": checkpoint} if checkpoint else {}),
        "title": title,
        "detail": detail,
        "studio_path": op.studio_path(page),
        "calls": [
            {"tool": name, "arguments": {**inputs, "compute_target": op.target}}
            for name, inputs in calls
        ],
        "per_action_hold_usd": str(op.max_hold) if op.max_hold is not None else None,
        "starts_enabled": bool(op.max_hold),
        "reserved": False,
        "model_requests": 0,
    }
