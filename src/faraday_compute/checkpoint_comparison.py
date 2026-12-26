"""Compare immutable exports using existing evaluation receipts. No provider calls."""

import json
from decimal import Decimal
from math import isfinite
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt, TypeAdapter, model_validator

from . import matched_evaluation, saved_evaluation
from .checkpoint_charges import ServingCharge, serving_charge
from .customer_compute import CustomerCompute
from .inference_economics import inference_economics
from .learning_models import Contract, Digest
from .managed_models import ManagedEvaluation
from .managed_serving import base_identity, capacity_test_digest, latest_evaluation_id, retry_limits
from .models import Image
from .source_data import encode, sha
from .store import Conflict, now
from .trained_serving import ServingLimits

MAX_CANDIDATES = 9
RunID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


UnitCost = Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]{1,11})?$", max_length=64)]


class Scores(Contract):
    passed: StrictInt = Field(ge=0)
    total: StrictInt = Field(ge=1, le=1000)
    errors: StrictInt = Field(ge=0)
    p50_ms: float | None
    p95_ms: float | None
    estimated_usd_per_correct: UnitCost | None
    estimated_usd_per_correct_with_startup: UnitCost | None = None
    serving_charge: ServingCharge | None = None
    recorded_usd_per_correct: UnitCost | None = None

    @model_validator(mode="after")
    def valid_counts(self):
        if self.passed + self.errors > self.total or (
            not self.passed and self.estimated_usd_per_correct is not None
        ):
            raise ValueError("Inconsistent evaluation totals")
        expected = self.serving_charge.per_correct(self.passed) if self.serving_charge else None
        if self.recorded_usd_per_correct != expected:
            raise ValueError("Inconsistent recorded cost per correct answer")
        timed, combined = (
            self.estimated_usd_per_correct,
            self.estimated_usd_per_correct_with_startup,
        )
        if combined is not None and (timed is None or Decimal(combined) < Decimal(timed)):
            raise ValueError("Inconsistent startup estimate")
        if any(t is not None and _duration(t) is None for t in (self.p50_ms, self.p95_ms)) or (
            self.p50_ms is not None and self.p95_ms is not None and self.p50_ms > self.p95_ms
        ):
            raise ValueError("Inconsistent evaluation latency")
        return self


class Observation(Contract):
    run_id: RunID
    evaluation_run_id: RunID
    model_sha256: Digest
    has_recheck: StrictBool
    gate_passed: StrictBool | None
    test_sha256: Digest | None
    grader_sha256: Digest | None
    metric: str
    latency_unit: Literal["case", "model_request"]
    settings_sha256: Digest
    settings: ManagedEvaluation | None = None
    raw_order_minimum: float | None = Field(None, ge=0, le=1, allow_inf_nan=False)
    receipt_verified: StrictBool
    scores: Scores | None
    customer_compute: CustomerCompute | None = None

    @model_validator(mode="after")
    def metadata_matches(self):
        if self.settings and self.settings.metric != self.metric:
            raise ValueError("Evaluation metric does not match its recorded settings")
        if self.raw_order_minimum is not None and (
            not self.settings or self.raw_order_minimum < self.settings.min_score
        ):
            raise ValueError("Raw order minimum must cover the requested score")
        charge = self.scores and self.scores.serving_charge
        if charge and (charge.run_id != self.evaluation_run_id or not self.receipt_verified):
            raise ValueError("Serving charge does not match the verified evaluation")
        return self


class Differences(Contract):
    accuracy_points: float
    p50_ms: float | None
    p95_ms: float | None
    estimated_usd_per_correct: str | None
    estimated_usd_per_correct_with_startup: str | None = None
    recorded_usd_per_correct: str | None = None


class ComparisonRow(Contract):
    candidate: Observation
    reasons: list[str]
    difference: Differences | None

    def check_against(self, a, latest):
        b = self.candidate
        if a.run_id == b.run_id or any(
            (side.evaluation_run_id != side.run_id) != (latest and side.has_recheck)
            for side in (a, b)
        ):
            raise ValueError("Invalid evaluation selection")
        if (
            a.settings
            and b.settings
            and (a.settings != b.settings or a.raw_order_minimum != b.raw_order_minimum)
            and a.settings_sha256 == b.settings_sha256
        ):
            raise ValueError("Different evaluation settings cannot have a matching receipt")
        reasons = list(_reasons(a, b))
        expected = None if reasons else _difference(a.scores, b.scores)
        if self.reasons != reasons or self.difference != expected:
            raise ValueError("Inconsistent comparison evidence")


