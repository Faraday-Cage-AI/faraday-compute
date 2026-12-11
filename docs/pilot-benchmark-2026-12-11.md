# Synthetic LoRA pilot: 11 December 2026

The 4B training run completed, but the trained model performed worse than its base.
It remains unpromoted. The larger 8B run is prepared, with execution waiting for
renewed AWS authentication and completion of the current hosting qualification.

Per Datta, Compute build chat, 11 December 2026: try LoRA on a larger model, benchmark
against other models, record approximate time and all run costs, and keep total
incremental pilot spend within **$35**. No customer data is used.

## Task results

The frozen suite contains 12 synthetic maintenance decisions: return `READY`,
`WAIT_FOR_PARTS` or `SAFETY_HOLD`. The training set has 35 examples and development
has 13, with separate business groups. Exact answers pass only after a completed
response; truncation, malformed answers and failed calls do not pass.

| Model | Correct tasks | Attempts | Recorded median | Successful-call token estimate |
| --- | --- | --- | --- | --- |
| Qwen3-4B base | 8/12 | 12 | 0.371 s, GPU generation only | No token tariff; shared job below |
| Qwen3-4B LoRA | 3/12 | 12 | 0.254 s, GPU generation only | No token tariff; shared job below |
| GPT-OSS 20B | 12/12 | 12 | 2.414 s, local Faraday API round trip | $0.00050707 |
| GPT-OSS 120B | 12/12 | 12 | 2.428 s, local Faraday API round trip | $0.00079845 |
| Claude Sonnet 4.6 | 11/12 first attempts; final answer correct on retry | 13 including one explicit retry | 0.743 s for the 11 original successful SDK calls | $0.00570240 including retry |
| GPT-6.2 Sol | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |
| Claude Sonnet 5.5 | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |
| GPT-5.4 | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |

These latency columns have different boundaries and **must not be ranked as a
speed comparison**. The Claude suite used provider-default sampling/reasoning;
Qwen and GPT-OSS used temperature zero. All used a 256-token output ceiling.
GPT-OSS models are open-weight baselines, not a designation of current frontier
capability. Twelve easy synthetic tasks do not establish enterprise quality.

Claude's original twelfth call was throttled. Its failed-call cost remains
unreconciled and its hold is retained. One separately recorded retry returned the
correct answer, so 12/12 returned answers were correct across 13 total attempts.
Approved model agreements did not resolve the other models' account restrictions.
There was no hidden automatic retry or fallback.

## Training and hosting cost

Qwen3-4B ran 20 real CUDA LoRA SFT optimizer steps on one NVIDIA A10G with 24 GB
memory, rank 8, learning rate 0.0002, batch size 1 and sequence limit 256. The
program took **104.236 seconds** including base evaluation, training, export and
trained evaluation. AWS reported **360 billable training seconds**, estimated at
**$0.1515**. The artifact is hash-verified and contains changed LoRA weights.

| Cost component | Recorded estimate or state |
| --- | --- |
| Earlier 0.6B GPU training and hosting, including failed attempts | $1.355606 |
| 4B training and in-job base/LoRA evaluation | $0.151500 |
| First three failed 4B hosting attempts, creation to confirmed absence | $0.734268 upper estimate |
| Known GPU subtotal before fourth 4B hosting attempt | **$2.241374** |
| Fourth 4B hosting attempt | Final cost unknown; $1.515 reserved for its full cleanup/retry window |
| Separate Claude request through the new Faraday Converse API path | $0.00044220 token estimate; 3.4716 s; HTTP 200 |
| All successful provider requests recorded above, including that separate request | **$0.00745012** token estimate; excludes failed calls and infrastructure |
| Failed provider requests | Unknown; holds retained |
| Storage, registry and shared CPU charges | Not invoice-reconciled; separately allocated |

The first three 4B serving attempts stopped before loading weights. Native
SageMaker network isolation did not prevent a local credential proxy from
returning HTTP 200 during the third check; its body was not read. The fourth
attempt adds a Linux kernel restriction on outbound sockets and runs the worker
as a non-root user. The restriction passed a native Linux test, including child
processes, threads and incoming HTTP responses. That test alone does not qualify
GPU serving. Its independent AWS deletion timer was set for **09:03 UTC**. That
deadline has passed; endpoint absence and final cost remain **unverified** because
AWS SSO expired. No further GPU resource is submitted until cleanup and remaining
budget have been checked against AWS.

The allocation ledger reserves **$17.15**, leaving **$17.85 unallocated** within
the $35 total. Allocations are $12 for all GPU attempts, $3 for shared
infrastructure/storage/registry, $1.50 for CPU work, $0.15 for initial provider work
and $0.50 for comparisons. Allocations are not charges or an AWS billing cap.
Token estimates exclude other infrastructure, and no invoices are reconciled.

## Larger model next

Qwen3-8B, revision `b968826d9c46dd6066d109eabc6255188de91218`, is downloaded
(16.397 GB). S3 staging stopped when AWS credentials expired, with **11.179 GB**
verified uploaded. Resume checks object size and SHA-256 metadata before reusing
each file. No 8B GPU job has started. The estimate is
**45–75 minutes after authentication and capacity are available**, including
staging, a bounded 20-step LoRA job, base/trained evaluation, hosted inference and
cleanup. It is an estimate, not a measured training duration.

The additional training and hosting window is allocated **$3.15625** of compute:
up to 65 minutes for training/stop retries and 60 minutes for hosting/cleanup
retries at the checked maximum rate of $1.515/hour. These conservative windows are
not an expected runtime, a fixed quote or a billing cap; storage/registry are
covered by their separate allocation. Admission counts the previous endpoint's
whole unobserved window as possible cost until evidence narrows it.

The recipe and task suite stay fixed for the size comparison. Prior test results
have already been inspected, so this is not a fresh independent model-selection
test. Select any improved recipe on development data, then use a new untouched
test set before a production quality claim.

## Evidence and limits

The [sanitized machine-readable record](validation/qwen4b-benchmark-2026-12-11.json)
contains per-task outcomes, token usage, timing boundaries, artifact/suite hashes,
source-receipt hashes, unknown costs and the remaining work. Private credentials,
account identifiers and artifact locations are excluded.

The model-to-workflow benchmark UI and Converse registration are deployed in
**Studio v65**, with private sign-in verified on 74 routes. The new Converse
transport passed a real local API request. Production AWS workload identity and
managed GPU execution still require qualification. The reusable offline worker
socket restriction is merged in [PR 89](https://github.com/Faraday-Cage-AI/faraday-compute/pull/89)
after all 14 checks passed, including native Linux tests; that new wrapper has not
yet been qualified on a GPU. Human-feedback RLHF and online Harbor
policy training are separate from the earlier synthetic-reward smoke test. No
faster/cheaper claim against River, Fireworks, Baseten, Together or Bedrock is
supported by this pilot.
