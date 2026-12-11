# Synthetic LoRA pilot: 11 December 2026

Both the 4B and 8B training runs completed, but their short LoRA recipes performed
worse than the respective base models. Both remain unpromoted. Hosted baseline
inference uses a verified AWS service identity. Both 8B serving attempts
failed for capacity and were cleaned up. Training success alone is not serving
qualification; no 8B hosted responses were produced.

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
| Qwen3-8B base | 11/12 | 12 | 0.442 s, GPU generation only | No token tariff; shared job below |
| Qwen3-8B LoRA | 4/12 | 12 | 0.248 s, GPU generation only | No token tariff; shared job below |
| GPT-OSS 20B | 12/12 | 12 | 2.414 s, local Faraday API round trip | $0.00050707 |
| GPT-OSS 120B | 12/12 | 12 | 2.428 s, local Faraday API round trip | $0.00079845 |
| Claude Sonnet 4.6 | 11/12 first attempts; final answer correct on retry | 13 including one explicit retry | 0.743 s for the 11 original successful SDK calls | $0.00570240 including retry |
| Claude Sonnet 4.6, deployed Faraday API | 12/12 | 12; no retries | 1.421 s, hosted operator HTTP round trip | $0.00570240 |
| GPT-6.2 Sol | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |
| Claude Sonnet 5.5 | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |
| GPT-5.4 | Not measured: AWS account access denied | 1; remaining tasks skipped | Not a completed-response measurement | Unknown |

These latency columns have different boundaries and **must not be ranked as a
speed comparison**. The original Claude SDK suite used provider-default sampling/reasoning;
Qwen and GPT-OSS used temperature zero. All used a 256-token output ceiling.
The new hosted Claude suite used temperature zero, 256 output tokens and single
concurrency, on the same 12 frozen tasks. It passed all first attempts with no
retries. Its HTTP timer includes Faraday checks and AWS transport, and excludes
Cloudflare/browser network. Its temporary benchmark endpoint was disabled afterward.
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

Qwen3-8B ran the same fixed 20-step recipe on one NVIDIA A10G, using
`ml.g5.4xlarge` at the checked **$2.03/hour** rate. The program took **130.487
seconds**, with **393 billable training seconds** reported by AWS, for a
**$0.221608** compute estimate. Peak CUDA allocation was 16.864 GB. All 20
optimizer steps ran on CUDA and exported LoRA weights changed. Its score fell
from 11/12 to 4/12, so it is also unpromoted. The GPU-generation timing does not
include provisioning, data/image download or artifact upload.

| Cost component | Recorded estimate or state |
| --- | --- |
| Earlier 0.6B GPU training and hosting, including failed attempts | $1.355606 |
| 4B training and in-job base/LoRA evaluation | $0.151500 |
| First three failed 4B hosting attempts, creation to confirmed absence | $0.734268 upper estimate |
| Known GPU subtotal before fourth 4B hosting attempt | **$2.241374** |
| Fourth 4B hosting attempt | Endpoint absence verified; final cost unknown |
| Conservative GPU exposure through 4B cleanup | $15.126665, including the whole overnight observation gap |
| First 8B attempt, stopped while awaiting capacity | Billable seconds unknown; $0.414758 creation-to-confirmed-stop upper allowance |
| Completed 8B training and in-job base/LoRA evaluation | $0.221608 estimate at the selected instance rate; $0.305667 conservative admission rate |
| First 8B hosting attempt | Insufficient capacity; endpoint and cleanup resources removed; $0.369644 creation-to-absence upper estimate |
| Second 8B hosting attempt | Insufficient capacity with configured fallback; cleanup verified; $0.513229 creation-to-absence upper estimate |
| All recorded GPU exposure, conservatively bounded through verified cleanup | **$16.729962**, including observation gaps and admission-rate training estimates; not an invoice total |
| Separate Claude request through the new Faraday Converse API path | $0.00044220 token estimate; 3.4716 s; HTTP 200 |
| Two real Studio requests using hosted AWS identity, before and after restart | $0.00088440 token estimate; 1.663 s and 1.404 s API elapsed time |
| New matched hosted Claude suite, 12 first-attempt successes | $0.00570240 token estimate; 1.42055 s median hosted API round trip |
| All successful provider requests recorded above, including those separate requests | **$0.01403692** token estimate; excludes failed calls and infrastructure |
| Failed provider requests | Unknown; holds retained |
| Storage, registry and shared CPU charges | Not invoice-reconciled; separately allocated |

