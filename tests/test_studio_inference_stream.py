import subprocess
from pathlib import Path


def run(script, *, chat=False):
    source = Path("src/faraday_compute/studio/inference-stream.js").read_text()
    if chat:
        source += Path("src/faraday_compute/studio/inference.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict'),crypto=require('node:crypto');
const document={addEventListener(){}},
 requestAnimationFrame=cb=>setTimeout(cb,1),cancelAnimationFrame=clearTimeout;
const encode=value=>`data: ${typeof value==='string'?value:JSON.stringify(value)}\n\n`;
const chunk=(id,delta={},finish=null,extra={})=>({id,model:'orders',object:'chat.completion.chunk',
 choices:[{index:0,delta,finish_reason:finish}],...extra});
const receipt=id=>({id,status:'completed',streaming:true,
 time_to_first_token_ms:5,elapsed_ms:50,usage:null});
const response=(id,values,split=10000)=>{
 const bytes=new TextEncoder().encode(values.map(encode).join(''));
 return new Response(new ReadableStream({start(c){
 for(let i=0;i<bytes.length;i+=split)c.enqueue(bytes.slice(i,i+split));
 c.close();}}),
 {headers:{'Content-Type':'text/event-stream','X-Faraday-Request-ID':id}});
};
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script], capture_output=True, text=True, timeout=15
    )
    assert result.returncode == 0, result.stderr


