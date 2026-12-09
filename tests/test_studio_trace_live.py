"""Exercise the shipped inbox reader and live-update lifecycle in Node."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/traces.js").read_text()
    live = Path("src/faraday_compute/studio/trace-live.js")
    if live.exists():
        source += live.read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const state={epoch:0,page:'traces',token:'synthetic-token',session:null,workspace:{tenant:'demo'},
 traces:{items:[],next_cursor:null},traceCredentials:{items:[]},traceLive:null,filter:''};
let sequence=0,rendered=0,dialogOpen=false,disconnected=0;
const timers=new Map(),calls=[],elements={};
const setTimeout=(fn,delay)=>{const id=++sequence;timers.set(id,{fn,delay});return id;};
const clearTimeout=id=>timers.delete(id);
const document={hidden:false,activeElement:null,
 querySelector:s=>s==='dialog[open]'&&dialogOpen?{}:elements[s]||null,
 querySelectorAll:()=>[]};
const navigator={onLine:true},window={scrollX:0,scrollY:0,scrollTo:()=>{}};
const $=s=>elements[s]||null,connected=()=>Boolean(state.token||state.session);
const render=()=>{rendered++;},notify=()=>{},esc=String,timestamp=String;
const button=(text,action)=>`<button data-action="${action}">${text}</button>`;
const disconnect=()=>{disconnected++;state.epoch++;state.token='';state.session=null;
 state.traces={items:[],next_cursor:null};if(typeof stopTraceWatch==='function')stopTraceWatch();};
const page=id=>({items:[{id,project:'demo',status:'metadata_only',body:{workflow:'test'}}],
 errors:[],next_cursor:null});
const normal=path=>path==='/v1/traces'?page('new'):
 path==='/v1/trace-credentials'?{items:[],errors:[]}:{};
let route=async path=>normal(path);
const transportError=()=>Object.assign(new Error('Could not read the instance'),
 {retryableRead:true});
const api=async(path,options={})=>{calls.push({path,options});return route(path,options);};
async function tick(){const [id,timer]=[...timers][0]||[];assert.ok(timer,'Missing timer');
 timers.delete(id);await timer.fn();return timer.delay;}
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_a_slow_older_refresh_cannot_replace_the_newer_inbox():
    run(r"""
