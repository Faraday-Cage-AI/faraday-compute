# Batch individual decisions

Use one queue per operator, model archive and authorized data boundary.
These queues serve the seven structured schemas through the existing
authenticated operator. For open-ended generation, use the inference API.

Install the MCP extra for HTTPX. Supply a dedicated client with a trusted
operator origin, no base path and stable authentication. Use the SHA-256
from `list_compiled_models`. Keep the queue open while handling concurrent
requests. A single sequential producer can set `wait_ms=0`.

```python
import asyncio
import os

import httpx
from faraday_compute.efficiency.batching import DecisionBatcher


async def main():
    headers = {"Authorization": "Bearer " + os.environ["FARADAY_API_TOKEN"]}
    async with httpx.AsyncClient(
        base_url=os.environ["FARADAY_URL"], headers=headers, trust_env=False
    ) as operator:
        async with DecisionBatcher(operator, os.environ["FARADAY_ARCHIVE"]) as model:
            results = await asyncio.gather(
                model.predict({"task": "available", "available": 8, "required": 12}),
                model.predict({"task": "available", "available": 25, "required": 12}),
            )
            print(results)


asyncio.run(main())
```

The first pending item starts a 20 ms collection timer. A full batch of
32 dispatches as soon as a transport slot is free. Results return to the originating callers in
input order within each batch. The timer only controls collection. Network
and server queueing can still dominate latency. Pending work is bounded to
256 decisions by default and raises `asyncio.QueueFull` on overflow.
Exiting the context flushes queued work. Cancellation after dispatch does
not prevent the server from processing that example. A failed or mismatched
response raises `BatchError` for all live callers in that batch.
Set `max_in_flight` to limit simultaneous POSTs per queue. By default
`DecisionBatcher` allows up to the pending limit. Each caller gets the
collection interval plus 15 seconds, including time waiting for a slot.
Expired or cancelled rows are skipped before dispatch.
There are no automatic retries, redirects or alternate model calls.

## Batch a trained CPU classifier

In Studio, go to **Inference → Benchmarks**, select a completed run under
**Results** and try a synthetic case. Open **Use this classifier in Python**
to copy an example with the exact run ID, precision and SHA-256. Supply only
synthetic fields. Set the operator URL and token in your environment.

For concurrent callers use one `StudentBatcher` per operator, run, precision
and digest. A study result from the MCP `inference_study` tool includes the
run ID and a `students` list. For a two-column support example with a tier
field, reuse the authenticated HTTPX client from the example above.

```python
import asyncio

from faraday_compute.efficiency.batching import StudentBatcher


async def predict_cases(operator, result, student):
    async with StudentBatcher(
        operator,
        run_id=result["run"]["id"],
        bits=student["bits"],
        sha256=student["sha256"],
        evidence_kind="synthetic",
    ) as model:
        return await asyncio.gather(
            model.predict({"Elapsed": 129, "Paused": 114, "Tier": "urgent"}),
            model.predict({"Elapsed": 129, "Paused": 114, "Tier": "standard"}),
        )
```

The timer and pending limits are the same as for `DecisionBatcher`.
`StudentBatcher` sends one POST at a time per pinned classifier by default.
Rows that arrive while the server is busy can share the next batch of up
to 32. This limits contention on small CPU instances. For a longer network
round trip, compare `max_in_flight=2` with the default under the expected
burst profile. Measure rejections and tail latency as well as throughput.
The limit applies to one batcher. Independent clients still compete for
the same server resources.

One invalid category can fail a whole batch. Validate categories before
submission. The client checks the run, digest, precision, synthetic scope,
CPU execution, zero provider calls and response length before returning
any label. Independent runs stay in separate queues even if their files
are byte-identical. A successful call is a prediction, never a business action.

## Compare CPU classifiers under traffic

