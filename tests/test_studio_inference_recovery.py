import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/inference-budget.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const state={epoch:0},elements={};let connectedNow=true;
const $=k=>elements[k] ||= {open:true,close(){this.open=false;stopInferenceRecovery();}};
const connected=()=>connectedNow,timestamp=String,short=String,json=JSON.stringify;
const refreshInference=async()=>{},render=()=>{};
const esc=s=>String(s).replaceAll('&','&amp;').replaceAll('<','&lt;')
 .replaceAll('>','&gt;').replaceAll('"','&quot;');
const button=(label,action,attrs='')=>`<button data-action="${action}" ${attrs}>${label}</button>`;
const kv=rows=>rows.map(row=>row.join(':')).join(';'),rawDetails=()=>'',badge=esc;
let html='',title='',form,reads=[],writes=[],resolveRead,resolveWrite,rejectWrite;
const showDetail=(t,label,content)=>{stopInferenceRecovery();title=t;html=content;};
const openForm=(t,description,fields,label,submit)=>{form={t,description,fields,label,submit};};
let api=path=>{reads.push(path);return new Promise(r=>resolveRead=r);};
const post=(path,body)=>{writes.push({path,body});
 return new Promise((resolve,reject)=>{resolveWrite=resolve;rejectWrite=reject;});};
const record={id:'request-id',endpoint:'model',status:'pending',started_at:'now',
 budget:{name:'budget',held_usd:'0.1',recorded_charge_usd:null,estimated_usd:null}};
const preview={request:record,expected_digest:'a'.repeat(64),runner_state:'inactive',
 can_acknowledge:true,checked_at:'now'};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script],
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_review_is_read_only_guards_active_runner_and_discards_stale_reads():
    run(r"""
(async()=>{
 let read=reviewUnknownInference('request-id','comparison');
 stopInferenceRecovery();html='Another view';resolveRead(preview);await read;
 assert.equal(html,'Another view');
 read=reviewUnknownInference('request-id','comparison');
 resolveRead({...preview,runner_state:'active',can_acknowledge:false});await read;
 assert.match(html,/still active/);assert.ok(!html.includes('Mark outcome unknown'));
 confirmUnknownInference('request-id');assert.equal(form,undefined);
 read=reviewUnknownInference('request-id','comparison');
 resolveRead({...preview,runner_state:'unavailable',can_acknowledge:false});await read;
 assert.match(html,/could not be checked/);assert.ok(!html.includes('Mark outcome unknown'));
 read=reviewUnknownInference('request-id','comparison');
 resolveRead({...preview,runner_state:'untracked'});await read;
 assert.match(html,/missing lock is not proof/);assert.match(html,/Back to comparison/);
 assert.equal(writes.length,0);
 confirmUnknownInference('request-id');
 assert.ok(form.fields.find(f=>f.name==='runner_stopped').required);
 assert.equal(form.fields.find(f=>f.name==='runner_stopped').value,undefined);
 assert.equal(form.fields.find(f=>f.name==='evidence_ref').maxLength,500);
 assert.equal(writes.length,0);
 const write=form.submit({evidence_ref:'incident 123',runner_stopped:true});
 assert.equal(writes.length,1);assert.equal(writes[0].body.expected_digest,preview.expected_digest);
 assert.equal(writes[0].body.runner_stopped,true);
 resolveWrite({...record,status:'unknown',unknown_review:{
  actor:'<img>',at:'now',evidence_ref:'<script>'}});await write;
 assert.equal(title,'Outcome marked unknown');assert.match(html,/funds remain held/);
 assert.match(html,/Back to comparison/);assert.match(html,/Reconcile charge/);
 assert.ok(!html.includes('<img>') && !html.includes('<script>'));
 assert.equal(writes.length,1);assert.equal(reads.length,4);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_lost_acknowledgement_response_checks_saved_state_without_automatic_retry():
    run(r"""
(async()=>{
 let read=reviewUnknownInference('request-id','comparison');resolveRead(preview);await read;
 confirmUnknownInference('request-id');
 const write=form.submit({evidence_ref:'synthetic restart',runner_stopped:true});
 rejectWrite(new Error('<provider-secret>'));await write;
 assert.equal(writes.length,1);assert.equal(title,'Check the saved request');
 assert.match(html,/may already be saved/);assert.match(html,/Check saved request/);
 assert.ok(!html.includes('<provider-secret>'));
 await assert.rejects(form.submit({}),/Check the saved request/);assert.equal(writes.length,1);
 read=reviewUnknownInference('request-id','comparison');resolveRead({...preview,
  request:{...record,status:'unknown',unknown_review:{actor:'operator',at:'now',evidence_ref:'restart'}},
  runner_state:'not_pending',can_acknowledge:false});await read;
 assert.match(html,/already has a recorded outcome/);
 assert.ok(!html.includes('Mark outcome unknown'));
 assert.match(html,/Reconcile charge/);assert.equal(writes.length,1);
 read=reviewUnknownInference('request-id');state.epoch++;html='Disconnected';
 resolveRead(preview);await read;assert.equal(html,'Disconnected');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_disconnect_during_acknowledgement_never_restores_private_request_details():
    run(r"""
(async()=>{
 const read=reviewUnknownInference('request-id');resolveRead(preview);await read;
 confirmUnknownInference('request-id');
 const write=form.submit({evidence_ref:'synthetic restart',runner_stopped:true});
 state.epoch++;connectedNow=false;html='Disconnected';
 resolveWrite({...record,status:'unknown'});await write;
 assert.equal(html,'Disconnected');assert.equal(writes.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_unfinished_comparison_does_not_claim_zero_usage_or_cost():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = (
        r"""
const assert=require('node:assert/strict');
const esc=String,badge=String,short=String,labelStatus=String,timestamp=String;
const button=()=>'',kv=()=>'',rawDetails=()=>'';
"""
        + source
        + r"""
const r={status:'incomplete',summary:[{completed_cases:0,planned_cases:1,
 model:'baseline',passed:0,coverage_gaps:0}],plan:{cases_per_model:1,
 spec:{models:['baseline']},maximum_model_requests:2,evidence_kind:'synthetic'},
 responses_received:0,request_accounting:{pending:1},cases:[{model:'baseline',task_id:'task',
 status:'pending',tokens:0,usage_complete:true,estimated_token_cost_usd:0}]};
const pending=environmentReportContent(r);
assert.match(pending,/<td>pending<\/td><td>Unknown<\/td><td>Unknown<\/td>/);
assert.ok(!pending.includes('older run'));
r.cases[0].status='completed';const completed=environmentReportContent(r);
assert.match(completed,/<td>completed<\/td><td>0<\/td><td>\$0<\/td>/);
"""
    )
    result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