class Comparison(ComparisonRow):
    baseline: Observation
    latest: StrictBool
    checked_at: str

    @model_validator(mode="after")
    def consistent(self):
        self.check_against(self.baseline, self.latest)
        return self


class ComparisonTable(Contract):
    """A single baseline, with each result checked independently against it."""

    baseline: Observation
    rows: list[ComparisonRow] = Field(min_length=2, max_length=MAX_CANDIDATES)
    latest: StrictBool
    checked_at: str

    @model_validator(mode="after")
    def consistent(self):
        sides = [self.baseline, *(r.candidate for r in self.rows)]
        runs = {s.run_id for s in sides}
        if len(runs) != len(sides) or len({s.evaluation_run_id for s in sides}) != len(sides):
            raise ValueError("Repeated model or evaluation")
        if any(s.evaluation_run_id != s.run_id and s.evaluation_run_id in runs for s in sides):
            raise ValueError("Recheck must belong to a separate session")
        for row in self.rows:
            row.check_against(self.baseline, self.latest)
        return self


class BaseCheck(Contract):
    run_id: RunID
    base_sha256: Digest
    checkpoint_sha256: Digest
    test_sha256: Digest | None
    latest: StrictBool
    comparison: Comparison | None

    @model_validator(mode="after")
    def matching(self):
        if self.comparison:
            a, b = self.comparison.baseline, self.comparison.candidate
            if (
                a.model_sha256 != self.base_sha256
                or a.has_recheck
                or a.test_sha256 != self.test_sha256
                or b.run_id != self.run_id
                or b.model_sha256 != self.checkpoint_sha256
                or b.test_sha256 != self.test_sha256
                or self.comparison.latest != self.latest
            ):
                raise ValueError("Model identities or split differ from the requested base check")
        return self


def latest_recheck(runs, db, parent, *, base=False):
    """Select by admission order, never by pass rate. A session is not another export."""
    identifier = latest_evaluation_id(db, parent, base=base)
    if not identifier:
        return None
    child = runs.journal.get(identifier, db)
    link = child["serving_from"]
    if saved_evaluation.requires_review(parent, child):
        saved_evaluation.verify_child(runs.journal, db, parent, child)
    artifact = base_identity(parent) if base else parent["result"]["artifact"]
    test = (parent["result"].get("evaluation") or {}).get("dataset_sha256")
    if not test and not base:
        # Capacity failures have no original grade. Verify the exact child
        # contract before using the first score, including a failed gate.
        plan = child.get("workflow") or {}
        request = child["request"]
        if link.get("capacity_retry") is True:
            limits = retry_limits(parent, db, child_id=child["id"])
            if (
                not limits
                or "evaluation_only" in link
                or "checkpoint_share" in link
                or request["recipe"] != parent["request"]["recipe"]
                or not 0 < request["serving_requests"] <= limits["serving_requests"]
                or not 0 < request["serving_seconds"] <= limits["serving_seconds"]
                or not 0 < link.get("idle_seconds", 0) <= limits["idle_seconds"]
            ):
                raise Conflict("Recheck does not match the saved model and test data")
            test = parent["workflow"]["test_file_sha256"]
        elif link.get("evaluation_only") == "checkpoint" and not request["serving_requests"]:
            test = capacity_test_digest(parent, child_id=child["id"])
        if (
            not test
            or plan.get("test_file_sha256") != test
            or plan.get("engine") != "text"
            or plan.get("raw_order_check") is not parent["workflow"].get("raw_order_check")
            or (
                plan.get("raw_order_check")
                and (
                    parent["result"].get("capacity_retry") != {"run_id": child["id"]}
                    or plan.get("minimum") != parent["workflow"]["minimum"]
                    or plan["stages"]["evaluation"] != parent["workflow"]["stages"]["evaluation"]
                )
            )
            or not plan.get("harness_sha256")
        ):
            raise Conflict("Recheck does not match the saved model and test data")
    if (
        link["parent_digest"] != parent["digest"]
        or child["source"] != parent["source"]
        or child["result"].get("artifact") != artifact
        or child["model"] != parent["model"]
        or (base and child["request"]["serving_requests"])
        or child["request"]["evaluation"] != parent["request"]["evaluation"]
        or child["result"]["evaluation"].get("dataset_sha256") != test
    ):
        raise Conflict("Recheck does not match the saved model and test data")
    return child


