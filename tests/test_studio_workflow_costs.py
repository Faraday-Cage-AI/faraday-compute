"""Cost-plan rendering and async form boundaries using the shipped JavaScript."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/workflow-costs.js").read_text()
    prelude = r"""
const assert=require('node:assert/strict');
let managedOpening=0,online=true,form=null,shows=0;
const state={epoch:1},elements={'#detail-dialog':{open:true,scrollTop:0},
 '#action-form':{dataset:{}}};
const $=s=>elements[s],connected=()=>online;
const esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;')
 .replaceAll('>','&gt;').replaceAll('"','&quot;');
const button=(label,action,attrs='')=>`<button data-action="${action}" ${attrs}>${label}</button>`;
const rawDetails=()=>'',json=JSON.stringify,writes=[],reads=[],downloads=[];
let responder=async()=>{throw Error('No model or compute call is allowed');};
const api=async path=>{reads.push(path);return responder(path);};
const post=async(path,body)=>{writes.push({path,body});return responder(path,body);};
const saveBlob=(blob,name)=>downloads.push(name);
const showDetail=(title,label,html)=>{
 managedOpening++;shows++;elements['#detail-dialog'].open=true;
 elements['#workflow-cost-opening']=html.includes('id="workflow-cost-opening"')?{}:null;
 const id=html.match(/data-run-id="([^"]*)"/);
 elements['#workflow-cost-view']=id?{dataset:{runId:id[1]}}:null;
};
const openForm=(title,description,fields,label,submit)=>{
 managedOpening++;form={title,fields,submit};
};
function fixture(){
 return {basis:{run_id:'run-id',digest:'basis-digest',active:false,
 evidence_kind:'synthetic',partition:'dev',models:[{endpoint:'baseline',passed:1,
 measured_trials:2,independent_tasks:2,inference_per_task_usd:'0.01'}]},
 revision:0,stale:false,record:null,fields:[{key:'training_usd',label:'Training',unit:'setup'}],
 spec:{monthly_tasks_low:100,monthly_tasks_expected:1000,monthly_tasks_peak:10000,
 amortization_months:12,models:[{endpoint:'baseline',training_usd:null,
 inference_billing:'request_charges',reference:'',price_date:null}]},
 projection:{rows:[{endpoint:'baseline',inference_billing:'request_charges',
 no_passing_trials:false,missing:['training_usd'],scenarios:[{name:'expected',
 monthly_attempts:1000,monthly_usd:null,entered_monthly_subtotal_usd:null,
 usd_per_passing_task:null}]}]}};
}
function open(){const view={id:'run-id',epoch:1,data:fixture()};
 renderWorkflowCosts(view);return view;}
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + "\n" + script],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_unknown_stale_and_zero_costs_remain_distinct_and_references_are_escaped():
    run(r"""
for(const value of [null,undefined,'',false,{},'NaN'])
 assert.equal(workflowCostMoney(value),'Unknown');
assert.equal(workflowCostMoney('0'),'$0');
assert.match(workflowCostMoney('0.000000000001'),/&lt;/);
const data=fixture();let html=workflowCostContent(data);
assert.match(html,/Unknown/);assert.doesNotMatch(html,/\$0 entered/);
data.stale=true;data.spec.models[0].reference='<img src=x onerror=alert(1)>';
html=workflowCostContent(data);assert.match(html,/Totals are hidden/);
assert.match(html,/&lt;img/);assert.ok(!html.includes('<img'));
data.projection.rows[0].scenarios[0].monthly_usd='0.000000';
assert.match(workflowCostContent(data),/\$0/);
assert.equal(writes.length,0);assert.equal(reads.length,0);
""")


def test_closed_replaced_or_disconnected_dialogs_never_reopen_from_late_reads():
    run(r"""
(async()=>{
 let resolve;responder=()=>new Promise(r=>resolve=r);
 let pending=showWorkflowCosts('run-id');$('#detail-dialog').open=false;
 resolve(fixture());await pending;assert.equal($('#detail-dialog').open,false);
 pending=showWorkflowCosts('run-id');showDetail('Other','Other','Another report');
 const count=shows;resolve(fixture());await pending;assert.equal(shows,count);
 pending=showWorkflowCosts('run-id');state.epoch++;online=false;
 const disconnected=shows;resolve(fixture());await pending;assert.equal(shows,disconnected);
 assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_forms_save_current_revision_clear_blank_fields_and_do_not_dispatch():
    run(r"""
(async()=>{
 const view=open();editWorkflowModelCosts(view,'baseline');
 assert.ok(form.fields.find(f=>f.name==='training_usd'));
 responder=async(path,body)=>{
  assert.equal(path,'/v1/environments/reports/run-id/cost-plan');
  assert.equal(body.basis_digest,'basis-digest');assert.equal(body.expected_revision,0);
  assert.equal(body.spec.models[0].training_usd,null);
  return {...fixture(),revision:1};
 };
 await form.submit({price_date:'2026-12-10',reference:'Internal estimate',
  inference_billing:'request_charges'});
 assert.equal(view.data.revision,1);assert.equal(writes.length,1);
 editWorkflowCostVolumes(view);
 await assert.rejects(form.submit({monthly_tasks_low:5,monthly_tasks_expected:2,
  monthly_tasks_peak:10}),/increasing order/);
 assert.equal(writes.length,1);
 online=false;await assert.rejects(saveWorkflowCosts(view,view.data.spec),/Reopen/);
 assert.equal(writes.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_late_save_does_not_replace_another_form_and_late_export_does_not_download():
    run(r"""
(async()=>{
 const view=open();let resolve;responder=()=>new Promise(r=>resolve=r);
 const pending=saveWorkflowCosts(view,view.data.spec);
 openForm('Another form','',[],'Save',()=>{});const count=shows;
 resolve({...fixture(),revision:1});await pending;assert.equal(shows,count);
 assert.equal(view.data.revision,0);
 const exportPending=workflowCostAction('env-cost-history',{dataset:{}});
 showDetail('Other','Other','Another report');resolve({items:[]});await exportPending;
 assert.equal(downloads.length,0);assert.equal(writes.length,1);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
