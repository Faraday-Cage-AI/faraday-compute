"""Preview and control the optional offline Studio exercise without exposing model files."""

from uuid import UUID, uuid4

from pydantic import Field, StrictBool, TypeAdapter

from ..learning_models import Contract, Digest
from ..local_lora.choices import Review, Select
from ..local_lora.prediction import (
    BatchReceipt,
    Evaluation,
    EvaluationReceipt,
    PairedReceipt,
    PredictionReceipt,
    Probe,
    grade,
)
from ..local_lora.recipe import RECIPE, Progress
from ..local_lora.reviewed import MAX_DEV, Description, LabelNames, TrainingExamples, names_digest
from ..local_lora.runs import Attempt
from ..source_data import encode, sha
from .operator import Problem, Stop


class Score(Contract):
    correct: int = Field(strict=True, ge=0, le=MAX_DEV)
    false_releases: int = Field(strict=True, ge=0, le=MAX_DEV)
    p50_ms: float = Field(strict=True, ge=0, le=600000)
    p95_ms: float = Field(strict=True, ge=0, le=600000)


class Previous(Contract):
    run_id: UUID
    adapter_sha256: Digest
    recipe_sha256: Digest
    named: StrictBool
    tuned: Score
    fixed: int = Field(strict=True, ge=0, le=MAX_DEV)
    regressions: int = Field(strict=True, ge=0, le=MAX_DEV)


class Source(Contract):
    dataset_id: Digest | None = None


class Quote(Source):
    order_balance: StrictBool = Field(
        default=False,
        description="Keep QA and order fields. Add Stock minus Reserved minus Order.",
    )
    examples: TrainingExamples | None = Field(
        default=None,
        description="New training inputs and codes for this run. Exclude evaluation cases.",
    )
    label_names: LabelNames | None = Field(
        default=None,
        description="Optional name for each training label. Predictions keep the original labels.",
    )


class StopTrial(Stop):
    dataset_id: Digest | None = None


def route(dataset_id, suffix=""):
    if dataset_id:
        return "local-lora/datasets/" + dataset_id + suffix + "?summary_only=true"
    return "local-lora" + suffix


def validate_recipe(record, dataset_id):
    recipe = RECIPE
    if dataset_id:
        value = record["recipe"]
        recipe = Description(
            order_balance=value.get("order_balance"),
            dataset_id=dataset_id,
            added_examples=value.get("added_examples"),
            dev_sha256=value["audit_sha256"],
            evidence_kind=value["evidence_kind"],
            test_reserved=value["test_reserved"],
            training_sha256=value["training_sha256"],
            label_names_sha256=value.get("label_names_sha256"),
            inputs_sha256=value["inputs_sha256"],
            train=value["train"],
            cases=value["cases"],
            label_count=value["label_count"],
        ).recipe()
    if record["recipe_sha256"] != sha(encode(recipe)) or encode(record["recipe"]) != encode(recipe):
        raise Problem("Local recipe changed. Update the MCP server.")
    return recipe


