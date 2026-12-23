"""Read saved, reference-free comparisons. Keep the review content inside Studio."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, Field, TypeAdapter

from ..environment_reply_review import Criterion
from ..learning_models import Digest, Name
from ..prompt_comparisons import MAX_PROMPTS, SavedReviews
from .operator import Problem

TOOLS = frozenset({"list_prompt_reviews", "compare_saved_reviews"})
ROUTE = "data/prompt-comparisons"
Count = Annotated[int, Field(strict=True, ge=0, le=MAX_PROMPTS)]
Amount = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


# Project even nested fields. Never forward new operator fields by default.
class HistoryItem(BaseModel):
    id: UUID
    created_at: AwareDatetime
    comparison_key: Digest
    models: tuple[Name, Name]
    evidence_kind: Literal["synthetic", "customer"]
    prompt_count: Count = Field(alias="prompts", ge=1)
    completed: int = Field(strict=True, ge=0, le=2 * MAX_PROMPTS)


class Rating(BaseModel):
    met: Count
    rated: Count


class Score(BaseModel):
    model: Name
    endpoint_digest: Digest
    wins: Count
    accepted: Count
    recorded_usd: Amount | None
    usd_per_accepted: Amount | None
    p50_ms: Amount | None
    p95_ms: Amount | None
    criteria: dict[Criterion, Rating] | None = None

    def check_metrics(self):
        expected = (
            self.recorded_usd / self.accepted
            if self.accepted and self.recorded_usd is not None
            else None
        )
        if self.usd_per_accepted != expected:
            raise Problem(
                "Inconsistent cost per accepted reply. Check the saved reviews in Studio."
            )
        if (self.p50_ms is None) != (self.p95_ms is None) or (
            self.p50_ms is not None and self.p95_ms is not None and self.p50_ms > self.p95_ms
        ):
            raise Problem("Inconsistent latency. Check the saved reviews in Studio.")


class Review(BaseModel):
    id: UUID
    created_at: AwareDatetime
    status: Literal["ready", "incomplete", "needs_review", "unavailable"]
    models: tuple[Score, Score] | None = None


class Snapshot(BaseModel):
    prompt_count: Count = Field(alias="prompts", ge=1)
    evidence_kind: Literal["synthetic", "customer"]
    max_tokens: int = Field(strict=True, ge=1, le=768)
    items: list[Review] = Field(min_length=2, max_length=5)
    model_requests_made: Literal[0]


def context(op):
    return {
        "studio_path": op.studio_path("reviews"),
        "reviewer": "company_sign_in" if getattr(op, "email", None) else "shared_operator",
    }


async def history(op, args):
    """List recent blind comparisons. Choose finished runs with the same comparison_key.
    Completed counts model replies, two per prompt. Finish voting in Studio.
    No prompt text, reviewer names, assignments or new model calls.
    """
    rows = (await op.request(ROUTE))["items"]
    page = args.select(rows)
    items = TypeAdapter(list[HistoryItem]).validate_python(page["items"])
    if any(i.completed > i.prompt_count * 2 or i.models[0] == i.models[1] for i in items):
        raise Problem("Inconsistent comparison history. Check the saved reviews in Studio.")
    return {
        **context(op),
        **page,
        "items": [item.model_dump(mode="json") for item in items],
        "operator_limit": 100,
    }


async def compare(op, args: SavedReviews):
    """Compare two to five run_ids from list_prompt_reviews on identical requests.
    Reads the current identity's votes. Accepted includes ties. Keep runs separate.
    No text, new model calls or votes. Null cost means unknown or no accepted reply.
    """
    result = Snapshot.model_validate(
        await op.request(ROUTE + "/results", args.model_dump(mode="json"))
    )
    if [row.id for row in result.items] != args.run_ids:
        raise Problem("The returned runs changed. Check their IDs in Studio.")
    for row in result.items:
        if row.status != "ready" and row.models is None:
            continue
        if row.status != "ready" or not row.models or row.models[0].model == row.models[1].model:
            raise Problem("Incomplete comparison. Check the saved reviews in Studio.")
        for score in row.models:
            score.check_metrics()
            if not score.wins <= score.accepted <= result.prompt_count or any(
                not rating.met <= rating.rated <= result.prompt_count
                for rating in (score.criteria or {}).values()
            ):
                raise Problem("Inconsistent vote counts. Check the saved reviews in Studio.")
        a, b = row.models
        if a.accepted - a.wins != b.accepted - b.wins or a.accepted + b.wins > result.prompt_count:
            raise Problem("Inconsistent paired votes. Check the saved reviews in Studio.")
    return {**context(op), **result.model_dump(mode="json")}
