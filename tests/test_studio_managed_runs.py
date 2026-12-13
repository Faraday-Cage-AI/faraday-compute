"""Exercise the shipped run UI against lost replies, stale reads and file tampering."""

import subprocess
from pathlib import Path


def run(script):
    folder = Path("src/faraday_compute/studio")
    source = (folder / "managed-runs.js").read_text()
    source += (folder / "training-records.js").read_text()
    source += (folder / "managed-metrics.js").read_text()
    source += (folder / "managed-run-form.js").read_text()
    source += (folder / "model-inventory.js").read_text()
    source += (folder / "training-drafts.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
const crypto=require('node:crypto').webcrypto;
const state={epoch:1,workspace:{},page:'training',managed:newManagedState(),
 trainingRecords:newTrainingRecords(),selected:null};
const elements={},$=s=>elements[s]||={innerHTML:'',textContent:'',open:false,dataset:{},
 focus(){this.focused=true;}};
const document={hidden:false,addEventListener(){},querySelectorAll:()=>[],querySelector:()=>null};
const window={addEventListener(){}};
const timers=new Map();let timerId=0,online=true,reads=[],writes=[],saved=[];
const setTimeout=(fn,ms)=>{timers.set(++timerId,fn);return timerId;};
const clearTimeout=id=>timers.delete(id);
const connected=()=>online;
let responder=async()=>{throw Error('unconfigured')};
const api=async(path,options={})=>{
 (options.method==='POST'?writes:reads).push({path,options});
 return responder(path,options);
};
const post=(path,body)=>api(path,{method:'POST',body:JSON.stringify(body)});
const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
const labelStatus=String,short=s=>s.slice(0,10),timestamp=String,date=String;
const badge=(v,k)=>`<b>${esc(v)}</b>`;
const button=(text,action,attrs='')=>`<button data-action="${action}" ${attrs}>${text}</button>`;
const empty=(title,body)=>title+' '+body;
const saveBlob=(blob,name)=>saved.push({blob,name});
const filtered=(items,fn)=>items.filter(r=>fn(r).includes(state.filter||''));
const json=JSON.stringify;
const kv=entries=>entries.map(([key,value])=>`${key}: ${value}`).join(' ');
const record=(phase='training',revision=1)=>({id:'a'.repeat(32),revision,phase,
 request:{name:'first-run',model:'tiny',recipe:{method:'sft'},serving_requests:100},
 created_at:'2026-12-09T01:00:00Z',updated_at:'2026-12-09T02:00:00Z',progress:{},compute:[]});
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_training_objective_selects_compatible_models_and_keeps_custom_rate():
    run(r"""
const c=state.managed.catalog={models:[
 {name:'first',kind:'causal-lm',methods:['sft']},
 {name:'pair',kind:'causal-lm',methods:['dpo']},
 {name:'score',kind:'reward-model',methods:['reward']}],
 compute_rate:{hourly_usd:'1.515',run_overhead_usd:'0.1',cleanup_seconds:1800}};
assert.deepEqual(managedObjectives(c),['sft','dpo']);
assert.deepEqual(compatibleModels(c,'dpo'),['pair']);
const inputs={}, item=name=>inputs[name]||={value:'',dataset:{},closest:()=>({})};
const form=$('#action-form');form.dataset.managedRun='true';form.elements={namedItem:item};
item('recipe.method').value='sft';item('recipe.learning_rate').value='0.0002';
item('training_timeout_seconds').value='900';item('serving_seconds').value='900';
updateManagedRunFields();
assert.equal(item('model').value,'first');
item('recipe.method').value='dpo';updateManagedRunFields();
assert.equal(item('model').value,'pair');
assert.equal(Number(item('recipe.learning_rate').value),0.00005);
item('recipe.learning_rate').value='0.0001';item('recipe.method').value='sft';
updateManagedRunFields();
assert.equal(item('model').value,'first');
assert.equal(item('recipe.learning_rate').value,'0.0001');
assert.equal(item('feedback_origin').disabled,true);
""")


def test_preview_copies_the_same_request_and_invalidates_on_change():
    run(r"""
(async()=>{
 const values={name:'adapter',source:'b'.repeat(64),model:'tiny','recipe.method':'sft',
   training_timeout_seconds:900,serving_seconds:900,serving_requests:5,
   'recipe.lora_rank':16,max_training_usd:'2',max_serving_usd:'1'};
 let dialog=$('#action-dialog'),form=$('#action-form'),events={},copied=[];
 dialog.open=true;dialog.addEventListener=(name,f)=>events[name]=f;
 form.addEventListener=(name,f)=>events[name]=f;form.reportValidity=()=>true;
 let preview={parentElement:{}},info={};
 document.createElement=()=>({isConnected:true,querySelector:k=>k==='pre'?preview:info});
 $('#action-fields').append=()=>{};
 for(const id of ['check-run','copy-run']) $('#'+id).addEventListener=(_,f)=>events[id]=f;
 const nav={clipboard:{writeText:async v=>copied.push(v)}};
 Object.defineProperty(globalThis,'navigator',{value:nav,configurable:true});
 globalThis.parseFields=()=>values;
 globalThis.notify=()=>{};
 responder=async (path,options)=>({request:JSON.parse(options.body),training_file:'train.sft.jsonl',
    compute_hold_usd:'3',inference_hold_usd:'0.05',reserved:false});
 addManagedPreview([], 'same-id', state.epoch);
 await events['check-run']();
 assert.equal(writes.length,1);assert.equal(writes[0].path,'/v1/managed-runs/prepare');
 assert.equal(writes[0].options.body,JSON.stringify(managedRunRequest(values,'same-id')));
 assert.equal($('#copy-run').hidden,false);await events['copy-run']();
 assert.deepEqual(JSON.parse(copied[0]),JSON.parse(writes[0].options.body));
 values['recipe.lora_rank']=8;events.input();
 assert.equal($('#copy-run').hidden,true);assert.equal(preview.textContent,'');
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const wait=events['check-run']();events.change();resolve({request:{id:'same-id'},reserved:false});
 await wait;assert.equal(preview.textContent,'');assert.equal(copied.length,1);
 assert.ok(writes.every(w=>w.path.endsWith('/prepare')));
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_compute_and_request_headroom_render_even_when_exhausted():
    run(r"""
const catalog={available:true, execution:'aws-sagemaker', synthetic_only:true,
  compute_allowance:{available_usd:'0.000001',active_runs:1,max_active_runs:1},
  inference_allowance:{enabled:true,remaining_requests:1}};
state.managed.catalog = catalog;
const display = managedAvailability();
assert.match(display,/\$0\.000001 available/);
assert.match(display,/At capacity/);
assert.match(display,/1 request left/);
assert.match(display,/Synthetic data only/);
catalog.compute_allowance.active_runs = 0;
catalog.inference_allowance.remaining_requests = 0;
assert.doesNotMatch(managedAvailability(),/At capacity/);
assert.match(managedAvailability(),/0 requests left/);
catalog.inference_allowance.enabled = false;
assert.match(managedAvailability(),/Paused/);
catalog.inference_allowance = null;
assert.match(managedAvailability(),/Unavailable/);
delete catalog.compute_allowance;
assert.equal(managedAvailability(),'');
""")


def test_allowances_round_up_and_only_supported_methods_and_feedback_are_submitted():
    run(r"""
assert.equal(managedCost('1',1),'0.000278');
assert.equal(managedCost('0.000001',1,'0.000001'),'0.000002');
assert.equal(managedCost('1.234567',86400,'0.000001'),'29.629609');
const c={models:[{name:'base',kind:'causal-lm',methods:['sft','grpo_env','dpo','reward','grpo']},
 {name:'score',kind:'reward-model',methods:['reward']}]};
assert.deepEqual(managedAllowedMethods(c,'base'),['sft','dpo','reward','grpo']);
assert.equal(managedModelOptions(c).length,1);
const values={name:'run',source:'a'.repeat(64),model:'base','recipe.method':'sft',
 'recipe.max_steps':80,'evaluation.max_samples':4,max_training_usd:'0.000001',
 max_serving_usd:'1.234567',training_timeout_seconds:120,serving_seconds:120,
 serving_requests:5,reward_model:'score',feedback_origin:'human',feedback_ref:'review-1'};
const sft=managedRunRequest(values,'client-id');
assert.deepEqual(sft.source,{kind:'datasets',id:'a'.repeat(64)});
assert.deepEqual(sft.recipe,{method:'sft',max_steps:80});
assert.equal(sft.max_serving_usd,'1.234567');
assert.ok(!('feedback_origin' in sft));assert.ok(!('reward_model' in sft));
const rl=managedRunRequest({...values,'recipe.method':'grpo'},'client-id');
assert.equal(rl.reward_model,'score');assert.ok(!('feedback_origin' in rl));
const reward=managedRunRequest({...values,'recipe.method':'reward'},'client-id');
assert.equal(reward.feedback_ref,'review-1');assert.ok(!('reward_model' in reward));
""")


def test_uncertain_submission_preserves_exact_request_and_never_automatically_retries():
    run(r"""
(async()=>{
 const body={id:record().id,name:'first',max_training_usd:'1.000001'};
 responder=async()=>{throw Error('lost response')};
 assert.equal(await submitManagedRun(body),null);assert.equal(writes.length,1);
 const exact=state.managed.pending.body;body.name='edited';
 await assert.rejects(submitManagedRun(body),/previous submission/);
 assert.equal(writes.length,1);
 responder=async()=>({});
 await submitManagedRun(null,true);assert.equal(state.managed.pending.body,exact);
 assert.equal(writes[1].options.body,exact);
 responder=async()=>{const e=Error('unavailable');e.status=409;throw e;};
 await submitManagedRun(null,true);
 assert.equal(state.managed.pending.body,exact);assert.equal(writes[2].options.body,exact);
 responder=async()=>record('queued');
 await submitManagedRun(null,true);
 assert.equal(writes[3].options.body,exact);assert.equal(state.managed.pending,null);
 assert.equal(state.managed.items.length,1);
 responder=async()=>{const e=Error('invalid budget');e.status=422;throw e;};
 await assert.rejects(submitManagedRun({id:'id-2'}),/invalid budget/);
 assert.equal(state.managed.pending,null);
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const delayed=submitManagedRun({id:'id-3'});
 state.epoch++;state.managed=newManagedState();resolve(record('queued'));await delayed;
 assert.deepEqual(state.managed.items,[]);assert.equal(state.managed.pending,null);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_polling_cannot_undo_stop_or_write_into_another_session_or_dialog():
    run(r"""
(async()=>{
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const r=record();state.selected={type:'managed-run',id:r.id,record:r};
 $('#detail-dialog').open=true;
 const view={id:r.id,epoch:1};managedPoll=view;
 const first=pollManagedRuns(view);await pollManagedRuns(view);assert.equal(reads.length,1);
 state.selected.record={...record('training',2),stop_requested:true};
 $('#managed-run-progress').innerHTML='Stopping';
 resolve(r);await first;assert.equal($('#managed-run-progress').innerHTML,'Stopping');
 assert.equal(timers.size,1);assert.equal(writes.length,0);
 const second=pollManagedRuns(view);stopManagedPolling();
 $('#managed-run-progress').innerHTML='Different dialog';resolve(record('serving',3));await second;
 assert.equal($('#managed-run-progress').innerHTML,'Different dialog');
 managedPoll=view;const third=pollManagedRuns(view);
 state.epoch++;state.managed=newManagedState();resolve(record('serving',4));await third;
 assert.equal($('#managed-run-progress').innerHTML,'Different dialog');
 assert.deepEqual(state.managed.items,[]);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_download_verifies_bytes_and_digest_and_rejects_unlisted_files():
    run(r"""
(async()=>{
 const r=record(),data=new Blob(['real weights']);
 const digest=await crypto.subtle.digest('SHA-256',await data.arrayBuffer());
 const sha=Buffer.from(digest).toString('hex');
 state.selected={type:'managed-run',id:r.id,manifest:{model:{files:{'model.safetensors':{bytes:data.size,sha256:sha}}}}};
 responder=async()=>data;
 await managedDownload(r.id,'merged/model.safetensors');assert.equal(saved.length,1);
 assert.equal(saved[0].name,'model.safetensors');
 assert.match(reads[0].path,/\/files\/merged\/model.safetensors$/);
 responder=async()=>new Blob(['fake weights']);
 await assert.rejects(managedDownload(r.id,'merged/model.safetensors'),/verification/);
 assert.equal(saved.length,1);
 await assert.rejects(managedDownload(r.id,'merged/../../private'),/manifest/);
 assert.equal(reads.length,2);
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const pending=managedDownload(r.id,'merged/model.safetensors');
 state.epoch++;resolve(data);await pending;assert.equal(saved.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_rendering_escapes_names_and_does_not_claim_streaming_metrics_or_rlhf():
    run(r"""
const r=record();r.request.name='<img src=x onerror=alert(1)>';
r.request.model='<script>bad</script>';state.managed.items=[r];
const html=managedRunTable();assert.ok(!html.includes('<img'));
assert.ok(html.includes('&lt;img'));assert.ok(html.includes('&lt;script>'));
const progress=managedProgressHTML(r);
assert.ok(!progress.includes('%'));assert.ok(!progress.includes('RLHF'));
assert.match(progress,/Awaiting result/);
const failed={...r,phase:'evaluation_failed',progress:{artifact:{},evaluation:{score:0,
 min_score:.9,passed:0,total:4,errors:0,metric:'exact_match'}}};
const result=managedProgressHTML(failed);
assert.match(result,/Model files/);assert.ok(!result.includes('Try model'));
assert.match(result,/0.0%/);assert.match(result,/90.0%/);
""")


def test_run_filters_combine_and_clear_without_losing_current_results():
    run(r"""
(async()=>{
 const first=record('training'),second=record('stopped'),third=record('serving');
 second.id='b'.repeat(32);second.request={...second.request,name:'support-v2',model:'other'};
 third.id='c'.repeat(32);third.request={...third.request,name:'support-v3'};
 state.managed.items=[first,second,third];
 state.managed.filter='active';state.managed.model='tiny';state.filter='support';
 assert.deepEqual(matchingManagedRuns().map(r=>r.id),[third.id]);
 assert.match(managedListSummary(),/1 run of 3/);
 state.managed.filter='inactive';assert.equal(matchingManagedRuns().length,0);
 assert.match(managedRunTable(),/No matching runs/);
 // New rows from polling use the same filters; they never reset a selected model.
 const next={...second,id:'d'.repeat(32),request:{...second.request,model:'tiny'}};
 upsertManagedRun(next);assert.equal(matchingManagedRuns()[0].id,next.id);
 await managedRunAction('managed-clear-filters',{dataset:{}});
 assert.equal(state.filter,'');assert.equal(state.managed.model,'');
 assert.equal(state.managed.filter,'all');assert.equal(matchingManagedRuns().length,4);
 const hostile={...first,request:{...first.request,model:'<img src=x>'}};
 state.managed.items=[hostile];assert.doesNotMatch(managedModelFilter(),/<img/);
 assert.match(managedModelFilter(),/&lt;img/);
 state.managed.items=Array(100).fill(first);assert.match(managedListSummary(),/Latest 100 loaded/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_try_model_from_training_rechecks_current_serving_eligibility():
    run(r"""
let navigated=[],selectedModel=null;
const refreshInference=async()=>{};
const resetInferenceConversation=model=>selectedModel=model;
const navigate=page=>navigated.push(page);
(async()=>{
 state.inference={pending:false,stream:true};state.selected={type:'managed-run',id:record().id};
 const model={id:record().id,name:'model',source:{},access:{allowed:true},
   serving:{available:false,model:'managed-model'}};
 responder=async path=>{assert.equal(path,`/v1/trained-models/${record().id}`);return model;};
 const target={dataset:{id:record().id}};
 await assert.rejects(managedRunAction('managed-inference',target),/not available/);
 assert.deepEqual(navigated,[]);
 model.serving.available=true;
 await managedRunAction('managed-inference',target);
 assert.deepEqual(navigated,['inference']);assert.equal(selectedModel,'managed-model');
 assert.equal(state.inference.stream,false);
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const pending=managedRunAction('managed-inference',target);
 state.selected=null;resolve(model);await pending;
 assert.equal(navigated.length,1);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_training_tabs_keep_drafts_reachable_without_compute_or_model_requests():
    run(r"""
const icon=()=>'<svg></svg>',plansOf=()=>[],planTable=()=>'',trainingMethods=()=>'';
const filterControl=label=>`<input placeholder="${label}">`;
trainingDraftTable=()=>'<button data-action="training-draft-open">saved-draft</button>';
state.trainingDrafts={items:[{id:'saved'}]};
let renders=0;const render=()=>{renders++;stopManagedPolling();};
(async()=>{
 let html=managedTrainingPage();
 assert.match(html,/data-action="training-draft-new"/);
 assert.doesNotMatch(html,/data-action="managed-new"/);
 assert.match(html,/Compute not connected/);
 assert.ok(html.indexOf('Compute not connected')<html.indexOf('No training runs yet'));
 assert.match(html,/Drafts <span class="tab-count">1/);
 state.filter='old-run-name';state.managed.filter='active';state.managed.model='tiny';
 await managedRunAction('managed-tab',{dataset:{value:'drafts'}});
 assert.equal(state.managed.tab,'drafts');assert.equal(state.filter,'');
 assert.equal($('[data-action="managed-tab"][data-value="drafts"]').focused,true);
 html=managedTrainingPage();assert.match(html,/saved-draft/);
 assert.match(html,/Search drafts/);assert.doesNotMatch(html,/Search runs/);
 paintManagedList();assert.match($('#filtered-table').innerHTML,/saved-draft/);
 await managedRunAction('managed-tab',{dataset:{value:'runs'}});
 assert.equal(state.managed.filter,'active');assert.equal(state.managed.model,'tiny');
 await managedRunAction('managed-tab',{dataset:{value:'invalid'}});
 assert.equal(state.managed.tab,'runs');assert.equal(renders,2);
 state.managed.catalog={available:true};assert.match(managedCreateButton(),/managed-new/);
 state.managed.pending={id:'pending'};assert.match(managedCreateButton(),/disabled/);
 state.managed.tab='drafts';assert.match(managedCreateButton(),/training-draft-new/);
 assert.equal(reads.length,0);assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_late_run_list_cannot_replace_drafts_and_run_polling_resumes_on_return():
    run(r"""
(async()=>{
 const pending=[];responder=()=>new Promise(resolve=>pending.push(resolve));
 const view={epoch:state.epoch};managedPoll=view;
 const read=pollManagedRuns(view);
 assert.equal(reads.length,2);
 state.managed.tab='drafts';$('#filtered-table').innerHTML='Saved draft';
 syncManagedPolling();assert.equal(managedPoll,null);
 pending[0]({available:true,models:[]});pending[1]({items:[record()]});
 await read;
 assert.equal($('#filtered-table').innerHTML,'Saved draft');
 assert.equal(state.managed.items.length,0);assert.equal(timers.size,0);
 state.managed.tab='runs';syncManagedPolling();assert.ok(managedPoll);
 assert.equal(timers.size,1);assert.equal(writes.length,0);
 stopManagedPolling();
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_draft_submission_keeps_exact_route_and_never_sends_bound_fields():
    run(r"""
(async()=>{
 const draft={id:'draft-id',digest:'reviewed',spec:{method:'reward',max_steps:42}};
 const values={name:'injected',source:'wrong',model:'other','recipe.method':'sft',
   'recipe.max_steps':99,'recipe.max_length':2048,feedback_origin:'human',feedback_ref:'review',
   max_training_usd:'1',max_serving_usd:'2'};
 const body=managedRunRequest(values,record().id,draft);
 assert.equal(body.expected_digest,'reviewed');
 assert.deepEqual(body.recipe,{max_length:2048});
 assert.equal(body.feedback_origin,'human');
 for (const key of ['name','source','model']) assert.ok(!(key in body));
 responder=async()=>{throw Error('lost reply')};
 const path='/v1/managed-runs/drafts/draft-id';
 await submitManagedRun(body,false,path);
 const saved=state.managed.pending.body;
 body.expected_digest='changed';
 responder=async()=>record('queued');
 await submitManagedRun(null,true,'/wrong-route');
 assert.equal(writes[1].path,path);assert.equal(writes[1].options.body,saved);
 assert.equal(state.managed.pending,null);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_draft_history_has_linked_runs_and_never_enables_stale_or_blocked_review():
    run(r"""
const d={id:'draft',digest:'current'},r=record();r.learning_draft={digest:'old',revision:1};
const ready={digest:'current',ready:true,blockers:[],items:[r]};
let html=draftManagedHTML(d,ready);
assert.match(html,/managed-open/);assert.match(html,/Earlier choices/);
assert.ok(!html.includes('disabled'));
html=draftManagedHTML(d,{...ready,digest:'old'});
assert.match(html,/disabled/);assert.match(html,/draft changed/);
html=draftManagedHTML(d,{...ready,ready:false,blockers:['<script>unsafe']});
assert.match(html,/disabled/);assert.ok(!html.includes('<script>'));assert.match(html,/&lt;script>/);
state.managed.pending={id:'pending'};
assert.match(draftManagedHTML(d,ready),/disabled/);
""")


def test_draft_availability_can_fail_without_hiding_saved_choices_and_stale_loads_are_ignored():
    run(r"""
(async()=>{
 const trainingOptions={sft:{short:'SFT'}};
 globalThis.trainingOptions=trainingOptions;
 const d={id:'draft',digest:'saved',revision:1,
   spec:{name:'draft',method:'sft',model_choice:'tiny',max_steps:42},
   source:null,missing:['Choose data'],ready_for_setup:false};
 let shown=[];globalThis.showDetail=(...v)=>shown.push(v);
 globalThis.rawDetails=()=>'';$('#action-dialog').close=()=>{};
 responder=async path=>{if(path.includes('/managed-runs/')) throw Error('offline');return d;};
 await inspectLearningDraft(d.id);
 assert.equal(shown.length,1);assert.match(shown[0][2],/Could not load training availability/);
 assert.match(shown[0][2],/42/);assert.match(shown[0][2],/Edit choices/);
 let pending=[];responder=()=>new Promise(r=>pending.push(r));
 const old=inspectLearningDraft(d.id);state.epoch++;
 pending[0](d);pending[1]({digest:'saved',items:[],blockers:[]});await old;
 assert.equal(shown.length,1);
 pending=[];
 const newer=inspectLearningDraft(d.id);managedOpening++;
 pending[0](d);pending[1]({digest:'saved',items:[],blockers:[]});await newer;
 assert.equal(shown.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_bound_form_shows_reviewed_choices_and_no_infrastructure_or_retyping_fields():
    run(r"""
(async()=>{
 globalThis.requireConnection=()=>true;globalThis.art=()=>[];
 const d={id:'draft',digest:'saved',revision:3,source:{name:'Reviewed records'},
   spec:{name:'inventory',method:'sft',model_choice:'tiny',max_steps:42}};
 const catalog={available:true,execution:'local-qualification',project:'inventory',
   compute_rate:{hourly_usd:'0',run_overhead_usd:'0'},models:[{name:'tiny',kind:'causal-lm',methods:['sft']}]};
 responder=async path=>path.endsWith('/catalog')?catalog:{digest:'saved',ready:true,blockers:[]};
 let displayed;
 globalThis.openForm=(title,description,fields,label,submit,options)=>{
   displayed={title,fields,options};const entries={};
   for(const f of fields) entries[f.name]={value:f.value||'',closest:()=>({hidden:false})};
   $('#action-form').elements={namedItem:name=>entries[name]};
 };
 await openManagedRun(d);
 assert.equal(displayed.title,'Review training run');
 for (const name of ['name','source','model','recipe.method','recipe.max_steps',
                     'context','namespace'])
   assert.ok(!displayed.fields.some(f=>f.name===name));
 assert.match(displayed.options.extra,/Revision 3/);assert.match(displayed.options.extra,/42/);
 assert.match(displayed.options.extra,/Reviewed records/);
 assert.match(displayed.options.extra,/tiny/);
 responder=async path=>path.endsWith('/catalog')?catalog:{digest:'newer',ready:true};
 await assert.rejects(openManagedRun(d),/draft changed/);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_draft_model_choices_support_native_methods_and_preserve_unavailable_selections():
    run(r"""
const catalog={models:[
 {name:'base',kind:'causal-lm',methods:['sft','dpo']},
 {name:'tools',kind:'causal-lm',methods:['sft_env','grpo_env']},
 {name:'scorer',kind:'reward-model',methods:['reward']}]};
assert.deepEqual(learningDraftModelChoices(catalog,'sft').map(o=>o.value),['','base',manualDraftModel]);
assert.deepEqual(learningDraftModelChoices(catalog,'sft_env').map(o=>o.value),['','tools',manualDraftModel]);
assert.deepEqual(learningDraftModelChoices(catalog,'reward').map(o=>o.value),['',manualDraftModel]);
const changed=learningDraftModelChoices(catalog,'grpo_env','base');
assert.equal(changed.find(o=>o.value==='base').label,'base · Saved choice');
const unknown=learningDraftModelChoices(null,'sft','org/model@revision');
assert.equal(unknown[1].value,'org/model@revision');
assert.equal(learningDraftModelValue({model_choice:'base',custom_model_choice:'ignored'}),'base');
assert.equal(learningDraftModelValue({model_choice:'',custom_model_choice:'ignored'}),null);
assert.equal(learningDraftModelValue({model_choice:manualDraftModel,
 custom_model_choice:' org/model@revision '}),'org/model@revision');
assert.throws(()=>learningDraftModelValue({model_choice:manualDraftModel,
 custom_model_choice:'  '}),/Choose later/);
""")


def test_draft_model_refresh_preserves_edits_and_is_safe_when_offline_or_superseded():
    run(r"""
(async()=>{
 const manualLabel={hidden:false},hint={textContent:''};
 const select={value:'base',innerHTML:''};
 const form=$('#action-form');form.dataset.learningDraft='true';
 form.elements={model_choice:select,method:{value:'sft'},
   custom_model_choice:{value:'org/model@revision',closest:()=>manualLabel}};
 $('#action-dialog').open=true;
 const catalog={available:false,models:[{name:'base',kind:'causal-lm',methods:['sft']}]};
 const view={select,hint,epoch:state.epoch,catalog:null,loading:true,failed:false};
 learningDraftModels=view;
 let resolve;responder=()=>new Promise(r=>resolve=r);
 const refresh=loadLearningDraftModels(view);
 // A pending catalog response must not replace the user's newer manual choice.
 select.value=manualDraftModel;
 updateLearningDraftModels();
 assert.equal(manualLabel.hidden,false);assert.equal(form.elements.custom_model_choice.required,true);
 resolve(catalog);await refresh;
 assert.equal(select.value,manualDraftModel);
 assert.equal(form.elements.custom_model_choice.value,'org/model@revision');
 assert.match(hint.textContent,/Registration is checked/);
 select.value='base';updateLearningDraftModels();
 assert.equal(manualLabel.hidden,true);assert.equal(form.elements.custom_model_choice.disabled,true);
 assert.match(hint.textContent,/Compute is offline/);
 form.elements.method.value='dpo';updateLearningDraftModels();
 assert.match(select.innerHTML,/value="base" selected/);
 assert.match(hint.textContent,/isn’t registered for this method/);
 // Failed refreshes still permit a draft and never erase an existing selection.
 responder=async()=>{throw Error('offline')};
 await loadLearningDraftModels(view);
 assert.equal(select.value,'base');assert.match(hint.textContent,/still save your draft/);
 // The next response cannot mutate a new form, session, or closed dialog.
 for(const change of [()=>{form.elements.model_choice={value:'another'};},
                     ()=>{state.epoch++;},()=>{$('#action-dialog').open=false;},
                     ()=>{form.dataset.learningDraft='';},()=>{online=false;}]){
   form.elements.model_choice=select;form.dataset.learningDraft='true';
   $('#action-dialog').open=true;online=true;view.epoch=state.epoch;
   hint.textContent='keep';state.managed.catalog=null;
   responder=()=>new Promise(r=>resolve=r);
   const pending=loadLearningDraftModels(view);change();resolve(catalog);await pending;
   assert.equal(hint.textContent,'keep');assert.equal(state.managed.catalog,null);
 }
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_serve_again_uses_only_the_latest_quote_and_preserves_interrupted_submission():
    run(r"""
let send, changed, fields={}, waiting;
function openForm(title, description, inputs, action, submit) {
 assert.equal(action,'Start serving');
 send=submit;
 for(const field of inputs) fields[field.name]={value:field.value,checkValidity:()=>true,
     addEventListener:(event,handler)=>{changed=handler;}};
 $('#action-form').elements={namedItem:name=>fields[name]};
 $('#action-dialog').open=true; $('#action-dialog').close=function(){this.open=false};
 $('#serving-cost').isConnected=true;
}
function render(){}
function notify(){}
(async()=>{
 const parent=record('stopped'), id=parent.id;
 state.managed.catalog={execution:'aws-sagemaker',available:true,time_limits:{serving_seconds:900}};
 parent.progress={artifact:{kind:'causal-lm'},evaluation:{gate_passed:true,score:1,min_score:1}};
 assert.match(managedProgressHTML(parent),/Serve again/);
 const path='/v1/managed-runs/'+id+'/serve';
 const quote={run_id:id,action:'start',idle_seconds:120,
   original_startup_ms:309000,max_concurrency:3,
  serving_seconds:900,serving_requests:5,max_serving_usd:'1.236250',
  inference_reserve_per_request_usd:'0.01',quote_sha256:'b'.repeat(64)};
 responder=()=>new Promise(resolve=>{waiting=resolve});
 const opened=openSavedServing(id);
 assert.equal($('#action-submit').disabled,true);
 fields.serving_requests.value=3;changed();
 await assert.rejects(send({serving_seconds:900,serving_requests:3}),/current cost/);
 responder=async()=>({...quote,serving_requests:3,quote_sha256:'c'.repeat(64)});
 await [...timers.values()].at(-1)();
 waiting(quote);await opened;
 assert.equal($('#action-submit').disabled,false);
 assert.match($('#serving-cost').textContent,/1.23625/);
 assert.match($('#serving-facts').innerHTML,/5m 09s/);
 assert.match($('#serving-facts').innerHTML,/Up to 3/);
 assert.ok($('#serving-cost').textContent.includes("$0.03 request hold"));
 assert.equal(writes.length,0);
 assert.equal(reads[1].path,path+'?serving_seconds=900&serving_requests=3&idle_seconds=120&prefer_warm=true');
 responder=async()=>{throw Error('interrupted')};
 await assert.rejects(send({serving_seconds:900,serving_requests:3,idle_seconds:30}),
   /current cost/);
 await send({serving_seconds:900,serving_requests:3,idle_seconds:120});
 const body=JSON.parse(writes[0].options.body);
 assert.equal(body.idle_seconds,120);
 assert.equal(body.quote_sha256,'c'.repeat(64));
 assert.equal(body.serving_requests,3);
 assert.equal(writes[0].path,path);
 await assert.rejects(openSavedServing(id),/previous submission/);
 await submitManagedRun(null,true);
 assert.deepEqual(writes[0],writes[1]);
})().catch(e=>{console.error(e);process.exitCode=1});
""")


def test_serving_performance_and_warm_session_shortcut_use_real_measurements():
    run(r"""
const p=record("stopped");
state.managed.catalog={available:true,execution:"aws-sagemaker"};
p.progress={artifact:{kind:"causal-lm"},evaluation:{gate_passed:true,score:1,min_score:0.9}};
assert.equal(managedPerformance(p.progress),"");
const active={...record("serving"),serving_from:p.id,id:"b".repeat(32)};
active.progress={endpoint_startup_ms:309456,endpoint:{max_concurrency:4},
 lease_expires_at:Date.now()/1000+120, evaluation:{worker_metrics:{runtime_load_ms:15470,
 weights_load_ms:3310,peak_allocated_bytes:1610612736,internal:"private"}}};
state.managed.items=[active,p];
const live=managedProgressHTML(p);
assert.match(live,/managed-inference" data-id="b{32}"/);
assert.doesNotMatch(live,/Serve again/);
active.stop_requested=true;
assert.doesNotMatch(managedProgressHTML(p),/managed-inference/);
const perf=managedPerformance(active.progress);
const values=["309.46 s","15.47","3.31 s","1.50 GiB","Concurrent request limit: 4"];
for (const expected of values) assert.ok(perf.includes(expected),perf);
assert.doesNotMatch(perf,/private/);
""")


def test_policy_picker_filters_dataset_and_model_and_reward_skips_serving():
    run(r"""
const catalog={reward_models:[
  {name:"reward-123",run_id:"123",label:"score",feedback_origin:"synthetic",
   dataset:"abc",models:["small"]}]};
assert.equal(managedRewards(catalog,"abc","large").length,0);
assert.equal(managedRewards(catalog,"xyz","small").length,0);
assert.deepEqual(managedRewards(catalog,"abc","small"),
  [{value:"reward-123",label:"score · synthetic · 123"}]);
const values={name:"score",source:"abc",model:"small","recipe.method":"reward",
  max_training_usd:"1",max_serving_usd:"10",feedback_origin:"synthetic",feedback_ref:"pair-1"};
const body=managedRunRequest(values,"id");
assert.equal(body.max_serving_usd,"0");
assert.equal(body.feedback_ref,"pair-1");
assert.equal(managedLearningRate("grpo"),0.000005);
assert.ok(!("reward_model" in body));
""")


def test_gpu_estimates_distinguish_fallback_hourly_rate_from_recorded_charge():
    run(r"""
const r = record();
r.compute = [{stage:"training",reserved_usd:"1.5",held_usd:"1.5",recorded_charge_usd:null}];
assert(!managedComputeHTML(r).includes("billable seconds"));
r.compute_estimates = {
  training:{instance:"ml.g5.xlarge",hourly_usd:"1.408",estimated_usd:"0.140800"},
  serving:{instance:"ml.g6.xlarge",hourly_usd:"1.1267"}
};
const html=managedComputeHTML(r);
assert(html.includes("ml.g5.xlarge · $1.408/h · $0.1408 est."));
assert(html.includes("ml.g6.xlarge · $1.1267/h</p>"));
assert(html.includes("Unrecorded") && html.includes("Held"));
assert(html.includes("startup through cleanup"));
""")


def test_saved_session_timer_uses_the_real_lease_and_rate():
    run(r"""
const r=record("candidate");
r.serving_from="a".repeat(32);
r.created_at=new Date(Date.now()-81000).toISOString();
r.progress={lease_expires_at:Date.now()/1000+647,provider_status:"loading_model"};
assert.match(managedProgressHTML(r),/Starting GPU/);
assert.match(sessionTiming(r),/1m 21s/);
assert.match(sessionTiming(r),/10m 47s/);
r.phase="serving";r.progress.endpoint_startup_ms=265500;
r.compute_estimates={serving:{hourly_usd:'1.515'}};
assert.match(sessionTiming(r),/4m 26s/);
assert.ok(sessionTiming(r).includes("$1.515/h"));
r.stop_requested=true;assert.equal(sessionTiming(r),"");
""")
