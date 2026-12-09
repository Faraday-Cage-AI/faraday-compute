# Customer cluster setup

This guide is for a trusted operator working inside a customer-approved private network.
No command in this repository provisions a VPC or cluster. Do not point the operator at an
unrelated cluster: set and review the exact context before creating plans.

AWS VPC/EKS is the first deployment target, per Datta's 7 December 2026 product decision.
The Kubernetes contract remains reusable; broader cloud setup is deferred. For an initial model
request without a new cluster, use [Bedrock inference](inference.md). AWS account bootstrap,
VPC/EKS provisioning and a real isolation/restore run remain open work. Bedrock role authentication
and runtime-route checks are implemented; review the [AWS access plan and workload boundary](aws-access.md)
before granting permissions.

## Required capabilities

- A supported Kubernetes release with Pod Security admission, Jobs, RuntimeDefault seccomp,
  resource quotas, and enforced ingress/egress NetworkPolicies. Manifests are schema-checked
  against Kubernetes 1.31; schema compatibility is not live-cluster qualification.
- Private cluster API access, encrypted node/storage configuration, appropriate registry access,
  and customer-controlled credentials. Keep cloud instance credentials inaccessible to workloads.
- NVIDIA drivers and the NVIDIA device plugin on GPU nodes; verify `nvidia.com/gpu` allocatable
  resources. Separate or appropriately sized pools labeled `faraday.compute/pool=inference`,
  `training`, and `evaluation` (evaluation needs CPU only).
- Customer-managed persistent storage. PVCs must be Bound in each plan's namespace. The initial
  preflight requires Bound volumes; provision/populate them first if your StorageClass uses
  WaitForFirstConsumer. Restore snapshots or prepare volumes out of band as appropriate.
- A kubectl version supported by the target API server, installed on the operator host.

Optional pool taints use key `faraday.compute/pool`, the matching pool value, and effect `NoSchedule`.
Generated Pods include matching tolerations. Ensure workloads can actually fit the configured CPU,
memory, GPU, and storage requests; preflight checks node readiness/GPU capacity, not free capacity.

