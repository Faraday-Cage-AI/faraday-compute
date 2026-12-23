"""Matched, evaluation-only prompts. Keep all user text in consented inference traces."""

import json
from collections import Counter
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, StrictBool, field_validator, model_validator

from . import comparison_traces, workspace_budget
from .environment_reply_review import Pair, Reply, ReplyReview, model_results, review_pairs
from .inference_budget import dollars, micro
from .inference_models import ChatRequest
from .learning_models import Contract, Digest, Name
from .portable_runtime import content_digest
from .reply_drafts import checked
from .store import Conflict, now
from .traces import TraceService

MAX_PROMPTS = 25
Prompt = Annotated[str, Field(min_length=1, max_length=4000)]


class PromptSet(Contract):
    run_id: UUID
    models: tuple[Name, Name]
    prompts: list[Prompt] = Field(min_length=1, max_length=MAX_PROMPTS)
    evidence_kind: Literal["customer", "synthetic"]

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.models)) != 2:
            raise ValueError("Choose two endpoints")
        seen = set()
        for text in self.prompts:
            key = " ".join(checked(text).casefold().split())
            if key in seen:
                raise ValueError("Remove duplicate prompts")
            seen.add(key)
        return self


class SavedReviews(Contract):
    run_ids: list[UUID] = Field(min_length=2, max_length=5)

    @field_validator("run_ids")
    @classmethod
    def distinct(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Choose different runs")
        return values


class StartComparison(PromptSet):
    approval_digest: Digest
    approve_evaluation_capture: StrictBool = Field(json_schema_extra={"const": True})


class SendPrompt(Contract):
    prompt: Prompt
    position: int = Field(ge=0, lt=2 * MAX_PROMPTS, strict=True)
    approval_digest: Digest
    approve_one_request: StrictBool = Field(json_schema_extra={"const": True})

    @field_validator("prompt")
    @classmethod
    def private_fields(cls, text):
        return checked(text)


def _available(inference, name, kind, *, needs_funds=True):
    profile = inference.endpoint(name)
    config = profile["config"]
    trace = config.get("trace") or {}
    consent = trace.get("consent") or {}
    if (
        trace.get("evidence_kind") != kind
        or not {"input", "output"} <= set(consent.get("fields", []))
        or "evaluation" not in consent["policy"]["allowed_uses"]
    ):
        raise Conflict("Select endpoints with approved prompt and reply capture for evaluation.")
    budget = profile.get("budget")
    if (
        not profile["enabled"]
        or not budget
        or (needs_funds and not budget["can_dispatch"])
        or profile.get("credential_configured") is False
        or profile.get("funding_limit") == "unavailable"
    ):
        raise Conflict("Check access and funding for both endpoints.")
    return profile


def _contract(profile):
    config = profile["config"]
    budget = profile["budget"]
    trace = config["trace"]
    return {
        "name": config["name"],
        "model": config["model"],
        "revision": config["model_revision"],
        "destination": config["base_url"],
        "data_policy": config["data_policy_ref"],
        "digest": profile["digest"],
        "budget": budget["config"]["name"],
        "budget_digest": budget["digest"],
        "hold_usd": budget["config"]["reserve_per_request_usd"],
        "retention_days": trace["consent"]["retention_days"],
        "project": trace["project"],
        "workflow": trace["workflow"],
        "policy_digest": content_digest(trace["consent"]["policy"]),
    }


def prompt_request(model, prompt, tokens):
    return ChatRequest.model_validate(
        {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": tokens,
        }
    )


def _pending(prompts, completed, side):
    # Requests alternate A, B. A pause between them leaves one fewer call to A.
    return prompts[(completed + 1 - side) // 2 :]


def check_funds(service, prompts, profiles, contracts, tokens, completed=0):
    holds, required = Counter(), Counter()
    for side, (profile, contract) in enumerate(zip(profiles, contracts, strict=True)):
        pending = _pending(prompts, completed, side)
        count = len(pending)
        if not count:
            continue
        budget = profile["budget"]
        amount = count * micro(Decimal(contract["hold_usd"]))
        holds[contract["budget"]] += amount
        required[budget["config"]["project"]] += amount
        if count > profile["funded_requests"] or holds[contract["budget"]] > micro(
            Decimal(budget["available_usd"])
        ):
            raise Conflict("The shared request budget cannot cover all remaining requests.")
        # Check the longest remaining input before approval. There's no model call.
        longest = max(pending, key=len)
        service.inference.preview(prompt_request(contract["name"], longest, tokens), usage=False)
    with service.store.connection() as db:
        db.execute("BEGIN")
        workspace_budget.require_funds(db, required)
    return dollars(sum(holds.values()))


def preview(service, spec: PromptSet, pin):
    profiles = [_available(service.inference, model, spec.evidence_kind) for model in spec.models]
    contracts = [_contract(p) for p in profiles]
    if contracts[0]["policy_digest"] != contracts[1]["policy_digest"]:
        raise Conflict("Use two endpoints with the same data permissions for evaluation.")
    tokens = min(768, *(p["config"]["limits"]["max_output_tokens"] for p in profiles))
    plan = {
        "id": str(spec.run_id),
        "workspace": service.tenant,
        "profile": pin,
        "evidence_kind": spec.evidence_kind,
        "endpoints": contracts,
        "prompts": [content_digest(text) for text in spec.prompts],
        "max_tokens": tokens,
        "hold_usd": check_funds(service, spec.prompts, profiles, contracts, tokens),
    }
    return {**plan, "approval_digest": content_digest(plan)}


def _actor(service, identifier, actor):
    return content_digest([service.tenant, identifier, actor])


def _valid_requests(data, claimed):
    ids = data.get("requests")
    return (
        isinstance(ids, list)
        and claimed <= len(ids) <= 2 * MAX_PROMPTS
        and len(ids) == 2 * len(data["plan"]["prompts"])
        and all(isinstance(key, str) for key in ids)
        and len(set(ids)) == len(ids)
    )


def _comparison_key(plan):
    # Prompts include any appended record context. Bind the exact order, environment,
    # evidence type, permission policy and response limit, independently of the models.
    return content_digest(
        [
            plan["workspace"],
            plan["profile"],
            plan["evidence_kind"],
            plan["prompts"],
            plan["max_tokens"],
            [item["policy_digest"] for item in plan["endpoints"]],
        ]
    )


def _describe(service, db, record, actor):
    data = json.loads(record["body"])
    plan = data["plan"]
    paused = _valid_requests(data, record["claimed"]) and record["claimed"] == record[
        "completed"
    ] < len(data["requests"])
    blocked = None
    if paused:
        if data["operator"] != _actor(service, record["id"], actor):
            blocked = "operator"
        elif record["completed"] % 2:
            # Only an unfinished pair needs a retained first reply. Don't
            # send a reviewer back to the file picker for an unusable run.
            try:
                _check_first_reply(db, data, record["completed"])
            except (KeyError, Conflict):
                blocked = "missing_reply"
    return {
        "id": record["id"],
        "created_at": record["created_at"],
        "models": [p["name"] for p in plan["endpoints"]],
        "evidence_kind": plan["evidence_kind"],
        "prompt_set": content_digest(plan["prompts"]),
        "comparison_key": _comparison_key(plan),
        "prompts": len(plan["prompts"]),
        "can_resume": paused and blocked is None,
        "resume_blocked": blocked,
        "claimed": record["claimed"],
        "completed": record["completed"],
    }


def history(service, actor):
    with service.store.connection() as db:
        return {
            "items": [
                _describe(service, db, r, actor)
                for r in db.execute(
                    "SELECT * FROM prompt_comparisons ORDER BY rowid DESC LIMIT 100"
                )
            ]
        }


def start(service, spec: StartComparison, actor, pin):
    if not spec.approve_evaluation_capture:
        raise Conflict("Approve capture for both models.")
    plan = preview(service, spec, pin)
    if plan["approval_digest"] != spec.approval_digest:
        raise Conflict("Compare the current endpoints and budget again.")
    identifier = plan["id"]
    ids = [str(uuid4()) for _ in range(2 * len(plan["prompts"]))]
    content = {
        "plan": plan,
        "requests": ids,
        "operator": _actor(service, identifier, actor),
    }
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT 1 FROM prompt_comparisons WHERE id=?", (identifier,)).fetchone():
            raise Conflict("This comparison already exists. Open the saved review.")
        db.execute(
            "INSERT INTO prompt_comparisons(id,body,created_at) VALUES (?,?,?)",
            (identifier, json.dumps(content), now()),
        )
        source = comparison_traces.PromptSource(
            run_id=spec.run_id, prompt_set=content_digest(plan["prompts"])
        )
        comparison_traces.register_requests(db, source.model_dump(mode="json"), ids)
    return {"id": identifier, "model_requests_made": 0, "approved_requests": len(ids)}


def _load(db, identifier):
    row = db.execute("SELECT * FROM prompt_comparisons WHERE id=?", (identifier,)).fetchone()
    if not row:
        raise KeyError(identifier)
    data = json.loads(row["body"])
    plan = data["plan"]
    if (
        plan["id"] != identifier
        or not _valid_requests(data, row["claimed"])
        or content_digest({k: v for k, v in plan.items() if k != "approval_digest"})
        != plan["approval_digest"]
    ):
        raise Conflict("The comparison record is inconsistent.")
    return row, data, plan


def _check_first_reply(db, data, position):
    if position % 2 and not _retained(db, data, [position - 1]):
        raise Conflict("The first reply is no longer available for review.")


def resume_preview(service, spec: PromptSet, actor, pin):
    """Check the original approval and quote only unclaimed calls. Never reset a claim."""
    identifier = str(spec.run_id)
    total = 2 * len(spec.prompts)
    with service.store.connection() as db:
        db.execute("BEGIN")
        row, data, plan = _load(db, identifier)
        completed = row["completed"]
        if (
            data["operator"] != _actor(service, identifier, actor)
            or plan["workspace"] != service.tenant
            or plan["profile"] != pin
            or row["claimed"] != completed
            or not 0 <= completed < len(data["requests"])
        ):
            raise Conflict("Cannot resume this comparison. Refresh the run and check usage.")
        if (
            spec.evidence_kind != plan["evidence_kind"]
            or list(spec.models) != [endpoint["name"] for endpoint in plan["endpoints"]]
            or [content_digest(text) for text in spec.prompts] != plan["prompts"]
            or total != len(data["requests"])
        ):
            raise Conflict("Use the original prompts, order, context and reply instructions.")
        _check_first_reply(db, data, completed)

    profiles = [
        _available(
            service.inference,
            name,
            spec.evidence_kind,
            needs_funds=bool(_pending(spec.prompts, completed, side)),
        )
        for side, name in enumerate(spec.models)
    ]
    if [_contract(profile) for profile in profiles] != plan["endpoints"]:
        raise Conflict("A model, permission or budget changed. Start a new comparison.")
    return {
        **plan,
        "completed": completed,
        "remaining_requests": total - completed,
        "remaining_hold_usd": check_funds(
            service, spec.prompts, profiles, plan["endpoints"], plan["max_tokens"], completed
        ),
    }


def send(service, identifier, body: SendPrompt, actor, pin):
    # Commit the claim before inference. A timeout, crash or repeated POST can
    # never spend the same approval twice. Earlier complete pairs remain usable.
    position = body.position
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row, data, plan = _load(db, identifier)
        if (
            not body.approve_one_request
            or data["operator"] != _actor(service, identifier, actor)
            or plan["profile"] != pin
            or plan["approval_digest"] != body.approval_digest
            or row["claimed"] != position
            or row["completed"] != position
            or position >= len(data["requests"])
            or content_digest(body.prompt) != plan["prompts"][position // 2]
        ):
            raise Conflict("This request is no longer available. Check the comparison.")
        _check_first_reply(db, data, position)
        db.execute("UPDATE prompt_comparisons SET claimed=claimed+1 WHERE id=?", (identifier,))
    target = plan["endpoints"][position % 2]
    endpoint = _available(service.inference, target["name"], plan["evidence_kind"])
    if _contract(endpoint) != target:
        raise Conflict("The model or budget changed. Check the comparison.")
    request_id = data["requests"][position]
    service.inference.complete(
        prompt_request(target["name"], body.prompt, plan["max_tokens"]), request_id
    )
    service.inference.traces.client.flush(5)
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        if not _retained(db, data, [position]):
            raise Conflict("No reviewable reply was captured. Check usage before trying again.")
        db.execute("UPDATE prompt_comparisons SET completed=completed+1 WHERE id=?", (identifier,))
    return {"id": identifier, "completed": position + 1, "model_requests_made": 1}


def _retained(db, data, positions):
    """Resolve up to 50 recorded answers from one snapshot inside the caller's transaction."""
    plan = data["plan"]
    slots = {data["requests"][pos]: pos for pos in positions}
    if not slots:
        return {}
    # Count every host capture before applying eligibility. A second, withdrawn
    # capture still makes the request ambiguous. Producer events never count.
    rows = db.execute(
        """
        WITH captures AS (
            SELECT t.trace_id, min(t.id) AS id
            FROM traces t JOIN trace_events e ON e.trace_id=t.id
            WHERE t.trace_id=ANY(?::text[]) AND e.action='captured' AND e.actor='host-inference'
            GROUP BY t.trace_id HAVING count(*)=1
        )
        SELECT t.id, t.trace_id, t.status, t.digest, t.body, t.review,
               s.body AS source_body, s.digest AS source_digest, r.body AS request_body,
               b.charge_micro, b.held_micro
        FROM captures c JOIN traces t ON t.id=c.id
        JOIN comparison_trace_sources s ON s.request_id=c.trace_id
        JOIN inference_requests r ON r.id=c.trace_id
        LEFT JOIN inference_budget_reservations b ON b.request_id=c.trace_id
        WHERE t.status='pending' AND t.expires_at>? AND t.redactions=0
          AND r.status='completed'
        """,
        (list(slots), now()),
    )
    prompt_set = content_digest(plan["prompts"])
    results = {}
    for row in rows:
        position = slots[row["trace_id"]]
        reply = _reply(row, plan, position, prompt_set)
        if reply is not None:
            results[position] = reply
    return results


def _reply(row, plan, position, prompt_set):
    request_id = row["trace_id"]
    target = plan["endpoints"][position % 2]
    trace = TraceService._verified_record(row)["body"]
    # A prompt comparison always has an indexed source. Only the grade-free
    # prompt journal is eligible. Never infer its origin from trace content.
    try:
        origin = comparison_traces.verified_source(
            request_id, row["source_body"], row["source_digest"]
        )
        request = json.loads(row["request_body"])
    except (ValueError, RecursionError):
        return None
    consent = trace.get("consent") or {}
    content = trace.get("content") or {}
    prompt, answer = content.get("input"), content.get("output")
    if (
        not isinstance(request, dict)
        or origin.get("run_id") != plan["id"]
        or origin.get("prompt_set") != prompt_set
        or origin.get("split") != "dev"
        or trace.get("request_id") != request_id
        or trace.get("trace_id") != request_id
        or request.get("id") != request_id
        or trace.get("source_kind") != "inference"
        or trace.get("outcome") != "completed"
        or trace.get("release") != target["name"]
        or trace.get("model") != target["revision"]
        or trace.get("project") != target["project"]
        or trace.get("workflow") != target["workflow"]
        or trace.get("evidence_kind") != plan["evidence_kind"]
        or not {"input", "output"} <= set(consent.get("fields", []))
        or content_digest(consent.get("policy")) != target["policy_digest"]
        or content_digest(prompt) != plan["prompts"][position // 2]
        or not answer
        or request.get("endpoint") != target["name"]
        or request.get("endpoint_digest") != target["digest"]
        or request.get("status") != "completed"
        or request.get("finish_reason") != "stop"
    ):
        return None
    try:
        checked(answer)
    except ValueError:
        return None
    charge = None
    if row["charge_micro"] is not None and row["held_micro"] == 0:
        charge = float(dollars(row["charge_micro"]))
    case = {
        "task_id": str(position // 2 + 1),
        "repetition": 1,
        "batch_id": request_id,
        "elapsed_ms": request.get("elapsed_ms"),
    }
    return prompt, Reply(case, row["id"], row["digest"], answer), charge


def _pairs(db, row, data, plan, models):
    identifier = plan["id"]
    pairs, charges = {}, {}
    count = row["completed"] // 2
    replies = _retained(db, data, range(2 * count))
    for index in range(count):
        entries = [replies.get(2 * index), replies.get(2 * index + 1)]
        if not all(entries):
            continue
        (prompt, left, _), (other, right, _) = entries
        if prompt != other:
            raise Conflict("The prompts differ.")
        key = content_digest([identifier, index, left.digest, right.digest])
        task = {"input": prompt, "id": str(index + 1)}
        pairs[key] = Pair(task, (left, right), [])
        for name, (_, reply, charge) in zip(models, entries, strict=True):
            charges[name, reply.case["batch_id"], task["id"]] = charge
    return pairs, charges


def _saved_result(service, db, row, data, plan, actor):
    identifier = plan["id"]
    count = len(plan["prompts"])
    result = {"id": identifier, "created_at": row["created_at"]}
    if row["completed"] != 2 * count or row["claimed"] != row["completed"]:
        return {**result, "status": "incomplete"}
    endpoints = plan["endpoints"]
    names = [e["name"] for e in endpoints]
    pairs, charges = _pairs(db, row, data, plan, names)
    if len(pairs) != count:
        return {**result, "status": "unavailable"}
    # Never open a blind assignment, load another reviewer's votes or return text.
    votes = {
        vote["pair_digest"]: vote
        for vote in db.execute(
            "SELECT pair_digest,decision,criteria FROM prompt_reply_reviews "
            "WHERE run_id=? AND reviewer=? AND decision IS NOT NULL",
            (identifier, _actor(service, identifier, actor)),
        )
        if vote["pair_digest"] in pairs
    }
    if len(votes) != count:
        return {**result, "status": "needs_review"}
    scores = model_results(charges, names, pairs, votes)
    return {
        **result,
        "status": "ready",
        "models": [
            {**score, "revision": endpoint["revision"], "endpoint_digest": endpoint["digest"]}
            for score, endpoint in zip(scores, endpoints, strict=True)
        ],
    }


def results(service, body: SavedReviews, actor):
    """Read all selected runs from one snapshot. Never combine scores across opponents."""
    store = service.store
    with store.database.connect(store.schema, read_only=True) as db:
        db.execute("BEGIN")
        runs = [_load(db, str(identifier)) for identifier in body.run_ids]
        if len({_comparison_key(plan) for _, _, plan in runs}) != 1:
            raise Conflict("Choose runs with the same prompts, permissions and output limit.")
        first = runs[0][2]
        return {
            "prompt_set": content_digest(first["prompts"]),
            "prompts": len(first["prompts"]),
            "max_tokens": first["max_tokens"],
            "evidence_kind": first["evidence_kind"],
            "items": [_saved_result(service, db, *run, actor) for run in runs],
            "model_requests_made": 0,
        }


def review(service, identifier, actor, body: ReplyReview):
    with service.store.connection() as db:
        db.execute("BEGIN IMMEDIATE")
        row, data, plan = _load(db, identifier)
        models = [e["name"] for e in plan["endpoints"]]
        if sorted(body.models) != sorted(models):
            raise Conflict("Choose the original model pair.")
        pairs, charges = _pairs(db, row, data, plan, models)
        return review_pairs(
            db,
            identifier,
            _actor(service, identifier, actor),
            models,
            pairs,
            body,
            expected=len(plan["prompts"]),
            charges=charges,
            prompts=True,
        )
