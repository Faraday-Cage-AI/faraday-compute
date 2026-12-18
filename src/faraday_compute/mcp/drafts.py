"""Turn an approved data version into the same training draft Studio opens."""

from uuid import UUID

from pydantic import Field, StrictBool

from ..improvement.options import ModelLabel, Options, SourceQuery
from ..learning_models import Contract, Digest
from ..models import Slug
from ..source_data import encode, sha
from ..training_draft_models import TrainingDraftCreate, TrainingDraftSpec, TrainingSource
from .operator import Problem


class Preview(SourceQuery):
    name: Slug
    model_choice: ModelLabel | None = None
    max_steps: int | None = Field(default=None, ge=1, le=10000, strict=True)


class Approval(Contract):
    review_id: UUID
    approved_digest: Digest
    approved: StrictBool


async def inspect_options(op, query):
    body = query.model_dump(mode="json", include=set(SourceQuery.model_fields))
    raw = await op.request("improvements/draft-options", body)
    options = Options.model_validate(raw)
    if options.model_dump(mode="json", include=set(SourceQuery.model_fields)) != body:
        raise Problem("The data or training method changed. Reopen the source in Studio.")
    if options.dev_groups < 2:
        raise Problem("Use data with at least two independent development groups for Auto improve.")
    return options


async def preview_improvement_draft(op, args: Preview):
    """After saving data, use dataset.id as source_id or an approved environment ID
    with source_kind="environments". Pick a method and draft name. If there's one
    local model, preview it. Otherwise choose a returned model_choice and retry.
    Show the exact preview before saving. No data copy, training or paid job.
    """
    options = await inspect_options(op, args)
    matches = [c for c in options.choices if args.model_choice in (None, c.model_choice)]
    if len(matches) != 1:
        return {
            "choices": [c.model_dump(mode="json") for c in options.choices],
            "next": "choose_model" if options.choices else "configure_local_profile",
        }
    model = matches[0]
    steps = args.max_steps or min(model.step_limit, 100)
    if steps > model.step_limit or (args.method == "grpo_env" and steps < 2):
        raise Problem(
            "Choose steps within this local model's limits. Workflow RL needs at least two."
        )
    create = TrainingDraftCreate(
        spec=TrainingDraftSpec(
            name=args.name,
            model_choice=model.model_choice,
            method=args.method,
            max_steps=steps,
            source=TrainingSource(kind=args.source_kind, id=args.source_id),
        )
    )
    preview = {
        **create.model_dump(mode="json"),
        "source": options.model_dump(mode="json", exclude={"choices"}),
        "model": model.model_dump(mode="json"),
    }
    digest = sha(encode(preview))
    review = op.remember("improvement-draft", (digest, create, model, args))
    return {"draft": preview, "review_id": review, "digest": digest}


async def save_improvement_draft(op, args: Approval):
    """Save only the exact approved local draft. This starts no compute.
    On interruption check improvement_drafts for the previewed draft ID.
    Use the saved draft_id and draft_digest with preview_improvement.
    """
    digest, create, model, request = op.review("improvement-draft", args.review_id)
    if not args.approved or args.approved_digest != digest:
        raise Problem("Approve the exact reviewed draft.")
    options = await inspect_options(op, request)
    if [c for c in options.choices if c.model_choice == model.model_choice] != [model]:
        raise Problem("The selected model changed. Review a new draft.")
    if op.pending.pop(args.review_id, None) is None:
        raise Problem("Expired or consumed review. Check Studio before saving.")
    payload = create.model_dump(mode="json")
    saved = await op.request("training-drafts", payload)
    if (
        saved.get("tenant") != op.tenant
        or saved.get("spec") != payload["spec"]
        or saved.get("id") != payload["id"]
        or saved.get("ready_for_setup") is not True
        or saved.get("revision") != 1
    ):
        raise Problem("Could not verify this draft. Check Studio before saving again.")
    return Saved(draft_id=create.id, draft_digest=saved["digest"]).model_dump(mode="json")


class Saved(Contract):
    draft_id: UUID
    draft_digest: Digest
