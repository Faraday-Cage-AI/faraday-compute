"""Run Studio's two-service HTTP example with independent scoped capture credentials."""

import json
import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

from test_studio_trace_sdk import receiver as receiver
from test_telemetry_instrumentation import policy

from faraday_compute.trace_credentials import TraceCredentialSpec
from faraday_compute.trace_relationships import related

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "src/faraday_compute/studio/trace-links.js"


def javascript(script):
    return subprocess.run(
        ["node", "-e", SCRIPT.read_text() + "\n" + script],
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout


def test_copied_example_links_real_http_handoff_with_separate_service_policies(receiver, tmp_path):
    origin, inbox = receiver
    source = javascript("process.stdout.write(traceLinkedExample());")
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


def test_related_view_shows_children_after_parents_and_handles_missing_parents_and_cycles():
    result = json.loads(
        javascript(r"""
const state = {epoch: 0};
const esc = value => String(value).replaceAll('&', '&amp;')
  .replaceAll('<', '&lt;').replaceAll('"', '&quot;');
const short = value => String(value).slice(0, 8);
const badge = value => esc(value);
const button = () => '';
const step = (id, parent) => ({id, span_id:id, parent_span_id:parent,
  workflow:'<script>canary</script>', source_ref:'<img>', source_kind:'code',
  outcome:'completed', status:'metadata_only', duration_ms:1});
const data = {anchor_id:'b', project:'synthetic', evidence_kind:'synthetic',
  context:{trace_id:'123'}, total:101, limit:100, truncated:true,
  items:[step('b','a'),step('orphan','missing'),step('a',null),step('x','y'),step('y','x')],
  missing_parents:['missing'],cycle_spans:['x','y'],errors:[{id:'bad'}]};
const rows = traceLinkRows(data);
const html = traceRelatedContent(data);
if (html.includes('<script>') || html.includes('<img>')) throw Error('Unsafe producer metadata');
for (const text of ['partial view','parent step is outside','form a cycle',
  'failed integrity','Selected','Cycle in parent links'])
  if (!html.includes(text)) throw Error('Missing honest state: '+text);
process.stdout.write(JSON.stringify(rows.map(row => [row.item.id,row.depth,row.detached])));
""")
    )
    assert result == [
        ["a", 0, False],
        ["b", 1, False],
        ["orphan", 0, False],
        ["x", 0, True],
        ["y", 1, True],
    ]


def test_related_response_cannot_reopen_closed_or_replaced_detail_or_changed_session():
    javascript(r"""
const state = {epoch:0, selected:null};
let response, renderings = 0, open = true, loading = true;
const $ = selector => selector === '#detail-dialog' ? {open} : loading;
const api = () => new Promise(resolve => {response = resolve;});
const showDetail = () => {renderings++;};
const esc = value => value;
const button = () => '';
(async () => {
  for (const invalidate of [() => {open=false;}, () => {state.selected={};},
    () => {state.epoch++;}, () => {loading=false;}]) {
    open=true; loading=true; const before=renderings;
    const pending=showTraceRelated('a'); invalidate(); response({context:null}); await pending;
    if (renderings !== before+1) throw Error('Stale related view replaced current UI');
  }
})().catch(error => {console.error(error);process.exit(1);});
""")
