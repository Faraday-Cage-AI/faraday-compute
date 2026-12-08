# Inference on AWS

Per Datta, product chat, 7 December 2026: start with AWS and defer broader cloud setup.
Studio's **Inference → Add endpoint** starts with Amazon Bedrock. Choose a private AWS endpoint
when your own model is already reachable. An existing endpoint does not require a new GPU cluster.
The backend retains the existing provider contracts for compatibility and evaluation baselines.

## First request

1. In Studio, choose Amazon Bedrock, enter the approved region, exact model ID, revision and
   data-permission reference. Keep the initial allowance small. Setup makes no model requests.
2. Review and download `endpoint.json`. On the operator host, using Studio's `FARADAY_DATA_DIR`
   and `FARADAY_TENANT`, run `uv run faraday inference register endpoint.json`.
3. Supply `AWS_BEARER_TOKEN_BEDROCK` through the server's secret environment and restart Studio.
   Refresh Inference, select the endpoint and send a prompt. Keys never go into the browser.

For a file-first workflow, copy [the Bedrock example](../examples/inference-bedrock.json) and review
its region, model, revision and data permission. The example model is taken from AWS documentation;
account access, regional availability and model behavior still need verification. No key or model
request is required to register a configuration or preview a prompt.

```bash
uv run faraday inference register endpoint.json
uv run faraday inference list
uv run faraday inference ask bedrock-trial --input-file prompt.txt --dry-run
# Sending may incur AWS charges. Review the destination and allowance first.
uv run faraday inference ask bedrock-trial --input-file prompt.txt
uv run faraday inference requests
```

The current adapter uses Bedrock's `bedrock-runtime` Chat Completions route and API-key authentication.
It does not use SigV4, Converse, model discovery or automatic cross-region fallback. AWS does not
provide `GET /models` on this runtime route; Faraday's `/v1/models` lists locally registered names.
[AWS Chat Completions reference](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-chat-completions.html).

## Application API

The authenticated, non-streaming text subset accepts `model`, `messages`, optional `max_tokens`
and `stream: false`. Roles are system, user and assistant; put system instructions first and end
with a user message. Up to 20 messages and the endpoint's character limit are allowed. Unknown fields,
tools, images and streaming are rejected before dispatch. Model output is plain text in Studio.

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H "Authorization: Bearer $FARADAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 123e4567-e89b-42d3-a456-426614174000" \
  --data '{"model":"bedrock-trial","messages":[{"role":"user","content":"Hello"}]}'
```

Use a fresh UUID for each intended call. Reusing an ID returns 409 without another dispatch. It does
not replay a response, because responses are not stored. Omit the header to let Faraday generate an ID.
The response includes standard text choices and usage plus `faraday` request metadata. A complete usage
record is required to show tokens or a token-cost estimate; missing usage is `null`, never zero.
Read a record with `GET /v1/inference/requests/REQUEST_ID`; `/v1/inference/requests` returns the latest 50.
`GET /v1/inference/endpoints` returns up to 200 configurations and their current allowances.

## Limits, cost and recovery

The operator registers an immutable destination, credential-variable name, data-policy reference and
limits. API clients cannot alter them. Disable or enable the existing record with
`faraday inference disable NAME` / `enable NAME`. Disabling stops new reservations; existing calls may
finish. A new configuration needs a new name and a fresh explicit operator registration.

Every dispatch reserves an ID durably in SQLite before the HTTP request. All attempts, including
failed and unknown outcomes, consume the lifetime allowance. The concurrency limit applies across
processes sharing that store. There are no automatic retries. Redirects and environment proxies are
disabled. Use HTTPS for remote endpoints. HTTP remains available for a loopback endpoint or an
explicitly secured private transport. The request body is capped at 2 MiB and responses are bounded.
The socket timeout is not a guaranteed end-to-end deadline; the UI can time out while a request runs.

If a process stops mid-request, its reservation remains pending and blocks the corresponding slot.
Check the runner has stopped and inspect the provider before acknowledging it:

```bash
uv run faraday inference acknowledge-unknown REQUEST_ID --runner-stopped
```

This marks the result unknown and releases a local concurrency slot. It does not refund the request,
cancel provider work, retrieve a lost answer or settle billing. Inspect unknown outcomes before
manually sending another request. Completed or failed records cannot be acknowledged again.

Optional `pricing` contains `input_usd_per_million`, `output_usd_per_million`, `reviewed_on` and `source`.
All four are operator declarations. Token estimates exclude provider-specific discounts, caching,
minimum charges, GPU idle time, storage and networking. Limits are not a dollar budget or invoice
enforcement. IAM role authentication and AWS budget/usage reconciliation remain separate work.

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
policies. AWS VPC/EKS provisioning, IAM roles, private-network qualification, GPU sizing and billing
checks are not automated by this release. Registration never provisions infrastructure.

This is a single-installation trusted-operator API. Every route requires the instance bearer token;
it is not a multi-user service with scoped application credentials. Keep it on loopback or behind an
approved TLS/access boundary. Do not expose the token in frontend application code.
