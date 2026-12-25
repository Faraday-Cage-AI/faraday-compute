"""Single-installation inference with immutable destinations and durable dispatch limits."""

import json
import os
import time
import urllib.error
import uuid
from contextlib import nullcontext
from decimal import Decimal

from . import inference_daily, order_session, rollout_health
from .aws_inference import AwsCompleter, AwsFailure, access_plan, readiness
from .config import Settings
from .inference_aliases import InferenceAliases
from .inference_budget import BudgetLedger, BudgetUnavailable, micro
from .inference_credentials import InferenceCredentials
from .inference_funding import FundingPreview
from .inference_models import ChatRequest, InferenceEndpoint, InferenceError
from .inference_recovery import InferenceRecovery, RunnerActive
from .inference_setups import InferenceSetups
from .inference_stream import InferenceStreams
from .inference_traces import InferenceTraces
from .learning import LearningService
from .local_lora.orders import require_order
from .managed_orders import ShipmentReview, order_review_error, withhold_order
from .order_import import IMPORT_POLICY, parse_import
from .portability import CompletionSettings, HTTPCompleter
from .portable_runtime import content_digest
from .provider_config import personal_destination
from .release_routing import observation, select_endpoint
from .store import Conflict, now
from .workspace_budget import BudgetExceeded, require_funds


def _timings(started, service_started):
    # Take one reading for both durations, up to settlement (not client delivery).
    finish = time.perf_counter()
    measured = {"elapsed_ms": round((finish - started) * 1000, 3)}
    if service_started is not None:
        measured["service_ms"] = round((finish - service_started) * 1000, 3)
    return measured


