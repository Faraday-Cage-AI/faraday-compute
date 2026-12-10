"""Only saved-result reads are allowed; stale replies cannot replace the current view."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/workflow-comparisons.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
let managedOpening=0,online=true,rendered='',shows=0;
const state={epoch:1};
const elements={'#detail-dialog':{open:true},'#paired-baseline':{value:'candidate'}};
const $=s=>elements[s],connected=()=>online;
const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;')
 .replaceAll('>','&gt;').replaceAll('"','&quot;');
const button=(n,a,attrs='')=>`<button data-action="${a}" ${attrs}>${n}</button>`;
const timestamp=String,json=JSON.stringify;
const stopEnvironmentPolling=()=>{};
const writes=[],reads=[],downloads=[];
const post=()=>{writes.push(1);throw Error('Never dispatch from results');};
const saveBlob=(blob,name)=>downloads.push({blob,name});
let responder=async()=>fixture();
const api=async path=>{reads.push(path);return responder(path);};
const showDetail=(title,label,html)=>{
 managedOpening++;shows++;rendered=html;elements['#detail-dialog'].open=true;
 elements['#paired-result-form']={addEventListener:(name,fn)=>{elements.submit=fn;}};
};
function fixture(){return {run_id:'run-id',baseline:'baseline',models:['baseline','candidate'],
 state:'analysed',groups:2,trials_per_model:4,evidence_kind:'synthetic',checked_at:'2026-12-10',
 method:{minimum_groups:20},cost_assumptions:{state:'missing'},rows:[{candidate:'<img onerror=bad>',
 metrics:[{key:'pass_rate',baseline:.5,candidate:1,difference:.5,interval:null,
 reason:'too_few_groups',direction:'inconclusive'},
 {key:'cost_per_pass_usd',baseline:null,candidate:null,difference:null,interval:null,
 reason:'missing_costs_or_no_passes',direction:'inconclusive'}]}]};}
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_unknowns_small_groups_and_escaping_are_explicit():
    run(r"""
const f=fixture();let html=pairedResultContent(f);
assert.match(html,/2 independent groups/);assert.match(html,/at least 20 groups/);
assert.match(html,/\+50.0 pp/);assert.match(html,/Unknown/);assert.match(html,/Exploratory/);
assert.ok(!html.includes('<img'));assert.ok(!html.includes('NaN'));assert.ok(!html.includes('$0'));
f.groups=20;f.rows[0].metrics[0].interval={low:-.1,high:.6};
f.rows[0].metrics[0].reason='interval_crosses_zero';
html=pairedResultContent(f);assert.match(html,/-10.0 pp to \+60.0 pp/);
assert.match(html,/Difference unclear/);assert.match(html,/not a pre-agreed relative test/);
f.cost_assumptions.state='stale';assert.match(pairedResultContent(f),/needs review/);
f.state='unavailable';f.reason='source_unavailable';
html=pairedResultContent(f);assert.match(html,/approval changed/);
assert.ok(!html.includes('+50.0'));
assert.equal(pairedResultValue('cost_per_pass_usd',0),'$0');
""")


def test_closed_replaced_or_disconnected_results_never_reopen():
    run(r"""
(async()=>{
let resolve;responder=()=>new Promise(r=>resolve=r);
let pending=showPairedResults('run-id');$('#detail-dialog').open=false;
resolve(fixture());await pending;assert.equal($('#detail-dialog').open,false);
pending=showPairedResults('run-id');showDetail('Other','','Other');let count=shows;
resolve(fixture());await pending;assert.equal(shows,count);
pending=showPairedResults('run-id');state.epoch++;online=false;count=shows;
resolve(fixture());await pending;assert.equal(shows,count);assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_change_baseline_and_export_keep_exact_snapshot_without_dispatch():
    run(r"""
(async()=>{
await showPairedResults('run-id');
assert.equal(reads[0],'/v1/environments/reports/run-id/paired-comparison');
assert.match(rendered,/Baseline/);assert.match(rendered,/Update comparison/);
await workflowComparisonAction('env-paired-download',{dataset:{id:'run-id'}});
assert.equal(downloads.length,1);assert.equal(downloads[0].name,'paired-comparison-run-id.json');
assert.equal(JSON.parse(await downloads[0].blob.text()).baseline,'baseline');
await elements.submit({preventDefault:()=>{}});await new Promise(r=>setImmediate(r));
assert.equal(reads[1],'/v1/environments/reports/run-id/paired-comparison?baseline=candidate');
$('#detail-dialog').open=false;
await workflowComparisonAction('env-paired-download',{dataset:{id:'run-id'}});
assert.equal(downloads.length,1);assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