NetworkPolicy behavior comes from the CNI. Test that a denied Pod cannot reach the internet,
other customer namespaces, or cloud metadata and that an approved eval Pod can reach its model.
The eval DNS rule assumes CoreDNS Pods in `kube-system` with `k8s-app=kube-dns`. Adapt and test for
NodeLocal DNS or another resolver. Policies must take effect at Pod startup; avoid a permissive
startup window. See [Kubernetes NetworkPolicies](https://kubernetes.io/docs/concepts/services-networking/network-policies/).

## Prepare a plan namespace

The reusable setup reduces repeated infrastructure input. Save the pinned worker images, storage
class and volume sizes once for an explicit context:

```bash
export FARADAY_KUBE_CONTEXT=customer-dev
faraday cluster check
faraday cluster profile my-cluster-profile.yaml
faraday cluster prepare PLAN_ID PROFILE_ID > preparation.yaml
```

Start from `examples/cluster-profile.yaml.template` and replace the placeholders. Studio offers
**Deployment → Add compute setup**, **Check cluster**, and **Prepare storage** from a plan.
Selecting a setup in a new plan fills images and standard PVC names. Selecting a prepared dataset
fills its exact hash and path `/datasets/DATASET_ID/FILE`. Stage files at those paths before running.

`cluster check` only reads Ready labeled nodes and StorageClasses. It reports allocatable GPUs,
not free GPU capacity, and always leaves private-deployment qualification unverified. It never
changes the active context, write-enable flag, RBAC or cloud resources. Profiles contain no credentials.

Preparation renders the plan's namespace, deny-by-default policies, quota, service account,
configuration and namespace-local PVCs. It emits no Job, serving Deployment, public Service,
Secret or RBAC grants. It does not apply anything. Review the output and use the exact context:

```bash
kubectl --context "$FARADAY_KUBE_CONTEXT" apply --server-side --dry-run=server -f preparation.yaml
kubectl --context "$FARADAY_KUBE_CONTEXT" apply --server-side --field-manager=faraday-compute -f preparation.yaml
```

Dry-run validation of namespaced resources requires the namespace to exist first; on a new plan,
prepare its namespace using the foundation instructions below before validating the rest.
Applying PVCs can provision billable storage. Review sizes, encryption and reclaim policy first.
Input claims start empty. Use the [training input staging workflow](training-inputs.md) on an
approved host with the exact PVCs already mounted, or restore them using an approved artifact path.
The staging command copies and verifies a local model and only the selected training partition;
it does not mount storage, open an egress route or establish live readiness.
`WaitForFirstConsumer` storage still needs a population/binding step before
the current Bound-PVC preflight can pass. [Persistent-volume behavior](https://kubernetes.io/docs/concepts/storage/persistent-volumes/).

This is the Kubernetes layer inside an existing approved VPC. Cloud-account bootstrap, VPC/subnet
creation, a managed artifact staging service and a customer qualification run remain separate work.
The generated profile does not establish VPC isolation, storage encryption or production readiness.

```bash
export FARADAY_TENANT=demo
export FARADAY_KUBE_CONTEXT=customer-dev
uv run faraday plan examples/model.yaml > model-plan.json
```

Read `id`, `namespace`, `target_context`, `spec`, `manifests`, and `digest` from that file. The
examples use synthetic tenant names; replace these for your installation. Set `FARADAY_DATA_DIR`
to private persistent storage on the operator host.

Prepare only namespace, policies, quota, service account and configuration resources:

```bash
uv run faraday render PLAN_ID --foundation-only > foundation.yaml
kubectl --context "$FARADAY_KUBE_CONTEXT" apply --server-side --field-manager=faraday-compute -f foundation.yaml
```

This is a deliberate cluster write by the operator. It creates no training/eval Job or serving
Deployment. Apply the reviewed foundation exactly: workload apply later checks its ownership label.
The foundation's quota permits one Pod; remove temporary ingestion Pods before starting the workload.

## Supply artifacts and Secrets

| Workload | Required PVCs / contents | Other prerequisites |
| --- | --- | --- |
| Model | `model_pvc` containing a complete local model/tokenizer at `model_path` | Secret named by `api_key_secret`, key `api-key` |
| Evaluation | `dataset_pvc` containing JSONL at `dataset_path`, matching `dataset_sha256` | Same inference key in an eval-namespace Secret; target model namespace and Service |
| Training | Read-only `base_model_pvc`, read-only `dataset_pvc`, writable `output_pvc` | Built training image; one compatible GPU |
| GRPO training | All training volumes plus read-only `reward_model_pvc` under `/rewards/` | Verified reward manifest and feedback provenance; policy plus reward model must fit |

PVC names are namespace-local. A PVC from the training namespace cannot be mounted by the model
namespace: retain the training output and restore/copy the selected merged-model artifact into
serving storage. Automating this handoff is roadmap work. Make input files readable by UID/GID
10000 and output storage writable by that user. Review PV reclaim policies before cleanup.

Use the customer's secret manager/operator or create an inference Secret from a protected local
file. Do not put the key in YAML, CLI arguments, repository files, or training data. The key must
exist under `api-key`; the serving worker reads it as `VLLM_API_KEY`. The eval worker reads a matching
key as `FARADAY_INFERENCE_API_KEY`.

The model endpoint is an internal ClusterIP on TCP 8000. Authorized client namespaces need
`faraday.compute/inference-client=TENANT` and client Pods need `faraday.compute/inference-client=true`.
Eval plans set those labels themselves and permit egress to the specified model only. Label writes
must be restricted to trusted administrators. Plain cluster HTTP is the starter default; use a
customer-approved service mesh or equivalent encryption for a production transport boundary.

## Submit and inspect

```bash
uv run faraday approve PLAN_ID --digest REVIEWED_DIGEST
export FARADAY_APPLY_ENABLED=true
export FARADAY_NETWORK_POLICY_VERIFIED=true
uv run faraday apply PLAN_ID
uv run faraday status PLAN_ID
```

The network flag is an operator attestation, not an automated isolation result. Apply requires
explicit approval, the original context, owned namespace, prepared storage, Secrets where needed,
and Ready labeled nodes. Image pulls happen on nodes; mirror images into a private registry for
restricted environments. All workload images must be referenced by SHA-256 digest.

For failed or stuck Pods, inspect Kubernetes events and logs in the plan namespace. Missing model
files, insufficient GPU memory, unavailable storage, incompatible images, and CNI policy mistakes
are deployment failures; they are not a reason to report a plan as ready.

## Recovery and cleanup

On apply timeout/error, resources may already exist. Faraday records `failed` and will not replay
the Job automatically. If the operator crashes while applying, it can remain `applying`. Inspect
resources before recovery; do not edit state to force another execution without understanding the
existing Job. Export results and retain storage, then clean up and create a fresh plan.

`faraday results EVAL_PLAN_ID` must run before Job TTL removal to collect its report. Namespace,
configuration, and PVCs do not expire with a Job. Cleanup requires `faraday delete PLAN_ID --yes`.
The namespace label must match the plan. Deletion returns `deletion_requested`; use `status` to
observe whether namespace finalizers have completed.
