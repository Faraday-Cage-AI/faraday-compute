# Architecture

Faraday Compute is a single-customer operator service with three workload types: training,
model serving, and evaluation. The current implementation uses one tenant/state directory per
installation and an explicitly configured Kubernetes API. It can route inference to registered
model destinations under an approved data policy. The [product contract](product-contract.md)
targets API-first managed training/hosting, with customer-VPC installation as an optional service;
that complete managed lifecycle remains unfinished. The [Harbor adapter](harbor.md) runs governed
reference checks and, on an enabled host, model-driven comparisons through the existing API.
The parent owns inference, costs and traces; a fixed child orchestrates Harbor trials without
provider credentials. Synthetic integration checks do not qualify a production GPU deployment.

## Company learning

`learning.py` stores immutable correction proposals, single-use reviews, versioned capabilities,
comparison reports and audit events in the workspace's Postgres schema. Each learning directory is bound
to one tenant. Scopes use explicit conjunctions of string matches; missing attributes never match.
The standalone `portable_runtime.py` compiles only applicable approved lessons into model context.

`portability.py` runs paired baseline/lesson evaluations against explicit model endpoints. Both arms
receive the same task, reference context and scope. Reports bind to capability, suite and comparison
digests. Activation requires passing HTTP evidence labeled as customer data plus digest-bound review.
Fixture/synthetic evidence is ineligible. Activating a newer version retires the previous context;
withdrawal removes the active pointer. Neither operation changes model traffic or customer systems.

Draft export and preview are available for experimentation. The exported runtime has no Faraday
service dependency. Exported artifacts are pinned snapshots and do not automatically follow policy
changes or withdrawals. See [company learning](company-learning.md) for contracts and evidence limits.

## Data and execution

`data.py` validates local JSONL and hashes the original bytes. Training and evaluation specs
include those hashes, and workers verify them before reading examples. `feedback-prepare` exports
only rows explicitly marked approved. `leakage-check` detects exact normalized prompt overlap;
it cannot detect semantic leakage, paraphrases, or contamination in a base model.

`training.py` wraps TRL SFTTrainer/DPOTrainer with PEFT LoRA. It reads a local base model and dataset,
uses no model download or Hub upload, and writes adapter weights, merged weights, and a report to
customer storage. The initial Kubernetes worker requests one GPU. Multi-node training is not wired.

`evaluator.py` is a small standalone Python runner. It sends cases to an OpenAI-compatible endpoint,
scores exact text, substring, or JSON equality, and emits aggregate accuracy, error count, latency
and token counts. It does not emit prompts or completions. Kubernetes eval Jobs can reach only the
named model namespace on TCP 8000 and cluster DNS. Local runs use the endpoint explicitly provided.

## Plan state

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> approved: exact digest
    approved --> applying: preflight and atomic claim
    applying --> submitted: Kubernetes accepted resources
    applying --> failed: error or uncertain partial apply
    submitted --> deleting: explicit delete
    failed --> deleting: explicit cleanup
    deleting --> deletion_requested: Kubernetes accepted deletion
    deleting --> delete_failed: error
```

The digest covers the spec, rendered manifests, and explicit kubeconfig context name. Each plan
creates a unique namespace. Compare-and-set database transitions prevent simultaneous apply requests
from submitting the same Job twice. A submitted Job is never replayed by an apply retry, even after
Kubernetes TTL cleanup. A new execution requires a new plan.

`submitted` is not readiness. Status requests query the cluster. If the process exits during apply,
the plan may remain `applying`; the operator must inspect the cluster rather than blindly rerun a
possibly executed job. Context names are not immutable cluster identities: restrict kubeconfig
editing and credentials on the operator host. Endpoint/CA identity binding is future hardening.

## Reports and release decisions

`results` fetches the finished evaluation Job's aggregate report, checks it against the plan,
and stores it transactionally with an audit event. Fetch it before the Job TTL expires. Once
collected, it survives Job deletion. There is no background report collector in this version.

`release-check` requires an evaluation targeting the selected model, a passing score with no
request failures, and current model readiness. With a baseline evaluation it requires the same
dataset hash, metric and case count and rejects score regressions. This is an eligibility report;
it does not approve a release, switch production traffic, or implement canary rollout.

## Trust and deployment boundaries

- One installation and state directory per customer. Operator tokens or configured company Access
  sign-in identify trusted operators. Scoped application credentials have narrower routes. End-user
  role separation and multi-tenant authorization within one installation are not implemented.
- Kubernetes credentials stay on the operator host. No kubeconfig upload endpoint exists.
- Model and dataset PVCs are customer provisioned. Cross-namespace artifact copying or snapshot
  restoration is an explicit storage operation, not hidden in the training worker.
- The API does not execute arbitrary code. Training uses the packaged adapter; evaluation uses
  the bundled runner. Operators still control container images and are trusted administrators.
- Kubernetes NetworkPolicy enforcement depends on the CNI. The configuration flag records an
  operator attestation; it is not proof of effective isolation.
- Postgres holds records, but artifacts stay on the data volume. It is not a distributed queue or
  immutable audit store. Back up both together (see [the operator database](database.md)) and run
  one API instance per data directory.
