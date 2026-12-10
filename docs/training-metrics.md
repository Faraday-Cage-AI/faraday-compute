# Training metrics

Per Datta, Compute build chat, 10 December 2026: make the training console modern
and useful during a run, using River as an interaction reference. A managed run
now keeps its measured optimizer steps and numeric history alongside its data,
weights and held-out evaluation.

Open a run in **Training** to see its last reported step and select loss, learning
rate, gradient norm or the reward metrics that its trainer actually reports.
The chart updates while the run is open. **Recorded values** shows the same
observations in a table; **Download metrics** exports the displayed JSON.
History remains available after the worker stops or the operator restarts.

The API and CLI read the same saved history:

```text
GET /v1/managed-runs/{id}/metrics
faraday managed metrics RUN_ID
```

These reads require workspace authorization. Trace capture and inference-only
credentials cannot read them. Responses contain `run_id`, `run_revision`, `phase`
and `state` (`not_reported`, `reported` or `unavailable`). A reported response
includes a `snapshot` with the training contract, optimizer steps, timing, numeric
observations and an omitted-value count. Run-list responses include only a compact
summary; the complete history is fetched when the run is opened.

## What the chart measures

The TRL trainer uses a [Transformers callback](https://huggingface.co/docs/transformers/main_classes/callback)
to record completed logging intervals. Logging occurs every
`ceil(max_steps / 200)` optimizer steps, keeping at most 200 points. The saved
`logging_steps` records this interval. A run shorter than the interval may have
reported steps without any numeric points. There is no interpolated completion
percentage, predicted finish time or invented metric.

Loss describes the reported training batches. The final trainer loss may summarize
a different interval from the last chart point. Neither proves model quality.
Held-out evaluation remains separate, and `optimizer_finished` does not establish
verified weights, a passed evaluation, active serving or released compute.

Only finite scalar values from the fixed metric allowlist are retained. Nonfinite
or out-of-range values are omitted and counted, never replaced with zero. Missing
metrics stay absent. No prompts, responses, tool payloads, tokens, arbitrary log
strings or external telemetry destinations are introduced by this feature.

## Persistence and failure behavior

The worker atomically replaces a private `training-metrics.json` sidecar. Reads
are limited to 256 KiB and reject symlinks, duplicate keys, invalid structure,
wrong training contracts, and rewritten or regressed history. The controller
copies valid observations into the existing integrity-checked run journal.
Previously saved observations survive missing or damaged worker telemetry and are
shown with an unavailable warning. Telemetry IO failures do not authorize a retry,
change a budget or turn a run into a successful model release.

Metrics are historical run metadata, not a resumable optimizer checkpoint. Model
downloads retain their independent source-permission checks. Existing runs created
before telemetry was installed report no history; their charts are not backfilled
from final loss values.

## Verification and deployment boundary

Tests exercise actual local CPU SFT, DPO, reward-model training and learned-reward
GRPO, including export, held-out evaluation, inference and controller restart.
Synthetic tiny-model results verify the plumbing, not customer model quality or
AWS GPU performance. GPU worker images must include this implementation, and a
bounded authorized AWS training-to-serving qualification remains required.

River's [metrics guide](https://docs.river.ai/guides/metrics/) informed the compact
chart and step-based presentation. Faraday uses its existing TRL/PEFT training
runtime and run journal; this adds no River dependency or data transfer.