The first three 4B serving attempts stopped before loading weights. Native
SageMaker network isolation did not prevent a local credential proxy from
returning HTTP 200 during the third check; its body was not read. The fourth
attempt adds a Linux kernel restriction on outbound sockets and runs the worker
as a non-root user. The restriction passed a native Linux test, including child
processes, threads and incoming HTTP responses. That test alone does not qualify
GPU serving. AWS recorded its independent scheduler's successful `DeleteEndpoint`
at **09:03:54 UTC**. Endpoint absence and cleanup of the model, configuration,
schedule and cleanup role were verified at **16:58 UTC**. The API event is not a
billing stop timestamp. The whole unobserved window remains in the conservative
cost allowance; the final charge is unknown.

The allocation ledger reserves **$26.95**, leaving **$8.05 unallocated** within
the $35 total. Allocations are $21 for all GPU attempts, $3 for shared
infrastructure/storage/registry, $1.50 for CPU work, $0.15 for initial provider work
and $0.50 for earlier comparisons, plus $0.50 for five synthetic Studio test
prompts and $0.30 for the new matched hosted Claude suite. Allocations are not
charges or an AWS billing cap.
Token estimates exclude other infrastructure, and no invoices are reconciled.

## Larger model execution

Qwen3-8B, revision `b968826d9c46dd6066d109eabc6255188de91218`, is fully staged
(16.397 GB), with every object's size and SHA-256 metadata checked. The first job
was stopped after waiting for capacity; its independent stop resources were
removed only after terminal status was verified. The second job was accepted at
**17:40 UTC** with five eligible instance types: `ml.g6.2xlarge`, `ml.g5.2xlarge`,
`ml.g6.4xlarge`, `ml.g5.4xlarge` and `ml.g6e.2xlarge`. They offer a 24 GB L4/A10G
or a 48 GB L40S, depending on AWS availability. No Capacity Block was purchased.
AWS assigned an A10G at **17:52 UTC**, after about **11 minutes 48 seconds** in
the second attempt's capacity wait. Image download took about two minutes.
Training reached terminal success at **17:59 UTC**; its stop schedule and role
were removed after terminal status was verified. No training job is left running.

AWS measured **18 minutes 21.537 seconds** from job creation to completion:

| Stage | AWS elapsed time |
| --- | --- |
| Starting | 0.542 s |
| Waiting for an instance | 707.781 s |
| Downloading the training image | 121.463 s |
| Training process stage | 144.055 s |
| Uploading the generated model | 127.696 s |

The inner Python program measured 130.487 seconds within the training stage.
Capacity wait and model/image transfer dominate this small pilot. Potential
improvements are capacity fallback, cached base weights and an adapter-only
artifact path. None establishes a measured advantage over another provider yet.

The original estimate was **45–75 minutes after capacity is available**, including a
bounded 20-step LoRA job, base/trained evaluation, hosted inference and cleanup.
That was a planning estimate, not a measured training duration. Capacity wait,
program time, AWS billable seconds and model response latency are separate.

The training retry was admitted with a $2.80/hour worst-case rate and a 65-minute
training/stop-retry allowance. The completed job used the cheaper checked
$2.03/hour rate. The first 8B hosting attempt requested `ml.g5.4xlarge` at $2.03/hour, but AWS
returned insufficient capacity before starting the worker. Endpoint absence and
model/configuration/schedule/role cleanup were verified at **18:11:49 UTC**.

