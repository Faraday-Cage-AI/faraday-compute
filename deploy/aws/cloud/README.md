# Hosted Studio on AWS

Use this release for a single synthetic workspace. Open the HTTPS URL from the stack output.
Studio uses an invitation-only Cognito pool. A company code starts the session. The browser
can renew access for up to 30 days. Revocation, expiry or changes to the approved operator list
can require another sign-in. There is no desktop relay, stored IAM user key or public Lambda URL.

## Deployment and recovery

1. Use a trusted cloud runner in the account and region of a reviewed, versioned
   [private Studio](../studio/README.md). Use its private plan and encrypted workspace.
   Keep its single-job dispatchers scoped to approved job names. The default release has no GPU
   launch permissions. Only a separate execution policy can authorize a synthetic batch.
2. Deploy `identity.yml` using CloudFormation. Provision the named operators via
   Cognito AdminCreateUser with a verified business email and suppressed invitations.
   Record each confirmed subject ID and its approved address. No self-registration.
3. Get the `cloud-release` artifact from the **Cloud Studio bundle** workflow for the
   reviewed commit. Verify the GitHub run owner, event and commit, then record the SHA-256 of
   the enclosed `cloud.zip`. Never use an artifact from a contributor fork.
4. In AWS CloudShell with boto3, run `python3 -m deploy.aws.cloud_stack private.json cloud.zip`.
   Keep the input outside source control. It contains `stack`, the private Studio `plan`,
   `identity` (Pool and Client stack outputs), `operators` (subject to email), `tenant`,
   `role` (IAM role name allowed to sign MCP requests), `sha256` and optional `study`.
   Store no provider tokens in the configuration. The Lambda versions verify the ZIP digest.
5. Test an anonymous workspace read (401), an unsigned MCP request (403), a signed
   `list_compute_targets` and a verified browser session. Invoke the private Recheck
   version with `{"action":"recheck"}` to test the service role with no administrator session.
   The role signs requests to just this API's POST /mcp and writes one private versioned
   routing receipt. An EventBridge rule repeats this check on terminal SageMaker events
   for the benchmark job prefixes. No timed GPU keepalive or automatic rental.
6. For rollback redeploy a known good digest with its matching private configuration.
   Before each allowed edit, the backup role writes and reads back the exact new S3 version
   and verifies its SHA-256. Noncurrent copies expire after seven days. To recover, pause
   writes, restore the selected version into an isolated copy, verify the archive and
   restore the database to the same point in time, then switch only after operator review. Never restore a stale budget
   over active reservations. The recovery bucket and identity pool survive stack removal.

## Connections

Use the AWS console in the deployment region to create Standard SecureString parameters
with the default SSM key. The provider check reads those two names. Funded releases also
allow the private execution role to read a credential for each enabled provider. Checks read catalogs and never return keys or forward redirects.

