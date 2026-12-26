"""Customer-owned trained artifacts, separate from live inference and compute plans.

Per Datta, Compute build chat, 9 December 2026: make owning trained models and
using inference straightforward. Listing models never starts or probes a provider.
"""

import time
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import Field, TypeAdapter

from .checkpoint_comparison import (
    MAX_CANDIDATES,
    BaseCheck,
    Comparison,
    ComparisonTable,
    MatchedReview,
    compare_base,
    compare_many,
    compare_matched,
    compare_models,
    latest_recheck,
    recheck_score,
)
from .db import DatabaseError
from .evaluation_cases import evaluation_summary
from .inference_budget import BudgetUnavailable
from .inference_funding import FundingPreview
from .learning_models import Contract, Digest, Name
from .managed_runs import compute_estimates
from .managed_serving import (
    active_session,
    capacity_test_digest,
    idle_deadline,
    idle_limit,
    recorded_startup_ms,
    retry_limits,
    serving_archive_receipt,
    warm_options,
)
from .models import TrainingMethod
from .source_data import encode, sha
from .store import Conflict, now

DIGEST = TypeAdapter(Digest)


class ModelFilters(Contract):
    """Exact constraints. Membership and project come from the operator."""

    dataset_id: Digest | None = None
    base_model: Name | None = None
    kind: Literal["causal-lm", "reward-model"] | None = None
    method: TrainingMethod | None = None
    evaluation: Literal["passed", "failed", "unscored"] | None = None
    project: Name | None = None
    owner: Literal["mine", "operator", "unknown"] | None = None
    lora_rank: Annotated[int, Field(ge=1, le=128)] | None = None
    evidence_kind: Literal["synthetic", "customer"] | None = None
    starting_point: Literal["base", "checkpoint"] | None = None


class InventoryQuery(ModelFilters):
    before: Annotated[int, Field(ge=1, lt=2**63)] | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 50
    query: Annotated[str, Field(max_length=120)] = ""


class CheckpointMetadata(Contract):
    project: Name
    owner: Literal["mine", "member", "operator", "unknown"]
    lora_rank: Annotated[int, Field(strict=True, ge=1, le=128)] | None
    evidence_kind: Literal["synthetic", "customer"]
    starting_point: Literal["base", "checkpoint"]


def training_limits(recipe):
    """Expose only recorded limits, without applying today's defaults to older runs."""
    return {
        key: value
        for key, low, high in (("max_length", 16, 32768), ("sample_every_steps", 1, 9999))
        if type(value := recipe.get(key)) is int and low <= value <= high
    }


def _metadata(run, profile, member_id):
    # Only use the original admission. A retry, download or serving session
    # never transfers ownership. Historical actor strings are not identities.
    submitter = run.get("submitted_by")
    if submitter is None:
        owner = "unknown"
    elif submitter == "operator":
        owner = "operator"
    else:
        owner = "mine" if member_id and submitter == member_id else "member"
    return CheckpointMetadata(
        owner=owner,
        project=profile.project,
        lora_rank=run["request"]["recipe"].get("lora_rank"),
        evidence_kind=run["source"]["evidence_kind"],
        starting_point="checkpoint" if run["request"].get("weights_from") else "base",
    ).model_dump()


_SCOPED = {"owner", "project", "lora_rank", "evidence_kind", "starting_point"}


def matches_dataset(item, dataset_id):
    """A dataset comparison may only use an authorized export from this exact version."""
    source = item["source"]
    return (
        item["access"].get("allowed") is True
        and not item.get("serving_from")
        and source.get("kind") == "datasets"
        and source.get("id") == dataset_id
    )


