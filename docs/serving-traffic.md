# How much traffic covers a GPU?

Use the same arrival times, requests and output limits for each model. A fast batch
alone won't tell you what it costs to keep the endpoint open during quiet periods.

## Run the benchmark

Use a dedicated, local vLLM chat server with prefix caching enabled and support
for per-request `cache_salt`. Enable prompt token details to measure cache hits.
Use the same server settings across runs. The client only addresses IPv4
loopback. It has no cloud provisioning, credential lookup or shutdown logic.
If using a rented worker, configure its spending limit and teardown separately.

From a checkout with the dev dependencies installed, run the following example
twice, once without `--reuse` and once with it. Change the output filename
between runs. Substitute your server name, hourly costs and reference rates.

```shell
uv run python -m faraday_compute.efficiency.traffic_cli \
  --model my-adapter --port 8000 --rps 25 --seconds 60 --mixed --seed 20427 \
  --gpu-hour 1.43 --other-hour 0.25 --reference-input 2 --reference-output 10 \
  --reuse --save /tmp/traffic-reuse.json
```

The script emits the summary to stdout and optionally saves the synthetic
responses, request timings, token receipts and grades. A nonzero exit after
saving means at least one request failed. Warm up the model before measuring.
Repeat with a fresh seed for a second sample.

* Four simulated tenants send synthetic stock and QA decisions in proportions
  of roughly 50/30/10/10. The mixed option replaces about 30% of these with
  two-item JSON lookups over inventories of varying lengths. Each case has
  an independent, deterministic answer. No result cache or model fallback runs.
* Six equal periods have relative arrival rates of 1, 3, 0, 1, 2 and 1.
  Requests arrive on a fixed clock. Backpressure from the 256 client slots
  counts toward latency and the 15-second deadline. Reported percentiles use
  nearest rank across all arrivals. The measurement excludes external network
  latency. The workload is a stress test, not a forecast of customer demand.
* By default each request uses a different cache salt. With `--reuse`, only
  requests from the same synthetic tenant in the same run share a salt.
  This requires a backend that honors the salt. Verify the isolated run has
  zero cached tokens before attributing a change to prefix reuse. Missing
  cache telemetry is reported as null.
* Failed, empty, truncated or timed-out responses add no revenue and count as
  incorrect. Incorrect but completed answers are metered. Review accuracy,
  false shipments, task breakdowns and p95 before treating a rate as viable.
  Inspect failed runs separately. Timed-out server work may continue after
  the client deadline. Never treat a failed run as a capacity result.

## Price a replay

Reference input and output prices are dollars per million uncached tokens.
The comparison reprices delivered tokens at that rate. It cannot establish a
different provider's actual tokenization, caching, reasoning cost or quality.
Cached prompt tokens are part of input, never additional tokens.

At half the reference price, a 70% gross margin allows total direct cost of
15% of the reference bill. The script includes the entire scheduled window
and any client drain. Enter allocated networking, storage, orchestration and
other direct expenses through `--other-hour`. These example costs are assumptions.
A positive hourly headroom is the remaining allowance at the target margin.

The Python `margin` function can also charge one measured `startup_s` to the
window or spread it over `session_s` seconds of productive service. Keep
training, packaging, rental setup and idle time outside the measured window
in a separate reconciliation. Avoid billing the same seconds twice.
