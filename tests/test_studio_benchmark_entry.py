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
