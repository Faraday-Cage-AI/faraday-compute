# Final-test criteria

Per Datta's Compute build requests on 10 December 2026, comparisons should be easy
to run from reviewed enterprise traces, with cost and data governance visible.
Freeze the test choices before observing final results. This complements the
[workflow cost plan](workflow-costs.md); it does not configure compute or deploy a model.

In Studio, open an environment and **Evaluation rules → Prepare final test**.
Choose endpoints and task limits, preview, then **Set criteria**. Enter the minimum
pass rate, independent group count and independence review. Optional controls cover
critical tasks, tool slices, recorded rollout latency and full estimated cost.
Save, review the destinations and allowance, then explicitly run the comparison.
Saving criteria makes no model requests. Existing rules reopen their exact preview
or their already-admitted report. Results show **Criteria met**, **Criteria not met**,
or **Incomplete**, with each measured value and threshold available in the details.

## What is frozen

- Exact environment ID, test-file hash, selected task IDs and business-group hashes.
- Endpoints, declared model revisions, templates, protocol, ordering, repeats,
  concurrency, request limit, warm-up, deadline, capture and budget contracts.
- Numeric thresholds, critical task IDs, tool-slice thresholds and review reference.
- Optionally, one complete, current development cost-plan revision for the same
  environment and model contracts. Its assumptions are copied into the rules.

Each environment's test partition admits only one comparison, with or without
rules. Admission is atomic with the saved report/queue record. Cancellation,
failure, worker restart, choosing fewer tasks and creating another rule set do not
reset that use. An existing test report prevents new rules from being frozen.
Use development data while iterating; use a new independently reviewed test set
for a new final test. Reads and previews never consume the test partition.

This is instance-local evidence. Imported copies, different grouping, other
instances and external test access cannot be detected. Independence is an operator
declaration. Remote model revisions and templates are also declarations; common
moving revisions (`main`, `HEAD`, `latest`) are rejected, but provider immutability
is not proven by a supplied revision label or digest.

## Assessment

The report must match the frozen preview and rule digest. The complete saved
schedule determines measured cases; missing, duplicated or unverified cases cannot
become passes. Missing or withdrawn sources withhold assessment. Repeated trials
count toward pass rate and latency but never add independent groups. Every measured
trial of a critical task must pass. Tool thresholds use trials containing that tool.

Optional group confidence uses the lower end of a two-sided 95% Wilson interval
over independent business groups. A group passes only if every measured trial in
that group passes. See the [NIST interval definition](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm).
Independence and representative sampling remain assumptions. At most 20 selected
tasks cannot establish arbitrary confidence thresholds. This does not adjust for
multiple model comparisons or repeated model selection.

Latency is recorded model rollout p95, excluding live tool work and Harbor
verification. Full cost combines frozen development assumptions at expected monthly
volume with final-test outcomes and current reviewed request charges. Missing charges
or unresolved outcomes keep cost unknown. Charge corrections can change assessment
without new requests. Later development cost-plan edits never change frozen assumptions.
Prices and charges are operator-recorded estimates.

Synthetic and non-Harbor comparisons are exploratory. Customer-data Harbor results
still measure recorded paths, not live systems or online policy optimization.
Nothing automatically selects or deploys a model or asserts a provider advantage.

## API and CLI

All routes require an operator identity. Scoped trace/inference keys cannot use them.

| Method | Path | Result |
| --- | --- | --- |
| GET | `/v1/environments/{id}/evaluation-policies?max_cases=20` | Rules, test-use state, task metadata and eligible development cost plans |
| POST | `/v1/environments/{id}/evaluation-policies` | Freeze reviewed criteria, maximum 64 KiB |
| GET | `/v1/environments/evaluation-policies/{rule_id}` | Criteria plus admitted report ID |

POST accepts `id` (UUID), `name`, the test `comparison` spec, its current `approved_plan`
digest, and `criteria`. Reuse the UUID and exact request after a lost response:
the same actor/environment/body returns the record; changed choices are rejected.
Set `evaluation_policy_id` in the normal comparison preview/run spec. The new approval
digest includes the criteria. Consent, destination, budget and stop controls still apply.

On the operator host with the same data directory and tenant:

```sh
faraday env benchmark ENV_ID --model baseline --model candidate \
  --protocol json_actions --split test --max-cases 3 > preview.json
faraday env rules ENV_ID --template preview.json > rules.json
# Edit thresholds and independence_ref; explicitly set independence_reviewed to true.
faraday env rules ENV_ID --save rules.json
faraday env rule RULE_ID
faraday env benchmark ENV_ID --model baseline --model candidate \
  --protocol json_actions --split test --max-cases 3 --rules RULE_ID
# Add --run only after reviewing destinations, allowance and the exact preview.
faraday env report RUN_ID
```

The template leaves independence unapproved. `env rules ENV_ID` lists saved criteria
and test usage. Historical reports without rules remain readable; no assessment is
fabricated retrospectively.