def recheck_score(runs, db, parent, child, profile):
    """Summarize a validated latest_recheck without changing the original serving gate."""
    if child["phase"] not in {"stopped", "evaluation_failed"} or not child["result"].get(
        "cleanup_complete"
    ):
        return {}
    grade = _observation(runs, db, child, profile, parent["id"], True, False)
    if not grade.receipt_verified or not grade.scores or not grade.settings:
        return {}
    return {
        "recheck_score": {
            "run_id": grade.evaluation_run_id,
            "passed": grade.scores.passed,
            "total": grade.scores.total,
            "gate_passed": grade.gate_passed,
            "max_tokens": grade.settings.max_tokens,
        }
    }


def require_recovered_grade(runs, db, parent):
    """Require an independent, completed test before changing a failed export's pool."""
    child = latest_recheck(runs, db, parent)
    if (
        child
        and child["phase"] in {"stopped", "evaluation_failed"}
        and child["result"].get("cleanup_complete")
    ):
        profile = runs.artifact_access(child, db=db)
        grade = _observation(runs, db, child, profile, parent["id"], True, False)
        if (
            grade.receipt_verified
            and grade.scores
            and grade.scores.total == parent["source"]["counts"]["test"]
        ):
            return
    raise Conflict("Verify the recovered score or restore the original compute profile")


def _duration(value):
    if type(value) in (float, int) and 0 <= value <= 1e12 and isfinite(value):
        return value
    return None


def _scores(runs, db, run, report):
    passed, total, errors = (report.get(k) for k in ("passed", "total", "errors"))
    if (
        any(type(n) is not int or n < 0 for n in (passed, total, errors))
        or not 0 < total <= run["request"]["evaluation"]["max_samples"]
        or passed + errors > total
    ):
        return None
    latency = report.get("latency_ms")
    if not isinstance(latency, dict):
        latency = {}
    p50, p95 = (_duration(latency.get(k)) for k in ("p50", "p95"))
    if p50 is not None and p95 is not None and p50 > p95:
        p50 = p95 = None
    cost = inference_economics(db, runs.public(run), evaluation_only=True) or {}

    def per_correct(key):
        amount = cost.get("graded", {}).get(key)
        return format(Decimal(amount) / 1000, "f") if amount is not None else None

    return Scores(
        passed=passed,
        total=total,
        errors=errors,
        p50_ms=p50,
        p95_ms=p95,
        estimated_usd_per_correct=per_correct("usd_per_1000_passed"),
        estimated_usd_per_correct_with_startup=per_correct("usd_per_1000_passed_with_startup"),
    )


def _worker(runs, db, run, backend):
    """Use the actual launch, including any serving image override, never today's defaults."""

    def observed(kind):
        op = runs.journal.operation(db, run["id"], f"candidate/{kind}")
        if not op or op["state"] != "observed" or op["receipt"] is None:
            raise ValueError("Missing worker receipt")
        if op["contract"] not in run["result"]["candidate_operations"]:
            raise ValueError("Mismatched worker contract")
        return op["contract"]

    try:
        if backend == "aws-sagemaker":
            container = observed("Model")["request"]["PrimaryContainer"]
            image = container["Image"]
            env = container["Environment"]
            if env["FARADAY_ARTIFACT_SHA256"] != run["result"]["artifact"]["sha256"]:
                return None
            is_base = run.get("serving_from", {}).get("evaluation_only") == "base"
            if env.get("FARADAY_EVALUATION_BASE_SHA256") != (
                run["model"]["sha256"] if is_base else None
            ):
                return None
            if is_base:
                source = container["ModelDataSource"]["S3DataSource"]
                if (
                    source["S3DataType"] != "S3Prefix"
                    or source["CompressionType"] != "None"
                    or not source["S3Uri"].endswith(
                        f"/{run['tenant']}/runs/{run['id']}/data/weights/{run['model']['sha256']}/"
                        if run["request"].get("weights_from")
                        else f"/{run['tenant']}/models/{run['model']['sha256']}/"
                    )
                ):
                    return None
            text = env["FARADAY_SERVING_LIMITS"]
        elif backend == "kubernetes":
            job = observed("Job")["spec"]["template"]["spec"]
            (container,) = job["containers"]
            image = container["image"]
            text = observed("ConfigMap")["data"]["limits.json"]
        else:
            return None
        image = TypeAdapter(Image).validate_python(image)
        raw = json.loads(text)
        limits = ServingLimits.model_validate(raw, strict=True)
        if limits.model != "managed-" + run["id"] or not {
            "max_input_tokens",
            "max_output_tokens",
            "generation_timeout_seconds",
        }.issubset(raw):
            return None
    except Conflict:
        raise
    except (ValueError, TypeError, KeyError):
        return None
    return _worker_digest(backend, image, limits)


