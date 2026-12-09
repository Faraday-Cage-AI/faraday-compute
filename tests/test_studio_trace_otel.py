"""Execute the editable Studio OpenTelemetry example against real scoped ingestion."""

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from test_studio_trace_sdk import receiver as receiver
from test_telemetry_instrumentation import policy

from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.trace_relationships import related

ROOT = Path(__file__).resolve().parents[1]


def javascript(expression, fields):
    generator = r"""
const fs = require('fs'), vm = require('vm');
const params = JSON.parse(fs.readFileSync(0, 'utf8'));
const source = fs.readFileSync('src/faraday_compute/studio/trace-otel.js', 'utf8') + '\n' +
    fs.readFileSync('src/faraday_compute/studio/trace-otel-node.js', 'utf8');
process.stdout.write(vm.runInNewContext(source + '\n' + params.expression, {
  fields:params.fields, document:{addEventListener:()=>{}},
}));
"""
    return subprocess.run(
        ["node", "-e", generator],
        cwd=ROOT,
        capture_output=True,
        text=True,
        input=json.dumps(dict(expression=expression, fields=fields)),
        timeout=10,
    )


def fields(mode="metadata", operations="orders.review\ninventory.read"):
    return dict(
        mode=mode,
        scope="synthetic.orders",
        operations=operations,
        input="approved.input",
        output="approved.output",
    )


@pytest.mark.parametrize("mode", ["metadata", "text"])
@pytest.mark.parametrize(
    "operations", ["orders.review", 'orders.review"; harmless\ninventory.読み取り']
)
def test_copied_native_otel_example_has_real_http_delivery_and_preserves_selection(
    receiver, tmp_path, mode, operations
):
    origin, inbox = receiver
    capture = policy(("input", "output") if mode == "text" else ())
    issued = inbox.credentials.issue(
        TraceCredentialSpec(request_id=uuid4(), name="synthetic-otel-ui", capture=capture), "test"
    )
    generated = javascript("traceOtelExample(fields)", fields(mode, operations))
    assert generated.returncode == 0, generated.stderr
    source = generated.stdout
    ast.parse(source)
    client_dir = tmp_path / "application"
    client_dir.mkdir()
    (client_dir / "application-capture.json").write_text(json.dumps(capture))
    environment = {
        **os.environ,
        "FARADAY_TRACE_ORIGIN": origin,
        "FARADAY_TRACE_TOKEN": issued["token"],
    }

    def run():
        return subprocess.run(
            [sys.executable, "-c", source],
            cwd=client_dir,
            env=environment,
            capture_output=True,
            text=True,
            timeout=15,
        )

    result = run()
    assert result.returncode == 0, result.stderr
    stats = json.loads(result.stdout)
    names = set(operations.splitlines())
    assert stats["delivered"] == len(names) and stats["closed"]
    assert stats["invalid"] == stats["delivery_failed"] == stats["content_omitted"] == 0
    records = inbox.list()["items"]
    assert len(records) == len(names)
    assert {r["body"]["operation"] for r in records} == names
    assert inbox.credentials.get(issued["id"])["used"] == len(names)
    assert len(list(client_dir.iterdir())) == 1  # No payload files or outbox.
    for row in records:
        body = inbox.get(row["id"])["body"]
        if mode == "metadata":
            assert body["content"] is None
        else:
            assert body["content"]["input"].startswith("Synthetic")
            assert body["content"]["output"] and body["content"]["calls"] is None
    chain = related(inbox, records[0]["id"])
    assert chain["total"] == len(names) and not chain["missing_parents"]
    assert issued["token"] not in source + result.stdout + result.stderr
    # A sampled-out fixture must not report confirmed delivery from an empty flush.
    environment["OTEL_TRACES_SAMPLER"] = "always_off"
    unsampled = run()
    assert unsampled.returncode != 0 and "Delivery was not confirmed" in unsampled.stderr
    assert json.loads(unsampled.stdout)["delivered"] == 0
    assert len(inbox.list()["items"]) == len(names)
    environment.pop("OTEL_TRACES_SAMPLER")
    # An unavailable credential is not reported as success just because the SDK drained.
    environment["FARADAY_TRACE_TOKEN"] = "invalid-credential-fixture-" + "x" * 32
    failed = run()
    assert failed.returncode != 0 and "Delivery was not confirmed" in failed.stderr
    assert json.loads(failed.stdout)["delivery_failed"] == 1
    assert len(inbox.list()["items"]) == len(names)
    # A real-data policy must stop before creating a synthetic span or reading credentials.
    capture["evidence_kind"] = "customer"
    (client_dir / "application-capture.json").write_text(json.dumps(capture))
    environment.pop("FARADAY_TRACE_TOKEN")
    guarded = run()
    assert guarded.returncode != 0 and "requires a synthetic" in guarded.stderr
    assert len(inbox.list()["items"]) == len(names)


@pytest.mark.parametrize(
    "changes",
    [
        {"scope": ""},
        {"scope": "bad\nname"},
        {"scope": "\ud800"},
        {"operations": "same\nsame"},
        {"operations": " "},
        {"operations": "x" * 161},
        {"operations": "\n".join(str(n) for n in range(33))},
        {"mode": "text", "input": "Authorization"},
        {"mode": "text", "output": ""},
    ],
)
def test_invalid_ui_selection_cannot_generate_runnable_setup(changes):
    result = javascript("traceOtelExample(fields)", {**fields(), **changes})
    assert result.returncode != 0 and not result.stdout


def test_metadata_example_never_generates_attribute_selection():
    result = javascript(
        "JSON.stringify(traceOtelSelection(fields))",
        {**fields(), "input": "private-canary", "output": "Authorization"},
    )
    assert result.returncode == 0
    assert json.loads(result.stdout) == {
        "instrumentation_scope": "synthetic.orders",
        "span_names": ["orders.review", "inventory.read"],
    }


def test_service_access_is_explicit_and_only_names_environment_variables():
    ordinary = javascript("traceOtelExample(fields)", fields())
    enabled = javascript("traceOtelExample(fields)", {**fields(), "access": True})
    assert ordinary.returncode == enabled.returncode == 0
    assert "access_client_id_env" not in ordinary.stdout
    assert 'access_client_id_env="CF_ACCESS_CLIENT_ID"' in enabled.stdout
    assert 'access_client_secret_env="CF_ACCESS_CLIENT_SECRET"' in enabled.stdout
    ast.parse(enabled.stdout)
