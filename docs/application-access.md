# Application trace access

For model calls, use separate [inference application access](inference-access.md).
The credentials on this page submit telemetry and do not grant model access.

Create one **application credential** for each service in Studio's Trace inbox or
Developer tools. It can submit `POST /v1/traces` for its approved workload, plus
`POST /v1/trace-outcomes` when Later outcomes is explicitly permitted.
It cannot read the inbox, export data, approve answers, call models, train, deploy,
or issue other credentials. Operators retain their existing company sign-in or
host credential; application credentials do not replace operator authentication.
An application can also read its own bounded access receipt, without reading captured work.

## Connect a service

1. Select **Add application**. Choose the project, workflow, source, stable service
   reference and data origin. Metadata is the default. Set an expiry (1–720 hours),
   total capture allowance and per-minute limit.
2. Enable content only after reviewing its data permissions. Select requests,
   replies, recorded tool calls and/or later outcomes, the retention period, and the permission
   and redaction references. Training permission is separate from capture and
   still requires a human-reviewed example.
3. Store the one-time secret in the service's secret manager as
   `FARADAY_TRACE_TOKEN`. Copy the generated SDK code or download the capture
   policy. Neither contains the secret. Closing the secret dialog clears its
   field; the application does not save it in browser storage. A copied secret
   remains on your clipboard until you replace it.
4. Set `FARADAY_TRACE_ORIGIN` to the approved HTTPS operator origin. Use the SDK
   from the service, not frontend code. Create one client after each worker fork
   and close it at process shutdown. Check its counters and the inbox before
   relying on coverage.

```python
import json
import os
from faraday_compute.telemetry import TraceClient

with open("order-service-capture.json") as stream:
    policy = json.load(stream)

traces = TraceClient(os.environ["FARADAY_TRACE_ORIGIN"], token_env="FARADAY_TRACE_TOKEN")
work = traces.workload(**policy)


@work.observe()
def check_order():
    # Your application function. The decorator does not inspect its arguments,
    # return value or exception text.
    return {"ready_to_ship": False}


check_order()
traces.close()  # Do this at shutdown, not after each service request.
print(traces.stats())
```

## Check before capturing

Per Datta, Compute build chat, 9 December 2026: make application trace setup easy
and keep cost and data governance explicit. In an application's details, select
**Check connection**, download its policy and choose Python CLI or Node.js.
Run the copied check **from the service host**, with the same origin, network and
scoped credential the application will use. This is a separate diagnostic, not
an automatic startup check or a browser-cookie test.

```sh
faraday trace check-connection order-service-capture.json
# For an already approved Cloudflare service route, also pass:
# --access-client-id-env CF_ACCESS_CLIENT_ID
# --access-client-secret-env CF_ACCESS_CLIENT_SECRET
```

The CLI uses `FARADAY_TRACE_ORIGIN` and `FARADAY_TRACE_TOKEN` by default. It creates
no local operator store. Python code can call
`faraday_compute.trace_connection.check_trace_connection(origin, capture, ...)`;
the Node package exports `checkTraceConnection({baseUrl, capture, ...})`.
Both make one GET to `/v1/trace-credentials/self`, compare the downloaded policy's
canonical fingerprint, and return fixed, payload-free diagnostics. They never
follow redirects, use environment HTTP proxies, retry the check, or read upstream
error bodies. Successful receipts are bounded to 8 KiB and validated before use.
TLS verification remains enabled. Optional service headers require HTTPS and
both explicitly selected environment variables.

`ready: true` means the application was authenticated, its exact policy matched,
and capture allowance was available at the reported time. The receipt contains
only a credential ID, policy fingerprint, expiry, checked-at time and remaining
allowances. It contains no policy text, operator identities, secrets or trace
content. Missing/invalid credentials and expired/revoked credentials share the
same denial; inspect that credential in Studio to distinguish those cases.

| Result | Next step |
| --- | --- |
| `redirected` / `not_authorized` | Verify the scoped credential and approved machine access. Browser sign-in is separate. |
| `policy_mismatch` | Download the exact policy for this credential. The check does not broaden it. |
| `rate_limited` | Wait for `retry_after_seconds`, then check again. |
| `exhausted` | Ask the operator to review or replace the credential. |
| `not_supported` / `invalid_response` | Check the operator origin and upgrade to a release with this route. |
| `network_error` / `temporarily_unavailable` | Check the private route, DNS, TLS and operator health. |

The CLI and copied Node script exit 1 on an unsuccessful check. No trace is
submitted, capacity reserved, audit event added, or capture counter advanced.
Expiry/revocation and limits can change immediately afterward; a receipt is not
a delivery guarantee or a permission grant. Check exporter counters and the inbox
after enabling capture. Python uses a 2-second socket timeout by default (configurable
up to 10 seconds); DNS resolution is not a hard wall-clock deadline. Node enforces
a total request timeout with the same default and upper bound.

The decorator captures metadata only, even when the credential permits content.
Use explicit scopes and `input`, `output` and `tool` calls to select content.
See [the SDK reference](trace-sdk.md) for async and streaming code.

