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
SFT/RL drafts, TRL/PEFT adapters, exports, inference routing and Kubernetes plans. Tiny local CPU
training checks are distinct from qualified managed GPU operation. The [Harbor adapter](harbor.md)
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
