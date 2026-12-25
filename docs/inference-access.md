# Give a teammate or service access to a model

For a private order endpoint, see [Activate a qualified checkpoint](private-order-activation.md).
That flow uses an application key scoped to one workspace and a separate company
sign-in on the public gateway.

## Teammates

In a workspace with company sign-in, open **Inference → Manage → Application
access → Add teammate**. Choose the person's exact Cloudflare Access email,
models, allowance and expiry. Review the destination and recording policy,
then select **Grant chat access**. Share the usual Studio URL. This action
sends no email and creates no bearer token. The person must already pass the
edge access policy. Keep them off the operator list.

Members open a separate chat page. Each submission sends one message. The
page displays the amount reserved per request and the remaining personal
allowance. Clearing the page leaves server receipts and any approved recording
intact. A member can check only their own receipts. Revoking the grant blocks
new admissions. A replacement starts with a separate history and allowance.

Operators can also submit the application policy below with an extra
`member_email` field to `POST /v1/inference/credentials/members`. The grant is
bound to tenant, team, audience, Studio origin and email. Only one unexpired,
unrevoked grant per identity is allowed. The browser includes the grant ID
from `GET /v1/inference/credentials/self` as `X-Faraday-Member` when submitting.
This guards against a change of account between opening and sending. The ID
alone confers no access. Models, request limits, shared budget reservations and
rate limits are checked again at admission.

Use a distinct deployment, data directory, Access application and scoped AWS
resources for each customer. Member grants share a single company's workspace.

## Backend applications

Per Datta, Compute build chat, 9 December 2026: make inference and cross-system
setup easy while keeping cost and data governance central.

Open **Inference → Applications → Connect an application**. Give each backend
service its own credential. Select one to eight registered models in the same
project, set a USD allowance and expiry, and record the data/spending approval.
Advanced limits cover total requests, requests per minute, concurrent requests,
input characters and output tokens.

**Review access** shows the model destinations and revisions, data-permission
references, recording fields/retention and shared-budget reservations. Only
**Create credential** issues access. Neither action sends a model request.
Model and budget digests are pinned; a changed configuration is rejected. An
endpoint with recording in another project cannot be granted to the application.

Save the one-time secret as `FARADAY_INFERENCE_TOKEN` in the service's secret
manager. The server stores its hash, not the secret. Studio keeps the secret only
in the temporary password field and clears it when the dialog closes. A copied
secret remains on your clipboard. If the issue response is lost, inspect the
application list and revoke that grant before issuing a replacement; retrying
the same creation ID does not reveal or create another secret.

## Check, call, inspect

Run the copied **access check** from the application's host and network. It reads
the approved model/recording contract, expiry and application allowance; it makes
no model request or reservation. A receipt is a snapshot, not a guarantee that
the provider or future requests will be available.