(async()=>{
 let resolveOld,reads=0;
 route=path=>path==='/v1/traces'&&++reads===1?new Promise(r=>resolveOld=r):
   path==='/v1/traces'?page('current'):normal(path);
 const old=refreshTraceData();await refreshTraceData();
 assert.equal(state.traces.items[0].id,'current');
 resolveOld(page('stale'));await old;
 assert.equal(state.traces.items[0].id,'current');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_live_reads_are_serial_bounded_and_only_use_metadata_routes():
    run(r"""
(async()=>{
 state.filter='erp';syncTraceWatch();syncTraceWatch();assert.equal(timers.size,1);
 assert.equal(await tick(),0);assert.equal(calls.length,4);
 assert.equal(state.traces.items[0].id,'new');assert.equal(state.filter,'erp');
 assert.ok(state.traceLive.checkedAt);assert.equal(state.traceLive.phase,'current');
 route=async path=>path==='/v1/traces'?page('arrived'):normal(path);
 assert.equal(await tick(),10000);assert.equal(state.traces.items[0].id,'arrived');
 assert.equal(timers.size,1);
 assert.deepEqual([...new Set(calls.map(c=>c.path))].sort(),
 ['/v1/inference/trace-delivery','/v1/trace-credentials','/v1/traces','/v1/traces/retention']);
 assert.ok(calls.every(c=>(!c.options.method||c.options.method==='GET')&&c.options.timeoutMs===10000));
 stopTraceWatch();assert.equal(timers.size,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_updates_stop_while_hidden_offline_or_reviewing_and_resume_with_a_fresh_check():
    run(r"""
(async()=>{
 syncTraceWatch();await tick();const scheduled=[...timers.values()][0].fn;
 document.hidden=true;traceWatchLifecycle();assert.equal(timers.size,0);
 const before=calls.length;await scheduled();assert.equal(calls.length,before);
 document.hidden=false;traceWatchLifecycle();assert.equal(await tick(),0);
 dialogOpen=true;syncTraceWatch();assert.equal(timers.size,0);
 assert.match(traceLivePresentation().detail,/return to the inbox/);
 dialogOpen=false;traceWatchLifecycle();assert.equal(await tick(),0);
 navigator.onLine=false;traceWatchLifecycle();assert.equal(timers.size,0);
 assert.equal(traceLivePresentation().title,'Offline');
 navigator.onLine=true;traceWatchLifecycle();assert.equal(await tick(),0);
 state.page='environments';syncTraceWatch();assert.equal(timers.size,0);
 state.page='traces';tracePageChanged();syncTraceWatch();assert.equal(await tick(),0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_an_early_failure_waits_for_the_slow_batch_before_scheduling_a_retry():
    run(r"""
(async()=>{
 let finishDelivery;
 route=path=>path==='/v1/traces'?
   Promise.reject(Object.assign(new Error('offline'),{retryableRead:true})):
   path==='/v1/inference/trace-delivery'?new Promise(r=>finishDelivery=r):normal(path);
 syncTraceWatch();const loading=tick();
 await new Promise(resolve=>setImmediate(resolve));
 assert.ok(finishDelivery);assert.equal(calls.length,4);
 assert.equal(timers.size,0);assert.equal(state.traceLive.phase,'checking');
 finishDelivery({});await loading;
 assert.equal(timers.size,1);assert.equal([...timers.values()][0].delay,2000);
 assert.equal(state.traceLive.phase,'retrying');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_pause_navigation_and_disconnect_ignore_an_inflight_snapshot():
    run(r"""
(async()=>{
 for(const action of ['pause','navigate','disconnect']) {
   state.token='synthetic-token';state.page='traces';state.traceLive=newTraceLiveState();
   state.traces=page('retained');let resolveRead;
   route=path=>path==='/v1/traces'?new Promise(r=>resolveRead=r):normal(path);
   syncTraceWatch();const loading=tick();while(!resolveRead)await Promise.resolve();
   assert.equal(timers.size,0); // No next poll before this one settles.
   if(action==='pause')toggleTraceWatch();
   else if(action==='navigate'){state.page='overview';tracePageChanged();syncTraceWatch();}
   else disconnect();
   const after=JSON.stringify(state.traces);resolveRead(page('late'));await loading;
   assert.equal(JSON.stringify(state.traces),after);assert.equal(timers.size,0);
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_failures_keep_the_last_snapshot_then_stop_until_explicit_retry():
    run(r"""
(async()=>{
 state.traces=page('retained');
 route=async()=>{throw Object.assign(new Error('PRIVATE-UPSTREAM'),{retryableRead:true});};
 syncTraceWatch();const delays=[];
 while(timers.size)delays.push(await tick());
 assert.deepEqual(delays,[0,2000,5000,15000,30000]);
 assert.equal(calls.length,20);assert.equal(state.traces.items[0].id,'retained');
 assert.equal(state.traceLive.phase,'stopped');assert.equal(traceWatch,null);
 assert.equal(state.traceLive.checkedAt,null);
 assert.ok(!JSON.stringify(traceLivePresentation()).includes('PRIVATE'));
 syncTraceWatch();assert.equal(timers.size,0);
 route=async path=>normal(path);toggleTraceWatch();assert.equal(await tick(),0);
 assert.equal(state.traceLive.phase,'current');assert.equal(state.traces.items[0].id,'new');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_success_resets_failure_backoff_and_access_errors_are_not_retried():
    run(r"""
(async()=>{
 route=async()=>{throw Object.assign(new Error('offline'),{retryableRead:true});};
 syncTraceWatch();await tick();assert.equal(traceLiveState().delay,2000);
 route=async path=>normal(path);await tick();assert.equal(state.traceLive.phase,'current');
 route=async()=>{throw Object.assign(new Error('offline'),{retryableRead:true});};
 await tick();assert.equal(traceLiveState().delay,2000);
 route=async()=>{throw Object.assign(new Error('PRIVATE-PERMISSION'),{status:403});};
 await tick();assert.equal(timers.size,0);assert.equal(state.traces.items[0].id,'new');
 assert.equal(disconnected,0);assert.equal(state.traceLive.phase,'stopped');
 route=async()=>{throw Object.assign(new Error('PRIVATE-AUTH'),{status:401});};
 toggleTraceWatch();await tick();assert.equal(disconnected,1);
 assert.deepEqual(state.traces.items,[]);assert.equal(timers.size,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_malformed_success_response_does_not_replace_valid_records():
    run(r"""
(async()=>{
 for(const invalid of [{},{items:'private'}, {...page('bad'),items:[{}]},
   {...page('bad'),next_cursor:-1}]) {
   state.traces=page('retained');route=async path=>path==='/v1/traces'?invalid:normal(path);
   await assert.rejects(refreshTraceData(),e=>e.retryableRead);
   assert.equal(state.traces.items[0].id,'retained');
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_history_preserves_loaded_rows_and_integrity_errors_until_returning_to_latest():
    run(r"""
(async()=>{
 syncTraceWatch();await tick();state.traces.next_cursor=100;
 state.traces.errors=[{id:'earlier-error',error:'Integrity check failed'}];
 route=async path=>path.includes('?after=')?{...page('older'),next_cursor:200,
   errors:[{id:'later-error',error:'Integrity check failed'}]}:normal(path);
 await loadMoreTraces();assert.equal(timers.size,0);assert.ok(state.traceLive.history);
 assert.deepEqual(state.traces.items.map(r=>r.id),['new','older']);
 assert.equal(state.traces.errors.length,2);assert.equal(state.traces.next_cursor,200);
 assert.equal(traceLivePresentation().action,'Back to latest');
 traceWatchLifecycle();assert.equal(timers.size,0); // Returning to the tab keeps history.
 toggleTraceWatch();await tick();assert.deepEqual(state.traces.items.map(r=>r.id),['new']);
 assert.equal(state.traceLive.history,false);assert.equal(timers.size,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_older_history_read_cannot_restore_data_after_disconnect_or_a_new_latest_read():
    run(r"""
(async()=>{
 for(const action of ['disconnect','latest']) {
   state.token='synthetic-token';state.page='traces';state.traceLive=newTraceLiveState();
   state.traces={...page('retained'),next_cursor:100};let resolveOld;
   route=path=>path.includes('?after=')?new Promise(r=>resolveOld=r):normal(path);
   const old=loadMoreTraces();
   if(action==='disconnect')disconnect();else await refreshTraceData();
   const expected=JSON.stringify(state.traces);resolveOld(page('obsolete'));await old;
   assert.equal(JSON.stringify(state.traces),expected);
 }
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_live_rerender_preserves_search_selection_and_scroll():
    run(r"""
(async()=>{
 let focused=0,selected,position;
 const field={selectionStart:2,selectionEnd:4};
 elements['#main input[type="search"]']=field;document.activeElement=field;
 field.focus=()=>focused++;field.setSelectionRange=(a,b)=>selected=[a,b];
 window.scrollY=420;window.scrollX=3;window.scrollTo=value=>position=value;
 state.filter='order';await refreshTraceData();
 assert.equal(state.filter,'order');assert.equal(focused,1);assert.deepEqual(selected,[2,4]);
 assert.deepEqual(position,{top:420,left:3,behavior:'instant'});
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
