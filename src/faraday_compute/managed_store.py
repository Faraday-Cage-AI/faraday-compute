"""Durable managed-run transitions, operation intents and compute reservations.

An external operation is recorded before dispatch. Uncertain work keeps its hold;
neither an optimizer result nor a token estimate is billing reconciliation.
"""

import json
import time
from decimal import Decimal

from . import archive_budget, evaluation_funding
from .inference_budget import dollars, micro
from .managed_compute_budget import lowest_training_cap, minimum_text_compute, training_caps
from .managed_models import ManagedProfile
from .source_data import encode, sha
from .store import Conflict, now
from .workspace_budget import funding_blocks

MAX_CREATE_REJECTIONS = 8
TERMINAL = {"stopped", "failed", "evaluation_failed", "artifact_ready"}
TRANSITIONS = {
    "queued": {"staging", "stopping", "failed"},
    "staging": {"training", "candidate", "stopping", "failed", "attention"},
    "training": {"verifying", "stopping", "failed", "attention"},
    "verifying": {"candidate", "artifact_ready", "stopping", "failed", "attention"},
    "candidate": {"evaluating", "stopping", "failed", "attention"},
    "evaluating": {"serving", "stopping", "attention"},
    "serving": {"stopping", "attention"},
    "stopping": {"stopped", "failed", "evaluation_failed", "attention"},
    "attention": {"stopping"},
}


class CapacityBlocked(Conflict):
    """A valid plan can still be inspected when compute or requests are unavailable."""

    def __init__(self, message, reason, available=None, required=None, *, over=Decimal(0)):
        super().__init__(message)
        self.detail = {"reason": reason}
        self.review = self.detail
        if available is not None:
            self.detail.update(available_usd=available, required_usd=dollars(micro(required)))
            # Available is floored at zero. Existing excess commitments must
            # also be covered before a larger cap would admit this run.
            self.review = {
                **self.detail,
                "over_limit_usd": dollars(micro(over)),
                "shortfall_usd": dollars(micro(required - Decimal(available) + over)),
            }