# Only these fixed expressions are interpolated. All user input is bound separately.
_FILTER_COLUMNS = {
    "base_model": "json_extract(body, '$.request.model')",
    "kind": "json_extract(body, '$.result.artifact.kind')",
    "method": "json_extract(body, '$.request.recipe.method')",
    "lora_rank": "json_extract(body, '$.request.recipe.lora_rank')",
    "evidence_kind": "json_extract(body, '$.source.evidence_kind')",
    "starting_point": (
        "CASE WHEN json_type(body, '$.request.weights_from')='object' "
        "THEN 'checkpoint' ELSE 'base' END"
    ),
    "project": (
        "SELECT CASE WHEN json_valid(p.body) THEN json_extract(p.body, '$.project') END "
        "FROM managed_profiles p WHERE p.name=managed_runs.profile AND p.tenant=managed_runs.tenant"
    ),
    # json_extract alone treats boolean true and integer 1 as equivalent.
    "evaluation": (
        "CASE json_type(body, '$.result.evaluation.gate_passed') "
        "WHEN 'true' THEN 'passed' WHEN 'false' THEN 'failed' ELSE 'unscored' END"
    ),
}
_SEARCH_FIELDS = (
    "$.request.name",
    "$.request.model",
    "$.source.name",
    "$.source.id",
    "$.result.artifact.sha256",
    "$.result.artifact.model_sha256",
)