class InferenceService:
    def __init__(self, settings: Settings):
        self.learning = LearningService(settings)  # Existing tenant-owner boundary.
        self.store = self.learning.store
        self.budgets = BudgetLedger(self.store)
        self.traces = InferenceTraces(settings)
        self.recovery = InferenceRecovery(self)
        self.tenant = settings.tenant
        self.credentials = InferenceCredentials(self, settings.tenant)
        self.streams = InferenceStreams(self)
        self.setups = InferenceSetups(self, settings)
        self.managed_guard = None
        self.aliases = InferenceAliases(self)

    def close(self):
        self.streams.close()
        return self.traces.client.close()

    def register(self, endpoint: InferenceEndpoint) -> dict:
        # Local CLI only. No API write route can add or alter a dispatch destination.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self._register(db, endpoint)
        return self.endpoint(endpoint.name)

    def _register(self, db, endpoint):
        # Also used by the host-only setup approval, in its receipt transaction.
        self.traces.validate(endpoint)
        config = endpoint.model_dump(mode="json")
        body = {"config": config, "digest": content_digest(config), "created_at": now()}
        if db.execute(
            "SELECT 1 FROM inference_endpoints WHERE name=? UNION ALL "
            "SELECT 1 FROM inference_aliases WHERE name=?",
            (endpoint.name, endpoint.name),
        ).fetchone():
            raise Conflict("Endpoint names are immutable. Use a new name for a new configuration.")
        db.execute(
            "INSERT INTO inference_endpoints VALUES (?, 1, ?)",
            (endpoint.name, json.dumps(body)),
        )
        if endpoint.budget:
            self.budgets.bind(db, endpoint.name, endpoint.budget)
        return body

    def bind_budget(self, endpoint: str, budget: str) -> dict:
        # One-time binding; destination, request limits and credentials stay immutable.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM inference_endpoints WHERE name=?", (endpoint,)
            ).fetchone()
            if row is None:
                raise KeyError(endpoint)
            self._describe(db, row)
            self.budgets.bind(db, endpoint, budget)
        return self.endpoint(endpoint)

    def _describe(self, db, row, *, usage=True, listing=False) -> dict:
        body = json.loads(row["body"])
        config = InferenceEndpoint.model_validate(body["config"])
        if config.name != row["name"] or content_digest(body["config"]) != body["digest"]:
            raise Conflict("Endpoint configuration failed its integrity check")
        try:
            budget = self.budgets.for_endpoint(db, config.name, usage=usage)
        except BudgetUnavailable:
            if not listing:
                raise
            # Studio restores the whole workspace from this list. Keep verified
            # endpoint identities visible without suggesting a replacement budget
            # or letting one damaged ledger disable unrelated endpoints.
            return {
                **body,
                "enabled": bool(row["enabled"]),
                "budget": None,
                "funded_requests": 0,
                "funding_limit": "unavailable",
            }
        if config.budget and (not budget or config.budget != budget["config"]["name"]):
            raise Conflict("Endpoint budget binding failed its integrity check")
        if not usage:
            # Internal preflight needs only verified routing and limits. Admission
            # always reads usage again inside the write transaction.
            return {**body, "budget": budget, "enabled": bool(row["enabled"])}
        counts = db.execute(
            "SELECT COUNT(*) AS used, COUNT(*) FILTER (WHERE status='pending') AS pending "
            "FROM inference_requests WHERE endpoint=?",
            (config.name,),
        ).fetchone()
        return {
            **body,
            "budget": budget,
            "enabled": bool(row["enabled"]),
            "requests_used": counts["used"],
            "pending": counts["pending"],
            "requests_remaining": max(0, config.limits.max_requests - counts["used"]),
            "credential_configured": None
            if config.aws
            else (
                order_session.read_key(self.tenant, config) is not None
                if config.api_key_env == order_session.LOCAL_KEY
                else bool(os.getenv(config.api_key_env, ""))
            ),
        }

    def endpoint(self, name: str, *, usage=True) -> dict:
        with self.store.connection() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT * FROM inference_endpoints WHERE name=?", (name,)).fetchone()
            if row is None:
                raise KeyError(name)
            result = self._describe(db, row, usage=usage)
            return FundingPreview(db).describe(result) if usage else result

    def endpoints(self) -> list[dict]:
        with self.store.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT * FROM inference_endpoints ORDER BY rowid DESC LIMIT 200"
            ).fetchall()
            funding = FundingPreview(db)
            return [funding.describe(self._describe(db, row, listing=True)) for row in rows]

    def aws_readiness(self, name: str) -> dict:
        return readiness(InferenceEndpoint.model_validate(self.endpoint(name)["config"]))

    def aws_access_plan(self, name: str) -> dict:
        return access_plan(InferenceEndpoint.model_validate(self.endpoint(name)["config"]))

    def set_enabled(self, name: str, enabled: bool) -> dict:
        with self.store.connection() as db:
            changed = db.execute(
                "UPDATE inference_endpoints SET enabled=? WHERE name=?", (enabled, name)
            )
            if changed.rowcount != 1:
                raise KeyError(name)
        return self.endpoint(name)

    def requests(self) -> list[dict]:
        with self.store.connection() as db:
            db.execute("BEGIN")
            rows = db.execute(
                "SELECT id, body FROM inference_requests ORDER BY rowid DESC LIMIT 50"
            ).fetchall()
            return [
                {**json.loads(row["body"]), "budget": self.budgets.reservation(db, row["id"])}
                for row in rows
            ]

    def request(self, request_id: str, db=None) -> dict:
        if db is None:
            with self.store.connection() as connection:
                connection.execute("BEGIN")
                return self.request(request_id, connection)
        row = db.execute("SELECT body FROM inference_requests WHERE id=?", (request_id,)).fetchone()
        if row is None:
            raise KeyError(request_id)
        return {**json.loads(row["body"]), "budget": self.budgets.reservation(db, request_id)}

    def acknowledge_unknown(self, request_id: str, review=None, actor="local-operator") -> dict:
        return self.recovery.acknowledge(request_id, review, actor)

    def _reserve(
        self,
        endpoint: InferenceEndpoint,
        request_id: str,
        output_limit: int,
        *,
        guarded=False,
        application=None,
        request=None,
        alias=None,
        admission_check=None,
    ):
        return self._reserve_group(
            endpoint,
            [(request_id, request)],
            output_limit,
            guarded=guarded,
            application=application,
            alias=alias,
            admission_check=admission_check,
        )

    def _reserve_group(
        self, endpoint, entries, output_limit, *, guarded, application, admission_check, alias=None
    ):
        """One atomic admission for a single request or one homogeneous worker invocation."""
        size = len(entries)
        ids = [identifier for identifier, _ in entries]
        batch = size > 1
        if batch and (alias or any(r.model != endpoint.name or r.stream for _, r in entries)):
            raise InferenceError(422, "Select a single managed text endpoint")
        # The dispatcher locks every ID and validates every conversation before admission.
        # Never reuse the preview or hold this write lock during generation.
        with self.store.connection() as db:
            inference_daily.begin_write(db)
            for request_id in ids:
                if db.execute(
                    "SELECT 1 FROM inference_requests WHERE id=?", (request_id,)
                ).fetchone():
                    raise InferenceError(
                        409,
                        "This request ID was already used. "
                        "Inspect its outcome before sending again.",
                        request_id,
                    )
            if alias:
                self.aliases.check_binding(db, alias)
            row = db.execute(
                "SELECT * FROM inference_endpoints WHERE name=?", (endpoint.name,)
            ).fetchone()
            profile = self._describe(db, row)
            observed = (
                observation(alias, ids[0], endpoint, profile, shadow=alias.get("_shadow", False))
                if alias and alias.get("rollout")
                else {}
            )
            managed = db.execute(
                "SELECT run_id FROM managed_endpoints WHERE endpoint=?", (endpoint.name,)
            ).fetchone()
            private_orders = (
                application and not managed and endpoint.api_key_env == order_session.LOCAL_KEY
            )
            if (
                batch
                and not private_orders
                and (not managed or endpoint.name != "managed-" + managed["run_id"])
            ):
                raise InferenceError(422, "Select a directly managed GPU session")
            if not profile["enabled"]:
                raise InferenceError(403, "This endpoint is disabled.", code="endpoint_paused")
            if profile["requests_remaining"] < size:
                raise InferenceError(
                    429,
                    "This endpoint has used its request allowance. Review usage with the operator.",
                    code="request_allowance",
                )
            # The worker has one generation lock. A packed invocation must own
            # the idle worker through settlement, including across API processes.
            if profile["pending"] and (
                batch
                or db.execute(
                    "SELECT 1 FROM inference_requests WHERE endpoint=? AND status='pending' "
                    "AND json_extract(body, '$.batch_id') IS NOT NULL LIMIT 1",
                    (endpoint.name,),
                ).fetchone()
            ):
                raise InferenceError(
                    429, "Wait for the active requests to finish.", code="endpoint_busy"
                )
            if profile["pending"] + size > endpoint.limits.max_concurrency:
                raise InferenceError(
                    429,
                    "This model already has its allowed requests in flight. Check recent requests.",
                    code="endpoint_busy",
                )
            if admission_check:
                admission_check()
            decisions = [None] * size
            if managed:
                # Source, lease, idle deadline and shutdown guard are common to this
                # invocation. Check before inserting pending rows that reset idleness.
                if self.managed_guard is None:
                    raise InferenceError(503, "Managed model controller is unavailable")
                options = {"batch_size": size} if batch else {}
                policy = self.managed_guard(db, managed["run_id"], entries[0][1], **options)
                if isinstance(policy, ShipmentReview):
                    decisions = [policy.expected(request) for _, request in entries]
            if endpoint.shipment_policy:
                # Apply the registered restriction even if a managed evaluation was mixed.
                review = ShipmentReview(
                    orders_only=True, import_worksheet=endpoint.shipment_policy == IMPORT_POLICY
                )
                decisions = [review.expected(request) for _, request in entries]
            if allowance := profile["budget"]:
                cfg = allowance["config"]
                amount = size * micro(Decimal(cfg["reserve_per_request_usd"]))
                try:
                    require_funds(db, {cfg["project"]: amount})
                except BudgetExceeded as exc:
                    detail = (
                        "Monthly budget reached. Ask a workspace admin to review Budgets."
                        if application
                        else str(exc)
                    )
                    raise InferenceError(429, detail, code="monthly_budget") from None
            budget = self.budgets.reserve(db, profile["budget"], ids)
            if application:
                self.credentials.consume(db, application, entries, profile, budget)
            body = {
                "endpoint": endpoint.name,
                "model": alias["name"] if alias else endpoint.name,
                "endpoint_digest": profile["digest"],
                "budget_snapshot": budget,
                "status": "pending",
                "started_at": now(),
                "max_output_tokens": output_limit,
                "usage": None,
                "estimated_token_cost_usd": None,
                "elapsed_ms": None,
            }
            if batch:
                body["batch_id"], body["batch_size"] = ids[0], size
            if guarded:
                body["runner_tracking"] = "advisory-lock-v1"
            if alias:
                body["alias_revision"] = alias["revision"]
                body["alias_digest"] = alias["digest"]
                body.update(observed)
            if application:
                body["application_credential_id"] = application
            db.executemany(
                "INSERT INTO inference_requests VALUES (?, ?, 'pending', ?)",
                [(rid, endpoint.name, json.dumps({**body, "id": rid})) for rid in ids],
            )
            if body.get("rollout_stage"):
                db.execute(
                    "INSERT INTO rollout_observations(request_id,stage_id,lane) VALUES(?,?,?)",
                    (ids[0], body["rollout_stage"], body["rollout_lane"]),
                )
            # Verification and accounting can outlast a caller's deadline.
            if admission_check:
                admission_check()
        return decisions

    def _settle(
        self, request_id: str, estimated_cost: Decimal | None = None, *, transaction=None, **detail
    ):
        with self.store.connection() if transaction is None else nullcontext(transaction) as db:
            if transaction is None:
                inference_daily.begin_write(db)
            row = db.execute(
                "SELECT body FROM inference_requests WHERE id=? AND status='pending'", (request_id,)
            ).fetchone()
            if row is None:
                raise Conflict("Request is missing or already finalized")
            body = {**json.loads(row["body"]), **detail, "finished_at": now()}
            db.execute(
                "UPDATE inference_requests SET status=?, body=? WHERE id=?",
                (body["status"], json.dumps(body), request_id),
            )
            self.budgets.estimate(db, request_id, estimated_cost)

    def route_request(self, request, expected_alias_digest=None, request_id=None, *, shadow=False):
        alias = self.aliases.resolve(request.model)
        if expected_alias_digest is not None and (
            not alias or alias["digest"] != expected_alias_digest
        ):
            error = InferenceError(
                409,
                "The model name changed. Refresh its target before sending.",
                code="model_changed",
            )
            error.before_reservation = True
            raise error
        target = select_endpoint(alias, request_id, shadow=shadow)
        if shadow:
            alias = {**alias, "_shadow": True}
        return (request.model_copy(update={"model": target}) if alias else request), alias

    def preview(self, request: ChatRequest, *, usage=True) -> dict:
        request, alias = self.route_request(request)
        profile = self.endpoint(request.model, usage=usage)
        endpoint = InferenceEndpoint.model_validate(profile["config"])
        if endpoint.shipment_policy:
            if request.stream:
                raise InferenceError(
                    422,
                    "Order decisions require a complete reply before review.",
                    code="streaming_unavailable",
                )
            ShipmentReview(
                orders_only=True, import_worksheet=endpoint.shipment_policy == IMPORT_POLICY
            ).expected(request)
        if (
            request.stream
            and endpoint.aws
            and (endpoint.aws.service == "sagemaker" or endpoint.aws.bedrock_api == "converse")
        ):
            raise InferenceError(
                422,
                "This hosted model supports complete replies. Set stream=false.",
                code="streaming_unavailable",
            )
        if endpoint.aws and endpoint.aws.bedrock_api == "converse":
            from .bedrock_converse import payload

            try:
                payload(
                    endpoint,
                    [message.wire() for message in request.messages],
                    request.max_tokens or endpoint.limits.max_output_tokens,
                    tools=request.tools,
                )
            except ValueError as exc:
                raise InferenceError(422, str(exc), code="conversation_format") from None
        length = request.input_characters()
        if request.tools and endpoint.tool_calling != "native":
            raise InferenceError(
                422,
                "Register native tool support and a template reference for this endpoint.",
                code="native_tools",
            )
        tokens = request.max_tokens or endpoint.limits.max_output_tokens
        if length > endpoint.limits.max_input_chars:
            raise InferenceError(
                422,
                "The conversation is too long for this endpoint. Start a new chat or shorten it.",
                code="context_limit",
            )
        if tokens > endpoint.limits.max_output_tokens:
            raise InferenceError(
                422,
                "Reduce the output token limit to this endpoint's maximum.",
                code="output_limit",
            )
        return {
            "endpoint": profile,
            "alias": alias,
            "input_characters": length,
            "max_output_tokens": tokens,
            "provider_requests_made": 0,
        }

    def complete(
        self,
        request: ChatRequest,
        request_id: str | None = None,
        *,
        parent=None,
        application=None,
        expected_alias_digest=None,
        admission_check=None,
        provider_key=None,
        shadow_review: rollout_health.ShadowReview | None = None,
        service_started: float | None = None,
    ) -> dict:
        if service_started is None:
            service_started = time.perf_counter()
        if request.stream:
            raise InferenceError(422, "Use the streaming response path for this request")
        request_id = str(uuid.UUID(request_id)) if request_id else str(uuid.uuid4())
        request, alias = self.route_request(
            request, expected_alias_digest, request_id, shadow=shadow_review is not None
        )
        if provider_key and alias:
            raise InferenceError(422, "Choose the direct provider endpoint to use your own key")
        if application:
            request = self.credentials.prepare(application, request)
        try:
            with self.recovery.guard(request_id):
                return self._complete_guarded(
                    request,
                    request_id,
                    parent,
                    application,
                    alias,
                    admission_check,
                    provider_key,
                    shadow_review,
                    service_started if alias and alias.get("rollout") else None,
                )
        except RunnerActive:
            raise InferenceError(
                409, "This request still has an active local runner. Wait and refresh.", request_id
            ) from None
        except OSError:
            raise InferenceError(
                503,
                "Request runner tracking is unavailable. Ask the operator to check it.",
                request_id,
            ) from None

    def _complete_guarded(
        self,
        request,
        request_id,
        parent,
        application=None,
        alias=None,
        admission_check=None,
        provider_key=None,
        shadow_review=None,
        service_started=None,
    ):
        endpoint, complete, expected = self._prepare(
            request, request_id, application, alias, admission_check, provider_key
        )
        with self.traces.capture(endpoint, request, request_id, parent=parent) as trace:
            return self._dispatch(
                endpoint,
                request,
                request_id,
                complete,
                trace,
                expected,
                shadow_review,
                service_started,
            )

    def _prepare(
        self,
        request,
        request_id,
        application=None,
        alias=None,
        admission_check=None,
        provider_key=None,
    ):
        try:
            preview = self.preview(request, usage=False)
            endpoint = InferenceEndpoint.model_validate(preview["endpoint"]["config"])
            options = {}
            if provider_key:
                provider, secret = provider_key
                if endpoint.provider != provider or not personal_destination(
                    provider, endpoint.base_url, endpoint.aws
                ):
                    raise InferenceError(422, "The key must match an approved provider endpoint")
                options["request_key"] = secret
            if endpoint.api_key_env == order_session.LOCAL_KEY:
                key = order_session.read_key(self.tenant, endpoint)
                if key is None or provider_key:
                    raise InferenceError(
                        503, "The private order session is offline.", code="credential_missing"
                    )
                options["request_key"] = key
            try:
                complete = (AwsCompleter if endpoint.aws else HTTPCompleter)(
                    CompletionSettings(
                        (endpoint,), preview["max_output_tokens"], endpoint.limits.timeout_seconds
                    ),
                    **options,
                )
            except ValueError:
                raise InferenceError(
                    503,
                    "The endpoint credential is missing or invalid on the operator host.",
                    code="credential_missing",
                ) from None
            decisions = self._reserve(
                endpoint,
                request_id,
                preview["max_output_tokens"],
                guarded=True,
                application=application,
                request=request,
                alias=alias,
                admission_check=admission_check,
            )
        except InferenceError as error:
            # This invocation did not acquire a new reservation. An existing ID
            # can still have a ledger record; readers must prefer that evidence.
            error.before_reservation = True
            raise
        return endpoint, complete, decisions[0]

    def _dispatch(
        self,
        endpoint,
        request,
        request_id,
        complete,
        trace,
        expected,
        shadow_review,
        service_started,
    ):
        started = time.perf_counter()
        try:
            options = {"tools": [t.model_dump() for t in request.tools]} if request.tools else {}
            messages = [message.wire() for message in request.messages]
            if endpoint.shipment_policy in ("qa-stock-inventory-v1", IMPORT_POLICY):
                # Only change the provider input. The decision, review and receipt
                # all use the caller's original, independently validated worksheet.
                text = request.messages[0].content
                order = (
                    parse_import(text)
                    if endpoint.shipment_policy == IMPORT_POLICY
                    else require_order(text)
                )
                if order is None:
                    raise ValueError("Invalid order after admission")
                messages[0]["content"] = order.inventory_facts()
            response = complete(endpoint, messages, **options)
        except (
            urllib.error.URLError,
            OSError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            RecursionError,
        ) as exc:
            failure_code = "aws_" + exc.code if isinstance(exc, AwsFailure) else "response_failed"
            # A client disconnect or a local socket timeout has no confirmed provider outcome.
            if isinstance(exc, urllib.error.HTTPError) and exc.code in {408, 504}:
                failure_code = "provider_timeout"
                exc.close()
            self._settle(
                request_id,
                status="failed",
                error=type(exc).__name__,
                failure_code=failure_code,
                **_timings(started, service_started),
            )
            raise InferenceError(
                502,
                str(exc)
                if isinstance(exc, AwsFailure)
                else (
                    "The model request did not return a valid response. "
                    "Usage may be unknown; no automatic retry was made."
                ),
                request_id,
                code=failure_code,
            ) from None
        withheld = withhold_order(expected, response)
        if shadow_review is not None and not withheld:
            # A successful shadow request must always carry its exact-match verdict.
            # Commit both or leave the original hold pending for normal crash recovery.
            passed = (response.text or "").strip() == shadow_review.expected.strip()
            with self.store.connection() as db:
                inference_daily.begin_write(db)
                self._finish(
                    endpoint,
                    request_id,
                    response,
                    trace,
                    started,
                    transaction=db,
                    service_started=service_started,
                )
                return rollout_health.record_grade(
                    db, shadow_review.stage_id, request_id, "shadow", passed, shadow_review.actor
                )
        result = self._finish(
            endpoint,
            request_id,
            response,
            trace,
            started,
            withheld=withheld,
            service_started=service_started,
        )
        if withheld:
            raise order_review_error(request_id)
        return result

    def _finish(
        self,
        endpoint,
        request_id,
        response,
        trace,
        started,
        *,
        transaction=None,
        withheld=False,
        service_started=None,
        **extra,
    ):
        if withheld:
            extra.update(failure_code="order_review", error="OrderReviewRequired")
        else:
            self.traces.response(trace, response)
        usage = (
            {
                "prompt_tokens": response.prompt_tokens,
                "completion_tokens": response.completion_tokens,
                "total_tokens": response.prompt_tokens + response.completion_tokens,
            }
            if response.usage_reported
            else None
        )
        cost = None
        cost_basis = "unknown_usage_or_rates"
        if usage is not None:
            if response.cached_prompt_tokens is not None:
                usage["prompt_tokens_details"] = {"cached_tokens": response.cached_prompt_tokens}
            if response.reasoning_tokens is not None:
                usage["completion_tokens_details"] = {"reasoning_tokens": response.reasoning_tokens}
        if usage is not None and endpoint.pricing is not None:
            prices = endpoint.pricing
            cached = response.cached_prompt_tokens
            if prices.cached_input_usd_per_million is not None and cached is None:
                cost_basis = "unknown_cached_usage"
            else:
                discounted = cached if prices.cached_input_usd_per_million is not None else 0
                # Completion tokens already include reasoning; never add them twice.
                cost = (
                    (response.prompt_tokens - discounted)
                    * Decimal(str(prices.input_usd_per_million))
                    + discounted * Decimal(str(prices.cached_input_usd_per_million or 0))
                    + response.completion_tokens * Decimal(str(prices.output_usd_per_million))
                ) / 1_000_000
                cost_basis = (
                    "reported_cache_split"
                    if prices.cached_input_usd_per_million is not None
                    else "all_input_at_standard_rate"
                )
        self._settle(
            request_id,
            transaction=transaction,
            status="failed" if withheld else "completed",
            usage=usage,
            estimated_cost=cost,
            estimated_token_cost_usd=float(cost) if cost is not None else None,
            token_cost_basis=cost_basis,
            **_timings(started, service_started),
            finish_reason=response.finish_reason,
            provider_request_id=response.request_id,
            response_model=response.response_model,
            **extra,
        )
        if withheld:
            return None
        record = self.request(request_id, transaction)
        return {
            "id": request_id,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": record.get("model", endpoint.name),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": response.text or (None if response.tool_calls else ""),
                        **(
                            {"tool_calls": list(response.tool_calls)} if response.tool_calls else {}
                        ),
                    },
                    "finish_reason": response.finish_reason,
                }
            ],
            "usage": usage,
            "faraday": record,
        }
