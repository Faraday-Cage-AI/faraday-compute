"""Exercise the shipped grant preview, one-time secret handling and copied commands."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/inference-code.js").read_text()
    source += Path("src/faraday_compute/studio/inference-access.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const endpoint={config:{name:'orders',model:'model',model_revision:'rev',base_url:'https://model.example/v1',data_policy_ref:'Approved'},
 digest:'a'.repeat(64),enabled:true,budget:{digest:'b'.repeat(64),can_dispatch:true,config:{name:'shared',project:'factory',reserve_per_request_usd:'0.01'}}};
const state={page:'inference',endpoints:[endpoint],selected:null};
const location={origin:'https://studio.example'},crypto={randomUUID:()=> 'request-uuid'};
let form,view,calls=[],clipboard='',secret={value:''},setup={outerHTML:''};
const openForm=(title,description,fields,label,submit)=>{
 form={title,description,fields,label,submit};};
const showDetail=(title,label,html)=>{view={title,label,html};};
const inferenceEndpoint=()=>endpoint,slugField=(name,label,value)=>({name,label,value});
const esc=String,button=(label,action)=>`<button data-action="${action}">${label}</button>`;
const inferenceCaptureDetails=()=>'<p>Recording off</p>',budgetMoney=v=>'$'+v,kv=JSON.stringify;
const badge=String,date=String,timestamp=String,rawDetails=()=>'',notify=()=>{};
const $=selector=>selector==='#inference-key-secret'?secret:setup;
const navigator={clipboard:{writeText:async value=>clipboard=value}};
const record={id:'app-id',name:'orders-service',models:[{endpoint:'orders'}],max_usd:'1.00',
 max_requests:20,max_output_tokens:8,expires_at:'future'};
const api=async(path,options)=>{calls.push({path,options});
 return path.endsWith('/members') ? record : {...record,token:'one-time-secret'};};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_grant_preview_pins_the_chosen_model_and_budget_without_issuing_access():
    run(r"""
(async()=>{
 newInferenceApplication();assert.equal(form.label,'Review access');
 const values={name:'orders-service',project:'factory',models:['orders'],max_usd:'0.025000',
 approval_ref:'Approved fixture',max_requests:2,requests_per_minute:1,max_concurrency:1,
 max_input_chars:128,max_output_tokens:8,expires_in_hours:1};
 await form.submit(values);assert.equal(calls.length,0);
 assert.equal(state.selected.body.max_usd,'0.025000');
 assert.equal(state.selected.body.request_id,'request-uuid');
 assert.deepEqual(state.selected.body.models,[{endpoint:'orders',digest:'a'.repeat(64),budget_digest:'b'.repeat(64)}]);
 assert.equal(view.title,'Review application access');
 assert.match(view.html,/https:\/\/model.example\/v1/);assert.match(view.html,/Recording off/);
 await assert.rejects(form.submit({...values,models:[]}),/Choose between/);
 await assert.rejects(form.submit({...values,project:'other'}),/belongs to this project/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_teammate_access_reviews_destination_and_never_displays_a_bearer_token():
    run(r"""
(async()=>{
 await inferenceAccessAction('inference-access-member',{});
 assert.ok(form.fields.some(f=>f.name==='member_email'&&f.required));
 record.member_email='person@example.com';
 await form.submit({name:'orders-chat',project:'factory',models:['orders'],max_usd:'0.03',
  member_email:record.member_email,max_requests:3,approval_ref:'approved synthetic use'});
 assert.equal(calls.length,0);
 assert.ok(view.html.includes(record.member_email));
 assert.ok(view.html.includes('https://model.example/v1'));
 await inferenceAccessAction('inference-access-issue',{});
 assert.equal(calls[0].path,'/v1/inference/credentials/members');
 assert.ok(view.html.includes('https://studio.example/studio/'));
 assert.equal(secret.value,'');
 assert.ok(!view.html.includes('FARADAY_INFERENCE_TOKEN'));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_issued_secret_is_not_saved_in_state_or_generated_commands():
    run(r"""
(async()=>{
 state.selected={type:'inference-access-preview',body:{request_id:'request-uuid'}};
 await inferenceAccessAction('inference-access-issue',{});
 assert.equal(calls.length,1);assert.equal(calls[0].options.method,'POST');
 assert.equal(secret.value,'one-time-secret');
 assert.ok(!JSON.stringify(state).includes('one-time-secret'));
 assert.ok(!JSON.stringify(view).includes('one-time-secret'));
 await inferenceAccessAction('inference-access-issue',{});assert.equal(calls.length,1);
 await inferenceAccessAction('inference-access-headers',{});
 assert.equal(secret.value,'one-time-secret');assert.ok(state.selected.access);
 await inferenceAccessAction('inference-access-copy',{dataset:{code:'check'}});
 assert.match(clipboard,/CF_ACCESS_CLIENT_SECRET/);
 assert.ok(!clipboard.includes('one-time-secret'));
 await inferenceAccessAction('inference-access-copy-secret',{});
 assert.equal(clipboard,'one-time-secret');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_generated_setup_uses_scoped_credentials_explicit_requests_and_no_implicit_proxy():
    run(r"""
const code=inferenceApplicationCode(record);
assert.ok(code.check.includes('/v1/inference/credentials/self'));
assert.ok(!code.check.includes('/chat/completions'));
assert.deepEqual(JSON.parse(code.body),{model:'orders',
 messages:[{role:'user',content:'Replace with your approved request.'}],max_tokens:8});
for(const name of ['check','call','status']) {
 assert.match(code[name],/FARADAY_INFERENCE_TOKEN/);
 assert.match(code[name],/--retry 0/);assert.match(code[name],/--noproxy '\*'/);
 assert.ok(!code[name].includes('FARADAY_API_TOKEN'));
 assert.ok(!code[name].includes('--location'));assert.ok(!code[name].includes('--insecure'));
 require('node:child_process').execFileSync('/bin/sh',['-n'],{input:code[name]});
}
assert.match(code.call,/Idempotency-Key/);assert.match(code.status,/REQUEST_ID/);
assert.ok(code.call.includes("X-Faraday-Queue-Seconds: 15"));
assert.ok(code.python.includes('"X-Faraday-Queue-Seconds": "15"'));
assert.ok(!code.check.includes("X-Faraday-Queue") && !code.status.includes("X-Faraday-Queue"));
assert.ok(!code.call.includes('CF_ACCESS_CLIENT_SECRET'));
endpoint.config.limits={max_output_tokens:3};
assert.equal(JSON.parse(inferenceApplicationCode(record).body).max_tokens,3);
location.origin='http://127.0.0.1:8080';assert.ok(inferenceApplicationCode(record).check);
assert.throws(()=>inferenceApplicationCode(record,true),/require HTTPS/);
location.origin='http://remote.example';
assert.throws(()=>inferenceApplicationCode(record),/HTTPS instance/);
""")
