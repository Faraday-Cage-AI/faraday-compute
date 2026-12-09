"""Execute the shipped polling controller with delayed reads and navigation changes."""

import subprocess
from pathlib import Path


def test_report_polling_discards_stale_reads_and_stops_on_disconnect():
    source = Path("src/faraday_compute/studio/environments.js").read_text()
    harness = r"""
const assert = require('node:assert/strict');
const state = {epoch:0, environmentReports:[]};
const elements = {
  '#detail-dialog': {open:true}, '#environment-results':{dataset:{id:'run-a'},innerHTML:''},
  '#environment-stop':{}, '#environment-live-status':{textContent:''},
};
const $ = s => elements[s];
let connectedValue=true, timers=[], resolveRead, writes=0, renders=0;
const connected=()=>connectedValue;
const setTimeout=fn=>{timers.push(fn);return timers.length;};
const clearTimeout=()=>{};
const api=()=>new Promise(resolve=>{resolveRead=resolve;});
const post=()=>{writes++;throw Error('Polling must never write');};
const esc=String, labelStatus=String;
const render=()=>renders++;
"""
    harness += (
        source
        + r"""
environmentReportContent = r => r.execution.state + ':' + r.responses_received;
const report = (s, n) => ({id:'run-a',execution:{state:s},responses_received:n});
(async()=>{
  const view={id:'run-a',epoch:0,version:0,report:report('running',0)};
  environmentPoll=view;
  const first=pollEnvironmentReport(view);
  await pollEnvironmentReport(view); // one outstanding GET only
  view.version++; updateEnvironmentReport(view,report('stopping',1));
  resolveRead(report('running',0)); await first;
  assert.equal(elements['#environment-results'].innerHTML,'stopping:1');
  assert.equal(elements['#environment-stop'].disabled,true);
  assert.equal(timers.length,1);
  const next=timers.shift()();
  stopEnvironmentPolling();
  elements['#environment-results'].innerHTML='A different record';
  resolveRead(report('completed',3)); await next;
  assert.equal(elements['#environment-results'].innerHTML,'A different record');
  assert.equal(timers.length,0);
  environmentPoll=view; view.epoch=state.epoch; view.report=report('running',1);
  const disconnected=pollEnvironmentReport(view);
  state.epoch++; connectedValue=false;
  resolveRead(report('completed',3)); await disconnected;
  assert.equal(elements['#environment-results'].innerHTML,'A different record');
  assert.equal(writes,0); assert.equal(renders,0);
  console.log('stale reads, duplicate polling and disconnected results handled');
})().catch(error=>{console.error(error);process.exitCode=1;});
"""
    )
    result = subprocess.run(["node", "-e", harness], capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "disconnected results handled" in result.stdout