def _worker_digest(backend, image, limits):
    # Session identity, expiry and admission caps are unrelated to generation.
    generation = limits.model_dump(exclude={"model", "expires_at", "max_requests"})
    return sha(encode([backend, image, generation]))


def _settings_digest(settings, minimum, orders, harbor, worker, batch_size, execution_contract):
    return sha(encode([settings, minimum, orders, harbor, worker, batch_size, execution_contract]))


def _private_test_digest(runs, parent, settings, link):
    """Project a text recheck using the same limits and image as a new private launch."""
    from .managed_controller import candidate_limits
    from .managed_sagemaker_contracts import serving_worker

    compute = runs.profile.compute
    evaluation = settings.model_dump(mode="json")
    request = {**parent["request"], "evaluation": evaluation, "serving_requests": 0}
    # Session identity and expiry are excluded from the digest.
    run = {"id": parent["id"], "request": request, "serving_from": link}
    limits = candidate_limits(run, expires_at=1)
    if compute.backend == "aws-sagemaker":
        if runs.serving_digest:
            run["serving_digest"] = runs.serving_digest
        image, raw = serving_worker(compute.aws, run, limits.model_dump(mode="json"))
        limits = ServingLimits.model_validate(raw, strict=True)
    elif compute.backend == "kubernetes":
        image = compute.worker_image
    else:
        raise Conflict("Connect an evaluation worker to compare saved checkpoints.")
    worker = _worker_digest(compute.backend, image, limits)
    return _settings_digest(
        evaluation, settings.min_score, False, False, worker, limits.evaluation_batch_size, None
    )


def comparison_target(runs, parents, settings, observations, *, matched_limit=None):
    """Keep a complete comparable set, otherwise price against the next launch."""
    from .managed_workflow import harness

    recorded = {
        (o.grader_sha256, o.settings_sha256) if o and o.receipt_verified else None
        for o in observations
    }
    if len(recorded) == 1 and None not in recorded:
        return recorded.pop()
    if not runs.profile:
        raise Conflict("Connect an evaluation worker to check the remaining scores.")
    targets = set()
    for parent in parents:
        link = {"evaluation_only": "checkpoint"}
        if matched_limit is not None:
            a, b = parents
            link.update(
                match_with=b["id"] if parent is a else a["id"],
                matched_input_tokens=matched_limit,
            )
        targets.add(_private_test_digest(runs, parent, settings, link))
    if len(targets) != 1:
        raise Conflict(
            "These checkpoints use different input limits. Compare two models at a time "
            "and choose Match test settings."
        )
    return harness(runs.settings, "sft", False)[1], targets.pop()


def _observe(runs, db, identifier, latest, include_charges):
    parent = runs.journal.get(identifier, db)
    if "serving_from" in parent or not parent["result"].get("artifact"):
        raise Conflict("Choose the original saved model, not an inference session")
    if parent["result"]["artifact"]["kind"] != "causal-lm":
        raise Conflict("Choose two saved language models")
    profile = runs.artifact_access(parent, db=db)
    recheck = latest_recheck(runs, db, parent)
    run = recheck if latest and recheck else parent
    if run is not parent:
        profile = runs.artifact_access(run, db=db)
    return _observation(runs, db, run, profile, identifier, recheck is not None, include_charges)


