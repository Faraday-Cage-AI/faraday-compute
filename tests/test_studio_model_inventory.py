"""Exercise shipped model UI against stale reads, incomplete pages and expired serving."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/model-inventory.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const state={epoch:1,page:'models',workspace:{},modelInventory:newModelInventory(),
 selected:null,inference:{pending:false},managed:{catalog:{available:true}}};
let online=true,managedOpening=0,reads=[],writes=[],responder,opened=[],navigated=[],selectedModel;
const elements={},$=s=>elements[s]||={innerHTML:'',setAttribute(){},contains(){return false}};
const document={addEventListener(){},querySelector(){return null}};
const timers=new Map();let counter=0;
const setTimeout=fn=>{timers.set(++counter,fn);return counter;};
const clearTimeout=id=>timers.delete(id);
const connected=()=>online;
const api=async(path,options={})=>{
 (options.method==='POST'?writes:reads).push(path);return responder(path);
};
const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const timestamp=String,date=String,labelStatus=String,managedMethods={sft:'SFT'};
const badge=(v,k)=>`<b class="${k}">${esc(v)}</b>`;
const button=(text,action,attrs='')=>`<button data-action="${action}" ${attrs}>${text}</button>`;
const empty=(title,body)=>title+' '+body;
const kv=entries=>entries.map(([k,v])=>k+': '+v).join(' ');
const showDetail=(...args)=>opened.push(args);
const refreshInference=async()=>{};
const resetInferenceConversation=model=>selectedModel=model;
const navigate=page=>navigated.push(page);
const model=(id='a')=>({id:id.repeat(32),name:'owned-'+id,base_model:'tiny',method:'sft',
 kind:'causal-lm',source:{name:'approved-records',evidence_kind:'synthetic'},training:{steps:80},
 access:{allowed:true},serving:{available:false,state:'not_serving',model:'managed-'+id.repeat(32)},
 evaluation:{passed:4,total:4,gate_passed:true},model_sha256:'b'.repeat(64),
 artifact_sha256:'c'.repeat(64),updated_at:'2026-12-09',checked_at:'2026-12-09'});
const page=(items,query='',next_cursor=null)=>
 ({items,query,next_cursor,errors:[],checked_at:'now'});
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_server_search_paginates_and_late_replies_cannot_replace_current_query():
    run(r"""
