# Faraday Compute product contract

Per Datta, Compute build chat, 9 December 2026: make post-training fast, cheap and easy;
accept data through an API, train and host the resulting model, and provide inference through
one API. Data services and deployment into a customer's VPC are optional paid services.
Datta also requires Harbor under the hood and support for LoRA, SFT and RLHF.

## Core product

**Send us your data. We train and host your model, with inference through one API.**

For reinforcement learning, Faraday builds task environments and evaluation scaffolding
with Harbor. Training starts with adapting existing base models using SFT, LoRA and RLHF.

The standard path targets Faraday-managed AWS compute and hosting. A customer should not need
to provision a VPC, choose Kubernetes resources or buy a data integration engagement to use it.
Infrastructure may be configured by the operator behind the service; missing infrastructure
must be reported honestly and must not discard the customer's saved work.

The core includes API data ingestion and validation, independent train/dev/test groups,
budgeted training, held-out evaluations, model versions and portable artifacts, managed serving,
request routing, usage/cost reporting, allowed-use checks and retention controls. Governance and
basic data validation are not premium add-ons. A release needs explicit evaluation and cost
evidence; a completed training job alone does not prove a useful model.

"Inference pass-through" means Faraday routes the inference request to the selected, authorized
model endpoint. This does not promise at-cost billing, zero margin or permission to send data to
any provider. Pricing for training and inference must be explicit and distinguish estimates,
reserved budget and reconciled charges. Existing models can be used for a permitted baseline.

## Training and execution

### Reusable primitives, one guided path

Per Datta, Compute build chat, 10 December 2026: make the product dead simple and
provide the primitives developers can build on. Studio must compose the same public
contracts an API client uses. Do not require customers to configure GPU jobs, Harbor
internals or cloud networking to complete the standard managed path.

| Primitive | Customer supplies | Existing contract and boundary |
| --- | --- | --- |
| Data | Approved examples or reviewed traces, permitted uses and grouping keys | Data imports/datasets and trace review retain source identity and separate train/dev/test groups. Source connection services are optional. |
| Task | A workflow's inputs, tool contract and success criteria | Trace-to-environment preparation and Harbor evaluation/rollout contracts. Recorded paths are supported; arbitrary enterprise tools and online policy optimization are not yet qualified. |
| Training draft | Data, method and an optional base model | `POST /v1/training-drafts`; a draft can be saved before a model or compute is ready. Read available model names and supported methods from `GET /v1/managed-runs/catalog`. |
| Run | Saved choices, explicit budget/time limits and an evaluation gate | `GET /v1/managed-runs/drafts/{id}` checks readiness; `POST` to the same path starts the reviewed revision. One submission UUID supports safe retry. SFT/DPO/reward/GRPO are supported by the managed controller; native workflow methods remain gated. |
| Model | A run that passes its held-out evaluation | A durable run record, verified artifact receipt and downloadable weights. Training success alone cannot publish a serving endpoint. Exported weights are not resumable optimizer state. |
| Inference | Model identity, messages and request limits | `POST /v1/chat/completions`; registered destinations, usage and governed traces. A managed model is available only during its admitted serving window. |

The UI should expose one next action at each stage and preserve work through missing
compute, failed requests and model changes. Compatible registered models should be
selectable without typing names; unavailable saved choices must remain visible until
the customer changes them. Advanced recipes remain available without occupying the
default flow. Creating a draft or reading readiness must never start billable work.

The first release proof remains the complete approved-data-to-inference loop on AWS.
After that, prioritize reusable task/grade definitions and a governed Harbor rollout
to policy-training loop. Measure engineering effort and full cost per successful task
against the customer's strongest eligible existing setup. This is a product focus,
not a claim that these APIs or Harbor alone create a competitive advantage.

Per Datta, Compute build chat, 10 December 2026: "want to make sure this is seamless
for people." The managed release must pass the same customer journey in Studio and
through the API, with no operator intervention during the run:

1. Upload approved examples, see validation errors beside the affected records, and
   keep a saved draft when data or compute is not ready.
2. Review the model, method, evaluation gate and maximum spend before starting. Keep
   GPU selection, AWS identities, storage and network setup behind the service.
3. Resume the same submission after a reload, expired sign-in or interrupted response.
   Recover its run ID before allowing another paid job. Never replay an uncertain
   write with a new identity or charge twice for a retry.
4. Show real stages, optimizer metrics and held-out results. Capacity delays and
   training failures must preserve the customer's inputs and give one next action.
5. Use the evaluated model through one Faraday endpoint, download its weights, and
   stop it with confirmed resource cleanup and visible unreconciled charges.

These are release criteria, not current delivery claims. In particular, browser
reload recovery, the production AWS managed lifecycle and stable model aliases still
need qualification. Optional customer-VPC installation follows this standard path.