def summary(record, dataset_id):
    recipe = validate_recipe(record, dataset_id)
    status = {
        **({"dataset_id": dataset_id, "dev_sha256": recipe["audit_sha256"]} if dataset_id else {}),
        "ready": record["ready"] is True,
        "attempt": Attempt.model_validate(record["attempt"]).model_dump(mode="json")
        if record["attempt"]
        else None,
        "progress": Progress.model_validate(record["progress"]).model_dump()
        if record["progress"]
        else None,
    }
    if dataset_id:
        status["can_predict"] = record["can_predict"] is True
        if record.get("can_calculate_balance") is True:
            status["can_calculate_balance"] = True
            status["result_balance"] = record.get("result_balance") is True
            status["earlier_balance"] = record.get("earlier_balance") is True
        if recipe.get("order_balance"):
            status["order_balance"] = recipe["order_balance"]
        if "added_examples" in recipe:
            status["added_examples"] = recipe["added_examples"]
        if "label_names_sha256" in recipe:
            status["label_names_sha256"] = recipe["label_names_sha256"]
        for key, limit in (
            ("labels_without_dev", recipe["label_count"]),
            ("unseen_dev_rows", recipe["cases"]),
        ):
            if type(record[key]) is not int or not 0 <= record[key] <= limit:
                raise Problem("Unexpected label coverage. Check the saved dataset.")
            status[key] = record[key]
    if result := record["result"]:
        status["last_completed"] = {
            "run_id": str(TypeAdapter(UUID).validate_python(record["result_id"])),
            "base": Score.model_validate(result["base"]).model_dump(),
            "tuned": Score.model_validate(result["tuned"]).model_dump(),
            "cases": recipe["cases"],
            **(
                {"adapter_sha256": TypeAdapter(Digest).validate_python(result["adapter_sha256"])}
                if dataset_id
                else {}
            ),
        }
        for key in ("base", "tuned"):
            score = status["last_completed"][key]
            if (
                score["correct"] + score["false_releases"] > recipe["cases"]
                or score["p95_ms"] < score["p50_ms"]
            ):
                raise Problem("Invalid local results. Check Studio.")
        if dataset_id and "review_qa" in result:
            positions = TypeAdapter(list[int]).validate_python(result["review_qa"], strict=True)
            if positions != sorted(set(positions)) or any(
                i < 1 or i > recipe["cases"] for i in positions
            ):
                raise Problem("Invalid QA review positions.")
            status["last_completed"]["review_qa"] = positions
        if dataset_id and result.get("previous"):
            prior = Previous.model_validate(result["previous"])
            correct = prior.tuned.correct
            if (
                correct + prior.tuned.false_releases > recipe["cases"]
                or prior.tuned.p95_ms < prior.tuned.p50_ms
                or prior.regressions > correct
                or prior.fixed > recipe["cases"] - correct
                or correct + prior.fixed - prior.regressions
                != status["last_completed"]["tuned"]["correct"]
            ):
                raise Problem("Inconsistent previous trial. Check Studio.")
            status["last_completed"]["previous"] = prior.model_dump(mode="json")
        if dataset_id and "review" in record:
            review = Review.model_validate(record["review"])
            latest = status["last_completed"]
            newest = latest["run_id"]
            current = str(review.active_id)
            alternate = str(review.alternative_id) if review.alternative_id else None
            if not status["can_predict"]:
                raise Problem("Model selection requires a standalone operator.")
            status["review"] = review.model_dump(mode="json")
            if alternate:
                earlier = latest.get("previous")
                if (
                    not earlier
                    or current == alternate
                    or {current, alternate} != {newest, earlier["run_id"]}
                ):
                    raise Problem("Unexpected model comparison. Refresh the dataset.")
                status["switch_regressions"] = (
                    earlier["fixed"] if current == newest else earlier["regressions"]
                )
                status["switch_fixes"] = (
                    earlier["regressions"] if current == newest else earlier["fixed"]
                )
            elif current != newest:
                raise Problem("Unexpected current model.")
            active = latest if current == newest else latest["previous"]
            status["active_model"] = {
                key: active[key] for key in ("run_id", "adapter_sha256", "tuned")
            }
    return status


async def local_lora_status(op, args):
    """Read the local 4B trial for a saved dataset or the built-in demo. No raw rows."""
    return summary(await op.request(route(args.dataset_id)), args.dataset_id)


async def quote_local_lora(op, args):
    """Preview 4B LoRA. Supply a dataset and optional label names, or omit both for the demo."""
    extras = args.examples
    if extras and not args.dataset_id:
        raise Problem("Choose a saved dataset for additional examples.")
    names = args.label_names
    if names and not args.dataset_id:
        raise Problem("Choose a saved dataset to name its labels.")
    pairs = [p.model_dump() for p in names] if names else None
    # Existing operators support plain trials via GET. A named trial needs
    # an explicit preview, including when reverting to the original vocabulary.
    details = {"examples": [v.model_dump() for v in extras]} if extras else {}
    if args.order_balance:
        if not args.dataset_id:
            raise Problem("Choose a saved order dataset to calculate balances.")
        details["order_balance"] = True
    record = None if pairs or details else await op.request(route(args.dataset_id))
    if record is None or (
        args.dataset_id
        and (
            record["recipe"].get("order_balance")
            or record["recipe"].get("label_names_sha256")
            or record["recipe"].get("added_examples")
        )
    ):
        record = await op.request(
            route(args.dataset_id, "/preview"), {"label_names": pairs, **details}
        )
    status = summary(record, args.dataset_id)
    if bool(status.get("order_balance")) != args.order_balance:
        raise Problem("The order balance setting changed. Preview the run again.")
    if status.get("label_names_sha256") != (names_digest(names) if names else None):
        raise Problem("Label names changed. Check the mapping and preview it again.")
    info = status.get("added_examples")
    mapping = {p.label: p.name for p in (names or [])}
    if extras:
        digest = sha(encode([[p.prompt, mapping.get(p.label, p.label)] for p in extras]))
        if not info or info["count"] != len(extras) or info["examples_sha256"] != digest:
            raise Problem("The additional examples changed. Preview the run again.")
    elif info:
        raise Problem("Unexpected additional training examples.")
    last = status["attempt"]
    if not status["ready"] or (last and last["status"] == "running"):
        raise Problem("Check local_lora_status and the local MLX installation in Studio.")
    identifier = uuid4()
    body = {
        "run_id": str(identifier),
        "previous_id": last["run_id"] if last else None,
        "recipe_sha256": record["recipe_sha256"],
    }
    review = status.get("review")
    if status.get("can_predict") and "last_completed" in status and not review:
        raise Problem("Update the operator before retraining to keep the current model.")
    if review:
        body["compare_to"] = review["sha256"]
        if review["alternative_id"]:
            body["replace_id"] = review["alternative_id"]
    preview = {
        **body,
        **({"keeps_run_id": review["active_id"]} if review else {}),
        "recipe": record["recipe"],
        "total_hold_usd": "0.00",
        "replaces_export": bool(review["alternative_id"]) if review else "last_completed" in status,
        **(
            {key: status[key] for key in ("labels_without_dev", "unseen_dev_rows")}
            if args.dataset_id
            else {}
        ),
    }
    preview["approval_digest"] = sha(encode(preview))
    if pairs:
        body["label_names"] = pairs
    body.update(details)
    op.remember("local_lora", {"request": body, **preview}, identifier)
    return preview


