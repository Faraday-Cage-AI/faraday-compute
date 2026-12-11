"""List navigation preserves the origin and permission boundaries of saved work."""

import subprocess
from pathlib import Path


def run(script):
    studio = Path("src/faraday_compute/studio/studio.js").read_text()
    source = Path("src/faraday_compute/studio/console-lists.js").read_text()
    environments = Path("src/faraday_compute/studio/environments.js").read_text()
    source += environments[: environments.index("async function inspectEnvironment(")]
    source += environments[
        environments.index("function startModelComparison(") : environments.index(
            "function compareEnvironment("
        )
    ]
    source += studio[studio.index("function heading(") : studio.index("function readiness(")]
    source += studio[
        studio.index("function reportTable(") : studio.index("function deploymentPage(")
    ]
    prelude = r"""
const assert = require('node:assert/strict');
const esc = v => String(v ?? '').replaceAll('&','&amp;')
 .replaceAll('<','&lt;').replaceAll('"','&quot;');
const short = v => String(v || '').slice(0,10), icon = () => '', badge = esc, labelStatus = esc;
const button = (name,action,attrs='') =>
 `<button data-action="${action}" ${attrs}>${name}</button>`;
const state = {page:'environments', filter:'', consoleLists:newConsoleLists(),
 environments:{items:[],errors:[]}, environmentReports:[], endpoints:[{config:{name:'candidate'}}],
 dataTab:'snapshots', plans:[], reports:[]};
const artifacts = {snapshots:[], datasets:[]}, art = kind => artifacts[kind];
let writes=0, renders=0, navigation='', compared='', choices='';
const api = () => {writes++; throw Error('List controls cannot make requests');};
const render=()=>renders++, navigate=page=>navigation=page, compareEnvironment=id=>compared=id;
const showDetail=(title,label,html)=>choices=html;
const nodes={}, $=key=>nodes[key] ||= {innerHTML:'',value:'',focus(){this.focused=true;}};
const document={querySelectorAll:()=>[]};
const environment=(id,name,origin='synthetic',usable=true)=>({id,name,evidence_kind:origin,
 counts:{train:32,dev:10,test:18},tool_names:['erp.get_order','code.read_function'],
 source_eligibility:{usable}});
const report=(id,environment_id,status='completed')=>({id,status,created_at:'2026-12-10T00:00:00Z',
 plan:{environment_id,evidence_kind:'synthetic',maximum_model_requests:24,
 spec:{models:['base','candidate'],split:'dev'}},responses_received:20});
"""
    result = subprocess.run(
        ["node", "-e", prelude + source + script], capture_output=True, text=True, timeout=10
    )
    assert result.returncode == 0, result.stderr


def test_environment_filters_keep_blocked_records_visible_and_escape_names():
    run(r"""
state.environments.items=[environment('a','erp-review'),environment('b','<script>','customer',false)];
state.filter='ERP';assert.equal(matchingEnvironments().length,2);
state.consoleLists.environments.origin='customer';
const html=environmentTable(matchingEnvironments());
assert.match(html,/&lt;script>/);assert.doesNotMatch(html,/<script>/);
assert.match(html,/Source blocked/);assert.match(html,/data-action="env-open"/);
assert.match(html,/data-action="env-compare"[^>]*disabled/);
state.filter='missing';assert.equal(matchingEnvironments().length,0);
assert.match(environmentTable(matchingEnvironments()),/No matching environments/);
assert.doesNotMatch(environmentTable(matchingEnvironments()),/Try an example/);
consoleListAction('console-clear',{});
assert.equal(matchingEnvironments().length,2);assert.equal(state.filter,'');
assert.equal($('#table-filter').focused,true);assert.equal(writes,0);
""")


def test_comparison_search_and_status_do_not_treat_partial_runs_as_success():
    run(r"""
state.environments.items=[environment('a','order-review')];
state.environmentReports=[report('running','a','running'),report('partial','a','interrupted'),report('done','a')];
state.consoleLists.environments.tab='comparisons';
state.filter='order-review';state.consoleLists.environments.status='finished';
assert.deepEqual(matchingWorkflowReports().map(r=>r.id),['partial','done']);
const html=consoleWorkflowTable();assert.match(html,/interrupted/);assert.match(html,/synthetic/);
assert.match(html,/20 \/ up to 24/);assert.doesNotMatch(html,/passed|release approved/);
state.page='evals';assert.equal(matchingWorkflowReports().length,3);
state.filter='unknown';assert.match(consoleEvaluationTable(),/No matching comparisons/);
state.consoleLists.evals.tab='plans';state.filter='';state.plans=[{id:'p',status:'draft',created_at:'',spec:{name:'saved-plan',kind:'evaluation'}}];
assert.match(consoleEvaluationTable(),/saved-plan/);assert.doesNotMatch(consoleEvaluationTable(),/order-review/);
assert.equal(writes,0);
""")


def test_data_project_filter_and_tab_changes_remain_local():
    run(r"""
state.page='data';artifacts.snapshots=[{id:'s',name:'orders',project:'ops',kind:'snapshots',counts:{rows:4},evidence_kind:'synthetic'}];
state.consoleLists.data.project='missing';assert.equal(matchingData().length,0);
assert.match(consoleDataTable(),/No matching records/);
assert.doesNotMatch(consoleDataTable(),/No sources yet/);
consoleListAction('console-clear',{});assert.equal(matchingData().length,1);
state.filter='orders';consoleListAction('console-tab',{dataset:{value:'datasets'}});
assert.equal(state.dataTab,'datasets');assert.equal(state.filter,'');assert.equal(renders,1);
assert.match(consoleDataTable(),/No datasets yet/);
consoleListAction('console-tab',{dataset:{value:'invalid'}});assert.equal(state.dataTab,'datasets');
assert.equal(writes,0);
""")


def test_new_comparison_only_opens_review_and_never_uses_a_blocked_source():
    run(r"""
consoleListAction('console-compare',{});assert.match(choices,/Use sample tasks/);
assert.equal(writes,0);
state.environments.items=[environment('blocked','blocked','customer',false),environment('a','ready')];
consoleListAction('console-compare',{});assert.equal(compared,'a');
state.environments.items.push(environment('b','second'));
compared='';consoleListAction('console-compare',{});assert.equal(compared,'');
assert.match(choices,/data-id="a"/);assert.match(choices,/data-id="b"/);
assert.doesNotMatch(choices,/blocked/);assert.match(choices,/data-action="env-compare"/);
assert.equal(compared,'');assert.equal(writes,0);
""")
