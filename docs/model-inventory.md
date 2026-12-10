# Saved models

Studio **Models** lists exported models, their measured evaluation results and
current inference eligibility. Search covers all saved exports by name, base
model or run ID; **Load more** reads older pages. **Model files** verifies the
export and offers merged weights, the LoRA adapter and their manifest. Large
files use a download command so the browser does not buffer them in memory.

Stopping compute, removing the active managed profile or restarting the API
does not remove an exported model. Its original artifact storage, source data
manifests, approved payloads and durable database must remain mounted and
readable. Saved compute configuration is checked against the original record;
it is never activated to read a model. Storage can continue to incur charges
after compute stops.

## API and operator CLI

Use operator access, not an application inference or trace-capture credential.
The same API authentication and company-access requirements as other operator
routes apply.

```sh
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models?limit=50&query=invoice"
curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" \
  "$FARADAY_URL/v1/trained-models/$RUN_ID"

# On the operator host, using FARADAY_DATA_DIR and FARADAY_TENANT:
faraday managed models --query invoice --limit 50
faraday managed model "$RUN_ID"
```

Pass the returned `next_cursor` as `before` to continue the same query. A page
can include `errors`; these records are not silently treated as missing, and
the cursor advances past them. `checked_at` is the status snapshot time.

The inventory checks recorded model identity and current source approval. It
does not rehash every weight file, run inference, or launch compute. Accordingly,
`files_verified_now` is false. Opening the existing
`/v1/managed-runs/{id}/artifact` or `/files/{path}` route verifies the original
source payload and model bytes. Source approval is checked again after hashing
and before each streamed file chunk. Withdrawn approval or expired source access
blocks remaining bytes; bytes already downloaded cannot be recalled.

The manifest covers weights for inference or starting another training run.
It does not contain resumable optimizer state.

## Inference is separate

An exported model may be stopped, below its quality threshold or a reward model.
Export ownership does not imply a running endpoint. Studio checks the run,
source access, serving lease, controller, endpoint configuration and budget
before offering **Try model**. Opening inference never sends a request.
Availability can change after any read; dispatch still rechecks its own gates.
No provider health request is sent by the inventory.

`/v1/models` retains its OpenAI-compatible inference contract. The owned-model
inventory lives at `/v1/trained-models`; configured external inference endpoints
are not presented as weights owned by the workspace. Advanced serving plans
remain available in the collapsed section below the model list.

Aliases, rollback and production AWS serving qualification remain separate work.
