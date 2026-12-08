# Choose a model using quality and total cost

Set the pass criteria and operating assumptions before running the final held-out comparison.
The workbench compares a frontier API, an open base model or a tuned model with the same tasks
and context. It can recommend the frontier API when private compute does not justify its cost.
It does not train a model, call an endpoint or change routing when creating a scorecard.

For comparisons against Together AI, Fireworks, Baseten and Bedrock, follow the
[competitive benchmark acceptance plan](competitive-benchmark.md). The current scorecard does
not establish a faster-or-cheaper claim or measure whole-workflow throughput under load.

```bash
faraday decide policy my-cost-assumptions.yaml
faraday learn compare LESSON_SET suite.yaml targets.yaml \
  --decision-policy POLICY_ID --dry-run --max-requests 200
# Review the preview before approving its digest.
faraday learn compare LESSON_SET suite.yaml targets.yaml \
  --decision-policy POLICY_ID --max-requests 200 --approved-plan PLAN_DIGEST
faraday decide assess REPORT_ID POLICY_ID
faraday decide show SCORECARD_ID
```

Start from `examples/decision-policy.yaml`, replacing its synthetic prices and model identifiers.
Studio has **Evaluations → Set cost assumptions**, saved policies and report scorecards. The UI
creates two-target policies; the CLI/API support two through five targets. Endpoint execution stays
on the operator host so provider credentials never need to enter the browser.

The targets file must include `model_revision` for every model. Use a pinned provider model version
or the exact privately served artifact digest, not a moving alias. These are operator declarations,
not cryptographic attestation from a provider. The comparison command checks target identities,
revisions, score threshold and minimum case count before calling any endpoint. It binds the saved
policy digest into the result. A hand-written policy digest in the target file is rejected by the CLI.

Use `evaluation_split: development` while choosing prompts and hyperparameters. Then freeze your
setup and run an independently collected suite labeled `evaluation_split: test`. The label does not
itself prove independence. Customer evidence and HTTP transport are also required for a recommendation;
synthetic, simulated, development or retrospectively priced reports only support an exploratory
scenario. Provider timeouts count as failures. Existing reports remain readable but cannot silently
acquire missing model revisions, token usage or pre-test policy binding.

## Cost calculation

The estimate divides total provisioned GPU cost and other monthly operating costs by monthly task
volume, adds token calls, retries, scoring, amortized training and human review, then divides by the
observed pass rate. Idle GPU time is shown as part of provisioned cost, never added twice. Review time
can differ between the baseline and prompt-guidance arms. Prices, volume, retries and review effort
are explicit assumptions; they are not measured invoices. Retry assumptions do not inflate accuracy.

Missing provider token usage produces **Unknown** when token charges apply. A zero pass rate has no
defined cost per success. Reported request errors block a recommendation because failed requests may
still incur unreported charges. Explicit zero prices are permitted for workloads billed by GPU time.

## Selection rules

Candidates must pass overall and per-slice quality thresholds, critical cases, error gates, minimum
sample count, model revision, optional 95% Wilson lower bound, cost ceiling and p95 latency limit.
Prompt-guidance candidates must also pass lesson coverage and introduce no new failures. Of eligible
candidates, the workbench chooses the lowest estimated cost per success, breaking ties on latency.
When none pass, it returns `review_failures`. It never recommends training merely because a base
model failed. Improvements require another measured experiment.

Wilson intervals describe the observed cases under a binomial model. Correlated workflow cases and
data drift limit their interpretation; they do not guarantee future performance. A comparison's
“with lessons” arm changes prompt guidance, not model weights.