def _observation(runs, db, run, profile, identifier, has_recheck, include_charges):
    report = run["result"].get("evaluation", {})
    if not isinstance(report, dict):
        raise Conflict("Invalid evaluation record")
    artifact = run["result"]["artifact"]
    plan = run.get("workflow") or {}
    settings = run["request"]["evaluation"]
    config = ManagedEvaluation.model_validate(settings)
    test = report.get("dataset_sha256")
    gate = report.get("gate_passed")
    scores = _scores(runs, db, run, report)
    operation = runs.journal.operation(db, run["id"], "evaluation")
    worker = _worker(runs, db, run, profile.compute.backend)
    contract = {"dataset_sha256": test, "artifact_sha256": artifact["sha256"], **settings}
    harbor = run["request"]["recipe"]["method"] in {"sft_env", "grpo_env"}
    raw = report.get("raw_orders")
    if raw is not None and not isinstance(raw, dict):
        raise Conflict("Invalid raw order evaluation")
    minimum = raw.get("min_score") if raw is not None else config.min_score
    # A capacity failure can precede the grading receipt. Preserve the
    # workflow's reviewed floor even when no score has been recorded yet.
    order_minimum = (
        minimum if raw is not None else plan.get("minimum") if plan.get("raw_order_check") else None
    )
    # Aggregate scores alone cannot identify the test inputs or the executable grader.
    verified = (
        scores is not None
        and worker is not None
        and type(gate) is bool
        and type(report.get("score")) in (int, float)
        and report["score"] == scores.passed / scores.total
        and (raw is not None or gate == (report["score"] >= config.min_score and not scores.errors))
        and plan.get("harness_sha256") is not None
        and report.get("model") == "managed-" + run["id"]
        and test is not None
        and plan.get("test_file_sha256") == test
        and plan.get("engine") == ("harbor" if harbor else "text")
        and plan.get("raw_order_check") is (raw is not None)
        and plan.get("metric") == report.get("metric") == config.metric
        and report.get("min_score") == config.min_score
        and minimum is not None
        and plan.get("minimum") == minimum
        and operation is not None
        and operation["state"] == "observed"
        and operation["contract_sha256"] == sha(encode(contract))
        and encode(operation["receipt"]) == encode(report)
    )
    # Per Datta, Roma FC-63, Dec 22 2026. Use this evaluation's saved
    # destination even when a different operator is now connected.
    owner = profile.customer_cloud.summary() if profile.customer_cloud else None
    if owner != run.get("customer_compute"):
        raise Conflict("Check the original compute account for this evaluation.")
    if include_charges and verified and (charge := serving_charge(run)):
        scores = Scores(
            **{
                **scores.model_dump(),
                "serving_charge": charge,
                "recorded_usd_per_correct": charge.per_correct(scores.passed),
            }
        )
    return Observation(
        customer_compute=owner,
        run_id=identifier,
        evaluation_run_id=run["id"],
        model_sha256=artifact["model_sha256"],
        has_recheck=has_recheck,
        gate_passed=gate if type(gate) is bool else None,
        test_sha256=test,
        grader_sha256=plan.get("harness_sha256"),
        metric=config.metric,
        latency_unit="model_request" if harbor else "case",
        settings=config,
        raw_order_minimum=order_minimum,
        settings_sha256=_settings_digest(
            settings,
            order_minimum if order_minimum is not None else minimum,
            raw is not None or order_minimum is not None,
            harbor,
            worker,
            report.get("max_batch_used" if harbor else "batch_size", 1),
            report.get("execution_contract"),
        ),
        receipt_verified=verified,
        scores=scores,
    )


def _reasons(a, b):
    if a.model_sha256 == b.model_sha256:
        yield "same_weights"
    if not a.scores or not b.scores:
        yield "missing_scores"
    elif a.scores.total != b.scores.total:
        yield "different_counts"
    if not a.test_sha256 or not b.test_sha256:
        yield "missing_test"
    elif a.test_sha256 != b.test_sha256:
        yield "different_tests"
    if (a.settings_sha256, a.metric, a.latency_unit) != (
        b.settings_sha256,
        b.metric,
        b.latency_unit,
    ):
        yield "different_settings"
    if not a.grader_sha256 or not b.grader_sha256:
        yield "missing_grader"
    elif a.grader_sha256 != b.grader_sha256:
        yield "different_graders"
    elif any(not s.receipt_verified or s.gate_passed is None for s in (a, b)):
        yield "unverified_receipt"


