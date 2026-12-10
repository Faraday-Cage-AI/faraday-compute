"""Exercise shipped criteria UI, stale responses and the no-dispatch save boundary."""

import subprocess
from pathlib import Path


def run(script):
    source = "\n".join(
        Path("src/faraday_compute/studio", f).read_text()
        for f in ("environments.js", "workflow-evaluations.js")
    )
    prelude = r"""
const assert=require('node:assert/strict');
let managedOpening=0,online=true,form=null,shows=0,rendered=null;
const state={epoch:1,environmentPreview:null};
const elements={'#detail-dialog':{open:true},
 '#action-dialog':{open:false},
 '#action-form':{dataset:{}}};
const $=s=>elements[s],connected=()=>online;
const esc=v=>String(v??'')
 .replaceAll('&','&amp;')
 .replaceAll('<','&lt;')
 .replaceAll('>','&gt;')
 .replaceAll('"','&quot;');
const button=(name,action,attrs='')=>`<button data-action="${action}" ${attrs}>${name}</button>`;
const date=String,short=String,json=JSON.stringify,labelStatus=String;
const slugField=(name,label,value)=>({name,label,value});
const crypto={randomUUID:()=> 'rules-request'};
const writes=[],reads=[],downloads=[];
const saveBlob=(blob,name)=>downloads.push(name);
let responder=async()=>{throw Error('Unexpected request');
};
const api=async path=>{reads.push(path);
return responder(path);
};
const post=async(path,body)=>{writes.push({path,body});
return responder(path,body);
};
const showDetail=(title,label,html)=>{managedOpening++;
shows++;
rendered=html;
elements['#detail-dialog'].open=true;
 elements['#workflow-rules-loading']=html.includes('workflow-rules-loading')?{}:null;
};
const openForm=(title,description,fields,label,submit)=>{managedOpening++;
form={title,fields,submit};
elements['#action-dialog'].open=true;
};
function fixture(){return {test_used:false,policies:[],cost_plans:[],
 task_set:{tasks:[{id:'task1',group:'group1',tools:['erp.lookup']},
 {id:'task2',group:'group2',tools:['code.read']}]},
 tasks:[{id:'task1',label:'Order review'},
 {id:'task2',label:'Code review'}]};
}
function preview(){const p={id:'environment',started:false,
 plan:{environment_id:'environment',
 spec:{split:'test',models:['baseline'],max_cases:2},approval_digest:'approved'}};
 state.environmentPreview=p;
return p;
}
function values(){return {name:'final-test',min_pass_rate:90,min_independent_groups:2,
 independence_ref:'Reviewed',independence_reviewed:true,critical_tasks:['task1']};
}
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_closed_replaced_or_disconnected_rule_reads_never_reopen():
    run(r"""
(async()=>{
 let resolve;
responder=()=>new Promise(r=>resolve=r);
 let pending=showWorkflowRules('environment');
$('#detail-dialog').open=false;
 resolve(fixture());
await pending;
assert.equal($('#detail-dialog').open,false);
 pending=showWorkflowRules('environment');
showDetail('Other','','Other');
const count=shows;
 resolve(fixture());
await pending;
assert.equal(shows,count);
 pending=showWorkflowRules('environment');
state.epoch++;
online=false;
 const disconnected=shows;
resolve(fixture());
await pending;
assert.equal(shows,disconnected);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);
process.exitCode=1;
});
""")


def test_save_freezes_explicit_fields_with_stable_id_and_only_opens_preview():
    run(r"""
