"""Discover workspace-owned local policies for one eligible source, without loading weights."""

from collections import defaultdict
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, ValidationError

from ..learning_models import Digest
from ..models import StrictModel, TrainingMethod
from ..store import Conflict
from ..training_draft_models import TrainingDraftSpec, TrainingSource
from .inputs import profile_digest, profiles

# Only public aliases or owner/model IDs. The operator owns paths and revisions.
ModelLabel = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]*(/[A-Za-z0-9][A-Za-z0-9._+-]*)?$", max_length=300),
]


label = TypeAdapter(ModelLabel)


def selected_profile(choices, draft, synthetic_only):
    if not draft["ready_for_setup"]:
        return None
    source, spec = draft["source"], draft["spec"]
    if synthetic_only and source["evidence_kind"] != "synthetic":
        return None
    matches = [
        p
        for p in choices
        if p.method == spec["method"]
        and p.model_choice == spec["model_choice"]
        and p.source_id in (None, source["id"])
        and p.project == source["policies"][0]["project"]
    ]
    if len(matches) != 1:
        return None
    profile = matches[0]
    route = profile.aws
    if route and (
        str(route.preset.draft_id) != str(draft["id"])
        or route.preset.draft_digest != draft["digest"]
        or source["evidence_kind"] != "synthetic"
    ):
        return None
    return profile


class SourceQuery(StrictModel):
    source_id: Digest
    source_kind: Literal["datasets", "environments"] = "datasets"
    method: TrainingMethod = "sft"


class Choice(StrictModel):
    model_choice: ModelLabel
    base_model_sha256: Digest
    profile_sha256: Digest
    step_limit: int = Field(ge=1, le=10000, strict=True)
    trial_limit: int = Field(ge=2, le=12, strict=True)
    timeout_seconds: int = Field(ge=10, le=86400, strict=True)


class Options(SourceQuery):
    train_count: int = Field(gt=0, strict=True)
    dev_count: int = Field(gt=0, strict=True)
    test_count: int = Field(gt=0, strict=True)
    dev_groups: int = Field(gt=0, strict=True)
    evidence_kind: Literal["synthetic", "customer"]
    choices: list[Choice]


def options(drafts, query: SourceQuery, synthetic_only: bool) -> Options:
    spec = TrainingDraftSpec(
        name="preview",
        method=query.method,
        source=TrainingSource(id=query.source_id, kind=query.source_kind),
    )
    source = drafts._source(spec)
    if synthetic_only and source["evidence_kind"] != "synthetic":
        raise Conflict("This workspace only runs synthetic examples")
    counts = source["counts"]
    matching = defaultdict(list)
    for profile in profiles(drafts.settings.tenant):
        if (
            profile.method == spec.method
            and profile.project == source["policies"][0]["project"]
            and profile.source_id in (None, query.source_id)
        ):
            matching[profile.model_choice].append(profile)
    choices = []
    for name, candidates in sorted(matching.items()):
        # A draft that resolves to multiple profiles cannot be started.
        if len(candidates) != 1 or candidates[0].aws:
            continue
        profile = candidates[0]
        if (
            source["evidence_kind"] == "synthetic"
            and profile.feedback_origin == "human"
            or spec.method == "grpo_env"
            and profile.step_limit < 2
            or any(c.evidence_kind != source["evidence_kind"] for c in profile.required_cases or [])
        ):
            continue
        try:
            label.validate_python(name)
        except ValidationError:
            continue
        choices.append(
            Choice(
                model_choice=name,
                base_model_sha256=profile.base_model_sha256,
                profile_sha256=profile_digest(profile),
                step_limit=profile.step_limit,
                trial_limit=profile.trial_limit,
                timeout_seconds=profile.timeout_seconds,
            )
        )
    return Options(
        **query.model_dump(),
        evidence_kind=source["evidence_kind"],
        train_count=counts["train"],
        dev_count=counts["dev"],
        test_count=counts["test"],
        dev_groups=source["group_counts"]["dev"],
        choices=choices,
    )
