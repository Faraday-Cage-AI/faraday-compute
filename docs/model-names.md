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

`GET /v1/models` includes available names whose current target is allowed for that
application. A listing is advisory: authorization, budgets and target eligibility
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
- Paused targets, unavailable credentials and exhausted or paused budgets block
  switching to a target. Dispatch rechecks the applicable controls. No provider
  availability or model quality is inferred from configuration alone.
- Each target retains its supported protocol. Naming a non-streaming managed
  worker does not add streaming or native tools. There is no automatic fallback.
- No URL, credential, AWS role, VPC route or compute resource is created by these
  APIs. External provider model-version labels still do not pin remote weights.

This is an inference routing control. Production GPU training, worker lifetime,
machine network access and measured cost/latency still require their own
qualification with approved data, destinations and spend limits.