(async()=>{
 const p=preview();
responder=async()=>fixture();
await freezeWorkflowCriteria();
 assert.ok(form.fields.find(f=>f.name==='independence_reviewed').required);
 assert.ok(!form.fields.find(f=>f.name==='independence_reviewed').value);
 let saved=null;
responder=async(path,body)=>{
   if(path.endsWith('evaluation-policies')){saved=body;
return {id:'rule-id',comparison:p.plan.spec};
}
   if(path.endsWith('benchmark-plan'))return {spec:body};
   throw Error('No run may be submitted');
 };
 showEnvironmentPreview=(id,plan)=>{rendered={id,plan};
};
 await form.submit({...values(),tool_0:80,max_rollout_p95_ms:100});
 assert.equal(saved.id,'rules-request');
assert.equal(saved.approved_plan,'approved');
 assert.equal(saved.criteria.min_pass_rate,'0.900000');
 assert.equal(saved.criteria.tool_slices[0].min_pass_rate,'0.800000');
 assert.equal(saved.criteria.max_rollout_p95_ms,100);
 assert.equal(rendered.plan.spec.evaluation_policy_id,'rule-id');
 assert.deepEqual(writes.map(w=>w.path),['/v1/environments/environment/evaluation-policies',
 '/v1/environments/environment/benchmark-plan']);
 await form.submit(values());
assert.equal(writes[2].body.id,'rules-request');
})().catch(e=>{console.error(e);
process.exitCode=1;
});
""")


def test_used_test_and_replaced_save_cannot_advance_the_form():
    run(r"""
(async()=>{
 preview();
responder=async()=>({...fixture(),test_used:true});
 await assert.rejects(freezeWorkflowCriteria(),/already used/);
assert.equal(form,null);
 responder=async()=>fixture();
await freezeWorkflowCriteria();
 let resolve;
responder=()=>new Promise(r=>resolve=r);
 const pending=form.submit(values());
showDetail('Elsewhere','','Other');
 resolve({id:'rules',comparison:state.environmentPreview.plan.spec});
await pending;
 assert.equal(writes.length,1);
assert.equal(rendered,'Other');
})().catch(e=>{console.error(e);
process.exitCode=1;
});
""")


def test_cost_plan_requires_ceiling_and_blank_does_not_select_first_plan():
    run(r"""
(async()=>{
 preview();
responder=async()=>({...fixture(),
 cost_plans:[{run_id:'dev',revision:1,digest:'costs',spec:{models:[{endpoint:'baseline'}]}}]});
 await freezeWorkflowCriteria();
 await assert.rejects(form.submit({...values(),cost_plan:'0'}),/together/);
assert.equal(writes.length,0);
 responder=async(path,body)=>path.endsWith('evaluation-policies')
 ?{id:'rules',comparison:body.comparison}:{spec:body};
 showEnvironmentPreview=()=>{};
 await form.submit({...values(),cost_plan:''});
assert.equal(writes[0].body.criteria.cost_plan,undefined);
 await form.submit({...values(),cost_plan:'0',max_cost_per_pass_usd:0});
 assert.equal(writes[2].body.criteria.max_cost_per_pass_usd,'0');
 assert.deepEqual(writes[2].body.criteria.cost_plan,{run_id:'dev',revision:1,digest:'costs'});
})().catch(e=>{console.error(e);
process.exitCode=1;
});
""")


def test_results_distinguish_unavailable_incomplete_failed_and_escape_references():
    run(r"""
assert.equal(workflowEvaluationResults({}), '');
assert.match(workflowEvaluationResults({evaluation:{state:'unavailable'}}),/unavailable/);
const result={state:'assessed',name:'<script>bad</script>',policy:{id:'rules'},
 evidence_kind:'synthetic',exploratory:true,
 independence_ref:'<img src=x>',rows:[{endpoint:'baseline',state:'incomplete',
 checks:[{key:'full_cost_per_pass_usd',actual:null,limit:'0.01',state:'unknown'}]}]};
let html=workflowEvaluationResults({evaluation:result});
assert.match(html,/Incomplete/);
assert.match(html,/Unknown/);
assert.match(html,/Exploratory/);
assert.doesNotMatch(html,/<script>|<img/);
assert.match(html,/&lt;img/);
result.rows[0].state='failed';
html=workflowEvaluationResults({evaluation:result});
assert.match(html,/Criteria not met/);
result.rows[0].state='passed';
html=workflowEvaluationResults({evaluation:result});
assert.match(html,/Criteria met/);
assert.equal(writes.length,0);
""")


def test_used_final_partition_has_no_new_run_approval_control():
    run(r"""
const p=preview();
p.plan.test_used=true;
assert.match(workflowRulesPreview(p.plan),/Final test already used/);
assert.doesNotMatch(workflowRulesPreview(p.plan),/env-rules-freeze/);
""")
