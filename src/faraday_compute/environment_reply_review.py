"""Blind human evaluation of two retained answers to the same development trial."""

import math
import secrets
from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from .environment_regrade import verified_development_replies
from .environment_runtime import canonical
from .evaluator import score_answer
from .learning_models import Contract, Digest, Name
from .reviewed_uploads import CONTACT, CONTROL, same_answer
from .source_data import encode, sha
from .store import Conflict, now
from .trace_redaction import MARKER, redact
from .workflow_comparisons import trial_charges


def _private(text):
    return bool(CONTROL.search(text) or CONTACT.search(text) or MARKER in text or redact(text)[1])


Choice = Literal["a", "b", "tie", "neither"]
Criterion = Literal["grounding", "relevance", "next_step", "instructions", "tone"]


class ReplyDecision(Contract):
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    choice: Choice
    criteria: dict[Criterion, Choice] = Field(default_factory=dict)
    revision: str | None = Field(default=None, min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_revision(self):
        text = self.revision
        if text and (self.choice != "neither" or _private(text)):
            raise ValueError("Only suggest a revision for neither. Remove sensitive text.")
        return self


class ReplyMiss(Contract):
    review_digest: Digest
    model: Name
    criterion: Criterion | None = None
    index: int = Field(default=0, ge=0, strict=True)


class ReplyReview(Contract):
    models: tuple[Name, Name]
    vote: ReplyDecision | None = None
    inspect_miss: ReplyMiss | None = None

    @model_validator(mode="after")
    def read_or_vote(self):
        if self.vote and self.inspect_miss:
            raise ValueError("Save the decision before inspecting results.")
        if self.inspect_miss and self.inspect_miss.model not in self.models:
            raise ValueError("Choose a model in this comparison.")
        return self


@dataclass(frozen=True)
class Reply:
    case: dict
    trace: str
    digest: str
    answer: str


@dataclass(frozen=True)
class Pair:
    task: dict
    replies: tuple[Reply, Reply]
    observations: list[dict[str, str]]


def _observations(task):
    # A graded final follows the entire recorded path. Reproduce just the tool
    # results shown to both models. Withhold the whole pair if any are unsafe.
    observations = []
    for call in task["calls"]:
        text = canonical(call["result"])
        if redact(call["result"])[1] or _private(text) or _private(call["name"]):
            return None
        observations.append({"tool": call["name"], "result": text})
    return observations


def _pairs(report, models, verified):
    """Join by both task and repetition. Selection order must never choose A or B."""
    plan = report["plan"]
    if len(set(models)) != 2 or not set(models) <= set(plan["spec"]["models"]):
        raise Conflict("Choose two different models from this report.")
    trials, tasks = defaultdict(dict), {}
    for task, case, entry, answer, digest in verified:
        name = case["model"]
        if name not in models:
            continue
        tasks[task["id"]] = task
        group = trials[task["id"], case["repetition"]]
        if name in group:
            raise Conflict("Duplicate task and trial for this model.")
        group[name] = Reply(case, entry["captured_trace"]["id"], digest, answer)

    pairs = {}
    for (task_id, repeat), group in sorted(trials.items()):
        if len(group) != 2:
            continue
        first, second = (group[name] for name in models)
        task = tasks[task_id]
        if any(_private(text) for text in (task["input"], first.answer, second.answer)):
            continue
        observations = _observations(task)
        if observations is None:
            continue
        key = sha(
            encode(
                [
                    plan["approval_digest"],
                    task_id,
                    repeat,
                    models,
                    first.trace,
                    first.digest,
                    second.trace,
                    second.digest,
                ]
            )
        )
        pairs[key] = Pair(task, (first, second), observations)
    return pairs


def _decision(choice, swapped, replies):
    if choice in ("tie", "neither"):
        return choice
    if replies[0].answer == replies[1].answer:
        raise Conflict("Identical replies must be marked both or neither.")
    return "first" if (choice == "a") != swapped else "second"


def _record(db, table, mine, pairs, vote):
    key = next((k for k, row in mine.items() if row["id"] == vote.id), None)
    if key is None:
        raise Conflict("This pair is no longer available. Reopen the review.")
    review = mine[key]
    replies = pairs[key].replies
    if vote.revision and any(same_answer(vote.revision, r.answer) for r in replies):
        raise ValueError("Choose the matching reply or suggest a different answer.")
    decision = _decision(vote.choice, review["swapped"], replies)
    # A and B are random per pair and reviewer. Store only model-relative choices.
    criteria = {
        name: _decision(choice, review["swapped"], replies)
        for name, choice in vote.criteria.items()
    } or None
    saved = {"decision": decision, "revision": vote.revision, "criteria": criteria}
    if review["decision"]:
        if any(review[field] != value for field, value in saved.items()):
            raise Conflict("This decision is already saved. Reopen the review.")
        return
    db.execute(
        f"UPDATE {table} SET decision=?,revision=?,criteria=?::jsonb,reviewed_at=? "
        "WHERE id=? AND decision IS NULL",
        (decision, vote.revision, encode(criteria).decode() if criteria else None, now(), vote.id),
    )
    mine[key] = {**review, **saved}


def _next(db, table, run_id, reviewer, key, pair, review):
    a, b = pair.replies
    if not review:
        review = {"id": uuid4().hex, "swapped": bool(secrets.randbelow(2))}
        db.execute(
            f"INSERT INTO {table} "
            "(id,run_id,pair_digest,reviewer,first_trace,second_trace,swapped) "
            "VALUES (?,?,?,?,?,?,?)",
            (review["id"], run_id, key, reviewer, a.trace, b.trace, review["swapped"]),
        )
    if review["swapped"]:
        a, b = b, a
    return {
        "id": review["id"],
        "prompt": pair.task["input"],
        **({"observations": pair.observations} if pair.observations else {}),
        "a": a.answer,
        "b": b.answer,
    }


def _model_result(model, index, pairs, counts, charges, criteria):
    side = "second" if index else "first"
    wins = counts[side]
    accepted = wins + counts["tie"]
    costs, times = [], []
    for pair in pairs.values():
        case = pair.replies[index].case
        cost = charges.get((model, case["batch_id"], case["task_id"]))
        if cost is not None:
            costs.append(cost)
        elapsed = case.get("elapsed_ms")
        if type(elapsed) in {int, float} and math.isfinite(elapsed) and elapsed >= 0:
            times.append(elapsed)
    total = math.fsum(costs) if len(costs) == len(pairs) else None
    times.sort()

    def percentile(fraction):
        if len(times) == len(pairs):
            return times[math.ceil(len(times) * fraction) - 1]
        return None

    result = {
        "model": model,
        "wins": wins,
        "accepted": accepted,
        "recorded_usd": total,
        "usd_per_accepted": total / accepted if accepted and total is not None else None,
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95),
    }
    if criteria:
        result["criteria"] = {
            name: {"met": tally[side] + tally["tie"], "rated": tally.total()}
            for name, tally in criteria.items()
        }
    return result


