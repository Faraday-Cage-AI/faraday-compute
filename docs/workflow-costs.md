# Workflow cost plans

Per Datta, Compute build chat, 10 December 2026: cost is paramount. Compare the
expense of a whole workflow, including training and hosting, before claiming a
custom model is cheaper. A token price or synthetic benchmark does not establish
a production advantage.

Open a saved comparison in **Environments**, then **Cost plan**. The plan uses that
comparison's measured pass rate and reviewed request charges. Enter low, expected
and peak monthly attempts, then the costs for each endpoint. Saving a plan does
not start training, inference, deployment, or change a budget or release policy.

## Inputs and units

| Input | Allocation |
| --- | --- |
| Training and data preparation | Total setup expense divided by the selected 1–60 month horizon |
| Hosting, including idle capacity | Monthly expense |
| Storage and platform fees | Monthly expense |
| Human review, tools/retrieval, network/egress, scoring/retries/fallback | Expense per attempted task |
| Model requests | Average reviewed measured-trial request charges, or explicitly included in hosting |

Blank inputs remain unknown. Enter **0** only for no additional expense or a cost
already allocated to another field. Each model's entered costs need a price date
and reference, including zeroes. Record the quote, invoice, or internal estimate
and explain shared allocations. These are operator-supplied assumptions; Faraday
does not independently verify invoices or prices.

The starting volumes are 1,000 / 10,000 / 100,000 attempts per month and a 12-month
setup horizon. They are editable, unsaved worksheet defaults, not a forecast or
recommended capacity. Volume must be ordered low ≤ expected ≤ peak. All fields
use USD, with up to six decimal places in each amount.

## Calculation

For each endpoint and monthly volume:

```text
monthly cost = setup / horizon + monthly expenses
             + attempts × (per-attempt expenses + measured request cost)

projected passing tasks = attempts × (passed measured trials / planned measured trials)

cost per passing task = monthly cost / projected passing tasks
```

Failed attempts still incur expense. Warm-up charges remain in the comparison's
actual ledger, but are excluded from the per-attempt rate projected onto a month.
This differs from the report's **recorded model cost per pass**, which includes
warm-up. Small charges are divided using decimal arithmetic before projecting the
volume; displayed rounding does not silently erase them.

If hosting covers the model's request compute, choose **Already included in
hosting**. That sets the extra request-cost component to zero, not the hosting
cost. Otherwise the model's measured request costs must be reviewed in the ledger.
Monthly totals are withheld when any required expense is unknown, the comparison
is incomplete, or source permission is unavailable. Known components can appear
as a labeled subtotal. No passing trials means cost per passing task is unknown.

The plan exposes independent task counts alongside repeated trial counts. Its
`complete` field means the calculation's inputs are present. It does not establish
statistical confidence, deployment readiness, workload representativeness, latency,
capacity, cache behavior, or that the model is preferable to another provider.
Use an independently reviewed test set and frozen release thresholds for those
decisions. Low/expected/peak totals assume the same fixed monthly capacity and
per-task rates; review those assumptions if the volume requires more capacity.

## Saved evidence and changes

Every save keeps an immutable version containing the assumptions, actor, time,
comparison/model contracts, source eligibility, request-charge snapshot, calculated
projection and digest. It contains request metadata, not task prompts or answers.
The comparison must finish or stop before saving.

Charge corrections or source changes make the saved plan stale. Current totals
are hidden until **Use current charges** saves a new version after review. Saving
a new version with a blocked source still withholds its projection. The original
version's projection remains historical evidence of what was calculated at that
time; it is not a current projection. History downloads include the latest 50
versions and a `truncated` flag when there are more.

Updates bind both the current basis digest and expected revision. Concurrent edits
conflict instead of overwriting one another. An exact retry after a lost response
returns the already-saved version when its actor, assumptions and basis match.

## API and CLI

These endpoints require the workspace operator token or its configured company
identity. Inference and telemetry application credentials cannot access them.

```text
GET  /v1/environments/reports/{run_id}/cost-plan
POST /v1/environments/reports/{run_id}/cost-plan
GET  /v1/environments/reports/{run_id}/cost-plan/history
```

For POST, take `basis.digest`, `revision` and `spec` from GET. Submit them as
`basis_digest`, `expected_revision` and the edited `spec`. The endpoint set must
exactly match the comparison. Requests are limited to 64 KiB. A 409 means the basis
or assumptions changed; fetch the current plan and review the difference first.

The CLI uses the configured local store and makes no model requests:

```sh
faraday env costs REPORT_UUID
faraday env costs REPORT_UUID --template > costs.json
# Edit costs.json, preserving its basis digest and expected revision.
faraday env costs REPORT_UUID --save costs.json
faraday env costs REPORT_UUID --history
```

See [workflow comparisons](workflow-environments.md) for measurement boundaries
and the [competitive benchmark plan](competitive-benchmark.md) for evidence needed
to claim lower cost or faster results.