To inspect classifier traffic in **Inference → Benchmarks → Classifier
costs**, install a separate private report. On MCP call
`compare_serving_capacity` with `classifiers=true`. HTTP clients can use
`GET /v1/operator/inference-study/capacity?classifiers=true`. The operator
reads these measurements without starting any jobs or enabling model routing.

Set `FARADAY_STUDENT_CAPACITY_REPORT` to the path of a report and
`FARADAY_STUDENT_CAPACITY_SHA256` to the SHA-256 of its exact bytes. Prepare
a private, read-only directory. For every run in the report, keep the original
`study.json`, `summary.json` and `student-<bits>.json` under its run UUID next
to the report. Keep study manifests private because they contain local paths.
The operator checks the workspace, run state, model, precision and hashes on
every read. The API returns aggregates only.

Use `faraday_compute.efficiency.student_capacity.Report` to validate the
report before installation. Set `kind` to `local-linux-arm64-students-v1` and
`tenant` to the operator workspace. Key `teachers` by model name and then task.
Each task has a `run_id`, `summary` SHA-256, `bits` and classifier `sha256`.
Populate `windows` with measured `capacity.Window` values. Use the teacher
name for `traffic` and key `models` by task, with the student SHA-256 as each
`archive`. Every teacher must cover the same tasks, rates, CPU sizes, batching delays\nand implementations. Compare the same
installed study per task and the same arrival schedule and request counts
at each target rate. Record burst traffic, any deliberate quiet periods,
all failures, transport overhead and time to drain. Keep the original raw
receipts for separate audit. A pinned report identifies the operator's
measurements but does not prove their contents independently.

The AWS cost projection uses two paid replicas and excludes training, builds
and startup. Studio shows the cost at $0.10 per million input tokens, $0.50
per million output tokens and $0.25 of extra hourly overhead. Change the
paid-hour traffic share in Studio or set the rates through the API. A pass
requires perfect held-out and traffic scores, the per-task latency target
and 70% margin at half the reference price. Check how sensitive this is to
idle time, external network costs and actual traffic before quoting a price.

### Compare traffic while training

An optional `pressure` object on each measurement records what else was
running inside the measured CPU quota. For example, a training job targeting
0.34 of a CPU can share a 1 vCPU allocation with four separate queues.

```json
{"training_vcpu":0.34,"max_pending":256,"max_in_flight":1,"peak_pending":256,"rejected":17,"withdrawn":2}
```

- `max_pending` and `max_in_flight` are limits per queue. Count a decision
  until its POST finishes. Record the highest pending count for any queue.
- Count each full-queue rejection in the affected task's `requests` and
  `failures` and in the window's `pressure.rejected`. No POST was sent.
- Count an admitted row that expires or is cancelled while waiting in
  both the task's failures and `pressure.withdrawn`. A timeout after
  dispatch counts as a failure only. Keep the HTTP traffic in the totals.
- Record a wrong reply separately from a failed request. `unsafe` counts
  wrong replies that would permit a prohibited action.
- Keep the same schedule, task counts, offered training CPU, queue limits
  and number of repetitions across teachers. Omit `pressure` when unmeasured.

Studio and the `compare_serving_capacity` MCP tool show the same measurements.
A single failed or wrong decision disqualifies a window regardless of margin.
The resource estimate charges for the whole shared CPU allocation. A separate
training instance, GPU time and cold start need separate accounting.

### Check how much idle time you can afford

The capacity API and `compare_serving_capacity` return `margin_minutes` on each
window. This is the fewest whole minutes per paid hour that the measured traffic
pattern must repeat to reach a 70% serving margin at half the reference rates.
A null value means even a full hour falls short. The estimate keeps both
replicas paid, prices the network at each load and excludes revenue for failures.
Changing `duty` changes the projected margin. The threshold itself depends on
prices, costs and measured traffic, including any lulls already in that pattern.

In Studio, sort by **Min for 70%**. Use the **Goal** column to check accuracy
and latency as well. A run can meet its financial threshold and still fail.
