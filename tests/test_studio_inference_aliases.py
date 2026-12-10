"""Execute shipped browser actions: review, uncertain writes and pinned dispatch."""

import subprocess
from pathlib import Path


def run(script):
    root = Path("src/faraday_compute/studio")
    source = (root / "inference-aliases.js").read_text() + (root / "inference.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const document={addEventListener(){}};
const target={config:{name:'v1',model:'weights-v1',model_revision:'one',base_url:'https://model.example/v1',
 data_policy_ref:'Synthetic <policy>',limits:{max_input_chars:1000,max_output_tokens:64,
 timeout_seconds:10,max_concurrency:2}},
 digest:'a'.repeat(64),enabled:true,credential_configured:true,requests_remaining:10,pending:0,
 budget:{config:{name:'budget'},digest:'b'.repeat(64),available_usd:'1',enabled:true,can_dispatch:true}};
const record={name:'orders',endpoint:'v1',revision:1,digest:'c'.repeat(64),
 endpoint_digest:target.digest,budget_digest:target.budget.digest,enabled:true,target,
 blocker:null,reason:'Synthetic <review>',actor:'operator',at:'today'};
const state={epoch:1,page:'inference',inference:{},endpoints:[target],inferenceRequests:[],
 inferenceAliases:{items:[record],errors:[],next_cursor:null}};
let view,form,calls=[],mode='ok';
const esc=v=>String(v).replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const kv=JSON.stringify,badge=String,timestamp=String,budgetMoney=String;
const inferenceSetupSummary=()=>'';
const button=(label,action)=>`<button data-action="${action}">${label}</button>`;
const showDetail=(title,label,html)=>{view={title,label,html};},openForm=(...args)=>{form=args;};
const slugField=(name,label)=>({name,label}),$=()=>({close(){},focus(){}});
const requireConnection=()=>true,notify=()=>{},render=()=>{},cancelInferencePaint=()=>{};
const refreshTraceData=async()=>{},crypto={randomUUID:()=> '0e52fef2-66e4-473a-a9b9-120d76f1ce86'};
const api=async(path,options)=>{calls.push({path,options});
 if(path==='/v1/chat/completions')
   throw Object.assign(new Error('Refresh the model name'),{status:409});
 if(path==='/v1/inference/endpoints')return [target];
 if(path==='/v1/inference/requests')return [];
 if(path.startsWith('/v1/inference/aliases?')||path==='/v1/inference/aliases')
   return {items:[record],errors:[],next_cursor:null};
 return record;};
const post=async(path,body)=>{calls.push({path,body});
 if(mode==='lost')throw new Error('Connection lost');
 if(mode==='disconnect')state.epoch++;
 return {...record,revision:2,digest:'d'.repeat(64)};};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\nstate.inference=newInferenceState();\n" + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_selection_requires_review_and_apply_pins_both_target_and_previous_version():
    run(r"""
(async()=>{
 await editInferenceAlias(record);
 await form[4]({endpoint:'v1',reason:'Reviewed <release>'});
 assert.equal(calls.filter(c=>c.body).length,0);
 assert.equal(state.inference.aliasDraft.body.expected_digest,record.digest);
 assert.equal(state.inference.aliasDraft.body.endpoint_digest,target.digest);
 assert.equal(state.inference.aliasDraft.body.budget_digest,target.budget.digest);
 assert.match(view.html,/Apply change/);assert.match(view.html,/&lt;release&gt;/);
 assert.ok(!view.html.includes('<release>'));
 await saveInferenceAlias();
 const saved=calls.filter(c=>c.body);assert.equal(saved.length,1);
 assert.equal(saved[0].path,'/v1/inference/aliases/orders/promote');
 assert.equal(state.inference.aliasDraft,null);
 assert.equal(state.inference.aliasRecord.revision,2);
 assert.ok(!calls.some(c=>c.path.includes('completions')||c.path.includes('/apply')));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_lost_response_requires_reading_current_version_and_disconnect_drops_result():
    run(r"""
(async()=>{
 const draft={name:'orders',action:'create',body:{name:'orders'},target};
 reviewInferenceAlias(draft);mode='lost';await saveInferenceAlias();
 assert.match(view.html,/Check current version/);assert.ok(!view.html.includes('Apply change'));
 assert.equal(state.inference.aliasDraft,null);
 await saveInferenceAlias();assert.equal(calls.filter(c=>c.body).length,1);
 mode='disconnect';reviewInferenceAlias(draft);await saveInferenceAlias();
 assert.equal(state.inference.aliasRecord,null);assert.equal(state.epoch,2);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_real_send_uses_alias_and_reviewed_digest_without_retrying_stale_target():
    run(r"""
(async()=>{
 state.inference.model='orders';state.inference.draft='synthetic prompt';
 state.inference.stream=false;
 assert.equal(inferenceEndpoint().config.name,'v1');assert.equal(inferenceBlocked(inferenceEndpoint()),'');
 await sendInference({preventDefault(){}});
 const sent=calls.filter(c=>c.path==='/v1/chat/completions');assert.equal(sent.length,1);
 assert.equal(JSON.parse(sent[0].options.body).model,'orders');
 assert.equal(sent[0].options.headers['X-Faraday-Alias-Digest'],record.digest);
 assert.match(state.inference.error,/Refresh/);
 assert.equal(state.inference.draft,'synthetic prompt');
 assert.deepEqual(state.inference.messages,[]);
 record.blocker='Paused';assert.equal(inferenceBlocked(inferenceEndpoint()),'Paused');
 await sendInference({preventDefault(){}});
 assert.equal(calls.filter(c=>c.path==='/v1/chat/completions').length,1);
 assert.match(inferenceModelOptions(),/orders · Unavailable/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
