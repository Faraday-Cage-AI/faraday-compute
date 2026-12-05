# Evaluations

Evaluation inputs are immutable JSONL bytes identified by SHA-256. Each row has `id`, `input`,
and `expected`, all nonempty strings. The bundled runner calls `/v1/chat/completions` with the
selected served-model name, temperature zero, and a bounded output-token limit.

| Metric | Meaning |
| --- | --- |
| `exact_match` | Case-sensitive equality after trimming outer whitespace |
| `contains` | The expected text occurs in the answer; useful only when this is a meaningful acceptance rule |
| `json_match` | Canonical JSON equality; key order is ignored and value types are retained |

These deterministic graders suit classification, extraction, and structured outputs. They do not
measure general reasoning quality, groundedness, or business outcomes automatically. LLM judges,
custom grader authoring and standard benchmark adapters remain extensions to build.

The runner evaluates the first `max_samples` nonblank rows in file order. It verifies the entire
file hash before requests. Score is passed cases divided by attempted cases, including failures.
A report passes only when score is at least `min_score` and there are zero request failures.
Errors are not retried or excluded to inflate the score. Empty or invalid datasets fail.

## Run inside the customer cluster

1. Deploy the candidate model and observe it ready.
2. Set `target_namespace`, `target_service`, and `served_model_name` in the eval spec.
3. Verify the dataset and copy its SHA-256 into the spec.
4. Create the plan, apply its foundation, and supply its data PVC and matching inference-key Secret.
5. Review, approve and apply the plan. The fixed runner is included in its immutable ConfigMap.
6. Observe completion and run `faraday results EVAL_PLAN_ID` before Job TTL expiration.

An evaluation threshold failure exits with code 2, so Kubernetes marks the Job failed while its
final JSON report still explains the quality result. Input errors or terminated Jobs may have no
valid report; `results` fails rather than synthesizing success.

## Run locally against an explicitly selected endpoint

```bash
export FARADAY_INFERENCE_API_KEY=YOUR_LOCALLY_SUPPLIED_KEY
uv run python -m faraday_compute.evaluator \
  --dataset examples/datasets/sentiment.jsonl \
  --dataset-sha256 7de2a18275baaea50adb15ff0d154f08db994fbf48a405dd3fb7478f78fe3f9e \
  --base-url http://127.0.0.1:8000/v1 \
  --model customer-model --metric exact_match --min-score 0.9
```

Use your secret manager or a protected shell environment for the key. Do not commit it.
Environment HTTP proxies and redirects are disabled by the runner, so credentials and payloads
are not forwarded through an unexpected proxy or redirect. Local endpoint choice is the operator's
responsibility; only cluster Jobs have Kubernetes-enforced network rules.

Reports contain aggregate score, counts, p50/p95 request latency and reported prompt/completion
tokens. Latency includes failures/timeouts and is end-to-end, not time to first token. Missing token
usage is recorded as zero, not an estimate. No per-case prompts, answers or API keys are logged.
The initial runner is sequential; it is not a throughput/load test.

## Compare candidates

```bash
uv run faraday release-check MODEL_PLAN_ID EVAL_PLAN_ID --baseline-id BASELINE_EVAL_PLAN_ID
```

The evaluation must target that exact candidate namespace, service, and model name. A baseline must
use the same dataset hash, scorer and case count. Eligibility requires passing the threshold,
no score regression, and a currently ready candidate. This reports a review decision; production
routing does not change. Keep generation settings and hardware comparable when interpreting
latency and token differences. Statistical confidence and significance tests are not implemented.
