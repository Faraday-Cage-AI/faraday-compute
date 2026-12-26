"""Start a bounded inference or evaluation session for verified saved weights."""

import math
import os
import time
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from . import evaluation_funding, matched_evaluation, saved_evaluation
from .managed_compute_budget import MIN_STAGE_SECONDS, evaluation_budget, session_pricing
from .managed_files import require_model_files
from .managed_models import EvaluateSavedModel, ManagedRunCreate, ServeSavedModel
from .managed_request_fit import serving_fit
from .managed_sagemaker_models import L4_TYPES
from .managed_sagemaker_storage import training_output_key
from .managed_store import TERMINAL, CapacityBlocked
from .managed_weights import approved_export, registered_model
from .managed_workflow import budget_version, harness, review_split
from .model_snapshot import plain_path
from .source_data import encode, sha
from .store import Conflict


class ScheduledStartBlocked(Exception):
    """A scheduled GPU must not be allocated, including on provider retries."""


def warm_options(link):
    return {k: link[k] for k in ("ready_at", "prewarm_at", "l4_only") if k in link}


def recorded_startup_ms(run):
    """Use the same verified Job interval as the cluster cost report."""
    if (startup := run["result"].get("endpoint_startup_ms")) is not None:
        return startup
    from .managed_runs import compute_estimates

    return compute_estimates(run).get("serving", {}).get("startup_ms")


