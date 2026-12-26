# Stable model names

Give an application one name, such as `orders`, and change the approved endpoint
behind it when a new version is ready. Studio, CLI and the compatible chat API use
the same version history and request accounting.

In Studio, open **Inference → Manage → Model names → Create model name**. Choose an
already registered endpoint, add a reason, review its destination, data permission,
recording policy and budget, then apply the change. **Use model** opens inference
with that name selected. Creating a name never invokes a model or starts compute.

The **Models** tab lists registered endpoints and stable names, with search,
configured token rates, request holds and content-capture status. **Try model**
opens the playground; **Use API** opens the application-access and CLI examples.
Neither action calls the model. The **Send** button starts a request. Newly
selected catalog models default to non-streaming so managed workers also work;
enable streaming only when the selected endpoint supports it.

**Switch target** changes future requests. **History & rollback** restores an
earlier target as a new version. **Pause name** blocks new requests through that
name; other names and direct endpoint calls retain their existing controls.
Already admitted requests may finish. Switching or rolling back a paused name
leaves it paused until an explicit resume.

## From code

Use the stable name in the normal request body:

```json
{
  "model": "orders",
  "messages": [{"role": "user", "content": "Summarize this approved work order."}],
  "max_tokens": 128
}
```

Send it to `POST /v1/chat/completions` with the usual scoped application credential
and unique `Idempotency-Key`. Responses and stream chunks retain `model: orders`.
The request receipt also records the actual `endpoint` and `alias_revision` used.
Read the original receipt after a lost connection; do not automatically retry.

Applications still need an explicit grant for the underlying endpoint and its
budget digest. To switch without changing an application's credential, review and
grant both the old and new endpoints in advance. Promoting to an ungranted target
fails with 403 before that application makes a request or acquires a budget hold.
A model name never widens an application's permissions.

`GET /v1/models` lists an available name only when the application has grants
for every destination receiving application traffic. At 10% and 50% that means
both endpoints and their exact budgets. Shadow needs the baseline only. At 100%
only the candidate receives new requests. A listing is advisory: authorization, budgets and target eligibility
are checked again during admission. The listing includes up to 200 endpoints and
the first 200 model names; operators can page the model-name API or find an exact
name in Studio.

Clients that must pin the reviewed routing version can supply
`X-Faraday-Alias-Digest: <digest from the model-name record>`. A stale digest returns
409 before dispatch. Studio uses this header automatically. Without the header,
an application uses the current revision at admission, still within its existing
target grants. The operator-only model-name API supplies the digest; application
credentials cannot read or edit routing history.

## On the operator host

Use the same data directory and tenant as the running operator:

```sh
faraday inference alias create orders --endpoint orders-v1 --reason "Reviewed baseline"
faraday inference alias show orders
faraday inference ask orders --input-file prompt.txt --dry-run
```

Creation uses the current immutable endpoint and budget digests. It requires an
existing registered endpoint with available credentials and budget. A model name
cannot shadow an endpoint or point to another model name.

Read the current `digest`, review the new target, then change it explicitly:

```sh
faraday inference alias promote orders --endpoint orders-v2 \
  --expected-digest CURRENT_DIGEST --reason "Reviewed evaluation and release"
faraday inference alias events orders
```

To restore an earlier target, read the current digest again:

```sh
faraday inference alias rollback orders --to-revision 1 \
  --expected-digest CURRENT_DIGEST --reason "Restore the previous release"
faraday inference alias state orders --pause \
  --expected-digest CURRENT_DIGEST --reason "Investigate production results"
```

Use `--enable` in place of `--pause` to resume. These commands change routing state
without generating a completion. A stale digest fails instead of overwriting a
concurrent edit. If a save response is lost, inspect `show` and `events` before
trying another change.

## Operator API

All routes require the existing operator identity. Application inference and
trace credentials cannot administer names. Responses use `Cache-Control: no-store`.

| Route | Purpose |
| --- | --- |
| `GET /v1/inference/aliases?after=NAME` | Up to 200 names, record errors and `next_cursor` |
| `POST /v1/inference/aliases` | Create a unique name over a reviewed target |
| `GET /v1/inference/aliases/NAME` | Current revision, target and availability blocker |
| `GET /v1/inference/aliases/NAME/events?after=REVISION` | Up to 200 revisions and `next_cursor` |
| `POST /v1/inference/aliases/NAME/promote` | Switch to another registered endpoint |
| `POST /v1/inference/aliases/NAME/rollback` | Restore the target from `to_revision` |
| `POST /v1/inference/aliases/NAME/state` | Set `enabled` explicitly |
| `GET /v1/inference/endpoints/NAME` | Inspect an exact registered target |

Create accepts `name`, `endpoint`, `endpoint_digest`, `budget_digest` and `reason`.
Promotion uses the same target fields plus `expected_digest` of the current name.
Rollback and state changes also require `expected_digest` and `reason`. Get target
digests from the endpoint record. The OpenAPI schema describes the exact contracts.