Datta's further direction on 10 December 2026 is to abstract the setup and make the
service cheaper than River. The default should ask for approved data, a task and a
budget; Faraday recommends a compatible model and training recipe. Model choice,
LoRA rank, cloud placement and advanced recipes remain available without being
required setup steps. Recommendations must preserve permitted uses and feedback
provenance; synthetic preferences cannot silently become human-feedback RLHF.

Lower cost is an acceptance target, not a published price advantage. Prioritize
small models that pass the task's quality gate, efficient LoRA training, bounded
retries, and serving that does not require an idle dedicated GPU per customer.
Shared adapter serving needs tenant isolation, and scaling idle capacity to zero
needs measured restart latency. Neither capability is established by a single-GPU
pilot. Compare complete lifecycle cost at the same quality and latency targets,
including sampling, evaluation, storage, startup, idle time, failures and service
overhead. Same-model efficiency and different-model task economics are separate
comparisons. Do not convert one tiny smoke test into a per-token price claim.

River's current public documentation distinguishes token-billed cloud work from
dedicated GPU-time deployments. It already abstracts GPU placement and supports
downloadable trained weights, so those features alone are not differentiation.
Capture current account rates and usage receipts before a paid comparison; public
prices are marked as preview rates. See [pricing](https://river.ai/pricing),
[model access](https://docs.river.ai/guides/models/) and
[deployments](https://docs.river.ai/guides/deployments/).

See [managed API examples](managed-runs.md), [trace capture](trace-sdk.md) and
[Harbor integration](harbor.md) for the concrete contracts and current limits.

| Capability | Role |
| --- | --- |
| SFT | Learn from approved examples and completions, including tool-use examples |
| LoRA | Parameter-efficient adaptation used with training objectives; not a separate objective competing with SFT or RLHF |
| DPO | Preference optimization from chosen/rejected examples, without a learned reward model |
| RLHF | Train from reviewed human preferences, then optimize a policy against a verified reward model |
| Workflow RL | Optimize against task rewards; call it RLHF only when the reward's human-feedback provenance supports that claim |
| Harbor | Required task/environment, evaluation and rollout integration under the product API |
| TRL / PEFT | Weight-training and LoRA engines used behind the supported recipes |
| vLLM / registered endpoints | Owned-weight serving and compatible inference routing, with exact model identity and explicit data destinations |

The Harbor target is the [Harbor agent framework](https://github.com/harbor-framework/harbor),
whose [documentation](https://docs.harborframework.com/) covers tasks, jobs, agents, trajectories
and environments. Integration must pin a reviewed version, preserve source permissions and
split lineage, run with explicit time/request/compute limits, and feed verified artifacts into
training. It must not silently upload private datasets or trajectories to a hosted service.
Harbor is an internal engine; customers should not have to configure its infrastructure for the
standard path. No standalone sandbox product is planned.

## Optional services

- **Data services:** connect ERP/code/document systems, clean and label exports, create preference
  datasets, and help design workflow tasks and graders. Customers can instead supply prepared data.
- **Customer VPC:** install and operate the training/serving stack in the customer's AWS account,
  including private networking, identity, storage, deployment and recovery qualification.

Customers retain portable data, evaluations and custom artifacts within the relevant model/data
licenses. Neither data services nor the VPC option should be required to export owned artifacts.

## Delivery status and next acceptance gate

This is the required product direction, not a claim that managed post-training is live. The current
code has API ingestion, trace review, recorded-path environments, budgeted comparisons, resumable
SFT/RL drafts, TRL/PEFT adapters, exports, inference routing and Kubernetes plans. A bounded,
synthetic AWS pilot has now run LoRA SFT, reward-model training and GRPO on an NVIDIA L4,
with two CUDA optimizer steps per stage and verified weight exports. These are runtime checks,
not evidence of task quality, human-feedback RLHF or a production self-service journey.
The [Harbor adapter](harbor.md)
runs reference checks and model-driven comparisons through the existing API/CLI and Studio
workflow. The operator image includes and enables the pinned runtime; source installs must
enable it explicitly. It preserves request/budget/trace controls. Container qualification uses
real Harbor jobs with synthetic loopback HTTP under the operator's resource limits. This does
not qualify paid-provider performance or the complete managed GPU-to-serving lifecycle, which
remains unfinished.

The next core gate is one API-submitted, approved dataset proceeding through a bounded managed
training run, independent evaluation, exported model, hosted inference and rollback, with resumable
status and no customer VPC setup. Source governance, cost accounting and error recovery must survive
every step. Harbor evaluation/rollout integration is a required workstream, not a marketing label.
Private VPC installation and bespoke source integration follow the customer's optional selection.

Measure upload-to-first-evaluation time, time to a usable hosted model, operator intervention,
quality, latency and full cost per successful task. "Faster and cheaper" remains a target until
matched-workload measurements establish it.