async def start_local_lora(op, args):
    """After explicit approval of quote_local_lora, train and grade on the operator's Mac."""
    quote = op.approve("local_lora", args)
    dataset_id = quote["recipe"].get("dataset_id")
    record = await op.request(route(dataset_id), {**quote["request"], "approved": True})
    status = summary(record, dataset_id)
    if record["recipe_sha256"] != quote["recipe_sha256"]:
        raise Problem("The recipe changed. Check the run in Studio.")
    if quote.get("keeps_run_id") and (
        status.get("active_model", {}).get("run_id") != quote["keeps_run_id"]
    ):
        raise Problem("Could not confirm the protected model. Check Studio.")
    if status["attempt"]["run_id"] != str(args.run_id):
        raise Problem("Unexpected training receipt. Check Studio.")
    return status


async def stop_local_lora(op, args):
    """Stop only the confirmed local trial. The previous verified export is retained."""
    args.check(op)
    status = summary(
        await op.request(route(args.dataset_id, f"/{args.run_id}/stop"), {}), args.dataset_id
    )
    if status["attempt"]["run_id"] != str(args.run_id) or status["attempt"]["status"] != "stopped":
        raise Problem("Could not confirm the stop. Check Studio.")
    return status


class SelectModel(Select):
    dataset_id: Digest
    run_id: UUID
    confirm_workspace: str


async def select_local_lora(op, args):
    """Switch to review.alternative_id after confirming review.sha256 and switch_regressions."""
    if not args.approved or args.confirm_workspace != op.workspace or op.max_hold is None:
        raise Problem("Confirm the workspace and the regression count before switching models.")
    dataset = args.dataset_id
    current = await local_lora_status(op, Source(dataset_id=dataset))
    review = current.get("review")
    if (
        not review
        or review["alternative_id"] != str(args.run_id)
        or current["switch_regressions"] != args.regressions
        or review["sha256"] != args.review_sha256
    ):
        raise Problem("Refresh local_lora_status and review the model pair.")
    body = args.model_dump(include={"approved", "regressions", "review_sha256"})
    status = summary(await op.request(route(dataset, f"/{args.run_id}/select"), body), dataset)
    after = status.get("review")
    if (
        not after
        or after["active_id"] != str(args.run_id)
        or after["alternative_id"] != review["active_id"]
        or after["sha256"] == review["sha256"]
        or status["last_completed"] != current["last_completed"]
    ):
        raise Problem("Check local_lora_status before trying another switch.")
    return status


class Predict(Probe):
    dataset_id: Digest
    run_id: UUID
    confirm_workspace: str


async def predict_local_lora(op, args):
    """Use active_model for 1–8 approved inputs. Check any one-based review_qa rows
    before using predictions on grades missing from this model's training data."""
    if not args.approved or args.confirm_workspace != op.workspace or op.max_hold is None:
        raise Problem("Confirm this workspace, input and local run before prediction.")
    route_url = f"local-lora/datasets/{args.dataset_id}/{args.run_id}/predict"
    payload = args.model_dump(include={"approved", "prompt", "adapter_sha256"})
    result = await op.request(route_url, payload)
    if isinstance(args.prompt, list):
        receipt = BatchReceipt.model_validate(result)
        if len(receipt.predictions) != len(args.prompt):
            raise Problem("Unexpected prediction count. Reopen the dataset.")
    else:
        receipt = PredictionReceipt.model_validate(result)
    if (receipt.run_id, receipt.dataset_id, receipt.adapter_sha256) != (
        args.run_id,
        args.dataset_id,
        args.adapter_sha256,
    ):
        raise Problem("Unexpected prediction receipt. Reopen the dataset.")
    return receipt.model_dump(mode="json")


class Evaluate(Evaluation):
    dataset_id: Digest
    run_id: UUID
    confirm_workspace: str


