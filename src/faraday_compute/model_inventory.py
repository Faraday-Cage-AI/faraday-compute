"""Customer-owned trained artifacts, separate from live inference and compute plans.

Per Datta, Compute build chat, 9 December 2026: make owning trained models and
using inference straightforward. Listing models never starts or probes a provider.
"""

import time
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Query
from pydantic import TypeAdapter

from .db import DatabaseError
from .managed_models import Digest
from .managed_serving import active_session, idle_deadline, idle_limit, warm_options
from .source_data import encode, sha
from .store import Conflict, now

DIGEST = TypeAdapter(Digest)


class ModelInventory:
    def __init__(self, runs):
        self.runs = runs

    def serving(self, db, run, source_usable):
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
        price = run.get("gpu_rates", {}).get("serving", {}).get(usage.get("instance"))
        if usage.get("instance"):
            result["instance"] = usage["instance"]
        if price:
            result["hourly_usd"] = str(price)
        if startup := run["result"].get("endpoint_startup_ms"):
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
                return {**result, "state": "request_limit"}
            hold = budget["config"]["reserve_per_request_usd"]
            remaining = int(Decimal(budget["available_usd"]) // Decimal(hold))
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
        except (Conflict, KeyError, ValueError, TypeError):
            return {**result, "state": "unavailable"}
        return {**result, "available": True, "state": "serving"}

    def describe(self, run, db):
        artifact = run["result"].get("artifact")
        if not artifact:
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
        try:
            self.runs.artifact_access(run, db=db)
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
        session_id = active_session(db, run)
        active = self.runs.journal.get(session_id, db) if session_id else run
        if session_id and (
            active["serving_from"]["parent_digest"] != run["digest"]
            or active["source"] != run["source"]
        ):
            raise Conflict("Serving session does not match the saved model")
        return {
            "id": run["id"],
            "name": run["request"]["name"],
            "created_at": run["created_at"],
            "updated_at": run["updated_at"],
            "revision": run["revision"],
            "phase": run["phase"],
            "base_model": run["request"]["model"],
            "method": run["request"]["recipe"]["method"],
            "kind": artifact["kind"],
            "artifact_sha256": artifact["sha256"],
            "model_sha256": artifact["model_sha256"],
            "training": {
                key: training[key]
                for key in ("steps", "training_loss", "learning_kind")
                if key in training
            },
            "source": {key: run["source"][key] for key in ("id", "kind", "name", "evidence_kind")},
            "access": access,
            "evaluation": run["result"].get("evaluation"),
            "original_startup_ms": run["result"].get("endpoint_startup_ms"),
            "serving": self.serving(db, active, access["allowed"]),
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

    def list(self, *, before=None, limit=50, query=""):
        if not 1 <= limit <= 100 or (before is not None and before < 1) or len(query) > 120:
            raise ValueError("Use a bounded model page and search query")
        query = query.strip()
        # Filter exported models in SQL so recent failed/in-progress runs cannot
        # hide older saved weights behind the managed-run list's 100-row limit.
        # Malformed records remain visible as errors and advance the cursor.
        where = (
            "tenant=? AND (CASE WHEN json_valid(body) THEN "
            "json_type(body, '$.result.artifact')='object' AND "
            "json_type(body, '$.serving_from') IS NULL ELSE true END)"
        )
        parameters = [self.runs.settings.tenant]
        if before is not None:
            where += " AND rowid<?"
            parameters.append(before)
        if query:
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where += (
                " AND (CASE WHEN json_valid(body) THEN (id || ' ' || "
                "json_extract(body, '$.request.name') || ' ' || "
                "json_extract(body, '$.request.model')) ILIKE ? ESCAPE '\\' ELSE true END)"
            )
            parameters.append(f"%{escaped}%")
        items, errors = [], []
        with self.runs.store.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT rowid, id FROM managed_runs WHERE "
                + where
                + " ORDER BY rowid DESC LIMIT ?",
                (*parameters, limit + 1),
            ).fetchall()
            for row in rows[:limit]:
                try:
                    items.append(self.describe(self.runs.journal.get(row["id"], db), db))
                except (Conflict, ValueError, KeyError, TypeError, OSError):
                    errors.append(
                        {
                            "id": row["id"],
                            "detail": "Model record failed its integrity or availability check.",
                        }
                    )
        return {
            "items": items,
            "errors": errors,
            "next_cursor": rows[limit - 1]["rowid"] if len(rows) > limit else None,
            "query": query,
            "checked_at": now(),
        }


def model_inventory_router(runs):
    from uuid import UUID

    router = APIRouter(prefix="/v1/trained-models", tags=["Trained models"])
    inventory = ModelInventory(runs)

    def read(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (DatabaseError, OSError):
            raise HTTPException(
                503, "Model inventory is unavailable. Retry when storage is ready."
            ) from None

    @router.get("")
    def listing(
        before: int | None = Query(default=None, ge=1),
        limit: int = Query(default=50, ge=1, le=100),
        query: str = Query(default="", max_length=120),
    ):
        return read(inventory.list, before=before, limit=limit, query=query)

    @router.get("/{identifier}")
    def detail(identifier: UUID):
        return read(inventory.get, identifier.hex)

    return router
