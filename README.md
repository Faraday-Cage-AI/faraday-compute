# Faraday Compute

[Generate data and build evals](docs/synthetic-data.md) or [manage workspaces and access](docs/studio.md#workspaces-and-invitations).

[Walk through upload, training, comparison and inference](docs/training-loop.md)
or [clean a spreadsheet and review synthetic examples](docs/training-loop.md#clean-a-spreadsheet-and-review-synthetic-examples).

Train a LoRA adapter from examples (SFT) or preference pairs (DPO), test it on held-out
cases and call a passing model through the inference API. Start in **Studio → Training**
or use the [Python example](docs/managed-aws.md#run-the-python-example). A preview shows
the dataset split and budget holds before submission. For RLHF, [train a reward model
and use it with GRPO](docs/managed-aws.md#train-from-feedback).

Managed runs support SageMaker, operator-managed Kubernetes and local CPU checks. The
[synthetic pilot](docs/managed-cloud-proof-2026-12-12.md) verified SFT, evaluation,
inference and shutdown. The pilot accepts synthetic data only. Each workspace lists
its enabled methods and limits at `GET /v1/managed-runs/catalog`. Data preparation,
system integrations and customer-VPC deployment are optional services.

[Product contract and current limits](docs/product-contract.md) ·
[Delivery priorities](docs/platform-plan.md) · [Model quality and cost](docs/model-decisions.md) ·
[Saved models and downloads](docs/model-inventory.md) · [Workflow cost plans](docs/workflow-costs.md) ·
[Compare with a baseline](docs/paired-workflow-comparisons.md) ·
[Benchmark frontier models on tasks](docs/frontier-task-benchmarks.md) ·
[Measure serving margins under bursty traffic](docs/serving-traffic.md) ·
[Auto improve a saved draft with LoRA or RL](docs/auto-improve.md) ·
[Connect an MCP client to Studio](docs/workspace-mcp.md).
[Find an open model or connect your own chat server](docs/open-models.md).

## Use Faraday from an MCP client

[Run the inventory example](docs/workspace-mcp.md#try-the-inventory-example) to
check synthetic data, compare two LoRA runs and try an inference request.
Call [`list_compute_targets`](docs/workspace-mcp.md#choose-compute) to find available
compute. Use `capabilities` on the selected target to check its approval settings.
[Transfer a LoRA checkpoint](docs/workspace-mcp.md#transfer-a-lora-checkpoint)
to a GPU host and verify its files against the source run.

## Capture corrections

Capture corrections with their source and applicability, compare the same task with and without
lessons across model endpoints, and export the knowledge and a standalone runtime. The runtime
uses Python's standard library and works without a Faraday server. Lessons are authored and
reviewed by people; automatic lesson discovery and learning from business outcomes are future work.

The underlying stack provides SFT, preference tuning and reward-based RLHF through TRL/PEFT with
LoRA, vLLM serving plans and compatible inference routing. The [Harbor adapter](docs/harbor.md)
checks workflow scaffolding and runs model-driven comparisons through the existing API. The operator
image includes and enables its pinned runtime. Request limits, budget holds and trace permissions
stay in Faraday. The operator routes requests to registered destinations, including managed
endpoints that pass evaluation. [Apache 2.0](LICENSE).

**Status: working developer foundation.** The bundled quoting demo uses deterministic fixtures;
its scores demonstrate plumbing, not model quality or generalization. Local tests cover HTTP
evaluation, export portability and tiny CPU SFT/DPO/reward/GRPO. A synthetic AWS L4 pilot also
completed LoRA SFT, reward-model training and GRPO with verified weight exports. Representative
task comparisons, the production self-service lifecycle and customer-cluster rollout remain
unqualified. [Validation details](docs/validation.md)

## Build a workflow environment

Open **Environments** in Studio or run `uv run faraday env example`. Reviewed task/tool traces become
immutable training, development and test packages. Check the reference paths without model calls,
compare registered models under inference budgets, then teach native tool calls with workflow SFT
before trying workflow RL. RL runs without within-task reward contrast save diagnostics and export
no candidate. Successful training still requires held-out evaluation.
No cloud setup is needed to prepare data. [Workflow environments and limits](docs/workflow-environments.md).
Open an environment to resume its comparisons, SFT/RL drafts and job plans in one view.
Results, budget holds and missing setup remain visible; saving a draft does not start training.

Use **Trace inbox** to capture an example with explicit permission, correct its answer,
and export approved work for environment build. Metadata is the default; inference
traffic capture is opt-in per workload or endpoint. The [Python SDK](docs/trace-sdk.md)
adds bounded background delivery for sync, async and streaming code.
Use **Add application** to issue an expiring, write-only credential for one workload,
with capture limits, explicit content permissions and revocation.
[Application access and network setup](docs/application-access.md).
Already use OpenTelemetry? The [Python](docs/opentelemetry.md) and
[Node.js](docs/opentelemetry-node.md) exporters select existing operations and
preserve parent links across services. Studio provides editable
setup with timing-only capture by default and explicit consent for selected text.
[Capture API, CLI and retention boundaries](docs/trace-inbox.md).

The running operator automatically clears expired trace content. Studio's Retention
panel shows cleanup health and its last completed check; external copies and
backups remain separate lifecycle work.

Choose **Build environment** to turn reviewed inbox examples into a training and
evaluation package without downloading and re-importing files. Preview the split
and permissions first, then manage the environment as a separate retained copy.

## Run the learning demo

```bash
uv sync --locked --dev
uv run faraday learn demo .faraday/first-learning-demo
python3 .faraday/first-learning-demo/owned-capability/runtime.py \
  --workflow quote-review \
  --scope '{"customer_class":"approval-required","application":"replacement-part"}' \
  --input 'Review a new replacement-part quote'
```

Use a new output directory on each run. The demo writes a local correction ledger, reviewed
capability, paired comparison report, editable YAML examples and an owned export containing
lessons, provenance, SFT/DPO data and a standalone runtime. It needs no GPU, API key or cloud.
It leaves the capability in draft; fixture results cannot activate it.

[Learning guide: connect real model endpoints and qualify a workflow](docs/company-learning.md).

## Use a model

Open **Inference** in Studio, add an Amazon Bedrock or private AWS endpoint, then **Save setup**.
Return through **Saved setups** and copy the host preview and approval commands for that exact
version. No configuration file needs to move between machines. Create and attach a shared inference budget
in Studio's **Budgets** view. Choose the model and chat, or call
`POST /v1/chat/completions` from your application. CLI users can start with
`uv run faraday inference ask MODEL_NAME --input-file prompt.txt --dry-run`.

Studio streams text as it arrives when the selected model supports it. **Stop stream**
keeps the partial reply visible. Check the original request before sending a new attempt;
stopping does not guarantee provider cancellation or a refund. API clients can set
`stream: true`; native tool calls continue to use non-streaming requests.

Destinations and limits are operator-controlled. Each attempted call consumes the configured
request allowance and holds a reviewed USD reserve until its charge is reconciled. Failed and unknown
calls keep their holds; token estimates never release funds. The local budget is not an AWS billing cap.
Requests are never automatically retried. Conversations stay in tab memory; the ledger
stores metadata without prompts or answers by default; an explicit endpoint trace policy can capture selected content. Token costs remain unknown unless complete usage and
operator prices are available. [AWS setup, API examples and limits](docs/inference.md).

Choose **Inference → Applications** to give a backend service its own model grant,
expiry, request limits and USD allowance. Review destinations and recording before
issuing the one-time credential, then copy the access check and request example.
[Application inference and recovery](docs/inference-access.md).

Workflow comparisons support native function calls using the same `act` prompt, schema and reward
contract as workflow RL. Register native tool support and the deployed template reference, then choose
**Compare models** from an environment. Preview the destinations and budget before running.
[Local demonstration and model qualification recipe](docs/native-tool-qualification.md).

## Start with company data

In Studio, open **Data → Upload and train**. Try the messy sample or choose a CSV, TSV, JSON
array or JSONL export (UTF-8, up to 1 MiB and 1,000 records).

1. Pick the question, a short approved answer and an ID that keeps related examples together.
   Choose **Each question is independent** only when the rows are unrelated.
2. Check the exclusions and remove any other rows that should stay private. Enter the reviewer
   and approval reference. **Save and check evals** stores just the reviewed fields,
   hashed group IDs, row numbers and approval metadata. Studio checks the grader and
   shows how often the most common training answer would pass on development. No GPU starts.
3. Review the test split, model and budget holds. **Start training on AWS** runs supervised
   LoRA and scores held-out answers. Only passing models proceed to inference. Open the run
   and choose **Try model** while the endpoint is ready.

For short labels like `hold` and `release`, select **Short answers** when reviewing cost.
Studio requests Qwen3 0.6B with 64 LoRA steps, a 512-token training limit and up to 32
generated tokens per answer. Every evaluated answer must match. This is optional for uploads.
The API equivalent is `POST /v1/managed-runs/prepare` with `"method": "sft"`,
`"model": "qwen3-06b"` and `"short_answers": true` alongside your dataset and run name.
Check `short_answers` in the workspace catalog and confirm the model is available first.

Run details include **Inference cost** when AWS reports the necessary timings and token counts.
The evaluation estimate covers just the test window. The full session includes those same tests,
startup, live requests, idle time and shutdown. Compare each estimate separately. The effective
rate divides estimated GPU cost by the combined input and output tokens in that window.
Training, storage and credits are separate. Incomplete usage hides the affected rate.

The importer checks for common secrets, contact details, duplicates, missing fields and
conflicting labels. Review remains necessary. It cannot invent approved answers or reliably
detect all private data. This flow does not send examples to external model providers.
The built-in sample is synthetic. Without AWS, try **Evaluations → Upload and train →
Try a messy sample → Check sample evals** for a temporary run. Saving company files
requires a company-enabled AWS workspace. See the [evaluation checks](docs/training-loop.md#check-the-grader).

```bash
uv run faraday data demo .faraday/first-data-demo
```

This offline example imports synthetic ERP observations and creates immutable snapshots, SFT/DPO files,
entity-separated development/test sets and provenance. It runs without a GPU or API account.
Use `faraday data snapshot`, `build` and `verify` for your own explicitly approved local sources.
[Source configuration, permissions and limits](docs/company-data.md).

## Require AWS for training

To keep training off a workstation, create the following file under the user account
that runs Studio, the CLI and MCP. Restart those processes after changing the policy.

```sh
mkdir -p ~/.config/faraday-compute
touch ~/.config/faraday-compute/cloud-only
```

For a single service, set `FARADAY_CLOUD_ONLY=true` in its environment. Either setting
disables local GPU and CPU training, including examples and qualification profiles.
The account setting still applies when a launcher clears the environment. Data preparation
and review stay available. Training requires an approved AWS SageMaker profile and the
usual budget checks. The policy never uploads data or launches an AWS job on its own.
It applies to updated Faraday processes. The managed controller stops pending and active
training on a restricted profile and keeps its cleanup path. Existing serving sessions
and independent tools are unaffected.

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

## Open Studio

For an operator host, use the [persistent container and recovery guide](docs/hosting.md).
For managed training and inference, [run Studio directly on Amazon EKS](docs/aws-eks.md)
with a workload role and [SageMaker](docs/managed-aws.md).
For a CPU-only host, the [AWS launcher](docs/aws-hosting.md) prepares an EC2 instance.
The image runs without GPUs and refuses to start without a mounted data volume.
The included Compose setup binds only to loopback; remote access needs a private TLS gateway.

With the same operator token configured, run `uv run faraday studio` and open
[Faraday Studio](http://127.0.0.1:8080/studio/). Connect using your instance's token.
In a source checkout, build Studio first with `make studio` (run `make setup` once; Node.js 22.17+).
Wheels and the operator image already include it.
The console imports ERP data, builds datasets, creates training/evaluation/serving plans, reviews
corrections, manages lesson-set versions, and exports artifacts. Plan details include manifests,
audit events, live status and results. Approval and cluster submission are separate actions.

Start a [learning draft](docs/learning-drafts.md) with just a name and training method.
Save your data and model choices, resume them later, and connect compute when ready.
An explicit budget and reviewed infrastructure settings are required to turn it into a job plan.

The CLI and console share the tenant's stores. Cluster writes remain disabled by default, and
customer-evaluation gates still control guidance activation. Local filesystem tools and model-endpoint
comparisons retain CLI entry points. [Studio guide and feature coverage](docs/studio.md).

## What's implemented

| Stage | Initial implementation |
| --- | --- |
| Workflow environments | Reviewed task/chat imports, recorded tool replay, group-separated SFT/RL/eval exports, budgeted comparisons and a pinned TRL environment adapter |
| Company learning | Immutable corrections, digest-bound human review, exact scopes, versioned lessons and audit history |
| Model comparison | Provider setup, no-network request previews, digest-bound CLI approval, paired baseline/lesson runs, critical-case and per-slice gates, exact leakage rejection |
| Endpoint load tests | Bounded concurrency, seeded repeated batches, warmup separation, stop controls, durable partial results and Studio inspection; [usage and limits](docs/load-tests.md) |
| Ownership | Standalone runtime, source provenance, SFT/DPO datasets, explicit activation and withdrawal of guidance |
| Data | Read-only ERP JSONL/CSV, committed Git and text-directory imports; permission metadata, hashed snapshots, group-separated SFT/DPO/dev/test artifacts, exact prompt leakage checks |
| Post-training | SFT, DPO, reward-model training and learned-reward GRPO with PEFT; local artifacts, reward integrity and feedback provenance |
| Evaluation | Exact text, substring and JSON scoring; failures, p50/p95 latency, token usage, thresholds |
| Serving | vLLM GPU Deployment, read-only weights, Secret-based API key, internal Service |
| AWS inference | Account-bound SigV4, local profiles/workload credentials, explicit model-access and private-route checks, downloadable access plan; [setup](docs/inference.md) |
| Release review | Candidate identity, evaluation threshold, live readiness, optional baseline regression check |
| Control plane | Typed specs, saved manifest bundles, digest-bound approval, explicit Kubernetes context, audit events |
| Operations | Resource limits, namespace quotas, restricted Pod Security, network policies, Job deadlines and TTL |

Model release checks report eligibility; they do not switch production traffic. Learning activation
changes the guidance returned by the context API, and requires passing customer-labeled HTTP
evaluations plus an exact-digest approval. Automatic lesson extraction, experiment selection,
grader generation, canary routing and retraining are [roadmap work](docs/roadmap.md).

## Stack

- **TRL + PEFT:** SFT, preference and learned-reward RL training adapters. [Training guide](docs/training.md)
- **vLLM:** private OpenAI-compatible inference endpoints.
- **Kubernetes:** cloud-neutral execution contract for training, serving and eval jobs.
- **FastAPI + Typer + Postgres:** an inspectable operator API, CLI and durable run history. [Database guide](docs/database.md)
- **Portable Python runtime:** scoped company guidance without a hosted vendor dependency.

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
It is not a shared SaaS endpoint. Backend applications can use scoped inference credentials
for approved models, or separate capture-only credentials for telemetry. Human operator roles
remain broad. Applications can also call model endpoints directly under their own access controls.
Data upload and artifact storage stay on the customer-run instance. There is no Faraday-hosted
inference gateway or outbound heartbeat.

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
completion. Collect eval reports before Job TTL cleanup; collected reports persist in Postgres.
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
npm ci --prefix packages/telemetry-node --ignore-scripts
make check
uv build
# Optional: install the training stack and run real tiny-model CPU smoke tests.
uv sync --locked --extra training --dev
uv run --extra training pytest -q
```

- [Architecture and state boundaries](docs/architecture.md) · [Operator database](docs/database.md)
- [Company learning and model portability](docs/company-learning.md)
- [Training](docs/training.md) · [Training metrics](docs/training-metrics.md) · [Stage training inputs](docs/training-inputs.md) · [Evaluations](docs/evaluations.md)
- [Cluster setup](docs/customer-cluster.md) · [Security](SECURITY.md)
- [Roadmap](docs/roadmap.md) · [Contributing](CONTRIBUTING.md)

Built by Faraday. Dependencies, base models, and datasets retain their own licenses.
