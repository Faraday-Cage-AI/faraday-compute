"""One current adapter and at most one reversible alternative per standalone dataset."""

from dataclasses import dataclass
from uuid import UUID, uuid4

from pydantic import Field, StrictBool

from ..learning_models import Contract, Digest
from ..source_data import encode
from ..store import Conflict
from .recipe import digest, metrics
from .reviewed import MAX_DEV, AddedRows, Plan, PreviousTrial, StoredNames


class Pair(Contract):
    # The most recent training run stays in the existing result slot. The earlier model
    # uses the run ID in history.previous, even after a switch or a failed training.
    order_balance: StrictBool = False
    names: StoredNames | None
    extra: AddedRows | None
    active_id: UUID
    revision: UUID = Field(default_factory=uuid4)
    latest_sha256: Digest
    earlier_sha256: Digest


class Review(Contract):
    active_id: UUID
    alternative_id: UUID | None
    sha256: Digest


class Select(Contract):
    review_sha256: Digest
    regressions: int = Field(strict=True, ge=0, le=MAX_DEV)
    approved: StrictBool


@dataclass
class Saved:
    identifier: UUID
    plan: Plan | None
    result: dict
    data: bytes

    def signature(self):
        # These are verified, unannotated results. Bind all development decisions
        # to the adapter, dataset, label vocabulary and exact training recipe.
        # Old signatures counted only "release" as a release. Preserve their
        # encoding for ship/hold adapters. Every individual decision stays bound.
        result = self.result
        if "ship" in result.get("labels", ()):
            result = {
                **result,
                **{key: metrics(result["rows"], key, legacy=True) for key in ("base", "tuned")},
            }
        return digest(encode([str(self.identifier), self.plan.recipe(), result]))

    def reference(self):
        return PreviousTrial.capture(self.identifier, self.plan, self.result)


@dataclass
class Models:
    latest: Saved
    earlier: Saved | None = None
    pair: Pair | None = None

    def __post_init__(self):
        if self.pair and (
            not self.earlier
            or self.earlier.identifier == self.latest.identifier
            or self.pair.active_id not in (self.latest.identifier, self.earlier.identifier)
            or self.pair.latest_sha256 != self.latest.signature()
            or self.pair.earlier_sha256 != self.earlier.signature()
        ):
            raise ValueError("Unverified model pair")

    @property
    def active(self):
        if self.pair and self.pair.active_id != self.latest.identifier:
            return self.earlier
        return self.latest

    @property
    def other(self):
        return self.earlier if self.active is self.latest else self.latest

    def find(self, identifier):
        for item in (self.latest, self.earlier):
            if item and item.identifier == identifier:
                return item
        return None

    def review(self):
        # Revision prevents reuse of an approval after switching there and back.
        if self.pair:
            # Preserve the review digest for pairs saved before either optional field.
            pin = self.pair.model_dump(mode="json")
            if not self.pair.order_balance:
                pin.pop("order_balance")
            if self.pair.extra and not self.pair.extra.extra_grade_keys:
                pin["extra"].pop("extra_grade_keys")
        else:
            pin = self.latest.signature()
        return Review(
            active_id=self.active.identifier,
            alternative_id=self.other.identifier if self.other else None,
            sha256=digest(encode(pin)),
        )

    def check_start(self, compare_to, replace_id):
        if self.other is None and compare_to is None and replace_id is None:
            # Single-export clients predate compare_to. Once a second adapter
            # exists no legacy start may silently evict either one.
            return
        review = self.review()
        if compare_to != review.sha256 or replace_id != review.alternative_id:
            raise Conflict("Models changed. Review the current model and the one to replace.")

    def keep(self, candidate):
        return Pair(
            order_balance=bool(self.active.plan.batch.order_balance),
            names=self.active.plan.stored_names,
            extra=self.active.plan.replay,
            active_id=self.active.identifier,
            latest_sha256=candidate.signature(),
            earlier_sha256=self.active.signature(),
        )

    def select(self, identifier, request):
        if (
            not self.other
            or identifier != self.other.identifier
            or (not request.approved or request.review_sha256 != self.review().sha256)
        ):
            raise Conflict("Refresh the comparison and approve the model you want to use.")
        regressions = sum(
            before["tuned"] == before["expected"] and after["tuned"] != before["expected"]
            for before, after in zip(
                self.active.result["rows"], self.other.result["rows"], strict=True
            )
        )
        if request.regressions != regressions:
            raise Conflict("Check how many development cases would regress before switching.")
        self.pair.active_id = identifier
        self.pair.revision = uuid4()