def warm_schedule(result, ready_at, seconds, idle):
    if ready_at is None:
        return {}
    now = time.time()
    if not now < ready_at <= now + 86400:
        raise Conflict("Choose a first request time within the next 24 hours")
    if not idle:
        raise Conflict("Scheduled starts require an idle limit")
    # Use the verified cold start plus the publication gate and a small handoff margin.
    # Keep the quote stable across a clock tick and fence stale starts separately.
    startup = result.get("endpoint_startup_ms") or 240000
    gate = result["evaluation"].get("evaluation_elapsed_ms") or 0
    lead = math.ceil((startup + gate) / 1000) + min(10, idle // 4)
    if lead >= seconds:
        raise Conflict("Choose a session long enough for startup and evaluation")
    # A faster allocation must not idle out before the requested time. Preserve
    # the actual idle timeout and leave a few seconds for the first request.
    lead = min(lead, idle - min(5, idle // 4))
    return {"ready_at": ready_at, "prewarm_at": ready_at - lead}


def base_worker_approved(aws, override):
    # An older serving image only understands training archives. Qualify a specific
    # digest before issuing a spendable quote or staging a previously queued check.
    image_digest = override or aws.serving_image.rsplit("@", 1)[1]
    return os.getenv("FARADAY_SAGEMAKER_BASE_EVAL_DIGEST") == image_digest


def require_base_worker(aws, override):
    if not aws or not base_worker_approved(aws, override):
        raise Conflict("The workspace needs a worker approved for base model evaluation")


def base_identity(parent):
    digest = parent["model"]["sha256"]
    return {"kind": "base-model", "sha256": digest, "model_sha256": digest}


def serving_archive_receipt(journal, db, parent, previous, aws):
    """Validate the recorded publication, without reading S3 or starting a lease."""
    identifier, result = parent["id"], parent["result"]
    op = journal.operation(db, identifier, "candidate/Archive")
    if not op or not op.get("receipt"):
        raise Conflict("This model has no verified serving archive")
    archive = op["contract"]
    prefix = f"{aws.prefix}/{parent['tenant']}/runs/{identifier}/serving"
    maximum = min(aws.max_artifact_bytes, 5 * 1024**3)
    expected_key = f"{prefix}/{archive['sha256']}/model.tar.gz"
    if "output_etag" in archive:
        receipt = result.get("training_archive", {})
        if (
            not isinstance(receipt, dict)
            or not previous.use_training_archive
            or not aws.use_training_archive
            or receipt.get("artifact_sha256") != result["artifact"]["sha256"]
            or any(receipt.get(k) != archive[k] for k in ("bytes", "sha256", "output_etag"))
        ):
            raise Conflict("Saved model does not match the verified training output")
        maximum = aws.max_artifact_bytes
        expected_key = training_output_key(aws, parent["tenant"], identifier)
    if (
        archive not in result["candidate_operations"]
        or archive["run_id"] != identifier
        or archive["kind"] != "Archive"
        or op["receipt"] != {**archive, "uid": archive["sha256"]}
        or type(archive["bytes"]) is not int
        or not 0 < archive["bytes"] <= maximum
        or archive["key"] != expected_key
    ):
        raise Conflict("Saved serving archive does not match the published model")
    return archive


def _order_retry(parent, child_id):
    """Only the controller's already funded child may recover an ungraded order export."""
    plan, req = parent.get("workflow") or {}, parent["request"]
    return (
        bool(child_id)
        and parent["result"].get("capacity_retry") == {"run_id": child_id}
        and parent["result"].get("endpoint_failed") is True
        and bool(req.get("capacity_retry_usd"))
        and plan.get("raw_order_check") is True
        and plan.get("metric") == "exact_match"
        and plan.get("minimum") is not None
        and plan.get("serving_requests") == req["serving_requests"]
    )


def _ungraded_digest(parent, *, child_id=None):
    """Read the original split pin when capacity loss left no grading receipt."""
    result, request = parent["result"], parent["request"]
    plan = parent.get("workflow") or {}
    artifact = result.get("artifact", {})
    if (
        parent["phase"] != "failed"
        or "serving_from" in parent
        or parent["stop_requested"]
        or parent.get("customer_compute")
        or parent["source"]["evidence_kind"] != "synthetic"
        or parent["source"]["kind"] != "datasets"
        or request["recipe"]["method"] != "sft"
        or result.get("provider_status") != "capacity_unavailable"
        or result.get("cleanup_complete") is not True
        or result.get("final_phase") != "failed"
        or any(
            k in result for k in ("evaluation", "endpoint", "serving_usage", "deployment_sha256")
        )
        or artifact.get("kind") != "causal-lm"
        or artifact.get("state") != "requires_evaluation"
        or plan.get("engine") != "text"
        or (plan.get("raw_order_check") is not False and not _order_retry(parent, child_id))
        or plan.get("model_sha256") != parent["model"]["sha256"]
        or not plan.get("harness_sha256")
    ):
        return None
    return plan.get("test_file_sha256")


def capacity_test_digest(parent, *, child_id=None):
    """Private evaluation funding is never valid for an inference request."""
    if parent["request"]["serving_requests"] == 0:
        return _ungraded_digest(parent, child_id=child_id)
    return None


def retry_limits(parent, db, *, child_id=None):
    """An unscored export is not approved for inference or further training."""
    request = parent.get("request") or {}
    count = request.get("serving_requests")
    if (
        parent.get("phase") == "failed"
        and (parent.get("result") or {}).get("provider_status") == "capacity_unavailable"
        and type(count) is int
        and count > 0
        and _ungraded_digest(parent, child_id=child_id)
        and parent["workflow"].get("serving_requests") == count
        and not request.get("weights_from")
        and "learning_draft" not in parent
        and parent.get("idle_seconds")
        and not db.execute(
            "SELECT 1 FROM managed_runs WHERE tenant=? AND id<>? "
            "AND CASE WHEN json_valid(body) THEN json_extract(body, '$.serving_from.run_id')=? "
            "AND json_extract(body, '$.serving_from.match_with') IS NULL END LIMIT 1",
            (parent["tenant"], child_id or "", parent["id"]),
        ).fetchone()
    ):
        return {
            **{key: request[key] for key in ("serving_seconds", "serving_requests")},
            "idle_seconds": parent["idle_seconds"],
        }
    return None


def _retry_split(runs, parent, source, expected, child_id):
    digest, check = review_split(runs, source, parent["request"])
    if not expected or digest != expected:
        raise Conflict("Held-out evaluation set changed")
    if _order_retry(parent, child_id):
        plan = parent["workflow"]
        if (
            not check
            or check.minimum != plan["minimum"]
            or parent["profile_digest"] != runs.profile_sha256()
            or harness(runs.settings, "sft", True) != ("text", plan["harness_sha256"])
        ):
            raise Conflict("The approved raw order check changed")
    elif check:
        raise Conflict("Held-out evaluation set changed")
    return digest, check


def _retry_check(runs, parent, db, seconds, requests, idle, *, child_id=None):
    """Require an ordinary, fully funded new session and the original test gate."""
    limits = retry_limits(parent, db, child_id=child_id)
    profile = runs.profile
    if (
        not limits
        or not 0 < requests <= limits["serving_requests"]
        or not 0 < seconds <= limits["serving_seconds"]
        or not 0 < idle <= limits["idle_seconds"]
        or not profile.compute.aws
        or profile.customer_cloud
        or parent.get("serving_digest") != runs.serving_digest
        or registered_model(parent) not in [m.model_dump(mode="json") for m in profile.models]
    ):
        raise Conflict("Retry only the original ungraded session within its reviewed limits")
    identifier = parent["id"]
    if (
        runs.journal.operation(db, identifier, "evaluation") is not None
        or db.execute("SELECT 1 FROM managed_endpoints WHERE run_id=?", (identifier,)).fetchone()
    ):
        raise Conflict("A previous evaluation or release prevents a capacity retry")
    original = runs.artifact_access(parent, db=db)
    if not original.compute.aws or original.customer_cloud:
        raise Conflict("The original AWS environment must match")
    # A new reviewed GPU pool has its own rate ceiling and ledger. Keep all
    # other model, storage, network, role, account and worker settings identical.
    if not evaluation_funding.same_retry_location(original, profile):
        raise Conflict("The original AWS environment must match")
    source = runs.current_source(parent, db)
    runs.require_source_policy(source, "sft")
    expected = _ungraded_digest(parent, child_id=child_id)
    digest, check = _retry_split(runs, parent, source, expected, child_id)
    return original.compute.aws, digest, check


def _capacity_check(runs, parent, db, *, funded=None, child=None, matched=False, retry_id=None):
    """Qualify only a private test after SageMaker failed to allocate the endpoint."""
    # A new matched test always uses an ordinary, separately approved private hold.
    # It cannot consume one-off evaluation funding or the original traffic allowance.
    child_id = child["id"] if child is not None else retry_id
    expected = (
        _ungraded_digest(parent) if matched else capacity_test_digest(parent, child_id=child_id)
    )
    if (
        not expected
        or not runs.profile.compute.aws
        or runs.profile.customer_cloud
        or parent.get("serving_digest") != runs.serving_digest
        or registered_model(parent) not in [m.model_dump(mode="json") for m in runs.profile.models]
    ):
        raise Conflict("Choose a synthetic checkpoint that could not obtain evaluation capacity")
    if parent["profile_digest"] == runs.profile_sha256():
        runs.profile_matches(parent, db)
    elif matched:
        # A recovered synthetic checkpoint may be compared under a new
        # private hold. Never move a one-use grant or an inference allowance.
        from .checkpoint_comparison import require_recovered_grade

        runs.journal.profile(db, runs.profile, register=False)
        saved_evaluation.check_destination(
            runs.journal, db, parent, runs.profile, parent["profile_digest"], matched=True
        )
        require_recovered_grade(runs, db, parent)
    else:
        if child is not None:
            runs.profile_matches(child, db)
            if not evaluation_funding.consumed(db, parent, child):
                raise Conflict("Missing approved evaluation after a GPU pool change")
            funded = child["evaluation_funding"]
        evaluation_funding.check_rotation(
            runs.journal, db, parent, runs.profile, (funded or {}).get("source_profile_sha256")
        )
    source = runs.current_source(parent, db)
    profile = runs.artifact_access(parent, db=db)
    # No earlier score exists. The new quote binds the current evaluator and
    # the controller checks its digest again before executing the child.
    digest, check = _retry_split(runs, parent, source, expected, child_id)
    return profile.compute.aws, digest, check


def _review_profile(runs, db, parent):
    """An approved export can buy a new private check in the same AWS boundary."""
    if parent["profile_digest"] == runs.profile_sha256():
        runs.profile_matches(parent, db)
        return
    runs.journal.profile(db, runs.profile, register=False)
    test = saved_evaluation.check_destination(
        runs.journal, db, parent, runs.profile, parent["profile_digest"]
    )
    config = parent["request"]
    source = runs.current_source(parent, db)
    digest, check = review_split(runs, source, config)
    if check or digest != test:
        raise Conflict("Held-out evaluation set changed")
    if config.get("reward_model"):
        request = ManagedRunCreate.model_validate(config)
        model = next(m for m in runs.profile.models if m.name == request.model)
        reward = runs.reward_binding(db, request, source, model, saved_policy=parent)
        if reward != parent.get("reward_binding"):
            raise Conflict("The training reward changed. Review the saved model again.")


def matched_exports(runs, db, parent, peer_id):
    """Check both exports before spending on either. The test has no traffic or release grant."""
    peer = runs.journal.get(peer_id, db)
    spec = matched_evaluation.plan(runs, db, parent, peer)

    def validate(run):
        if run["phase"] == "failed":
            previous, test, _ = _capacity_check(runs, run, db, matched=True)
        else:
            previous, check = approved_export(runs, run, db)
            _review_profile(runs, db, run)
            test = run["result"]["evaluation"].get("dataset_sha256")
            if check:
                raise Conflict("Use the original workflow to verify raw orders")
        if test != spec.test_sha256:
            raise Conflict("The checkpoints no longer share the same held-out test")
        if runs.profile.compute.aws:
            serving_archive_receipt(runs.journal, db, run, previous, runs.profile.compute.aws)
        return previous

    validate(peer)
    return spec, validate(parent), peer


def _retry_prices(rates):
    # Saved-weight retries reserve the full pool rate. Only a ceiling for new
    # training can change independently of the prices and placement they approved.
    if rates is None:
        return None
    if not isinstance(rates, dict):
        raise Conflict("Invalid GPU rate sheet")
    return {k: v for k, v in rates.items() if k != "pinned_training_hourly_usd"}


class SavedServing:
    def __init__(self, runs):
        self.runs = runs

    def finish_capacity_failure(self, db, current):
        """Commit the failed original, its immutable link, and a funded child together."""
        runs = self.runs
        identifier = current["id"]
        child = uuid4()

        def finish(summary):
            return runs.journal.save(
                db,
                current,
                phase="failed",
                result={"cleanup_complete": True, "capacity_retry": summary},
            )

        if current["stop_requested"]:
            return finish({"blocked": "stopped"})
        if time.time() >= current["result"]["lease_expires_at"]:
            return finish({"blocked": "expired"})

        # The ordinary saved-session checks must see a terminal, cleaned parent.
        # Roll back even its forward link if any admission gate fails.
        db.execute("SAVEPOINT capacity_retry")
        parent = finish({"run_id": child.hex})
        try:
            runs.profile_matches(parent, db)
            plan, request = parent["workflow"], parent["request"]
            budget = runs.require_inference_budget(db)
            limits = plan["limits_usd"]
            recorded = parent.get("gpu_rates")
            if (
                _retry_prices(recorded) != _retry_prices(runs.rates)
                or budget_version(
                    budget,
                    limits,
                    request["training_timeout_seconds"],
                    request["serving_seconds"],
                    gpu_rates=recorded,
                )
                != plan["stages"]["budget"]
                or harness(runs.settings, "sft", plan["raw_order_check"])
                != ("text", plan["harness_sha256"])
                or Decimal(limits["capacity_retry"]) != Decimal(request["capacity_retry_usd"])
            ):
                raise Conflict("The approved evaluation or budget changed")
            count = request["serving_requests"]
            target = None if count else "checkpoint"
            idle = parent["idle_seconds"] if count else 0
            _, _, quote = self._review(
                db,
                identifier,
                request["serving_seconds"],
                count,
                idle,
                target=target,
                retry_id=child.hex,
            )
            terms = dict(
                id=child,
                quote_sha256=quote["quote_sha256"],
                serving_seconds=request["serving_seconds"],
                max_serving_usd=limits["capacity_retry"],
            )
            body = (
                ServeSavedModel(**terms, serving_requests=count, idle_seconds=idle)
                if count
                else EvaluateSavedModel(**terms, target="checkpoint")
            )
            self.admit(db, identifier, body, "managed-controller")
        except (KeyError, OSError, ValueError) as exc:
            db.execute("ROLLBACK TO SAVEPOINT capacity_retry")
            parent = finish({"blocked": "budget" if isinstance(exc, CapacityBlocked) else "review"})
        db.execute("RELEASE SAVEPOINT capacity_retry")
        return parent

    def _review(
        self,
        db,
        identifier,
        seconds,
        requests,
        idle=0,
        ready_at=None,
        l4_only=False,
        *,
        target=None,
        match_with=None,
        include_blocked=False,
        shared=False,
        retry_id=None,
    ):
        runs, parent = self.runs, self.runs.journal.get(identifier, db)
        profile = runs.profile
        if (
            not profile
            or not profile.serve_saved
            or runs.placement_blocked()
            or not runs.controller
            or not runs.controller.accepting()
        ):
            raise Conflict("Connect a compatible managed worker before starting inference")
        result, request = parent["result"], parent["request"]
        test_sha = result.get("evaluation", {}).get("dataset_sha256")
        amount = runs._amounts(0, seconds, serving_from=True)["serving"]
        capacity = runs.journal.capacity(db, profile)
        funded = None
        spec = None
        if match_with is not None:
            from .checkpoint_comparison import matched_review

            if target != "checkpoint" or requests:
                raise Conflict("A matched test is only available for a private checkpoint check")
            spec, previous, peer = matched_exports(runs, db, parent, match_with)
            progress = matched_review(runs, db, parent, peer, spec)
            side, other = progress.baseline, progress.candidate
            if "active" in (side.state, other.state):
                raise Conflict("Wait for the private evaluation to finish")
            if side.state == "graded":
                raise Conflict("This checkpoint has already been graded for this pair")
            request = {**request, "evaluation": spec.settings.model_dump(mode="json")}
            test_sha, check = spec.test_sha256, None
        elif target is None and parent["phase"] == "failed":
            if ready_at is not None or l4_only:
                raise Conflict("Retry a capacity failure with an immediate session")
            idle = idle or profile.session_idle(seconds)
            previous, test_sha, check = _retry_check(
                runs, parent, db, seconds, requests, idle, child_id=retry_id
            )
        elif target == "checkpoint" and parent["phase"] == "failed":
            funded = evaluation_funding.matching(db, profile, parent, capacity, seconds, amount)
            previous, test_sha, check = _capacity_check(
                runs, parent, db, funded=funded, retry_id=retry_id
            )
        else:
            previous, check = approved_export(runs, parent, db)
            if target == "checkpoint" and not shared:
                _review_profile(runs, db, parent)
        aws = profile.compute.aws
        if (
            aws
            and aws.customer_preferences
            and parent["source"]["evidence_kind"] == "customer"
            and request["recipe"]["method"] == "grpo"
        ):
            training = ManagedRunCreate.model_validate(request)
            model = next(m for m in profile.models if m.name == training.model)
            runs.reward_binding(db, training, parent["source"], model)
        if (
            seconds > (aws.max_serving_seconds if aws else 86400)
            or requests + request["evaluation"]["max_samples"] > 10000
        ):
            raise Conflict("Choose a shorter session or fewer requests")
        if profile.customer_cluster and (ready_at is not None or l4_only):
            raise Conflict("Start now using the connected cluster's inference pool")
        if target:
            if target not in {"base", "checkpoint"} or requests or idle or ready_at or l4_only:
                raise Conflict("Evaluation leases cannot serve traffic")
            if target == "base":
                if request["recipe"].get("order_balance"):
                    raise Conflict(
                        "A raw base worker cannot reproduce this model's order balance inputs"
                    )
                require_base_worker(aws, runs.serving_digest)
                if profile.customer_cloud:
                    require_model_files(runs.files.starting_folder(parent), aws=True, role="base")
            if not test_sha:
                raise Conflict("No pinned test set is available for this model")
            if parent["model"]["sha256"] == result["artifact"]["model_sha256"]:
                raise Conflict("This checkpoint already has the original weights")
        if idle and not 10 <= idle < seconds:
            raise Conflict("Choose at least 10 idle seconds and less than the session limit")
        if idle > profile.idle_ceiling:
            raise Conflict(f"Choose an idle limit of at most {profile.idle_ceiling} seconds")
        if not target and not idle and ready_at is None:
            idle = profile.session_idle(seconds)
        if selected := request.get("instance_type"):
            if (
                not aws
                or selected not in aws.instance_types
                or (l4_only and selected not in L4_TYPES)
            ):
                raise Conflict("The saved model's GPU selection conflicts with this session")
        if l4_only and not L4_TYPES.intersection(aws.instance_types):
            raise Conflict("This workspace has no approved L4 instance")
        if active_session(db, parent):
            raise Conflict(
                "This model already has a serving session. Open its run to check progress"
            )
        archive = serving_archive_receipt(runs.journal, db, parent, previous, aws) if aws else None
        budget = runs.require_inference_budget(db)
        per_request = Decimal(budget["config"]["reserve_per_request_usd"])
        # A recheck never publishes an endpoint or consumes a traffic slot.
        if not target and budget["pending"] >= budget["config"]["max_concurrency"]:
            raise Conflict("The inference budget has no free request slots. Wait and check again.")
        if not target and not budget["can_dispatch"] and (not include_blocked or not requests):
            raise Conflict("The inference budget cannot cover this request count")
        rate = profile.compute.full_hourly_usd
        # Check the full request allowance and GPU time against each monthly
        # limit once. Evaluation-only sessions still require compute.
        blocked = runs.review_capacity(
            runs.funding_blocks(db, amount, budget, requests),
            capacity,
            amount,
            include_blocked,
            evaluation=funded,
        )
        review = {
            "run_id": identifier,
            "artifact_sha256": result["artifact"]["sha256"],
            "serving_seconds": seconds,
            "serving_requests": requests,
            "max_serving_usd": str(amount),
            "hourly_usd": str(rate),
            "max_concurrency": aws.inference_width(
                {"request": {**request, "serving_requests": requests}}
            )
            if aws
            else 1,
            **({"instance_type": selected} if selected else {}),
            "original_startup_ms": recorded_startup_ms(parent),
            **({"serving_digest": runs.serving_digest} if runs.serving_digest else {}),
            **({"gpu_rates": runs.rates} if runs.rates else {}),
            "cleanup_seconds": aws.cleanup_seconds if aws else 0,
            "inference_reserve_per_request_usd": str(per_request),
        }
        pricing = session_pricing(
            seconds=seconds,
            cleanup=review["cleanup_seconds"],
            overhead=profile.compute.per_run_overhead_usd,
            hourly=rate,
            instances=aws.instance_types if aws else [],
            prices=runs.rates["serving"] if runs.rates else None,
            selected=selected,
            l4_only=l4_only,
        )
        if pricing:
            review["session_pricing"] = pricing
        if profile.customer_cloud:
            review["customer_compute"] = profile.customer_cloud.summary()
            review["execution"] = profile.compute.backend
            review["profile_sha256"] = runs.profile_sha256()
        if target:
            review.update(
                target=target,
                base_sha256=parent["model"]["sha256"],
                checkpoint_sha256=result["artifact"]["model_sha256"],
                test_sha256=test_sha,
                metric=request["evaluation"]["metric"],
                max_samples=request["evaluation"]["max_samples"],
                max_concurrency=0,
            )
        if (
            target == "checkpoint"
            and not shared
            and (parent["phase"] == "stopped" or spec is not None)
            and parent["profile_digest"] != runs.profile_sha256()
        ):
            review.update(
                source_profile_sha256=parent["profile_digest"], profile_sha256=runs.profile_sha256()
            )
        if spec:
            review["matched_test"] = spec.model_dump(mode="json")
            if progress.max_input_tokens is not None:
                review["max_input_tokens"] = progress.max_input_tokens
            review["previous_attempt"] = side.evaluation_run_id
            count = 2 if other.state in ("ready", "retry") else 1
            review["remaining_checks"] = count
            review["remaining_hold_usd"] = format(count * amount, ".6f")
            # No reservation for a second job. Show a preflight for the pair at
            # the same duration and recheck the exact balance before each start.
            review["pair_fits_budget"] = not runs.review_capacity(
                runs.funding_blocks(db, count * amount, budget, 0),
                capacity,
                count * amount,
                True,
            )
        review.update(warm_schedule(result, ready_at, seconds, idle))
        if l4_only:
            review["l4_only"] = True
        if idle:
            review["idle_seconds"] = idle
        if target == "checkpoint" and not spec and not shared and parent["phase"] == "stopped":
            # An ordinary quote opened from a comparison becomes stale as soon as
            # another operator finishes a reusable grade, even at the same price.
            if previous_grade := latest_evaluation_id(db, parent):
                review["previous_grade"] = previous_grade
        if blocked:
            # A blocked preview never has the start token that submit requires.
            inference = per_request * requests
            fit = serving_fit(requests, inference, amount, blocked["launch_blockers"])
            return (
                parent,
                archive,
                {
                    **review,
                    **blocked,
                    "action": "blocked",
                    "reserved": False,
                    "inference_hold_usd": format(inference, ".6f"),
                    "total_hold_usd": format(amount + inference, ".6f"),
                    **({"request_fit": fit} if fit else {}),
                },
            )
        # A new session runs the held-out check again, even with the same weights.
        gate = harness(runs.settings, request["recipe"]["method"], check is not None)
        terms = [profile.model_dump(mode="json"), parent["digest"], budget["digest"], gate, review]
        first_evaluation = False
        if not spec and target == "checkpoint" and parent["phase"] == "failed":
            # Another operator may have already finished the first check. A
            # subsequent evaluation needs a fresh quote, even at the same price.
            if previous_grade := latest_evaluation_id(db, parent):
                terms.append({"previous_grade": previous_grade})
            else:
                first_evaluation = True
        if spec:
            terms.append(peer["digest"])
        if funded:
            terms.append(funded["approval_sha256"])
        digest = sha(encode(terms))
        if first_evaluation:
            review["first_evaluation"] = True
        return parent, archive, {**review, "quote_sha256": digest}

    @staticmethod
    def _warm_offer(info, identifier, ready_at=None, l4_only=False, *, include_blocked=False):
        state = info["serving"]
        if state.get("evaluation_only"):
            raise Conflict("An evaluation is in progress. Check the run before starting inference.")
        if info.get("serving_session") or state.get("session_id"):
            # A stopped or failed session can still own the slot while
            # cleanup runs. Its missing hardware is not a GPU mismatch.
            if not state.get("session_id"):
                raise Conflict("The session is closing or unavailable. Check its run status.")
            if l4_only and not state.get("l4_only") and state.get("instance") not in L4_TYPES:
                raise Conflict("Existing session is not verified for L4")
            if ready_at is not None and state.get("ready_at") != ready_at:
                raise Conflict("A session already exists. Open it to review its limits")
            if state["available"]:
                action = "reuse"
            elif state.get("session_phase") in {
                "queued",
                "staging",
                "candidate",
                "evaluating",
            }:
                action = "wait"
            elif include_blocked and state.get("session_phase") == "serving":
                # The GPU can still be billable even when the endpoint rejects work.
                # Show the existing session without offering it for reuse.
                action = "inspect"
            else:
                raise Conflict("A session exists but cannot accept requests")
            # Existing limits always win. Never return a start token here.
            return {
                "action": action,
                "run_id": identifier,
                "artifact_sha256": info["artifact_sha256"],
                "serving": state,
                "additional_compute_hold_usd": "0",
            }
        return None

    def match(self, db, request, plan, source, check):
        """Suggest one verified model in the preview snapshot. Never mint a start token."""
        from .model_inventory import ModelInventory

        if not self.runs.profile.serve_saved or "evaluation" not in plan["stages"]:
            return {}
        if check and check.minimum is None:
            return {}
        # Search beyond the recent runs page. Use the evaluation index to narrow
        # candidates, then verify the signed-off inputs and journal independently.
        rows = db.execute(
            """SELECT id FROM managed_runs WHERE tenant=? AND phase IN ('serving','stopped')
               AND CASE WHEN json_valid(body)
                        THEN json_extract(body, '$.workflow.stages.evaluation') END=?
               AND json_valid(body)
               AND json_type(body,'$.serving_from') IS NULL
               AND json_type(body,'$.result.evaluation.gate_passed')='true'
               ORDER BY (phase='serving' OR id IN (
                    SELECT CASE WHEN json_valid(body)
                              THEN json_extract(body,'$.serving_from.run_id') END
                    FROM managed_runs WHERE tenant=?
                    AND phase IN ('queued','staging','candidate','evaluating','serving')
               )) DESC, rowid DESC LIMIT 10""",
            (self.runs.settings.tenant, plan["stages"]["evaluation"], self.runs.settings.tenant),
        )
        inventory = ModelInventory(self.runs)
        choice = None
        for row in rows:
            try:
                parent = self.runs.journal.get(row["id"], db)
                receipt = parent["result"]["evaluation"]
                if (
                    "serving_from" in parent
                    or parent["source"] != source
                    or any(
                        parent["workflow"]["stages"][s] != plan["stages"][s]
                        for s in ("data", "training", "evaluation")
                    )
                    or receipt.get("gate_passed") is not True
                    or receipt["dataset_sha256"] != plan["test_file_sha256"]
                    or (check and not check.passes(receipt))
                ):
                    continue
                if parent.get("customer_compute") or self.runs.profile.customer_cloud:
                    original = self.runs.journal.saved_profile(db, parent)
                    if original.customer_cloud != self.runs.profile.customer_cloud:
                        continue
                info = inventory.describe(parent, db)
                if info["kind"] != "causal-lm" or not info["access"]["allowed"]:
                    continue
                if parent["phase"] == "stopped" and not parent["result"].get("cleanup_complete"):
                    continue
                candidate = dict(
                    run_id=parent["id"],
                    artifact_sha256=info["artifact_sha256"],
                    compute_hold_usd="0.000000",
                )
                if not request.serving_requests:
                    return {"saved_model": dict(candidate, action="saved")}
                if warm := self._warm_offer(info, parent["id"]):
                    state = warm["serving"]
                    session = self.runs.journal.get(state["session_id"], db)
                    if session["workflow"]["stages"]["evaluation"] != plan["stages"]["evaluation"]:
                        continue
                    candidate.update(action=warm["action"], session_id=state["session_id"])
                    if candidate["action"] == "reuse":
                        return {"saved_model": candidate}
                    if not choice or choice["action"] == "start":
                        choice = candidate
                elif not choice:
                    _, _, quote = self._review(
                        db, parent["id"], request.serving_seconds, request.serving_requests
                    )
                    candidate.update(
                        action="start",
                        compute_hold_usd=quote["max_serving_usd"],
                        serving_seconds=request.serving_seconds,
                        serving_requests=request.serving_requests,
                    )
                    choice = candidate
            except (KeyError, TypeError, ValueError, Conflict, OSError):
                # An unusable historical record never grants access or blocks a fresh preview.
                continue
        return {"saved_model": choice} if choice else {}

    def quote(
        self,
        identifier,
        seconds,
        requests,
        idle=0,
        prefer_warm=False,
        ready_at=None,
        l4_only=False,
        *,
        include_blocked=False,
    ):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            if prefer_warm:
                from .model_inventory import ModelInventory

                parent = self.runs.journal.get(identifier, db)
                if "serving_from" in parent:
                    raise Conflict("Use the original training run ID")
                info = ModelInventory(self.runs).describe(parent, db)
                if not info["access"]["allowed"]:
                    raise Conflict("The saved model is unavailable")
                if warm := self._warm_offer(
                    info, identifier, ready_at, l4_only, include_blocked=include_blocked
                ):
                    # A queued session must match the active operator too, even before
                    # it has an endpoint that can be checked for readiness.
                    session = self.runs.journal.get(warm["serving"]["session_id"], db)
                    current = self.runs.profile
                    if (
                        current is None
                        or session["profile_digest"] != self.runs.profile_sha256()
                        or bool(current.customer_cloud) != bool(parent.get("customer_compute"))
                    ):
                        raise Conflict("The serving account changed. Check the active session.")
                    if parent.get("customer_compute"):
                        profile = self.runs.journal.saved_profile(db, parent)
                        if not profile.customer_cloud or (
                            profile.customer_cloud.summary() != parent["customer_compute"]
                        ):
                            raise Conflict("The serving account changed. Check the saved run.")
                        warm["customer_compute"] = parent["customer_compute"]
                        warm["execution"] = profile.compute.backend
                        if profile.customer_cloud != current.customer_cloud:
                            raise Conflict("The serving account changed. Check the active session.")
                        warm["profile_sha256"] = session["profile_digest"]
                    return warm
            quote = self._review(
                db,
                identifier,
                seconds,
                requests,
                idle,
                ready_at,
                l4_only,
                include_blocked=include_blocked,
            )[2]
            if prefer_warm and "launch_blocked" not in quote:
                return {
                    "action": "start",
                    "max_output_tokens": parent["request"]["evaluation"]["max_tokens"],
                    **quote,
                }
            return quote

    def quote_evaluation(
        self, identifier, target, seconds, *, include_blocked=False, match_with=None
    ):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            return self.review_evaluation(
                db,
                identifier,
                target,
                seconds,
                include_blocked=include_blocked,
                match_with=match_with,
            )

    def review_evaluation(
        self, db, identifier, target, seconds, *, include_blocked, match_with=None
    ):
        """Review inside the caller's transaction, including when pricing a whole dataset."""
        parent, _, quote = self._review(
            db,
            identifier,
            seconds,
            0,
            target=target,
            include_blocked=include_blocked,
            match_with=match_with,
        )
        if not include_blocked:
            return quote
        # Advisory only. Submission still repeats the original price and admission checks.
        # Do not recommend less time than the saved startup and grading measurements.
        result = parent["result"]
        startup = quote["original_startup_ms"] or 0
        grading = result.get("evaluation", {}).get("evaluation_elapsed_ms") or 0
        if any(
            type(value) not in (int, float) or not math.isfinite(value) or value < 0
            for value in (startup, grading)
        ):
            # Older records can lack usable timing. Preserve the limits without guessing.
            return quote
        minimum = max(MIN_STAGE_SECONDS, math.ceil((startup + grading) / 1000))
        quote["evaluation_floor_seconds"] = minimum
        if quote.get("action") == "blocked":
            fit = evaluation_budget(
                seconds,
                quote["launch_blockers"],
                minimum=minimum,
                rate=self.runs.profile.compute.full_hourly_usd,
                overhead=self.runs.profile.compute.per_run_overhead_usd,
                cleanup=quote["cleanup_seconds"],
            )
            if fit:
                quote["evaluation_budget"] = fit
        return quote

    def submit(self, identifier, body: ServeSavedModel | EvaluateSavedModel, actor):
        self.runs.check_new_destination(body.id.hex)
        with self.runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            result = self.admit(db, identifier, body, actor)
        self.runs.controller.wake()
        return result

    def admit(self, db, identifier, body, actor, *, share=None):
        """Admit under the caller's write lock so a grant and the hold commit together."""
        runs = self.runs
        target = body.target if isinstance(body, EvaluateSavedModel) else None
        match_with = body.match_with.hex if target and body.match_with else None
        if share is not None and match_with:
            raise Conflict("Run matched tests in the original workspace")
        requests = 0 if target else body.serving_requests
        # Preserve idempotency for pre-idle-timeout requests.
        request_body = body.model_dump(mode="json", exclude_defaults=True)
        if share is not None:
            request_body["share"] = share
        digest = sha(
            encode({"evaluate" if target else "serve": identifier, "request": request_body})
        )
        existing = runs.journal.existing(db, body.id.hex, digest)
        if existing:
            return runs.public(existing)
        parent, archive, quote = self._review(
            db,
            identifier,
            body.serving_seconds,
            requests,
            0 if target else body.idle_seconds,
            None if target else body.ready_at,
            False if target else body.l4_only,
            target=target,
            match_with=match_with,
            shared=share is not None,
            retry_id=body.id.hex,
        )
        if body.quote_sha256 != quote["quote_sha256"] or body.max_serving_usd != Decimal(
            quote["max_serving_usd"]
        ):
            raise Conflict("Review the current serving limits and cost before starting")
        request = ManagedRunCreate.model_validate(
            {
                **parent["request"],
                **({"evaluation": quote["matched_test"]["settings"]} if match_with else {}),
                "id": body.id,
                "max_training_usd": 0,
                "capacity_retry_usd": None,
                "serving_seconds": body.serving_seconds,
                "serving_requests": requests,
                "max_serving_usd": body.max_serving_usd,
            }
        )
        link = {
            "run_id": identifier,
            "parent_digest": parent["digest"],
            "submission_sha256": digest,
            **warm_options(quote),
        }
        if target is None and parent["phase"] == "failed":
            if share is not None:
                raise Conflict("Retry the saved session only in its original workspace")
            link["capacity_retry"] = True
        if parent["result"].get("capacity_retry", {}).get("run_id") == body.id.hex:
            link["start_before"] = parent["result"]["lease_expires_at"]
        if share is not None:
            link["checkpoint_share"] = share
        if target:
            link["evaluation_only"] = target
        if "source_profile_sha256" in quote:
            link["source_profile_sha256"] = quote["source_profile_sha256"]
        if match_with:
            spec = matched_evaluation.MatchPlan.model_validate(quote["matched_test"])
            link.update(spec.binding(match_with, quote.get("max_input_tokens")))
        if quote.get("idle_seconds"):
            link["idle_seconds"] = quote["idle_seconds"]
        if archive is None:
            link["artifact_sha256"] = quote["artifact_sha256"]
        else:
            link.update(archive_sha256=archive["sha256"], archive_bytes=archive["bytes"])
            if "output_etag" in archive:
                link["output_etag"] = archive["output_etag"]
        run = runs._admit(db, request, actor, serving_from=link)
        if "start_before" in link:
            if "evaluation_funding" in run:
                raise Conflict("Automatic retries must use the original compute allowance")
            if (
                run["workflow"]["stages"]["evaluation"]
                != parent["workflow"]["stages"]["evaluation"]
            ):
                raise Conflict("Automatic retries must keep the approved evaluation")
        if run["source"] != parent["source"]:
            raise Conflict("The saved model's source changed")
        return runs.public(run)

    def stage(self, run):
        link = run["serving_from"]
        runs = self.runs
        parent = runs.journal.get(link["run_id"])
        if parent["digest"] != link["parent_digest"] or parent["source"] != run["source"]:
            raise Conflict("Source training run changed")
        runs.artifact_access(parent, verify_files=True)
        _, digest = runs.files.held_out(run)
        target = link.get("evaluation_only")
        if "match_with" in link or saved_evaluation.requires_review(parent, run):
            with runs.store.connection() as db:
                db.execute("BEGIN")
                runs.profile_matches(run, db)
                if saved_evaluation.requires_review(parent, run):
                    saved_evaluation.verify_child(runs.journal, db, parent, run)
                if "match_with" in link:
                    spec, _, peer = matched_exports(runs, db, parent, link["match_with"])
                    matched_evaluation.verify(run, parent, peer, spec)
                    expected = spec.test_sha256
                else:
                    previous, _ = approved_export(runs, parent, db)
                    _review_profile(runs, db, parent)
                    serving_archive_receipt(
                        runs.journal, db, parent, previous, runs.profile.compute.aws
                    )
                    expected = parent["result"]["evaluation"]["dataset_sha256"]
        elif link.get("capacity_retry"):
            if target or "checkpoint_share" in link or run["model"] != parent["model"]:
                raise Conflict("The capacity retry target changed")
            request = run["request"]
            if (
                request["evaluation"] != parent["request"]["evaluation"]
                or request["recipe"] != parent["request"]["recipe"]
                or request.get("instance_type") != parent["request"].get("instance_type")
            ):
                raise Conflict("The capacity retry contract changed")
            with runs.store.connection() as db:
                db.execute("BEGIN")
                runs.profile_matches(run, db)
                _, expected, _ = _retry_check(
                    runs,
                    parent,
                    db,
                    request["serving_seconds"],
                    request["serving_requests"],
                    link["idle_seconds"],
                    child_id=run["id"],
                )
        elif target == "checkpoint" and parent["phase"] == "failed":
            with runs.store.connection() as db:
                db.execute("BEGIN")
                _, expected, _ = _capacity_check(runs, parent, db, child=run)
        else:
            expected = parent["result"]["evaluation"]["dataset_sha256"]
        if expected != digest:
            raise Conflict("Held-out evaluation set changed")
        backend = runs.controller.backend
        if target:
            if run["request"]["serving_requests"] or run["model"] != parent["model"]:
                raise Conflict("The evaluation target changed")
        staged = {}
        if runs.profile.customer_cluster:
            if (
                target == "base"
                or link.get("artifact_sha256") != parent["result"]["artifact"]["sha256"]
            ):
                raise Conflict("The approved cluster checkpoint changed")
            staged["checkpoint_binding"] = runs.files.stage_checkpoint(run, parent)
        elif target != "base":
            backend.storage.check_saved_archive(run)
        runs.controller.check(run["id"])
        plain_path(runs.files.folder(run["id"]) / "control").mkdir(
            mode=0o700, parents=True, exist_ok=True
        )
        return {
            "artifact": base_identity(parent) if target == "base" else parent["result"]["artifact"],
            **staged,
            "candidate_url": backend.candidate_url(run),
            "lease_expires_at": int(time.time()) + run["request"]["serving_seconds"],
        }


def idle_limit(run):
    if "serving_from" in run:
        return run["serving_from"].get("idle_seconds")
    return run.get("idle_seconds")


def idle_deadline(db, run):
    """Start the idle clock at publication and reset only after a request settles."""
    limit = idle_limit(run)
    if not limit or run["phase"] != "serving":
        return None
    activity = db.execute(
        """SELECT COUNT(*) FILTER (WHERE status='pending') AS pending,
                  MAX(json_extract(body,'$.finished_at')) AS latest
           FROM inference_requests WHERE endpoint=?""",
        (run["result"]["endpoint"]["model"],),
    ).fetchone()
    if activity["pending"]:
        return None
    start = activity["latest"] or run["updated_at"]
    return datetime.fromisoformat(start).timestamp() + limit


def latest_evaluation_id(db, parent, *, base=False):
    """Most recently admitted graded child. Callers must verify its receipt before display."""
    row = db.execute(
        """SELECT id FROM managed_runs WHERE tenant=? AND CASE WHEN json_valid(body)
           THEN json_extract(body, '$.serving_from.run_id')=?
           AND json_extract(body, '$.serving_from.match_with') IS NULL
           AND CASE WHEN json_extract(body, '$.serving_from.evaluation_only') = 'base'
               THEN 1 ELSE 0 END=?
           AND json_type(body, '$.result.evaluation')='object' END
           ORDER BY rowid DESC LIMIT 1""",
        (parent["tenant"], parent["id"], base),
    ).fetchone()
    return row["id"] if row else None


def active_session(db, parent):
    # Avoid parsing the full run history once for each item on a model page.
    marks = ",".join("?" for _ in TERMINAL)
    row = db.execute(
        f"SELECT id FROM managed_runs WHERE tenant=? AND phase NOT IN ({marks}) "
        "AND CASE WHEN json_valid(body) THEN json_extract(body, '$.serving_from.run_id')=? END "
        "LIMIT 1",
        (parent["tenant"], *TERMINAL, parent["id"]),
    ).fetchone()
    return row["id"] if row else None
