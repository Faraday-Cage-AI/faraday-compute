"""Start a fresh serving lease for an already evaluated SageMaker artifact."""

import time
from decimal import ROUND_CEILING, Decimal

from .managed_models import ManagedRunCreate, ServeSavedModel
from .managed_store import TERMINAL
from .model_snapshot import plain_path
from .source_data import encode, sha
from .store import Conflict


class SavedServing:
    def __init__(self, runs):
        self.runs = runs

    def _review(self, db, identifier, seconds, requests):
        runs, parent = self.runs, self.runs.journal.get(identifier, db)
        profile = runs.profile
        if (
            not profile
            or not profile.compute.aws
            or not runs.controller
            or not runs.controller.accepting()
        ):
            raise Conflict("Connect a managed SageMaker worker before starting inference")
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
        aws, previous = profile.compute.aws, original.compute.aws
        if (
            not previous
            or profile.project != original.project
            or profile.compute.shared_root != original.compute.shared_root
            or any(
                getattr(aws, k) != getattr(previous, k)
                for k in ("account_id", "region", "bucket", "prefix", "enable_thinking")
            )
            or parent["model"] not in [m.model_dump(mode="json") for m in profile.models]
            or (aws.synthetic_only and parent["source"]["evidence_kind"] != "synthetic")
        ):
            raise Conflict("The current workspace cannot serve these saved weights")
        if (
            seconds > aws.max_serving_seconds
            or requests + request["evaluation"]["max_samples"] > 10000
        ):
            raise Conflict("Choose a shorter session or fewer requests")
        if active_session(db, parent):
            raise Conflict(
                "This model already has a serving session. Open its run to check progress"
            )
        op = runs.journal.operation(db, identifier, "candidate/Archive")
        if not op or not op.get("receipt"):
            raise Conflict("This model has no verified serving archive")
        archive = op["contract"]
        prefix = f"{aws.prefix}/{parent['tenant']}/runs/{identifier}/serving"
        if (
            archive not in result["candidate_operations"]
            or archive["run_id"] != identifier
            or archive["kind"] != "Archive"
            or op["receipt"] != {**archive, "uid": archive["sha256"]}
            or not 0 < archive["bytes"] <= min(aws.max_artifact_bytes, 5 * 1024**3)
            or archive["key"] != f"{prefix}/{archive['sha256']}/model.tar.gz"
        ):
            raise Conflict("Saved serving archive does not match the published model")
        budget = runs.inference.budgets.summary(db, profile.inference_budget)
        per_request = Decimal(budget["config"]["reserve_per_request_usd"])
        if (
            not budget["can_dispatch"]
            or budget["config"]["project"] != profile.project
            or per_request * requests > Decimal(budget["available_usd"])
        ):
            raise Conflict("The inference budget cannot cover this request count")
        rate = profile.compute.full_hourly_usd
        amount = (
            Decimal(seconds + aws.cleanup_seconds) * rate / 3600
            + profile.compute.per_run_overhead_usd
        ).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
        runs.journal.check_capacity(db, profile, amount)
        review = {
            "run_id": identifier,
            "artifact_sha256": result["artifact"]["sha256"],
            "serving_seconds": seconds,
            "serving_requests": requests,
            "max_serving_usd": str(amount),
            "hourly_usd": str(rate),
            "max_concurrency": aws.inference_width(
                {"request": {**request, "serving_requests": requests}}
            ),
            "original_startup_ms": result.get("endpoint_startup_ms"),
            **({"serving_digest": runs.serving_digest} if runs.serving_digest else {}),
            **({"gpu_rates": runs.rates} if runs.rates else {}),
            "cleanup_seconds": aws.cleanup_seconds,
            "inference_reserve_per_request_usd": str(per_request),
        }
        digest = sha(
            encode([profile.model_dump(mode="json"), parent["digest"], budget["digest"], review])
        )
        return parent, archive, {**review, "quote_sha256": digest}

    def quote(self, identifier, seconds, requests):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            return self._review(db, identifier, seconds, requests)[2]

    def submit(self, identifier, body: ServeSavedModel, actor):
        runs = self.runs
        digest = sha(encode({"serve": identifier, "request": body.model_dump(mode="json")}))
        with runs.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = runs.journal.existing(db, body.id.hex, digest)
            if existing:
                return runs.public(existing)
            parent, archive, quote = self._review(
                db, identifier, body.serving_seconds, body.serving_requests
            )
            if body.quote_sha256 != quote["quote_sha256"] or body.max_serving_usd != Decimal(
                quote["max_serving_usd"]
            ):
                raise Conflict("Review the current serving limits and cost before starting")
            request = ManagedRunCreate.model_validate(
                {
                    **parent["request"],
                    "id": body.id,
                    "max_training_usd": 0,
                    "serving_seconds": body.serving_seconds,
                    "serving_requests": body.serving_requests,
                    "max_serving_usd": body.max_serving_usd,
                }
            )
            link = {
                "run_id": identifier,
                "parent_digest": parent["digest"],
                "submission_sha256": digest,
                "archive_sha256": archive["sha256"],
                "archive_bytes": archive["bytes"],
            }
            run = runs._admit(db, request, actor, serving_from=link)
            if run["source"] != parent["source"]:
                raise Conflict("The saved model's source changed")
        runs.controller.wake()
        return runs.public(run)

    def stage(self, run):
        link = run["serving_from"]
        runs = self.runs
        parent = runs.journal.get(link["run_id"])
        if parent["digest"] != link["parent_digest"] or parent["source"] != run["source"]:
            raise Conflict("Source training run changed")
        runs.artifact_access(parent, verify_files=True)
        _, digest = runs.files.held_out(run)
        if parent["result"]["evaluation"]["dataset_sha256"] != digest:
            raise Conflict("Held-out evaluation set changed")
        backend = runs.controller.backend
        backend.storage.check_saved_archive(run)
        runs.controller.check(run["id"])
        plain_path(runs.files.folder(run["id"]) / "control").mkdir(
            mode=0o700, parents=True, exist_ok=True
        )
        return {
            "artifact": parent["result"]["artifact"],
            "candidate_url": backend.candidate_url(run),
            "lease_expires_at": int(time.time()) + run["request"]["serving_seconds"],
        }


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
