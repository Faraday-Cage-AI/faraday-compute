"""Use a verified merged export as the starting snapshot of a fresh managed SFT run."""

from .managed_models import ManagedRunCreate, StartingWeights
from .managed_orders import shipment_check
from .store import Conflict
from .training_artifact import TrainingBinding, verify_receipt


def registered_model(run):
    """Resolve the original catalog identity, even after several rounds of SFT."""
    start = run["request"].get("weights_from")
    if start is None:
        return run["model"]
    if run["model"]["sha256"] != start["model_sha256"]:
        raise Conflict("The training input differs from the selected checkpoint")
    return {**run["model"], "sha256": start["catalog_sha256"]}


def approved_export(runs, parent, db):
    """Apply the same gates when re-serving weights and when using them to train."""
    result, request = parent["result"], parent["request"]
    if (
        "serving_from" in parent
        or parent["phase"] != "stopped"
        or not result.get("cleanup_complete")
        or result.get("artifact", {}).get("kind") != "causal-lm"
        or result.get("evaluation", {}).get("gate_passed") is not True
    ):
        raise Conflict("Choose a stopped training run with a passing evaluation")
    original = runs.artifact_access(parent, db=db)
    if check := shipment_check(runs, parent["source"], request):
        check.require_policy()
        if not check.passes(result["evaluation"]):
            raise Conflict("The saved model needs a passing raw order safety check")
    profile = runs.profile
    aws, previous = profile.compute.aws, original.compute.aws
    # Reopening a model must preserve the full payer and volume identity.
    # Two accounts can have identical suffixes in Studio.
    if profile.customer_cluster:
        same_target = original.customer_cluster and all(
            getattr(profile.compute, k) == getattr(original.compute, k)
            for k in ("context", "namespace", "volume_claim", "inference_pool")
        )
    else:
        same_target = (
            aws
            and previous
            and all(
                getattr(aws, k) == getattr(previous, k)
                for k in ("account_id", "region", "bucket", "prefix", "enable_thinking")
            )
        )
    if (
        not same_target
        or profile.customer_cloud != original.customer_cloud
        or profile.project != original.project
        or profile.compute.shared_root != original.compute.shared_root
        or registered_model(parent) not in [m.model_dump(mode="json") for m in profile.models]
    ):
        raise Conflict("The current workspace cannot serve these saved weights")
    runs.require_source_policy(parent["source"], request["recipe"]["method"])
    return previous, check


def _identity(parent):
    result = parent["result"]
    if (
        parent["request"]["recipe"]["method"] != "sft"
        or not result.get("evaluation", {}).get("dataset_sha256")
        or result.get("artifact", {}).get("kind") != "causal-lm"
        or "serving_from" in parent
    ):
        raise Conflict("Choose a saved SFT model with a held-out evaluation")
    return StartingWeights(
        run_id=parent["id"],
        catalog_sha256=registered_model(parent)["sha256"],
        artifact_sha256=result["artifact"]["sha256"],
        model_sha256=result["artifact"]["model_sha256"],
        test_sha256=result["evaluation"]["dataset_sha256"],
    )


def expand_weights(runs, options, db):
    """Keep the source, recipe defaults and evaluation. Start with zero requests."""
    parent = runs.journal.get(options.start_from.hex, db)
    previous = ManagedRunCreate.model_validate(parent["request"])
    if (
        previous.source.id != options.dataset
        or (options.order_balance and previous.recipe.order_balance != "v1")
        or (options.model and options.model != previous.model)
        or ("metric" in options.model_fields_set and options.metric != previous.evaluation.metric)
    ):
        raise Conflict("Keep the selected checkpoint's dataset, base model and evaluation")
    aws = runs.profile.compute.aws
    if not aws:
        raise Conflict("Starting from weights requires managed SageMaker training")
    training, serving = min(900, aws.max_training_seconds), min(900, aws.max_serving_seconds)
    limits = runs._amounts(training, serving, instance=options.instance_type)
    changes = options.model_dump(
        include={"max_steps", "lora_rank", "batch_size", "gradient_accumulation_steps"},
        exclude_unset=True,
    )
    return ManagedRunCreate(
        id=options.id,
        name=options.name,
        weights_from=_identity(parent),
        source=previous.source,
        model=previous.model,
        instance_type=options.instance_type,
        recipe={
            **previous.recipe.model_dump(),
            **changes,
            "sample_every_steps": options.sample_every_steps,
        },
        evaluation=previous.evaluation,
        training_timeout_seconds=training,
        serving_seconds=serving,
        serving_requests=0,
        max_training_usd=limits["training"],
        max_serving_usd=limits["serving"],
    )


def training_snapshot(runs, db, request, source, model, *, serving):
    start = request.weights_from
    parent = runs.journal.get(start.run_id, db)
    approved_export(runs, parent, db)
    if (
        start != _identity(parent)
        or parent["request"]["recipe"].get("order_balance") != request.recipe.order_balance
        or parent["source"] != source
        or parent["request"]["evaluation"] != request.evaluation.model_dump(mode="json")
        or registered_model(parent) != model.model_dump(mode="json")
        or request.id.hex == parent["id"]
    ):
        raise Conflict("The starting weights, source or evaluation changed. Review a fresh run.")
    binding = TrainingBinding.model_validate(parent["result"]["training_input"]["binding"])
    if (
        binding.run_id != start.run_id
        or binding.tenant != parent["tenant"]
        or binding.dataset_sha256 != source["sha256"]
        or binding.base_model_sha256 != parent["model"]["sha256"]
        or binding.method != "sft"
    ):
        raise Conflict("Training receipt no longer matches the selected model")
    if not serving:
        # A quote reads the bounded receipt, never gigabytes of weights under a DB lock.
        # The isolated staging path hashes all model files before any GPU can start.
        try:
            receipt = verify_receipt(
                runs.files.folder(start.run_id) / "output", binding, start.artifact_sha256
            )
            if receipt["model"]["sha256"] != start.model_sha256:
                raise ValueError()
        except (KeyError, OSError, ValueError) as exc:
            raise Conflict("Restore the original training export before using its weights") from exc
    return model.model_copy(update={"sha256": start.model_sha256})
