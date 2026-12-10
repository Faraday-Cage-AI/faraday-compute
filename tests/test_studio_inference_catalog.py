"""The catalog only selects a model; browsing and code examples never dispatch it."""

import subprocess
from pathlib import Path


def run(script):
    folder = Path("src/faraday_compute/studio")
    source = (folder / "inference.js").read_text()
    source += (folder / "inference-catalog.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const document={addEventListener(){}},render=()=>{},refreshTraceData=async()=>{};
const $=()=>({focus(){},innerHTML:''});
const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const button=(label,action,attrs='')=>`<button data-action="${action}" ${attrs}>${label}</button>`;
const badge=esc,icon=()=>'',empty=(title,text)=>title+' '+text,budgetMoney=v=>`$${v}`;
let detail=null,online=true,calls=[];
const connected=()=>online,showDetail=(title,label,html)=>detail={title,html};
const endpoint={config:{name:'orders-v1',model:'base-model',provider:'custom'},enabled:true,
 credential_configured:true,requests_remaining:10,budget:{enabled:true,can_dispatch:true,
 config:{reserve_per_request_usd:'0.10'}}};
const alias={name:'orders',endpoint:'orders-v1',target:endpoint,enabled:true,revision:2};
const state={epoch:1,page:'inference',inference:newInferenceState(),endpoints:[endpoint],
 inferenceAliases:{items:[alias],errors:[]},inferenceRequests:[]};
let responder=async path=>path==='/v1/inference/endpoints'?[endpoint]:
 path==='/v1/inference/aliases'?{items:[alias],errors:[]}:[];
const api=async(path,options={})=>{
 assert.equal(options.method,undefined,'Catalog must not mutate or call models');
 assert.notEqual(path,'/v1/chat/completions');calls.push(path);return responder(path);
};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_selecting_alias_preserves_its_public_name_and_never_dispatches():
    run(r"""
(async()=>{
 assert.match(inferenceCatalogCards(),/Not set/);
 assert.equal(calls.length,0);
 await inferenceCatalogAction('inference-catalog-code',{dataset:{name:'orders'}});
 assert.equal(state.inference.model,'orders');
 assert.equal(state.inference.view,'models');
 assert.equal(state.inference.stream,false);
 assert.match(detail.html,/inference ask orders --input-file/);
 assert.equal(calls.length,3);
 state.inference.draft='Keep this unfinished prompt';
 await inferenceCatalogAction('inference-catalog-chat',{dataset:{name:'orders'}});
 assert.equal(state.inference.view,'playground');
 assert.equal(state.inference.draft,'Keep this unfinished prompt');
 state.inference.pending=true;
 await inferenceCatalogAction('inference-view',{dataset:{view:'models'}});
 assert.equal(state.inference.pending,true);
 await assert.rejects(inferenceCatalogAction('inference-catalog-chat',
  {dataset:{name:'orders-v1'}}),/Finish the current request/);
 assert.equal(calls.length,6);
 assert.equal(state.inference.model,'orders');
 state.inference.pending=false;
 state.inference.catalogQuery='NO MATCH';
 assert.match(inferenceCatalogCards(),/No matching models/);
 alias.name='<img onerror="bad">';state.inference.catalogQuery='';
 assert.ok(!inferenceCatalogCards().includes('<img'));
 assert.equal(inferenceCatalogState({...alias,alias:{...alias,enabled:false},endpoint}),'Paused');
 assert.equal(inferenceCatalogState({endpoint:{...endpoint,credential_configured:false}}),
  'Needs attention');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_stale_selection_cannot_replace_newer_choices_or_a_disconnected_session():
    run(r"""
(async()=>{
 let releases=[];
 responder=path=>new Promise(resolve=>releases.push(()=>resolve(
  path==='/v1/inference/endpoints'?[endpoint]:path==='/v1/inference/aliases'?{items:[alias],errors:[]}:[])));
 const first=inferenceCatalogAction('inference-catalog-chat',{dataset:{name:'orders'}});
 await inferenceCatalogAction('inference-view',{dataset:{view:'playground'}});
 releases.splice(0).forEach(f=>f());await first;
 assert.equal(state.inference.model,'');
 const second=inferenceCatalogAction('inference-catalog-code',{dataset:{name:'orders'}});
 state.epoch++;online=false;state.inference=newInferenceState();
 releases.splice(0).forEach(f=>f());await second;
 assert.equal(state.inference.model,'');assert.equal(detail,null);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