def test_fragmented_utf8_stream_requires_a_completed_receipt_and_terminal_event():
    run(r"""
(async()=>{
 const id=crypto.randomUUID(),seen=[];
 const values=[chunk(id,{role:'assistant',content:''}),
 chunk(id,{content:'café ✅ <script>text</script>'}),
 chunk(id,{},'stop',{faraday:receipt(id)}),{...chunk(id),choices:[],usage:null},'[DONE]'];
 const result=await readInferenceStream(response(id,values,1),id,'orders',text=>seen.push(text),
  ()=>true);
 assert.deepEqual(seen,['café ✅ <script>text</script>']);
 assert.equal(result.message.content,seen[0]);
 assert.equal(result.record.status,'completed');
 const cases=[values.slice(0,-1),[chunk(id,{content:'partial'}),'[DONE]'],
 [chunk(id,{content:123})],[chunk(id,{tool_calls:[{}]})],
 [chunk('wrong-id',{content:'x'})],[{error:{message:'secret-parser-canary'}}],
 [chunk(id,{},'stop',{faraday:{...receipt(id),status:'pending'}}),'[DONE]']];
 for(const invalid of cases) await assert.rejects(
  readInferenceStream(response(id,invalid),id,'orders',()=>{},()=>true),
  error=>!error.message.includes('secret-parser-canary'));
 await assert.rejects(
  readInferenceStream(response(id,values),id,'orders',()=>{},()=>false),/connection changed/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_partial_text_is_visible_and_stop_requires_review_before_a_new_attempt():
    run(
        r"""
const endpoint={config:{name:'orders',limits:{max_input_chars:1000,
 max_concurrency:1,timeout_seconds:2}},
 enabled:true,credential_configured:true,budget:{enabled:true,can_dispatch:true},requests_remaining:20,pending:0};
const state={epoch:1,page:'inference',inference:newInferenceState(),endpoints:[endpoint],
 inferenceRequests:[]};
state.inference.model='orders';state.inference.draft='Approved synthetic prompt';
const requireConnection=()=>true,notify=()=>{},render=()=>{},refreshTraceData=async()=>{};
const esc=value=>String(value).replaceAll('&','&amp;')
 .replaceAll('<','&lt;').replaceAll('>','&gt;');
const short=String,badge=String,comparisonReturn=()=>'';
const inferenceChargeDetails=()=>'',rawDetails=()=>'';
const button=(label,action)=>`<button data-action="${action}">${label}</button>`;
const inferenceBudgetAction=async()=>{};
let view,streamController,calls=0,options,output={textContent:''},requestStatus='pending';
const showDetail=(title,label,html)=>view={title,html};
const $=selector=>selector==='#inference-stream-text'?output:selector==='.chat-scroll'?null:
 ({close(){},focus(){},textContent:''});
const api=async(path,opts)=>{
 if(path==='/v1/chat/completions'){
  calls++;options=opts;const id=opts.headers['Idempotency-Key'];
  assert.equal(opts.headers['X-Faraday-Queue-Seconds'],undefined);
  const body=new ReadableStream({start(c){streamController=c;
   opts.signal.addEventListener('abort',()=>c.error(new Error('aborted')));
    c.enqueue(new TextEncoder().encode(encode(chunk(id,{content:'<img onerror=bad>partial'}))));}});
  return new Response(body,
  {headers:{'Content-Type':'text/event-stream','X-Faraday-Request-ID':id}});
 }
 if(path==='/v1/inference/endpoints')return [endpoint];
 if(path==='/v1/inference/requests')return [];
 if(path==='/v1/inference/aliases')return {items:[],errors:[],next_cursor:null};
 return {id:state.inference.requestId,status:requestStatus};
};
(async()=>{
 const pending=sendInference({preventDefault(){}});
 await new Promise(r=>setTimeout(r,15));
 assert.equal(calls,1);
 assert.equal(JSON.parse(options.body).stream,true);
 assert.equal(state.inference.pending,true);
 assert.equal(output.textContent,'<img onerror=bad>partial');
 assert.equal(state.inference.messages.length,0);
 await inferenceAction('inference-stop',{dataset:{}});
 await pending;
 assert.equal(state.inference.pending,false);
 assert.ok(state.inference.interrupted);
 assert.equal(state.inference.messages.length,0);
 assert.match(inferenceBlocked(endpoint),/Check the interrupted/);
 assert.match(inferenceMessage({role:'assistant',content:state.inference.interrupted.content}),/&lt;img/);
 await sendInference({preventDefault(){}});
 assert.equal(calls,1);
 state.endpoints=[{...endpoint,pending:1}];
 await inferenceAction('inference-check',{dataset:{}});
 assert.match(view.html,/data-action="inference-record">Check again/);
 assert.ok(!view.html.includes('Allow a new request'));
 requestStatus='interrupted';
 await inferenceAction('inference-record',{dataset:{id:state.inference.requestId}});
 assert.match(view.html,/Allow a new request/);
 assert.equal(state.endpoints[0].pending,0);
 await inferenceAction('inference-retry-reviewed',{dataset:{}});
 assert.equal(state.inference.interrupted.reviewed,true);
 assert.equal(inferenceBlocked(endpoint),'');
 assert.equal(calls,1);
 assert.equal(state.inference.draft,'Approved synthetic prompt');
})().catch(e=>{console.error(e);process.exitCode=1;});
""",
        chat=True,
    )


def test_answer_is_visible_during_slow_accounting_and_failed_reads_block_new_spend():
    run(
        r"""
const endpoint={config:{name:'orders',limits:{max_input_chars:1000,
 max_concurrency:1,timeout_seconds:2}},enabled:true,credential_configured:true,
 budget:{enabled:true,can_dispatch:true},requests_remaining:5,pending:0};
const state={epoch:1,page:'inference',inference:newInferenceState(),endpoints:[endpoint],
 inferenceRequests:[]};
state.inference.model='orders';state.inference.stream=false;state.inference.draft='Synthetic task';
const requireConnection=()=>true,notify=()=>{},refreshTraceData=async()=>{};
const $=()=>null;
let writes=0,reads=[],renders=[];
const render=()=>renders.push({text:state.inference.messages.at(-1)?.content,
 pending:state.inference.pending,blocked:inferenceBlocked(endpoint)});
const api=async(path,options)=>{
 if(path==='/v1/chat/completions') {
   writes++;
   assert.equal(options.headers['X-Faraday-Queue-Seconds'],'15');
   assert.equal(options.timeoutMs,22000);
   return {choices:[{message:{role:'assistant',content:'Completed answer'}}],
    faraday:{id:options.headers['Idempotency-Key'],status:'completed'}};
 }
 return new Promise((resolve,reject)=>reads.push({path,resolve,reject}));
};
function finish(batch,remaining=4) {
 for(const r of batch)r.resolve(r.path.endsWith('/endpoints')?
  [{...endpoint,requests_remaining:remaining}]:r.path.endsWith('/aliases')?{items:[]}:[]);
}
(async()=>{
 const busy={...endpoint,pending:1,budget:{enabled:true,can_dispatch:false,
   config:{max_concurrency:1,reserve_per_request_usd:'0.01'},available_usd:'0.01',pending:1}};
 assert.ok(!inferenceBlocked(busy));
 busy.budget.available_usd='0.00';
 assert.match(inferenceBlocked(busy),/Budget/);
 const sent=sendInference({preventDefault(){}});
 await new Promise(setImmediate);
 assert.equal(reads.length,3);
 assert.ok(renders.some(r=>r.text==='Completed answer'&&!r.pending&&
  /Updating usage/.test(r.blocked)));
 state.inference.draft='Next task';await sendInference({preventDefault(){}});
 assert.equal(writes,1);
 reads[0].reject(Error('PRIVATE-RESPONSE'));finish(reads.slice(1));await sent;
 assert.equal(state.inference.messages.at(-1).content,'Completed answer');
 assert.equal(state.inference.error,'');assert.equal(state.inference.interrupted,null);
 assert.match(inferenceBlocked(endpoint),/Refresh usage/);
 assert.ok(!state.inference.usageError.includes('PRIVATE'));
 await sendInference({preventDefault(){}});assert.equal(writes,1);
 reads=[];const recover=refreshInference();finish(reads);await recover;
 assert.equal(inferenceBlocked(endpoint),'');assert.equal(state.inference.draft,'Next task');
 // Newer reads win, even when the old response arrives last.
 reads=[];const old=refreshInference(),oldReads=reads;
 reads=[];const latest=refreshInference();finish(reads,3);await latest;
 finish(oldReads,5);await old;assert.equal(state.endpoints[0].requests_remaining,3);
 // A late read from a disconnected workspace cannot restore its private state.
 reads=[];const disconnected=refreshInference();state.epoch++;
 state.inference=newInferenceState();state.endpoints=[];finish(reads);await disconnected;
 assert.deepEqual(state.endpoints,[]);assert.equal(state.inference.usageError,'');
 assert.equal(writes,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""",
        chat=True,
    )


def test_playground_scopes_an_unsaved_key_to_one_direct_request():
    run(
        r"""
 globalThis.isSecureContext=true;
 const input={value:"one-request-fixture"};
 const $=s=>s==="#inference-private-key"?input:null;
 const endpoint={enabled:true,credential_configured:false,requests_remaining:3,
   budget:{enabled:true,can_dispatch:true,pending:0},
   config:{name:"example-endpoint",provider:"openai",base_url:"https://api.openai.com/v1",
           limits:{timeout_seconds:1,max_input_chars:500}}};
 const state={inference:{...newInferenceState(),stream:false,model:endpoint.config.name,
   draft:"synthetic prompt"},endpoints:[endpoint],epoch:1,page:"inference"};
 const notify=()=>{},requireConnection=()=>true,render=()=>{};
 let count=0;
 const api=async(path,opts)=>{
    if(path.endsWith("/aliases"))return {items:[]};
    if(path!="/v1/chat/completions")return [];
    count++;
    assert.equal(opts.headers["X-Faraday-Provider"],"openai");
    assert.equal(opts.headers["X-Faraday-Provider-Key"],"one-request-fixture");
    assert.equal(input.value,"");
    assert.doesNotMatch(opts.body,/one-request-fixture/);
    return {choices:[{message:{role:"assistant",content:"ok"}}],faraday:{}};
 };
(async()=>{
 assert.match(inferenceKeyField(endpoint),/type="password"/);
 assert.doesNotMatch(inferenceKeyField(endpoint),/one-request-fixture/);
 assert.equal(inferenceKeyField({...endpoint,alias:{}}),"");
 assert.equal(inferenceKeyField({...endpoint,config:{...endpoint.config,base_url:"https://example.invalid/v1"}}),"");
 globalThis.isSecureContext=false;
 assert.equal(inferenceKeyField(endpoint),"");
 globalThis.isSecureContext=true;
 const event={preventDefault(){}};
 await sendInference(event);
 assert.equal(count,1);assert.equal(input.value,"");
 assert.equal(state.inference.messages[1].content,"ok");
 assert.doesNotMatch(JSON.stringify(state),/one-request-fixture/);
 state.endpoints=[endpoint];state.inference.usagePending=false;state.inference.draft="next";
 await sendInference(event);
 assert.equal(count,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""",
        chat=True,
    )