def _difference(a, b):
    def change(key):
        x, y = getattr(a, key), getattr(b, key)
        if x is not None and y is not None:
            return round(y - x, 6)
        return None

    def cost_change(key):
        left, right = getattr(a, key), getattr(b, key)
        if left is None or right is None:
            return None
        return format(Decimal(right) - Decimal(left), "f")

    return Differences(
        accuracy_points=round(100 * (b.passed - a.passed) / a.total, 6),
        p50_ms=change("p50_ms"),
        p95_ms=change("p95_ms"),
        recorded_usd_per_correct=cost_change("recorded_usd_per_correct"),
        estimated_usd_per_correct=cost_change("estimated_usd_per_correct"),
        estimated_usd_per_correct_with_startup=cost_change(
            "estimated_usd_per_correct_with_startup"
        ),
    )


def _snapshot(result, include_compute, include_charges, include_settings):
    """Older MCP clients validate a closed response schema, including nested rows."""
    price = set()
    side = {}
    if not include_settings:
        side["settings"] = True
        side["raw_order_minimum"] = True
    if not include_compute:
        price.add("estimated_usd_per_correct_with_startup")
        side["customer_compute"] = True
    if not include_charges:
        price.add("recorded_usd_per_correct")
    side["scores"] = price if include_charges else price | {"serving_charge"}
    row = {"candidate": side, "difference": price}
    if isinstance(result, ComparisonTable):
        exclude = {"baseline": side, "rows": {"__all__": row}}
    else:
        exclude = {"baseline": side, **row}
        if isinstance(result, BaseCheck):
            exclude = {"comparison": exclude}
    return result.model_dump(mode="json", exclude=exclude)


