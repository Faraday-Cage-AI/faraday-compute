"""Versioned managed run plans. Matching inputs alone never authorize reuse or spending."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from . import archive_budget, workspace_budget
from .inference_budget import dollars
from .managed_orders import shipment_check
from .managed_store import TERMINAL
from .source_data import encode, sha
from .store import Conflict

STAGES = ("data", "training", "evaluation", "deployment", "budget")


def budget_version(budget, limits, training_seconds, serving_seconds, *, gpu_rates=None):
    # The rate sheet lives outside the profile. A new sheet can reorder both
    # GPU pools without changing the maximum hold or any training inputs.
    terms = (budget["digest"], limits, training_seconds, serving_seconds)
    return _digest(*terms, gpu_rates) if gpu_rates else _digest(*terms)


def _digest(*inputs):
    return sha(encode(["managed-workflow-v1", *inputs]))


@lru_cache
def _code(*names):
    return {name: sha(Path(__file__).with_name(name).read_bytes()) for name in names}


def harness(settings, method, orders):
    if method == "reward":
        return "reward", None
    if method in {"sft_env", "grpo_env"}:
        from .harbor_rollouts import execution_contract

        contract = execution_contract(settings)
        return "harbor", _digest(contract, _code("managed_harbor.py", "environment_runtime.py"))
    sources = ["evaluator.py"]
    if orders:
        sources.extend(["managed_orders.py", "order_practice.py"])
    return "text", _digest(_code(*sources))


def review_split(runs, source, config, *, expand=False):
    if config["recipe"]["method"] == "reward":
        return None, None
    held_out = runs.files.held_out({"source": source, "request": config})
    check = shipment_check(runs, source, config, expand=expand, held_out=held_out)
    if config["recipe"].get("order_balance"):
        from .managed_balance import review_balance

        review_balance(runs, source, config, check, held_out)
    return held_out[1], check


def workflow(
    runs, request, model, source, budget, reward, check, test_sha, *, db, parent=None, link=None
):
    """Pin the expanded request before admission. Exclude run labels and live balances."""
    if request.weights_from and test_sha != request.weights_from.test_sha256:
        raise Conflict("The held-out file changed since this checkpoint was evaluated")
    method = request.recipe.method
    engine, harness_sha = harness(runs.settings, method, check is not None)
    policy = method != "reward"
    count = request.serving_requests if policy else 0
    config = request.model_dump(mode="json")
    compute = runs.profile.compute
    samples = None
    if not link and request.recipe.sample_every_steps:
        from .development_samples import selection

        if compute.gpu_count > 1:
            raise Conflict("Development samples need one training device")
        samples, _ = selection(runs.files, source, config["recipe"])
    saved_digest = link and (link.get("artifact_sha256") or link["archive_sha256"])
    stages = {"data": _digest(source)}
    if link and link.get("evaluation_only") == "base":
        stages["training"] = _digest("untuned", model.sha256)
    elif link:
        # The active worker image may have changed since training. A restart is
        # bound to the original artifact, never a reconstruction of that recipe.
        stages["training"] = (
            parent.get("workflow", {})
            .get("stages", {})
            .get("training", _digest("saved", saved_digest))
        )
    else:
        if request.reward_model and reward is None:
            reward = next(
                m.model_dump(mode="json")
                for m in runs.profile.models
                if m.name == request.reward_model
            )
        stages["training"] = _digest(
            stages["data"],
            model.sha256,
            config["recipe"],
            *([samples] if samples else []),
            *([config["weights_from"]] if request.weights_from else []),
            reward,
            request.feedback_origin,
            request.feedback_ref,
            compute.worker_image,
            compute.backend,
            request.instance_type,
            compute.aws.enable_thinking if compute.aws else None,
            harness_sha if engine == "harbor" else None,
        )
    if policy:
        stages["evaluation"] = _digest(
            stages["training"],
            test_sha,
            engine,
            harness_sha,
            config["evaluation"],
            check.minimum if check else None,
            runs.serving_digest,
            compute.aws.serving_image if compute.aws else compute.worker_image,
            *([link["matched_input_tokens"]] if link and "matched_input_tokens" in link else []),
        )
        if count:
            stages["deployment"] = _digest(
                stages["evaluation"],
                count,
                request.serving_seconds,
                saved_digest,
                link and {k: link.get(k) for k in ("idle_seconds", "ready_at", "l4_only")},
            )
    training = request.max_training_usd
    candidate = request.max_serving_usd
    inference = Decimal(budget["config"]["reserve_per_request_usd"]) * count
    limits = {
        "training": format(training, ".6f"),
        "evaluation_and_serving": format(candidate, ".6f"),
        "requests": format(inference, ".6f"),
        "combined": format(training + candidate + inference, ".6f"),
    }
    if not link:
        size = archive_budget.ceiling(runs.profile, method)
        if amount := workspace_budget.archive_allowance(db, size):
            limits["archive"] = dollars(amount)
            limits["combined"] = format(
                training + candidate + inference + Decimal(limits["archive"]), ".6f"
            )
    if request.capacity_retry_usd is not None:
        limits["capacity_retry"] = format(request.capacity_retry_usd, ".6f")
        limits["combined"] = format(Decimal(limits["combined"]) + request.capacity_retry_usd, ".6f")
    stages["budget"] = budget_version(
        budget,
        limits,
        request.training_timeout_seconds,
        request.serving_seconds,
        gpu_rates=runs.rates,
    )
    profile = runs.profile_sha256()
    return {
        "version_sha256": _digest(stages, profile),
        "stages": stages,
        **({"development_samples": samples} if samples else {}),
        "profile_sha256": profile,
        "model_sha256": model.sha256,
        "training_file_sha256": source["sha256"],
        "test_file_sha256": test_sha,
        "harness_sha256": harness_sha,
        "engine": engine,
        "raw_order_check": check is not None,
        "metric": request.evaluation.metric if policy else None,
        "minimum": check.minimum if check else request.evaluation.min_score if policy else None,
        "limits_usd": limits,
        "serving_requests": count,
    }


def check_version(reviewed, plan):
    if reviewed is not None and reviewed != (plan or {}).get("version_sha256"):
        raise Conflict(
            "The workflow changed. Review the data, model, checks, GPU prices and budget again."
        )


def compare(plan, previous):
    old = previous.get("workflow")
    if not old or not plan:
        raise Conflict("Both runs need a saved workflow version to compare settings")
    return {
        "run_id": previous["id"],
        "version_sha256": old["version_sha256"],
        "profile_changed": plan["profile_sha256"] != old["profile_sha256"],
        "changed": [s for s in STAGES if old["stages"].get(s) != plan["stages"].get(s)],
    }


def next_action(run):
    phase = run["phase"]
    if phase == "attention":
        return "inspect_operation"
    if phase == "stopping" or (run["stop_requested"] and phase not in TERMINAL):
        return "wait_for_cleanup"
    if phase == "evaluation_failed":
        return "review_failed_check"
    if phase == "failed":
        if run["result"].get("capacity_retry", {}).get("run_id"):
            return "open_capacity_retry"
        return "inspect_failure"
    if phase == "artifact_ready":
        return "review_reward_model"
    if phase == "stopped":
        if run.get("serving_from", {}).get("evaluation_only"):
            return "compare_evaluations"
        if run["result"].get("evaluation", {}).get("gate_passed") is True:
            return "review_serving_quote"
        return "review_stopped_run"
    if phase == "serving":
        return "monitor_session"
    return "monitor_run"
