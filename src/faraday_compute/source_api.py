"""Authenticated data workspace. Browser imports accept content, never server paths."""

import re
import tempfile
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field, StrictBool, field_validator
from starlette.concurrency import run_in_threadpool

from . import cpu_revisions, cpu_trial, prompt_comparisons, reply_trials, workspace_budget
from .api_examples import SOURCE_EXAMPLES
from .api_schema import json_request
from .column_plan import PlanRequest, suggest_columns
from .config import Settings
from .connectors import strict_json
from .dataset_checks import DatasetChecks
from .db import DatabaseError
from .environment_api import PERSONAL_KEY_PARAMETERS, comparison_keys, review_actor
from .environment_models import DatasetBenchmark, DatasetBenchmarkPreview
from .environment_reply_review import ReplyReview
from .environment_runs import ComparisonRuns
from .environment_service import EnvironmentService
from .follow_ups import FollowUpApproval, FollowUpRequest, follow_up_options, follow_ups
from .learning_models import Actor, Contract, Digest, Name
from .managed_api import profile_header, workspace_policy
from .prompt_comparisons import PromptSet, SendPrompt, StartComparison
from .record_practice import RecordPractice, practice_examples
from .reply_drafts import ReplyDraft, draft_replies
from .reviewed_uploads import MAX_UPLOAD, ReviewedUpload, build_reviewed, save_reviewed
from .source_data import SourceStore, encode, sha
from .source_demo import run_data_demo
from .source_eligibility import SourceEligibility
from .source_models import DatasetSpec, SourceSpec
from .source_preview import preview_source
from .store import Conflict
from .synthetic_examples import DraftRecipe, SyntheticExamples, draft_recipe, synthetic_examples
from .training_variants import VariantApproval, VariantRequest, generate
from .upload_impact import upload_impact


class WithdrawUpload(Contract):
    snapshot_id: Digest
    confirm_withdrawal_and_stop: StrictBool


class EvalSuiteUpload(ReviewedUpload):
    approve_retained_copy: StrictBool


PROFILE_PARAMETERS = {
    "parameters": [
        {
            "in": "header",
            "name": "X-Faraday-Profile-SHA256",
            "description": "Use compute.profile_sha256 from the reviewed managed run catalog. "
            "Required for company data on a customer compute account.",
            "schema": {"type": "string", "pattern": "^[a-f0-9]{64}$"},
        }
    ]
}


def upload_request(model, *, description):
    return {
        **json_request(model, examples={}, limit=MAX_UPLOAD, description=description),
        **PROFILE_PARAMETERS,
    }


class UploadSource(Contract):
    name: Name
    kind: Literal["erp_jsonl", "erp_csv"]
    content: Annotated[str, Field(min_length=1, max_length=1048576)]
    project: Name
    evidence_kind: Literal["synthetic", "customer"]
    id_field: str = "id"
    include_fields: list[str] = Field(default_factory=list, max_length=100)
    principals: list[Actor] = Field(min_length=1, max_length=100)
    rights_ref: Annotated[str, Field(min_length=1, max_length=1000)]
    approved_by: Actor
    approved_for_training_and_evaluation: Literal[True]

    @field_validator("approved_for_training_and_evaluation", mode="before")
    @classmethod
    def explicit_approval(cls, value):
        if value is not True:
            raise ValueError("Explicit training and evaluation approval required")
        return value


