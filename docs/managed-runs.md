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

The existing Porter connection currently cannot list nodes. GPU readiness, the
compute/artifact access and a permitted real-data/model/spend combination still need
qualification. These are tracked in Roma FC-39; they do not block independent code work.
