"""Unavailable workspaces cannot expose workflow controls or misleading empty data."""

import subprocess
from pathlib import Path


def test_every_page_waits_for_a_workspace_and_saved_environments_come_first():
    studio = Path("src/faraday_compute/studio/studio.js").read_text()
    source = Path("src/faraday_compute/studio/studio-session.js").read_text()
    source += Path("src/faraday_compute/studio/environments.js").read_text()
    source += Path("src/faraday_compute/studio/console-lists.js").read_text()
    source += studio[studio.index("function filtered(") : studio.index("function planTable(")]
    source += studio[studio.index("function render()") : studio.index("async function refresh()")]
    source += studio[studio.index("function heading(") : studio.index("function date(")]
    script = r"""
const assert=require('node:assert/strict');
const names=Object.fromEntries(['overview','data','environments','traces','training','evals',
 'models','inference','reviews','deployment','developer'].map(p=>[p,p]));
const state={consoleLists:newConsoleLists(),filter:'',page:'environments',
 workspace:null,corrections:[],checkingSession:false,
 sessionIssue:'Your company session ended.',connectionIssue:'',session:null,
 environments:{items:[],errors:[]},environmentReports:[]};
const elements={},$=s=>elements[s]||={};
const document={querySelectorAll:()=>[]},syncTraceWatch=()=>{},syncManagedPolling=()=>{},art=()=>[];
const syncModelInventory=()=>{},modelInventoryPage=()=>unexpected();
const esc=String,short=s=>s.slice(0,10),badge=String,icon=()=>'<svg></svg>';
const connected=()=>Boolean(state.session);
const button=(label,action,attrs='',kind='')=>
 `<button data-action="${action}" ${attrs}>${label}</button>`;
const unexpected=()=>{throw Error('Protected page rendered before workspace loaded');};
const overview=unexpected,dataPage=unexpected,tracesPage=unexpected,workloadPage=unexpected,
 inferencePage=unexpected,reviewsPage=unexpected,deploymentPage=unexpected,developerPage=unexpected;
"""
    script += (
        source
        + r"""
for(const page of Object.keys(names)) {
 state.page=page;render();
 assert.match($('#main').innerHTML,/Continue with company sign-in/);
 assert.doesNotMatch($('#main').innerHTML,/env-import|trace-env-plan|stats|private-example/);
 assert.equal($('#refresh').disabled,true);
 assert.equal($('#data-count').textContent,'');
}
state.checkingSession=true;render();assert.match($('#main').innerHTML,/Opening your workspace/);
assert.doesNotMatch($('#main').innerHTML,/<button/);
state.checkingSession=false;state.sessionIssue='';state.connectionIssue='Temporary failure';
render();assert.match($('#main').innerHTML,/Retry connection/);
state.connectionIssue='';render();assert.match($('#main').innerHTML,/Connect to instance/);
state.page='environments';state.workspace={tenant:'synthetic',errors:[]};
state.session={email:'operator@example.com'};
state.environments.items=[{id:'a'.repeat(64),name:'private-example',evidence_kind:'synthetic',
 counts:{train:32,dev:12,test:16},tool_names:['erp.lookup']}];
render();const html=$('#main').innerHTML;
assert.match(html,/private-example/);assert.match(html,/data-action="env-open"/);
assert.ok(html.indexOf('private-example')<html.indexOf('class="env-help"'));
assert.doesNotMatch(html,/POST-TRAINING|env-intro|class="stats"|Continue with company sign-in/);
assert.match(html,/<details class="env-help">/);assert.doesNotMatch(html,/<details[^>]* open/);
assert.equal($('#refresh').disabled,false);
state.environments.items=[];render();assert.match($('#main').innerHTML,/Try an example/);
assert.doesNotMatch($('#main').innerHTML,/private-example|env-summary/);
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
