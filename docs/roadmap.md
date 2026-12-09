# Product scope

Faraday Compute connects company systems to owned datasets, evals, custom models and private
deployment. The execution order is maintained in the [prioritized platform plan](platform-plan.md)
and its Roma tickets. Customer-owned learning is one part of this full platform.

## Local company-data foundation

- Read-only ERP JSONL/CSV, committed Git and text-directory imports.
- Content-addressed snapshots, source revisions, declared permissions and integrity checks.
- Explicit supervised mappings with entity-group train/dev/test splits and duplicate rejection.
- SFT/DPO/eval artifacts with lineage and an offline synthetic CLI example.

Live connector authorization, revocation and customer-system freshness are separate planned work.

## Developer console

Studio covers data preparation, plan creation and lifecycle controls, live status/results, correction
review, lesson-set versions, scoped preview, evidence-gated activation, withdrawal and exports. It
shares the operator API and tenant stores. Workflow model comparisons have a bounded background
worker, live reports, explicit stop and admission recovery in Studio. Local filesystem tools and
other batch comparisons remain CLI workflows. Full cost accounting, canary routing and a qualified
customer-VPC installer remain open.

## Company learning foundation

- Correction provenance, explicit scopes, human review and immutable capability versions.
- Paired evaluation across endpoints with common reference context and independent cases.
- Critical-case, per-slice, exact-leakage and regression gates.
- Evidence-bound context activation, replacement and withdrawal with retained audit history.
- Exported lessons, standard-library runtime, SFT/DPO datasets and synthetic local demo.

The current layer uses manually authored lessons in context. It does not automatically derive a
valid general rule from a correction or learn from delayed business outcomes. Those are hypotheses
to test, rather than capabilities implied by the demo.

## Initial developer release

- Typed workload specs and Kubernetes plans for training, serving, and evaluation.
- SFT and DPO through TRL + PEFT LoRA; adapter and merged-model export.
- JSONL validation, dataset hashing, basic leakage detection, reviewed-feedback preparation.
- Exact-match, substring, and JSON evaluation with score, error, latency and token reports.
- Candidate/baseline release eligibility checks and an operator audit trail.
- Explicit approval, resource budgets, default-deny networking, and internal model endpoints.
- Python API/CLI, locked dependencies, CI and deployment documentation.

## Next: qualify one real workflow

Obtain a customer-authorized workflow, expert-reviewed corrections and an independent evaluation
set. Compare a strong reference-informed baseline against reviewed guidance across actual models.
Measure repeat errors, review minutes, per-slice quality, inference usage and model-migration effort.
Establish value and sample efficiency before adding automatic rule extraction or continuous learning.

If the evidence supports weight adaptation, run a trial on a customer-authorized GPU cluster: train a small
open model, restore its output into a serving namespace, compare it to the baseline, test network
boundaries, and measure quality, latency and actual compute usage. Publish reproducible acceptance
criteria and hardware compatibility before claiming production support.

## Then: product automation

1. Immutable artifact registry and automated storage handoff between training and serving.
2. Experiment orchestration with durable workers, cancellation, retries and cost budgets.
3. Live ERP/GitHub connectors, automatic lesson proposals, graded examples, and versioned evaluators.
4. Model-specific training recipes, benchmark harness integration, and optional local LLM judges.
5. SSO, customer IAM roles, separate reviewer permissions, signed artifacts and audit export.
6. Approved release objects, canary routing, rollback, and live quality monitoring.
7. Feedback ingestion and proposed retraining runs with held-out regression protection.
8. Broader workflow tool coverage, distillation and a distributed backend when supported by measured demand.

Recorded-path environments and single-GPU GRPO adapters now exist; see [workflow environments](workflow-environments.md).
Live connectors, representative model qualification and distributed rollout workers remain open.

The initial repository does not implement an autonomous post-training product, a full model-lifecycle UI,
VPC/cluster provisioning, or production compliance certification. These boundaries are deliberate
so implementation evidence remains separate from the product roadmap.
