"""Run Studio's two-service HTTP example with independent scoped capture credentials."""

import json
import os
import subprocess
import sys
from uuid import uuid4

from test_studio_trace_sdk import codegen
from test_studio_trace_sdk import receiver as receiver
from test_telemetry_instrumentation import policy

from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.trace_relationships import related


def test_copied_example_links_real_http_handoff_with_separate_service_policies(receiver, tmp_path):
    origin, inbox = receiver
    source = codegen(["trace-links.js"], "traceLinkedExample()", {}).stdout
    environment = {**os.environ, "FARADAY_TRACE_ORIGIN": origin}
    for name in ("sender", "receiver"):
        capture = {**policy(()), "workflow": name, "source_ref": f"synthetic:{name}"}
        (tmp_path / f"{name}-capture.json").write_text(json.dumps(capture))
        issued = inbox.credentials.issue(
            TraceCredentialSpec(request_id=uuid4(), name=name, capture=capture), "test"
        )
        environment[f"FARADAY_{name.upper()}_TOKEN"] = issued["token"]
    result = subprocess.run(
        [sys.executable, "-c", source],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    stats = json.loads(result.stdout)
    assert stats["sender"]["delivered"] == stats["receiver"]["delivered"] == 1
    items = inbox.list()["items"]
    assert len(items) == 2
    assert all(inbox.get(item["id"])["body"]["content"] is None for item in items)
    by_source = {item["body"]["workflow"]: item for item in items}
    parent = by_source["sender"]["body"]["context"]
    child = by_source["receiver"]["body"]["context"]
    assert parent["trace_id"] == child["trace_id"]
    assert parent["span_id"] == child["parent_span_id"]
    assert child["span_id"] != parent["span_id"]
    chain = related(inbox, items[0]["id"])
    assert chain["total"] == 2 and not chain["missing_parents"]
    assert {item["used"] for item in inbox.credentials.list()["items"]} == {1}
    # A real-data policy cannot accidentally run the synthetic fixture.
    capture["evidence_kind"] = "customer"
    (tmp_path / "receiver-capture.json").write_text(json.dumps(capture))
    rejected = subprocess.run(
        [sys.executable, "-c", source],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert rejected.returncode != 0 and "requires two synthetic" in rejected.stderr
    assert len(inbox.list()["items"]) == 2
