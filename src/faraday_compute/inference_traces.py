"""Explicit per-endpoint capture; local storage and telemetry cannot retry inference."""

import json
from contextlib import nullcontext

from .db import DatabaseUnavailable
from .telemetry import DeliveryError, TraceClient, TraceWorkload
from .trace_models import TraceCapture
from .traces import TraceService


class InferenceTraces:
    def __init__(self, settings):
        self.settings = settings
        self._service = None
        self.client = TraceClient(transport=self._send)

    def _send(self, payload):
        try:
            if self._service is None:
                self._service = TraceService(self.settings)
            self._service.record(TraceCapture.model_validate_json(payload), actor="host-inference")
        except DatabaseUnavailable:
            raise DeliveryError(True) from None

    def validate(self, endpoint):
        if endpoint.trace:
            policy = endpoint.trace
            if policy.consent and policy.consent.policy.tenant != self.settings.tenant:
                raise ValueError("Inference trace consent belongs to another tenant")
            TraceWorkload(self.client, policy)  # Reject secrets in metadata before registration.

    def capture(self, endpoint, request, request_id, *, parent=None):
        if endpoint.trace is None:
            return nullcontext(None)
        try:
            policy = endpoint.trace.model_copy(
                update={
                    "source_kind": "inference",
                    "model": endpoint.model_revision,
                    "release": endpoint.name,
                }
            )
            scope = TraceWorkload(self.client, policy).trace(
                trace_id=request_id, request_id=request_id, parent=parent
            )
            if scope.captures("input"):
                scope.input(
                    request.messages[0].content
                    if len(request.messages) == 1
                    else json.dumps([m.wire() for m in request.messages], ensure_ascii=False)
                )
            if scope.captures("calls"):
                descriptions = {
                    t.function.name: t.function.description for t in request.tools or []
                }
                pending = None
                for message in request.messages:
                    if message.tool_calls:
                        pending = message.tool_calls[0].function
                    elif message.role == "tool" and pending:
                        try:
                            result = json.loads(message.content)
                        except ValueError:
                            result = message.content
                        scope.tool(
                            name=pending.name,
                            description=descriptions[pending.name],
                            arguments=json.loads(pending.arguments),
                            result=result,
                        )
                        pending = None
            return scope
        except Exception:
            self.client._count("dropped")
            return nullcontext(None)

    @staticmethod
    def response(scope, response):
        if scope is None:
            return
        if response.text:
            scope.output(response.text)
        if response.usage_reported:
            scope.usage(
                input_tokens=response.prompt_tokens, output_tokens=response.completion_tokens
            )

    def status(self):
        return {"scope": "this_process", "best_effort": True, **self.client.stats()}
