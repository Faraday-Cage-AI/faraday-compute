# Save a learning draft before connecting compute

Per Datta, Compute build chat, 8 December 2026, and Roma FC-8: make custom-model
setup easy and let private compute be connected later. A **learning draft** saves
the learning decision. A **compute job plan** contains a concrete training
configuration, budget and cluster target. Saving either does not start training.

After creating a job plan, use **Stage inputs** to download its training partition and
commands for mounted private volumes. [Pin and stage model/data inputs](training-inputs.md)
before submitting the job.

In Studio, choose **New draft** in **Training → Drafts**, **Teach this workflow** in
an environment, or **Train with these examples** in a dataset. Name the draft and
choose SFT, workflow SFT, DPO, reward training, GRPO or workflow RL. Data and the
base-model choice can be left for later. Save, close the tab, and resume it from
Training. **Edit choices** saves a new revision. The draft lives on the operator's
persistent volume, shared by the UI, API and local CLI.

If a save reply is lost, Studio checks that exact draft and revision in your
workspace. If the connection is still down, keep the form open and choose
**Check saved draft** once you reconnect. This only reads the saved choices.
If you changed a field in the meantime, **Save learning draft** applies the new
edit to the confirmed revision. If the saved choices differ, copy your edits
before reopening the latest revision. Saving and checking a draft cost $0.

### Add examples to an existing draft

In **Training → Drafts**, resume a draft without data and choose **Add examples**.
Upload a file or paste rows. Check the excluded rows and the split. For DPO
or reward training, select both the approved and rejected answers. Approve
the upload, then choose **Review draft** to see the exact dataset, method and
model. Check **Maximum training steps** under advanced options.
**Save learning draft** records a new revision. Closing the review keeps the
saved dataset available in Data and leaves the draft unchanged.

If the data is already saved, open it in **Data → Datasets**. Under
**Use a saved draft**, choose a compatible draft without data and select
**Review draft**. If a teammate edited the draft, reopen it to review the new
choices. No compute starts or funds are reserved by these steps.

Selecting data records its immutable artifact ID, training-file hash, partition
counts, original data-use approvals and any trace-review provenance. The chosen
method must have a compatible training file. Workflow methods require a workflow
environment; preference methods require preferred/rejected pairs. Only the
training partition can be handed to a job. Development and test partitions remain
separate. Missing or corrupt data blocks compute setup; restore that exact version
or select another version in a new draft revision.

The model name/revision is a planning note, not a model download, license review,
verification of mounted weights or evidence of performance. Compare existing
models before deciding whether to train. You can stop after that comparison.

## Connect compute later

Choose **Connect compute** after selecting data and a model. If the operator has
no target cluster configured, Studio keeps the draft and points to Deployment.
Once the target context exists, reuse an existing compute setup or provide an
image pinned by digest, model/input/output volumes and the mounted model path.
The dataset path and hash come from the saved data version and cannot be replaced
in the setup request. Stage that exact training file on the input volume at
`/datasets/ARTIFACT_ID/TRAINING_FILE` before submitting the job. Saving a plan does
not upload data or create storage.

A compute budget, declared GPU hourly rate and price reference are required to
create a job plan from a learning draft. The job deadline at that rate must fit
the budget. This is a compute allowance, not a provider quote or a cap on storage,
idle infrastructure and other operating costs.

The resulting job plan remains **draft**. Review its model declaration, inputs,
storage, image, cost assumptions and cluster target. Confirm mounted model
identity and staged files. The existing exact-plan approval, cluster preflight,
write enablement and training-time data-hash checks still apply before execution.
Local validation cannot establish live GPU readiness or a successful training run.

Each learning revision can create one job plan. Retrying the same setup returns
that plan. A different setup or cluster context requires a new learning revision;
existing job plans and approvals never change when learning choices are edited.
Plan creation, the draft link and both audit entries commit in one database
transaction. If an operation cannot be confirmed, reopen the draft before retrying.

## CLI and API

```bash
faraday train draft examples/training-draft.yaml
faraday train list
faraday train show DRAFT_UUID
faraday train update DRAFT_UUID choices.yaml --expected-digest CURRENT_DRAFT_DIGEST
faraday train plan DRAFT_UUID compute.yaml --expected-digest CURRENT_DRAFT_DIGEST
faraday train events DRAFT_UUID
```

The CLI operates on `FARADAY_DATA_DIR`; it is not a remote Studio client. It does
not connect to a provider or cluster to save, edit or plan. Use
`examples/training-setup.yaml.template` only after filling real reviewed settings.
For retriable creation, supply a stable UUID with `--request-id`.

Operator-authenticated API routes:

| Method | Route | Body |
| --- | --- | --- |
| POST | `/v1/training-drafts` | `{ "id": "UUID", "spec": { "name": "order-review", "method": "sft_env" } }` |
| GET | `/v1/training-drafts` | Latest 200 draft summaries and integrity errors |
| GET | `/v1/training-drafts/{id}` | Current revision, provenance, missing choices and job link |
| PATCH | `/v1/training-drafts/{id}` | `{ "expected_digest": "...", "spec": { ... } }` |
| POST | `/v1/training-drafts/{id}/plan` | `{ "expected_digest": "...", "setup": { ... } }` |
| GET | `/v1/training-drafts/{id}/events` | Actor-attributed revision and handoff history |

Pass an explicit `id` on creation for retry safety. The UI generates one before
saving and reuses it after an interrupted response. Reusing it with different
choices is rejected. Edits require the last-read digest: an unrelated stale tab
cannot overwrite a newer revision. An exact retry of the last successful edit
returns that revision. Job-plan provenance is included in the approval digest.
No ingestion credential can use these routes. Company-session writes require the
existing same-origin protections. Requests are bounded to 64 KiB; the store is
limited to 1,000 drafts and 1,000 revisions per draft. Limits need explicit operator
maintenance; the product does not silently discard history.

These are operator-owned drafts within the current single-tenant installation.
Recorded data-use approvals are not per-person/project authorization. Existing
environment/dataset copies have separate retention. Source trace withdrawal or
expiry blocks new managed use of linked environments, including draft changes,
input packages, job approval and submission. Saved records remain readable;
already-authorized work and external copies require separate review.
[Source permission boundaries](source-permissions.md).
Backup/recovery must preserve draft, artifact, plan and audit state together.
