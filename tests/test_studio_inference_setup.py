"""Exercise save/recovery state and copied commands from the shipped browser code."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/inference-setup.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const config={name:'orders',provider:'custom',base_url:'https://model.example/v1',
 model:'orders-v1',model_revision:'v1',api_key_env:'MODEL_KEY',
 data_policy_ref:'Synthetic only',temperature:null,trace:null,budget:null,
 limits:{max_requests:2,max_concurrency:1,max_input_chars:1000,
 max_output_tokens:64,timeout_seconds:30}};
const record={id:'2ab13cd2-18c8-41f4-9b46-ecfe65a9ea33',digest:'a'.repeat(64),
 status:'draft',config,revision:1};
const state={epoch:1,inference:{},endpoints:[]};
let view,calls=[],mode='success',clipboard='',form,edited=0;
const crypto={randomUUID:()=>record.id},esc=v=>String(v).replaceAll('<','&lt;');
const kv=JSON.stringify,badge=String,date=String,timestamp=String,budgetMoney=String;
const inferenceCaptureDetails=()=>'<p>Recording off</p>',rawDetails=()=>'';
const button=(label,action)=>`<button data-action="${action}">${label}</button>`;
const showDetail=(title,label,html)=>{view={title,label,html};};
const openForm=(...args)=>{form=args;};
const $=()=>({close(){}}),notify=()=>{},inferenceSetup=()=>{edited++;};
const navigator={clipboard:{writeText:async value=>clipboard=value}};
const api=async(path,options)=>{calls.push({path,options});
 if(mode==='lost')throw new Error('disconnected');
 if(mode==='invalid')throw Object.assign(new Error('Fix the configuration'),{status:422});
 if(mode==='not-found')throw Object.assign(new Error('missing'),{status:404});
 if(mode==='disconnect'){state.epoch++;throw new Error('disconnected');}
 return record;};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_save_is_explicit_and_lost_response_retries_same_identifier_and_body():
    run(r"""
(async()=>{
 reviewInferenceSetup(config);assert.equal(calls.length,0);
 mode='lost';await saveInferenceSetup();
 const first=calls[0];assert.equal(first.options.method,'POST');
 assert.deepEqual(JSON.parse(first.options.body),{id:record.id,config});
 assert.match(view.html,/Check save/);assert.ok(!view.html.includes('Edit choices'));
 mode='not-found';await inferenceSavedAction('inference-saved-check',{});
 assert.equal(calls[1].path,'/v1/inference/setups/'+record.id);
 assert.match(view.html,/No saved record/);
 mode='success';await saveInferenceSetup();assert.deepEqual(calls[2],first);
 assert.equal(state.inference.setupSave,null);assert.match(view.html,/Awaiting host approval/);
 assert.ok(calls.every(call=>!call.path.includes('/apply')&&!call.path.includes('/completions')));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_edit_pins_original_digest_and_invalid_input_stays_editable():
    run(r"""
(async()=>{
 state.inference.setupEditing=record;
 reviewInferenceSetup({...config,model_revision:'v2'});
 mode='invalid';await saveInferenceSetup();
 assert.equal(calls[0].options.method,'PATCH');
 assert.equal(JSON.parse(calls[0].options.body).expected_digest,record.digest);
 assert.match(view.html,/Fix the configuration/);assert.match(view.html,/Edit choices/);
 mode='success';await saveInferenceSetup();assert.equal(state.inference.setupSave,null);
 reviewInferenceSetup(config);mode='disconnect';const before=view;
 await saveInferenceSetup();assert.equal(view,before);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_registered_and_withdrawn_states_do_not_offer_another_approval():
    run(r"""
showSavedInferenceSetup({...record,status:'registered'});
assert.match(view.html,/Use this endpoint/);assert.ok(!view.html.includes('--approve'));
assert.ok(!view.html.includes('Withdraw setup'));
showSavedInferenceSetup({...record,status:'withdrawn'});
assert.match(view.html,/old approval command will fail/);
assert.ok(!view.html.includes('--approve'));
showSavedInferenceSetup(record);assert.match(view.html,/--expected-digest/);
const commands=inferenceSetupCommands(record);
assert.equal(commands.approve,commands.preview+' --approve');
for(const code of Object.values(commands))
 require('node:child_process').execFileSync('/bin/sh',['-n'],{input:code});
assert.throws(()=>inferenceSetupCommands({...record,digest:'$(touch /tmp/oops)'}));
""")


def test_resume_restores_fields_but_preserves_imported_content_policy_in_json_editor():
    run(r"""
editInferenceSetup(record);assert.equal(edited,1);
assert.equal(state.inference.setupDraft.sampling,'default');
assert.equal(state.inference.setupDraft['limits.max_output_tokens'],64);
const imported={...record,config:{...config,trace:{consent:{fields:['input'],retention_days:7}}}};
editInferenceSetup(imported);assert.equal(edited,1);
assert.deepEqual(form[2][0].value,imported.config);
const aws={...config,aws:{account_id:'123456789012',region:'us-east-1',
 private_route:{vpc_id:'vpc-12345678',endpoint_id:'vpce-12345678',policy_sha256:'b'.repeat(64)}}};
const fields=inferenceSetupFields(aws);
assert.equal(fields.auth_mode,'iam');assert.equal(fields.network_mode,'private');
assert.equal(fields['aws.private_route.policy_sha256'],'b'.repeat(64));
""")


def test_converse_profile_review_and_edit_preserve_all_destinations():
    run(r"""
const profile={identifier:'us.anthropic.claude-sonnet-4-6',
 destination_regions:['us-east-1','us-east-2','us-west-2'],reviewed_sha256:'c'.repeat(64)};
const aws={...config,aws:{account_id:'123456789012',region:'us-east-1',
 bedrock_api:'converse',inference_profile:profile}};
const fields=inferenceSetupFields(aws);
assert.equal(fields.aws_routing,'profile');
assert.equal(fields['aws.bedrock_api'],'converse');
assert.equal(fields['aws.inference_profile.identifier'],profile.identifier);
assert.equal(fields['aws.inference_profile.destination_regions'],'us-east-1, us-east-2, us-west-2');
assert.equal(fields['aws.inference_profile.reviewed_sha256'],'c'.repeat(64));
const summary=inferenceSetupSummary(aws);
assert.match(summary,/Processing regions/);
assert.match(summary,/us-west-2/);
""")
