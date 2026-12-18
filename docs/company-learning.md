# Company-owned learning

This is a runnable first slice of the ownership idea: preserve reviewed expertise separately from
the model that executes a task. It implements capture, review, scoped retrieval, comparisons and
export. It does not invent lessons autonomously or demonstrate that a model has learned a skill.
The first implementation applies reviewed lessons through model context. Weight training remains
an optional, separate path using the existing TRL/PEFT runner.

## Run an isolated example

```bash
uv sync --locked --dev
uv run faraday learn demo .faraday/my-first-demo
```

The destination must not exist. The command creates its own `synthetic-demo` tenant and state
directory, so it does not alter the configured operator state. All requests, actors and source
references in the example are fictional.

The fixture is programmed to return the right answer when guidance is present. Its scores are
not an experiment on an LLM. In particular, changing request IDs in these toy cases does not
establish generalization. The example proves the data flow and scope checks only.

| Output | Purpose |
| --- | --- |
| `summary.json` | IDs, paths, state and explicit evidence label |
| `report.json` | Paired per-case outcomes, coverage, slices, errors and gates |
| `correction.yaml` | Example input, original/corrected output, lesson, scope and source |
| `capability.yaml` | Explicit selection of reviewed corrections |
| `suite.yaml` | Independent-case schema and common reference context |
| `targets.yaml` | Endpoint schema; demo URLs/model names are placeholders |
| `owned-capability/` | Exported knowledge, training data and dependency-free runtime |
| `state/` | Report and artifact files (the ledger and audit history are in Postgres) |

To inspect the saved demo using the CLI, use the `capability_id` returned above:

```bash
export FARADAY_DATA_DIR=.faraday/my-first-demo/state
export FARADAY_TENANT=synthetic-demo
uv run faraday learn show CAPABILITY_ID
uv run faraday learn preview CAPABILITY_ID \
  --scope '{"customer_class":"approval-required","application":"replacement-part"}'
uv run faraday learn events CAPABILITY_ID
```

## Capture and review real expertise

Use a separate customer-controlled directory and tenant for actual work. An initialized learning
directory is bound to its tenant. Start from the generated correction schema, replacing the toy
content with authorized examples. Never place customer data inside tracked repository paths.

```bash
uv run faraday learn record /customer-data/correction.yaml
uv run faraday learn corrections
uv run faraday learn review CORRECTION_ID --digest REVIEWED_DIGEST --reviewer REVIEWER
uv run faraday learn build /customer-data/capability.yaml
```

Each correction includes an input, original answer, corrected answer, proposed lesson, explanation,
source reference, author and explicit scope. Review the actual lesson and applicability, not only
the corrected answer. The digest binds approval to the exact proposal. Review is single-use;
revisions are new corrections. `review --reject` preserves the rejected proposal without enabling it.

A capability is an immutable selection of approved corrections for one workflow. Its digest
covers the tenant, workflow, version, examples, lessons and provenance. A new selection creates
a new version; it never edits the old one. Select one revision per scoped input. Overlapping
scopes for the same lesson key are rejected, but semantic conflicts between different keys still
require human review.

Scope is a conjunction of exact string matches. Every required key must be present. There are no
wildcards, fuzzy matches or implicit company-wide defaults. The customer application must supply
scope from trusted records. A model should not assign its own customer or policy scope.

## Compare real endpoints

Create a held-out suite from independent cases, with expected outcomes reviewed by experts. Include
positive applications, exceptions, exclusions and critical failures. Choose a meaningful baseline:
the suite's `system_prompt` and `reference_context` should contain the task instructions and existing
reference information a well-built application already uses. Avoid weakening the baseline.

Use [provider setup](provider-comparisons.md) in Studio or the CLI, or copy
`examples/learning/targets.yaml.template` outside the tracked tree. Configure at least two distinct
model endpoints or identifiers implementing text-only `/chat/completions`. API keys are read from
the named environment variables. Set them
through your secret manager or protected environment; no credential values belong in YAML.

```bash
uv run faraday learn compare CAPABILITY_ID \
  /customer-data/held-out-suite.yaml /customer-data/targets.yaml --dry-run --max-requests 200
# Review the preview before running, then supply its exact digest.
uv run faraday learn compare CAPABILITY_ID \
  /customer-data/held-out-suite.yaml /customer-data/targets.yaml \
  --max-requests 200 --approved-plan PLAN_DIGEST
uv run faraday learn report REPORT_ID
```

The dry run sends no provider requests. The approved command sends the task, reference context,
request and applicable lessons to each configured
endpoint. Choose endpoints permitted to receive that customer data. Customer-hosted vLLM is supported
through the same protocol. No requests occur until all required key variables are present. HTTP
redirects and environment proxies are disabled. HTTPS/private-network choices remain the operator's
responsibility. The local comparison runner does not inherit Kubernetes network policies.

