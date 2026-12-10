// Numeric observations from the saved run journal. No telemetry or model dispatch.
let managedMetricsView = null;
const trainingMetricLabels = {loss:"Loss",reward:"Reward",reward_std:"Reward spread",grad_norm:"Gradient norm",
  learning_rate:"Learning rate",entropy:"Entropy",kl:"KL divergence","rewards/chosen":"Chosen reward",
  "rewards/rejected":"Rejected reward","rewards/accuracies":"Preference accuracy","rewards/margins":"Reward margin"};

function metricNumber(value) {
  return typeof value === "number" && Number.isFinite(value) ? Number(value.toPrecision(5)).toString() : "Unknown";
}
function trainingMetricPoints(snapshot, key) {
  return (snapshot?.points || []).filter(p=>Number.isInteger(p.step) && p.step>0 &&
    typeof p.values?.[key]==="number" && Number.isFinite(p.values[key]));
}
function trainingMetricChart(points,key,width=640) {
  if (!points.length) return '<p class="hint">No values reported for this metric.</p>';
  const values=points.map(p=>p.values[key]), first=Math.min(...values), last=Math.max(...values);
  const pad=first===last ? Math.max(Math.abs(first)*.1,.01) : (last-first)*.08;
  const low=first-pad, high=last+pad, maxStep=Math.max(1,...points.map(p=>p.step));
  const right=width-28, x=s=>58+s/maxStep*(right-58), y=v=>16+(high-v)/(high-low)*140;
  const coords=points.map(p=>x(p.step).toFixed(2)+","+y(p.values[key]).toFixed(2)).join(" ");
  const tick=v=>v && (Math.abs(v)<.01 || Math.abs(v)>=10000) ? v.toExponential(1) : Number(v.toPrecision(4)).toString();
  const ticks=[low,(low+high)/2,high].map(v=>'<line class="metric-grid" x1="58" x2="'+right+'" y1="'+y(v)+'" y2="'+y(v)+'"/><text x="50" y="'+(y(v)+4)+'" text-anchor="end">'+esc(tick(v))+'</text>').join("");
  const dots=points.map(p=>'<circle cx="'+x(p.step)+'" cy="'+y(p.values[key])+'" r="3"><title>Step '+p.step+': '+esc(metricNumber(p.values[key]))+'</title></circle>').join("");
  return '<svg class="training-metric-chart" viewBox="0 0 '+width+' 196" role="img" aria-label="'+esc(trainingMetricLabels[key]+", "+points.length+" recorded observations")+'">'+ticks+
    '<polyline points="'+coords+'"/>'+dots+'<text x="58" y="177">0</text><text x="'+right+'" y="177" text-anchor="end">'+maxStep+'</text><text x="'+(width/2)+'" y="194" text-anchor="middle">Optimizer step</text></svg>';
}
function managedMetricsCurrent(view) {
  return managedMetricsView===view && view.epoch===state.epoch && view.opening===managedOpening &&
    connected() && $("#detail-dialog").open && state.selected?.type==="managed-run" && state.selected.id===view.id;
}
function renderManagedMetrics(view) {
  if (!managedMetricsCurrent(view)) return;
  const body=$("#managed-metrics-body"), snapshot=view.data?.snapshot, points=snapshot?.points || [];
  const keys=Object.keys(trainingMetricLabels).filter(key=>trainingMetricPoints(snapshot,key).length);
  const select=$("#managed-metric-select");
  if (!keys.includes(view.metric)) view.metric=keys[0] || "loss";
  const options=keys.map(k=>'<option value="'+esc(k)+'">'+esc(trainingMetricLabels[k])+'</option>').join("");
  if (select.innerHTML!==options) select.innerHTML=options;
  select.value=view.metric; select.disabled=!keys.length;
  $("#managed-metrics-download").disabled=!snapshot;
  const valuesOpen=body.querySelector("details")?.open;
  const warning=view.error ? "Updates interrupted. Showing the last saved observations." :
    view.data?.state==="unavailable" ? "Metrics unavailable. Showing any previously saved observations." : "";
  let html=warning ? '<p class="hint" role="status">'+warning+'</p>' : "";
  if (!snapshot) {
    body.innerHTML=html+'<p class="hint">No optimizer observations have been reported.</p>';
    return;
  }
  html+='<div class="metric-summary"><strong>Step '+esc(snapshot.steps)+' / '+esc(snapshot.max_steps)+'</strong><span class="hint">Last reported '+esc(timestamp(snapshot.observed_at))+'</span></div>';
  if (keys.length) {
    const selected=trainingMetricPoints(snapshot,view.metric);
    html+='<p class="metric-latest">'+esc(metricNumber(selected.at(-1).values[view.metric]))+'</p>'+
      trainingMetricChart(selected,view.metric,body.clientWidth<480?360:640)+
      '<details'+(valuesOpen?' open':'')+'><summary>Recorded values</summary><div class="metric-values table-wrap"><table><thead><tr><th>Step</th><th>'+esc(trainingMetricLabels[view.metric])+'</th><th>Elapsed</th></tr></thead><tbody>'+
      selected.map(p=>'<tr><td>'+p.step+'</td><td>'+esc(metricNumber(p.values[view.metric]))+'</td><td>'+esc(metricNumber(p.elapsed_seconds))+' s</td></tr>').join("")+'</tbody></table></div></details>';
  } else html+='<p class="hint">Waiting for a numeric logging interval.</p>';
  if (snapshot.omitted_values) html+='<p class="hint">'+esc(snapshot.omitted_values)+' invalid metric values were omitted.</p>';
  body.innerHTML=html;
}
function beginManagedMetrics(run) {
  const view={id:run.id,epoch:state.epoch,opening:managedOpening,metric:"loss",pending:false,data:null,digest:null,error:false};
  managedMetricsView=view;
  $("#managed-metrics").innerHTML='<div class="metric-toolbar"><h3>Training metrics</h3><label class="sr-only" for="managed-metric-select">Training metric</label><select id="managed-metric-select" disabled></select><button id="managed-metrics-download" data-action="managed-metrics-download" data-id="'+esc(run.id)+'" class="text-button" disabled>Download metrics</button></div><div id="managed-metrics-body"><p class="hint" role="status">Loading observations…</p></div><details class="metric-help"><summary>About these metrics</summary><p>Values come from completed optimizer logging intervals. Loss covers the reported training batches; model quality is measured in the held-out evaluation. Up to 200 intervals are retained. Last reported steps do not establish exported weights or a finished run.</p></details>';
  $("#managed-metric-select").addEventListener("change",e=>{view.metric=e.target.value;renderManagedMetrics(view);});
  return refreshManagedMetrics(run);
}
async function refreshManagedMetrics(run) {
  const view=managedMetricsView, digest=run.progress.training_metrics?.digest || "none";
  if (!view || !managedMetricsCurrent(view) || view.pending || (view.data && view.digest===digest)) return;
  view.pending=true;
  try {
    const data=await api("/v1/managed-runs/"+encodeURIComponent(view.id)+"/metrics");
    if (!managedMetricsCurrent(view)) return;
    if (data.run_id!==view.id || !Number.isInteger(data.run_revision) || data.run_revision<run.revision ||
        !["reported","unavailable","not_reported"].includes(data.state)) throw Error("Metrics response is incomplete");
    view.data=data; view.digest=digest; view.error=false;
    renderManagedMetrics(view);
  } catch {
    if (managedMetricsCurrent(view)) {view.error=true;view.digest=null;renderManagedMetrics(view);}
  } finally {view.pending=false;}
}
function downloadManagedMetrics(id) {
  const view=managedMetricsView;
  if (view && managedMetricsCurrent(view) && view.id===id && view.data?.snapshot)
    saveBlob(new Blob([json(view.data)],{type:"application/json"}),id+"-training-metrics.json");
}
window.addEventListener("resize",()=>{if(managedMetricsView) renderManagedMetrics(managedMetricsView);});