| Parameter | Value fields | Read check |
| --- | --- | --- |
| `/faraday/studio/modal` | JSON object with `region` (us-west or eu-west), `key` (Proxy Token ID) and `secret` | [Model API catalog](https://modal.com/docs/guide/endpoint-integrations) |
| `/faraday/studio/shadeform` | JSON object with `key` | [On-demand GPU catalog](https://docs.shadeform.ai/api-reference/instances/instances-types) |

Alternatively deploy `deploy/modal/probe.py` on a trusted Modal cloud runner and use
`host` in place of `region`. The check requires a private proxy-protected CPU function.
Catalog access alone does not qualify a GPU, worker, checkpoint, price or customer data path.

### Private Modal SDK check

An operator can set `plan.modal_sdk` to an object with `workspace` and `layer`.
Pin a version of the `faraday-modal-sdk` Lambda layer in the same AWS account
and region, built with Modal 1.7.0 for Linux x86_64 and Python 3.12. Store the
deployment credential as an SSM SecureString at
`/faraday/studio/modal-<workspace>-deploy` with fields `token_id` and
`token_secret`. Rotate the credential before expiry.

Only the private identity function can read this deployment credential. It verifies
the workspace through the SDK and returns a boolean. The Targets function can invoke
that version, without receiving the credential. No proxy token or web endpoint is
needed for this check. A separate approved execution policy and private batch
controller are still required for paid Studio jobs.

## Routing

`deploy.aws.study_import.extract` accepts reviewed aggregate continuous-batching and
training reports plus their ISO measurement dates. Supply the returned collection as
`study`. Keep source records private. Update the release after accepting new evidence.
A completion event rechecks the approved study. It cannot make arbitrary job output trusted.

Studio and signed MCP `recommend_compute` use the same selector. Optional `windows` and
`idle_seconds` model repeated inference windows on a single cold allocation. Each window has
the workload's recorded sample count. Cost includes billing granularity, setup, idle,
transfer and other supplied charges. The AWS pilot receipts cover GPU compute alone.
A cold quote charges all billed time outside the measured windows once. It is a conservative
estimate and includes setup, warmup and teardown. Warm cost covers the timed window alone.
Pick the lowest cost per correct answer meeting the fixed baseline's accuracy, false-release
and p95 bounds. Repeats use the most conservative observed figures. This is a development
comparison. Passing a relative benchmark does not establish adequate absolute accuracy.
Training prefers the cheapest run of the same recipe that reached the accuracy target.
If all trials fell short, the cheapest one appears as below target for comparison only.
Execution independently enforces the training floor.

To restrict `recommend_compute` to inference, supply any of `min_accuracy_bps`,
`max_false_releases` or `max_p95_ms`. For example, the following request requires
at least 95% exact matches, zero false releases in the measured window and
p95 latency of at most 500 ms.

```json
{"name":"recommend_compute","arguments":{"windows":10,"min_accuracy_bps":9500,"max_false_releases":0,"max_p95_ms":500}}
```

These optional limits apply before ranking by cost. They can only tighten
the study baseline. They exclude training and retired comparisons. Each result
includes the requested limits and independent sample count per window.
If every option fails, `choice` is null and `rejected` lists the reasons.
Repeating a window models spend without increasing the accuracy sample size.
A recommendation neither starts a job nor changes the operator's policy.

The selected profile includes a `costs` breakdown. GPU time covers processing,
overhead, idle time and any extra seconds from billing minimums or rounding.
Use `transfer_usd` and `other_usd` for costs paid once per allocation. Set
`per_window_usd` on an inference option for charges that recur with every measured
window, such as a per-request service fee multiplied by the sample count. That fee
enters both active and full-session costs. Do not include it in the hourly rate too.
Set `require_window_cost: true` on the workload when every option must report
it, using zero for a verified absence of incremental fees. Older studies without
this requirement assume zero. These estimates do not include unreported costs.

A study may pin `model` and integer `concurrency` on the workload and each
option. New inference imports set both. The selector requires exact matches
when pinned. Set `min_memory_gib` on the workload and `memory_gib` on each option
to require a GPU memory floor. Set `min_window_s` to require a sustained sample.
Only the measured processing time counts toward that floor. Repeats, setup and
idle time cannot turn a short sample into a sustained measurement. Missing
required fields, zero processing time and inconsistent counts exclude that
option before the provider capacity check. Legacy studies without these
constraints still rely on the approved workload ID. Review and reissue worker
approvals after importing new evidence.

No approved match, no selection. Data older than seven days, a missing provider, a different
model or traffic shape, or unqualified evidence cannot win. A quote neither reserves funds
nor starts a job. The operator can preview an exact batch separately.

## Running one approved batch

This path runs synthetic training or batch inference. It does not publish an endpoint or
accept a dataset, a command or an image from a caller. Keep customer workloads out of this
workspace. A completed job still needs an independent model evaluation.

1. In Studio, choose **Details** on a measured workload. On MCP, use `recommend_compute`
   for historical estimates and `list_jobs` for approvals and reservations. A zero execution
   limit means the release cannot start GPUs. The historical pilot ledger is separate.
2. For an approved workload, select **Review run** or call `preview_job` with its
   `workload` ID. The live selector filters the measured profiles to approved workers,
   checks quality, region and time bounds, and applies each maximum reservation. It ranks
   eligible training jobs by estimated cost and inference by cost per correct answer.
   Only one full recorded workload window is executable. Scenario estimates cannot be submitted.
3. Show the exact provider, model workload, region, estimated cost, time and reservation.
   After approval, use **Reserve and start** or `submit_job` with `workload` and `quote`.
   Quotes expire at the next five-minute UTC boundary or earlier at ticket expiry.
   A different winner requires a fresh preview. Repeating the original submission returns
   its receipt. Never switch providers on a timeout.
4. Use `get_job` and `stop_job` with `job_id`. Confirm before requesting a stop.
   The authenticated JSON equivalents use POST at `/cloud/jobs/<tool>`, a same-origin
   browser session, `Content-Type: application/json` and `X-Faraday-CSRF: 1`. The MCP
   audit role cannot access any of these job tools.

## Private release policy

Omit `execution` for an unfunded release. To add a reviewed batch to the private release
input, use the shape below. This example is intentionally inactive. It contains no secrets.
The operator supplies immutable worker digests and qualified measurements for the same model,
data snapshot, split, task and operation across providers.

```json
{
  "execution": {
    "synthetic_only": true,
    "limit_cents": 0,
    "providers": ["modal", "shadeform"],
    "tickets": {
      "WORKLOAD_ID": {
        "serial": "trial-001",
        "expires": 0,
        "auto_submit": false,
        "profiles": {
          "PROFILE_ID": {
            "evidence": "SHA256_OF_OPTION",
            "image": "ghcr.io/example/worker@sha256:REPLACE_WITH_DIGEST",
            "operation": "inference",
            "runtime_s": 300,
            "hold_cents": 0,
            "host": "team--faraday-batch-control.modal.run"
          }
        }
      }
    }
  }
}
```

Use one entry per qualified option. Set `evidence` to `execution.fingerprint(option)` from
`deploy.aws.cloud`. Set `expires` to a UTC Unix timestamp. Each workload and serial is
single-use across all releases. The job ID is `execution.fingerprint([workload_id, serial])[:32]`.
Select `train` for training. Include setup, shutdown, storage, CPU, memory, transfer and
billing increments in the rate and reservation. Use the same cumulative workspace limit across
releases, accounting for all prior reservations. Verify current rates and queue behavior
before approving each ticket. A reservation limits admission. Provider invoices can still
differ from estimates.

Setting `auto_submit` to the boolean `true` in a trusted deployment explicitly preapproves
the listed profiles and their full reservations. A private EventBridge invocation checks every
two minutes, monitors active jobs first, and can consume one unused approval without a browser
session. Manual and scheduled execution share the same conditional reservation. Unconfirmed
submissions block further rentals. There is no keepalive GPU.

### Provider requirements

- **AWS** — Include `aws` in the provider list and set `execution.role` to a dedicated
  `faraday-batch-*` SageMaker execution role in the same account. Give that role access only
  to the reviewed ECR repository and the output prefix `studio-cloud/results/`. The image
  lives under `faraday-batch/` in that account and region and contains the synthetic inputs.
  SageMaker runs a single isolated training job for either operation. The image must accept
  SageMaker's train command and write results to `/opt/ml/model`. Verify the output separately.
- **Modal** — Use a trusted cloud runner with Modal 1.7.0. Supply `FARADAY_BATCH` as JSON
  containing exactly `job_id`, `expires`, `operation`, `profile`, `sku`, `region`, `timeout`
  (runtime seconds) and `image`. Run `modal deploy deploy/modal/batch.py`. The image needs
  Python and an executable `/opt/faraday/run`. Keep one live ticket per controller. Set the
  Modal parameter to a JSON object with `host` (the matching controller hostname), `key`
  and `secret` from a [proxy token](https://modal.com/docs/guide/webhook-proxy-auth).
  Check access in Studio. GPU work runs with network access blocked. Verify the worker
  result and artifact retention separately before qualifying a model.
- **Shadeform** — Use `cloud` in place of `host` for the underlying cloud in the
  [on-demand catalog](https://docs.shadeform.ai/api-reference/instances/instances-types).
  Only a single GPU container with the exact quoted rate, region and available SKU qualifies.
  Use a digest-pinned autonomous image with no inbound ports. Both time and spend thresholds
  are sent on [creation](https://docs.shadeform.ai/api-reference/instances/instances-create).
  Check deletion independently. Rental status alone never marks model output successful.

### Recovery

The private ledger uses conditional writes to a versioned S3 object. Missing or corrupt state
blocks execution. The deployment identity initializes it only on first installation. Every
submission reserves its full hold before contacting a provider, including failed starts.
A status or stop call never refunds money. At most two active jobs and 256 retained receipts
are supported. Before manual reconciliation, pause approvals, stop the scheduler and drain
in-flight handlers. Match each job ID to the provider record, confirm termination and actual
billing, preserve the existing receipts and record the accounting decision. Leave unknown
costs reserved. Keep the same provider permissions and image bindings while jobs run.
Never erase a receipt to repeat a job.

### Qwen3-4B LoRA on SageMaker

The private workload ID is `qwen3-4b-lora-balance-v1`. Open **Workspace → Review
Qwen3-4B LoRA run**. For a signed MCP client, call `list_jobs`, then `preview_job`
with that workload. Inspect every GPU choice, rate, estimated cost, time limit and
hold in the preview. Submit the exact approved quote once. A new preview never
extends an old quote. The browser and MCP use the same reservation and receipt.

This job trains on 256 synthetic orders with the inventory balance supplied. It
chooses a checkpoint on 48 separate examples and tests a fresh reload on 96
other examples. **Check status** and `get_job` report the selected GPU, stage,
billable seconds and estimated compute cost. A completed receipt includes the
checkpoint digest, test digest, base and adapter scores, unsafe approvals and
warm model latency. The job ends after evaluation. It publishes no endpoint.
Treat this as an infrastructure test. The supplied inventory calculation makes
it a different task from interpreting raw orders.

For a private deployment, add an `execution.lora` object to the release policy
above instead of `execution.role`. Use an `image` pinned to the same-account
`faraday-training` ECR repository, the SHA-256 of the release's
`deploy/qualification/gpu.py` as `worker_sha`, and the existing, verified
`<pilot>/inputs/qwen4b/<revision>/` object prefix as `model_prefix` in the
release bucket. The deployer stages only the hash-checked worker from the CI
bundle. The stack creates a dedicated SageMaker role. The controller reads only
the job archive, checks the model and adapter hashes and recomputes scores from
the submitted predictions. See [GPU qualification](../../qualification/README.md)
for the source of the model and split digests.

Bind each approved training profile to the same image and worker SHA, a
measured option with this workload ID, a 300–1,200 second runtime and a hold
that covers the most expensive approved choice. The preview groups only
independently eligible L4 and A10G options with identical constraints. One
SageMaker request asks for one instance, preferring the cheapest measured run.
The recipe accepts `ml.g6.xlarge` and `ml.g6.2xlarge` for L4 and
`ml.g5.xlarge` and `ml.g5.4xlarge` for A10G. Measure each host separately,
including model download and checkpoint upload. A smaller host can take
longer even with the same GPU. A new host requires its own approved evidence.
Set `max_unsafe` and `max_p95_ms` on the training study to exclude runs that
exceed either limit. Both limits are mandatory for the three-provider fleet.

A queued request is recoverable until its quote expires. A claimed request is
never automatically submitted twice. When a response is lost, reconcile by
`fc-batch-<job_id>`. Keep the hold until billing reconciliation.

Stack updates require all existing jobs to be terminal. The deployer conditionally
locks the versioned ledger during replacement and preserves the receipts. If
an update is interrupted, check CloudFormation for completion or rollback,
confirm the live worker policy and verify no active job before clearing the
`deploying` marker. Restore only the version field to 1 with a fresh release
nonce and an If-Match write against the inspected ETag. Never overwrite a
newer ledger version.

### Route one synthetic LoRA run

Open **Compare GPU routes** or call `preview_job` with
`qwen3-4b-lora-routed-v1`. Confirm the mode, options, rates, estimates, deadlines,
hold and quote before calling `submit_job`. Use `get_job` for progress. Closing
Studio leaves an AWS schedule polling the same ledger every two minutes. An
operator can request cancellation with `stop_job`. Keep monitoring until shutdown
is confirmed.

The normal mode chooses the least expensive measured training run that meets the
reviewed quality and latency thresholds. Each run reloads its adapter and makes
96 held-out predictions. A controller can decline before allocation, for example
when the regional VM price changes. Only a confirmed refusal advances to another
approved route. An ambiguous response, failed quality check or cancellation
cannot automatically rent a substitute. The explicit **comparison** mode
continues to the other quoted providers after a verified result and records each
receipt. A failed provider makes the comparison incomplete. A stopped rental ends
the job in both modes, including a provider timeout. The study deadline bounds
each GPU runtime and the entire normal job. A comparison combines one deadline
per provider, up to one hour in total.

Only the fixed synthetic recipe is eligible. The worker may never receive
customer data. The Shadeform VM downloads public model weights and receives
short-lived upload forms for its own result and progress files. Modal runs with
network access blocked. The AWS role requires SageMaker network isolation.
A successful batch checks the checkpoint and benchmark. It does not publish
an online endpoint or certify a provider for private data.

For the release, keep `execution.lora`, set `providers` to the three providers,
set `tickets` to an empty object, and supply `execution.fleet` with a new
`serial`, epoch `expires`, explicit boolean `qualify_all` and reviewed `study`.
Use a single train study with the routed workload ID, 96 samples, approved
regions, deadline, minimum correct, maximum unsafe and maximum p95. Each
option also binds its worker SHA-256 and both split digests. Include the
controller estimate in `other_usd`. Refresh evidence after seven days.
Keep previously committed amounts in the workspace limit. The full hold
covers every authorized attempt, including the case where no provider runs.

If an attempt is unconfirmed, inspect the AWS state machine and the matching
CodeBuild project named `fc-route-<provider>-<job_id>`, the private dispatch
status and the provider account. For SageMaker check `fc-batch-<job_id>`.
Do not restart an ambiguous job. Confirm termination and reconcile provider
billing first. Every release preserves the claim and receipt history.

### Release verification for a Modal training job

The controller records the unique app ID when the ephemeral job opens. It
checks that exact app in the configured workspace on success, cancellation
and errors. A release requires a stopped app with zero tasks. If the ID is
missing, the description differs, or the provider cannot confirm shutdown,
the job remains unconfirmed. Preserve its budget reservation and reconcile
the provider history before another launch. Never use an app name to stop
a job or mark it released based on local process exit alone.

### Stop recovery and customer placement

The execution ledger records cancellation before contacting the provider.
A delayed creation reply can attach the original handle to a cancelled job.
A scheduled sweep will keep requesting shutdown while that resource is live.
A terminal result still requires provider confirmation. A stop never releases
a budget hold by itself.

The Studio MCP tool `list_compute_targets` reports `customer_preflight` for
each connected managed target. Resolve each blocker before uploading reviewed
records. A free run slot and a positive balance only allow the operator to
request a quote. Confirm the exact dataset, scope, amount, request allowance
and deployment policy at submission. The private three-provider qualification
gateway remains restricted to approved synthetic jobs. Its outage study
cannot enable customer data or authorize a new rental.

### Dedicated inference pools

Build a separate pool for each authenticated workspace, project, budget and
checkpoint digest. The operator must independently verify each dedicated GPU
and bind its provider, exact resource ID, evidence digest and expiry to that
scope. Use the same scope for the request ledger. A caller cannot supply
grants or measurements. The transport must verify the peer and correlate
the response with the request before constructing a DedicatedReply.
An echoed model field is insufficient. The release callback receives the
original grant even after expiry.

For an idempotent read with more than one eligible dedicated GPU, the dispatcher
allows a backup to take over after a share of the remaining time. It allows
at least twice the policy p95 before handoff and skips early handoff if two
such attempts cannot fit. A handoff never shortens the transport timeout.
Only the backup can answer. The first connection stays fenced until its reply
drains and matches the allocation and request. A hard timeout or identity error
quarantines the transport. An explicit attempt cap and grant expiry still apply.
Each provider gets at most one attempt. The transport must honor its timeout.
This path only uses existing grants and cannot rent a GPU or move a checkpoint.

A newer operator calibration for that allocation changes the next admission
order by measured cost per correct answer. Failed quality, safety or p95
checks withdraw the replica. Recovery requires separate admission.
Public drills explicitly select synthetic mode and cannot use dedicated rows.
This library provides admission checks. It does not attest provider isolation
or enable new customer routes.

### On-demand GPU ownership

One fleet uses one regional ownership table. Deploy [gpu-owners.yml](../gpu-owners.yml)
once in the control-plane account in us-east-1. Do not create one table per customer,
enable TTL, or use a replica for admission. Keep the table and its rental history across
rollouts. Only trusted controllers should have GetItem, PutItem and UpdateItem for
the table and DeleteItem for keys beginning with `device#`. Workers receive no table
credentials. A deleted or restored table requires a complete inventory and controller
drain before admitting work.

1. Verify the provider rental and the full GPU independently. For each `Allocation`,
   set `capacity_type="on_demand"`, use a canonical provider resource ID that is never
   reused and set `device_sha256` to the same fleet-wide digest for that physical GPU.
   Never derive it from the customer, model name, rental ID or a per-test salt. If a
   provider cannot verify full-device identity and isolation, keep it synthetic-only.
2. Pass `registry=ownership.Registry.production(control_plane_account)` when constructing
   a dedicated pool. Claim all rentals and devices in one transaction before dispatch.
   An unavailable registry or a competing owner blocks admission. Repricing and normal
   requests leave ownership unchanged. The public test gateway cannot create grants.
3. Use `Leases` for concurrent pools. For a serial pool call
   `pool.release_provider(provider, stop_and_verify)`. The callback receives the original
   grant. Return true only after verifying termination of that exact rental. A timeout,
   an expired grant or an accepted stop leaves the device claimed. Retry cleanup.
4. On controller loss, fence the old controller, check the provider directly and
   confirm shutdown. Reconcile the exact original grant and claim token against the
   rental record before calling `registry.finish(grant, token)`. Never delete a row by
   device ID alone. A released rental cannot be readmitted.

### Verify two synthetic workloads

Run [the probe](../../qualification/gpu_isolation.py) in separate one-GPU jobs with
isolated local storage. Use the same fresh group and distinct nonces from
`secrets.token_hex(16)`. Set provider time and spend limits first. Use SageMaker
network isolation, Modal network blocking, or a network namespace for the unprivileged
Shadeform probe. Keep upload credentials in the controller. Collect the two reports in
nonce order and call `verify_pair(group, nonces, reports)`. Verify shutdown separately.

The probe repeatedly checks its own initialized buffer and file, clears its allocation
and compares group-scoped device fingerprints. Overlap uses worker clocks. The result
does not establish physical tenancy, provider memory sanitization, or a complete
egress policy. No synthetic report authorizes a customer allocation.

### Plan without purchasing

Use `routing.reservation_plan` offline for one compatible GPU slot in one region.
Provide on-demand USD per hour, observed billable hours, term hours, upfront USD and
recurring committed USD per hour. A break-even fraction over one means this quote
cannot beat on-demand even at full utilization. Do not pool unrelated tenants'
hours or count a single short probe as recurring demand. Commitments never enter
automatic placement. Older reviewed on-demand studies may omit the capacity field.

### Capacity failover for synthetic batches

A release operator can set `capacity_failover: true` on a batch ticket. The
client still previews and submits a single quote. The preview lists one eligible
worker per provider in benchmark order. Each worker must run the same image
digest. The full set of holds must fit the workspace budget. The approval
expires at the ticket deadline and each attempt shares the original job
deadline. No client parameter can add a provider or switch this on.

A preflight failure before submission skips the worker. A capacity refusal
during SageMaker creation or a verified failure while still pending can move
the job to the next approved provider. A lost acknowledgment, ambiguous
termination, prior allocation, cancellation or evaluation failure cannot.
The routed LoRA recipe uses its separate checkpoint and release checks.
Review the ordered attempts and reconcile every hold against provider evidence.
A Shadeform rental status alone does not verify model output. This route accepts
only the reviewed synthetic image and never receives Studio customer records.

After a successful switch, the original hold stays in place until an operator
verifies the entire chain. For offline reconciliation add `attempt_evidence` to
the adjustment, one entry per attempt in order. Each entry needs the matching
`provider`, a distinct `evidence_sha256` for the reviewed record, and integer
`metered_cents`. Verify zero charges for each confirmed non-allocation and the
actual charge on the final provider. If any skipped attempt incurred charges
or its cost is uncertain, retain the hold for manual review. The status page,
scheduler and provider probes cannot post these adjustments.

Use **View GPU failover** in Cloud jobs or call `preview_job` with workload
`qwen3-4b-lora-routed-v1` to see the benchmark order and remaining options
if any provider declines immediately or after two minutes. This forecast uses
the automatic routing deadline and the same launch-window checks as dispatch.
An expired approval cannot produce a quote or start a worker. The forecast
does not check current capacity, change the ledger or send any model traffic.
