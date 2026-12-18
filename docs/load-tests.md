# Run a bounded model load test

Measure how two to five configured endpoints behave with concurrent requests. Run from your CLI
host and inspect results in Studio under **Evaluations → Load tests**. No cluster is needed if you
already have endpoints. Setup and previews make no provider requests.

Use a reviewed lesson set, an independent [evaluation suite](company-learning.md), and a
[provider configuration](provider-comparisons.md) with explicit model revisions. Revisions are
operator declarations; the runner cannot prove that a provider alias stays pinned.

```bash
uv run faraday learn benchmark CAPABILITY_ID suite.yaml targets.json \
  --concurrency 2 --repetitions 3 --warmup-requests 1 \
  --max-requests 200 --dispatch-deadline-seconds 300 --max-errors 5 \
  --seed 0 --dry-run

# Review the data destinations and limits. Set credentials on the CLI host, then use
# the exact plan_digest from the preview with the same arguments.
uv run faraday learn benchmark CAPABILITY_ID suite.yaml targets.json \
  --concurrency 2 --repetitions 3 --warmup-requests 1 \
  --max-requests 200 --dispatch-deadline-seconds 300 --max-errors 5 \
  --seed 0 --approved-plan PLAN_DIGEST

uv run faraday learn load-report RUN_ID > load-results.json
```

Provider keys stay in environment variables on the CLI host. The preview shows variable names,
not values. Inputs, expected answers, prompts and completions are not retained in load reports;
the plan records their digests. Review the source data before allowing it to reach an endpoint.

## Controls

| Setting | Default | Range / behavior |
| --- | --- | --- |
| Concurrent requests | 2 | 1–32, within one target/arm batch |
| Repetitions | 3 | 1–10, each case once in each measured round |
| Warmup requests | 1 | 0–20 per target/arm; cycles through cases when needed |
| Request ceiling | 200 | 1–5,000, includes every warmup and measured request |
| Dispatch deadline | 300 seconds | 1–3,600; stops new requests, not already running ones |
| Error limit | 5 | 1–5,000; stops dispatch after observed request errors |
| Seed | 0 | 0–4,294,967,295; fixes batch order and shuffled case order |

Total planned requests are `2 × models × (warmup + repetitions × cases)`. The factor of two
covers baseline and with-lessons arms. For two models, six cases, three repetitions and one
warmup request, this is 76 requests. No retries are made. Output-token limits and per-request
socket timeouts come from `targets.json`.

The digest binds the complete schedule, settings, model identities, destinations, lesson set
and suite. Changing any of them requires a fresh preview. Missing credentials, missing model
revisions or an exceeded request ceiling blocks execution before any provider request. This
is not a currency cap: input lengths, reasoning tokens, prices and already running calls can
still incur charges. Currency enforcement and invoice reconciliation remain separate work.

## Interruptions and saved results

The CLI prints the run ID before dispatch and progress after each batch. Press **Ctrl-C** to
stop dispatch and wait for in-flight calls. Their outcomes are still recorded. An error limit
can be exceeded by up to `concurrency − 1` in-flight failures. A dispatch deadline is not a hard
wall-clock timeout; a remote request cannot be revoked by stopping the local runner.

Each request is journaled before dispatch. A killed process or local storage failure can leave
the run **incomplete** and some outcomes **unknown**, even if the provider charged for them.
Reopen it with `learn load-report` or refresh Studio. Incomplete does not mean the process is
still running. There is no automatic resume or retry that could duplicate charges.

Final states are `completed`, `cancelled`, `deadline_reached`, `error_limit` or `runner_error`.
Incomplete or stopped runs exit without claiming a complete benchmark; the CLI exits 2 for a
finalized stop, 1 for validation failure. Reports and journals remain in the existing tenant
store. Use the same `FARADAY_DATA_DIR` and `FARADAY_TENANT` for the CLI and Studio.

## Read the measurements

Batches isolate each target and baseline/with-lessons arm. Their order is shuffled in every
round with the recorded seed; cases use the same shuffled order across targets in that round.
The runner uses a closed loop: as requests finish, it dispatches more up to the concurrency
limit. This is not a fixed arrival-rate workload. Warmup is reported separately and is included
in total usage. The runner does not clear or independently verify provider caches.

Per-batch p50/p95 latency includes the client request, parsing and grading. Completed requests
per second includes scheduling and durable local journaling overhead, including database writes.
Accepted requests per second counts answers that pass the configured grader. Errors remain in
the latency distribution when timing is known; inspect the error count alongside percentiles.
A batch interrupted before its timing was recorded has unknown throughput, not zero.

Usage is only provider-reported. Missing usage or unresolved attempts stays unknown; a partial
token total is not a full cost estimate. Raw reports include bounded provider request IDs,
model identity and cache/reasoning details where supplied. Error bodies and secret values are
not retained. Local deterministic test endpoints establish the runner's behavior, not real
model performance or competitive savings.

Repeated cases do not create independent quality evidence. Load reports cannot activate a
lesson set, bind a cost decision policy or generate a model recommendation. Run a separate
quality comparison before release. Whole ERP/tool workflows, streaming first-token latency,
fixed arrival rates, independently qualified cold starts and production capacity remain in
the [competitive benchmark plan](competitive-benchmark.md).