class ManagedStore:
    def __init__(self, store, tenant, *, backfill_archives=True):
        self.store, self.tenant = store, tenant
        if backfill_archives and not store.read_only:
            with store.connection() as db:
                archive_budget.backfill(db, self, TERMINAL)

    @staticmethod
    def event(db, identifier, action, actor, detail):
        db.execute(
            "INSERT INTO managed_events(run_id,at,action,actor,detail) VALUES(?,?,?,?,?)",
            (identifier, now(), action, actor, json.dumps(detail)),
        )

    def profile(self, db, config, *, register=True):
        """Check the saved identity. Budget inspection must never register a profile."""
        body = config.model_dump(mode="json")
        digest = sha(encode(body))
        row = db.execute("SELECT * FROM managed_profiles WHERE name=?", (config.name,)).fetchone()
        if row:
            if (
                row["tenant"] != self.tenant
                or row["digest"] != digest
                or sha(encode(json.loads(row["body"]))) != digest
            ):
                raise Conflict("Compute profile changed; review and register a new profile name")
        elif config.tenant != self.tenant:
            raise Conflict("Compute profile belongs to another workspace")
        elif register:
            db.execute(
                "INSERT INTO managed_profiles VALUES(?,?,?,?)",
                (config.name, self.tenant, digest, json.dumps(body)),
            )
        return digest

    def saved_profile(self, db, run):
        row = db.execute(
            "SELECT * FROM managed_profiles WHERE name=? AND tenant=?",
            (run["profile"], self.tenant),
        ).fetchone()
        return self._decode_profile(row, run)

    def _decode_profile(self, row, run):
        if row is None:
            raise Conflict("The saved model's storage configuration is unavailable")
        body = json.loads(row["body"])
        if row["digest"] != run["profile_digest"] or sha(encode(body)) != row["digest"]:
            raise Conflict("Stored compute profile integrity check failed")
        profile = ManagedProfile.model_validate(body)
        if profile.tenant != self.tenant or profile.name != run["profile"]:
            raise Conflict("Saved model storage belongs to another workspace")
        return profile

    def _row(self, db, identifier):
        row = db.execute(
            "SELECT * FROM managed_runs WHERE id=? AND tenant=?", (identifier, self.tenant)
        ).fetchone()
        return self._decode_run(row, identifier)

    def _decode_run(self, row, identifier):
        if not row:
            raise KeyError(identifier)
        try:
            body = json.loads(row["body"])
            digest = body.pop("digest")
            if (
                sha(encode(body)) != digest
                or body["id"] != identifier
                or body["tenant"] != self.tenant
                or body["phase"] != row["phase"]
                or body["revision"] != row["revision"]
                or body["profile"] != row["profile"]
            ):
                raise ValueError()
        except (KeyError, ValueError, TypeError):
            raise Conflict("Managed run integrity check failed") from None
        return {**body, "digest": digest}, row["create_digest"]

    def runs_with_profiles(self, db, identifiers):
        """Load only the requested runs and validate each run's saved profile binding."""
        ids = tuple(dict.fromkeys(identifiers))
        if not ids:
            return {}
        marks = ",".join("?" for _ in ids)
        rows = db.execute(
            f"SELECT * FROM managed_runs WHERE tenant=? AND id IN ({marks})",
            (self.tenant, *ids),
        )
        runs = {r["id"]: self._decode_run(r, r["id"])[0] for r in rows}
        if len(runs) != len(ids):
            raise Conflict("Managed run is unavailable")
        names = tuple(dict.fromkeys(run["profile"] for run in runs.values()))
        marks = ",".join("?" for _ in names)
        profiles = {
            p["name"]: p
            for p in db.execute(
                f"SELECT * FROM managed_profiles WHERE tenant=? AND name IN ({marks})",
                (self.tenant, *names),
            )
        }
        return {
            key: (run, self._decode_profile(profiles.get(run["profile"]), run))
            for key, run in runs.items()
        }

    def get(self, identifier, db=None):
        if db is None:
            with self.store.connection() as connection:
                connection.execute("BEGIN")
                return self.get(identifier, connection)
        body, _ = self._row(db, identifier)
        rows = db.execute(
            "SELECT * FROM managed_compute_holds WHERE run_id=? ORDER BY stage", (identifier,)
        ).fetchall()
        return {
            **body,
            "compute": [
                {
                    "stage": r["stage"],
                    "reserved_usd": dollars(r["reserved_micro"]),
                    "held_usd": dollars(r["held_micro"]),
                    "recorded_charge_usd": dollars(r["charge_micro"])
                    if r["charge_micro"] is not None
                    else None,
                    "revision": r["revision"],
                }
                for r in rows
            ],
        }

    def existing(self, db, identifier, create_digest):
        if not db.execute("SELECT 1 FROM managed_runs WHERE id=?", (identifier,)).fetchone():
            return None
        _, original = self._row(db, identifier)
        if original != create_digest:
            raise Conflict("This request ID already submitted different choices; use a new ID")
        return self.get(identifier, db)

    def draft_runs(self, db, identifier):
        rows = db.execute(
            "SELECT d.* FROM managed_draft_runs d JOIN managed_runs r ON r.id=d.run_id "
            "WHERE d.draft_id=? AND r.tenant=? ORDER BY r.rowid DESC LIMIT 101",
            (identifier, self.tenant),
        ).fetchall()
        items = []
        for row in rows[:100]:
            run = self.get(row["run_id"], db)
            link = run.get("learning_draft", {})
            if (
                link.get("id") != identifier
                or link.get("digest") != row["draft_digest"]
                or link.get("revision") != row["draft_revision"]
            ):
                raise Conflict("Managed draft link integrity check failed")
            items.append(run)
        return items, len(rows) > 100

    def capacity(self, db, profile):
        allowance, _ = self.capacity_with_holds(db, profile)
        return allowance

    def capacity_with_holds(self, db, profile):
        """Read admission totals and the separate receipt breakdown in one snapshot."""
        history = {}
        orders = set()
        held = charged = 0
        # The run list spans profiles and is paginated. Derive the breakdown from
        # the same scoped ledger as admission, counting a two-stage run only once.
        finished = {}
        by_stage = {"training": 0, "serving": 0}
        # The Go operator seals the tenant and profile into its training plan.
        # Include settled charges and active orders even when no hold remains.
        for row in db.execute(
            """
            SELECT r.id, r.phase, r.ordered, h.stage, h.held_micro, h.charge_micro
            FROM (
                SELECT id, phase, false AS ordered, rowid AS position
                FROM managed_runs WHERE tenant=? AND profile=?
                UNION ALL
                SELECT id, phase, true, NULL
                FROM run_orders WHERE plan->'binding'->>'tenant'=? AND plan->>'profile'=?
            ) r LEFT JOIN managed_compute_holds h ON r.id=h.run_id
            ORDER BY r.position, h.rowid
            """,
            (self.tenant, profile.name, self.tenant, profile.name),
        ):
            key = row["id"]
            if row["ordered"]:
                if key in history or row["stage"] != "training":
                    raise Conflict("Inconsistent training order reservation")
                orders.add(key)
            history[key] = row["phase"]
            if row["stage"] is None:
                continue
            held += row["held_micro"]
            charged += row["charge_micro"] or 0
            if row["phase"] in TERMINAL and row["held_micro"]:
                by_stage[row["stage"]] += row["held_micro"]
                finished[key] = finished.get(key, 0) + row["held_micro"]
        pending = sum(by_stage.values())
        limit = evaluation_funding.effective_limit(self, db, profile, held + charged)
        # Release checks compare the complete allowance before and after a rollout.
        # Keep display details out of that record even when the balance is unchanged.
        allowance = {
            "history_full": len(history) >= 10000,
            "active_runs": sum(phase not in TERMINAL for phase in history.values()),
            "max_active_runs": profile.max_active_runs,
            "held_usd": dollars(held),
            "recorded_charges_usd": dollars(charged),
            "limit_usd": dollars(limit),
            "available_usd": dollars(max(0, limit - held - charged)),
        }
        return allowance, {
            "active_usd": dollars(held - pending),
            "finished": {
                "total_usd": dollars(pending),
                "training_usd": dollars(by_stage["training"]),
                "serving_usd": dollars(by_stage["serving"]),
                "run_count": len(finished),
                "items": [
                    {
                        "run_id": key,
                        "held_usd": dollars(finished[key]),
                        **({"operator": "go"} if key in orders else {}),
                    }
                    for key in list(finished)[:10]
                ],
            },
        }

    @staticmethod
    def text_minimum(db, profile, *, rates=None):
        """A new text job, with no inference requests or checkpoint reuse."""
        methods = [
            method
            for model in profile.models
            if model.kind == "causal-lm"
            for method in model.methods
            if method in {"sft", "dpo"}
        ]
        if not profile.serve_saved or not methods:
            return {}
        placement = profile.compute
        # Use the same incremental archive price as admission. A scope may
        # already cover a fraction of the first microdollar of this archive.
        size = min(archive_budget.ceiling(profile, method) for method in methods)

        def preview(hourly):
            minimum = minimum_text_compute(
                rate=hourly,
                overhead=placement.per_run_overhead_usd,
                cleanup=placement.aws.cleanup_seconds if placement.aws else 0,
            )
            try:
                blocks = [
                    issue.review
                    for issue in ManagedStore.monthly_blocks(
                        db, profile, minimum, archive_bytes=size
                    )
                ]
            except Conflict:
                # Incomplete accounting must not hide existing jobs or their stop controls.
                blocks = None
            return {
                "minimum_text_compute_usd": format(minimum, ".6f"),
                "minimum_text_budget_blocks": blocks,
            }

        # Legacy clients and automatic placement still expect the full pool ceiling.
        result = preview(placement.full_hourly_usd)
        if placement.aws and placement.aws.serving_gpu_count == 1:
            caps = training_caps(rates, placement.aws.instance_types, placement.full_hourly_usd)
            if name := lowest_training_cap(caps, placement.full_hourly_usd):
                result["pinned_text_minimum"] = {"instance_type": name, **preview(caps[name])}
        return result

    @staticmethod
    def check_monthly(db, profile, amount, *, archive_bytes=0):
        for issue in ManagedStore.monthly_blocks(db, profile, amount, archive_bytes=archive_bytes):
            raise issue

    @staticmethod
    def monthly_blocks(db, profile, amount, *, archive_bytes=0):
        for exc in funding_blocks(
            db, {profile.project: micro(amount)}, archive_bytes=archive_bytes
        ):
            yield CapacityBlocked(
                str(exc),
                exc.scope,
                exc.available,
                Decimal(exc.required),
                over=Decimal(exc.over_limit_usd),
            )

    def check_capacity(self, db, profile, amount, *, archive_bytes=0):
        self.check_allowance(self.capacity(db, profile), profile, amount)
        self.check_monthly(db, profile, amount, archive_bytes=archive_bytes)

    @staticmethod
    def check_allowance(capacity, profile, amount):
        for issue in ManagedStore.allowance_blocks(capacity, profile, amount):
            raise issue

    @staticmethod
    def allowance_blocks(capacity, profile, amount, *, funding=None):
        if capacity["history_full"]:
            raise Conflict("Managed run history limit reached; operator maintenance is required")
        if capacity["active_runs"] >= profile.max_active_runs:
            yield CapacityBlocked("Managed compute is at its concurrent run limit", "active_runs")
        committed = Decimal(capacity["held_usd"]) + Decimal(capacity["recorded_charges_usd"])
        limit = Decimal(funding["evaluation_limit_usd"] if funding else capacity["limit_usd"])
        if committed + amount > limit:
            yield CapacityBlocked(
                "Compute budget has insufficient uncommitted funds. "
                f"Available USD {capacity['available_usd']}, "
                f"requested USD {dollars(micro(amount))}",
                "compute",
                capacity["available_usd"],
                amount,
                over=max(Decimal(0), committed - limit),
            )

    def insert(
        self,
        db,
        request,
        profile,
        source,
        model,
        actor,
        *,
        workflow,
        submitted_by=None,
        learning_draft=None,
        serving_from=None,
        reward_binding=None,
        gpu_rates=None,
        serving_digest=None,
    ):
        identifier = request.id.hex
        config = request.model_dump(mode="json")
        create_digest = serving_from["submission_sha256"] if serving_from else sha(encode(config))
        existing = self.existing(db, identifier, create_digest)
        if existing:
            return existing
        profile_digest = self.profile(db, profile)
        amount = request.max_training_usd + request.max_serving_usd
        size = 0 if serving_from else archive_budget.ceiling(profile, request.recipe.method)
        funded = None
        if (
            serving_from
            and "source_profile_sha256" not in serving_from
            and serving_from.get("evaluation_only") == "checkpoint"
            and not request.serving_requests
            and not request.max_training_usd
            and "checkpoint_share" not in serving_from
        ):
            parent = self.get(serving_from["run_id"], db)
            if parent["digest"] != serving_from["parent_digest"]:
                raise Conflict("Source training run changed")
            # Matched comparisons have their own holds. Never consume an
            # approval for an original private check or authorize a rotation.
            if "match_with" not in serving_from:
                capacity = self.capacity(db, profile)
                funded = evaluation_funding.matching(
                    db, profile, parent, capacity, request.serving_seconds, amount
                )
            if parent["profile_digest"] != profile_digest:
                evaluation_funding.check_rotation(
                    self, db, parent, profile, (funded or {}).get("source_profile_sha256")
                )
        if funded:
            for issue in self.allowance_blocks(capacity, profile, amount, funding=funded):
                raise issue
            self.check_monthly(db, profile, amount, archive_bytes=size)
            # Consumption and the ordinary full-price hold commit together.
            self.event(
                db,
                parent["id"],
                evaluation_funding.USED,
                actor,
                {"evaluation_id": identifier, "approval_sha256": funded["approval_sha256"]},
            )
        else:
            self.check_capacity(db, profile, amount, archive_bytes=size)
        if not serving_from:
            archive_budget.record(db, identifier, profile.project, size)
        reserve = micro(amount)
        at = now()
        body = {
            "id": identifier,
            "tenant": self.tenant,
            "profile": profile.name,
            "profile_digest": profile_digest,
            "created_at": at,
            "updated_at": at,
            "phase": "queued",
            "revision": 1,
            "request": config,
            "workflow": workflow,
            "source": source,
            "model": model.model_dump(mode="json"),
            "stop_requested": False,
            "result": {},
        }
        if funded:
            body["evaluation_funding"] = {
                "approval_sha256": funded["approval_sha256"],
                "additional_usd": funded["additional_usd"],
            }
            if "source_profile_sha256" in funded:
                body["evaluation_funding"]["source_profile_sha256"] = funded[
                    "source_profile_sha256"
                ]
        # Part of the immutable submission, never supplied by a run request.
        # Keep the project, LoRA rank and data origin in their bound records.
        if profile.customer_cloud:
            body["customer_compute"] = profile.customer_cloud.summary()
        if submitted_by and not serving_from:
            body["submitted_by"] = submitted_by
        if serving_digest:
            body["serving_digest"] = serving_digest
        if gpu_rates:
            body["gpu_rates"] = gpu_rates
        if reward_binding:
            body["reward_binding"] = reward_binding
        if learning_draft:
            body["learning_draft"] = learning_draft
        if serving_from:
            if request.max_training_usd or learning_draft:
                raise Conflict("Saved models only reserve serving compute")
            if serving_from.get("evaluation_only") and request.serving_requests:
                raise Conflict("Evaluation leases must stop after grading")
            body["serving_from"] = serving_from
            if "source_profile_sha256" in serving_from:
                # A fresh hold against this pool, never a transfer of a funding grant.
                from .saved_evaluation import verify_child

                verify_child(self, db, self.get(serving_from["run_id"], db), body)
        elif profile.serve_saved and request.recipe.method != "reward" and request.serving_requests:
            # Persist once at admission. Operator restarts must never reset the idle timer.
            if idle := profile.session_idle(request.serving_seconds):
                body["idle_seconds"] = idle
        body["digest"] = sha(encode(body))
        db.execute(
            "INSERT INTO managed_runs VALUES(?,?,?,?,?,?,?)",
            (identifier, self.tenant, profile.name, create_digest, "queued", 1, json.dumps(body)),
        )
        if learning_draft:
            db.execute(
                "INSERT INTO managed_draft_runs VALUES(?,?,?,?)",
                (
                    identifier,
                    learning_draft["id"],
                    learning_draft["digest"],
                    learning_draft["revision"],
                ),
            )
        for stage, amount in (
            ("training", request.max_training_usd),
            ("serving", request.max_serving_usd),
        ):
            if serving_from and stage == "training":
                continue
            db.execute(
                "INSERT INTO managed_compute_holds VALUES(?,?,?,?,NULL,0)",
                (identifier, stage, micro(amount), micro(amount)),
            )
        self.event(
            db,
            identifier,
            "submitted",
            actor,
            {"digest": body["digest"], "reserved_usd": dollars(reserve)},
        )
        return self.get(identifier, db)

    def save(self, db, current, *, phase=None, result=None, stop=False, actor="managed-controller"):
        identifier = current["id"]
        body, _ = self._row(db, identifier)
        if body["revision"] != current["revision"]:
            raise Conflict("Managed run changed; reconcile before proceeding")
        target = phase or body["phase"]
        if target != body["phase"] and target not in TRANSITIONS.get(body["phase"], set()):
            raise Conflict("Invalid managed run transition")
        if target == "serving" and body.get("serving_from", {}).get("evaluation_only"):
            raise Conflict("Evaluation leases cannot publish an endpoint")
        if body["phase"] == "staging" and target in {"candidate", "training"}:
            if (target == "candidate") != ("serving_from" in body):
                raise Conflict("Run does not authorize this compute stage")
        if body["stop_requested"] and target not in {
            body["phase"],
            "stopping",
            *TERMINAL,
            "attention",
        }:
            raise Conflict("Managed run has a pending stop; no new work may be dispatched")
        return self._commit(db, body, target, actor, result, stop)

    def _resume_verified_upload(
        self, db, current, archive, usage, *, serving_requests=0, request_cap=Decimal(0)
    ):
        """Commit the operator review without making generic terminal transitions legal."""
        identifier = current["id"]
        body, _ = self._row(db, identifier)
        previous = body["result"]
        if (
            body["digest"] != current["digest"]
            or body["phase"] != "failed"
            or body["stop_requested"]
            or previous.get("reason") != "Training deadline reached"
            or previous.get("cleanup_complete") is not True
            or previous.get("provider_status") != "saving_weights"
            or "upload_recovery" in previous
            or "candidate_operations" in previous
            or body["request"]["serving_requests"] != serving_requests
            or body["workflow"]["serving_requests"] != serving_requests
            or Decimal(body["workflow"]["limits_usd"]["requests"]) != request_cap
        ):
            raise Conflict("Ineligible upload recovery")
        review = {
            "previous_revision": body["revision"],
            "previous_digest": body["digest"],
            "previous_phase": body["phase"],
            "previous_reason": previous["reason"],
            "artifact_sha256": archive["artifact_sha256"],
        }
        if serving_requests:
            review["serving_requests"] = serving_requests
            review["request_hold_usd"] = body["workflow"]["limits_usd"]["requests"]
        self.event(db, identifier, "upload_recovered", "local-operator", review)
        for key in ("final_phase", "cleanup_complete", "reason", "provider_status"):
            previous.pop(key, None)
        return self._commit(
            db,
            body,
            "verifying",
            "local-operator",
            {"upload_recovery": review, "training_archive": archive, "training_usage": usage},
            False,
        )

    def _commit(self, db, body, target, actor, result, stop):
        identifier = body["id"]
        body.pop("digest")
        body.update(
            phase=target,
            revision=body["revision"] + 1,
            updated_at=now(),
            stop_requested=body["stop_requested"] or stop,
            result={**body["result"], **(result or {})},
        )
        body["digest"] = sha(encode(body))
        db.execute(
            "UPDATE managed_runs SET phase=?,revision=?,body=? WHERE id=?",
            (target, body["revision"], json.dumps(body), identifier),
        )
        if target in TERMINAL and "serving_from" not in body:
            archive_budget.refresh(db, self, body, terminal=True)
        self.event(
            db,
            identifier,
            "stop_requested" if stop else target,
            actor,
            {"revision": body["revision"], "digest": body["digest"]},
        )
        return self.get(identifier, db)

    def operation(self, db, identifier, name):
        self._row(db, identifier)
        row = db.execute(
            "SELECT body FROM managed_operations WHERE run_id=? AND name=?", (identifier, name)
        ).fetchone()
        return self._decode_operation(row, identifier, name)

    @staticmethod
    def _decode_operation(row, identifier, name):
        if not row:
            return None
        try:
            operation = json.loads(row["body"])
            digest = operation.pop("digest")
            if (
                sha(encode(operation)) != digest
                or operation["name"] != name
                or operation["run_id"] != identifier
                or sha(encode(operation["contract"])) != operation["contract_sha256"]
            ):
                raise ValueError()
            return {**operation, "digest": digest}
        except (ValueError, KeyError, TypeError):
            raise Conflict("Managed operation integrity check failed") from None

    def intent(self, db, current, name, contract):
        """No code may call the external create/launch before this commits."""
        body, _ = self._row(db, current["id"])
        if (
            body["revision"] != current["revision"]
            or body["stop_requested"]
            or body["phase"] in TERMINAL
            or body["phase"] in {"attention", "stopping"}
        ):
            raise Conflict("Run cannot begin this operation; reconcile its current state")
        digest = sha(encode(contract))
        previous = self.operation(db, current["id"], name)
        if previous:
            if previous["contract_sha256"] != digest:
                raise Conflict("Managed operation contract changed")
            if previous["state"] == "rejected":
                previous.pop("digest")
                previous["state"] = "intent"
                previous["digest"] = sha(encode(previous))
                db.execute(
                    "UPDATE managed_operations SET body=? WHERE run_id=? AND name=?",
                    (json.dumps(previous), current["id"], name),
                )
                self.event(
                    db, current["id"], "operation_retry_intent", "managed-controller", previous
                )
            return previous
        operation = {
            "run_id": current["id"],
            "name": name,
            "at": now(),
            "contract_sha256": digest,
            "contract": contract,
            "state": "intent",
            "receipt": None,
        }
        operation["digest"] = sha(encode(operation))
        db.execute(
            "INSERT INTO managed_operations VALUES(?,?,?)",
            (current["id"], name, json.dumps(operation)),
        )
        self.event(db, current["id"], "operation_intent", "managed-controller", operation)
        return operation

    def rejected(self, db, identifier, name, *, quota=False):
        """Only an explicit pre-acceptance rejection may permit another create."""
        operation = self.operation(db, identifier, name)
        if not operation or operation["receipt"] is not None:
            raise Conflict("Cannot retry an observed operation")
        attempts = operation.get("rejections", 0) + 1
        if attempts > MAX_CREATE_REJECTIONS:
            raise Conflict("AWS repeatedly rejected the operation; inspect provider readiness")
        operation.pop("digest")
        delay = min(90, 15 * 2 ** (attempts - 1)) if quota else min(30, attempts * 5)
        operation.update(
            state="rejected", rejections=attempts, retry_at=time.time() + delay, quota=quota
        )
        operation["digest"] = sha(encode(operation))
        db.execute(
            "UPDATE managed_operations SET body=? WHERE run_id=? AND name=?",
            (json.dumps(operation), identifier, name),
        )
        self.event(db, identifier, "operation_rejected", "managed-controller", operation)
        return attempts

    def receipt(self, db, identifier, name, receipt):
        operation = self.operation(db, identifier, name)
        if not operation:
            raise Conflict("Managed operation has no committed intent")
        if operation["receipt"] is not None:
            if operation["receipt"] != receipt:
                raise Conflict(
                    "Managed operation receipt changed; operator reconciliation required"
                )
            return operation
        operation.pop("digest")
        operation.update(state="observed", receipt=receipt)
        operation["digest"] = sha(encode(operation))
        db.execute(
            "UPDATE managed_operations SET body=? WHERE run_id=? AND name=?",
            (json.dumps(operation), identifier, name),
        )
        if name == "candidate/Archive":
            run, _ = self._row(db, identifier)
            archive_budget.refresh(db, self, run, terminal=run["phase"] in TERMINAL)
        self.event(db, identifier, "operation_observed", "managed-controller", operation)
        return operation

    def reconcile(self, identifier, stage, charge: Decimal, evidence, revision, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.reconcile_in(db, identifier, stage, charge, evidence, revision, actor)
        return self.get(identifier)

    def reconcile_in(self, db, identifier, stage, charge: Decimal, evidence, revision, actor):
        """Record one stage and its audit event under the caller's workspace write lock."""
        if (
            stage not in {"training", "serving"}
            or not isinstance(evidence, str)
            or not 1 <= len(evidence.strip()) <= 1000
            or not isinstance(charge, Decimal)
            or not charge.is_finite()
            or not 0 <= charge <= 1000000
            or charge != charge.quantize(Decimal("0.000001"))
            or type(revision) is not int
            or revision < 0
        ):
            raise ValueError("Use a nonnegative measured charge with billing evidence")
        run, _ = self._row(db, identifier)
        if not run["result"].get("cleanup_complete") or run["phase"] not in TERMINAL:
            raise Conflict("Confirm resource cleanup before settling compute charges")
        row = db.execute(
            "SELECT * FROM managed_compute_holds WHERE run_id=? AND stage=?",
            (identifier, stage),
        ).fetchone()
        if row is None or row["revision"] != revision:
            raise Conflict("Compute charge changed; refresh its revision before reconciling")
        db.execute(
            "UPDATE managed_compute_holds SET held_micro=0,charge_micro=?,revision=revision+1 "
            "WHERE run_id=? AND stage=?",
            (micro(charge), identifier, stage),
        )
        self.event(
            db,
            identifier,
            "charge_reconciled",
            actor,
            {"stage": stage, "charge_usd": str(charge), "evidence_ref": evidence},
        )

    def list(self, *, active=False, db=None):
        if db is None:
            with self.store.connection() as connection:
                connection.execute("BEGIN")
                return self.list(active=active, db=connection)
        rows = db.execute(
            "SELECT id FROM managed_runs WHERE tenant=? "
            + (
                "AND phase NOT IN ('stopped','failed','evaluation_failed','artifact_ready') "
                if active
                else ""
            )
            + "ORDER BY rowid DESC LIMIT 100",
            (self.tenant,),
        ).fetchall()
        return [self.get(row["id"], db) for row in rows]

    def events(self, identifier):
        with self.store.connection() as db:
            self._row(db, identifier)
            rows = db.execute(
                "SELECT * FROM managed_events WHERE run_id=? ORDER BY seq", (identifier,)
            ).fetchall()
        return [{**dict(r), "detail": json.loads(r["detail"])} for r in rows]
