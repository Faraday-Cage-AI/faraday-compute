"""Execute the shipped polling controller with delayed reads and navigation changes."""

import subprocess
from pathlib import Path


def test_report_polling_discards_stale_reads_and_stops_on_disconnect():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    harness = r"""
const assert = require('node:assert/strict');
const state = {epoch:0, environmentReports:[]};
const elements = {
  '#detail-dialog': {open:true}, '#environment-results':{dataset:{id:'run-a'},innerHTML:''},
  '#environment-stop':{}, '#environment-live-status':{textContent:''},
};
const $ = s => elements[s];
let connectedValue=true, timers=[], resolveRead, writes=0, renders=0;
const connected=()=>connectedValue;
const setTimeout=fn=>{timers.push(fn);return timers.length;};
const clearTimeout=()=>{};
const api=()=>new Promise(resolve=>{resolveRead=resolve;});
const post=()=>{writes++;throw Error('Polling must never write');};
const esc=String, labelStatus=String;
const render=()=>renders++;
"""
    harness += (
        source
        + r"""
environmentReportContent = r => r.execution.state + ':' + r.responses_received;
const report = (s, n) => ({id:'run-a',execution:{state:s},responses_received:n});
(async()=>{
  const view={id:'run-a',epoch:0,version:0,report:report('running',0)};
  environmentPoll=view;
  const first=pollEnvironmentReport(view);
  await pollEnvironmentReport(view); // one outstanding GET only
  view.version++; updateEnvironmentReport(view,report('stopping',1));
  resolveRead(report('running',0)); await first;
  assert.equal(elements['#environment-results'].innerHTML,'stopping:1');
  assert.equal(elements['#environment-stop'].disabled,true);
  assert.equal(timers.length,1);
  const next=timers.shift()();
  stopEnvironmentPolling();
  elements['#environment-results'].innerHTML='A different record';
  resolveRead(report('completed',3)); await next;
  assert.equal(elements['#environment-results'].innerHTML,'A different record');
  assert.equal(timers.length,0);
  environmentPoll=view; view.epoch=state.epoch; view.report=report('running',1);
  const disconnected=pollEnvironmentReport(view);
  state.epoch++; connectedValue=false;
  resolveRead(report('completed',3)); await disconnected;
  assert.equal(elements['#environment-results'].innerHTML,'A different record');
  assert.equal(writes,0); assert.equal(renders,0);
  console.log('stale reads, duplicate polling and disconnected results handled');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "disconnected results handled" in result.stdout


def test_submission_recovery_never_blindly_retries_or_reuses_approval():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = r"""
const assert = require('node:assert/strict');
const elements = {};
const $ = key => elements[key] ||= {};
const state={environmentPreview:null,epoch:0};
const esc=value=>String(value).replaceAll('<','&lt;'), json=JSON.stringify;
const button=(label,action)=>`[${label}:${action}]`;
const connected=()=>true;
let calls=0, mode='', refreshed=0;
const api=async()=>{
  calls++;
  if(mode==='accepted') return {id:'saved'};
  const e=new Error('Request failed'); e.status=mode==='unknown'?500:409;
  if(mode!=='unknown')e.comparisonAdmission={state:mode,run_id:'run-a',issues:[
    {code:'queue_full',message:'Queue full',next_step:'Refresh the preview'}]};
  throw e;
};
const refresh=async()=>{refreshed++;throw Error('Could not refresh after admission');};
const notify=()=>{};
"""
    script += (
        source
        + r"""
(async()=>{
  for(mode of ['rejected','unknown','existing','accepted']) {
    for(const key of Object.keys(elements))delete elements[key];
    state.environmentPreview={id:'env',runId:'run-a',started:false,needsReview:false,
      plan:{spec:{models:['baseline']},approval_digest:'approved'}};
    $('#environment-approval').checked=true;
    $('#detail-dialog').open=true;
    const before=calls;
    try{await environmentAction('env-run',{});}catch{}
    assert.equal(calls,before+1);
    const preview=state.environmentPreview;
    if(mode==='rejected') {
      assert.equal(preview.started,false);assert.equal(preview.needsReview,true);
      assert.equal($('#environment-approval').checked,false);
      assert.equal($('[data-action="env-recheck"]').disabled,false);
      assert.match($('#environment-run-status').innerHTML,/did not submit a run/);
    } else {
      assert.equal(preview.started,true);
      assert.equal($('[data-action="env-recheck"]').disabled,true);
      assert.match($('#environment-run-status').innerHTML,/Check saved report/);
    }
    try{await environmentAction('env-run',{});}catch{}
    assert.equal(calls,before+1); // no implicit retry for any outcome
  }
  assert.equal(refreshed,1);
  console.log('rejected, existing and unknown outcomes remain distinct');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "outcomes remain distinct" in result.stdout


def test_preview_requires_available_worker_and_escapes_diagnostics():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = r"""
const assert = require('node:assert/strict');
const state={endpoints:[{config:{name:'baseline',model:'local',base_url:'http://localhost',data_policy_ref:'synthetic'}}]};
const $=()=>({}), connected=()=>true, timestamp=String;
const esc=value=>String(value).replaceAll('<','&lt;').replaceAll('>','&gt;');
const crypto={randomUUID:()=> 'new-id'};
const button=(label,action)=>`[${label}:${action}]`,kv=()=>'',budgetMoney=String;
let html=''; const showDetail=(title,label,content)=>{html=content;};
"""
    script += (
        source
        + r"""
const plan={spec:{models:['baseline'],split:'dev',protocol:'json_actions'},
  budgets:{},blockers:[],issues:[]};
for(const worker of [null,{running:false,accepting:false},
  {running:true,accepting:false,active:4,queued:3,max_active:4,available_slots:0}]) {
  showEnvironmentPreview('env',{...plan,worker});
  assert.ok(!html.includes('[Run comparison:env-run]'));
  assert.ok(html.includes('Refresh preview'));
}
showEnvironmentPreview('env',{...plan,worker:{running:true,accepting:true,active:0,queued:0,max_active:4,available_slots:4}});
assert.ok(html.includes('[Run comparison:env-run]'));
assert.equal(state.environmentPreview.started,false);
const unsafe=comparisonIssues([{message:'<img>',next_step:'<script>',endpoint:'<bad>'}]);
assert.ok(!unsafe.includes('<script>') && !unsafe.includes('<img>') && !unsafe.includes('<bad>'));
console.log('preview gates and diagnostic escaping verified');
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "diagnostic escaping verified" in result.stdout


def test_request_evidence_is_bounded_escaped_and_navigation_never_retries():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    budget = Path("src/faraday_compute/studio/inference-budget.js").read_text()
    script = r"""
const assert=require('node:assert/strict');
const state={epoch:0}; const elements={}; const $=k=>elements[k] ||= {};
const connected=()=>true, timestamp=String, short=s=>s.slice(0,10), json=JSON.stringify;
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;')
 .replaceAll('>','&gt;').replaceAll('"','&quot;');
const button=(label,action,attrs='')=>`<button data-action="${action}" ${attrs}>${label}</button>`;
const kv=rows=>rows.map(row=>row.join(':')).join(';');
const rawDetails=()=>''; let html='', resolveRead, writes=0;
const showDetail=(title,label,content)=>{stopEnvironmentPolling();html=content;};
const api=()=>new Promise(resolve=>resolveRead=resolve);
const post=()=>{writes++;throw Error('Navigation must not write');};
"""
    script += (
        budget
        + source
        + r"""
(async()=>{
 const entry={id:'r',endpoint:'<img>',task_id:'<bad>',step:2,
  status:'blocked',ledger_recorded:false,review_budget:'approved',budget:null};
 const report={id:'run-a',evidence_checked_at:'now',request_costs:{
  held_usd:'0',recorded_charges_usd:'0',awaiting_charge_review:0,unrecorded_accounting:1},
  request_evidence:Array.from({length:12},(_,i)=>({...entry,id:'r'+i}))};
 const log=comparisonRequestLog(report);
 assert.equal((log.match(/Inspect request/g)||[]).length,10);
 assert.match(log,/Latest 10 of 12/); assert.match(log,/incomplete ledger/);
 assert.ok(!log.includes('<img>') && !log.includes('<bad>'));
 assert.match(comparisonRequestExplanation(entry),/rejected before/);
 assert.match(comparisonRequestExplanation({...entry,status:'not_recorded'}),/does not prove/);
 let read=showComparisonRequest('run-a','r11');
 stopEnvironmentPolling();html='A different record';resolveRead(report);await read;
 assert.equal(html,'A different record');
 read=showComparisonRequest('run-a','r11');resolveRead(report);await read;
 assert.match(html,/Back to comparison/); assert.match(html,/Review budget/);
 assert.ok(!html.includes('Reconcile charge'));
 const pending={...entry,status:'pending',ledger_recorded:true,
  budget:{name:'approved',held_usd:'0.1',recorded_charge_usd:null,estimated_usd:null}};
 report.request_evidence=[pending];read=showComparisonRequest('run-a','r');
 resolveRead(report);await read;
 assert.match(html,/Pending requests cannot be reconciled/);
 assert.ok(!html.includes('data-action="inference-charge"'));
 pending.status='failed';read=showComparisonRequest('run-a','r');resolveRead(report);await read;
 assert.match(html,/data-action="inference-charge" data-id="r" data-run-id="run-a"/);
 assert.equal(writes,0);
 console.log('request evidence and navigation verified');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "navigation verified" in result.stdout


def test_charge_review_keeps_explicit_submit_and_return_to_comparison():
    source = Path("src/faraday_compute/studio/inference-budget.js").read_text()
    script = r"""
const assert=require('node:assert/strict');const esc=String,short=String;
const button=(label,action,attrs='')=>`[${label}:${action}:${attrs}]`,kv=()=>'',rawDetails=()=>'';
const $=()=>({close(){}}),render=()=>{},refreshInference=async()=>{};
const record={id:'request',status:'failed',
 budget:{name:'approved',held_usd:'.1',recorded_charge_usd:null,revision:3}};
const api=async()=>record;let submit,writes=[],html='';
const openForm=(title,description,fields,label,callback)=>{submit=callback;};
const post=async(path,body)=>{writes.push({path,body});return record;};
const confirmation=label=>({label});
const showDetail=(title,label,content)=>{html=content;};
"""
    script += (
        source
        + r"""
(async()=>{
 await reconcileInferenceCharge('request','run-a');assert.equal(writes.length,0);
 await submit({charge_usd:'0.02',evidence_ref:'Reviewed synthetic invoice'});
 assert.deepEqual(writes,[{path:'/v1/inference/requests/request/charge',
  body:{charge_usd:'0.02',evidence_ref:'Reviewed synthetic invoice',expected_revision:3}}]);
 assert.match(html,/Back to comparison:env-report:data-id="run-a"/);
 assert.match(html,/data-run-id="run-a"/);
 console.log('explicit reconciliation and return path verified');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "return path verified" in result.stdout