The second attempt requested **one worker total**, with automatic fallback in
price order: `ml.g6.4xlarge` ($1.654/hour), `ml.g5.4xlarge` ($2.03/hour), then
`ml.g6e.2xlarge` ($2.8026/hour). Its 35-minute deletion deadline and 25-minute
cleanup-retry window were installed before creation, with no autoscaling or reserved capacity. AWS instance pools
fall back when capacity is unavailable; they do not guarantee immediate capacity.
[AWS instance pool documentation](https://docs.aws.amazon.com/sagemaker/latest/dg/realtime-endpoints-heterogeneous.html).
The retry also failed with `InsufficientInstanceCapacity`. Endpoint absence and
model/configuration/schedule/role removal were verified at **18:27:28 UTC**. No
serving worker started, no 8B prompts were submitted, and no GPU endpoint remains
running. The corrected serving image still needs actual GPU qualification.

Admission rechecked prior exposure plus the completed training and hosting window
inside the existing $21 GPU allocation. These conservative windows are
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
**Studio v68**. EKS Pod Identity passed real Studio requests both before and after
redeployment. The operator uses automatically refreshed credentials, with no
personal AWS profile or static AWS keys. A forced SDK credential refetch and a
blocked instance-metadata probe passed; a natural multi-hour expiry soak is not
claimed. The role grants only scoped Bedrock inference/readiness. GPU provisioning
is not enabled through that role. The two-request allowance is exhausted and
further dispatch is blocked; its $0.02 hold is retained inside the comparison
allocation. See the [identity receipt](validation/workload-identity-2026-12-11.json).
PR 92 adds an automatic read-only connection check when opening **Try model**;
the check sends no prompt and reserves no inference budget.

The operator's regional AWS egress uses a pinned AWS IP-prefix snapshot, not a
hostname allowlist or PrivateLink. Worker network permissions are separate.
Production managed GPU execution still requires qualification. The reusable offline worker
socket restriction is merged in [PR 89](https://github.com/Faraday-Cage-AI/faraday-compute/pull/89)
after all 14 checks passed, including native Linux tests; that new wrapper has not
yet been qualified on a GPU. Human-feedback RLHF and online Harbor
policy training are separate from the earlier synthetic-reward smoke test. No
faster/cheaper claim against River, Fireworks, Baseten, Together or Bedrock is
supported by this pilot.

## Availability and performance gates

GPU capacity delayed the larger training run but was obtained. Its first serving
image has a locally reproduced startup-order defect: an unprivileged credential
file check tried to inspect a root-only directory. The corrected image checks for
credential material before dropping privileges, then installs the socket policy
and probes network denial before loading weights. Its credential checks passed
locally; cloud GPU serving qualification is still required.

The product launch blocker is connecting durable training submission, cancellation,
evaluation, artifact handoff, hosting and cleanup to the existing Studio run flow.
The managed controller currently implements Kubernetes and local qualification
backends. These SageMaker training jobs were executed by private pilot helpers;
they are not yet a managed SageMaker training backend that customers can use.
Hosted inference identity is qualified; that does not qualify this whole lifecycle.

The comparison target is total cost per correctly completed task at an agreed
quality level. Include failed runs, training amortization, startup and idle
hosting, model calls and shared infrastructure. Measure queue time, time to a
usable model, first-token latency and completed-response latency separately. A
speed or cost advantage needs the same tasks, output limits and concurrency on
each provider. Prefer the smallest passing model, retain an approved fallback,
reuse provisioned GPUs when justified by traffic, and shut them down when idle.
AWS on-demand pricing alone does not establish a competitive price advantage.
River already publishes per-token training and inference, and Fireworks offers
shared serverless capacity. Those deployment types have different idle-cost
economics from a dedicated GPU; use matched workloads before comparing costs.
[River pricing](https://river.ai/pricing), [Fireworks pricing](https://fireworks.ai/pricing).