class ModelInventory:
    def __init__(self, runs, *, member_id=None):
        self.runs = runs
        self.member_id = member_id

    def serving(self, db, run, source_usable, funding=None):
        endpoint = run["result"].get("endpoint", {}).get("model")
        result = {
            "model": endpoint,
            "available": False,
            "state": "not_serving",
            "expires_at": run["result"].get("lease_expires_at"),
        }
        if (
            source_usable
            and not run["stop_requested"]
            and run["phase"] in {"queued", "staging", "candidate", "evaluating", "serving"}
        ):
            result.update(session_phase=run["phase"], session_id=run["id"])
            result.update(warm_options(run.get("serving_from", {})))
            if target := run.get("serving_from", {}).get("evaluation_only"):
                result.update(evaluation_only=target)
        if not endpoint:
            return result
        if not source_usable:
            return {**result, "state": "source_blocked"}
        if run["stop_requested"] or run["phase"] != "serving":
            return result
        if not result["expires_at"] or time.time() >= result["expires_at"]:
            return {**result, "state": "expired"}
        deadline = idle_deadline(db, run)
        if deadline is not None and time.time() >= deadline:
            return {**result, "state": "expired"}
        if limit := idle_limit(run):
            result.update(idle_seconds=limit, idle_expires_at=deadline)
        usage = run["result"].get("serving_usage", {})
        price = compute_estimates(run).get("serving", {}).get("hourly_usd")
        if usage.get("instance"):
            result["instance"] = usage["instance"]
        if price:
            result["hourly_usd"] = str(price)
        if startup := recorded_startup_ms(run):
            result["startup_ms"] = startup
        controller = self.runs.controller
        if not controller or not controller.accepting():
            return {**result, "state": "controller_unavailable"}
        if (
            not self.runs.profile
            or sha(encode(self.runs.profile.model_dump(mode="json"))) != run["profile_digest"]
        ):
            return {**result, "state": "controller_unavailable"}
        mapping = db.execute(
            "SELECT run_id FROM managed_endpoints WHERE endpoint=?", (endpoint,)
        ).fetchone()
        row = db.execute("SELECT * FROM inference_endpoints WHERE name=?", (endpoint,)).fetchone()
        if not mapping or mapping["run_id"] != run["id"] or row is None:
            return {**result, "state": "unavailable"}
        try:
            target = self.runs.inference._describe(db, row)
            if not target["enabled"]:
                return {**result, "state": "paused"}
            # IAM endpoints intentionally have no API-key credential. Live AWS
            # readiness is checked before inference, never by this listing.
            if not target["config"].get("aws") and not target["credential_configured"]:
                return {**result, "state": "credentials_unavailable"}
            budget = target["budget"]
            if not budget or not budget["can_dispatch"]:
                return {**result, "state": "budget_unavailable"}
            if target["requests_remaining"] < 1:
                return {**result, "state": "request_limit", "requests_remaining": 0}
            target = (funding or FundingPreview(db)).describe(target)
            result.update(
                funded_requests=target["funded_requests"], funding_limit=target["funding_limit"]
            )
            if not target["funded_requests"]:
                return {**result, "state": "budget_unavailable"}
            hold = budget["config"]["reserve_per_request_usd"]
            remaining = int(Decimal(budget["available_usd"]) // Decimal(hold))
            if "monthly_available_usd" in target:
                remaining = min(
                    remaining, int(Decimal(target["monthly_available_usd"]) // Decimal(hold))
                )
            result.update(
                requests_remaining=target["requests_remaining"],
                budget_requests_remaining=remaining,
                request_hold_usd=hold,
                max_output_tokens=target["config"]["limits"]["max_output_tokens"],
                max_concurrency=target["config"]["limits"]["max_concurrency"],
                max_batch_size=0
                if target["pending"]
                else min(
                    self.runs.batch_limit(run),
                    target["requests_remaining"],
                    remaining,
                    budget["config"]["max_concurrency"] - budget["pending"],
                ),
                in_flight=target["pending"],
            )
            if target["pending"] >= result["max_concurrency"]:
                return {**result, "state": "busy"}
        except BudgetUnavailable:
            return {**result, "state": "budget_unavailable"}
        except (Conflict, KeyError, ValueError, TypeError):
            return {**result, "state": "unavailable"}
        return {**result, "available": True, "state": "serving"}

    def _storage(self, run, db, profile):
        """One published archive per original run, independent of subsequent serving sessions."""
        aws = profile.compute.aws
        if not aws or "serving_from" in run:
            return None
        try:
            archive = serving_archive_receipt(self.runs.journal, db, run, aws, aws)
            size = archive["bytes"]
        except (KeyError, ValueError, TypeError):
            # A missing or untrusted receipt is never a zero-byte archive.
            return None
        storage = {"project": profile.project, "archive_bytes": size}
        if (rate := self.runs.settings.archive_usd_per_gib_month) is not None:
            storage["usd_per_gib_month"] = rate
            storage["estimated_monthly_usd"] = format(Decimal(rate) * size / 2**30, "f")
        return storage

    def _private_check(self, run, db, include_score):
        """A link to an independent grade or its original test. Never qualify the export."""
        if (
            run["phase"] != "failed"
            or run["result"].get("provider_status") != "capacity_unavailable"
        ):
            return {}
        # A separately approved serving retry has no automatic retry link on
        # its parent. Use the same validated child as the comparison API.
        if child := latest_recheck(self.runs, db, run):
            profile = self.runs.artifact_access(child, db=db)
            result = {"evaluation_run_id": child["id"]}
            if include_score and run["result"].get("evaluation") is None:
                result.update(recheck_score(self.runs, db, run, child, profile))
            return result
        digest = capacity_test_digest(run)
        if not digest:
            return {}
        options = run["request"]["evaluation"]
        return {
            "first_evaluation": {
                "test_sha256": DIGEST.validate_python(digest),
                "metric": options["metric"],
                "min_score": options["min_score"],
                "held_out": run["source"]["counts"]["test"],
                "max_samples": options["max_samples"],
            }
        }

    def checkpoint_recovery(self, run, db):
        """Detail-only guidance. A separate receipt must never change the original gate."""
        result = run["result"]
        if (
            run["phase"] != "failed"
            or result.get("provider_status") != "capacity_unavailable"
            or "evaluation" in result
            or "serving_from" in run
            or (result.get("artifact") or {}).get("kind") != "causal-lm"
            or result.get("cleanup_complete") is not True
        ):
            return None
        try:
            # The child and source permissions can change without a parent revision.
            # Read both in the same transaction as the run. Never probe the provider.
            profile = self.runs.artifact_access(run, db=db)
            if not self._storage(run, db, profile) or active_session(db, run):
                return None
            check = self._private_check(run, db, True)
            parent = {"parent_run_id": run["id"]}
            if "recheck_score" in check:
                return {**parent, "state": "graded", **check}
            if "first_evaluation" in check:
                return {**parent, "state": "review_evaluation"}
            if not check and retry_limits(run, db):
                return {**parent, "state": "review_retry"}
        except (KeyError, ValueError, TypeError, OSError):
            # Unavailable or inconsistent evidence must not hide the failed run
            # or imply that another evaluation is needed.
            return None
        return None

    def describe(self, run, db, funding=None, *, dataset_scores=False):
        artifact = run["result"].get("artifact")
        if not artifact or run.get("serving_from", {}).get("evaluation_only") == "base":
            raise KeyError("No exported model is recorded for this run")
        # Journal integrity precedes this method. Validate the exported identity
        # too, without rehashing gigabytes of weights on every inventory read.
        for key in ("sha256", "model_sha256"):
            DIGEST.validate_python(artifact[key])
        if artifact["kind"] not in {"causal-lm", "reward-model"}:
            raise ValueError("Unknown model artifact kind")
        access = {
            "allowed": False,
            "state": "unavailable",
            "detail": "Source approval could not be checked.",
        }
        storage = metadata = None
        try:
            profile = self.runs.artifact_access(run, db=db)
            if "serving_from" not in run:
                metadata = _metadata(run, profile, self.member_id)
            storage = self._storage(run, db, profile)
            access = {
                "allowed": True,
                "state": "approved",
                "detail": "Source approval checked. Model files are verified when opened.",
            }
        except (Conflict, ValueError, KeyError, TypeError):
            access = {
                "allowed": False,
                "state": "blocked",
                "detail": "Source approval or saved storage configuration changed.",
            }
        except OSError:
            pass
        training = run["result"].get("training", {})
        evaluation = evaluation_summary(run["result"].get("evaluation"))
        # Match the SQL gate exactly, even for untyped historical records.
        if isinstance(evaluation, dict):
            if not isinstance(evaluation.get("gate_passed"), bool):
                evaluation = {k: v for k, v in evaluation.items() if k != "gate_passed"}
        else:
            evaluation = None
        retry = retry_limits(run, db) if access["allowed"] else None
        session_id = active_session(db, run)
        active = self.runs.journal.get(session_id, db) if session_id else run
        if session_id and (
            active["serving_from"]["parent_digest"] != run["digest"]
            or active["source"] != run["source"]
        ):
            raise Conflict("Serving session does not match the saved model")
        # The evaluator hashes the entire file even for a capped sample.
        # Show only the approved split count, never infer it from a score.
        source = run["source"]
        counts = source.get("counts")
        held_out = counts.get("test") if isinstance(counts, dict) else None
        show_count = (
            access["allowed"]
            and source["kind"] == "datasets"
            and source["evidence_kind"] == "synthetic"
            and type(held_out) is int
            and held_out > 0
        )
        return {
            "id": run["id"],
            "name": run["request"]["name"],
            "created_at": run["created_at"],
            "updated_at": run["updated_at"],
            "revision": run["revision"],
            "phase": run["phase"],
            "base_model": run["request"]["model"],
            "base_sha256": run["model"]["sha256"],
            **(
                {"weights_from": run["request"]["weights_from"]}
                if run["request"].get("weights_from")
                else {}
            ),
            "method": run["request"]["recipe"]["method"],
            "kind": artifact["kind"],
            "artifact_sha256": artifact["sha256"],
            "model_sha256": artifact["model_sha256"],
            "training": {
                **{
                    key: training[key]
                    for key in ("steps", "training_loss", "learning_kind")
                    if key in training
                },
                **(
                    training_limits(run["request"]["recipe"])
                    if metadata and access["allowed"]
                    else {}
                ),
            },
            "source": {key: run["source"][key] for key in ("id", "kind", "name", "evidence_kind")},
            **({"held_out_cases": held_out} if show_count else {}),
            "access": access,
            **({"storage": storage} if storage else {}),
            **({"metadata": metadata} if metadata and access["allowed"] else {}),
            "evaluation": evaluation,
            **({"capacity_retry": retry} if retry and not session_id else {}),
            **(self._private_check(run, db, dataset_scores) if storage and not session_id else {}),
            "original_startup_ms": recorded_startup_ms(run),
            "serving": self.serving(db, active, access["allowed"], funding),
            **({"serving_session": session_id} if session_id else {}),
            **({"serving_from": run["serving_from"]["run_id"]} if "serving_from" in run else {}),
            "manifest_path": f"/v1/managed-runs/{run['id']}/artifact",
            "files_verified_now": False,
        }

    def get(self, identifier):
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            result = self.describe(self.runs.journal.get(identifier, db), db)
        return {**result, "checked_at": now()}

    def list(self, *, before=None, limit=50, query="", filters: ModelFilters | None = None):
        if (
            not 1 <= limit <= 100
            or (before is not None and not 1 <= before < 2**63)
            or len(query) > 120
        ):
            raise ValueError("Use a bounded model page and search query")
        query = query.strip()
        selected = (filters or ModelFilters()).model_dump(exclude_none=True)
        # Filter before pagination so newer unrelated runs cannot hide older matches.
        # Keep invalid JSON visible as an integrity error, even on a filtered page.
        conditions = [
            "json_type(body, '$.result.artifact')='object'",
            "json_type(body, '$.serving_from') IS NULL",
        ]
        where = "tenant=?"
        parameters = [self.runs.settings.tenant]
        if before is not None:
            where += " AND rowid<?"
            parameters.append(before)
        scoped = {k: v for k, v in selected.items() if k in _SCOPED}
        dataset_id = selected.get("dataset_id")
        for name, value in selected.items():
            if name == "dataset_id":
                conditions.append("json_extract(body, '$.source.kind')='datasets'")
                conditions.append("json_extract(body, '$.source.id')=?")
                parameters.append(value)
            elif name == "owner":
                if value == "unknown":
                    conditions.append("json_type(body, '$.submitted_by') IS NULL")
                else:
                    if value == "mine" and not self.member_id:
                        raise Conflict("Sign in to Studio to find your own checkpoints.")
                    conditions.append("json_extract(body, '$.submitted_by')=?")
                    parameters.append(self.member_id if value == "mine" else "operator")
            else:
                conditions.append(f"({_FILTER_COLUMNS[name]})=?")
                parameters.append(str(value))
        if query:
            fields = ["id", *(f"json_extract(body, '{path}')" for path in _SEARCH_FIELDS)]
            # A substring search is literal, including percent signs and underscores.
            conditions.append(
                "(" + " OR ".join(f"strpos(lower({field}), lower(?))>0" for field in fields) + ")"
            )
            parameters.extend([query] * len(fields))
        where += (
            " AND (CASE WHEN json_valid(body) THEN " + " AND ".join(conditions) + " ELSE true END)"
        )
        items, errors = [], []
        cursor = None
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            funding = FundingPreview(db)
            # A scoped page may contain gaps after source withdrawal. Fill it
            # from the same snapshot and signal a next page only on a real match.
            last = last_included = None
            while True:
                rows = db.execute(
                    "SELECT rowid, id FROM managed_runs WHERE "
                    + where
                    + (" AND rowid<?" if last is not None else "")
                    + " ORDER BY rowid DESC LIMIT ?",
                    (*parameters, *([last] if last is not None else []), limit + 1),
                ).fetchall()
                for row in rows:
                    try:
                        item = self.describe(
                            self.runs.journal.get(row["id"], db),
                            db,
                            funding,
                            dataset_scores=bool(dataset_id),
                        )
                        if dataset_id and not matches_dataset(item, dataset_id):
                            continue
                        if scoped and any(
                            item.get("metadata", {}).get(k) != v for k, v in scoped.items()
                        ):
                            continue
                    except (Conflict, ValueError, KeyError, TypeError, OSError):
                        if scoped or dataset_id:
                            continue
                        item = None
                    if len(items) + len(errors) == limit:
                        cursor = last_included
                        break
                    last_included = row["rowid"]
                    if item is not None:
                        items.append(item)
                    else:
                        errors.append(
                            {
                                "id": row["id"],
                                "detail": "Model record failed its integrity or availability "
                                "check.",
                            }
                        )
                if cursor is not None or len(rows) <= limit:
                    break
                last = rows[-1]["rowid"]
        return {
            "items": items,
            "errors": errors,
            "next_cursor": cursor,
            "query": query,
            "filters": selected,
            "checked_at": now(),
        }


def model_inventory_router(runs):
    from uuid import UUID

    router = APIRouter(prefix="/v1/trained-models", tags=["Trained models"])

    def inventory(request):
        return ModelInventory(runs, member_id=getattr(request.state, "workspace_member_id", None))

    def read(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Model inventory is unavailable. Retry when storage is ready."
            ) from None

    @router.get("")
    def listing(request: Request, params: Annotated[InventoryQuery, Query()]):
        filters = ModelFilters(**params.model_dump(include=set(ModelFilters.model_fields)))
        return read(
            inventory(request).list,
            before=params.before,
            limit=params.limit,
            query=params.query,
            filters=filters,
        )

    @router.get("/{identifier}")
    def detail(request: Request, identifier: UUID):
        return read(inventory(request).get, identifier.hex)

    @router.get(
        "/{identifier}/comparisons",
        response_model=ComparisonTable,
        response_model_exclude_unset=True,
    )
    def comparisons(
        identifier: UUID,
        candidate: Annotated[list[UUID], Query(min_length=2, max_length=MAX_CANDIDATES)],
        latest: bool = False,
        include_compute: bool = False,
        include_charges: bool = False,
        include_settings: bool = False,
    ):
        """Repeat candidate for each saved checkpoint. Reads all scores in one snapshot."""
        return read(
            compare_many,
            runs,
            identifier.hex,
            [item.hex for item in candidate],
            latest,
            include_compute=include_compute,
            include_charges=include_charges,
            include_settings=include_settings,
        )

    @router.get(
        "/{identifier}/compare/base", response_model=BaseCheck, response_model_exclude_unset=True
    )
    def base_check(
        identifier: UUID,
        latest: bool = False,
        include_compute: bool = False,
        include_charges: bool = False,
        include_settings: bool = False,
    ):
        """Read the latest graded base and either the original or the rechecked policy."""
        return read(
            compare_base,
            runs,
            identifier.hex,
            latest,
            include_compute=include_compute,
            include_charges=include_charges,
            include_settings=include_settings,
        )

    @router.get("/{identifier}/compare/{candidate}/matched", response_model=MatchedReview)
    def matched(identifier: UUID, candidate: UUID, include_execution: bool = False):
        """Inspect common test settings and any matched receipts. Starts no work."""
        review = read(compare_matched, runs, identifier.hex, candidate.hex)
        if not include_execution:
            review.max_input_tokens = None
            for side in (review.baseline, review.candidate):
                side.refresh_reason = None
        return review

    @router.get(
        "/{identifier}/compare/{candidate}",
        response_model=Comparison,
        response_model_exclude_unset=True,
    )
    def comparison(
        identifier: UUID,
        candidate: UUID,
        latest: bool = False,
        include_compute: bool = False,
        include_charges: bool = False,
        include_settings: bool = False,
    ):
        """Read saved scores. Only matched evaluations have candidate-minus-baseline changes."""
        return read(
            compare_models,
            runs,
            identifier.hex,
            candidate.hex,
            latest,
            include_compute=include_compute,
            include_charges=include_charges,
            include_settings=include_settings,
        )

    return router
