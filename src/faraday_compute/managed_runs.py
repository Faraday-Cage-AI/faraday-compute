"""Managed run admission and public progress, independent of execution placement."""

import json
import time
from datetime import datetime
from decimal import Decimal
from itertools import chain
from typing import get_args

from . import archive_budget
from .compute_policy import CLOUD_REQUIRED, cloud_only
from .evaluation_cases import case_results, evaluation_summary
from .evaluator import load_cases
from .inference import InferenceService
from .inference_economics import inference_economics
from .managed_compute_budget import (
    serving_preview_limit,
    stage_amounts,
    stage_budget,
    training_caps,
    training_pricing,
)
from .managed_files import ManagedFiles, ModelFilesUnavailable
from .managed_models import (
    ManagedDraftRunCreate,
    ManagedProfile,
    ManagedRunCreate,
    ManagedRunOptions,
)
from .managed_recovery import has_receipts
from .managed_request_fit import request_fit
from .managed_sagemaker_models import SageMakerInstance, reviewed_rates, serving_digest
from .managed_serving import (
    SavedServing,
    base_worker_approved,
    idle_deadline,
    idle_limit,
    warm_options,
)
from .managed_store import TERMINAL, CapacityBlocked, ManagedStore
from .managed_weights import expand_weights, training_snapshot
from .managed_workflow import check_version, compare, next_action, review_split, workflow
from .reviewed_uploads import require_company_text
from .source_data import encode, sha
from .store import Conflict, Store
from .training_draft_models import TrainingDraftSpec
from .training_drafts import TRAINING_FILES, TrainingDrafts
from .training_metrics import metrics_summary

SETUP_ONLY = (
    "Customer compute is in setup mode. Verify the connection in Training. "
    "An operator must enable provisioning before starting jobs."
)


def _elapsed(start, end):
    try:
        begin, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
    except (TypeError, ValueError):
        return None
    if begin.tzinfo is None or finish.tzinfo is None or finish < begin:
        return None
    return (finish - begin).total_seconds()


def compute_estimates(run):
    """Report job time separately from budget holds and recorded charges."""

    estimates = {}
    for stage in ("training", "serving"):
        usage = run["result"].get(stage + "_usage")
        if not isinstance(usage, dict):
            continue
        if usage.get("basis") == "kubernetes_job":
            if run.get("customer_compute", {}).get("provider") not in {
                "azure",
                "gcp",
                "kubernetes",
            }:
                continue
            row = {"basis": "kubernetes_job", "hourly_usd": usage["hourly_usd"]}
            estimates[stage] = row
            start = usage.get("created_at")
            end = usage.get("completed_at")
            if stage == "serving":
                ready = _elapsed(start, usage.get("ready_at"))
                if ready is not None:
                    row["startup_ms"] = round(ready * 1000)
                if run["result"].get("cleanup_complete") is not True:
                    continue
                end = run.get("updated_at")
                if ready is None or _elapsed(usage.get("ready_at"), end) is None:
                    row.pop("startup_ms", None)
                    continue
            seconds = _elapsed(start, end)
            if seconds is not None and seconds > 0:
                row["seconds"] = seconds
                row["estimated_usd"] = format(
                    Decimal(row["hourly_usd"]) * Decimal(str(seconds)) / 3600, ".6f"
                )
            continue
        if usage.get("instance") not in get_args(SageMakerInstance):
            continue
        # Observed placement and time can be checked against payer records
        # even when the operator did not configure per-instance rates.
        instance = usage["instance"]
        row = {"instance": instance}
        price = run.get("gpu_rates", {}).get(stage, {}).get(instance)
        if price:
            row["hourly_usd"] = price
        estimates[stage] = row
        if stage == "training":
            seconds = usage.get("seconds")
            if type(seconds) is not int or seconds < 0:
                continue
        elif run["result"].get("cleanup_complete") is True:
            seconds = _elapsed(usage.get("created_at"), run.get("updated_at"))
            if seconds is None:
                continue
        else:
            continue
        row["seconds"] = seconds
        if price:
            row["estimated_usd"] = format(Decimal(price) * Decimal(str(seconds)) / 3600, ".6f")
    return estimates


