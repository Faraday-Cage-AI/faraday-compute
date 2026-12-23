"""Create unanswered follow-ups on a reviewed training split. No model or network calls."""

from typing import Literal

from pydantic import Field, StrictBool, field_validator, model_validator

from .learning_models import Actor, Contract, Digest
from .reply_drafts import checked
from .reviewed_uploads import same_answer, structured
from .source_data import encode, normalize, sha
from .store import Conflict
from .trace_redaction import redact
from .training_variants import _input_key, _rows, save_augmented, training_partition

RECIPE = "follow-up-v1"
CHANGES = {
    "deadline": "I need to decide today. What can you confirm now, and what is still uncertain?",
    "no-phone": "I cannot take a phone call. How can we handle this in writing?",
    "missing-id": "I cannot find my reference number. Is there another way to look this up?",
    "delegate": "Can someone else handle this for me? What permission would they need?",
    "retry": "I already tried the usual steps and the issue is still open. What should I try next?",
}


class FollowUpRequest(Contract):
    evidence_kind: Literal["customer", "synthetic"]
    situation: Literal["mixed", "deadline", "no-phone", "missing-id", "delegate", "retry", "custom"]
    change: str | None = Field(default=None, min_length=1, max_length=320)
    limit: int = Field(default=10, strict=True, ge=1, le=20)

    @model_validator(mode="after")
    def validate_change(self):
        if (self.situation == "custom") != bool(self.change):
            raise ValueError("Supply one follow-up for a custom situation only")
        if self.change:
            checked(self.change)
        return self

    def message(self, index: int) -> str:
        if self.change is not None:
            return self.change
        if self.situation == "mixed":
            return tuple(CHANGES.values())[index % len(CHANGES)]
        return CHANGES[self.situation]

    def digest(self, preview) -> str:
        return sha(encode([RECIPE, self.situation, self.limit, self.change, preview]))


class ReviewedReply(Contract):
    id: Digest
    answer: str = Field(min_length=1, max_length=1000)
    model_assisted: StrictBool = False

    @field_validator("answer")
    @classmethod
    def safe_answer(cls, value):
        return checked(value)


class FollowUpApproval(FollowUpRequest):
    preview_digest: Digest
    approved_by: Actor
    approved_for_training: StrictBool = Field(json_schema_extra={"const": True})
    replies: list[ReviewedReply] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def reviewed(self):
        if not self.approved_for_training or redact(self.approved_by)[1]:
            raise ValueError("Confirm permission to save the reviewed replies")
        if len({r.id for r in self.replies}) != len(self.replies):
            raise ValueError("Use each follow-up at most once")
        return self


def reply_targets(train):
    # Exact match also covers class names, short IDs, numbers and JSON. Be conservative
    # without looking at held-out answers or guessing the meaning of a request.
    replies = {normalize(r["completion"]) for r in train}
    return len(replies) * 2 > len(train) and all(
        not structured(r["completion"])
        and len(r["completion"].split()) >= 3
        and any(c.isalpha() for c in r["completion"])
        for r in train
    )


def follow_up_options(store, manifest):
    """Advertise this action on upload and reopen without changing saved dataset IDs."""
    if (
        not manifest.get("reviewed_upload")
        or manifest.get("spec", {}).get("metric") != "exact_match"
        or "train.dpo.jsonl" in manifest["files"]
        or sum(manifest["counts"].values()) >= 1000
    ):
        return {}
    name = "train.sft.jsonl"
    folder = store._folder("datasets", manifest["id"])
    content = (folder / name).read_bytes()
    if sha(content) != manifest["files"][name]:
        raise Conflict("Check the training file before reviewing replies")
    return {"follow_ups_available": True} if reply_targets(_rows(content)) else {}


def follow_ups(store, identifier, settings, profile, request: FollowUpRequest, *, synthetic_only):
    # Check the source policy again on save. Never accept a prompt, group or split from a client.
    parent, files, groups, train, seen = training_partition(
        store, identifier, settings, profile, synthetic_only
    )
    if parent["evidence_kind"] != request.evidence_kind:
        raise Conflict("Confirm whether the source contains company data or synthetic examples")
    if parent["spec"]["metric"] != "exact_match" or not reply_targets(train):
        raise Conflict("Use a reviewed dataset with varied free-text replies")
    capacity = 1000 - len(seen)
    if capacity < 1:
        raise Conflict("This dataset is at the 1,000-example limit")
    candidates = {}
    for seed, source in zip(train, groups["train"], strict=True):
        original = seed["prompt"]
        change = request.message(len(candidates))
        prompt = f"{original}\n\nFollow-up\n{change}"
        if (
            len(prompt) > 4000
            or _input_key(prompt) in seen
            or same_answer(original, change)
            or same_answer(seed["completion"], change)
        ):
            continue
        try:
            checked(prompt)
        except ValueError:
            continue
        seen.add(_input_key(prompt))
        key = sha(encode([identifier, RECIPE, source["id"], prompt]))
        candidates[key] = (
            {
                "id": key,
                "source_row": int(source["external_id"].removeprefix("row-")),
                "original": original,
                "change": change,
                "prompt": prompt,
            },
            source,
        )
        if len(candidates) == min(capacity, request.limit):
            break

    preview = {
        "dataset": identifier,
        "evidence_kind": request.evidence_kind,
        "training_rows": len(train),
        "max_additions": capacity,
        "holdout_sha256": {key: parent["files"][key + ".eval.jsonl"] for key in ("dev", "test")},
        "cases": [item for item, _ in candidates.values()],
        "model_requests": 0,
    }
    digest = request.digest(preview)
    if not isinstance(request, FollowUpApproval):
        return {**preview, "preview_digest": digest}
    replies = {r.id: r for r in request.replies}
    if request.preview_digest != digest or not replies.keys() <= candidates.keys():
        raise Conflict("These follow-ups changed. Preview the requests again.")
    additions = []
    for key, (item, source) in candidates.items():
        if key not in replies:
            continue
        reply = replies[key]
        # A changed question has no implicit label. Record the reviewer’s answer
        # and the source separately so metadata never becomes model input.
        train.append({"prompt": item["prompt"], "completion": reply.answer})
        additions.append(
            {
                **source,
                "parent_id": source["id"],
                "id": "case-" + sha(encode([key, reply.answer]))[:40],
                "synthetic": True,
                "recipe": RECIPE,
                "model_assisted": reply.model_assisted,
            }
        )
    return save_augmented(
        store,
        parent,
        files,
        groups,
        train,
        additions,
        RECIPE,
        request.approved_by,
        preview_digest=digest,
        situation=request.situation,
    )