class TestProgress(Contract):
    run_id: RunID
    state: Literal["ready", "active", "retry", "graded"]
    evaluation_run_id: RunID | None
    refresh_reason: Literal["execution_changed", "grader_changed"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class MatchedReview(Contract):
    matched_test: matched_evaluation.MatchPlan
    max_input_tokens: StrictInt | None = Field(
        default=None, ge=16, le=32768, exclude_if=lambda value: value is None
    )
    baseline: TestProgress
    candidate: TestProgress
    comparison: Comparison | None

    @model_validator(mode="after")
    def consistent(self):
        sides = self.baseline, self.candidate
        if (
            self.max_input_tokens is not None
            and self.max_input_tokens < self.matched_test.settings.max_tokens
        ):
            raise ValueError("Invalid shared input limit")
        if {s.run_id for s in sides} != set(self.matched_test.models) or any(
            (s.state == "ready") != (s.evaluation_run_id is None)
            or (s.refresh_reason and s.state != "retry")
            for s in sides
        ):
            raise ValueError("Unexpected checkpoint selection")
        if all(s.state == "graded" for s in sides) != (self.comparison is not None):
            raise ValueError("Expected both evaluations before comparing")
        if self.comparison:
            if not self.comparison.latest:
                raise ValueError("Expected the latest matched evaluations")
            for item, result in zip(
                sides, (self.comparison.baseline, self.comparison.candidate), strict=True
            ):
                if (
                    item.run_id != result.run_id
                    or item.evaluation_run_id != result.evaluation_run_id
                    or self.matched_test.models[item.run_id] != result.model_sha256
                    or self.matched_test.settings != result.settings
                    or self.matched_test.test_sha256 != result.test_sha256
                    or not result.scores
                    or result.scores.total != self.matched_test.settings.max_samples
                    or not result.receipt_verified
                ):
                    raise ValueError("Mismatched private test receipt")
        return self


def _matched_side(runs, db, parent, peer, spec):
    """Reuse a verified current score. A poor result still counts, including a failed gate."""
    from .managed_store import TERMINAL

    key = parent["id"]
    attempt = matched_evaluation.latest(runs, db, parent, peer, spec)

    def progress(state, identifier=None):
        return TestProgress(run_id=key, state=state, evaluation_run_id=identifier)

    if attempt:
        if attempt["phase"] not in TERMINAL or not attempt["result"].get("cleanup_complete"):
            return progress("active", attempt["id"]), None
        if not attempt["result"].get("evaluation"):
            return progress("retry", attempt["id"]), None
        profile = runs.artifact_access(attempt, db=db)
        observation = _observation(runs, db, attempt, profile, key, True, True)
    else:
        observation = _observe(runs, db, key, True, True)
    if (
        observation.settings != spec.settings
        or observation.test_sha256 != spec.test_sha256
        or not observation.receipt_verified
        or not observation.scores
        or observation.scores.total != spec.settings.max_samples
    ):
        if attempt:
            raise Conflict("Check the recorded private evaluation before comparing")
        return progress("ready"), None
    return progress("graded", observation.evaluation_run_id), observation


def matched_review(runs, db, a, b, spec):
    left, x = _matched_side(runs, db, a, b, spec)
    right, y = _matched_side(runs, db, b, a, spec)
    limit = matched_evaluation.shared_input_tokens(a, b)
    grader, execution = comparison_target(runs, (a, b), spec.settings, (x, y), matched_limit=limit)

    def progress(side, score):
        if score is None:
            return side
        if score.grader_sha256 != grader:
            reason = "grader_changed"
        elif score.settings_sha256 != execution:
            reason = "execution_changed"
        else:
            return side
        return TestProgress(
            run_id=side.run_id,
            evaluation_run_id=side.evaluation_run_id,
            state="retry",
            refresh_reason=reason,
        )

    left, right = progress(left, x), progress(right, y)
    return MatchedReview(
        matched_test=spec,
        max_input_tokens=limit,
        baseline=left,
        candidate=right,
        comparison=_compare(x, y, True) if left.state == right.state == "graded" else None,
    )


def compare_matched(runs, baseline, candidate):
    with runs.store.connection() as db:
        db.execute("BEGIN")
        a, b = (runs.journal.get(k, db) for k in (baseline, candidate))
        spec = matched_evaluation.plan(runs, db, a, b)
        return matched_review(runs, db, a, b, spec)


def compare_models(
    runs,
    baseline,
    candidate,
    latest=False,
    *,
    include_compute=True,
    include_charges=True,
    include_settings=True,
):
    if baseline == candidate:
        raise ValueError("Choose two different saved models")
    with runs.store.connection() as db:
        db.execute("BEGIN")
        a, b = (_observe(runs, db, key, latest, include_charges) for key in (baseline, candidate))
        return _snapshot(_compare(a, b, latest), include_compute, include_charges, include_settings)


def _row(a, b):
    reasons = list(_reasons(a, b))
    return dict(
        candidate=b,
        reasons=reasons,
        difference=None if reasons else _difference(a.scores, b.scores),
    )


def _compare(a, b, latest):
    return Comparison(baseline=a, latest=latest, checked_at=now(), **_row(a, b))


def compare_many(
    runs,
    baseline,
    candidates,
    latest=False,
    *,
    include_compute=True,
    include_charges=True,
    include_settings=True,
):
    """Resolve every authorized run once, in request order, in one database snapshot."""
    if not 2 <= len(candidates) <= MAX_CANDIDATES:
        raise ValueError(f"Choose 2 to {MAX_CANDIDATES} candidates")
    if len({baseline, *candidates}) != len(candidates) + 1:
        raise ValueError("Choose distinct saved models")
    with runs.store.connection() as db:
        db.execute("BEGIN")
        original = _observe(runs, db, baseline, latest, include_charges)
        rows = [
            _row(original, _observe(runs, db, key, latest, include_charges)) for key in candidates
        ]
        table = ComparisonTable(baseline=original, rows=rows, latest=latest, checked_at=now())
        return _snapshot(table, include_compute, include_charges, include_settings)


def compare_base(
    runs,
    identifier,
    latest=False,
    *,
    include_compute=True,
    include_charges=True,
    include_settings=True,
):
    """Always use the most recently admitted graded base. Preserve the original checkpoint."""
    with runs.store.connection() as db:
        db.execute("BEGIN")
        candidate = _observe(runs, db, identifier, latest, include_charges)
        parent = runs.journal.get(identifier, db)
        base = latest_recheck(runs, db, parent, base=True)
        comparison = None
        if base:
            profile = runs.artifact_access(base, db=db)
            baseline = _observation(runs, db, base, profile, base["id"], False, include_charges)
            comparison = _compare(baseline, candidate, latest)
        result = BaseCheck(
            run_id=identifier,
            base_sha256=parent["model"]["sha256"],
            checkpoint_sha256=candidate.model_sha256,
            test_sha256=candidate.test_sha256,
            latest=latest,
            comparison=comparison,
        )
        return _snapshot(result, include_compute, include_charges, include_settings)