(async()=>{
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const initial=refreshModelInventory();
 searchModelInventory('older %_');
 resolve(page([model()]));await initial;
 assert.deepEqual(state.modelInventory.items,[]);
 responder=async path=>{
  assert.match(path,/query=older%20%25_/);
  return page([model('b')],'older %_',80);
 };
 await refreshModelInventory();assert.equal(state.modelInventory.items[0].id,'b'.repeat(32));
 responder=async path=>{assert.match(path,/before=80/);return page([model('c')],'older %_');};
 await refreshModelInventory(true);
 assert.equal(state.modelInventory.items.length,2);
 assert.equal(state.modelInventory.next_cursor,null);
 responder=()=>new Promise(r=>resolve=r);
 const delayed=refreshModelInventory();state.epoch++;state.modelInventory=newModelInventory();
 resolve(page([model('d')],'older %_'));await delayed;
 assert.deepEqual(state.modelInventory.items,[]);assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_failed_reads_keep_snapshot_and_never_claim_an_empty_or_complete_inventory():
    run(r"""
(async()=>{
 responder=async()=>page([model()]);await refreshModelInventory();
 responder=async()=>{throw Error('private server path')};await refreshModelInventory();
 assert.equal(state.modelInventory.items.length,1);
 assert.match(modelInventoryStatus(),/last saved list/);
 assert.doesNotMatch(modelInventoryStatus(),/private server path/);
 responder=async()=>({items:[]});await refreshModelInventory();
 assert.equal(state.modelInventory.items.length,1);
 responder=async()=>({...page([], '', 10),errors:[{id:'corrupt'}]});
 await refreshModelInventory();assert.match(modelInventoryTable(),/could not be loaded completely/);
 assert.match(modelInventoryStatus(),/could not be verified/);
 assert.match(modelInventoryFooter(),/Load more/);
 assert.doesNotMatch(modelInventoryTable(),/No trained models/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_model_details_escape_content_and_inference_rechecks_availability_without_sending():
    run(r"""
(async()=>{
 const m=model();m.name='<img src=x onerror=alert(1)>';m.base_model='"<script>';
 state.modelInventory.items=[m];state.modelInventory.loaded=true;
 const html=modelInventoryTable();assert.doesNotMatch(html,/<img|<script>/);
 assert.match(html,/Synthetic data/);assert.match(html,/Not serving/);
 responder=async()=>m;await inspectOwnedModel(m.id);
 assert.match(opened[0][2],/Model files/);assert.doesNotMatch(opened[0][2],/Try model/);
 await assert.rejects(modelInventoryAction('owned-inference',{dataset:{id:m.id}}),/not available/);
 assert.deepEqual(navigated,[]);
 responder=async()=>({...m,serving:{...m.serving,available:true,state:'serving'}});
 await modelInventoryAction('owned-inference',{dataset:{id:m.id}});
 assert.deepEqual(navigated,['inference']);assert.equal(selectedModel,m.serving.model);
 assert.equal(state.inference.stream,false);assert.equal(writes.length,0);
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const delayed=inspectOwnedModel(m.id);managedOpening++;resolve(m);await delayed;
 assert.equal(opened.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_models_prioritize_existing_sessions_and_require_review_for_a_cold_start():
    run(r"""
state.managed.catalog.execution="aws-sagemaker";
const a=model('a'), b=model('b'), c=model('c');
a.phase="stopped";a.original_startup_ms=263991;
b.phase="stopped";b.serving_session='d'.repeat(32);b.serving.session_phase='candidate';
c.phase="stopped";c.serving_session='e'.repeat(32);
Object.assign(c.serving,{available:true,state:"serving",requests_remaining:21,
  hourly_usd:"1.515",idle_expires_at:Math.floor(Date.now()/1000)+30,
  expires_at:Math.floor(Date.now()/1000)+90});
state.modelInventory.items=[a,b,c];
const html=modelInventoryTable();
assert.ok(html.indexOf("owned-c")<html.indexOf("owned-b") &&
          html.indexOf("owned-b")<html.indexOf("owned-a"));
assert.match(html,/21 left/);assert.match(html,/Starting GPU/);
assert.ok(html.includes('$0.025/min'));assert.match(html,/idle stop in/);
assert.equal(sessionRank({...c,serving:{...c.serving,idle_expires_at:1}}),1);
assert.match(html,/First startup · 264s/);
assert.equal((html.match(/Start inference/g)||[]).length,1);
assert.equal((html.match(/Try model/g)||[]).length,1);
assert.equal(writes.length,0);
c.serving.expires_at=1;
assert.doesNotMatch(modelInventoryTable(),/Try model/);
a.access.allowed=false;
assert.doesNotMatch(modelInventoryTable(),/Start inference/);
""")


def test_visible_session_refresh_keeps_pages_and_stops_when_hidden_or_finished():
    run(r"""
(async()=>{
 const m=model(), n=model('b');
 m.serving.session_id='c'.repeat(32);
 m.serving.session_phase='candidate';
 const s=state.modelInventory;
 responder=async()=>page([n,m],'',17);
 await refreshModelInventory();
 assert.match(modelInventoryTable(),/Starting GPU/);
 const tick=async()=>{
   const f=timers.get(modelSessionTimer);timers.delete(modelSessionTimer);await f();
 };
 document.hidden=true;
 await tick();
 assert.equal(reads.length,1);assert.equal(timers.size,0);
 document.hidden=false;watchModelSessions();
 responder=async path=>{
   assert.equal(path,'/v1/trained-models/'+m.id);
   return {...m,serving:{...m.serving,session_phase:'serving',available:true,requests_remaining:3}};
 };
 await tick();
 assert.match(modelInventoryTable(),/Try model/);
 assert.match(modelInventoryTable(),/3 left/);
 assert.equal(s.next_cursor,17);assert.equal(s.items.length,2);
 assert.equal(s.items[0],n);
 responder=async()=>{throw Error('internal')};
 await tick();assert.match(modelInventoryStatus(),/interrupted/);
 responder=async()=>model();
 await tick();assert.equal(timers.size,0);
 assert.equal(modelInventoryStatus(),'');assert.doesNotMatch(modelInventoryTable(),/Try model/);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_model_session_reply_cannot_replace_a_newer_list():
    run(r"""
(async()=>{
 const m=model();m.serving.session_id='b'.repeat(32);
 responder=async()=>page([m]);await refreshModelInventory();
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const pending=timers.get(modelSessionTimer)();
 responder=async()=>page([model('c')]);await refreshModelInventory();
 resolve(m);await pending;
 assert.equal(state.modelInventory.items[0].id,'c'.repeat(32));
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_batch_form_limits_and_receipts_are_bound_to_one_session():
    run(r"""
const m=model();
const id="b".repeat(32);
Object.assign(m.serving,{available:true,state:"serving",session_id:id,model:"managed-"+id,
 max_batch_size:4,in_flight:0,requests_remaining:8,max_output_tokens:96});
assert.match(modelSessionAction(m),/Run batch/);
assert.deepEqual(batchPrompts("  a  \r\n\nb\n"),["  a  ","b"]);
const items=[{id:"one"},{id:"two"}];
const result={model:m.serving.model,items:items.map(({id})=>({id,model:m.serving.model,
 choices:[{message:{content:"<private>"},finish_reason:"length"}]}))};
const html=batchReply(result,m.serving,items);
assert.doesNotMatch(html,/<private>/);assert.match(html,/Output limit/);
assert.ok(html.includes("two"));
assert.throws(()=>batchReply(result,m.serving,items.reverse()),/Unmatched/);
m.serving.in_flight=1;
assert.doesNotMatch(modelSessionAction(m),/Run batch/);
m.serving.in_flight=0;m.serving.max_batch_size=1;
assert.doesNotMatch(modelSessionAction(m),/Run batch/);
m.serving.max_batch_size=4;m.access.allowed=false;
assert.doesNotMatch(modelSessionAction(m),/Run batch/);
""")
