# Compare with a baseline

Per Datta's Compute build requests and FC3 acceptance criteria, compare models on
the same reviewed tasks and keep uncertain results visible. In a saved workflow
comparison, choose **Compare with baseline**. Select the baseline, inspect the
changes and download the JSON snapshot. Updating this view reads existing evidence;
it never submits a comparison, spends a request allowance or deploys a model.

The view compares:

- Pass rate: candidate minus baseline, in percentage points. Failures and recorded
  tool coverage gaps stay in the denominator.
- Recorded rollout p95: candidate minus baseline, in milliseconds. This includes
  recorded model/tool-result replay, not live tool work, queueing or Harbor verification.
- Estimated total cost per passing task: candidate minus baseline, in USD. Uses
  expected monthly volume, amortized training/data preparation, hosting/storage/
  platform costs, review/tools/network/fallback and measured request charges.

For costs, frozen evaluation-rule assumptions take precedence. Otherwise the view
uses this run's latest saved, current cost plan. An absent, incomplete or stale plan
keeps cost unknown. A corrected charge invalidates a previously reviewed run cost
plan until reviewed again. Frozen assumptions remain fixed while current charges
are rechecked. Inference explicitly included in hosting is not charged twice.
Zero passing trials never become zero cost. Warm-up is excluded from these measures;
the original report still retains its requests and charges.

## Uncertainty and its limits

The implementation uses a paired, nonparametric group percentile bootstrap. Each
resample draws the original number of independent business groups with replacement.
Every selected group's tasks, repeats and all endpoint results travel together.
Measures are recomputed from the resampled trials; larger groups retain their trial
weight. Repeated trials do not add independent groups. Pairing requires matching
task/repetition identities and a complete verified schedule for every endpoint.

There are 9,999 deterministic resamples with seed 20261210. The displayed approximate
95% family intervals use a Bonferroni adjustment for all unordered model pairs times
three measures, including unavailable measures. This covers changing the baseline
within the same report; it does not cover searching across runs, changing group
definitions or selecting a favorable subset. The individual interval confidence and
comparison count are included in the download. A range crossing zero is inconclusive.

At least 20 independent groups are required for an interval. This is a conservative
product floor, not a proof that 20 groups are sufficient. Small or unrepresentative
samples and tail percentiles can still yield inaccurate intervals. Constant
resamples, collapsed bounds or any undefined cost resample with no successes withhold
the affected interval. Missing timings do not become zero. Missing or withdrawn
sources, mismatched schedule identities and unverifiable evidence withhold analysis.

Bootstrap intervals are approximate. Bonferroni does not repair inaccurate individual
intervals. Independence and representative sampling are assumptions, not externally
verified facts. Cost uncertainty reflects the sampled tasks with fixed assumptions;
it does not capture invoice accuracy, price changes, capacity scaling or future load.
Synthetic or recorded-path results do not prove live-system performance.

This view is always **exploratory**: the baseline and relative question are selected
after observing results. Existing frozen absolute evaluation criteria remain separate.
There is no automatic winner or deployment recommendation. A pre-agreed relative
non-inferiority/superiority decision still requires a separately frozen protocol and
representative provider qualification.

Method references: [SciPy percentile bootstrap and paired resampling](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html),
[Cameron and Miller on cluster inference and small-cluster limitations](https://facultysites.dss.ucdavis.edu/research/Cameron_Miller_JHR_2015_February.pdf),
and [NIST Bonferroni intervals](https://www.itl.nist.gov/div898/handbook/prc/section4/prc473.htm).

## API and CLI

Operator identities only; scoped application/trace keys cannot read the report.

```text
GET /v1/environments/reports/{run_id}/paired-comparison?baseline=baseline
```

On the operator host with the same tenant and data directory:

```sh
faraday env compare-results RUN_ID --baseline baseline > comparison.json
```

Omitting `baseline` selects the first endpoint in the approved comparison. A report
needs at least two endpoints. Old reports without a verifiable batch schedule remain
readable in the original report but cannot acquire fabricated paired results.
The snapshot carries its evidence digest, method version, source/data identity,
assumption revision or frozen-rule digest, check time and explicit scope. A download
is the displayed snapshot; refresh to incorporate subsequent charge/source changes.