def verify_scores(args, raw, receipt, run_id, adapter):
    pairs = receipt.predictions
    if (
        raw.get("retained") is not False
        or type(raw.get("provider_requests")) is not int
        or raw["provider_requests"] != 0
        or (str(receipt.run_id), receipt.dataset_id, receipt.adapter_sha256)
        != (run_id, args.dataset_id, adapter)
        or receipt.cases_sha256 != args.case_digest
        or len(pairs) != len(args.cases)
        or grade(args.cases, pairs) != receipt.scores
    ):
        raise Problem("Could not verify the evaluation against the approved cases.")


def changes(cases, latest, earlier=None):
    # Always compare earlier -> latest, regardless of which adapter serves predictions.
    result = {"fixed": [], "regressions": [], "both_missed": []}
    for i, (case, pair) in enumerate(zip(cases, latest.predictions, strict=True), 1):
        reference = earlier.predictions[i - 1].tuned if earlier else pair.base
        before = case.expected == reference.label
        after = case.expected == pair.tuned.label
        if not after:
            result["regressions" if before else "both_missed"].append(i)
        elif not before:
            result["fixed"].append(i)
    return result


def diagnostics(cases, latest, earlier):
    """Only aggregate safety counts and repeated predictions, never response text."""
    expected = {case.expected for case in cases}
    mixed = len(expected) > 1
    sides = (
        {"earlier": (earlier, "tuned"), "latest": (latest, "tuned")}
        if earlier
        else {"base": (latest, "base"), "tuned": (latest, "tuned")}
    )
    warnings = {}
    for key, (receipt, side) in sides.items():
        answers = {getattr(pair, side).label for pair in receipt.predictions}
        if len(cases) >= 2 and answers == {None}:
            warnings[key] = "no_valid_answers"
        elif mixed and len(answers) == 1:
            warnings[key] = "single_label"
    result = {"prediction_warnings": warnings} if warnings else {}
    if "hold" in expected and expected <= {"ship", "release", "hold"}:
        result["false_releases"] = {
            key: sum(
                case.expected == "hold" and getattr(pair, side).label in {"ship", "release"}
                for case, pair in zip(cases, receipt.predictions, strict=True)
            )
            for key, (receipt, side) in sides.items()
        }
    return result


async def evaluate_local_lora(op, args):
    """Grade 1–64 approved cases. With last_completed and compare_to=review.sha256,
    compare both adapters in one load. Case numbers are one-based, earlier to latest.
    Check prediction_warnings for repeated labels or invalid answers across every case."""
    if not args.approved or args.confirm_workspace != op.workspace or op.max_hold is None:
        raise Problem("Confirm the workspace, run and all cases before evaluation.")
    route_url = f"local-lora/datasets/{args.dataset_id}/{args.run_id}/evaluate"
    payload = args.model_dump(include={"approved", "cases", "adapter_sha256"})
    if args.compare_to is None:
        data = await op.request(route_url, payload)
        receipt = EvaluationReceipt.model_validate(data)
        verify_scores(args, data, receipt, str(args.run_id), args.adapter_sha256)
        return {
            **receipt.model_dump(mode="json", exclude={"predictions"}),
            "count": len(args.cases),
            "case_numbers": changes(args.cases, receipt),
            **diagnostics(args.cases, receipt, None),
        }

    status = await local_lora_status(op, Source(dataset_id=args.dataset_id))
    review = status.get("review")
    latest = status.get("last_completed")
    if (
        not review
        or not review["alternative_id"]
        or review["sha256"] != args.compare_to
        or latest["run_id"] != str(args.run_id)
        or latest["adapter_sha256"] != args.adapter_sha256
    ):
        raise Problem("Use the latest run and review.sha256 from local_lora_status.")
    previous = latest["previous"]
    data = await op.request(route_url, {**payload, "compare_to": args.compare_to})
    pair = PairedReceipt.model_validate(data)
    if pair.review_sha256 != args.compare_to or pair.earlier.seconds != pair.latest.seconds:
        raise Problem("Could not confirm a shared evaluation for this model pair.")
    verify_scores(
        args, data["earlier"], pair.earlier, previous["run_id"], previous["adapter_sha256"]
    )
    verify_scores(args, data["latest"], pair.latest, latest["run_id"], latest["adapter_sha256"])
    return {
        "review_sha256": args.compare_to,
        "dataset_id": args.dataset_id,
        "cases_sha256": args.case_digest,
        "active_id": review["active_id"],
        "count": len(args.cases),
        "seconds": pair.latest.seconds,
        "provider_requests": 0,
        "retained": False,
        **{
            key: receipt.model_dump(
                mode="json", include={"run_id", "adapter_sha256", "scores", "review_qa"}
            )
            for key, receipt in (("earlier", pair.earlier), ("latest", pair.latest))
        },
        "case_numbers": changes(args.cases, pair.latest, pair.earlier),
        **diagnostics(args.cases, pair.latest, pair.earlier),
    }
