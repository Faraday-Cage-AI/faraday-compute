"""Run the shipped browser controllers through transport and identity failures."""

import subprocess
from pathlib import Path


def run(script):
    studio = Path("src/faraday_compute/studio/studio.js").read_text()
    source = Path("src/faraday_compute/studio/studio-session.js").read_text()
    source += Path("src/faraday_compute/studio/inference-stream.js").read_text()
    source += Path("src/faraday_compute/studio/trace-live.js").read_text()
    source += Path("src/faraday_compute/studio/managed-runs.js").read_text()
    source += Path("src/faraday_compute/studio/training-records.js").read_text()
    source += Path("src/faraday_compute/studio/console-lists.js").read_text()
    source += Path("src/faraday_compute/studio/model-inventory.js").read_text()
    traces = Path("src/faraday_compute/studio/traces.js").read_text()
    source += traces[
        traces.index("async function refreshTraceData(") : traces.index("function traceTable(")
    ]
    source += studio[
        studio.index("async function api(") : studio.index("function validationField(")
    ]
    source += studio[studio.index("async function refresh()") : studio.index("function navigate(")]
    inference = Path("src/faraday_compute/studio/inference.js").read_text()
    source += inference[
        inference.index("async function refreshInference()") : inference.index(
            "function resetInferenceConversation("
        )
    ]
    source += studio[
        studio.index("function disconnect(") : studio.index('$("#connect").addEventListener')
    ]
    prelude = r"""
const assert=require('node:assert/strict');
const state={epoch:0,token:'',session:null,sessionIssue:'',connectionIssue:'',checkingSession:true,
 workspace:null,schemas:{},traceRetention:null,managed:newManagedState(),trainingRecords:newTrainingRecords(),
 inference:{controller:{abort(){controllerAborts++;}}}};
let sessionTimer,submitAction,rendered=0,nextTimer=0,controllerAborts=0;
let reloads=0,openForm=false;
const timers=new Map(),calls=[],elements={};
const storage=new Map();
const sessionStorage={getItem:key=>storage.get(key)||null,
 setItem:(key,value)=>storage.set(key,value)};
const location={reload(){reloads++;}};
const navigator={onLine:true};
const setTimeout=(fn,delay)=>{const id=++nextTimer;timers.set(id,{fn,delay});return id;};
const clearTimeout=id=>timers.delete(id);
const $=key=>elements[key] ||= {textContent:'',value:''};
const document={querySelectorAll:()=>[],querySelector:()=>openForm?{}:null,addEventListener:()=>{}};
const render=()=>rendered++,notify=()=>{};
const stopEnvironmentPolling=()=>{},stopInferenceRecovery=()=>{};
const newInferenceState=()=>({draft:''}),validationLabel=String;
const connected=()=>Boolean(state.token||state.session);
const traceRetentionRequest=()=>api('/v1/traces/retention').catch(()=>null);
const session={method:'cloudflare_access',email:'operator@example.com',tenant:'synthetic',
 role:'operator',expires_at:Math.floor(Date.now()/1000)+3600};
const response=(status,body,company=false)=>({status,ok:status>=200&&status<300,
 headers:{get:()=>company?'company':null},
 json:async()=>{if(body==='malformed')throw Error('PRIVATE-RESPONSE');return body;},
 blob:async()=>{throw Error('PRIVATE-BLOB');}});
const normal=path=>response(200,path==='/v1/session'?session:
 path==='/openapi.json'?{components:{schemas:{}},paths:{}}:
 path==='/v1/training-records?limit=100'?{items:[],errors:[],next_cursor:null}:
 path==='/v1/traces'?{items:[],errors:[],next_cursor:null}:
 path==='/v1/trace-credentials'?{items:[],errors:[]}:
 path==='/v1/inference/trace-delivery'?{}:
 path==='/v1/data/workspace'?{tenant:'synthetic',errors:[],artifacts:[]}:[]);
let route=async path=>normal(path);
const fetch=async(path,options)=>{calls.push({path,options});return route(path,options);};
const readTimers=()=>[...timers].filter(([,v])=>v.delay<=30000);
async function tick(){const [id,timer]=readTimers()[0]||[];assert.ok(timer,'Missing read retry');
 timers.delete(id);await timer.fn();return timer.delay;}
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_member_goes_to_chat_before_any_operator_requests():
    run(r"""
