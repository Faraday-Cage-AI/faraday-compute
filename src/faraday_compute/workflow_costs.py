"""Versioned cost scenarios. Reads the ledger; never calls or chooses a model."""

import json
from decimal import Decimal
from uuid import uuid4

from .portable_runtime import content_digest
from .store import Conflict, now
from .workflow_cost_models import COST_FIELDS, WorkflowCostSpec, WorkflowModelCosts


def usd(value, places=6):
    return format(value, f".{places}f") if value is not None else None


def cost_basis(report, source):
    """A stable, metadata-only snapshot, including charge revisions and source eligibility."""
    requests = [
        {
            "id": entry["id"],
            "endpoint": entry.get("endpoint"),
            "phase": entry.get("phase") or "measured",
            "status": entry["status"],
            "ledger_recorded": entry["ledger_recorded"],
            "budget": {
                key: entry["budget"].get(key)
                for key in ("name", "revision", "held_usd", "recorded_charge_usd")
            }
            if entry.get("budget")
            else None,
        }
        for entry in report.get("request_evidence", [])
    ]
    rows = []
    for measured in report["comparison_metrics"]["rows"]:
        name = measured["model"]
        entries = [r for r in requests if r["endpoint"] == name and r["phase"] == "measured"]
        known = measured["complete"] and measured["model_cost"]["complete"]
        charges = (
            sum(
                (
                    Decimal(r["budget"]["recorded_charge_usd"])
                    for r in entries
                    if r["budget"] is not None
                ),
                Decimal(0),
            )
            if known
            else None
        )
        rows.append(
            {
                "endpoint": name,
                "endpoint_digest": report["plan"]["endpoint_digests"].get(name),
                "model_contract": report["plan"].get("model_contracts", {}).get(name),
                "complete": measured["complete"],
                "passed": measured["passed"],
                "measured_trials": measured["planned_cases"],
                "independent_tasks": measured["unique_tasks"],
                "warmup_trials": measured["warmup_trials"],
                "measured_charges_usd": usd(charges),
                "inference_per_task_usd": usd(charges / measured["planned_cases"], 12)
                if known
                else None,
                "all_recorded_charges_usd": measured["model_cost"]["recorded_charges_usd"],
                "held_usd": measured["model_cost"]["held_usd"],
            }
        )
    execution = (report.get("execution") or {}).get("state")
    active = execution in {"queued", "running", "stopping"} or (
        report["status"] == "incomplete"
        and execution not in {"cancelled", "failed", "interrupted", "completed"}
    )
    body = {
        "run_id": report["id"],
        "environment_id": report["plan"]["environment_id"],
        "approval_digest": report["plan"].get("approval_digest"),
        "evidence_kind": report["plan"]["evidence_kind"],
        "partition": report["plan"]["spec"]["split"],
        "active": active,
        "status": report["status"],
        "source": {key: source[key] for key in ("state", "usable", "expires_at", "traces")},
        "models": rows,
        "requests": requests,
    }
    return {**body, "digest": content_digest(body)}


def project(spec, basis, *, stale=False):
    observed = {row["endpoint"]: row for row in basis["models"]}
    rows = []
    for model in spec.models:
        evidence = observed[model.endpoint]
        missing = [key for key, _, _ in COST_FIELDS if getattr(model, key) is None]
        if not evidence["complete"]:
            missing.append("complete_comparison")
        if not basis["source"]["usable"]:
            missing.append("current_source_approval")
        if stale:
            missing.append("current_cost_basis")
        # Divide only when calculating a scenario. Multiplying a rounded unit price
        # would silently erase small charges at large projected volumes.
        inferred = (
            Decimal(evidence["measured_charges_usd"]) / evidence["measured_trials"]
            if evidence["measured_charges_usd"] is not None
            else None
        )
        if model.inference_billing == "included_in_hosting":
            inferred = Decimal(0)
        elif inferred is None:
            missing.append("reviewed_request_charges")
        passed, trials = evidence["passed"], evidence["measured_trials"]
        rate = Decimal(passed) / trials if evidence["complete"] and trials else None
        scenarios = []
        for volume_name in ("low", "expected", "peak"):
            volume = getattr(spec, "monthly_tasks_" + volume_name)
            components = {}
            for key, _, unit in COST_FIELDS:
                amount = getattr(model, key)
                components[key] = (
                    None
                    if amount is None
                    else amount / spec.amortization_months
                    if unit == "setup"
                    else amount * volume
                    if unit == "per_task"
                    else amount
                )
            components["inference_usd"] = inferred * volume if inferred is not None else None
            known_components = [v for v in components.values() if v is not None]
            subtotal = sum(known_components, Decimal(0))
            total = None if missing else subtotal
            successes = (
                rate * volume
                if rate is not None and not stale and basis["source"]["usable"]
                else None
            )
            scenarios.append(
                {
                    "name": volume_name,
                    "monthly_attempts": volume,
                    "projected_passing_tasks": usd(successes),
                    "entered_monthly_subtotal_usd": None
                    if stale or not known_components
                    else usd(subtotal),
                    "monthly_usd": usd(total),
                    "usd_per_passing_task": usd(total / successes, 12)
                    if total is not None and successes
                    else None,
                    "components_monthly_usd": {
                        key: usd(value) for key, value in components.items()
                    },
                }
            )
        rows.append(
            {
                "endpoint": model.endpoint,
                "complete": not missing,
                "missing": missing,
                "no_passing_trials": passed == 0,
                "inference_billing": model.inference_billing,
                "scenarios": scenarios,
            }
        )
    return {
        "kind": "planning_estimate",
        "currency": "USD",
        "rows": rows,
        "production_changed": False,
        "provider_verified": False,
        "recommendation": None,
    }


