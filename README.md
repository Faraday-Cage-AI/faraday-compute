# Faraday Compute

**Post-train, evaluate, and deploy models in your own cloud.**

Faraday Compute is an open foundation for customer-owned AI. The intended loop is:

**Customer data → post-training → evaluations → approved release → production feedback.**

The initial implementation combines TRL and PEFT for training, vLLM for serving, a customer-task
evaluation runner, and a Kubernetes control plane. Model weights, datasets, and execution stay
in infrastructure the customer controls. Apache 2.0.

**Status: developer foundation.** Local tests exercise the operator, evaluation HTTP calls, and
real SFT/DPO steps on a tiny CPU model. Live GPU training, container builds, customer-cluster
rollout and production qualification remain unverified. [Validation details](docs/validation.md)

## Start locally

Requires Python 3.11+ and [uv](https://docs.astral.sh/uv/getting-started/installation/).
Planning needs no cloud credentials, Docker, GPU, or paid service.

```bash
git clone https://github.com/Faraday-Cage-AI/faraday-compute.git
cd faraday-compute
uv sync --locked --dev
uv run faraday dataset-check examples/datasets/sentiment.jsonl
uv run faraday dataset-check examples/datasets/train.jsonl --kind sft
uv run faraday leakage-check examples/datasets/train.jsonl examples/datasets/sentiment.jsonl
uv run faraday plan examples/model.yaml
uv run faraday plan examples/evaluation.yaml
uv run faraday list
```

Start the authenticated operator API:

```bash
export FARADAY_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
uv run faraday serve
```

Open [API docs](http://127.0.0.1:8080/docs), choose **Authorize**, and supply the token.
Every operational endpoint requires a bearer token; the docs and schema themselves are public.
The server binds to loopback. Put it behind a private TLS gateway for remote access.

## What's implemented

| Stage | Initial implementation |
| --- | --- |
| Data | JSONL validation, SHA-256 versions, exact prompt leakage checks, approved-feedback export |
| Post-training | TRL SFT and DPO with PEFT LoRA; local base model and data; adapter and merged-model output |
| Evaluation | Exact text, substring and JSON scoring; failures, p50/p95 latency, token usage, thresholds |
| Serving | vLLM GPU Deployment, read-only weights, Secret-based API key, internal Service |
| Release review | Candidate identity, evaluation threshold, live readiness, optional baseline regression check |
| Control plane | Typed specs, saved manifest bundles, digest-bound approval, explicit Kubernetes context, audit events |
| Operations | Resource limits, namespace quotas, restricted Pod Security, network policies, Job deadlines and TTL |

Release checks report eligibility; they do not switch production traffic. Autonomous experiment
selection, grader generation, canary routing, and automatic retraining are [roadmap work](docs/roadmap.md).

## Stack

- **TRL + PEFT:** initial SFT/DPO training adapter. [Training guide](docs/training.md)
- **vLLM:** private OpenAI-compatible inference endpoints.
- **Kubernetes:** cloud-neutral execution contract for training, serving and eval jobs.
- **FastAPI + Typer + SQLite:** an inspectable operator API, CLI and local run history.

[Research and framework comparison](docs/post-training-research.md) covers TRL, Axolotl, Unsloth,
verl, OpenRLHF, and lm-evaluation-harness, with upstream links and integration decisions.

## Architecture

```mermaid
flowchart LR
  data[Customer data and reviewed feedback] --> validate[Validate and version datasets]
  validate --> train[TRL + PEFT training]
  train --> weights[(Customer-owned weights)]
  weights --> serve[vLLM candidate endpoint]
  serve --> eval[Task evaluations]
  eval --> review[Quality and regression checks]
  review --> human[Operator release review]
  human -. planned .-> rollout[Canary and production routing]
  subgraph customer[Customer cloud / Kubernetes]
    validate
    train
    weights
    serve
    eval
    review
  end
```

Run one installation per customer. The API is for trusted operators with Kubernetes permissions.
It is not a shared SaaS endpoint. Customer applications call model endpoints directly.
There is no Faraday-hosted inference gateway, data upload service, or outbound heartbeat.

## Review and deploy

Set the target context **before** planning. Each plan gets a unique namespace and an approval
digest covering its spec, manifests and target context.

```bash
export FARADAY_KUBE_CONTEXT=customer-dev
uv run faraday plan examples/model.yaml > model-plan.json
uv run faraday render PLAN_ID
# Review the exact manifests and digest, then prepare storage as described in the guide.
uv run faraday approve PLAN_ID --digest REVIEWED_DIGEST
# Enable only after completing cluster setup and network-policy verification.
export FARADAY_APPLY_ENABLED=true
export FARADAY_NETWORK_POLICY_VERIFIED=true
uv run faraday apply PLAN_ID
uv run faraday status PLAN_ID
```

Follow [customer cluster setup](docs/customer-cluster.md) to prepare namespaces, model weights,
datasets and API-key Secrets. VPCs, Kubernetes clusters, storage, and GPU node pools must already
exist. EKS/GKE/AKS/on-premises portability is a design target, not a completed compatibility matrix.

After a configured evaluation Job finishes:

```bash
uv run faraday results EVAL_PLAN_ID
uv run faraday release-check MODEL_PLAN_ID EVAL_PLAN_ID --baseline-id BASELINE_EVAL_PLAN_ID
uv run faraday events EVAL_PLAN_ID
```

`submitted` means Kubernetes accepted the resources. `status` queries actual readiness or Job
completion. Collect eval reports before Job TTL cleanup; collected reports persist in SQLite.
Repeated apply requests do not replay completed jobs. Create a new plan for each execution.

Cleanup is explicit and deletes the plan's **whole namespace**, including its PVCs and Secrets:

```bash
uv run faraday delete PLAN_ID --yes
uv run faraday status PLAN_ID
```

Retain or snapshot model artifacts first. PV reclaim policy controls backing-storage deletion.
A deletion request and observed deletion are recorded separately.

## Development

```bash
make check
uv build
# Optional: install the training stack and run real tiny-model CPU smoke tests.
uv sync --locked --extra training --dev
uv run --extra training pytest -q
```

- [Architecture and state boundaries](docs/architecture.md)
- [Training](docs/training.md) · [Evaluations](docs/evaluations.md)
- [Cluster setup](docs/customer-cluster.md) · [Security](SECURITY.md)
- [Roadmap](docs/roadmap.md) · [Contributing](CONTRIBUTING.md)

Built by Faraday. Dependencies, base models, and datasets retain their own licenses.
