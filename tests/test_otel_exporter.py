"""Real OpenTelemetry spans, scoped HTTP ingestion, and explicit content boundaries."""

import json
import os
import threading
import time
from uuid import uuid4

import pytest
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.util.instrumentation import InstrumentationScope
from opentelemetry.trace import SpanContext, Status, StatusCode, TraceFlags
from test_studio_trace_sdk import receiver as receiver
from test_telemetry_instrumentation import policy

from faraday_compute.otel_exporter import FaradaySpanExporter, SpanSelection
from faraday_compute.telemetry import DeliveryError
from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.trace_relationships import related

SELECTION = {
    "instrumentation_scope": "synthetic.orders",
    "span_names": ["orders.review", "inventory.read"],
}


def exporter(send, capture=None, selection=None, **options):
    return FaradaySpanExporter(
        capture=capture or policy(()),
        selection=selection or SELECTION,
        transport=send,
        **options,
    )


def spans():
    sink = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource({"private.resource": "resource-secret-canary"}))
    provider.add_span_processor(SimpleSpanProcessor(sink))
    tracer = provider.get_tracer("synthetic.orders")
    with tracer.start_as_current_span("orders.review") as parent:
        parent.set_attribute("approved.input", "Synthetic input")
        parent.set_attribute("approved.output", "Synthetic output")
        parent.set_attribute("private.note", "attribute-secret-canary")
        parent.add_event("exception", {"exception.message": "event-secret-canary"})
        with tracer.start_as_current_span("inventory.read") as child:
            child.set_status(Status(StatusCode.ERROR, "status-secret-canary"))
    with tracer.start_as_current_span("unselected.operation"):
        pass
    with provider.get_tracer("different.scope").start_as_current_span("orders.review"):
        pass
    result = sink.get_finished_spans()
    provider.shutdown()
    return result


def test_metadata_export_uses_real_span_links_names_duration_and_stable_capture_ids(
    receiver, monkeypatch
):
    origin, inbox = receiver
    capture = policy(())
    issued = inbox.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="synthetic-otel", capture=capture), "test"
    )
    monkeypatch.setenv("TEST_OTEL_CAPTURE_TOKEN", issued["token"])
    target = FaradaySpanExporter(
        origin, capture=capture, selection=SELECTION, token_env="TEST_OTEL_CAPTURE_TOKEN"
    )
    batch = spans()
    try:
        assert target.export(batch) == SpanExportResult.SUCCESS
        assert target.export(batch) == SpanExportResult.SUCCESS
        items = inbox.list()["items"]
        assert len(items) == 2
        assert inbox.credentials.get(issued["id"])["used"] == 2
        records = [inbox.get(item["id"]) for item in items]
        assert all(r["body"]["content"] is None for r in records)
        assert all(r["body"]["duration_ms"] >= 0 for r in records)
        assert "canary" not in json.dumps(records)
        by_name = {r["body"]["operation"]: r for r in records}
        assert by_name["inventory.read"]["body"]["outcome"] == "error"
        parent = by_name["orders.review"]["body"]["context"]
        child = by_name["inventory.read"]["body"]["context"]
        assert parent["trace_id"] == child["trace_id"]
        assert parent["span_id"] == child["parent_span_id"]
        assert parent["trace_id"] == f"{batch[1].context.trace_id:032x}"
        chain = related(inbox, records[0]["id"])
        assert chain["total"] == 2 and not chain["missing_parents"]
        assert {item["operation"] for item in chain["items"]} == {"orders.review", "inventory.read"}
        assert target.stats()["filtered"] == target.stats()["delivered"] == 4
        assert target.force_flush()
    finally:
        target.shutdown()
    assert target.export(batch) == SpanExportResult.FAILURE
    assert not target.force_flush()


def test_native_batch_processor_exports_without_changing_global_provider_or_business_result():
    sent, calls = [], []
    target = exporter(lambda payload: sent.append(json.loads(payload)))
    provider = TracerProvider()
    provider.add_span_processor(
        BatchSpanProcessor(
            target,
            max_queue_size=64,
            max_export_batch_size=16,
            schedule_delay_millis=50,
        )
    )
    tracer = provider.get_tracer("synthetic.orders")
    with tracer.start_as_current_span("orders.review"):
        calls.append("one-business-call")
    assert provider.force_flush(timeout_millis=3000)
    assert target.force_flush(timeout_millis=3000)
    assert len(sent) == 1 and calls == ["one-business-call"]
    provider.shutdown()
    assert target.stats()["closed"]