## Network access is separate

A Faraday credential grants application permission; it does not open a VPC route,
configure a tunnel, or grant Cloudflare Access permission. For a Cloudflare-protected
origin, an administrator must separately approve a **Service Auth** policy and
service token. Preserve the company sign-in policy and the existing private origin.
Do not bypass Access or expose the operator to solve an SDK connection failure.

Configure both edge credentials in the service's secret manager and pass their
environment variable names explicitly:

```python
traces = TraceClient(
    os.environ["FARADAY_TRACE_ORIGIN"],
    token_env="FARADAY_TRACE_TOKEN",
    access_client_id_env="FARADAY_ACCESS_CLIENT_ID",
    access_client_secret_env="FARADAY_ACCESS_CLIENT_SECRET",
)
```

The SDK sends the documented `CF-Access-Client-Id` and
`CF-Access-Client-Secret` headers only to the configured HTTPS origin. Redirects
and environment proxies remain disabled. Both credentials must be present;
HTTP loopback is allowed for local testing only when edge credentials are absent.
See [Cloudflare's service-token documentation](https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/).
The live Studio's browser sign-in alone does not prove a machine-access path.

## Limits, replacement and revocation

- Records without a content policy expire after seven days. When a content policy
  is supplied, its 1–30 day retention applies even to a metadata-only record.
  Issuing a key does not verify legal rights to the data.
- Project, workflow, evidence kind, source kind and service reference must match
  exactly. When the approved policy pins model, release or code revision, those
  must also match. Unpinned provenance remains a producer declaration.
- A producer may omit consent and content. If it includes consent, that policy
  must exactly match the issued grant, including allowed uses, fields and retention.
  It cannot grant itself broader training rights or different reviewers.
- A credential defaults to 24 hours, 1,000 new records and 60 new records per UTC
  minute, shared by traces and outcomes. The limits are enforced in the same database transaction as capture.
  Identical retries from the same credential count once. They receive only a
  receipt; they never reveal saved content or a later human review.
- Total capture exhaustion returns 409; minute limits return 429 with a 60-second
  retry hint. The default memory queue's short retry window may drop this trace.
  The optional [local outbox](trace-sdk.md#optional-recover-after-restart) can wait
  for the retry hint within its original age and attempt limits. It needs approved
  local storage. Neither mode retries model or tool operations.
- Use **Create replacement** to copy the exact policy into a new credential with
  a fresh capture allowance and expiry. Test the new secret, restart or reload the
  service workers so their clients pick up the new environment,
  then revoke the old one. Old and new credentials can overlap during this step.
  An outbox is pinned to its original credentials: drain it with those credentials
  or stop/discard it under its storage policy and use a fresh directory. Changing
  a credential cannot silently redirect queued content or extend capture rights.
- Revocation and expiry are checked again inside the capture transaction. A
  capture committed before revocation remains stored. Revocation stops later
  submissions and retries; it does not withdraw already-captured data.
- If an issuance response is lost, inspect the list and revoke that credential,
  then start a new request. Reusing its `request_id` returns a conflict instead of
  minting another secret. The secret cannot be recovered.

## Operator API

`POST /v1/trace-credentials` accepts `TraceCredentialSpec`: a caller-generated
UUID `request_id`, `name`, a `capture` policy and the three limits.
`GET /v1/trace-credentials` lists public metadata; `GET /v1/trace-credentials/{id}`
also includes issuance/revocation actors. `POST /v1/trace-credentials/{id}/revoke`
revokes idempotently. All management routes require operator authentication;
company-session writes retain the existing Origin and CSRF checks.
The separate `GET /v1/trace-credentials/self` route requires the calling application's
scoped bearer credential, rechecks its active policy and returns only its own receipt.
An operator token or human company session cannot stand in for that application.

The secret has 256 random bits and a recognizable `fct_` prefix. Only its SHA-256
hash is persisted, and the common-secret filter recognizes this format. Raw
credentials are never included in capture records, audits or list/get responses.
Policy hashes detect accidental corruption; they are not protection against an
attacker with write access to the database and application host.

## Current boundary

This is still one trusted-operator tenant. Human reviewer/admin roles and broader
project isolation remain separate work. Credentials add bounded, write-only
application identities; they are not a full identity platform or denial-of-service
defense. The host has a 10,000-trace limit and 500 credential records; expired or
revoked credentials remain for audit. Database maintenance is an operator task.
Production backup restore must reconcile credential revocations before accepting
traffic: an older database can restore an older active grant. Restoring a backup
does not establish up-to-date access or consent. No Cloudflare policies, service
tokens, routes, provider keys or customer access are created by this feature.

The running operator automatically clears expired inbox content; Studio shows
cleanup health and the latest completed check. That does not erase downloaded
copies, expire audit tombstones or reconcile old backups. See [retention behavior](trace-inbox.md#retention-and-withdrawal-boundaries).

[Later outcomes](trace-outcomes.md) describes correlation, matching replacement
credentials, review evidence and shared retention. Original captures without
outcome permission remain ineligible; this release does not expand old grants.
