import subprocess
from pathlib import Path


def test_result_table_distinguishes_partial_unreviewed_and_measured_evidence():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    script = (
        r"""
const assert=require('node:assert/strict');
const esc=v=>String(v).replaceAll('&','&amp;').replaceAll('<','&lt;')
 .replaceAll('>','&gt;').replaceAll('"','&quot;');
const api=()=>{throw Error('Results must not dispatch a model');};
"""
        + source
        + r"""
const row={model:'<img onerror="bad">',complete:false,passed:1,planned_cases:2,
 completed_cases:1,coverage_gaps:0,pass_rate:null,rollout_ms:{complete:false,p50:null,p95:null},
 model_cost:{complete:false,usd_per_passed_task:null,held_usd:'0.1',recorded_charges_usd:'0.02'}};
const report={comparison_metrics:{attribution_known:true,rows:[row]}};
let html=comparisonMeasurements(report);
assert.match(html,/Incomplete run/);assert.ok(!html.includes('<img'));
assert.ok(!html.includes('NaN'));assert.ok(!html.includes('0 ms'));
row.complete=true;html=comparisonMeasurements(report);assert.match(html,/Review charges/);
assert.match(html,/Not measured/);row.rollout_ms={complete:true,p50:12,p95:30};
row.pass_rate=0.5;row.model_cost.complete=true;row.model_cost.usd_per_passed_task='0.020000';
html=comparisonMeasurements(report);assert.match(html,/12 ms/);assert.match(html,/30 ms/);
assert.match(html,/50.0%/);assert.match(html,/\$0.02/);
row.token_estimate={complete:true,usd_per_passed_task:'0.000235'};
html=comparisonMeasurements(report);assert.match(html,/Token estimate \/ pass/);
assert.match(html,/\$0.000235/);assert.match(html,/Estimate, not a charge/);
row.token_estimate.complete=false;
assert.ok(!comparisonMeasurements(report).includes('$0.000235'));
assert.match(html,/operating costs are excluded/);assert.match(html,/failed tasks too/);
report.comparison_metrics.attribution_known=false;row.model_cost.recorded_charges_usd=null;
html=comparisonMeasurements(report);assert.match(html,/Check request records/);
assert.match(html,/Recorded Unknown/);
report.comparison_metrics.attribution_known=true;row.passed=0;
assert.match(comparisonMeasurements(report),/No passing tasks/);
report.plan={spec:{repetitions:2,concurrency:2,warmup_cases:1},unique_tasks_per_model:2,
 cases_per_model:5,measured_cases_per_model:4};
row.throughput={complete:true,trials_per_second:1.25};
html=comparisonMeasurements(report);
assert.match(html,/Trials \/ s/);assert.match(html,/1.25/);
assert.match(html,/2 independent tasks/);assert.match(html,/1 warm-up \/ model/);
assert.match(html,/Warm-up charges also count/);
assert.match(html,/Repeated trials do not increase the number of independent test examples/);
row.complete=false;row.throughput.complete=false;
html=comparisonMeasurements(report);assert.ok(!html.includes('1.25'));
assert.match(html,/Incomplete run/);
row.request_failures=1;row.completed_cases=1;row.passed=0;
html=comparisonMeasurements(report);
assert.match(html,/1 request\(s\) blocked or failed/);
assert.match(html,/Not measured/);assert.ok(!html.includes('0.0%'));
assert.match(comparisonMeasurements({summary:[]}),/Finished \/ planned/);
"""
    )
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