class NoContentSpan(ReadableSpan):
    @property
    def attributes(self):
        raise AssertionError("Metadata export accessed content")

    @property
    def events(self):
        raise AssertionError("Metadata export accessed events")

    @property
    def resource(self):
        raise AssertionError("Metadata export accessed resource attributes")


def manual_span(cls=ReadableSpan, **changes):
    return cls(
        **{
            "name": "orders.review",
            "context": SpanContext(1, 2, False, TraceFlags(1)),
            "start_time": 1000000,
            "end_time": 2000000,
            "instrumentation_scope": InstrumentationScope("synthetic.orders"),
            **changes,
        }
    )


def test_metadata_export_never_reads_attributes_events_or_resources():
    sent = []
    target = exporter(sent.append)
    assert target.export([manual_span(NoContentSpan)]) == SpanExportResult.SUCCESS
    assert len(sent) == 1 and json.loads(sent[0])["content"] is None


def test_approved_attribute_selection_does_not_forward_unselected_data_and_redacts():
    sent = []
    target = exporter(
        sent.append,
        capture=policy(("input", "output")),
        selection={
            **SELECTION,
            "input_attribute": "approved.input",
            "output_attribute": "approved.output",
        },
    )
    batch = spans()
    assert target.export(batch) == SpanExportResult.SUCCESS
    records = [json.loads(payload) for payload in sent]
    assert records[0]["content"] is None  # Child has no selected text.
    assert records[1]["content"] == {
        "input": "Synthetic input",
        "output": "Synthetic output",
        "calls": None,
    }
    assert "canary" not in json.dumps(records)
    assert target.stats()["content_omitted"] == 1
    private = manual_span(
        attributes={
            "approved.input": "Authorization: Bearer private-canary",
            "approved.output": "Safe",
        }
    )
    assert target.export([private]) == SpanExportResult.SUCCESS
    assert b"private-canary" not in sent[-1]
    assert json.loads(sent[-1])["client_redactions"] > 0


@pytest.mark.parametrize("value", [None, 5, True, ("a", "b"), "", " " * 20, "x" * 16001, "\ud800"])
def test_invalid_or_missing_selected_attribute_omits_all_content(value):
    sent = []
    target = exporter(
        sent.append,
        capture=policy(("input", "output")),
        selection={
            **SELECTION,
            "input_attribute": "approved.input",
            "output_attribute": "approved.output",
        },
    )
    assert (
        target.export(
            [manual_span(attributes={"approved.input": value, "approved.output": "Safe"})]
        )
        == SpanExportResult.SUCCESS
    )
    assert json.loads(sent[0])["content"] is None
    assert target.stats()["content_omitted"] == 1


def test_selection_requires_literal_names_scope_and_content_permission_before_delivery():
    for selection in [
        {**SELECTION, "span_names": []},
        {**SELECTION, "span_names": ["x", "x"]},
        {**SELECTION, "instrumentation_scope": "Bearer private-canary"},
        {**SELECTION, "input_attribute": "api_key"},
        {**SELECTION, "input_attribute": "approved.input"},
        {**SELECTION, "span_names": ["\ud800"]},
    ]:
        with pytest.raises(ValueError):
            exporter(lambda _: pytest.fail("No delivery during configuration"), selection=selection)
    assert SpanSelection.model_validate({**SELECTION, "span_names": ["literal.*"]}).span_names == [
        "literal.*"
    ]


def test_oversized_selected_text_keeps_metadata_but_batch_byte_limit_sends_nothing():
    sent = []
    target = exporter(
        sent.append,
        capture=policy(("input", "output")),
        selection={
            **SELECTION,
            "input_attribute": "approved.input",
            "output_attribute": "approved.output",
        },
    )
    # Legal field lengths can still exceed the encoded capture byte limit.
    large = manual_span(attributes={"approved.input": "界" * 16000, "approved.output": "Safe"})
    assert target.export([large]) == SpanExportResult.SUCCESS
    assert json.loads(sent[0])["content"] is None
    assert target.stats()["content_omitted"] == 1
    sent.clear()
    ordinary = manual_span(
        attributes={"approved.input": "a" * 16000, "approved.output": "b" * 16000}
    )
    assert target.export([ordinary] * 35) == SpanExportResult.FAILURE
    assert not sent and target.stats()["rejected_batches"] == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"context": SpanContext(0, 0, False, TraceFlags(1))},
        {"end_time": None},
        {"end_time": 999999},
        {"end_time": 2**64},
        {"end_time": 86_400_002_000_000},
        {"parent": SpanContext(9, 3, False, TraceFlags(1))},
        {"parent": SpanContext(1, 2, False, TraceFlags(1))},
    ],
)
def test_invalid_metadata_is_not_fabricated(changes):
    sent = []
    target = exporter(sent.append)
    assert target.export([manual_span(**changes)]) == SpanExportResult.FAILURE
    assert not sent and target.stats()["invalid"] == 1