class ManagedRuns:
    def __init__(self, settings, profile: ManagedProfile | None = None, inference=None):
        if profile and profile.requires_reviewed_connection and not profile.customer_cloud:
            raise ValueError("Connect the reviewed company profile before starting the operator")
        self.settings, self.profile = settings, profile
        self.rates = reviewed_rates(profile.compute) if profile else None
        self.serving_digest = serving_digest(profile.compute) if profile else None
        self.store = Store(settings)
        self.journal = ManagedStore(self.store, settings.tenant)
        self.drafts = TrainingDrafts(settings)
        self.inference = inference or InferenceService(settings)
        self.files = ManagedFiles(settings, profile) if profile else None
        self.controller = None
        self.inference.managed_guard = self.inference_guard

    def batch_limit(self, run):
        aws = self.profile.compute.aws if self.profile else None
        return min(aws.evaluation_width(run), aws.inference_width(run)) if aws else 1

    def inference_guard(self, db, identifier, request=None, *, batch_size=1):
        from .inference_models import InferenceError

        if request and request.stream:
            raise InferenceError(422, "This managed worker supports non-streaming text requests")

        try:
            if not self.controller or not self.controller.accepting():
                raise Conflict("Controller unavailable")
            run = self.controller.check(identifier, db)
            if run["phase"] != "serving" or time.time() >= run["result"]["lease_expires_at"]:
                raise Conflict("Managed model is not serving")
            deadline = idle_deadline(db, run)
            if deadline is not None and time.time() >= deadline:
                raise Conflict("The idle limit was reached")
        except (Conflict, KeyError, OSError, ValueError):
            raise InferenceError(403, "This managed model is no longer available") from None
        backend = self.controller.backend
        if batch_size > 1 and (
            not getattr(backend, "uses_iam", False) or batch_size > self.batch_limit(run)
        ):
            raise InferenceError(422, "Batch exceeds the current worker limit")
        if getattr(backend, "uses_iam", False) and not backend.guard_current(identifier):
            raise InferenceError(503, "Checking automatic shutdown. Retry shortly.")
        report = run["result"].get("evaluation") or {}
        if "raw_orders" in report:
            from .managed_orders import ShipmentReview

            return ShipmentReview(orders_only=report["raw_orders"]["total"] == report["total"])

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
        method = request.recipe.method
        self.require_source_policy(source, method)
        aws = self.profile.compute.aws
        if (
            aws
            and aws.customer_preferences
            and source["evidence_kind"] == "customer"
            and method == "reward"
            and request.feedback_origin != "human"
        ):
            raise Conflict("Company reward training requires confirmed human feedback")
        return source

    def require_source_policy(self, source, method):
        """Enforce the active policy for drafts, admission, dispatch and saved-model restart."""
        if source["evidence_kind"] == "synthetic":
            return
        compute = self.profile.compute
        aws = compute.aws
        if self.profile.synthetic_only(self.settings):
            raise Conflict("This qualification profile accepts synthetic data only")
        if self.profile.reviewed_sft_only:
            if (
                method != "sft"
                or source["kind"] != "datasets"
                or source["evidence_kind"] != "customer"
                or source.get("trace_source")
            ):
                raise Conflict("Use reviewed company prompts and approved answers for SFT")
            require_company_text(self.drafts.artifacts, source["id"], method, answers_only=True)
            return
        if not aws:
            return
        if aws.customer_sft_only and (method != "sft" or source["kind"] != "datasets"):
            raise Conflict("This profile accepts company data for supervised text training only")
        if aws.customer_preferences:
            if self.profile.reviewed_dpo and method not in {"sft", "dpo"}:
                raise Conflict("This profile permits reviewed company text for SFT and DPO only")
            if (
                source["evidence_kind"] != "customer"
                or source["kind"] != "datasets"
                or source.get("trace_source")
                or method not in {"sft", "dpo", "reward", "grpo"}
            ):
                raise Conflict(
                    "Use reviewed text for company training. Harbor and tools are synthetic only."
                )
            require_company_text(self.drafts.artifacts, source["id"], method)

    def current_source(self, run, db=None):
        if "checkpoint_share" in run.get("serving_from", {}):
            from .checkpoint_sharing import check_execution

            check_execution(self, run, db)
        source = self.source(ManagedRunCreate.model_validate(run["request"]), db)
        if source != run["source"]:
            raise Conflict("Source permissions or the approved data version changed")
        return source

    def profile_sha256(self):
        if not self.profile:
            return None
        return sha(encode(self.profile.model_dump(mode="json")))

    def placement_blocked(self):
        # Keep the original controller available for stop requests and cleanup.
        return cloud_only() and (
            not self.profile or self.profile.compute.backend != "aws-sagemaker"
        )

    def customer_budget(self, budget, unavailable):
        """Only expose the budget binding from this workspace's reviewed profile."""
        state = "ready"
        if unavailable:
            state = "unavailable"
        elif budget is None:
            state = "missing"
        elif budget["config"]["project"] != self.profile.project:
            state = "wrong_project"
        elif not budget["enabled"]:
            state = "paused"
        return {"name": self.profile.inference_budget, "status": state}

    def require_inference_budget(self, db):
        try:
            budget = self.inference.budgets.summary(db, self.profile.inference_budget)
        except KeyError:
            raise Conflict(
                "Set up the managed inference budget in Studio before training or serving"
            ) from None
        if budget["config"]["project"] != self.profile.project:
            raise Conflict(
                "The inference budget belongs to another project. Check the compute profile."
            )
        if not budget["enabled"]:
            raise Conflict("The managed inference budget is paused. Review it in Studio.")
        return budget

    def _request_allowance(self, budget):
        if not budget or budget["config"]["project"] != self.profile.project:
            return None
        unit = budget["config"]["reserve_per_request_usd"]
        return {
            "enabled": budget["enabled"],
            "available_usd": budget["available_usd"],
            "per_request_usd": unit,
            "remaining_requests": int(Decimal(budget["available_usd"]) // Decimal(unit)),
        }

    def _compute_rate(self):
        return {
            **(
                {"instance_types": list(self.profile.compute.aws.instance_types)}
                if self.profile.compute.aws
                else {}
            ),
            **({"gpu_rates": self.rates} if self.rates else {}),
            "hourly_usd": str(self.profile.compute.full_hourly_usd),
            "run_overhead_usd": str(self.profile.compute.per_run_overhead_usd),
            "cleanup_seconds": self.profile.compute.aws.cleanup_seconds
            if self.profile.compute.aws
            else 0,
            "source_ref": self.profile.compute.price_ref,
            "scope": "Compute only. Storage and shared infrastructure are separate.",
        }

    def catalog(self):
        if self.placement_blocked():
            return {"available": False, "reason": CLOUD_REQUIRED, "models": []}
        if not self.profile:
            return {"available": False, "reason": "Managed compute is not configured", "models": []}
        with self.store.connection() as db:
            db.execute("BEGIN")
            compute, holds = self.journal.capacity_with_holds(db, self.profile)
            unavailable = False
            try:
                budget = self.inference.budgets.summary(db, self.profile.inference_budget)
            except KeyError:
                budget = None
            except Conflict:
                # A request ledger fault must not hide running workers or their
                # stop controls. Admission still requires the strict summary.
                budget = None
                unavailable = True
            requests = self._request_allowance(budget)
            minimum = self.journal.text_minimum(db, self.profile, rates=self.rates)
        placement = self.profile.compute
        defaults = placement.aws and placement.aws.session_defaults
        preview = None
        if self.profile.serve_saved:
            preview = serving_preview_limit(
                available=Decimal(compute["available_usd"]),
                seconds=placement.aws.max_serving_seconds if placement.aws else 86400,
                rate=placement.full_hourly_usd,
                overhead=placement.per_run_overhead_usd,
                cleanup=placement.aws.cleanup_seconds if placement.aws else 0,
            )
        return {
            **({"serving_preview_seconds": preview} if preview else {}),
            **minimum,
            "available": bool(self.controller and self.controller.accepting()),
            **(
                {"customer_setup_only": True, "reason": SETUP_ONLY}
                if self.customer_setup_only()
                else {}
            ),
            "short_answers": bool(
                self.profile.compute.aws and self.profile.compute.aws.enable_thinking is False
            ),
            **({"session_defaults": defaults.model_dump(mode="json")} if defaults else {}),
            **(
                {
                    "idle_limit_seconds": self.profile.idle_ceiling,
                    "save_after_evaluation": True,
                    "start_from_weights": bool(placement.aws and self._models_for("sft")),
                    "evaluation_only": {
                        "checkpoint": True,
                        "base": bool(
                            placement.aws
                            and base_worker_approved(placement.aws, self.serving_digest)
                        ),
                    },
                }
                if self.profile.serve_saved
                else {}
            ),
            "compute_allowance": compute,
            "compute_holds": holds,
            "inference_allowance": requests,
            **({"inference_budget_unavailable": True} if unavailable else {}),
            "customer_sft_only": bool(
                self.profile.reviewed_sft_only
                or (placement.aws and placement.aws.customer_sft_only)
            ),
            **({"reviewed_sft_only": True} if self.profile.reviewed_sft_only else {}),
            **({"reviewed_dpo": True} if self.profile.reviewed_dpo else {}),
            "customer_preferences": bool(
                self.profile.compute.aws and self.profile.compute.aws.customer_preferences
            ),
            "auto_recipe": True,
            "synthetic_only": self.profile.synthetic_only(self.settings),
            "customer_uploads": self.profile.compute.customer_uploads_enabled(self.settings),
            "profile": self.profile.name,
            **(
                {
                    "customer_compute": self.profile.customer_cloud.summary(),
                    "customer_budget": self.customer_budget(budget, unavailable),
                }
                if self.profile.customer_cloud
                else {}
            ),
            "execution": self.profile.compute.backend,
            "compute": {
                "profile_sha256": self.profile_sha256(),
                "device": "gpu" if self.profile.compute.gpu_count else "cpu",
                "gpu_count": self.profile.compute.gpu_count,
                "serve_saved": self.profile.serve_saved,
                "workflow_training": self.harbor_enabled(),
            },
            "project": self.profile.project,
            "reward_models": self.reward_choices(),
            "training_options": [
                {
                    "method": method,
                    "adapter": "lora",
                    "rank": {"min": 1, "max": 128, "default": 16},
                    "training_file": TRAINING_FILES[method],
                    "models": names,
                }
                for method in ("sft", "dpo", "reward", "grpo", "sft_env", "grpo_env")
                if method not in {"sft_env", "grpo_env"} or self.harbor_enabled()
                if (names := self._models_for(method))
            ],
            "compute_rate": self._compute_rate(),
            "models": [
                {
                    "name": m.name,
                    "sha256": m.sha256,
                    "kind": m.kind,
                    "methods": m.methods,
                    "license_ref": m.license_ref,
                    **({"repository": m.repository} if m.repository else {}),
                }
                for m in self.profile.models
            ],
            "time_limits": {
                "training_seconds": self.profile.compute.aws.max_training_seconds
                if self.profile.compute.aws
                else 86400,
                "serving_seconds": self.profile.compute.aws.max_serving_seconds
                if self.profile.compute.aws
                else 86400,
            },
        }

    @staticmethod
    def public(run):
        result = run["result"]
        observations = compute_estimates(run)
        # Keep the raw batching trace out of list responses and shared records.
        if "synthetic_batches" in (result.get("evaluation") or {}):
            summary = evaluation_summary(result["evaluation"])
            result = {**result, "evaluation": summary}
        # Host paths, pod names, credentials and operation contracts do not belong
        # in the customer flow. The operator still has their durable local journal.
        return (
            {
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
            }
            | (
                {"workflow": run["workflow"], "next_action": next_action(run)}
                if "workflow" in run
                else {}
            )
            | ({"customer_compute": run["customer_compute"]} if "customer_compute" in run else {})
            | ({"serving_digest": run["serving_digest"]} if "serving_digest" in run else {})
            | ({"gpu_rates": run["gpu_rates"]} if "gpu_rates" in run else {})
            | ({"compute_estimates": observations} if observations or "gpu_rates" in run else {})
            | (
                {
                    "learning_draft": {
                        k: run["learning_draft"][k] for k in ("id", "digest", "revision", "name")
                    }
                }
                if "learning_draft" in run
                else {}
            )
            | ({"serving_from": run["serving_from"]["run_id"]} if "serving_from" in run else {})
            | (
                {"evaluation_only": run["serving_from"]["evaluation_only"]}
                if run.get("serving_from", {}).get("evaluation_only")
                else {}
            )
            | warm_options(run.get("serving_from", {}))
            | ({"idle_seconds": idle_limit(run)} if idle_limit(run) else {})
            | {
                "progress": {
                    k: result[k]
                    for k in (
                        "training",
                        "artifact",
                        "evaluation",
                        "endpoint",
                        "reason",
                        "lease_expires_at",
                        "provider_status",
                        "capacity_retry",
                        "endpoint_startup_ms",
                    )
                    if k in result
                }
                | (
                    {"check_interrupted_training": True}
                    if run["phase"] == "stopped"
                    and run["stop_requested"]
                    and result.get("cleanup_complete") is True
                    and result.get("reason") == "Stopped by request"
                    and "training_usage" not in result
                    and "candidate_operations" not in result
                    and any(
                        c.get("request", {}).get("TrainingJobName")
                        for c in result.get("training_operations", [])
                    )
                    else {}
                )
                | (
                    {"training_metrics": metrics_summary(result["training_metrics"])}
                    if "training_metrics" in result
                    else {}
                )
            }
        )

    def check_profile(self, reviewed, existing=None):
        # Compare an exact retry to its original receipt. A new run must match the
        # active compute profile. Call inside the same transaction as admission.
        if reviewed is not None and reviewed != (
            existing["profile_digest"] if existing else self.profile_sha256()
        ):
            raise Conflict("Compute settings changed. Refresh Studio and review the run again.")

    def customer_setup_only(self):
        return bool(
            self.profile
            and self.profile.customer_cloud
            and not self.settings.apply_enabled
            and self.controller
            and self.controller.setup_only
        )

    def verify_customer_connection(self, pin, *, model=None, gpu_quotas=False, allow_setup=False):
        from .customer_connect import verify_connection

        self.check_profile(pin)
        profile = self.profile
        setup = self.customer_setup_only()
        if setup and not allow_setup:
            raise Conflict(SETUP_ONLY)
        if (
            not profile
            or not profile.customer_cloud
            or self.placement_blocked()
            or not self.controller
            or not (setup or self.controller.accepting())
        ):
            raise Conflict("Connect the customer operator and refresh the workspace.")
        result = verify_connection(
            self.settings,
            profile,
            profile.customer_cloud.workspace,
            pin,
            backend=self.controller.backend,
            model=model,
            gpu_quotas=gpu_quotas,
        )
        self.check_profile(pin)
        if setup != self.customer_setup_only():
            raise Conflict("Compute mode changed. Refresh the workspace.")
        return {**result, "customer_setup_only": True} if setup else result

    def check_new_destination(self, identifier, reviewed_profile=None):
        """Check a new customer submission outside the budget transaction.

        Exact retries must remain readable during provider outages. The transaction
        still checks the original digest, authorization and profile for every submission.
        """
        if not self.profile or not self.profile.customer_cloud:
            return
        with self.store.connection() as db:
            if db.execute("SELECT 1 FROM managed_runs WHERE id=?", (identifier,)).fetchone():
                return
        self.verify_customer_connection(
            reviewed_profile if reviewed_profile is not None else self.profile_sha256()
        )

    def submit(
        self,
        request: ManagedRunCreate,
        actor,
        reviewed_profile=None,
        reviewed_workflow=None,
        *,
        submitted_by=None,
    ):
        self.check_new_destination(request.id.hex, reviewed_profile)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = self.journal.existing(
                db, request.id.hex, sha(encode(request.model_dump(mode="json")))
            )
            self.check_profile(reviewed_profile, existing)
            if existing:
                check_version(reviewed_workflow, existing.get("workflow"))
                return self.public(existing)
            run = self._admit(
                db, request, actor, reviewed_workflow=reviewed_workflow, submitted_by=submitted_by
            )
        self.controller.wake()
        return self.public(run)

    def _models_for(self, method):
        return [
            m.name for m in self.profile.models if m.kind == "causal-lm" and method in m.methods
        ]

    def _training_rate(self, instance):
        compute = self.profile.compute
        if not instance or not compute.aws:
            return compute.full_hourly_usd
        caps = training_caps(self.rates, compute.aws.instance_types, compute.full_hourly_usd)
        return caps.get(instance, compute.full_hourly_usd)

    def _amounts(self, training, serving, serving_from=None, *, instance=None):
        # A timeout or delayed stop must not silently exceed the admitted allowance.
        compute = self.profile.compute
        cleanup = compute.aws.cleanup_seconds if compute.aws else 0
        return stage_amounts(
            training,
            serving,
            rate=compute.full_hourly_usd if serving_from else self._training_rate(instance),
            overhead=compute.per_run_overhead_usd,
            cleanup=cleanup,
            serving_only=bool(serving_from),
        )

    def harbor_enabled(self):
        return bool(
            self.profile
            and self.profile.compute.aws
            and self.profile.compute.aws.harbor_workflows
            and self.settings.workflow_engine == "harbor"
        )

    def _expand(self, options):
        workflow = options.method in {"sft_env", "grpo_env"}
        names = self._models_for(options.method)
        aws = self.profile.compute.aws
        defaults = aws and aws.session_defaults
        model = options.model
        if model is None and defaults and options.method == "sft":
            model = defaults.sft_model
        if model is None and len(names) != 1:
            raise Conflict("Choose one compatible model from the training catalog")
        metric, requests, steps = options.metric, options.serving_requests, options.max_steps
        if defaults and options.method != "reward":
            if (
                options.method == "sft"
                and model == defaults.sft_model
                and "max_steps" not in options.model_fields_set
            ):
                steps = defaults.sft_steps
            if not workflow and "metric" not in options.model_fields_set:
                metric = defaults.metric
            if "serving_requests" not in options.model_fields_set:
                requests = defaults.serving_requests
        if options.order_balance:
            metric = "exact_match"
        if options.short_answers:
            if not aws or aws.enable_thinking is not False:
                raise Conflict("Short answers require an AWS workspace with thinking disabled")
            # Keep the selected model, idle policy and all workspace spend limits.
            # The shorter sequence also allows more cases in each evaluation batch.
            steps = options.max_steps
            metric = "exact_match"
            if "serving_requests" not in options.model_fields_set:
                requests = min(requests, 16)
        training = min(900, aws.max_training_seconds) if aws else 900
        serving = min(900, aws.max_serving_seconds) if aws else 900
        if options.stage_limit_seconds is not None:
            if options.stage_limit_seconds > min(training, serving):
                raise Conflict("Choose a stage limit within both workspace time limits")
            training = serving = options.stage_limit_seconds
        costs = self._amounts(training, serving, instance=options.instance_type)
        return ManagedRunCreate.model_validate(
            {
                "id": options.id,
                "instance_type": options.instance_type,
                "name": options.name,
                "source": {
                    "kind": "environments" if workflow else "datasets",
                    "id": options.dataset,
                },
                "model": model or names[0],
                "feedback_origin": options.feedback_origin,
                "feedback_ref": options.feedback_ref,
                "reward_model": options.reward_model,
                "recipe": {
                    "method": options.method,
                    **({"order_balance": "v1"} if options.order_balance else {}),
                    **({"max_length": 512} if options.short_answers else {}),
                    **(
                        {
                            "max_length": 512,
                            "max_completion_length": 48,
                            "kl_beta": 0.001,
                            "num_generations": 4
                            if options.batch_size * options.gradient_accumulation_steps % 4 == 0
                            else 2,
                        }
                        if workflow
                        else {}
                    ),
                    "sample_every_steps": options.sample_every_steps,
                    "lora_rank": options.lora_rank,
                    "max_steps": steps,
                    "learning_rate": {"dpo": 5e-5, "reward": 5e-5, "grpo": 5e-6}.get(
                        options.method, 2e-4
                    ),
                    "batch_size": options.batch_size,
                    "gradient_accumulation_steps": options.gradient_accumulation_steps,
                },
                "evaluation": {
                    "metric": metric,
                    **({"max_tokens": 48} if workflow else {}),
                    **({"max_tokens": 32, "min_score": 1.0} if options.short_answers else {}),
                },
                "training_timeout_seconds": training,
                "serving_seconds": serving,
                "serving_requests": requests,
                "max_training_usd": costs["training"],
                "capacity_retry_usd": self._amounts(0, serving, serving_from=True)["serving"]
                if options.retry_on_capacity
                else None,
                "max_serving_usd": 0 if options.method == "reward" else costs["serving"],
            }
        )

    def _automatic(self, options):
        """Resolve only from a verified training manifest, never dev/test accuracy."""
        data = self.drafts.artifacts.load("datasets", options.dataset)
        self.drafts.eligibility.require(data)
        paired = "train.dpo.jsonl" in data["files"]
        aws = self.profile.compute.aws
        if (
            data["evidence_kind"] == "customer"
            and paired
            and (self.profile.reviewed_sft_only or (aws and aws.customer_sft_only))
        ):
            raise Conflict("Choose approved answers only in this supervised workspace")
        if options.feedback_origin:
            if not paired:
                raise Conflict("Reward training needs approved and rejected answers")
            if options.feedback_origin == "human" and data["evidence_kind"] != "customer":
                raise Conflict("Synthetic examples cannot be labeled as human feedback")
            method = "reward"
            reason = "reviewed_feedback"
        elif paired and self._models_for("dpo"):
            method = "dpo"
            reason = "preference_pairs"
        elif paired:
            if data["evidence_kind"] != "synthetic" or not self._models_for("reward"):
                raise Conflict("Confirm the feedback source or choose supervised training")
            method = "reward"
            reason = "synthetic_pairs"
        else:
            method = "sft"
            reason = "approved_answers"
        if options.order_balance and (method != "sft" or data["spec"]["metric"] != "exact_match"):
            raise Conflict("Choose supervised training and exact match for order balance")
        names = self._models_for(method)
        if not names:
            raise Conflict("No enabled model supports this training method")
        fields = options.model_dump(exclude_unset=True)
        fields.update(id=options.id, method=method, metric=data["spec"]["metric"])
        if reason == "synthetic_pairs":
            fields.update(
                feedback_origin="synthetic", feedback_ref=data["sources"][0]["policy"]["rights_ref"]
            )
        if not options.model and not (method == "sft" and aws and aws.session_defaults):
            fields["model"] = names[0]
        resolved = ManagedRunOptions.model_validate(fields)
        return resolved, {"method": method, "reason": reason, "adapter": "lora"}

    def _capacity_retry(self, request, source, check, draft):
        # Match the saved model's private evaluation and inference contracts before training.
        if (
            not self.profile.compute.aws
            or self.profile.customer_cloud
            or draft is not None
            or request.weights_from
            or request.recipe.method != "sft"
            or source["evidence_kind"] != "synthetic"
            or source["kind"] != "datasets"
            or (check is not None and check.minimum is None)
            or (request.serving_requests and not self.profile.session_idle(request.serving_seconds))
        ):
            return None
        return self._amounts(0, request.serving_seconds, serving_from=True)["serving"]

    def _request_blocks(self, db, request, budget, *, reuse=False):
        amount = request.max_training_usd + request.max_serving_usd
        if request.capacity_retry_usd is not None:
            # Check the whole exposure now. Reserve the second session only if it is needed.
            amount += request.capacity_retry_usd
        count = (
            request.serving_requests
            if self.profile.serve_saved and request.recipe.method != "reward"
            else 0
        )
        size = 0 if reuse else archive_budget.ceiling(self.profile, request.recipe.method)
        yield from self.funding_blocks(db, amount, budget, count, archive_bytes=size)

    def funding_blocks(self, db, amount, budget, count, *, archive_bytes=0):
        if count:
            unit = Decimal(budget["config"]["reserve_per_request_usd"])
            required = unit * count
            if required > Decimal(budget["available_usd"]):
                yield CapacityBlocked(
                    "The inference budget cannot cover this request count",
                    "requests",
                    budget["available_usd"],
                    required,
                    over=Decimal(budget["over_limit_usd"]),
                )
            # Check the complete plan but hold the request portion only on dispatch.
            amount += required
        yield from self.journal.monthly_blocks(
            db, self.profile, amount, archive_bytes=archive_bytes
        )

    def review_capacity(self, funding, compute, amount, include_blocked, *, evaluation=None):
        blocked = {}
        # Keep the first failure for older clients. Only a read-only review
        # evaluates all checks on the same snapshot. Submission stays fail-fast.
        for issue in chain(
            funding,
            self.journal.allowance_blocks(compute, self.profile, amount, funding=evaluation),
        ):
            if not include_blocked:
                raise issue
            if not blocked:
                blocked = {
                    "launch_blocked": issue.detail,
                    "launch_blockers": [],
                    "next_action": "recheck_capacity",
                }
            blocked["launch_blockers"].append(issue.review)
        return blocked

    def prepare(
        self,
        options,
        compare_to=None,
        include_blocked=False,
        *,
        draft_id=None,
        include_capacity_retry=False,
    ):
        if self.placement_blocked():
            raise Conflict(CLOUD_REQUIRED)
        if self.profile is None:
            raise Conflict("Managed compute is not configured")
        recommendation = None
        if isinstance(options, ManagedRunOptions) and options.method == "auto":
            options, recommendation = self._automatic(options)
        with self.store.connection() as db:
            db.execute("BEGIN")
            draft = None
            if draft_id is not None:
                draft, request = self._draft_request(db, draft_id, options)
            elif isinstance(options, ManagedRunOptions):
                request = (
                    expand_weights(self, options, db)
                    if options.start_from
                    else self._expand(options)
                )
            else:
                request = options
            body = request.model_dump(mode="json")
            model, source, budget, reward = self._validate(db, request, draft=draft)
            short = isinstance(options, ManagedRunOptions) and not request.weights_from
            test_sha, check = review_split(self, source, body, expand=short)
            samples = request.evaluation.max_samples
            if short and options.full_test_split:
                # Read one past the managed limit. A prefix must never qualify as full coverage.
                path, digest = self.files.held_out({"source": source, "request": body})
                samples = len(load_cases(path, digest, 1001, request.evaluation.metric))
                if samples > 1000:
                    raise Conflict("Full evaluation supports up to 1,000 held-out text cases")
                if digest != test_sha or samples != source["counts"]["test"]:
                    raise Conflict("The held-out file does not match the reviewed test split")
            elif short and check:
                # A raw order release always covers the complete reviewed split.
                samples = max(samples, check.total)
            if samples != request.evaluation.max_samples:
                if samples + request.serving_requests > 10000:
                    raise Conflict("Reduce serving requests to fit the full test split")
                body["evaluation"]["max_samples"] = samples
                request = ManagedRunCreate.model_validate(body)
            if self.journal.existing(db, request.id.hex, sha(encode(body))):
                raise Conflict("Run already submitted. Check the existing run ID")
            retry = self._capacity_retry(request, source, check, draft)
            if request.capacity_retry_usd is not None and request.capacity_retry_usd != retry:
                raise Conflict("Review the current AWS capacity retry and its full cost")
            amount = request.max_training_usd + request.max_serving_usd
            # Render the same balances we check, even if a hold changed after
            # the form opened. Submission always checks again in its transaction.
            compute, holds = self.journal.capacity_with_holds(db, self.profile)
            blocked = self.review_capacity(
                self._request_blocks(db, request, budget),
                compute,
                amount + (request.capacity_retry_usd or 0),
                include_blocked,
            )
            count = 0 if request.recipe.method == "reward" else request.serving_requests
            plan = workflow(self, request, model, source, budget, reward, check, test_sha, db=db)
            aws = self.profile.compute.aws
            # A complete checkpoint is independent of the input files for a fresh run.
            # Allow read-only previews to surface it while keeping approval fail-closed.
            if self.profile.customer_cloud:
                try:
                    self.files.check_training_files(request, model, reward, None)
                except ModelFilesUnavailable:
                    if not include_blocked:
                        raise
                    files = {"reason": "model_files"}
                    blocked = {
                        "launch_blocked": files,
                        "launch_blockers": [files, *blocked.get("launch_blockers", [])],
                        "next_action": "restore_model_files",
                    }
            alternative = {}
            if (
                include_capacity_retry
                and retry
                and request.capacity_retry_usd is None
                and not blocked
            ):
                optional = request.model_copy(update={"capacity_retry_usd": retry})
                if not self.review_capacity(
                    self._request_blocks(db, optional, budget), compute, amount + retry, True
                ):
                    alternative["capacity_retry"] = {
                        "max_serving_usd": format(retry, ".6f"),
                        "workflow": workflow(
                            self, optional, model, source, budget, reward, check, test_sha, db=db
                        ),
                    }
            if (
                blocked
                and self.profile.serve_saved
                and request.capacity_retry_usd is None
                and not (check and check.minimum is None)
            ):
                if fit := request_fit(plan, blocked["launch_blockers"]):
                    blocked["request_fit"] = fit
                elif short and (
                    timing := stage_budget(
                        plan,
                        blocked["launch_blockers"],
                        rate=self._training_rate(request.instance_type),
                        overhead=self.profile.compute.per_run_overhead_usd,
                        cleanup=aws.cleanup_seconds if aws else 0,
                        training=request.training_timeout_seconds,
                        serving=request.serving_seconds,
                    )
                ):
                    blocked["stage_budget"] = timing
            idle = self.profile.session_idle(request.serving_seconds) if count else 0
            prices = training_pricing(
                request,
                execution=self.profile.compute.backend,
                rate=self._compute_rate(),
                selected=request.instance_type,
            )
            return {
                **({"training_pricing": prices} if prices else {}),
                "request": body,
                **(
                    {"learning_draft": {k: draft[k] for k in ("id", "digest", "revision")}}
                    if draft
                    else {}
                ),
                "adapter": "lora",
                **({"raw_order_review": {"min_score": check.minimum}} if check else {}),
                **({"recommendation": recommendation} if recommendation else {}),
                "training_file": source["file"],
                **({"idle_seconds": idle} if idle else {}),
                **({"serving_weights": "merged"} if aws and aws.session_defaults and count else {}),
                **({"save_after_evaluation": True} if request.serving_requests == 0 else {}),
                "counts": source["counts"],
                "data_origin": source["evidence_kind"],
                **alternative,
                "compute_hold_usd": format(amount, ".6f"),
                "inference_hold_usd": plan["limits_usd"]["requests"],
                "workflow": plan,
                "next_action": "review_policy"
                if check and check.minimum is None
                else ("approve_training_and_serving" if count else "approve_training"),
                **blocked,
                **(
                    {
                        "allowances": {
                            "compute_allowance": compute,
                            "compute_holds": holds,
                            "inference_allowance": self._request_allowance(budget),
                        }
                    }
                    if include_blocked
                    else {}
                ),
                **SavedServing(self).match(db, request, plan, source, check),
                **self._comparison(db, plan, compare_to),
                "reserved": False,
                **({"gpu_rates": self.rates} if self.rates else {}),
            }

    def reward_choices(self):
        choices = [{"name": m.name} for m in self.profile.models if m.kind == "reward-model"]
        if self.profile.compute.backend == "kubernetes" or not self._models_for("grpo"):
            return choices
        # List only workspace-local receipts. Revalidate the source and hashes at use.
        names = {m.name for m in self.profile.models}
        for run in self.journal.list():
            if run["phase"] != "artifact_ready" or run["profile"] != self.profile.name:
                continue
            name = "reward-" + run["id"]
            if name in names or run["result"]["artifact"]["kind"] != "reward-model":
                continue
            choices.append(
                {
                    "name": name,
                    "run_id": run["id"],
                    "label": run["request"]["name"],
                    "dataset": run["source"]["id"],
                    "models": [
                        m.name
                        for m in self.profile.models
                        if m.kind == "causal-lm"
                        and "grpo" in m.methods
                        and m.sha256 == run["model"]["sha256"]
                    ],
                    "feedback_origin": run["result"]["training"]["feedback_origin"],
                }
            )
        return choices

    def reward_binding(self, db, request, source, model, *, saved_policy=None):
        if not request.reward_model:
            return None
        registered = next((m for m in self.profile.models if m.name == request.reward_model), None)
        if registered and registered.kind == "reward-model":
            aws = self.profile.compute.aws
            if aws and aws.customer_preferences and source["evidence_kind"] == "customer":
                raise Conflict("Choose a completed human feedback run for this company dataset")
            return None
        invalid = "Choose a completed reward model from the same dataset and base model"
        if (
            registered
            or self.profile.compute.backend == "kubernetes"
            or not request.reward_model.startswith("reward-")
        ):
            raise Conflict(invalid)
        try:
            parent = self.journal.get(request.reward_model.removeprefix("reward-"), db)
        except KeyError:
            raise Conflict(invalid) from None
        result = parent["result"]
        if (
            parent["phase"] != "artifact_ready"
            or not result.get("cleanup_complete")
            or result["artifact"]["kind"] != "reward-model"
            or parent["request"]["recipe"]["method"] != "reward"
            or parent["model"]["sha256"] != model.sha256
            or parent["request"]["source"] != request.source.model_dump(mode="json")
            or parent["source"]["policies"] != source["policies"]
        ):
            raise Conflict(invalid)
        if saved_policy is None:
            self.profile_matches(parent, db)
        else:
            # The private evaluation loads only the exported policy. Its training
            # reward remains bound to the original, reviewed training profile.
            if parent["profile_digest"] != saved_policy[
                "profile_digest"
            ] or request.reward_model != saved_policy["request"].get("reward_model"):
                raise Conflict(invalid)
            self.saved_profile(parent, db)
        self.current_source(parent, db)
        training = result["training"]
        if any(parent["request"][k] != training[k] for k in ("feedback_origin", "feedback_ref")):
            raise Conflict("Reward feedback does not match the reviewed run")
        return dict(
            run_id=parent["id"],
            sha256=result["artifact"]["model_sha256"],
            reward_sha256=training["reward_model_sha256"],
            dataset_sha256=parent["source"]["sha256"],
            feedback_origin=training["feedback_origin"],
            feedback_ref=training["feedback_ref"],
        )

    def _validate(self, db, request, serving_from=None, *, draft=None):
        if self.placement_blocked():
            raise Conflict(CLOUD_REQUIRED)
        if self.profile is None or self.files is None:
            raise Conflict("Managed compute is not configured; the operator must connect it first")
        if self.customer_setup_only():
            raise Conflict(SETUP_ONLY)
        if not self.controller or not self.controller.accepting():
            raise Conflict("Managed run controller is unavailable; no work was submitted")
        model = next((m for m in self.profile.models if m.name == request.model), None)
        if model is None or model.kind != "causal-lm" or request.recipe.method not in model.methods:
            raise Conflict("Choose a registered base model with this training method enabled")
        if (
            not serving_from
            and self.profile.compute.aws
            and self.profile.compute.aws.serving_gpu_count > 1
        ):
            raise Conflict("This GPU pool serves existing weights only. Select a training pool.")
        if request.instance_type is not None:
            aws = self.profile.compute.aws
            if not aws or request.instance_type not in aws.instance_types:
                raise Conflict("Choose an approved GPU instance for this workspace")
        self.controller.require_capabilities(request)
        if request.serving_requests == 0 and (
            not self.profile.serve_saved or request.recipe.method == "reward"
        ):
            raise Conflict("Save after evaluation requires a supported policy training run")
        source = self.source(request, db)
        if draft is not None and source != draft["source"]:
            raise Conflict(
                "Source permissions or the approved data version changed; review the draft"
            )
        if request.weights_from:
            if not serving_from and request.serving_requests:
                raise Conflict(
                    "Start from weights with zero serving requests. Serve after evaluation."
                )
            snapshot = request
            if serving_from and "match_with" in serving_from:
                # Validate the lineage against the original training settings.
                # Only the private evaluation uses the stricter pair limits.
                export = self.journal.get(serving_from["run_id"], db)
                original = ManagedRunCreate.model_validate(export["request"])
                if (
                    export["digest"] != serving_from["parent_digest"]
                    or serving_from.get("evaluation_only") != "checkpoint"
                    or request.serving_requests
                    or original.weights_from != request.weights_from
                ):
                    raise Conflict("The starting checkpoint changed. Review the pair again.")
                snapshot = request.model_copy(update={"evaluation": original.evaluation})
            model = training_snapshot(
                self, db, snapshot, source, model, serving=serving_from is not None
            )
        if request.feedback_origin == "human" and source["evidence_kind"] == "synthetic":
            raise Conflict("Synthetic data cannot establish human feedback")
        saved_policy = None
        if serving_from and "source_profile_sha256" in serving_from and request.reward_model:
            saved_policy = self.journal.get(serving_from["run_id"], db)
        reward = self.reward_binding(db, request, source, model, saved_policy=saved_policy)
        if saved_policy and reward != saved_policy.get("reward_binding"):
            raise Conflict("The training reward changed. Review the saved model again.")
        budget = self.require_inference_budget(db)
        aws = self.profile.compute.aws
        if aws and (
            (not serving_from and request.training_timeout_seconds > aws.max_training_seconds)
            or request.serving_seconds > aws.max_serving_seconds
        ):
            raise Conflict("Run time limits exceed this workspace's compute allowance")
        amounts = self._amounts(
            request.training_timeout_seconds,
            request.serving_seconds,
            serving_from,
            instance=request.instance_type,
        )
        if request.recipe.method == "reward":
            amounts.pop("serving")
        for stage, required in amounts.items():
            if required > getattr(request, f"max_{stage}_usd"):
                raise Conflict(f"The {stage} deadline exceeds its declared full compute allowance")
        return model, source, budget, reward

    def _admit(
        self,
        db,
        request,
        actor,
        *,
        draft=None,
        link=None,
        submitted_by=None,
        serving_from=None,
        reviewed_workflow=None,
    ):
        if (
            self.profile
            and self.rates
            and not serving_from
            and not reviewed_workflow
            and (
                self.profile.customer_cloud
                or self._training_rate(request.instance_type) < self.profile.compute.full_hourly_usd
            )
        ):
            raise Conflict("Review the GPU prices and send the workflow version before training.")
        if request.recipe.sample_every_steps and not serving_from and not reviewed_workflow:
            raise Conflict("Review the development prompts and time limit before training")
        if request.weights_from and not serving_from and not reviewed_workflow:
            raise Conflict("Review the workflow and starting weights before training")
        model, source, budget, reward = self._validate(db, request, serving_from, draft=draft)
        if self.profile.customer_cloud:
            self.files.check_training_files(request, model, reward, serving_from)
        for issue in self._request_blocks(db, request, budget, reuse=serving_from is not None):
            raise issue
        test_sha, check = review_split(self, source, request.model_dump(mode="json"))
        if request.capacity_retry_usd is not None and (
            serving_from is not None
            or not reviewed_workflow
            or request.capacity_retry_usd != self._capacity_retry(request, source, check, draft)
        ):
            raise Conflict("Review the current AWS capacity retry and its full cost")
        if request.capacity_retry_usd is not None:
            self.journal.check_allowance(
                self.journal.capacity(db, self.profile),
                self.profile,
                request.max_training_usd + request.max_serving_usd + request.capacity_retry_usd,
            )
        if check:
            check.require_policy()
        plan = workflow(
            self,
            request,
            model,
            source,
            budget,
            reward,
            check,
            test_sha,
            db=db,
            parent=self.journal.get(serving_from["run_id"], db) if serving_from else None,
            link=serving_from,
        )
        check_version(reviewed_workflow, plan)
        return self.journal.insert(
            db,
            request,
            self.profile,
            source,
            model,
            actor,
            workflow=plan,
            submitted_by=submitted_by,
            gpu_rates=self.rates,
            serving_digest=self.serving_digest,
            reward_binding=reward,
            learning_draft=link,
            serving_from=serving_from,
        )

    def draft(self, identifier):
        """Readiness is advisory. Submission repeats every gate before reserving funds."""
        with self.store.connection() as db:
            db.execute("BEGIN")
            draft, _ = self.drafts._row(db, identifier)
            items, truncated = self.journal.draft_runs(db, identifier)
            spec = TrainingDraftSpec.model_validate(draft["spec"])
            blockers = []
            if spec.source is None:
                blockers.append("Choose reviewed data")
            else:
                try:
                    source = self.drafts._source(spec, db)
                    if source != draft["source"]:
                        raise Conflict("Source permissions or the approved data version changed")
                    if self.profile and any(
                        p["project"] != self.profile.project for p in source["policies"]
                    ):
                        raise Conflict("The data project does not match managed compute")
                    if self.profile:
                        self.require_source_policy(source, spec.method)
                except (OSError, KeyError):
                    blockers.append("Restore or replace the unavailable data version")
                except ValueError as error:
                    blockers.append(str(error))
            if not spec.model_choice:
                blockers.append("Choose a base model")
            elif self.profile and not any(
                m.name == spec.model_choice and m.kind == "causal-lm" and spec.method in m.methods
                for m in self.profile.models
            ):
                blockers.append("Choose a registered base model with this method enabled")
            if spec.method in {"sft_env", "grpo_env"} and not self.harbor_enabled():
                blockers.append(
                    "Managed workflow training is not available yet; use a Harbor job plan"
                )
            if self.placement_blocked():
                blockers.append(CLOUD_REQUIRED)
            elif not self.profile:
                blockers.append("Connect managed compute in Deployment")
            elif not self.controller or not self.controller.accepting():
                blockers.append("Managed run controller is unavailable")
            else:
                try:
                    self.require_inference_budget(db)
                except Conflict as error:
                    blockers.append(str(error))
            return {
                "id": draft["id"],
                "digest": draft["digest"],
                "revision": draft["revision"],
                "ready": not blockers,
                "blockers": blockers,
                "items": [self.public(run) for run in items],
                "truncated": truncated,
            }

    def _draft_request(self, db, identifier, body: ManagedDraftRunCreate):
        # Both review and admission resolve the compact request in their own transaction.
        draft, _ = self.drafts._row(db, identifier)
        if draft["digest"] != body.expected_digest:
            raise Conflict("This draft changed. Reopen it before starting a run")
        spec = draft["spec"]
        if not spec["source"] or not spec["model_choice"]:
            raise Conflict("Choose reviewed data and a base model before starting a run")
        request = ManagedRunCreate.model_validate(
            {
                **body.model_dump(mode="json", exclude={"expected_digest", "recipe"}),
                "name": spec["name"],
                "source": spec["source"],
                "model": spec["model_choice"],
                "recipe": {
                    **body.recipe.model_dump(),
                    "method": spec["method"],
                    "max_steps": spec["max_steps"],
                },
            }
        )
        return draft, request

    def submit_draft(
        self,
        identifier,
        body: ManagedDraftRunCreate,
        actor,
        reviewed_profile=None,
        *,
        reviewed_workflow=None,
        submitted_by=None,
    ):
        # Per Datta, Compute build chat, 10 December 2026: resume saved learning
        # choices without requiring the customer to rebuild infrastructure setup.
        self.check_new_destination(body.id.hex, reviewed_profile)
        launch_digest = sha(
            encode({"draft_id": identifier, "request": body.model_dump(mode="json")})
        )
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM managed_runs WHERE id=?", (body.id.hex,)).fetchone():
                existing = self.journal.get(body.id.hex, db)
                if existing.get("learning_draft", {}).get("submission_sha256") != launch_digest:
                    raise Conflict(
                        "This request ID already submitted different choices; use a new ID"
                    )
                self.check_profile(reviewed_profile, existing)
                check_version(reviewed_workflow, existing.get("workflow"))
                return self.public(existing)
            self.check_profile(reviewed_profile)
            draft, request = self._draft_request(db, identifier, body)
            link = {k: draft[k] for k in ("id", "digest", "revision")}
            link.update(name=request.name, submission_sha256=launch_digest)
            run = self._admit(
                db,
                request,
                actor,
                draft=draft,
                link=link,
                submitted_by=submitted_by,
                reviewed_workflow=reviewed_workflow,
            )
            self.drafts._event(
                db,
                identifier,
                "managed_run_submitted",
                actor,
                {
                    "run_id": run["id"],
                    "revision": draft["revision"],
                    "digest": draft["digest"],
                },
            )
        self.controller.wake()
        return self.public(run)

    def _comparison(self, db, plan, compare_to):
        if compare_to is None:
            return {}
        return {"workflow_changes": compare(plan, self.journal.get(compare_to, db))}

    def _snapshot(self, db, row):
        # The worker lifecycle and admission are independent. Budget changes
        # never bump the run revision. Recheck in the same read transaction.
        run = self.public(row)
        if row["phase"] == "serving" and not row["stop_requested"]:
            from .model_inventory import ModelInventory

            try:
                self.artifact_access(row, db=db)
            except (Conflict, ValueError, KeyError, OSError, TypeError):
                run["request_state"] = "source_blocked"
            else:
                run["request_state"] = ModelInventory(self).serving(db, row, True)["state"]
        return run

    def get(self, identifier, compare_to=None, *, include_cases=False, include_recovery=False):
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = self.journal.get(identifier, db)
            run = self._snapshot(db, row)
            if include_recovery and row["phase"] == "failed":
                from .model_inventory import ModelInventory

                if recovery := ModelInventory(self).checkpoint_recovery(row, db):
                    run["checkpoint_recovery"] = recovery
                    # Keep the provider failure as history. Its old retry advice
                    # can contradict a completed check or a saved-model review.
                    run["progress"]["reason"] = "AWS had no GPU for the original evaluation."
                    run["next_action"] = (
                        "view_recheck" if recovery["state"] == "graded" else recovery["state"]
                    )
            synthetic = row.get("source", {}).get("evidence_kind") == "synthetic"
            if (
                include_cases
                and synthetic
                and "checkpoint_share" not in (row.get("serving_from") or {})
            ):
                if cases := case_results(
                    row["result"].get("evaluation") or {},
                    run.get("compute_estimates", {}).get("serving", {}),
                ):
                    run["evaluation_cases"] = cases
            if has_receipts(self, row, db):
                run["private_steps"] = True
            run.update(self._comparison(db, run.get("workflow"), compare_to))
            if costs := inference_economics(
                db, run, cleanup_complete=row["result"].get("cleanup_complete") is True
            ):
                run["inference_cost"] = costs
            return run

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
        return self.journal.saved_profile(db, run)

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

    def export_adapter(self, identifier):
        """Resolve a training run and verify only the adapter for a checkpoint transfer."""
        run = self.journal.get(identifier)
        if (
            "serving_from" in run
            or run["source"]["evidence_kind"] != "synthetic"
            or run["result"].get("artifact", {}).get("kind") != "causal-lm"
            or run["result"].get("evaluation", {}).get("gate_passed") is not True
        ):
            raise Conflict("Choose an evaluated synthetic language model training run")
        profile = self.artifact_access(run, verify_files=True)
        files = ManagedFiles(self.settings, profile)
        manifest = files.artifact(run, run["result"]["artifact"]["sha256"], adapter_only=True)
        self.artifact_access(self.journal.get(identifier))
        return manifest, files.folder(identifier) / "output" / "adapter"

    def export(self, identifier):
        run = self.journal.get(identifier)
        if run.get("serving_from", {}).get("evaluation_only") == "base":
            raise Conflict("Base checks do not produce an export")
        if "artifact" not in run["result"]:
            raise Conflict("This run has no verified exported model yet")
        profile = self.artifact_access(run, verify_files=True)
        if "serving_from" in run:
            parent = self.journal.get(run["serving_from"]["run_id"])
            if (
                "serving_from" in parent
                or parent["result"]["artifact"] != run["result"]["artifact"]
            ):
                raise Conflict("Saved weights no longer match this session")
            return self.export(parent["id"])
        files = ManagedFiles(self.settings, profile)
        manifest = files.artifact(run, run["result"]["artifact"]["sha256"])
        # File hashing can be long. A withdrawal/expiry during verification must
        # take effect before a manifest or any bytes are returned.
        self.artifact_access(self.journal.get(identifier))
        return manifest, files.folder(identifier) / "output"

    def list(self):
        with self.store.connection() as db:
            db.execute("BEGIN")
            return {"items": [self._snapshot(db, run) for run in self.journal.list(db=db)]}

    def stop(self, identifier, actor):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            current = self.request_stop(db, identifier, actor)
        if self.controller:
            self.controller.wake()
        return self.public(current)

    def request_stop(self, db, identifier, actor):
        current = self.journal.get(identifier, db)
        # A stop may race the handoff after cleanup. A separately approved manual
        # restart never belongs to the original automatic retry authorization.
        retry_id = current["result"].get("capacity_retry", {}).get("run_id")
        if current["phase"] == "failed" and retry_id:
            child = self.journal.get(retry_id, db)
            link = child.get("serving_from", {})
            if (
                not link.get("start_before")
                or link.get("run_id") != identifier
                or link.get("parent_digest") != current["digest"]
            ):
                raise Conflict("Check the linked capacity retry before stopping")
            self._stop_active(db, child, actor)
        return self._stop_active(db, current, actor)

    def _stop_active(self, db, current, actor):
        if current["phase"] not in TERMINAL and not current["stop_requested"]:
            current = self.journal.save(db, current, stop=True, actor=actor)
            endpoint = current["result"].get("endpoint", {}).get("model")
            if endpoint:
                db.execute("UPDATE inference_endpoints SET enabled=0 WHERE name=?", (endpoint,))
        return current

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