Save the generated `request.json`, replace the example text with approved input,
then use the copied request command with a fresh UUID in `Idempotency-Key`.
If `max_tokens` is omitted, the server uses the smaller application/model ceiling.
Explicit larger values are rejected. Tools remain the existing bounded native
interface; the API never executes application tools. Text requests can opt into
[streaming](inference.md#stream-a-text-reply); streamed tools are rejected before dispatch.

After an interrupted response, use **Check its outcome** with the original UUID.
Repeated IDs cannot dispatch another call or recover a lost answer; they return
409. A new ID can incur another charge. A pending or unknown result needs operator
review. Application credentials cannot release holds, acknowledge unknown
requests, change budgets or start comparisons/training.

The setup commands disable retries and implicit proxies, preserve TLS checking
and do not follow redirects. Provider credentials stay on the operator host.
Application credentials must not be placed in frontend code. Browser sign-in
does not authenticate a service. For an already approved Cloudflare machine
route, enable **Company access headers** and supply both named service secrets;
the example refuses those headers for a non-HTTPS origin. No network route,
Cloudflare grant, IAM permission or provider account is created by this workflow.
See [network access](application-access.md#network-access-is-separate).

## Permissions and accounting

Inference credentials use the `fci_` prefix. Existing `fct_` trace credentials
retain their capture-only permissions and cannot call models. Inference access
does not grant new trace submission, inbox/data reads, workspace administration,
deployment, model registration, credential issuance or budget management.
An endpoint's already approved recording policy still applies to its inference
calls; granting application access does not enable or change capture.

| Route available to an inference application | Result |
| --- | --- |
| `GET /v1/models` | Only that application's approved aliases, without operator configuration |
| `GET /v1/inference/credentials/self` | Its contract, expiry, limits and allowance; no other applications or global-budget usage |
| `POST /v1/chat/completions` | Only approved models, under both application and existing endpoint/budget limits |
| `GET /v1/inference/requests/{id}` | Only its own minimal request metadata; another application's or operator's request returns 404 |

Admission rechecks scope, integrity, expiry and revocation in the same database
write transaction as the shared-budget hold, request ID and application usage.
Concurrent requests cannot independently spend the same allowance. Total-request
and rate limits advance only for admitted requests; rejected attempts create no
request record or hold. The request journal retains the credential ID for operator
review, without storing the prompt or response by default.

An application's USD allowance counts its unreconciled holds plus recorded
charges. Failed and unknown requests keep their holds. Token estimates do not
release money; estimates above a hold can increase it and pause the shared
budget. Operator charge reconciliation is reflected in both the application and
shared budget. Limits enforce local admission, not a provider billing cap or a
verified invoice. Provider charges, idle compute and other operating costs can
differ from the declared reserve. A completed request is not proof of task quality.

## Share a running model

Give each backend a separate credential with its own limits. All credentials
for a model share its request count and budget. An allowance caps one
application's consumption. It does not guarantee dedicated capacity. Keep
the combined allowances inside the shared budget if every app needs its full
allowance. Give users of separate companies their own workspaces. Studio
sign-in grants operator access within that workspace.

For non-streaming requests, Studio and its Python and curl examples send
`X-Faraday-Queue-Seconds: 15`. Existing clients can send this header with
an integer from 0 to 15. Omit it or use 0 for immediate admission. Allow
the extra wait in your client timeout. Streaming requests require 0 or no header.

If a model or shared budget has no free concurrency slot, a caller can wait
in memory on the operator. Up to 32 requests can wait per process, including
up to two per credential or operator identity. Waiting creates no hold, starts
no compute and does not extend the serving lease. Admission checks the original
model revision, credential, remaining requests, budget and lease before
dispatch. Changing an alias while a client waits invalidates that request.

A full queue or elapsed wait returns HTTP 429 with
`X-Faraday-Request-Accepted: false`. An operator restart can return 503 with
the same header. Application-specific rate and concurrency limits, depleted
budgets and paused endpoints still reject requests directly. The server
never repeats a provider call. If a connection breaks, check the original
request ID before sending anything again.

### Queue a workspace batch

Workspace operators may send `X-Faraday-Queue-Seconds` from 1 to 15 on
`POST /v1/inference/batches`. Omit it or set 0 for immediate admission. This
requires the updated operator. Application credentials still use the chat API.

A waiting batch stays together, occupies that operator identity’s full waiting
allowance and counts each of its 2–32 rows toward the 32-request process limit.
Only temporary endpoint or budget concurrency conflicts can wait. The operator
rolls back all item reservations before waiting and checks the original IDs,
lease, expiry, limits and budget again before admitting the batch. The wait
limit applies to admission. Generation takes additional time. A worker error
or uncertain response ends the attempt. Check each item’s receipt before
resubmitting.

## Replace or revoke

Open the application to inspect usage and access history. Create and test a
replacement, switch the service, then revoke the old credential. Revocation is
serialized with admission: requests admitted before it may finish and retain
their charges; new admissions stop. Expiry behaves similarly. Credentials last
1–720 hours and allow at most 10,000 admitted requests. Up to 500 grants are retained
per installation; history and accounting are not purged automatically.

Operators manage grants through `GET/POST /v1/inference/credentials`,
`GET /v1/inference/credentials/{id}` and
`POST /v1/inference/credentials/{id}/revoke`. Corrupt grants fail closed and remain
revocable. Restoring an older database can restore older grants or usage: reconcile
revocations, expiry and accounting before accepting traffic after a restore.
This is a service credential boundary inside one installation, not human reviewer
roles, a multi-tenant SaaS boundary, or a qualified customer-network deployment.