def test_unsampled_spans_and_other_operations_are_filtered_without_content_access():
    sent = []
    target = exporter(sent.append)
    assert (
        target.export(
            [
                manual_span(NoContentSpan, context=SpanContext(1, 2, False, TraceFlags(0))),
                manual_span(NoContentSpan, name="other.operation"),
                manual_span(
                    NoContentSpan, instrumentation_scope=InstrumentationScope("other.scope")
                ),
            ]
        )
        == SpanExportResult.SUCCESS
    )
    assert not sent and target.stats()["filtered"] == 3


def test_transient_retries_use_identical_sanitized_bytes_and_terminal_failure_does_not_retry():
    attempts = []

    def retry(payload):
        attempts.append(payload)
        if len(attempts) < 3:
            raise DeliveryError(True, status=503, retry_after=0)

    target = exporter(retry)
    assert target.export([manual_span()]) == SpanExportResult.SUCCESS
    assert len(attempts) == 3 and len(set(attempts)) == 1
    assert target.stats()["retry_requests"] == 2
    attempts.clear()

    def forbidden(payload):
        attempts.append(payload)
        raise DeliveryError(False, status=403)

    failed = exporter(forbidden)
    assert (
        failed.export([manual_span(), manual_span(context=SpanContext(1, 3, False, TraceFlags(1)))])
        == SpanExportResult.FAILURE
    )
    assert len(attempts) == 1 and not failed.force_flush()
    assert failed.stats()["delivery_failed"] == 1


def test_retry_after_and_batch_limits_do_not_silently_expand_delivery():
    attempts = []

    def limited(payload):
        attempts.append(payload)
        raise DeliveryError(True, status=429, retry_after=60)

    target = exporter(limited, export_timeout_millis=100)
    before = time.monotonic()
    assert target.export([manual_span()]) == SpanExportResult.FAILURE
    assert time.monotonic() - before < 0.5 and len(attempts) == 1
    assert target.export([manual_span()] * 129) == SpanExportResult.FAILURE
    assert target.export(iter([manual_span()])) == SpanExportResult.FAILURE
    assert len(attempts) == 1


def test_flush_and_shutdown_are_bounded_during_inflight_delivery_and_no_new_send_starts():
    entered, release = threading.Event(), threading.Event()
    sent = []

    def slow(payload):
        sent.append(payload)
        entered.set()
        release.wait(2)

    target = exporter(slow, export_timeout_millis=100)
    thread = threading.Thread(target=target.export, args=([manual_span(), manual_span()],))
    thread.start()
    try:
        assert entered.wait(1)
        assert not target.force_flush(timeout_millis=0)
        before = time.monotonic()
        target.shutdown()
        assert time.monotonic() - before < 0.5
        assert target.export([manual_span()]) == SpanExportResult.FAILURE
    finally:
        release.set()
        thread.join(2)
    assert not thread.is_alive() and len(sent) == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX fork")
def test_forked_exporter_never_acquires_inherited_locks():
    target = exporter(lambda _: None)
    target._export_lock.acquire()
    target._stats_lock.acquire()
    read, write = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(read)
            assert target.export([manual_span()]) == SpanExportResult.FAILURE
            assert not target.force_flush()
            target.shutdown()
            assert target.stats()["forked"]
            os.write(write, b"ok")
            os._exit(0)
        except BaseException:
            os._exit(1)
    os.close(write)
    try:
        import select

        assert select.select([read], [], [], 2)[0]
        assert os.read(read, 2) == b"ok"
        assert os.waitpid(pid, 0)[1] == 0
    finally:
        os.close(read)
        target._stats_lock.release()
        target._export_lock.release()
