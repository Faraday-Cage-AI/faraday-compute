import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/managed-metrics.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const window={addEventListener(name,fn){this[name]=fn}};
let managedOpening=1,online=true;
const state={epoch:1,selected:{type:'managed-run',id:'run'}};
const nodes={},$=s=>nodes[s]||={innerHTML:'',open:true,disabled:true,clientWidth:340,
  querySelector(){return this.details||null},addEventListener(n,fn){this[n]=fn}};
const connected=()=>online,esc=v=>String(v??'').replaceAll('&','&amp;')
  .replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const timestamp=String,json=JSON.stringify,reads=[],writes=[],downloads=[];
const post=()=>{writes.push(1);throw Error('Metrics cannot dispatch work')};
const saveBlob=(blob,name)=>downloads.push({blob,name});
const record=(revision=1,digest='a')=>({id:'run',revision,phase:'training',
  progress:{training_metrics:{digest}}});
const fixture=()=>({run_id:'run',run_revision:1,phase:'training',state:'reported',
  snapshot:{steps:3,max_steps:80,observed_at:'2026-12-10T16:00:00Z',omitted_values:1,
    points:[1,2,3].map(step=>({step,elapsed_seconds:step/2,values:{loss:2-step,reward:step/4}}))}});
let responder=async()=>fixture();
const api=async path=>{reads.push(path);return responder(path)};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_chart_uses_actual_steps_including_zero_negative_and_missing_metrics():
    run(r"""
const points=trainingMetricPoints(fixture().snapshot,'loss');
const svg=trainingMetricChart(points,'loss',360);
assert.match(svg,/viewBox="0 0 360 196"/);
assert.match(svg,/Step 2: 0/);assert.match(svg,/Step 3: -1/);
assert.ok(!svg.includes('NaN'));assert.ok(!svg.includes('Infinity'));
assert.equal(trainingMetricPoints(fixture().snapshot,'kl').length,0);
assert.equal(metricNumber(null),'Unknown');assert.equal(metricNumber(0),'0');
assert.ok(!trainingMetricChart([{step:1,values:{loss:0}}],'loss').includes('NaN'));
assert.match(trainingMetricChart([{step:1,values:{learning_rate:.0001}},{step:2,values:{learning_rate:.00001}}],'learning_rate',360),/e-5/);
""")


def test_refresh_preserves_metric_selection_and_exports_without_requests():
    run(r"""
(async()=>{
await beginManagedMetrics(record());assert.equal(reads.length,1);
assert.match($('#managed-metrics-body').innerHTML,/Step 3 \/ 80/);
assert.match($('#managed-metrics-body').innerHTML,/invalid metric values/);
$('#managed-metric-select').change({target:{value:'reward'}});
assert.match($('#managed-metrics-body').innerHTML,/0.75/);
await refreshManagedMetrics(record());assert.equal(reads.length,1);
$('#managed-metrics-body').details={open:true};
responder=async()=>({...fixture(),run_revision:2});
await refreshManagedMetrics(record(2,'b'));
assert.equal($('#managed-metric-select').value,'reward');
assert.match($('#managed-metrics-body').innerHTML,/<details open>/);
$('#managed-metrics-body').clientWidth=600;window.resize();
assert.match($('#managed-metrics-body').innerHTML,/viewBox="0 0 640 196"/);
assert.equal($('#managed-metric-select').value,'reward');
downloadManagedMetrics('run');assert.equal(downloads.length,1);
assert.deepEqual(JSON.parse(await downloads[0].blob.text()),{...fixture(),run_revision:2});
assert.equal(writes.length,0);assert.ok(reads.every(p=>p.endsWith('/metrics')));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_stale_replies_and_missing_history_cannot_reopen_or_fake_progress():
    run(r"""
(async()=>{
let resolve;responder=()=>new Promise(r=>resolve=r);
let pending=beginManagedMetrics(record());$('#detail-dialog').open=false;
resolve(fixture());await pending;assert.equal($('#managed-metrics-download').disabled,true);
$('#detail-dialog').open=true;pending=beginManagedMetrics(record());managedOpening++;
const before=$('#managed-metrics-body').innerHTML;resolve(fixture());await pending;
assert.equal($('#managed-metrics-body').innerHTML,before);
pending=beginManagedMetrics(record());state.epoch++;online=false;
resolve(fixture());await pending;downloadManagedMetrics('run');assert.equal(downloads.length,0);
online=true;responder=async()=>({run_id:'run',run_revision:1,state:'not_reported'});
await beginManagedMetrics(record());
assert.match($('#managed-metrics-body').innerHTML,/No optimizer observations/);
assert.ok(!$('#managed-metrics-body').innerHTML.includes('Step 0'));
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_temporarily_unavailable_metrics_keep_the_last_observations():
    run(r"""
(async()=>{
await beginManagedMetrics(record());
responder=async()=>{throw Error('offline')};await refreshManagedMetrics(record(2,'b'));
assert.match($('#managed-metrics-body').innerHTML,/Updates interrupted/);
assert.match($('#managed-metrics-body').innerHTML,/Step 3 \/ 80/);
responder=async()=>({...fixture(),run_revision:2,state:'unavailable'});
await refreshManagedMetrics(record(2,'b'));
assert.match($('#managed-metrics-body').innerHTML,/Metrics unavailable/);
assert.match($('#managed-metrics-body').innerHTML,/Step 3 \/ 80/);
assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1});
""")
