"""Real Node SDK, copied Studio code and cross-language scoped HTTP ingestion."""

import json
import os
import subprocess
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from test_studio_trace_otel import fields, javascript
from test_studio_trace_sdk import receiver as receiver
from test_telemetry_instrumentation import policy

from faraday_compute.otel_exporter import FaradaySpanExporter
from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.trace_relationships import related

PACKAGE = Path(__file__).resolve().parents[1] / "packages/telemetry-node"


@pytest.fixture
def node_app(tmp_path):
    # Use the real local package exports and locked SDK; no mocks or skipped integration.
    assert (PACKAGE / "node_modules/@opentelemetry/sdk-trace").is_dir(), (
        "Run npm ci --prefix packages/telemetry-node --ignore-scripts before pytest"
    )
    modules = tmp_path / "node_modules"
    (modules / "@faraday-compute").mkdir(parents=True)
    (modules / "@faraday-compute/telemetry").symlink_to(PACKAGE, target_is_directory=True)
    (modules / "@opentelemetry").symlink_to(
        PACKAGE / "node_modules/@opentelemetry", target_is_directory=True
    )
    return tmp_path


def run_node(directory, source, origin, token, **env):
    (directory / "capture-example.mjs").write_text(source)
    return subprocess.run(
        ["node", "capture-example.mjs"],
        cwd=directory,
        env={
            **os.environ,
            "FARADAY_TRACE_ORIGIN": origin,
            "FARADAY_TRACE_TOKEN": token,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=15,
    )


@pytest.mark.parametrize("mode", ["metadata", "text"])
@pytest.mark.parametrize(
    "operations", ["orders.review", 'orders.review"; harmless\ninventory.読み取り']
)
def test_copied_node_example_real_delivery_and_failure_boundaries(
    receiver, node_app, mode, operations
):
    origin, inbox = receiver
    capture = policy(("input", "output") if mode == "text" else ())
    issued = inbox.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="node-example", capture=capture), "test"
    )
    generated = javascript(
        "traceOtelExample(fields)", {**fields(mode, operations), "language": "node"}
    )
    assert generated.returncode == 0, generated.stderr
    source = generated.stdout
    (node_app / "application-capture.json").write_text(json.dumps(capture))
    result = run_node(node_app, source, origin, issued["token"])
    assert result.returncode == 0, result.stderr
    counts = json.loads(result.stdout)
    names = operations.splitlines()
    assert counts["delivered"] == len(names) and counts["closed"]
    assert not counts["content_omitted"] and not counts["delivery_failed"]
    assert counts["retained_records"] == counts["retained_bytes"] == 0
    rows = inbox.list()["items"]
    assert len(rows) == len(names)
    assert {r["body"]["operation"] for r in rows} == set(names)
    for row in rows:
        content = inbox.get(row["id"])["body"]["content"]
        if mode == "metadata":
            assert content is None
        else:
            assert content["input"].startswith("Synthetic")
            assert content["output"] and content["calls"] is None
    chain = related(inbox, rows[0]["id"])
    assert chain["total"] == len(names) and not chain["missing_parents"]
    assert issued["token"] not in source + result.stdout + result.stderr
    failed = run_node(node_app, source, origin, "invalid-fixture-credential-" + "x" * 32)
    assert failed.returncode != 0 and "Delivery was not confirmed" in failed.stderr
    assert json.loads(failed.stdout)["delivery_failed"] == 1
    assert len(inbox.list()["items"]) == len(names)
    capture["evidence_kind"] = "customer"
    (node_app / "application-capture.json").write_text(json.dumps(capture))
    guarded = run_node(node_app, source, "bad-origin", "")
    assert guarded.returncode != 0 and "requires a synthetic capture" in guarded.stderr
    assert len(inbox.list()["items"]) == len(names)
    assert not (node_app / "outbox").exists()


