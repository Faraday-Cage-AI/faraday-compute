"""Model selection survives task selection; no paid work occurs before review."""

import subprocess
from pathlib import Path


def test_benchmark_entry_preserves_model_and_uses_compatible_protocol():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = (
        r"""
const assert=require('node:assert/strict');
const state={endpoints:[{config:{name:'ours',model:'qwen',provider:'custom',tool_calling:'native'}},
 {config:{name:'claude',model:'claude',provider:'anthropic',tool_calling:'disabled'}}],
 environments:{items:[{id:'ready',name:'Tasks',counts:{dev:3,test:4},evidence_kind:'synthetic',source_eligibility:{usable:true}}]}};
let html='',fields,submit,writes=0,change,checked=['ours'];
const form={elements:{protocol:{value:''}},addEventListener:(event,fn)=>change=fn,
 querySelectorAll:()=>checked.map(value=>({value}))};
const $=()=>form, esc=String, icon=()=>'';
const button=(text,action,attrs='')=>`[${action}:${text}:${attrs}]`;
const showDetail=(title,label,body)=>html=body;
const openForm=(title,description,f,button,callback)=>{fields=f;submit=callback;
 form.elements.protocol.value=f.find(x=>x.name==='protocol').value;};
const post=async(url,body)=>{writes++;return {url,spec:body};};
"""
        + source
        + r"""
(async()=>{
 startModelComparison('ours');
 assert.deepEqual(fields.find(f=>f.name==='models').value,['ours']);
 assert.equal(form.elements.protocol.value,'native_tools');
 checked=['ours','claude'];change({target:{name:'models'}});
 assert.equal(form.elements.protocol.value,'json_actions');assert.equal(writes,0);
 assert.equal(fields.find(f=>f.name==='split').value,'dev');
 assert.equal(fields.find(f=>f.name==='protocol').advanced,true);
 state.environments.items.push({id:'blocked',name:'Blocked',source_eligibility:{usable:false}});
 state.environments.items.push({id:'second',name:'Second',counts:{dev:2,test:2},evidence_kind:'synthetic'});
 startModelComparison('ours');assert.match(html,/data-model="ours"/);assert.doesNotMatch(html,/Blocked/);
 assert.throws(()=>startModelComparison('missing'),/no longer registered/);
 state.endpoints=[];startModelComparison();assert.match(html,/inference-setup/);assert.equal(writes,0);
 state.endpoints=[{config:{name:'ours'}}];state.environments.items=[];
 startModelComparison();assert.match(html,/env-example/);assert.match(html,/env-import/);
 assert.equal(writes,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_personal_keys_stay_out_of_preview_and_are_cleared_together():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = (
        r"""
const assert = require("node:assert/strict");
const state={endpoints:["openai","anthropic"].map(provider=>({
  credential_configured:false,config:{name:provider,provider,model:"fixture"}
}))};
const html={}, esc=String, inferenceKeyProvider=e=>e.config.provider;
const form={addEventListener:()=>{}};
const $=s=>s==="#action-form"?form:html[s];
let submit,plan;
const openForm=(_title,_desc,_fields,_action,callback)=>submit=callback;
const post=async(url,body)=>{
  assert.ok(!JSON.stringify(body).includes("one-use"));
  return {spec:body};
};
"""
        + source
        + r"""
(async()=>{
 globalThis.isSecureContext=true;
 showEnvironmentPreview=(id,p)=>plan=p;
 compareEnvironment("review");
 await submit({models:["openai","anthropic"]});
 assert.deepEqual(plan.spec.personal_providers,["openai","anthropic"]);
 const markup=comparisonKeyFields(plan);
 assert.match(markup,/OpenAI API key/);assert.match(markup,/Anthropic API key/);
 assert.equal(markup.match(/type="password"/g).length,2);
 const preview={runId:"test-id",plan};
 const a=html["#comparison-openai-key"]={value:"one-use-1",focus(){}};
 const b=html["#comparison-anthropic-key"]={value:"",focus(){}};
 assert.throws(()=>comparisonHeaders(preview),/Anthropic/);
 assert.equal(a.value,"one-use-1");
 b.value="one-use-2";
 globalThis.isSecureContext=false;
 assert.throws(()=>comparisonHeaders(preview),/secure/);
 globalThis.isSecureContext=true;
 assert.deepEqual(comparisonHeaders(preview),{"Idempotency-Key":"test-id",
   "X-Faraday-OpenAI-Key":"one-use-1","X-Faraday-Anthropic-Key":"one-use-2"});
 assert.equal(a.value+b.value,"");assert.ok(a.disabled && b.disabled);
 assert.ok(!JSON.stringify(preview).includes("one-use"));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
