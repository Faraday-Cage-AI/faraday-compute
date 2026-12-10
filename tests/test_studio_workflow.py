"""Exercise navigation races and honest next actions in the shipped workflow view."""

import subprocess
from pathlib import Path


def run(script):
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    source += Path("src/faraday_compute/studio/environment-workflow.js").read_text()
    prelude = r"""
const assert = require('node:assert/strict');
const state={epoch:1}, nodes={'#detail-dialog':{open:true}}, pending=[];
const $=s=>nodes[s], esc=v=>String(v??'').replaceAll('<','&lt;').replaceAll('"','&quot;');
const budgetMoney=v=>'$'+Number(v).toFixed(2);
const short=v=>v.slice(0,10), badge=esc, timestamp=esc, labelStatus=esc,
 kv=JSON.stringify, rawDetails=()=>'';
const button=(name,action,attrs='')=>`<button data-action="${action}" ${attrs}>${name}</button>`;
let rendered='';
const showDetail=(title,label,html)=>{rendered=html;nodes['#detail-dialog'].open=true;
 nodes['#environment-opening']=html.includes('id="environment-opening"')?{}:undefined;};
const api=(path,options)=>new Promise((resolve,reject)=>{assert.equal(options,undefined);
 pending.push({path,resolve,reject});});
const collection=()=>({items:[],errors:[],truncated:false,unreadable_records:false});
const activity=()=>({source_eligibility:{usable:true,state:'independent',reason:'Independent'},
 comparisons:collection(),drafts:collection(),plans:collection(),compute:{cluster_configured:false},checked_at:'now'});
const environment=(id)=>({id,spec:{name:id,source_ref:'source'},
 policy:{approved_by:'reviewer',rights_ref:'approval',principals:['operator'],
 allowed_uses:['training','evaluation']},
 counts:{train:2,dev:1,test:1},group_counts:{train:2,dev:1,test:1},tool_names:[],
 metric:'exact_match',files:{},boundary:'Recorded only',evidence_kind:'synthetic'});
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_navigation_ignores_closed_old_and_disconnected_reads():
    run(r"""
(async()=>{
 const first=inspectEnvironment('first');const second=inspectEnvironment('second');
 pending[2].resolve(environment('second'));
 pending[3].resolve(activity());await second;
 const current=rendered;assert.equal(state.selected.id,'second');
 pending[0].resolve(environment('first'));
 pending[1].resolve(activity());await first;
 assert.equal(rendered,current);assert.equal(state.selected.id,'second');
 const third=inspectEnvironment('third');nodes['#detail-dialog'].open=false;
 pending[4].resolve(environment('third'));
 pending[5].resolve(activity());await third;
 assert.equal(nodes['#detail-dialog'].open,false);assert.equal(state.selected.id,'second');
 const fourth=inspectEnvironment('fourth');state.epoch++;
 pending[6].resolve(environment('fourth'));
 pending[7].resolve(activity());await fourth;
 assert.equal(state.selected.id,'second');
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_failed_activity_keeps_data_and_failed_data_offers_retry():
    run(r"""
(async()=>{
 const first=inspectEnvironment('first');
 pending[0].resolve(environment('first'));
 pending[1].reject(Error('offline'));await first;
 assert.match(rendered,/Could not load this workflow/);
 assert.match(rendered,/Data, tools and training files/);
 assert.equal(state.selected.id,'first');
 const second=inspectEnvironment('second');
 pending[2].reject(Error('private-error'));
 pending[3].resolve(activity());await second;
 assert.match(rendered,/could not be loaded/);
 assert.match(rendered,/Try again/);
 assert.doesNotMatch(rendered,/private-error/);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")


def test_next_actions_respect_permissions_incomplete_data_and_existing_runs():
    run(r"""
const e=environment('env'), a=activity();
assert.match(workflowNextStep(e,a).action,/env-compare/);
a.comparisons.items.push({id:'run',state:'running'});
assert.match(workflowNextStep(e,a).action,/Follow comparison/);
a.comparisons.items[0].state='interrupted';
assert.match(workflowNextStep(e,a).action,/Review latest comparison/);
a.comparisons.errors.push({id:'missing'});
assert.match(workflowNextStep(e,a).action,/Refresh workflow/);
a.source_eligibility.usable=false;
assert.equal(workflowNextStep(e,a).action,'');
assert.match(workflowNextStep(e,a).title,/permissions/);
""")


def test_partial_synthetic_results_cost_holds_and_plan_state_are_not_success():
    run(r"""
const e=environment('env'), a=activity();
a.comparisons.items=[{id:'run',state:'interrupted',split:'dev',protocol:'native_tools',evidence_kind:'synthetic',models:['<script>'],created_at:'today',summary:[{model:'<script>',passed:1,planned_cases:5,completed_cases:2,coverage_gaps:1}],request_costs:{held_usd:'0.10',recorded_charges_usd:'0',awaiting_charge_review:2,unrecorded_accounting:0}}];
a.drafts.items=[{id:'draft',spec:{name:'<script>',method:'sft_env'},revision:2,missing:[],plan_id:null}];
a.plans.items=[{id:'plan',name:'draft',method:'sft_env',status:'submitted',draft_revision:1,compute_budget:{max_compute_usd:2}}];
a.drafts.truncated=true;
const html=environmentWorkflow(e,a);
assert.match(html,/1 \/ 5 tasks passed · 2 evaluated/);assert.match(html,/awaiting charge review/);
assert.match(html,/Provider bill not verified/);assert.match(html,/submitted/);
assert.match(html,/latest 50 learning drafts/);assert.doesNotMatch(html,/<script>/);
assert.match(html,/Resume draft/);assert.match(html,/Review job plan/);
assert.match(html,/Training compute<\/h3><p>Not configured/);
a.compute.cluster_configured=true;
assert.match(environmentWorkflow(e,a),/Configured · readiness not checked/);
""")
