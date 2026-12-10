# Managed model runs

Per Datta, Compute build chat, 9 December 2026: accept approved data through an API,
train and evaluate a model, then host it behind the same inference API. Infrastructure
belongs to the operator. Data services and customer VPC deployment are optional.

This document describes work in progress. The current operator can prepare data,
execute Harbor comparisons and create training plans. It does not yet automatically
carry a dataset through a managed training and hosting run.

## Customer contract

A customer chooses reviewed data, a permitted base model, the learning method and
spend limits. They receive one durable run ID with progress, failure recovery,
evaluations, downloadable weights and a serving endpoint after release qualification.
The standard request does not contain Kubernetes contexts, namespaces, PVC names,
container images, cloud credentials or server filesystem paths.

The operator selects an AWS compute profile and an immutable model catalog. It owns
the cluster connection, pinned worker images, storage, permitted model snapshots,
pricing references, GPU capacity and serving credentials. An unavailable profile
blocks execution while preserving the customer's choices. Creating a profile is not
proof that its infrastructure is ready.

## Lifecycle

1. Bind the run to an exact approved data version, training-only partition, base model,
   recipe, compute profile and budget. An idempotent submission cannot start paid work
   twice. Keep development and test data out of the training worker.
2. Stage the approved inputs in private storage. Verify their bytes before dispatch.
3. Run the existing TRL/PEFT recipe with bounded steps, time and resources. Record
   submission before the external operation; reconcile uncertain submissions instead
   of blindly retrying. A restart must not create another optimization job.
4. Finalize a portable artifact that binds the actual model and adapter files to the
   training contract. A completed optimizer or a directory path alone is insufficient.
5. Stage serving from that exact artifact. Verify weights before loading them, then
   evaluate independent tasks through the existing governed inference/Harbor path.
6. Publish a model alias only after the chosen quality, cost and serving-health checks
   pass. Preserve the previous alias target for rollback. An evaluation failure keeps
   the artifact available without replacing a working endpoint.
7. Enforce a separately bounded serving lifetime and budget. Stopping or withdrawing
   a source prevents new dispatches and triggers owned-resource cleanup. Account for
   already authorized work and show unresolved charges honestly.

LoRA is the adaptation method; SFT, DPO and reward-based RL have separate objectives.
Reward-model artifacts cannot be served as causal language models. Human-feedback
provenance is required for an RLHF claim. Harbor provides tasks and rollouts; routing
those rollouts into policy optimization is a separate required integration.

## Verification

The first complete qualification must use the real optimizer, verify and reload its
exported weights, evaluate held-out data and obtain an inference response through the
managed route. A local CPU qualification proves the lifecycle but not GPU performance,
model quality or production deployment. A bounded, authorized AWS run remains required.

The operator credential currently cannot list nodes. Porter's separate read-only
inventory is accessible, but does not establish usable GPU capacity or artifact-store
access. Those capabilities and a permitted real-data/model/spend combination still
need qualification. These are tracked in Roma FC-39; they do not block independent code work.

## Product reference: River

Per Datta, Compute build chat, 9 December 2026: use River's training console as a
reference. The signed-in training list, overview, checkpoints and inference deployment
screens were inspected on 9 December, alongside the public documentation below.
Populated run detail and metric charts were not directly verified in this inspection.

Observed UI patterns to carry into Faraday:

- A compact Training Runs page with status, base-model, tag and initiator filters,
  a refresh control and a short empty state. Training starts through the API.
- Separate Checkpoints navigation, with Training and Inference filters. Keep saved
  model weights distinct from the complete state needed to resume optimization.
- Separate base-model inference from dedicated deployments. Explain a stable endpoint
  and model alias independently of the underlying GPU deployment.
- Overview offers an explicit initial API setup sequence. Faraday should show the
  next actionable step for the current run, with only the data, model, method and
  budget choices needed to proceed. Keep cloud setup in operator settings.

Use these interaction patterns with Faraday's own branding and source/release controls.
Do not infer a working run or deployment from an empty console or documentation.

| Documented River behavior | Faraday implementation target | Current gap |
| --- | --- | --- |
| Shared runs, checkpoints, deployments, usage and spend ([operations](https://docs.river.ai/guides/operations/)) | One run page linking data, training progress, saved weights, evaluation and endpoint | Automatic managed-run dispatch and reconciliation |
| Loss, reward and evaluation metrics associated with their training step ([metrics](https://docs.river.ai/guides/metrics/)) | Show measured progress and compare the exact evaluated artifact; hide unavailable charts | Persistent live training metrics |
| Separate resumable training and inference checkpoints ([checkpoints](https://docs.river.ai/guides/checkpoints/)) | Clearly label downloadable model weights; only offer Resume when optimizer and training state are retained | Current exports contain weights, not resumable optimizer state |
| Checkpoint deployment with a serving lifetime separate from training ([deployments](https://docs.river.ai/guides/deployments/)) | Evaluate exact saved weights, then deploy with a separate serving budget and stop control | Managed placement, release, cleanup and rollback |

Use a short customer flow: **Data → Train → Evaluate → Deploy**. Start with data,
model, method and budget; infrastructure settings belong in operator configuration.
Training runs should be the main work surface. Put method explanations and setup
instructions in contextual help rather than repeating them across empty panels.

River's [Apache-2.0 recipes](https://github.com/riverai-org/river-recipes) are examples
that call its hosted service. They are not an open implementation of its managed
training infrastructure. This reference does not add a River SDK dependency, move
customer data to River or authorize a paid River deployment. Faraday continues to
use TRL/PEFT for training and Harbor for governed environments and evaluations.

## Candidate worker qualification

`faraday_compute.trained_serving` loads a finalized, verified causal-model artifact
offline and exposes authenticated OpenAI-compatible text completions. The artifact
remains a candidate until an independent release decision. Reward classifiers,
streaming, native tools and unimplemented sampling controls are rejected explicitly.

The worker's request allowance is per process. Its token and generation bounds and
absolute expiry limit candidate evaluation; they do not replace durable budget
reservations or prove that a cloud resource was released. Generation deadlines are
cooperative. A controller must enforce resource lifetime externally, mount the model
read-only, reconcile crashes and record cleanup. This component is not yet a complete
managed training API or a production autoscaling model server.