def test_python_parent_and_node_child_join_using_real_w3c_propagation(
    receiver, node_app, monkeypatch
):
    origin, inbox = receiver
    parent_policy, child_policy = policy(()), policy(("input", "output"))
    parent_policy["workflow"], child_policy["workflow"] = "python-order", "node-inventory"
    child_policy["source_ref"] = "synthetic:node-inventory-service"
    issued = [
        inbox.credentials.issue(
            TraceCredentialSpec(request_id=uuid4(), name=name, capture=capture), "test"
        )
        for name, capture in [("python-service", parent_policy), ("node-service", child_policy)]
    ]
    monkeypatch.setenv("PYTHON_SERVICE_TOKEN", issued[0]["token"])
    exporter = FaradaySpanExporter(
        origin,
        token_env="PYTHON_SERVICE_TOKEN",
        capture=parent_policy,
        selection={"instrumentation_scope": "synthetic.orders", "span_names": ["orders.review"]},
    )
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    carrier = {}
    with provider.get_tracer("synthetic.orders").start_as_current_span("orders.review"):
        TraceContextTextMapPropagator().inject(carrier)
    assert exporter.stats()["delivered"] == 1
    provider.shutdown()
    source = """
import { readFile } from 'node:fs/promises';
import { ROOT_CONTEXT, defaultTextMapGetter } from '@opentelemetry/api';
import { W3CTraceContextPropagator } from '@opentelemetry/core';
import { TracerProvider, SimpleSpanProcessor,
  InMemorySpanExporter } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '@faraday-compute/telemetry';
const exporter = new FaradaySpanExporter({ baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  capture: JSON.parse(await readFile('application-capture.json', 'utf8')),
  selection: { instrumentation_scope: 'synthetic.inventory', span_names: ['inventory.read'],
    input_attribute: 'approved.input', output_attribute: 'approved.output' } });
const sink = new InMemorySpanExporter();
const provider = new TracerProvider({
  spanProcessors: [new SimpleSpanProcessor({exporter: sink})] });
const parent = new W3CTraceContextPropagator().extract(ROOT_CONTEXT,
  { traceparent: process.env.PARENT_TRACEPARENT }, defaultTextMapGetter);
const span = provider.getTracer('synthetic.inventory').startSpan('inventory.read', {}, parent);
span.setAttribute('approved.input', 'Authorization: Bearer private-node-canary');
span.setAttribute('approved.output', 'Hold for review');
span.setAttribute('private.attribute', 'unselected-node-canary');
span.end();
const spans = sink.getFinishedSpans();
const results = [];
for (let i = 0; i < 2; i++)
  results.push(await new Promise(resolve => exporter.export(spans, resolve)));
await exporter.shutdown(); await provider.shutdown();
console.log(JSON.stringify({ results: results.map(r => r.code),
  context: span.spanContext(), stats: exporter.stats() }));
"""
    (node_app / "application-capture.json").write_text(json.dumps(child_policy))
    result = run_node(
        node_app, source, origin, issued[1]["token"], PARENT_TRACEPARENT=carrier["traceparent"]
    )
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output["results"] == [0, 0] and output["stats"]["delivered"] == 2
    rows = [inbox.get(row["id"]) for row in inbox.list()["items"]]
    assert len(rows) == 2 and "canary" not in json.dumps(rows)
    root = next(row for row in rows if row["body"]["workflow"] == "python-order")
    child = next(row for row in rows if row["body"]["workflow"] == "node-inventory")
    c = child["body"]["context"]
    assert c["trace_id"] == root["body"]["context"]["trace_id"]
    assert c["parent_span_id"] == root["body"]["context"]["span_id"]
    assert child["trace_id"] == str(
        uuid5(NAMESPACE_URL, f"faraday-compute:otel:synthetic:{c['trace_id']}:{c['span_id']}")
    )
    assert child["body"]["content"]["input"] == "Authorization: [REDACTED]"
    assert child["body"]["client_redactions"] == 1
    chain = related(inbox, root["id"])
    assert chain["total"] == 2 and not chain["missing_parents"] and not chain["errors"]
    assert all(inbox.credentials.get(item["id"])["used"] == 1 for item in issued)
    # The Python credential cannot submit the Node workload's policy.
    denied = run_node(
        node_app, source, origin, issued[0]["token"], PARENT_TRACEPARENT=carrier["traceparent"]
    )
    assert json.loads(denied.stdout)["results"] == [1, 1]
    assert len(inbox.list()["items"]) == 2


def test_node_service_headers_are_opt_in_and_credential_free():
    ordinary = javascript("traceOtelExample(fields)", {**fields(), "language": "node"})
    enabled = javascript(
        "traceOtelExample(fields)", {**fields(), "language": "node", "access": True}
    )
    assert ordinary.returncode == enabled.returncode == 0
    assert "accessClientIdEnv" not in ordinary.stdout
    assert "accessClientIdEnv: 'CF_ACCESS_CLIENT_ID'" in enabled.stdout
    assert "accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET'" in enabled.stdout