Each target is evaluated twice per case: the same task/reference/scope without the reviewed lessons,
and with applicable lessons. Arm order alternates. Exact text or canonical JSON comparison supplies
the score. No judge model is used. Reports retain case IDs, outcomes, lesson IDs, latency and reported
token usage, without raw prompts, completions or credentials. Model names and URLs are retained for
traceability. There is no inference cost estimate when provider token usage is missing.

The gate requires all of the following:

- Every target and every case slice meets `min_score`.
- Neither arm has request failures; no critical learned-case failures occur.
- Guidance does not make a previously passing baseline case fail.
- Each target's learned score and slice scores remain within `max_regression` of the source target.
- Every lesson is covered and at least one case falls outside all selected lesson scopes.
- No held-out input exactly matches a correction input after whitespace/case normalization.

Unseen wording, correlated cases, paraphrases, training contamination and stale expected outcomes
are not detected automatically. The coverage check is a minimum, not comprehensive boundary testing.
One sample per arm has no statistical guarantee. A passing result without positive gains does not
demonstrate learning value. Record review time and real business outcomes separately.

## Activate, replace or withdraw guidance

```bash
uv run faraday learn activate CAPABILITY_ID \
  --digest REVIEWED_DIGEST --report-id PASSING_REPORT_ID --reviewer REVIEWER
uv run faraday learn context CAPABILITY_NAME WORKFLOW --scope '{"customer_class":"standard"}'
uv run faraday learn deactivate CAPABILITY_ID \
  --digest REVIEWED_DIGEST --reviewer REVIEWER --reason 'Policy withdrawn'
```

Activation requires a passing HTTP comparison on a suite explicitly labeled `evidence_kind: customer`.
That label is an operator assertion; Faraday does not independently establish data provenance or
verify which weights an endpoint runs. The report must bind to the exact capability digest and ID.
Synthetic or fixture reports cannot activate guidance. The authenticated API cannot upload reports;
run comparisons on the trusted operator host.

Activation atomically replaces the active context version and retires its predecessor. Stale drafts
cannot replace newer activated versions, including after withdrawal. To roll back, build a new version
selecting the previous corrections, evaluate it and approve its digest. Withdrawal removes active
context immediately without deleting history. Applications must handle missing context explicitly.
Already-exported bundles and cached guidance do not update or revoke themselves.

This changes only what the context API returns. It does not deploy models, alter customer records,
switch inference traffic or enforce hard business rules. Applications remain responsible for their
deterministic constraints and authorization checks.

## Leave with the useful artifacts

```bash
uv run faraday learn export CAPABILITY_ID /customer-data/owned-capability
python3 /customer-data/owned-capability/runtime.py \
  --workflow quote-review \
  --scope '{"customer_class":"approval-required","application":"replacement-part"}' \
  --input 'Review this replacement-part quote'
```

`bundle.json` includes lessons, review metadata, source references and examples. `runtime.py` verifies
the bundle digest, selects matching lessons and builds messages using only the Python standard
library. It neither calls a model nor needs the Faraday package/server. The runtime needs Python 3.10+
for its type syntax; the Faraday CLI/service requires Python 3.11+. External model APIs and licenses
remain independent of the export.

`sft.jsonl` and `dpo.jsonl` use the existing training runner's formats; the prompt includes workflow and
scope. `regressions.jsonl` contains those same reviewed cases and is explicitly **not held-out data**.
Export directories must be new and receive owner-only permissions. `SHA256SUMS` detects file changes
but is not a signature or an attestation of approval. [Training instructions](training.md).

## API and deployment

`faraday serve` exposes these authenticated routes alongside existing workload operations:

| Route | Action |
| --- | --- |
| `POST/GET /v1/learning/corrections` | Record or inspect corrections |
| `GET /v1/learning/corrections/{id}` | Inspect one proposal and its digest |
| `POST /v1/learning/corrections/{id}/review` | Approve/reject a proposal |
| `POST/GET /v1/learning/capabilities` | Build or list versions |
| `GET /v1/learning/capabilities/{id}` | Inspect a complete version |
| `GET /v1/learning/capabilities/{id}/bundle` | Download owned knowledge as JSON |
| `POST /v1/learning/capabilities/{id}/activate` | Activate against exact evaluation evidence |
| `POST /v1/learning/capabilities/{id}/deactivate` | Withdraw current guidance |
| `POST /v1/learning/context` | Fetch matching active lessons |
| `GET /v1/learning/reports/{id}` | Read a saved comparison |
| `GET /v1/learning/events/{id}` | Read audit history |

Run one installation per customer. The database and exports contain private source material. Reviewer
names are audit metadata, not independently authenticated identities; separate approval roles and
SSO are not implemented. The current service is not multi-tenant SaaS, a durable job queue or an
autonomous post-training system. No additional runtime dependencies are required for this layer.
