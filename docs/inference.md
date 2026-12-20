# Inference on AWS

[Compare inference speed, cost and accuracy in Studio](inference-study.md)

[Use a personal OpenAI or Anthropic key for one reply](frontier-task-benchmarks.md#use-your-own-key)
in the playground or through the API. The selected provider bills the supplied key.


Per Datta, product chat, 7 December 2026: start with AWS and defer broader cloud setup.
Studio's **Inference → Add endpoint** starts with Amazon Bedrock. Choose a private AWS endpoint
when your own model is already reachable. An existing endpoint does not require a new GPU cluster.
The backend retains the existing provider contracts for compatibility and evaluation baselines.

## How many requests will fit?

Studio uses the same count as the operator endpoint list and detail, alias targets and
MCP `list_endpoints`. For an endpoint with a budget, `funded_requests` is the smaller of
its remaining request slots and the number of whole holds the shared allowance,
workspace and project can all cover. `funding_limit` identifies the tightest limit
(`endpoint`, `shared`, `workspace` or `project`). When monthly usage cannot be verified,
the count is zero and the limit reads `unavailable`. `requests_remaining` still counts
endpoint slots. `monthly_available_usd` appears when a monthly limit is configured and readable.

For example, a $0.10 hold and $0.19 left on a project allow one more request, even
if the model has 100 slots left. Endpoints may share the same money. Don't add these
counts together. A preview reserves nothing. Dispatch checks funding again along with
access, credentials, concurrency and any application limits. The playground rechecks
on return to the tab. **Refresh usage** also rechecks a blocked balance without clearing a draft.

## First request

1. In Studio, choose Amazon Bedrock and IAM, enter the AWS account ID, approved region, model ID, revision and
   data-permission reference. Keep the initial allowance small. Setup makes no model requests.
2. Choose **Review endpoint → Save setup**. Return later through **Saved setups**. On the
   operator host, using Studio's installation, `FARADAY_DATA_DIR` and `FARADAY_TENANT`, run
   the copied preview command, review its configuration and current budget, then run the
   exact-digest command with `--approve`. Choose **Check status → Use this endpoint** in Studio.
3. Choose **Budgets → Create budget**. Review the total USD allowance and a conservative per-request
   hold against the endpoint's limits and provider charges. Attach it to the registered endpoint once.
   You can share this budget across endpoints. Existing endpoints also need a budget before sending.
4. Review the downloadable AWS access plan under **Configuration and manual setup**. Use an existing local AWS profile (optional in Advanced
   settings) or the host's workload role. Refresh Inference and choose **Check AWS connection**.
   The check sends no prompt. Studio enables Send after the checks pass; review the results before
   sending an approved test request. Reloading or disconnecting clears the tab's check result.

## Save now, approve on the host

Per Datta, Compute build chat, 9 December 2026: make setup easy while keeping cost and data governance central.
Saving a setup creates no endpoint, cloud resource, credential or model request. Studio shows
the destination, model revision, data permission, recording policy, request limits and budget.
The signed-in operator can edit or withdraw an unregistered setup. Each save has a version and
SHA-256 digest; editing invalidates older approval commands. Imported content-capture policies
and provider-specific values use the complete JSON editor to preserve their fields.

```bash
faraday inference setup list
faraday inference setup show SETUP_UUID
faraday inference setup apply SETUP_UUID --expected-digest SAVED_SHA256
# After reviewing the exact saved version:
faraday inference setup apply SETUP_UUID --expected-digest SAVED_SHA256 --approve
faraday inference setup events SETUP_UUID
```

Use `uv run faraday` in a source checkout, or `faraday` in the installed host environment.
Approval is deliberately host-only: no browser API can register a destination. Registration,
budget binding and the approval receipt commit together. If the response is lost, repeat the
same command: it returns the original receipt and does not duplicate registration, reset usage
or re-enable a paused endpoint. Editing and approval serialize; a changed or withdrawn version
fails closed. Registered setups are immutable. Start a new setup with a new endpoint name to
change its destination or limits.

The CLI also supports `setup save endpoint.json --id UUID`, `setup edit UUID endpoint.json
--expected-digest SHA256`, and `setup withdraw UUID --expected-digest SHA256`. Studio's saved
setup list and event history each show the latest 200 records; older setups remain accessible
by ID. Digests detect store corruption, not a malicious host administrator. The data directory
remains one tenant's operator trust boundary. Budget balances are current snapshots and may
change after review. Actual credentials, AWS access, private connectivity, model availability
and paid inference still require their separate checks.

For a file-first workflow, copy [the IAM example](../examples/inference-bedrock-iam.json) and review
its region, model, revision and data permission. The example model is taken from AWS documentation;
account access, regional availability and model behavior still need verification. No key or model
request is required to register a configuration or preview a prompt.

```bash
uv run faraday inference register endpoint.json
uv run faraday inference budget create reviewed-budget.json
uv run faraday inference attach-budget bedrock-iam-trial pilot-inference
uv run faraday inference list
uv run faraday inference access-plan bedrock-iam-trial
uv run faraday inference check-aws bedrock-iam-trial
uv run faraday inference ask bedrock-iam-trial --input-file prompt.txt --dry-run
# Sending may incur AWS charges. Review the destination and allowance first.
uv run faraday inference ask bedrock-iam-trial --input-file prompt.txt
uv run faraday inference requests
```

The adapter uses Bedrock's `bedrock-runtime` Chat Completions route with SigV4 when `aws` is configured.
Existing API-key endpoints remain supported; use [the API-key example](../examples/inference-bedrock.json)
and supply `AWS_BEARER_TOKEN_BEDROCK` through the host's secret environment. Choose one authentication
method. There is no automatic region, model, authentication or provider fallback. Bedrock IAM accepts
regional foundation model IDs, not cross-region inference profiles, imported-model ARNs or Converse.
Faraday's `/v1/models` lists locally registered names; it does not discover Bedrock models.
[AWS Chat Completions reference](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html).

## Your trained model on SageMaker

An operator can connect an existing, network-isolated SageMaker endpoint to the same Faraday
`/v1/chat/completions` API, budget ledger and Studio playground. Customers use its Faraday model
name. They do not supply AWS credentials or choose a GPU for each request.

Copy [the SageMaker example](../examples/inference-sagemaker-iam.json). Set the approved account,
region, endpoint, endpoint configuration, model resource and artifact revision. The container must
accept a non-streaming OpenAI chat payload at `/invocations` and return standard choices and usage.
This is an operator connection to an existing deployment; it does not provision or stop hosting.

1. Register the configuration and run `faraday inference check-aws owned-model-review`.
   Without a deployment digest, the result reports `review_required` and makes no model request.
2. Review the exact AWS deployment. Register a new Faraday name with the observed
   `model_access.deployment_sha256`, then attach its approved budget. Configurations are immutable.
3. Check readiness again and make one bounded request. Studio disables streaming for this connection.
   Once qualified, a stable Faraday alias can point to it so application code keeps the same model name.

Before every request, Faraday checks the account, `InService` status, expected configuration/model,
one traffic variant, disabled data capture, container network isolation and reviewed configuration
digest. A changed or unreviewed destination blocks dispatch. The digest includes endpoint creation
time, detecting recreation under the same name, and hashes configuration without returning model
environment values. It is a point-in-time check, not an attestation of mutable S3 content. Pin image
digests and immutable model objects separately; restrict deployment updates to the operator role.

On a SageMaker workload using the standard SDK configuration, the gateway can reuse regional
TLS connections for the identity check and three read-only deployment checks for up to one
minute. It still obtains credentials, checks the account and signs each request separately.
The three deployment checks run concurrently after identity verification. The model request
uses a separate connection and waits for all checks to pass. Named profiles, custom certificate
bundles and custom SDK paths retain the default SDK transport.

`access-plan` grants invocation of only the named endpoint and describes only its named resources.
It grants no deployment permissions. Private routing uses the optional `sagemaker.runtime` interface
endpoint, with the same policy review, DNS and ENI checks as Bedrock. Network isolation of the model
container and a private client route are separate controls.

GPU instance time continues independently of requests and token estimates. Include provisioning,
idle time, storage and cleanup in the hosting budget, and establish an independent shutdown before
creating a pilot endpoint. Unknown request outcomes are never automatically retried.

The December 10 qualification sent one real request through the local Faraday ASGI API to a trained
Qwen3-0.6B model on an AWS A10G. It verified HTTP 200, the exported artifact, CUDA, account-bound
signing, API authentication, duplicate prevention and request limits. This does not establish a
deployed production upload-to-training-to-hosting journey or model quality.

[SageMaker invocation API](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_runtime_InvokeEndpoint.html)
and [container network isolation](https://docs.aws.amazon.com/sagemaker/latest/dg/mkt-algo-model-internet-free.html).

## AWS checks and adding a VPC later

IAM uses the standard AWS credential chain, including local profiles, SSO sessions, IRSA and EKS Pod
Identity. Omit `aws.profile` on a workload. Each inference attempt obtains fresh credentials and checks
the active account with regional STS before signing the model request with the same credential snapshot.
Each attempt also rechecks foundation-model availability. The selected model, region and destination
stay immutable. Keys and session tokens are never returned
to Studio or stored in endpoint files or request records. Host credential providers may perform their
normal token refresh/role-assumption calls. Protect AWS profiles and credential-process configuration.

`check-aws` and Studio's **Check AWS connection** make read-only calls to STS, Bedrock model availability
and, in private mode, EC2 endpoint/interface descriptions, followed by a TLS handshake. They do not invoke
a model, consume the Faraday inference allowance, provision infrastructure, grant permissions or accept
model agreements. Results are point-in-time observations from the server host, not from the browser:

| State | Evidence |
| --- | --- |
| Configured | Registered settings; no successful runtime TLS observation yet |
| Runtime reachable | TLS to the regional runtime succeeds; a private route is not established by this alone |
| Private route verified | Selected endpoint/account/VPC/service/state, private DNS to its ENIs, TLS, and the reviewed endpoint-policy digest match |

Identity, model availability and route checks have separate outcomes. A reachable runtime can still have
denied model access. Effective invoke permissions, model API compatibility, provider retention and real
cost require a separately approved smoke test. An endpoint-policy digest records operator review; it is
not an IAM policy evaluator. This check does not qualify an entire private deployment or control-plane route.

**VPC connection → Add later** permits the standard regional endpoint. To require PrivateLink, prepare
an existing `bedrock-runtime` interface endpoint with private DNS, then register a new endpoint name with:

```json
"aws": {
  "region": "us-east-1",
  "account_id": "123456789012",
  "private_route": {
    "vpc_id": "vpc-12345678",
    "endpoint_id": "vpce-12345678",
    "policy_sha256": "<SHA-256 of the reviewed canonical JSON endpoint policy>"
  }
}
```

The policy hash may be omitted for a readiness check, which reports the observed hash for review.
Private inference remains blocked until a new registration contains the matching reviewed hash. Hashes
are computed over `json.dumps(policy, sort_keys=True, separators=(",", ":"))` encoded as UTF-8. Review the
actual AWS policy before using its hash. A changed policy blocks future private calls until reviewed again.

Every private inference attempt rechecks the endpoint and DNS, then pins the TLS connection to one
verified ENI address while retaining the AWS hostname for certificate verification and signing. A failed
private connection, mixed public/private DNS, changed VPC or policy, or denied inspection stops the
attempt. No public retry occurs. Readiness does not send an HTTP inference probe. STS, Bedrock control
plane, EC2 and credential services need their own approved network access; checking a private runtime
does not prove those other routes are private. See [AWS access boundaries](aws-access.md) before grants.

The API offers `POST /v1/inference/endpoints/NAME/readiness` and
`GET /v1/inference/endpoints/NAME/access-plan` for registered destinations only. The offline
`POST /v1/inference/access-plan` accepts a validated proposed configuration and returns policies for
review; it cannot register a destination or contact AWS. CLI `check-aws` exits 1 if a prerequisite fails.

## Application API

Choose a model in **Inference → Models → Use API** for a copyable Python or cURL
example. The example retains the selected model name, including stable aliases.
The downloaded Python file checks access by default. Only `--send --prompt-file`
calls a model; set and retain a fresh `REQUEST_ID` UUID first. Use `--status` with
that same ID to check an interrupted attempt. The Python example caps output at
128 tokens or the lower endpoint/application limit. For cURL, set `max_tokens`
no higher than the limit returned by the access check.

Examples use the pinned [OpenAI Python SDK](https://github.com/openai/openai-python),
with retries, redirects and environment proxies disabled. They contain no secrets.
Company access headers are optional and require an existing approved machine route;
browser sign-in alone does not connect a backend.

Use **Inference → Manage → Applications** to issue a scoped credential for the backend service.
It can call only its approved models and read its own request metadata. It cannot
administer the workspace or read other applications' requests. Its request/rate,
concurrency, input/output and USD limits apply in addition to the endpoint and
shared-budget limits. [Setup, permissions and recovery](inference-access.md).

The authenticated API accepts `model`, `messages`, optional `max_tokens`
and `stream` (default `false`). Text roles are system, user and assistant; put system instructions first and end
with a user message. Up to 20 messages and the endpoint's character limit are allowed. Unknown fields,
images and streamed tool calls are rejected before dispatch. Model output is plain text in Studio's chat.

```bash
curl --noproxy '*' --retry 0 --max-time 130 http://127.0.0.1:8080/v1/chat/completions \
  -H "Authorization: Bearer $FARADAY_INFERENCE_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 123e4567-e89b-42d3-a456-426614174000" \
  --data '{"model":"bedrock-iam-trial","messages":[{"role":"user","content":"Hello"}]}'
```

Use a fresh UUID for each intended call. Reusing an ID returns 409 without another dispatch. It does
not replay a response, because responses are not stored. Omit the header to let Faraday generate an ID.
The response includes standard text choices and usage plus `faraday` request metadata. A complete usage
record is required to show tokens or a token-cost estimate; missing usage is `null`, never zero.

For an AWS runtime HTTP failure, look up the request ID before resubmitting.
The gateway returns 502 and records a `failure_code` on the receipt.
AWS 429 maps to `aws_throttled`, 408 or 504 to `aws_runtime_timeout` and
503 to `aws_runtime_busy`. Other 4xx and 5xx responses use `aws_runtime_rejected`
and `aws_runtime_error` respectively. An unexpected HTTP error uses
`aws_runtime_http`. Faraday discards the provider's error body and keeps the
original attempt against the allowance. A new call can incur another charge.

### Stream a text reply

Per Datta, Compute build chat, 7 December 2026 and Roma FC-30: make inference feel
fast and easy, preserve cost/data controls, and make interrupted outcomes clear.

Studio's **Stream reply** option shows text as it arrives. **Stop stream** closes
the browser connection. Partial text stays in the tab with a visible label and is
excluded from subsequent model conversation history. Inspect **Check request**
before allowing another attempt. A new request gets a new ID and can incur another
charge. The first-text latency and total response latency are recorded separately.
Reload, disconnect or company-session expiry clears the tab's conversation.

For the API, set `"stream": true` and optionally
`"stream_options": {"include_usage": true}`. The response is `text/event-stream`:
bounded `chat.completion.chunk` deltas, a finish chunk with `faraday` request
metadata, an optional usage chunk, and `[DONE]`. Applications receive only their
own minimal metadata. Missing final usage remains `null`. A finish reason of
`length` or `content_filter` is not proof of a complete, useful answer.

Streaming requires support from the selected model. The implementation uses
[Bedrock's documented Chat Completions streaming interface](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html)
with the same SigV4 identity/model checks and pinned private-route verification
as non-streaming calls. No automatic retry, protocol fallback, redirect, alternate
model or public-route fallback is attempted. Account/region/model/route support
still needs an approved live qualification. Turn off streaming before an explicit
new request if the selected endpoint only supports non-streaming.

Admission happens before response headers and uses one durable request ID,
application allowance and shared-budget reservation. After headers, provider or
protocol failures produce a sanitized SSE error, never a successful `[DONE]`.
Premature EOF, invalid events or missing finish markers leave the reply incomplete.
Use the original request ID to inspect metadata; a lost answer cannot be replayed.
The API does not stream native tool calls or execute model-supplied code.

Each process accepts at most eight simultaneous streams. A stream buffers at
most 32 text events of up to 4,096 characters each; provider framing is limited
to 8 MiB total, 256 KiB per event and 128,000 text characters. Slow readers apply
backpressure and cannot hold the runner indefinitely. A watchdog closes the
established socket at the endpoint deadline; AWS preflight checks have an
additional 65-second allowance. DNS, TLS and credential-provider setup may still
take time to unwind. The local runner lock and concurrency slot stay held until
the worker exits. Host shutdown requests cancellation and leaves unresolved
records for the existing recovery workflow if a process must terminate early.

Disconnects, Stop, timeouts and shutdown retain admitted request counts and money
holds. A stopped stream is recorded as `interrupted`; malformed/truncated provider
responses are `failed`. Neither establishes provider cancellation, final charges,
or a refund. Partial text is not persisted in request metadata or captured as a
completed output. Already approved input capture still applies. Validated model
completion can precede a downstream disconnect; inspect the journal rather than
assuming the UI received every byte. Streaming verification uses deterministic
local HTTP fixtures; it is not a live provider or throughput qualification.

### Native function calls

Register an endpoint with `tool_calling: native` and `chat_template_ref` to enable tools. Existing
endpoints default to text only. Registration is immutable; use a new name when changing capability,
template, revision or destination. Studio's **Add an inference endpoint** exposes these fields;
`examples/inference-native-tools.json` is the equivalent starting file. Attach a reviewed budget
before sending. Optional `chat_template_sha256` records an operator-verified deployed template hash;
Faraday does not inspect a provider's private template or pin a provider alias by recording a label.

The request can include up to 16 named `type: function` definitions with object `parameters` and
bounded descriptions. Tool schemas, arguments and result text count toward the input limit. The
supported choice is `auto`, with `parallel_tool_calls: false`; both are sent when tools are supplied.
One assistant function call is allowed per turn. Its `function.arguments` must be a JSON object
encoded as a string. Preserve its `id` in the next `role: tool` message's `tool_call_id`, then submit
the complete history and the same tool definitions. The API returns tool requests; it never executes
them. [Workflow comparisons](workflow-environments.md) execute only the recorded `act` environment.

Orphan results, missing/reused call IDs, undeclared functions, multiple calls, duplicate JSON argument
keys and invalid arguments are rejected. Provider failures are not retried; their budget holds remain
and usage can be unknown. Prompts, arguments, tool results and replies are absent from request logs.
The native path uses the same AWS SigV4 signing and private ENI routing checks as text requests.
It supports [Bedrock's Chat Completions tool interface](https://docs.aws.amazon.com/bedrock/latest/userguide/tool-use-client-side.html)
for a model that supports it; it does not switch APIs, models or routes on failure.
Read an application's own record with `GET /v1/inference/requests/REQUEST_ID`.
Operators can use `/v1/inference/requests` for the latest 50 across applications,
and `GET /v1/inference/endpoints` for up to 200 configurations and current allowances.

## Limits, cost and recovery

Applications can use a [stable model name](model-names.md) over an already
registered endpoint. Studio supports explicit target switches, version history,
rollback and pause. A switch keeps application grants and target budgets enforced;
each admitted request records its actual target. New destinations still require
the existing host registration or managed-model publication process.

The operator registers an immutable destination, AWS identity scope or credential-variable name, data-policy reference and
limits. API clients cannot alter them. Disable or enable the existing record with
`faraday inference disable NAME` / `enable NAME`. Disabling stops new reservations; existing calls may
finish. A new configuration needs a new name and a fresh explicit operator registration.

Every dispatch reserves an ID durably in SQLite before the HTTP request. All attempts, including
failed and unknown outcomes, consume the lifetime allowance. The concurrency limit applies across
processes sharing that store. IAM identity/routing failures also consume an attempt; run the read-only
check first. There are no automatic inference retries. Redirects and environment proxies are
disabled. Use HTTPS for remote endpoints. HTTP remains available for a loopback endpoint or an
explicitly secured private transport. The request body is capped at 2 MiB and responses are bounded.
The socket timeout is not a guaranteed end-to-end deadline; the UI can time out while a request runs.

If a process stops mid-request, its reservation remains pending and blocks the corresponding slot.
In Studio, open the request and choose **Review unresolved request**. An active local runner blocks
recovery. Otherwise check that the original process stopped, reference what you checked and explicitly
mark the outcome unknown. A request with missing or older tracking requires a manual process check;
a missing lock is not proof the request stopped. Inspect the provider separately. The CLI also supports:

```bash
uv run faraday inference acknowledge-unknown REQUEST_ID --runner-stopped \
  --evidence-ref "Incident 123: original runner exited"
```

This marks the result unknown and releases a local concurrency slot. It does not refund the request,
cancel provider work, retrieve a lost answer or settle billing. Inspect unknown outcomes before
manually sending another request. Completed or failed records cannot be acknowledged again.
The review records actor, time, evidence reference and the exact request digest. The request transition
and budget audit commit together, leaving holds, estimates, recorded charges and charge revisions
unchanged. A late response or a changed review returns 409. Repeating the exact API review after a lost
response returns the saved result without a second audit event. Studio offers **Check saved request**
when an update is unconfirmed instead of automatically submitting it again.

`GET /v1/inference/requests/{id}/recovery` returns the current metadata, runner check and
`expected_digest`. `POST /v1/inference/requests/{id}/acknowledge-unknown` requires that digest,
`runner_stopped: true` and an `evidence_ref` of 1–500 characters. Both routes require operator access;
company sessions retain same-origin write checks and application trace credentials cannot use them.
References reject common secret patterns; this is not a general data-loss prevention system.

New inference calls hold a private per-request advisory file lock from before reservation through
dispatch and settlement. Recovery takes the same lock, including across processes. Lock files live
alongside the operator database, contain no prompts or keys, and are retained with its backup inventory.
Use the existing single-host local block filesystem boundary. Do not remove or replace lock files while
a runner may still be active, and do not share a restored store with an older running process. Lock
availability never establishes a provider outcome or charge. Older untracked callers still require
the operator's independent process check.

Optional `pricing` contains `input_usd_per_million`, `output_usd_per_million`, `reviewed_on` and `source`.
All four are operator declarations. Token estimates exclude provider-specific discounts, caching,
minimum charges, GPU idle time, storage and networking. Token estimates are separate from the
budget ledger below. Automatic AWS usage/invoice reconciliation remains separate work.

## Shared inference budgets

For a monthly limit across inference, training, serving and evaluations,
open **Studio → Budgets**. See [monthly workspace budgets](workspace-budgets.md)
for project caps, resets and the API.

Per Datta, product chat, 7 December 2026: cost and data governance are paramount. FC-31 adds
local budget admission and manual charge reconciliation. It does **not** cap the AWS account bill.

Copy [the budget example](../examples/inference-budget.json), review each amount and replace the
approval reference. Example amounts are illustrative allowances, not model prices. Money accepts up
to six decimal places, is persisted as integer microdollars and is returned as decimal strings. A budget
is a named lifetime allowance within one installation, labeled with a project. It has no automatic
reset, top-up or billing period. Creating a new budget is a separate operator decision; project labels
are not organization-wide spending ceilings. Do not create a budget per endpoint if they must share a cap.

New endpoint files may include `"budget": "pilot-inference"` after that budget has been created.
Alternatively attach it after registration in Studio or with `attach-budget`. Attachment is one-time;
endpoint destinations remain host-registered and immutable. Previously dispatched requests are not
retroactively charged to the new budget. New endpoints used for a VPC migration can share the same budget.

Before every interactive inference attempt, one SQLite transaction checks the endpoint's request limits,
the budget's available funds and its shared concurrency limit, then writes the request and money hold.
Missing, paused or exhausted budgets block dispatch. Dry runs, registration and AWS readiness checks
do not reserve funds. Separate processes must share the same local data directory to share accounting;
independent installations and calls made outside these inference routes are not covered.

| Amount | Meaning |
| --- | --- |
| Available | Allowance minus all holds and operator-recorded charges, floored at zero |
| Held | Per-request reserve; retained even on failure, timeout, missing usage or interruption |
| Token estimate | Complete reported tokens multiplied by operator-declared rates; never releases a hold |
| Recorded charge | Amount explicitly reconciled by an operator against an evidence reference |
| Over allowance | Charges plus holds above the approved allowance; remains visible |

Choose the per-request hold conservatively for maximum input/output and all provider fees. There is
no provider-enforced maximum charge for a reserved call. A token estimate above the original hold
increases the hold and pauses the shared budget; a recorded charge above that reserve also pauses it.
Concurrent reserved calls may finish. Pausing never cancels provider work. Estimates round holds up
to the next microdollar, with the full estimate retained in request metadata.

In Studio, **Review budget → Requests with held funds** lists unreconciled requests oldest first,
with pagination, including those outside Recent requests. Open one and select **Reconcile charge**.
Use a billing line or internal review reference, not a token estimate. Zero requires evidence that no
charge occurred. Enter references only, not raw invoices, payment details, prompts or credentials.

```bash
uv run faraday inference budget show pilot-inference
uv run faraday inference budget holds pilot-inference
uv run faraday inference budget pause pilot-inference --reason "Review usage"
# Stop an interrupted runner and acknowledge unknown first; its money hold remains.
uv run faraday inference acknowledge-unknown REQUEST_ID --runner-stopped
uv run faraday inference reconcile-charge REQUEST_ID \
  --charge-usd 0.025 --evidence-ref "Internal billing review reference" --expected-revision 0
uv run faraday inference budget resume pilot-inference --reason "Billing reviewed"
uv run faraday inference budget events pilot-inference --after 0
```

Only finalized requests can be reconciled. A charge replaces the hold; corrections require the current
revision and a new evidence reference. Stale revisions return 409. Every create, attachment, reservation,
overrun, pause/resume and charge correction appends an audit event. Events retain prior amounts; the
ledger is not tamper-proof against a host administrator. Resume does not reset charges and is rejected
while estimate overruns need review or the budget remains over allowance. Recovery of a pending request
releases only its concurrency slot, never its money hold. No automatic retries are introduced.

The authenticated operator API exposes:

| Route | Action |
| --- | --- |
| `POST /v1/inference/budgets` | Create the immutable budget JSON contract |
| `GET /v1/inference/budgets` or `/v1/inference/budgets/NAME` | Read current accounting |
| `POST /v1/inference/endpoints/NAME/budget` | Attach once using `{"budget":"pilot-inference"}` |
| `POST /v1/inference/budgets/NAME/state` | Pause/resume with `enabled` and `reason` |
| `POST /v1/inference/requests/UUID/charge` | Record `charge_usd`, `evidence_ref`, `expected_revision` |
| `GET /v1/inference/budgets/NAME/holds?after=0` | 50 oldest unreconciled requests plus `next_cursor` |
| `GET /v1/inference/budgets/NAME/events?after=0` | Up to 200 events after a sequence number |

The instance token represents a trusted operator who can create allowances and reconcile charges;
this is not a delegated billing role or independent verification of invoices. Actual AWS charges,
GPU capacity/idle time, training, evaluation runs, storage, networking and usage outside these routes
need separate accounting and controls. Provider prices or charges may exceed a hold. Back up the local
ledger; deleting or restoring old state can lose accounting and allow previously used request IDs again.

## Data boundary and private deployment

Prompts and completions exist in request memory and the current browser tab, and are sent to the
registered destination. They are not written to the inference ledger. New chat, model switch,
disconnect and reload clear the tab conversation. Draft setup choices also clear on disconnect/reload.
Request metadata includes endpoint digest, timing, status, token usage and bounded provider identifiers.
Protect the SQLite directory and backups; no automatic metadata retention expiry is implemented yet.
The provider's own retention, logging and residency rules still apply. Data-policy references are
operator attestations, not machine-verified permission checks.

Bedrock PrivateLink can route requests from a VPC through an interface endpoint. With private DNS,
the normal regional hostname is retained. This changes the network route; it does not place the
managed model's weights inside your VPC. Verify DNS, endpoint policies and the runtime route before
claiming a private deployment. [AWS PrivateLink guide](https://docs.aws.amazon.com/bedrock/latest/userguide/vpc-interface-endpoints.html).

For customer-owned weights, the next deployment target is vLLM on EKS in the customer's AWS account.
Use the existing [cluster preparation](customer-cluster.md) for pinned images, storage and namespace
policies. AWS VPC/EKS provisioning, IAM grants, complete deployment qualification, GPU sizing and billing
checks are not automated by this release. Registration never provisions infrastructure.

This is a single-installation trusted-operator API. Every route requires the instance bearer token;
it is not a multi-user service with scoped application credentials. Keep it on loopback or behind an
approved TLS/access boundary. Do not expose the token in frontend application code.

## Optional trace capture

Endpoint configurations can include an explicit `trace` workload policy. It is off
by default; metadata capture can be selected in Studio setup. A reviewed field-level
consent is required for content. Capture uses a finite background queue independent
of inference dispatch and budget accounting. [Configuration, SDK and limits](trace-sdk.md).

## Monitor an endpoint

[Check answers and practice recurring mistakes](answer-checks.md) in Studio, through the API or over MCP. Try six synthetic replies before you connect a model.

Choose **Inference → Monitor** in Studio or call
`GET /v1/inference/endpoints/{name}/monitor?limit=100&target_ms=1000`
with workspace access. Choose the underlying endpoint when using an alias.
Application keys cannot read this report. Refresh takes another snapshot of
the most recent 1–256 admissions. The monitor makes no model calls, adds no
trace retention and leaves routing unchanged.

- Latency uses the nearest rank among completed requests with measured
  durations after admission. Waiting before admission adds client latency.
  Counts include failed, unknown and pending receipts. A batch can straddle
  the window boundary. Group sizes alone cannot establish cost savings.
- Token spend covers only priced responses. The price per 1,000 correct
  answers is available when the entire sample has prices and approved grades
  and at least one answer passed. GPU leases, idle time and training are
  separate. See [serving economics](serving-traffic.md).
- Quality compares explicitly captured outputs against approved answers with
  evaluation permission using the chosen exact or JSON grader. The primary
  metric describes this reviewed sample. A reported failure is a separate
  signal. Replaced outcomes no longer count. Later evidence invalidates an
  earlier grade for this report. Revocation and expiry remove links and grades
  on refresh. The newest 12 flagged receipts appear with slow-only cases last.
- Open a linked trace to check the evidence. Preview up to 100 approved examples per grading method
  with training and evaluation rights. Repeated inputs are left out of the
  selection. Review independent train, dev and test groups before creating
  any separate retained copy. The monitor never approves, trains or deploys.
- Use [adaptive batching](training-loop.md#reuse-a-warm-session-and-collect-corrections)
  for concurrent nonstreaming conversations on direct managed endpoints. Compare
  client latency, cost and reviewed quality at the same load. Use a fixed
  smaller window when a tighter latency budget matters more than grouping.

For a managed batch, Faraday checks the live worker and reads shared budget
and application usage once inside the same write transaction. Every item
still needs its own request ID, input validation, concurrency slot, request
allowance and spending hold. If one check fails the whole admission rolls
back before dispatch. A completed batch produces one receipt per request.

To measure the impact, compare identical requests on the same warm model,
at the same batch width and with similar receipt histories. Time the full
round trip as well as generation. A shorter admission step frees capacity.
Hourly spend falls only if that lets you release a worker sooner or serve
the traffic with fewer workers. Check cost per correct answer at the required
latency before changing the fleet.