## What stays enforced

- Routing revisions and their audit entries commit atomically. A change between
  lookup and reservation rejects that attempt; it does not dispatch to a surprise
  target. Already reserved requests retain their exact endpoint and revision.
- An alias stays within its original budget project. Endpoint budgets, application
  allowances, request limits, concurrency and recording policies still apply.
  Rollback never restores an old balance, clears a hold or refunds a request.
- A managed target must still pass the controller's source, profile and serving
  lease checks. Routing does not revive an expired worker or revoked training data.
- Creating, switching, restoring or resuming a name requires enough shared,
  workspace and project allowance for one request. Studio keeps the target
  visible when a monthly limit blocks it. **Pause name** remains available.
  Review **Budgets** if usage is unavailable or a monthly balance is too low.
  Paused endpoints, paused budgets and missing credentials also block changes.
  These checks reserve nothing. Dispatch rechecks the applicable controls.
  Configuration alone cannot establish provider availability or model quality.
- Each target retains its supported protocol. Naming a non-streaming managed
  worker does not add streaming or native tools. There is no automatic fallback.
- No URL, credential, AWS role, VPC route or compute resource is created by these
  APIs. External provider model-version labels still do not pin remote weights.

This is an inference routing control. Production GPU training, worker lifetime,
machine network access and measured cost/latency still require their own
qualification with approved data, destinations and spend limits.

## Release a managed model in stages

In the home workspace open **Inference → Manage → Model names**, open the
existing name and choose **Review candidates**. Keep both managed SageMaker
models running. Allow applications to use both endpoints before moving traffic.
A request that lands outside its application's grant fails. This feature never
expands access, starts a worker or extends its lease.

1. Select a candidate and set the minimum number of reviews, minimum fraction
   correct, maximum error rate and maximum dispatch p95 for each stage.
   Set **Max server p95 including queue time** if waiting for a slot also
   needs a limit. Give a reason, review the evidence and approve **Start shadow**.
2. Submit approved examples one at a time with an expected answer. Only the
   prompt goes to the candidate. Each check uses a normal request hold.
   Studio compares trimmed answers for exact equality. It never sends the
   candidate reply to the customer or runs tools. Ordinary traffic stays on
   the original model. There is no automatic copying of private prompts.
   If the reply drops, **Refresh release** looks up that request ID without
   sending another prompt. **View request & cost** opens the recorded hold
   and any charge details. Pending checks can still finish. An unconfirmed
   check could still incur a charge. **Prepare a separate check** clears
   the selection and opens an empty form without sending a request.
3. Refresh and review **10%**, **50%** and **100%** separately. Match each
   candidate request ID with its response in your application, then confirm
   the verdict. The earliest completed requests up to your minimum all need
   review. Additional verdicts also count. A confirmed verdict is final.
4. After the 100% stage passes, review and approve **Finish** to close the
   rollout. During any stage, **Review rollback** can restore the original
   endpoint, context limits, data policy and budget binding. A paused name
   stays paused. If the original model is no longer healthy, pause the name
   instead. Keep both leases and request allowances available through finish.

### Check existing applications

Before moving traffic, open **Manage release**. Studio checks unexpired,
unrevoked grants with requests left that have already used this model name
on either endpoint. Pending requests count. Direct endpoint calls and calls
through another name do not. A temporary spending hold can clear, so a grant
with a low balance stays in the check.

If Studio lists a caller, select **Review access**. For an application, create
a replacement with the reviewed endpoints and budgets, move the application
to it, verify the change, then revoke the old grant. For a teammate, review
their access with them before replacing it. Refresh the release. No step in
the release grants access or revokes a credential automatically.

The operator repeats this check before committing the route. A missing
grant for a destination in the proposed split blocks advancement. Resuming
a paused split also checks its destinations. Rollback remains available if
the original deployment and budget are ready, even when a caller only has
candidate access. Review the warning before restoring the original model.

A new integration without prior requests is outside the check. Verify its
access before sending traffic. An explicit call to a name missing from
discovery still checks the selected endpoint at admission and can return 403.

### Model and deployment checks

Both endpoints must be managed, text-only models in the same project with
matching approved customer data, policy, request limits and per-request holds.
They must have passing managed evaluation receipts on the same held-out split,
metric and case count. The candidate must meet the quality floor and equal or
beat the baseline. Synthetic evidence, shared checkpoints, tracing and tool
calling are excluded. Each approval checks the data files and verifies the
expected isolated deployment with SageMaker before committing a route. This
changes Faraday's routing for the name. Direct endpoint calls are unaffected.

The split is a percentage of request IDs. The same UUID stays in its lane
across queue retries within a stage. Small samples can differ from the target
percentage. Pending requests or missing timings block advancement. Errors and
p95 cover all admitted candidate requests in the current stage. Rollback
is an explicit operator action. It never cancels in-flight calls or refunds holds.

### Read the timing checks