def model_results(charges, models, pairs, mine):
    counts = Counter(r["decision"] for r in mine.values())
    criteria = defaultdict(Counter)
    for row in mine.values():
        for name, decision in (row["criteria"] or {}).items():
            criteria[name][decision] += 1
    return [
        _model_result(name, index, pairs, counts, charges, criteria)
        for index, name in enumerate(models)
    ]


def _summary(charges, models, pairs, mine, others):
    counts = Counter(r["decision"] for r in mine.values())
    return {
        "models": model_results(charges, models, pairs, mine),
        "ties": counts["tie"],
        # Compare the two accepted texts to each other. Never open the test key.
        "exact_match_conflicts": sum(
            not score_answer(pair.replies[0].answer, pair.replies[1].answer, "exact_match")
            for key, pair in pairs.items()
            if mine[key]["decision"] == "tie"
        ),
        "neither": counts["neither"],
        "agreement": {
            "matches": sum(mine[k]["decision"] == decision for k, decision in others),
            "comparisons": len(others),
        },
        "revisions": [
            {
                "task_id": pairs[k].task["id"],
                "request": pairs[k].task["input"][:240],
                "repetition": pairs[k].replies[0].case["repetition"],
                "revision": row["revision"],
            }
            for k, row in mine.items()
            if row["revision"]
        ],
    }