def data_router(
    settings: Settings, environments: EnvironmentService, comparisons: ComparisonRuns
) -> APIRouter:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", settings.tenant):
        raise ValueError("Use a valid tenant identifier")
    router = APIRouter(prefix="/v1/data", tags=["Company data"])
    store = SourceStore(settings.data_dir / settings.tenant / "sources")
    eligibility = SourceEligibility(settings)
    checks = DatasetChecks(environments)

    def describe(manifest: dict) -> dict:
        source = manifest.get("source", {})
        return {
            **store.summary(manifest),
            "name": source.get("name", manifest.get("spec", {}).get("name")),
            "project": source.get("policy", manifest.get("policy", {})).get("project"),
            "source_kind": source.get("kind"),
            "metric": manifest.get("spec", {}).get("metric"),
            "group_counts": manifest.get("group_counts"),
            **({"reviewed_upload": True} if manifest.get("reviewed_upload") is True else {}),
            **(
                {
                    "training_review": {
                        k: manifest["training_review"][k]
                        for k in ("source_dataset", "added", "version")
                    }
                }
                if "training_review" in manifest
                else {}
            ),
            **(
                {
                    "training_variants": {
                        key: manifest["training_variants"][key]
                        for key in ("added", "recipe", "source_dataset")
                    }
                }
                if "training_variants" in manifest
                else {}
            ),
        }

    async def approved_rows(request: Request, model=ReviewedUpload):
        unreviewed_account = False
        if model in (ReviewedUpload, EvalSuiteUpload, FollowUpRequest, FollowUpApproval):
            # Reject a changed operator profile before consuming any approved rows.
            managed = request.app.state.managed_runs
            pin = profile_header(request)
            managed.check_profile(pin)
            unreviewed_account = not pin and bool(
                managed.profile and managed.profile.customer_cloud
            )
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > MAX_UPLOAD:
                raise HTTPException(
                    413, "Use a smaller file. Reviewed payloads are limited to 2 MiB."
                )
            raw.extend(chunk)
        try:
            body = model.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            if model in (PromptSet, SendPrompt, StartComparison, reply_trials.ReplyTrialRequest):
                raise HTTPException(
                    422, "Check approval and select distinct prompts without private details."
                ) from None
            if model is ReplyDraft:
                raise HTTPException(
                    422, "Check the prompt for private details and approve one request"
                ) from None
            raise HTTPException(422, "Check the approved fields, rows and group hashes") from None
        if unreviewed_account and body.evidence_kind == "customer":
            raise HTTPException(
                409, "Review the connected compute profile before uploading company data."
            )
        # A valid file pin alone cannot prove the workload identity still has the
        # reviewed bucket. Cluster uploads check the namespace and PVC in save_reviewed.
        if (
            model in (ReviewedUpload, EvalSuiteUpload, FollowUpRequest, FollowUpApproval)
            and body.evidence_kind == "customer"
            and managed.profile
            and managed.profile.requires_reviewed_connection
            and managed.profile.compute.aws
        ):
            await run_in_threadpool(managed.verify_customer_connection, pin, allow_setup=True)
        return body

    def trial_gate(request):
        def allowed(dataset):
            state = request.app.state
            managed = state.managed_runs
            return cpu_trial.permitted(
                dataset, managed.settings, managed.profile, state.synthetic_only
            )

        return allowed

    @router.post("/column-plan")
    def column_plan(body: PlanRequest):
        """Suggest a mapping with one approved model call using only headers and counts."""
        return suggest_columns(environments.inference, body)

    @router.post(
        "/reply-drafts",
        summary="Draft two unranked replies with one approved inference request",
        openapi_extra=upload_request(
            ReplyDraft,
            description="Send one checked prompt to a budgeted endpoint. No dataset is saved.",
        ),
    )
    async def reply_drafts(request: Request):
        if getattr(request.state, "workspace_role", "admin") == "viewer":
            raise HTTPException(403, "An operator must approve drafting")
        state = request.app.state
        managed = state.managed_runs
        profile = managed.profile
        if state.synthetic_only or (
            profile and not profile.compute.customer_uploads_enabled(managed.settings)
        ):
            raise HTTPException(403, "This workspace cannot send uploaded prompts for drafting")
        pin = profile_header(request, required=bool(profile and profile.customer_cloud))
        managed.check_profile(pin)
        body = await approved_rows(request, ReplyDraft)
        if profile and profile.customer_cloud:
            await run_in_threadpool(managed.verify_customer_connection, pin, allow_setup=True)
        return await run_in_threadpool(draft_replies, environments.inference, body)

    async def comparison_input(request, model):
        actor = review_actor(request)
        state = request.app.state
        managed = state.managed_runs
        profile = managed.profile
        if state.synthetic_only or (
            profile and not profile.compute.customer_uploads_enabled(managed.settings)
        ):
            raise HTTPException(403, "This workspace cannot send uploaded prompts for comparison")
        pin = profile_header(request, required=bool(profile and profile.customer_cloud))
        managed.check_profile(pin)
        body = await approved_rows(request, model)
        if model is not PromptSet and profile and profile.customer_cloud:
            await run_in_threadpool(managed.verify_customer_connection, pin, allow_setup=True)
        return body, actor, pin

    @router.post(
        "/reply-trials/preview",
        openapi_extra=upload_request(
            PromptSet,
            description="Check a tab-only comparison. No model requests or saved prompts.",
        ),
    )
    async def preview_trial(request: Request):
        comparison_keys(request)
        args = await comparison_input(request, PromptSet)
        return await run_in_threadpool(reply_trials.preview, environments, *args)

    @router.post(
        "/reply-trials/requests",
        openapi_extra={
            **upload_request(
                reply_trials.ReplyTrialRequest,
                description="Send one prompt. Supply only the requested provider header.",
            ),
            "parameters": [*PROFILE_PARAMETERS["parameters"], *PERSONAL_KEY_PARAMETERS],
        },
    )
    async def send_trial(request: Request):
        body, actor, pin = await comparison_input(request, reply_trials.ReplyTrialRequest)
        keys = comparison_keys(request, [body.personal_provider] if body.personal_provider else [])
        data = await run_in_threadpool(reply_trials.send, environments, body, actor, pin, keys)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @router.get("/prompt-comparisons")
    def prompt_history(request: Request):
        """Recent two-model prompt comparisons. No prompts or replies."""
        return prompt_comparisons.history(environments, review_actor(request))

    @router.post(
        "/prompt-comparisons/preview",
        openapi_extra=upload_request(
            PromptSet,
            description="Check two models and the combined hold. No saved prompts or model calls.",
        ),
    )
    async def preview_prompts(request: Request):
        body, _, pin = await comparison_input(request, PromptSet)
        return await run_in_threadpool(prompt_comparisons.preview, environments, body, pin)

    @router.post(
        "/prompt-comparisons/resume-preview",
        openapi_extra=upload_request(
            PromptSet,
            description="Verify the original comparison and quote only the remaining requests.",
        ),
    )
    async def preview_remaining_prompts(request: Request):
        args = await comparison_input(request, PromptSet)
        return await run_in_threadpool(prompt_comparisons.resume_preview, environments, *args)

    @router.post(
        "/prompt-comparisons",
        status_code=201,
        openapi_extra=upload_request(
            StartComparison,
            description="Save prompt fingerprints with capture approval. No model calls.",
        ),
    )
    async def start_prompts(request: Request):
        args = await comparison_input(request, StartComparison)
        return await run_in_threadpool(prompt_comparisons.start, environments, *args)

    @router.post(
        "/prompt-comparisons/{run_id}/requests",
        openapi_extra=upload_request(
            SendPrompt,
            description="Send one approved prompt to the next endpoint, in preview order.",
        ),
    )
    async def send_prompt(run_id: UUID, request: Request):
        args = await comparison_input(request, SendPrompt)
        return await run_in_threadpool(prompt_comparisons.send, environments, str(run_id), *args)

    @router.post("/prompt-comparisons/results")
    def saved_prompt_results(body: prompt_comparisons.SavedReviews, request: Request):
        """Compare your completed reviews on the same requests. No model calls."""
        return prompt_comparisons.results(environments, body, review_actor(request))

    @router.post("/prompt-comparisons/{run_id}/reply-review")
    def review_prompt_pair(run_id: UUID, body: ReplyReview, request: Request):
        """Review blind pairs or inspect a miss after voting. No additional model calls."""
        return prompt_comparisons.review(environments, str(run_id), review_actor(request), body)

    @router.post("/synthetic-examples")
    def generate_examples(body: SyntheticExamples):
        """Preview synthetic rows, optionally with extra test-only comparisons. No model calls."""
        return synthetic_examples(body)

    @router.post("/record-practice")
    def record_practice(body: RecordPractice):
        """Generate synthetic practice cases from a public task name and seed only."""
        return practice_examples(body)

    @router.post("/synthetic-examples/draft")
    def suggest_rule(body: DraftRecipe):
        """Use one approved, budgeted inference call to propose an editable numeric rule."""
        return draft_recipe(environments.inference, body)

    @router.post(
        "/eval-suites",
        status_code=201,
        openapi_extra=upload_request(
            EvalSuiteUpload,
            description="Store reviewed rows and a verified environment. No model calls.",
        ),
    )
    async def eval_suite(request: Request):
        """Build train/dev/test splits, check the grader and save a reusable environment."""
        body = await approved_rows(request, EvalSuiteUpload)
        if not body.approve_retained_copy:
            raise HTTPException(422, "Approve the additional environment copy")
        profile = request.app.state.managed_runs.profile
        if profile:
            snapshot, dataset = await run_in_threadpool(
                save_reviewed, body, request.app.state.managed_runs.settings, profile, store
            )
        else:
            if body.project != "workspace":
                raise Conflict("Use project workspace for evaluations without managed compute")
            if body.evidence_kind != "synthetic" and request.app.state.synthetic_only:
                raise Conflict("Company uploads are disabled for this installation")
            snapshot, dataset = await run_in_threadpool(build_reviewed, body, settings, store)
        assessment = await run_in_threadpool(
            checks.run, dataset["id"], retain=True, can_train=trial_gate(request)
        )
        return {
            "snapshot": describe(snapshot),
            "dataset": describe(dataset),
            "evaluation": assessment,
        }

    @router.post(
        "/reviewed-uploads",
        status_code=201,
        summary="Save reviewed examples and build group-separated SFT and evaluation files",
        openapi_extra=upload_request(
            ReviewedUpload,
            description="Only approved, projected rows. Hash group IDs before upload. "
            "This creates a dataset without reserving compute.",
        ),
    )
    async def reviewed_upload(request: Request):
        body = await approved_rows(request)
        managed = request.app.state.managed_runs
        snapshot, dataset = await run_in_threadpool(
            save_reviewed, body, managed.settings, managed.profile, store
        )
        await run_in_threadpool(eligibility.require, dataset)
        options = await run_in_threadpool(follow_up_options, store, dataset)
        return {"snapshot": describe(snapshot), "dataset": {**describe(dataset), **options}}

    @router.post(
        "/reviewed-uploads/practice",
        summary="Try an evaluation check on synthetic examples without saving a dataset",
        openapi_extra=json_request(
            ReviewedUpload,
            examples={},
            limit=MAX_UPLOAD,
            description="Only synthetic examples in project practice. No model calls or GPU.",
        ),
    )
    async def practice_check(request: Request):
        return await run_in_threadpool(checks.run, await approved_rows(request))

    @router.get("/datasets/{identifier}/impact")
    def impact(identifier: Digest, request: Request):
        """Workspace-only inventory of a reviewed source, excluding training content."""
        if getattr(request.state, "workspace_role", "admin") == "viewer":
            raise HTTPException(403, "An operator must review source use")
        try:
            return upload_impact(eligibility, request.app.state.managed_runs.journal, identifier)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Dataset not found") from exc

    @router.post("/datasets/{identifier}/withdraw")
    def withdraw(identifier: Digest, body: WithdrawUpload, request: Request):
        """Withdraw the source. Managed runs will stop when they recheck permission."""
        if not body.confirm_withdrawal_and_stop:
            raise HTTPException(422, "Confirm withdrawal and stopping affected managed runs")
        try:
            status = eligibility.withdraw_upload(
                identifier,
                body.snapshot_id,
                request.state.principal.get("email") or "operator-token",
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, "Dataset not found") from exc
        return {"id": identifier, "source_eligibility": status}

    @router.post("/datasets/{identifier}/eval-check")
    def eval_check(identifier: str, request: Request):
        """Check dev graders without test scoring, model calls or a retained copy."""
        return checks.run(identifier, can_train=trial_gate(request))

    @router.post("/datasets/{identifier}/cpu-trial")
    def train_trial(identifier: str, body: cpu_trial.TrialRequest, request: Request):
        """Fit temporary CPU models on training rows. Compare only on the pinned dev split."""
        return checks.run(identifier, trial=body, can_train=trial_gate(request))

    @router.post(
        "/datasets/{identifier}/cpu-revisions/preview",
        openapi_extra=json_request(
            cpu_revisions.PreviewRevision,
            examples={},
            limit=MAX_UPLOAD,
            description="Reviewed additions and optional separate checks. No data saved.",
        ),
    )
    async def preview_cpu_revision(identifier: str, request: Request):
        """Refit in temporary storage. Keep practice results separate from development scores."""
        body = await approved_rows(request, cpu_revisions.PreviewRevision)
        return await run_in_threadpool(
            checks.run, identifier, trial=body, can_train=trial_gate(request)
        )

    @router.post(
        "/datasets/{identifier}/cpu-revisions",
        status_code=201,
        openapi_extra=json_request(
            cpu_revisions.SaveRevision,
            examples={},
            limit=MAX_UPLOAD,
            description="Save only the reviewed additions. Omit temporary checks.",
        ),
    )
    async def save_cpu_revision(identifier: str, request: Request):
        """Save only the reviewed version, with identical development and test partitions."""
        body = await approved_rows(request, cpu_revisions.SaveRevision)
        result = await run_in_threadpool(
            checks.run, identifier, trial=body, can_train=trial_gate(request)
        )
        dataset = await run_in_threadpool(store.load, "datasets", result["preview_id"])
        return {**result, "dataset": describe(dataset)}

    @router.post("/datasets/{identifier}/benchmark-preview")
    def preview_dataset_benchmark(identifier: str, body: DatasetBenchmarkPreview, request: Request):
        """Check the grader and estimate a dev hold without saving tasks or calling models."""
        comparison_keys(request)
        result = checks.run(identifier, preview=body, can_train=trial_gate(request))
        result["estimate"]["worker_accepting"] = comparisons.status()["accepting"]
        return result

    @router.post("/datasets/{identifier}/benchmark-plan")
    def dataset_benchmark(identifier: str, body: DatasetBenchmark, request: Request):
        """Verify the grader, retain this exact environment and quote a dev run. No calls."""
        comparison_keys(request)
        result = checks.run(
            identifier,
            retain=True,
            expected_dev_sha256=body.expected_dev_sha256,
            can_train=trial_gate(request),
        )
        if body.benchmark is None:
            return result
        plan = environments.plan(result["environment_id"], body.benchmark)
        return {**result, "plan": {**plan, "worker": comparisons.status()}}

    def reviewed_variants(identifier, body, request):
        if getattr(request.state, "workspace_role", "admin") == "viewer":
            raise HTTPException(403, "An operator must review training examples")
        parent = store.metadata("datasets", identifier)
        eligibility.require(parent)
        managed = request.app.state.managed_runs
        profile = managed.profile
        company = parent["evidence_kind"] == "customer"
        pin = profile_header(request, required=bool(company and profile and profile.customer_cloud))
        managed.check_profile(pin)
        if company and profile and profile.requires_reviewed_connection and profile.compute.aws:
            managed.verify_customer_connection(pin, allow_setup=True)
        return generate(
            store,
            identifier,
            managed.settings,
            profile,
            body,
            synthetic_only=request.app.state.synthetic_only,
        )

    @router.post(
        "/datasets/{identifier}/training-variants/preview",
        openapi_extra=PROFILE_PARAMETERS,
        summary="Preview synthetic inputs from approved SFT training rows without writing data",
    )
    def preview_variants(identifier: str, body: VariantRequest, request: Request):
        return reviewed_variants(identifier, body, request)

    @router.post(
        "/datasets/{identifier}/training-variants",
        openapi_extra=PROFILE_PARAMETERS,
        status_code=201,
        summary="Save reviewed training variants in a new dataset with unchanged holdouts",
    )
    def apply_variants(identifier: str, body: VariantApproval, request: Request):
        dataset = reviewed_variants(identifier, body, request)
        return {"dataset": describe(dataset)}

    async def reviewed_follow_ups(identifier: str, request: Request, model):
        if getattr(request.state, "workspace_role", "admin") == "viewer":
            raise HTTPException(403, "An operator must review training follow-ups")
        eligibility.require(store.metadata("datasets", identifier))
        body = await approved_rows(request, model)
        managed = request.app.state.managed_runs
        return await run_in_threadpool(
            follow_ups,
            store,
            identifier,
            managed.settings,
            managed.profile,
            body,
            synthetic_only=request.app.state.synthetic_only,
        )

    @router.post(
        "/datasets/{identifier}/follow-ups/preview",
        summary="Preview unanswered follow-ups from SFT training rows without model calls",
        openapi_extra=upload_request(
            FollowUpRequest,
            description="Preview new situations for review. The original answers stay out.",
        ),
    )
    async def preview_follow_ups(identifier: str, request: Request):
        return await reviewed_follow_ups(identifier, request, FollowUpRequest)

    @router.post(
        "/datasets/{identifier}/follow-ups",
        status_code=201,
        summary="Add explicitly answered follow-ups to training while keeping both holdouts fixed",
        openapi_extra=upload_request(
            FollowUpApproval,
            description="Save only the approved replies in a new version. No jobs start.",
        ),
    )
    async def save_follow_ups(identifier: str, request: Request):
        dataset = await reviewed_follow_ups(identifier, request, FollowUpApproval)
        return {"dataset": describe(dataset)}

    @router.get("/workspace")
    def workspace(
        request: Request,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=200)] = 200,
        inventory: Annotated[str | None, Query(pattern=r"^[a-f0-9]{64}$")] = None,
        kind: Literal["snapshots", "datasets"] | None = None,
    ):
        """Page verified entries. Pin the inventory when requesting additional pages."""

        def recent(source):
            entries = []
            for path in (store.directory / source).glob("*"):
                if not re.fullmatch(r"[a-f0-9]{64}", path.name):
                    continue
                try:
                    stamp = path.lstat().st_mtime_ns
                except OSError:
                    stamp = 0  # Still account for unreadable entries during verification.
                entries.append((stamp, path.name))
            return [(source, name) for _, name in sorted(entries, reverse=True)]

        # Interleave the two lists so a workspace full of sources can still
        # open a just-saved dataset. Verify the contents only for this page.
        pairs = zip_longest(recent("datasets"), recent("snapshots"))
        entries = [entry for pair in pairs for entry in pair if entry is not None]
        revision = sha(encode(entries))
        if inventory is not None and inventory != revision:
            raise Conflict("Saved data changed. Refresh the workspace before loading more.")
        if kind:
            entries = [entry for entry in entries if entry[0] == kind]
        artifacts, errors = [], []
        for source, identifier in entries[offset : offset + limit]:
            try:
                artifacts.append(describe(store.load(source, identifier)))
            except (OSError, ValueError, KeyError):
                errors.append({"id": identifier, "kind": source, "error": "Integrity check failed"})
        following = offset + limit if offset + limit < len(entries) else None
        # Only the authenticated loopback UI needs this path to form a client command.
        # It is not part of the MCP workspace projection.
        link = {}
        if (
            getattr(request.app.state, "private_mcp", False)
            and request.client
            and request.client.host in {"127.0.0.1", "::1"}
            and request.state.principal.get("method") == "operator_token"
        ):
            from .mcp.private import desktop_launcher_available

            link["private_mcp_directory"] = str(settings.data_dir)
            if settings.private_mcp_desktop and desktop_launcher_available(settings.data_dir):
                link["private_mcp_desktop"] = True
        if getattr(request.state, "workspace_role", "admin") == "admin":
            try:
                link.update(workspace_budget.notice(environments.store))
            except (ValueError, DatabaseError):
                # Keep Stop and other recovery actions reachable. Paid admissions
                # continue to check the original ledger under the write lock.
                link["budget_notice_unavailable"] = True
        return {
            **link,
            **workspace_policy(request, settings.tenant),
            "workspace_name": request.app.state.workspace_name,
            "artifacts": artifacts,
            "errors": errors,
            "inventory": revision,
            "total": len(entries),
            "offset": offset,
            "limit": limit,
            "next_offset": following,
            "truncated": following is not None,
            "apply_enabled": settings.apply_enabled,
            "network_policy_verified": settings.network_policy_verified,
            "cluster_configured": bool(settings.context),
            "cluster_context": settings.context or None,
        }

    @router.get("/artifacts/{kind}/{identifier}")
    def artifact(kind: str, identifier: str):
        try:
            manifest = store.load(kind, identifier)
            flags = (
                {"withdrawal_supported": True, **follow_up_options(store, manifest)}
                if manifest.get("reviewed_upload")
                else {}
            )
            return {**manifest, **flags, "source_eligibility": eligibility.inspect(manifest)}
        except FileNotFoundError as exc:
            raise HTTPException(404, "Artifact not found") from exc

    @router.get("/artifacts/{kind}/{identifier}/files/{filename}")
    def download(kind: str, identifier: str, filename: str, request: Request):
        manifest = artifact(kind, identifier)
        if filename not in {"manifest.json", *manifest["files"]}:
            raise HTTPException(404, "Artifact file not found")
        try:
            with eligibility.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                eligibility.authorize_download(
                    manifest, filename, request.state.principal.get("email") or "operator-token", db
                )
        except DatabaseError:
            raise HTTPException(
                503, "Could not authorize the download; check operator storage"
            ) from None
        return FileResponse(
            store.directory / kind / identifier / filename,
            filename=filename,
            media_type="application/octet-stream",
            headers={"Cache-Control": "no-store"},
        )

    @router.get("/snapshots/{identifier}/preview")
    def preview(identifier: str):
        try:
            eligibility.require(store.metadata("snapshots", identifier))
            return preview_source(store, identifier)
        except FileNotFoundError as exc:
            raise HTTPException(404, "Source snapshot not found") from exc

    def import_content(body: UploadSource):
        with tempfile.TemporaryDirectory(prefix="faraday-import-") as temporary:
            source = Path(temporary) / "source"
            source.write_text(body.content, encoding="utf-8")
            source.chmod(0o600)
            spec = SourceSpec(
                name=body.name,
                kind=body.kind,
                path=str(source),
                evidence_kind=body.evidence_kind,
                id_field=body.id_field,
                include_fields=body.include_fields,
                policy={
                    "tenant": settings.tenant,
                    "project": body.project,
                    "principals": body.principals,
                    "allowed_uses": ["training", "evaluation"],
                    "rights_ref": body.rights_ref,
                    "approved_by": body.approved_by,
                },
            )
            return describe(store.snapshot(spec))

    @router.post(
        "/imports",
        status_code=201,
        summary="Import an approved source export",
        description="Operator-only import of CSV or JSONL text. Explicit training and "
        "evaluation approval is required. No server filesystem path, ERP credential or live "
        "system connection is accepted. Map fields and split a dataset after importing.",
        openapi_extra=json_request(
            UploadSource,
            examples=SOURCE_EXAMPLES,
            limit=2_097_152,
            description="Maximum 2 MiB request. Content is at most 1,048,576 characters. "
            "JSONL/CSV is a string in the content field. Use evidence_kind=synthetic only "
            "for synthetic records. Permission references declare reviewed rights; "
            "they do not grant access.",
        ),
    )
    async def import_source(request: Request):
        """Import bounded approved JSONL/CSV text; entire encoded request capped at 2 MiB."""
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 2 * 1024 * 1024:
                raise HTTPException(413, "Import request exceeds 2 MiB")
        try:
            body = UploadSource.model_validate(strict_json(raw.decode()))
        except (ValueError, TypeError, RecursionError):
            raise HTTPException(422, "Invalid import fields or missing data-use approval") from None
        return await run_in_threadpool(import_content, body)

    @router.post("/datasets", status_code=201)
    def build(body: DatasetSpec):
        """Omit split_seed to find a nonempty split. An explicitly supplied seed is fixed."""
        try:
            for snapshot in body.snapshot_ids:
                eligibility.require(store.metadata("snapshots", snapshot))
            return describe(store.build(body, auto_split="split_seed" not in body.model_fields_set))
        except FileNotFoundError as exc:
            raise HTTPException(404, "Source snapshot not found") from exc

    @router.post("/demo", status_code=201)
    def demo():
        with tempfile.TemporaryDirectory(prefix="faraday-example-") as temporary:
            result = run_data_demo(Path(temporary) / "example", store, settings.tenant)
        return {
            "snapshot": describe(store.load("snapshots", result["snapshot"]["id"])),
            "dataset": describe(store.load("datasets", result["dataset"]["id"])),
            "boundary": result["boundary"],
        }

    return router