Studio shows the baseline and the candidate separately. Only shadow checks
during shadow and candidate requests during canary stages count toward the
limits. Failed model calls count. Requests rejected before admission do not.

- **Dispatch p95** uses `elapsed_ms` from dispatch through reply or failure.
  The required limit is `policy.max_p95_ms`.
- **Server p50 and p95** use `service_ms` from entry to the inference queue
  through the same reply or failure. This includes routing, waiting for a
  slot, admission retries and dispatch. Shadow checks start at the operator's
  shadow handler. This excludes client transport and final receipt storage.
  Each percentile uses whole requests, so do not add separate percentiles.
- Set `policy.max_service_p95_ms` to an integer from 1 to 3,600,000 at
  shadow approval to enforce a second limit. Omitting it keeps the original
  dispatch check. Both checks run again before changing traffic. A failing
  limit leaves the current route in place and rollback available.

The API reports `p95_ms`, `service_p50_ms`, `service_p95_ms` and the count
`service_timed` in each lane of `health.metrics`. If any server timing is
missing, both server percentiles stay empty. This blocks advancement when
the server limit is set. Older receipts keep their original dispatch timing.

### Monitor a release through MCP

In Home, pass `{"name":"orders"}` to [`monitor_release`](workspace-mcp.md)
to see the observed stage (`no_rollout`, `shadow`, `canary` or `full`), whether
the name is enabled and the current revision. Include that revision as
`expected_revision` on later checks to detect changes such as a rollback.
For a staged release, compare `metrics` with `policy` and inspect `blockers`.
Monthly funding can change while the revision and evaluation scores stay the
same. **Refresh release** checks the balance again. Each request uses one lane,
so the monthly check requires one hold. It does not guarantee enough funds to
complete every review. Resuming a split checks both live targets. Rollback
checks the original target even if the candidate has stopped.
The optional `application_access` summary counts grants checked, grants blocking
the next stage (`blocked`), and grants at risk on rollback (`rollback_risk`).
Missing counts mean the operator did not report coverage. A new caller can
change these counts without changing the route revision. MCP omits caller
names and IDs. An empty server percentile means missing timing, never zero latency.
Monitoring is read-only. Use Studio or the API to review and apply changes.

### Release API

Use the operator API or a signed-in workspace admin or operator. Append the
following paths to `/v1/inference/aliases/NAME/rollout`.

| Method and suffix | Use |
| --- | --- |
| `GET` | Read the current digest, observed route, stage measurements, monthly funding and last ten attempts |
| `POST /preview` | Check the next request fits the current caps and obtain an approval digest |
| `POST /apply` | Submit that same body with the returned `approval_sha256` after review. Funding is rechecked before and after deployment verification |
| `POST /shadow` | Send one approved prompt with a fresh UUID `id`, `expected_digest`, `prompt`, `expected` and `max_tokens` |
| `POST /reviews` | Grade a completed candidate request with `request_id`, `expected_digest` and boolean `passed` |

For an active stage, `GET` includes `application_access.checked` and
`application_access.issues`. Each issue identifies the grant and the missing
permission (`baseline`, `candidate`, `both`, or `unverified`). This operator-only
information also appears in shadow and advance previews. Rollback does not
depend on the caller list.

For an active stage, `GET` reports `monthly_blocker` as `workspace`, `project`,
`unavailable` or `null`. This is separate from `health.blockers`, which tracks
measured results. A limit reached during verification leaves the previous route
in place. The failed approval keeps its original result on retry. After recovery,
create a new preview with a fresh ID.

Example preview body with placeholders for the current digest and candidate
endpoint. Scores and error rates are fractions in the API.

```json
{
  "id": "812fbce9-7cb7-44ce-b5bc-85c204f782c7",
  "action": "shadow",
  "expected_digest": "<current digest>",
  "reason": "Verify reviewed order handling",
  "endpoint": "<managed endpoint name>",
  "policy": {
    "min_samples": 10, "min_score": 0.95, "max_error_rate": 0.01,
    "max_p95_ms": 3000, "max_service_p95_ms": 4500
  }
}
```

For each subsequent preview submit a new UUID, current digest, reason and
`action` of `advance` or `rollback`. Omit endpoint and policy. Advancing at 100%
finishes the rollout. After a lost reply, read the observed route and attempts
before acting. Only `applied` confirms a committed version. An identical apply
retry returns the stored result or resumes interrupted verification. Changing
the approval requires a new review. A shadow check is a paid inference request.
Check its ID before submitting another one.

For a lost shadow reply, use `GET /v1/inference/aliases/NAME/rollout?shadow_request_id=UUID`.
`shadow_check` identifies the request, original stage, start time, status and exact-match
verdict even after rollback. A missing receipt returns null, which cannot establish
that the request was free. Only a completed check with a boolean `passed` has a
verdict. The ordinary status read also lists the five newest admitted checks
for the active shadow stage in `recent_shadow_checks`. Neither field contains
prompts or answers. The MCP release monitor continues to return aggregate metrics.