def _inspect_miss(query, models, pairs, mine):
    """Resolve one eligible miss from this reviewer's final decisions, in pair order."""
    position = models.index(query.model)
    side = "second" if position else "first"

    def missed(row):
        if query.criterion is None:
            return row["decision"] not in (side, "tie")
        decision = (row["criteria"] or {}).get(query.criterion)
        return decision is not None and decision not in (side, "tie")

    keys = [key for key in pairs if missed(mine[key])]
    if query.index >= len(keys):
        raise Conflict("That reply is unavailable. Refresh your results.")
    key = keys[query.index]
    pair, row = pairs[key], mine[key]
    reply = pair.replies[position]
    return {
        "model": query.model,
        "criterion": query.criterion,
        "index": query.index,
        "total": len(keys),
        "task_id": pair.task["id"],
        "repetition": reply.case["repetition"],
        "prompt": pair.task["input"],
        "observations": pair.observations,
        "reply": reply.answer,
        "accepted": row["decision"] in (side, "tie"),
        "criteria": {
            name: decision in (side, "tie") for name, decision in (row["criteria"] or {}).items()
        },
        "revision": row["revision"],
    }


def review_replies(service, run_id, actor, body):
    # A shared operator token represents one reviewer, even across browsers.
    reviewer = sha(encode([service.tenant, run_id, actor]))
    models = sorted(body.models)
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        report, _, verified, _, _ = verified_development_replies(service, db, run_id)
        pairs = _pairs(report, models, verified)
        return review_pairs(
            db,
            run_id,
            reviewer,
            models,
            pairs,
            body,
            expected=report["plan"]["measured_cases_per_model"],
            charges=trial_charges(report),
        )


def review_pairs(db, run_id, reviewer, models, pairs, body, *, expected, charges, prompts=False):
    """Share blind assignment and decisions across both kinds of evaluation."""
    table = "prompt_reply_reviews" if prompts else "environment_reply_reviews"
    mine, others = {}, []
    for row in db.execute(
        "SELECT id,pair_digest,reviewer,swapped,decision, "
        "CASE WHEN reviewer=? THEN revision END AS revision, "
        "CASE WHEN reviewer=? THEN criteria END AS criteria "
        f"FROM {table} WHERE run_id=? ORDER BY rowid",
        (reviewer, reviewer, run_id),
    ):
        key = row["pair_digest"]
        if key in pairs:
            if row["reviewer"] == reviewer:
                mine[key] = dict(row)
            elif row["decision"]:
                others.append((key, row["decision"]))
    if body.vote:
        _record(db, table, mine, pairs, body.vote)

    pending = [key for key in pairs if key not in mine or not mine[key]["decision"]]
    result = {
        "run_id": run_id,
        "total": len(pairs),
        "excluded": expected - len(pairs),
        "reviewed": len(pairs) - len(pending),
        "model_requests_made": 0,
    }
    # Bind navigation to the precise ordered set of eligible, finalized votes.
    # Never assign a new pair on a stale detail request, even if the count is unchanged.
    if pairs and not pending:
        result["review_digest"] = sha(
            encode([run_id, reviewer, models, [(k, mine[k]["id"]) for k in pairs]])
        )
    if body.inspect_miss:
        if body.inspect_miss.review_digest != result.get("review_digest"):
            raise Conflict("The review changed. Refresh your results.")
        result["miss"] = _inspect_miss(body.inspect_miss, models, pairs, mine)
    if pending:
        key = pending[0]
        result["pair"] = _next(db, table, run_id, reviewer, key, pairs[key], mine.get(key))
    elif pairs:
        result["summary"] = _summary(charges, models, pairs, mine, others)
    return result