(async()=>{
 let path,reads=[];
 location.replace=value=>path=value;
 route=async url=>{reads.push(url);return response(200,{...session,role:'member'});};
 await connectCompanySession();
 assert.equal(path,'/studio/chat.html');
 assert.deepEqual(reads,['/v1/session']);
 assert.equal(state.session,null);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_session_and_workspace_recover_without_replacing_valid_identity_or_writing():
    run(r"""
(async()=>{
 let probes=0,workspaceReads=0;
 route=async path=>{
   if(path==='/v1/session'&&++probes===1)throw Error('offline');
   if(path==='/v1/data/workspace'&&++workspaceReads===1)return response(503,{});
   return normal(path);
 };
 await connectCompanySession();
 assert.equal(state.session,null);assert.match(state.connectionIssue,/temporarily unavailable/);
 assert.equal(state.sessionIssue,'');assert.equal(await tick(),2000);
 assert.equal(state.session.email,session.email);assert.ok(timers.has(sessionTimer));
 assert.equal(state.workspace,null);assert.equal(await tick(),5000);
 assert.equal(state.workspace.tenant,'synthetic');assert.equal(state.connectionIssue,'');
 assert.equal(state.checkingSession,false);assert.equal(readTimers().length,0);
 assert.equal(probes,3);assert.ok(timers.has(sessionTimer));
 assert.ok(calls.every(({options})=>!options.method||options.method==='GET'));
 assert.ok(calls.every(({options})=>options.redirect==='error'&&options.cache==='no-store'));
 assert.ok(calls.every(({options})=>options.credentials==='same-origin'));
 assert.ok(calls.every(({options})=>!options.headers.Authorization));
 assert.ok(calls.filter(c=>c.path!=='/v1/session').every(c=>c.options.headers['X-Faraday-CSRF']==='1'));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_recovery_stops_after_bounded_reads_and_explicit_retry_starts_a_new_check():
    run(r"""
(async()=>{
 route=async()=>response(502,{detail:'PRIVATE-GATEWAY'});
 await connectCompanySession();const delays=[];
 while(readTimers().length)delays.push(await tick());
 assert.deepEqual(delays,[2000,5000,15000,30000]);assert.equal(calls.length,5);
 assert.equal(state.checkingSession,false);assert.equal(state.sessionIssue,'');
 assert.match(state.connectionIssue,/Retry the connection/);
 assert.ok(!state.connectionIssue.includes('PRIVATE'));
 route=async path=>normal(path);await connectCompanySession();
 assert.equal(state.workspace.tenant,'synthetic');assert.equal(readTimers().length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_disconnect_cancels_retry_and_late_session_cannot_clobber_a_new_connection():
    run(r"""
(async()=>{
 route=async()=>{throw Error('offline');};await connectCompanySession();
 const staleRetry=readTimers()[0][1].fn;disconnect(false);const count=calls.length;
 assert.equal(controllerAborts,1);
 await staleRetry();assert.equal(calls.length,count);assert.equal(readTimers().length,0);
 let resolveOld,resolveNew;
 route=path=>path==='/v1/session'?new Promise(resolve=>resolveOld=resolve):normal(path);
 const old=connectCompanySession();disconnect(false);
 route=path=>path==='/v1/session'?new Promise(resolve=>resolveNew=resolve):normal(path);
 const current=connectCompanySession();
 resolveOld(response(200,session));await old;
 assert.equal(state.session,null);assert.equal(state.checkingSession,true);
 resolveNew(response(200,session));await current;
 assert.equal(state.session.email,session.email);assert.equal(state.checkingSession,false);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_expiry_during_workspace_load_clears_records_and_rejects_late_reads():
    run(r"""
(async()=>{
 let resolveWorkspace;
 route=path=>path==='/v1/data/workspace'?new Promise(r=>resolveWorkspace=r):normal(path);
 const opening=connectCompanySession();
 while(!resolveWorkspace)await Promise.resolve();
 const expiry=timers.get(sessionTimer).fn;expiry();
 assert.equal(state.session,null);assert.match(state.sessionIssue,/session ended/);
 assert.equal(reloads,1);assert.equal(state.reopeningSession,true);
 resolveWorkspace(normal('/v1/data/workspace'));await opening;
 assert.equal(state.workspace,null);assert.equal(state.session,null);
 assert.equal(state.checkingSession,false);assert.equal(readTimers().length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_session_handoff_is_bounded_and_never_redirects_a_write_or_open_form():
    run(r"""
(async()=>{
 state.session=session;state.workspace={tenant:'private'};
 expireSession(undefined,true);
 assert.equal(reloads,1);assert.equal(state.workspace,null);
 assert.equal(storage.size,1);assert.match([...storage.values()][0],/^\d+$/);
 state.session=session;expireSession(undefined,true);
 assert.equal(reloads,1);assert.equal(state.reopeningSession,false);
 storage.clear();openForm=true;state.session=session;
 expireSession(undefined,true);assert.equal(reloads,1);assert.equal(storage.size,0);
 openForm=false;state.session=session;state.inference.pending=true;
 expireSession(undefined,true);assert.equal(reloads,1);
 assert.match(state.sessionIssue,/during a request/);
 state.session=session;route=async()=>response(401,{},true);
 await assert.rejects(api('/v1/write',{method:'POST',body:'{}'}));
 assert.equal(reloads,1);assert.equal(activeStudioWrites,0);
 assert.equal(calls.length,1);assert.equal(state.workspace,null);
 // A separate read failing while a write is outstanding must not navigate either.
 state.session=session;let finish;
 route=async(path)=>path==='/v1/write'?new Promise(resolve=>finish=resolve):response(401,{},true);
 const writing=api('/v1/write',{method:'POST',body:'{}'}).catch(e=>e);
 await assert.rejects(api('/v1/read'));assert.equal(reloads,1);
 finish(response(200,{}));await writing;assert.equal(activeStudioWrites,0);
 // Denied access and changed identity are never automatically handed off.
 state.session=session;route=async()=>response(403,{},true);
 await connectCompanySession();assert.equal(reloads,1);
 state.session=session;route=async()=>response(200,{...session,tenant:'other'});
 await connectCompanySession();assert.equal(reloads,1);
 navigator.onLine=false;state.session=session;expireSession(undefined,true);
 assert.equal(reloads,1);assert.equal(state.reopeningSession,false);navigator.onLine=true;
 // Privacy mode without browser storage keeps a usable manual recovery screen.
 sessionStorage.setItem=()=>{throw Error('storage disabled');};
 state.session=session;expireSession(undefined,true);assert.equal(reloads,1);
 assert.equal(state.reopeningSession,false);assert.ok(state.sessionIssue);
 assert.ok(!calls.some(c=>c.options.method==='POST'&&c.path!=='/v1/write'));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_authentication_denials_do_not_retry_and_local_token_mode_remains_available():
    run(r"""
(async()=>{
 for(const status of [401,403]) {
   state.session=session;state.workspace={tenant:'private'};
   route=async()=>response(status,{},true);const before=calls.length;
   await connectCompanySession();assert.equal(calls.length,before+1);
   assert.equal(state.session,null);assert.equal(state.workspace,null);
   assert.equal(readTimers().length,0);assert.ok(state.sessionIssue);
 }
 disconnect(false);route=async()=>response(401,{});
 await connectCompanySession();assert.equal(state.sessionIssue,'');
 assert.equal(state.connectionIssue,'');assert.equal(state.checkingSession,false);
 assert.equal(state.token,'');assert.equal(readTimers().length,0);
 state.session=session;state.workspace={tenant:'private'};
 route=async()=>response(403,{detail:'Operation not permitted'});
 await assert.rejects(api('/v1/example'));
 assert.equal(state.session.email,session.email); // A business rule is not logout.
 route=async()=>response(403,{},true);
 await assert.rejects(api('/v1/example'));
 assert.equal(state.session,null);assert.equal(state.workspace,null);
 assert.match(state.sessionIssue,/Company access was not accepted/);
 assert.equal(readTimers().length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_identity_change_during_recovery_clears_the_old_workspace():
    run(r"""
(async()=>{
 let probes=0;
 route=async path=>path==='/v1/session'?response(200,++probes===1?session:
   {...session,tenant:'different',email:'different@example.com'}):response(503,{});
 await connectCompanySession();assert.equal(state.session.email,session.email);
 const reads=calls.filter(c=>c.path==='/v1/data/workspace').length;
 await tick();assert.equal(state.session,null);assert.equal(state.workspace,null);
 assert.match(state.sessionIssue,/account or workspace changed/);
 assert.equal(calls.filter(c=>c.path==='/v1/data/workspace').length,reads);
 assert.equal(readTimers().length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_api_never_retries_writes_or_exposes_malformed_response_content():
    run(r"""
(async()=>{
 state.token='synthetic-token';
 for(const method of ['GET','POST','DELETE']) {
   for(const mode of ['network','gateway','body']) {
     route=async()=>{if(mode==='network')throw Error('PRIVATE-NETWORK');
       return mode==='gateway'?response(502,{}):response(200,'malformed');};
     const before=calls.length;
     await assert.rejects(api('/v1/example',{method,body:method==='GET'?undefined:'{}'}),e=>{
       assert.equal(e.retryableRead,method==='GET');assert.ok(!e.message.includes('PRIVATE'));
       if(method!=='GET'&&mode!=='gateway')assert.match(e.message,/outcome is unknown/);
       return true;
     });
     assert.equal(calls.length,before+1);assert.equal(readTimers().length,0);
   }
 }
 route=async()=>response(409,{detail:'Conflict'});
 await assert.rejects(api('/v1/example'),e=>e.status===409&&!e.retryableRead);
 route=async()=>response(200,{});
 await assert.rejects(api('/v1/export',{blob:true}),
   e=>e.retryableRead&&!e.message.includes('PRIVATE'));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_late_workspace_response_preserves_a_newer_inbox_read():
    run(r"""
(async()=>{
 state.token='synthetic-token';let resolveOld,reads=0;
 const snapshot=id=>({items:[{id,project:'synthetic',status:'metadata_only',
   body:{workflow:'test'}}],
   errors:[],next_cursor:null});
 route=path=>path==='/v1/traces'&&++reads===1?new Promise(r=>resolveOld=r):
   path==='/v1/traces'?response(200,snapshot('current')):normal(path);
 const old=refresh();while(!resolveOld)await Promise.resolve();
 await refreshTraceData();assert.equal(state.traces.items[0].id,'current');
 resolveOld(response(200,snapshot('obsolete')));await old;
 assert.equal(state.traces.items[0].id,'current');
 assert.equal(state.workspace.tenant,'synthetic');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_comparison_read_recovery_is_bounded_resets_on_success_and_stops_after_navigation():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = r"""
const assert=require('node:assert/strict');
const state={epoch:0,environmentReports:[]},elements={
 '#detail-dialog':{open:true},'#environment-results':{dataset:{id:'run-a'},innerHTML:'saved'},
 '#environment-stop':{},'#environment-live-status':{textContent:''}};
const $=s=>elements[s],connected=()=>true,render=()=>{},labelStatus=String;
let timers=new Map(),sequence=0,reads=0,mode='offline';
const setTimeout=(fn,delay)=>{timers.set(++sequence,{fn,delay});return sequence;};
const clearTimeout=id=>timers.delete(id);
const post=()=>{throw Error('A read recovery must not write');};
const api=async()=>{reads++;if(mode==='offline') {
 const e=new Error('PRIVATE-UPSTREAM');e.retryableRead=true;throw e;}
 if(mode==='forbidden'){const e=new Error('PRIVATE-DENIAL');e.status=403;throw e;}
 return {id:'run-a',execution:{state:'running'},responses_received:1};};
async function tick(){const [id,t]=[...timers][0];timers.delete(id);await t.fn();return t.delay;}
"""
    script += (
        source
        + r"""
environmentReportContent=()=> 'new saved result';
(async()=>{
 state.checkingSession=true;
 assert.match(comparisonWorkerCard(null),/workspace reconnects/);
 state.checkingSession=false;
 const view={id:'run-a',epoch:0,version:0,report:{execution:{state:'running'}}};
 environmentPoll=view;await pollEnvironmentReport(view);const delays=[];
 while(timers.size)delays.push(await tick());
 assert.deepEqual(delays,[2000,5000,15000,30000]);assert.equal(reads,5);
 assert.equal(elements['#environment-results'].innerHTML,'saved');
 assert.match(elements['#environment-live-status'].textContent,/Updates paused/);
 assert.match(elements['#environment-live-status'].className,/connection-warning/);
 assert.ok(!elements['#environment-live-status'].textContent.includes('PRIVATE'));
 mode='healthy';await pollEnvironmentReport(view);assert.equal(view.readFailures,0);
 assert.equal(elements['#environment-results'].innerHTML,'new saved result');
 assert.equal(elements['#environment-live-status'].className,'hint');
 mode='offline';assert.equal(await tick(),1000);
 assert.match(elements['#environment-live-status'].textContent,/last saved result/);
 const retry=[...timers.values()][0];assert.equal(retry.delay,2000);
 stopEnvironmentPolling();const before=reads;await retry.fn();assert.equal(reads,before);
 environmentPoll=view;mode='forbidden';await pollEnvironmentReport(view);
 assert.equal(timers.size,0);assert.ok(!elements['#environment-live-status'].textContent.includes('PRIVATE'));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_slow_workspace_refresh_cannot_restore_a_pre_request_allowance():
    run(r"""
(async()=>{
 state.session=session;let releaseWorkspace;
 route=async path=>path==='/v1/data/workspace'?
  new Promise(resolve=>releaseWorkspace=resolve):
  path==='/v1/inference/endpoints'?response(200,[{requests_remaining:5}]):normal(path);
 const stale=refresh();
 await new Promise(setImmediate);
 route=async path=>path==='/v1/inference/endpoints'?
  response(200,[{requests_remaining:4}]):normal(path);
 await refreshInference();
 releaseWorkspace(normal('/v1/data/workspace'));await stale;
 assert.equal(state.endpoints[0].requests_remaining,4);
 assert.equal(state.inference.usagePending,false);
 assert.equal(state.inference.usageError,'');
 assert.ok(calls.every(({options})=>!options.method||options.method==='GET'));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
