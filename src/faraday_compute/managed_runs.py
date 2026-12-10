"""Managed run admission and public progress, independent of execution placement."""

import json
import time
from decimal import ROUND_CEILING, Decimal

from .inference import InferenceService
from .managed_files import ManagedFiles
from .managed_models import ManagedProfile, ManagedRunCreate
from .managed_store import TERMINAL, ManagedStore
from .source_data import encode, sha
from .store import Conflict, Store
from .training_draft_models import TrainingDraftSpec
from .training_drafts import TrainingDrafts
from .training_metrics import metrics_summary


class ManagedRuns:
    def __init__(self, settings, profile: ManagedProfile | None = None, inference=None):
        self.settings, self.profile = settings, profile
        self.store = Store(settings.data_dir)
        self.journal = ManagedStore(self.store, settings.tenant)
        self.drafts = TrainingDrafts(settings)
        self.inference = inference or InferenceService(settings)
        self.files = ManagedFiles(settings, profile) if profile else None
        self.controller = None
        self.inference.managed_guard = self.inference_guard

    def inference_guard(self, db, identifier, request=None):
        from .inference_models import InferenceError

        if request and request.stream:
            raise InferenceError(422, "This managed worker supports non-streaming text requests")

        try:
            if not self.controller or not self.controller.accepting():
                raise Conflict("Controller unavailable")
            run = self.controller.check(identifier, db)
            if run["phase"] != "serving" or time.time() >= run["result"]["lease_expires_at"]:
                raise Conflict("Managed model is not serving")
        except (Conflict, KeyError, OSError, ValueError):
            raise InferenceError(403, "This managed model is no longer available") from None

    def source(self, request, db=None):
        source = self.drafts._source(
            TrainingDraftSpec(
                name=request.name,
                source=request.source,
                method=request.recipe.method,
                model_choice=request.model,
                max_steps=request.recipe.max_steps,
            ),
            db,
        )
        if self.profile is None or any(
            p["project"] != self.profile.project for p in source["policies"]
        ):
            raise Conflict("The data project does not match the managed compute profile")
        return source

    def current_source(self, run, db=None):
        source = self.source(ManagedRunCreate.model_validate(run["request"]), db)
        if source != run["source"]:
            raise Conflict("Source permissions or the approved data version changed")
        return source

    def catalog(self):
        if not self.profile:
            return {"available": False, "reason": "Managed compute is not configured", "models": []}
        return {
            "available": bool(self.controller and self.controller.accepting()),
            "profile": self.profile.name,
            "execution": self.profile.compute.backend,
            "project": self.profile.project,
            "compute_rate": {
                "hourly_usd": str(self.profile.compute.full_hourly_usd),
                "run_overhead_usd": str(self.profile.compute.per_run_overhead_usd),
                "source_ref": self.profile.compute.price_ref,
                "scope": "Compute only. Storage and shared infrastructure are separate.",
            },
            "models": [
                {
                    "name": m.name,
                    "sha256": m.sha256,
                    "kind": m.kind,
                    "methods": m.methods,
                    "license_ref": m.license_ref,
                }
                for m in self.profile.models
            ],
        }

    @staticmethod
    def public(run):
        result = run["result"]
        # Host paths, pod names, credentials and operation contracts do not belong
        # in the customer flow. The operator still has their durable local journal.
        return {
            key: run[key]
            for key in (
                "id",
                "tenant",
                "created_at",
                "updated_at",
                "phase",
                "revision",
                "request",
                "stop_requested",
                "compute",
            )
        } | {
            "progress": {
                k: result[k]
                for k in (
                    "training",
                    "artifact",
                    "evaluation",
                    "endpoint",
                    "reason",
                    "lease_expires_at",
                )
                if k in result
            }
            | (
                {"training_metrics": metrics_summary(result["training_metrics"])}
                if "training_metrics" in result
                else {}
            )
        }

    def submit(self, request: ManagedRunCreate, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.journal.existing(
                db, request.id.hex, sha(encode(request.model_dump(mode="json")))
            )
            if existing:
                return self.public(existing)
            if self.profile is None or self.files is None:
                raise Conflict(
                    "Managed compute is not configured; the operator must connect it first"
                )
            if not self.controller or not self.controller.accepting():
                raise Conflict("Managed run controller is unavailable; no work was submitted")
            model = next((m for m in self.profile.models if m.name == request.model), None)
            if (
                model is None
                or model.kind != "causal-lm"
                or request.recipe.method not in model.methods
            ):
                raise Conflict("Choose a registered base model with this training method enabled")
            if request.reward_model:
                reward = next(
                    (m for m in self.profile.models if m.name == request.reward_model), None
                )
                if reward is None or reward.kind != "reward-model":
                    raise Conflict("Choose a registered, verified reward model")
            self.controller.require_capabilities(request)
            source = self.source(request, db)
            if (
                self.profile.compute.backend == "local-qualification"
                and source["evidence_kind"] != "synthetic"
            ):
                raise Conflict("Local qualification accepts synthetic data only")
            budget = self.inference.budgets.summary(db, self.profile.inference_budget)
            if not budget["enabled"] or budget["config"]["project"] != self.profile.project:
                raise Conflict(
                    "The managed inference budget is paused or belongs to another project"
                )
            rate = self.profile.compute.full_hourly_usd
            amounts = {
                "training": Decimal(request.training_timeout_seconds) * rate / 3600
                + self.profile.compute.per_run_overhead_usd,
                "serving": Decimal(request.serving_seconds) * rate / 3600,
            }
            for stage, required in amounts.items():
                required = required.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
                if required > getattr(request, f"max_{stage}_usd"):
                    raise Conflict(
                        f"The {stage} deadline exceeds its declared full compute allowance"
                    )
            run = self.journal.insert(db, request, self.profile, source, model, actor)
        self.controller.wake()
        return self.public(run)

    def get(self, identifier):
        return self.public(self.journal.get(identifier))

    def metrics(self, identifier):
        run = self.journal.get(identifier)
        return {
            "run_id": run["id"],
            "run_revision": run["revision"],
            "phase": run["phase"],
            **run["result"].get("training_metrics", {"state": "not_reported"}),
        }

    def artifact(self, identifier):
        return self.export(identifier)[0]

    def saved_profile(self, run, db=None):
        """Read the run's immutable placement without activating compute or credentials."""
        if db is None:
            with self.store.connection() as connection:
                connection.execute("BEGIN")
                return self.saved_profile(run, connection)
        row = db.execute(
            "SELECT * FROM managed_profiles WHERE name=? AND tenant=?",
            (run["profile"], self.settings.tenant),
        ).fetchone()
        if row is None:
            raise Conflict("The saved model's storage configuration is unavailable")
        body = json.loads(row["body"])
        if row["digest"] != run["profile_digest"] or sha(encode(body)) != row["digest"]:
            raise Conflict("Stored compute profile integrity check failed")
        profile = ManagedProfile.model_validate(body)
        if profile.tenant != self.settings.tenant or profile.name != run["profile"]:
            raise Conflict("Saved model storage belongs to another workspace")
        return profile

    def artifact_access(self, run, *, verify_files=False, db=None):
        """Recheck source consent even when this model's compute profile is no longer active."""
        profile = self.saved_profile(run, db)
        request = ManagedRunCreate.model_validate(run["request"])
        source = self.drafts._source(
            TrainingDraftSpec(
                name=request.name,
                source=request.source,
                method=request.recipe.method,
                model_choice=request.model,
                max_steps=request.recipe.max_steps,
            ),
            db,
            verify_files=verify_files,
        )
        if source != run["source"] or any(
            policy["project"] != profile.project for policy in source["policies"]
        ):
            raise Conflict("Source permissions or the approved data version changed")
        return profile

    def export(self, identifier):
        run = self.journal.get(identifier)
        if "artifact" not in run["result"]:
            raise Conflict("This run has no verified exported model yet")
        profile = self.artifact_access(run, verify_files=True)
        files = ManagedFiles(self.settings, profile)
        manifest = files.artifact(run, run["result"]["artifact"]["sha256"])
        # File hashing can be long. A withdrawal/expiry during verification must
        # take effect before a manifest or any bytes are returned.
        self.artifact_access(self.journal.get(identifier))
        return manifest, files.folder(identifier) / "output"

    def list(self):
        return {"items": [self.public(run) for run in self.journal.list()]}

    def stop(self, identifier, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.journal.get(identifier, db)
            if current["phase"] not in TERMINAL and not current["stop_requested"]:
                current = self.journal.save(db, current, stop=True, actor=actor)
                endpoint = current["result"].get("endpoint", {}).get("model")
                if endpoint:
                    db.execute("UPDATE inference_endpoints SET enabled=0 WHERE name=?", (endpoint,))
        if self.controller:
            self.controller.wake()
        return self.public(current)

    def events(self, identifier):
        return [
            {
                "seq": event["seq"],
                "at": event["at"],
                "action": event["action"],
                "actor": event["actor"],
            }
            for event in self.journal.events(identifier)
        ]

    def profile_matches(self, run, db=None):
        if (
            self.profile is None
            or sha(encode(self.profile.model_dump(mode="json"))) != run["profile_digest"]
        ):
            raise Conflict("Restore the run's exact compute profile before dispatch or cleanup")
        if db is not None:
            row = db.execute(
                "SELECT * FROM managed_profiles WHERE name=? AND tenant=?",
                (run["profile"], self.settings.tenant),
            ).fetchone()
            if row is None or sha(encode(json.loads(row["body"]))) != run["profile_digest"]:
                raise Conflict("Stored compute profile integrity check failed")
