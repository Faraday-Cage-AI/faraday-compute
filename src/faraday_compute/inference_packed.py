"""Single-session text batches. Never combine separate principals' prompts."""

import json
import time
from contextlib import ExitStack
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import inference_daily, order_batch, order_session
from .aws_inference import AwsCompleter, AwsFailure
from .inference_capacity import MAX_BATCH_SIZE
from .inference_models import ChatMessage, ChatRequest, InferenceEndpoint, InferenceError
from .inference_recovery import RunnerActive
from .managed_orders import order_review_error, withhold_order
from .portability import CompletionSettings


class Prompt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    prompt: str = Field(min_length=1, max_length=128000)


class Conversation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    messages: list[ChatMessage] = Field(min_length=1, max_length=20)


class PromptBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(pattern=r"^managed-[a-f0-9]{32}$")
    items: list[Prompt | Conversation] = Field(min_length=2, max_length=MAX_BATCH_SIZE)
    max_tokens: int = Field(strict=True, ge=1, le=8192)

    @model_validator(mode="after")
    def distinct(self):
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Use a distinct request ID per prompt")
        # Reuse the chat API's role ordering, length and tool-call validation
        # before any UUID or budget reservation can be consumed.
        if any(not row.messages[-1].content.strip() for row in self.requests()):
            raise ValueError("Use nonempty prompts")
        return self

    def requests(self):
        return [
            ChatRequest(
                model=self.model,
                max_tokens=self.max_tokens,
                messages=item.messages
                if isinstance(item, Conversation)
                else [{"role": "user", "content": item.prompt}],
            )
            for item in self.items
        ]


def dispatch_batch(service, body: PromptBatch, parent=None, *, admission_check=None):
    ids = [str(item.id) for item in body.items]
    return dispatch_conversations(
        service, ids, body.requests(), parent=parent, admission_check=admission_check
    )


def dispatch_conversations(
    service, ids, rows: list[ChatRequest], *, parent=None, group=None, admission_check=None
):
    """Send independent text histories together, preserving each caller's original request."""
    if not 2 <= len(rows) <= MAX_BATCH_SIZE or len(ids) != len(rows) or len(set(ids)) != len(ids):
        raise InferenceError(422, "Use a distinct request ID per conversation")
    first = rows[0]
    if not first.max_tokens or any(
        row.model != first.model
        or row.max_tokens != first.max_tokens
        or row.stream
        or row.tools
        or any(m.tool_calls or m.role == "tool" for m in row.messages)
        for row in rows
    ):
        raise InferenceError(422, "Use text conversations with the same model and output limit")
    preview = service.preview(first, usage=False)
    endpoint = InferenceEndpoint.model_validate(preview["endpoint"]["config"])
    private = bool(group and group.application and endpoint.api_key_env == order_session.LOCAL_KEY)
    if (
        preview["alias"]
        or endpoint.name != first.model
        or (not private and (not endpoint.aws or endpoint.aws.service != "sagemaker"))
        or endpoint.model != first.model
    ):
        raise InferenceError(422, "Select a managed SageMaker session directly")
    if len(rows) > endpoint.limits.max_concurrency:
        raise InferenceError(422, "Batch exceeds the session concurrency limit")
    budget = preview["endpoint"]["budget"]
    if admission_check and budget and len(rows) > budget["config"]["max_concurrency"]:
        raise InferenceError(422, "Batch exceeds the shared budget concurrency limit")
    # Check every history, including prior replies and system instructions.
    if any(row.input_characters() > endpoint.limits.max_input_chars for row in rows):
        raise InferenceError(422, "Shorten the prompts to fit the model's input limit")
    settings = CompletionSettings((endpoint,), first.max_tokens, endpoint.limits.timeout_seconds)
    if private:
        client = order_batch.batch_client(service.tenant, settings)
        if client is None:
            raise InferenceError(
                503, "The private order session is offline.", code="credential_missing"
            )
    else:
        client = AwsCompleter(settings)
    payloads = [{"messages": [m.wire() for m in row.messages]} for row in rows]
    # Allow room for the envelope. Recheck the encoded body at signing time.
    if len(json.dumps(payloads)) > 2_000_000:
        raise InferenceError(422, "Shorten the batch to fit one worker request")
    with ExitStack() as stack:
        try:
            for identifier in sorted(ids):
                stack.enter_context(service.recovery.guard(identifier))
        except RunnerActive:
            raise InferenceError(409, "A batch item is already running", identifier) from None
        except OSError:
            raise InferenceError(503, "Request tracking is unavailable") from None
        try:
            decisions = service._reserve_group(
                endpoint,
                list(zip(ids, rows, strict=True)),
                first.max_tokens,
                guarded=True,
                application=group.application if group else None,
                admission_check=group.check if group else admission_check,
            )
        except InferenceError as exc:
            # All item reservations rolled back. No worker has received this batch.
            if admission_check and exc.code in ("endpoint_busy", "budget_busy"):
                exc.before_reservation = True
            raise
        if group:
            group.admitted = True
        traces = [
            stack.enter_context(
                service.traces.capture(
                    endpoint,
                    row,
                    identifier,
                    parent=group.members[identifier].parent if group else parent,
                )
            )
            for identifier, row in zip(ids, rows, strict=True)
        ]
        started = time.perf_counter()
        try:
            # Use the worker's bounded, ID-checked tensor batch protocol. Decode
            # every result before publishing the first one. Never retry a batch.
            # WarmBatches can combine independent callers into one invocation.
            raw = (
                order_batch.evaluate(client, endpoint, payloads)
                if private
                else client.evaluate_batch(endpoint, payloads, explicit=group is None)
            )
            replies = []
            for payload, result in zip(payloads, raw, strict=True):
                choices = result["choices"]
                if (
                    not isinstance(choices, list)
                    or len(choices) != 1
                    or choices[0]["message"]["role"] != "assistant"
                    or choices[0]["finish_reason"] not in ("stop", "length")
                ):
                    raise ValueError("Invalid batch response")
                replies.append(client.parse_reply(endpoint, payload["messages"], result))
        except (OSError, ValueError, KeyError, IndexError, TypeError, RecursionError) as exc:
            code = "aws_" + exc.code if isinstance(exc, AwsFailure) else "response_failed"
            for identifier in ids:
                service._settle(
                    identifier,
                    status="failed",
                    error=type(exc).__name__,
                    failure_code=code,
                    elapsed_ms=round((time.perf_counter() - started) * 1000, 3),
                )
            raise InferenceError(
                502,
                "Batch failed. Check the individual receipts before retrying.",
                ids[0],
                code=code,
            ) from None
        # Publish the whole group and its budget receipts in one transaction.
        # Do not hold a database lock during the network call or GPU generation.
        blocked = [
            withhold_order(expected, reply)
            for expected, reply in zip(decisions, replies, strict=True)
        ]
        # Explicit batches are atomic. Separately queued callers get independent outcomes.
        reject_batch = group is None and any(blocked)
        items = []
        with service.store.connection() as db:
            inference_daily.begin_write(db)
            for identifier, reply, trace, blocked_row in zip(
                ids, replies, traces, blocked, strict=True
            ):
                item = service._finish(
                    endpoint,
                    identifier,
                    reply,
                    trace,
                    started,
                    transaction=db,
                    withheld=reject_batch or blocked_row,
                )
                if item is None and group is not None:
                    item = {"id": identifier, "review": order_review_error(identifier)}
                items.append(item)
        if reject_batch:
            raise order_review_error(ids[blocked.index(True)])
        return {"id": ids[0], "model": first.model, "items": items}
