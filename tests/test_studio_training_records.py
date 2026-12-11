import json

from test_studio_managed_runs import run
from test_training_records import receipt


def test_receipt_is_inspectable_without_a_serving_action_and_untrusted_text_is_escaped():
    spec = receipt(task="<img src=x onerror=alert(1)>").model_dump(mode="json")
    run(
        "const spec="
        + json.dumps(spec)
        + ";\n"
        + r"""
const r={id:'a'.repeat(32),spec,imported_at:'2026-12-11T18:02:00Z',
 imported_by:'operator@example.test',digest:'b'.repeat(64)};
state.trainingRecords.items=[r];
const table=recordedTrainingTable(),detail=recordedTrainingDetail(r);
assert.match(table,/11\/12 → 4\/12/);assert.match(table,/Not serving/);
assert.match(detail,/Quality fell below/);assert.match(detail,/Cloud capacity unavailable/);
assert.match(detail,/&lt;img/);assert.ok(!detail.includes('<img'));
assert.match(detail,/invoice is not reconciled/);
assert.ok(!/managed-inference|Try model|managed-new|href="s3:/.test(table+detail));
state.managed.tab='recorded';syncManagedPolling();assert.equal(timers.size,0);
assert.equal(writes.length,0);
"""
    )


def test_history_failure_keeps_last_record_and_late_read_cannot_cross_session():
    run(r"""
(async()=>{
 state.trainingRecords.items=[{id:'saved'}];
 responder=async()=>{throw Error('private service error')};
 const failed=await readTrainingRecords();
 assert.deepEqual(failed.items,[{id:'saved'}]);
 assert.match(failed.error,/could not be refreshed/);assert.ok(!failed.error.includes('private'));
 let resolve,rendered=0;globalThis.render=()=>rendered++;
 responder=()=>new Promise(r=>resolve=r);
 const read=recordedTrainingAction('recorded-refresh',{});
 state.epoch++;state.trainingRecords=newTrainingRecords();
 resolve({items:[{id:'obsolete'}],errors:[],next_cursor:null});await read;
 assert.deepEqual(state.trainingRecords.items,[]);assert.equal(rendered,0);
 let shown=0;globalThis.showDetail=()=>shown++;
 const detail=recordedTrainingAction('recorded-open',{dataset:{id:'old'}});
 state.page='inference';resolve({id:'old'});await detail;
 assert.equal(shown,0);assert.equal(writes.length,0);
})().catch(e=>{console.error(e);process.exitCode=1;});
""")