class WorkflowCosts:
    def __init__(self, environments):
        self.environments = environments
        self.store = environments.store
        with self.store.connection() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS workflow_cost_plans ("
                "run_id TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL, "
                "PRIMARY KEY (run_id,revision))"
            )

    def _basis(self, run_id, db):
        report = self.environments.report(run_id, db)
        try:
            manifest = self.environments.artifacts.load(
                "environments", report["plan"]["environment_id"]
            )
            source = self.environments.eligibility.inspect(manifest, db)
        except (KeyError, OSError, ValueError):
            source = {"state": "unavailable", "usable": False, "expires_at": None, "traces": []}
        return cost_basis(report, source)

    @staticmethod
    def _record(row):
        if row is None:
            return None
        body = json.loads(row["body"])
        digest = body.pop("digest")
        if digest != content_digest(body):
            raise ValueError("Saved cost plan failed its integrity check")
        return {**body, "digest": digest}

    def _latest(self, run_id, db):
        return self._record(
            db.execute(
                "SELECT body FROM workflow_cost_plans WHERE run_id=? "
                "ORDER BY revision DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        )

    def _view(self, basis, record):
        spec = (
            WorkflowCostSpec.model_validate(record["spec"])
            if record
            else WorkflowCostSpec(
                models=[WorkflowModelCosts(endpoint=m["endpoint"]) for m in basis["models"]]
            )
        )
        stale = bool(record and record["basis"]["digest"] != basis["digest"])
        return {
            "basis": basis,
            "revision": record["revision"] if record else 0,
            "stale": stale,
            "spec": spec.model_dump(mode="json"),
            "record": record,
            "projection": project(spec, basis, stale=stale),
            "fields": [
                {"key": key, "label": label, "unit": unit} for key, label, unit in COST_FIELDS
            ],
        }

    def get(self, run_id):
        with self.store.connection() as db:
            db.execute("BEGIN")
            return self._view(self._basis(run_id, db), self._latest(run_id, db))

    def save(self, run_id, submission, actor="local-operator"):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            basis = self._basis(run_id, db)
            if basis["active"]:
                raise Conflict("Finish or stop the comparison before saving its cost plan")
            if basis["digest"] != submission.basis_digest:
                raise Conflict("Comparison or charges changed. Refresh the cost plan before saving")
            spec = submission.spec
            if {m.endpoint for m in spec.models} != {m["endpoint"] for m in basis["models"]}:
                raise ValueError("Costs must cover exactly this comparison's endpoints")
            latest = self._latest(run_id, db)
            revision = latest["revision"] if latest else 0
            content = spec.model_dump(mode="json")
            if revision != submission.expected_revision:
                # A response lost after commit may be retried without creating another revision.
                if (
                    latest
                    and revision == submission.expected_revision + 1
                    and latest["spec"] == content
                    and latest["basis"]["digest"] == basis["digest"]
                    and latest["actor"] == actor
                ):
                    return self._view(basis, latest)
                raise Conflict("Cost assumptions changed. Refresh before saving")
            record = {
                "schema_version": 1,
                "id": str(uuid4()),
                "run_id": run_id,
                "revision": revision + 1,
                "created_at": now(),
                "actor": actor,
                "basis": basis,
                "spec": content,
                "projection": project(spec, basis),
            }
            record["digest"] = content_digest(record)
            db.execute(
                "INSERT INTO workflow_cost_plans VALUES (?,?,?)",
                (run_id, revision + 1, json.dumps(record)),
            )
            return self._view(basis, record)

    def history(self, run_id):
        with self.store.connection() as db:
            db.execute("BEGIN")
            self.environments.report(run_id, db)
            rows = db.execute(
                "SELECT body FROM workflow_cost_plans WHERE run_id=? "
                "ORDER BY revision DESC LIMIT 51",
                (run_id,),
            ).fetchall()
        return {"items": [self._record(row) for row in rows[:50]], "truncated": len(rows) > 50}
