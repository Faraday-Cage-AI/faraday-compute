# Prepare managed compute on an existing AWS cluster

## GPU pilot route and production boundary

The December 10 synthetic GPU qualification used SageMaker on-demand compute in
`us-east-1`, independently of the existing EKS cluster. EC2 G/VT quota was zero;
SageMaker had its own GPU quota. Its ordered instance preferences selected one
`ml.g6.xlarge` with an NVIDIA L4. No Capacity Block or reserved purchase was used.
LoRA SFT, reward-model training and GRPO each completed two CUDA optimizer steps.

The training container used SageMaker network isolation, pre-staged model/data
files and no AWS credentials. CUDA training exposed two image defects: optional
Hub kernel downloads and a missing native compiler. PRs #82 and #83 fix those;
the GPU run used the corrected, digest-pinned image. PR #81 separately adds a
startup isolation tripwire to the Kubernetes managed workers.

This pilot does not implement a production SageMaker backend. The operator's
managed execution gate remains disabled. Before making this the standard path,
integrate durable API admission, bounded provisioning and retries, verified
artifact handoff, independent evaluation, Faraday inference routing, cancellation
and resource reconciliation. Keep cloud configuration internal to the service.
Synthetic reward-based RL is not human-feedback RLHF, and the Harbor online
rollout-to-policy loop remains a separate qualification.

Qualify inference independently from training. The CUDA 13 worker requires the
explicit `al2023-ami-sagemaker-inference-gpu-4-1` inference AMI; AWS documents a
CUDA 12.2 default for the G6 inference family. Pin the compatible AMI in each
`ProductionVariant` instead of inferring driver compatibility from the training
job. See [AWS's driver matrix](https://docs.aws.amazon.com/sagemaker/latest/dg/inference-gpu-drivers.html).

Bound capacity provisioning separately from model download, container startup
and the serving lease. The pilot's first endpoint failed with insufficient
instance capacity after about 31 minutes. AWS rejected `DeleteEndpoint` while it
was still `Creating`; the fallback therefore needed durable cleanup and cost
accounting. The corrected attempt explicitly sets
`VariantInstanceProvisionTimeoutInSeconds: 600`, a 600-second model download
timeout and a 300-second startup health timeout. These are separate phases, not
one total billing cap. See the [production variant contract](https://docs.aws.amazon.com/sagemaker/latest/APIReference/API_ProductionVariant.html).

An independent deletion schedule must tolerate a non-cancellable creation state
and retain enough budget for its retries. Verify resource absence before
releasing a compute hold or removing that schedule. Keep all failed and uncertain
attempts in the run record. Never tell customers that an application timeout or
expired serving lease has already stopped cloud charges.

The Kubernetes setup below is still an operator workflow. A successful isolated
SageMaker job does not qualify the EKS pool's fresh-node isolation or automatic
scale-from-zero behavior.

## Existing Kubernetes backend

Customers use **Training → New run** with data, model, method and budget. These
commands are for the platform operator. They do not create a cluster, EFS access
point, GPU pool, model download or training run, and they do not enable execution.

The bundle connects an existing encrypted EFS access point to the operator and a
dedicated worker namespace. Each namespace gets its own bound PV/PVC pair, both
referencing that access point. A PVC cannot be mounted across namespaces. The
operator's SQLite journal stays on its existing block volume. The EFS CSI driver
must already be installed and healthy; do not install another copy for this app.

## Prepare the bundle

Start with the host-owned `ManagedProfile` described in [managed runs](managed-runs.md).
Use a new profile name for configuration changes. Its Kubernetes settings include:

- An explicit context and dedicated worker namespace; never `default` or `kube-*`.
- The existing operator namespace and exact pod labels, and `/artifacts` as the
  shared mount. The worker's `volume_claim` is local to the worker namespace.
- A digest-pinned, GPU-qualified worker image and its `worker_arch` (`amd64` by default).
- `training_pool` and `inference_pool`. Both can be `managed-gpu` to reuse the same
  pool sequentially. Nodes use the `faraday.compute/pool` label and may have the
  matching `NoSchedule` taint. Jobs tolerate that exact pool, not arbitrary taints.
- An approved full infrastructure rate, reservation cap, model digests and licenses,
  inference budget, and independently reviewed network-isolation attestations.

### Qualify each eligible node before model work

A healthy CNI DaemonSet and a default-deny manifest are insufficient evidence.
During the December 10 AWS pilot, a new node admitted a pod before Cilium was
installed. The workload's startup check stopped it before model or data loading.
Fresh pods on an initialized node passed both allowed and denied connection tests.

For a bounded pilot, qualify the exact node and pin workloads to that node's
`kubernetes.io/hostname` selector. Keep the namespace's default deny in place.
Do not extrapolate that result to new nodes in the pool. Before enabling automatic
scale-from-zero, configure and verify startup taints/readiness so workloads cannot
be scheduled before the policy engine is ready, then repeat the tests on a new node.
The standard managed renderer still uses pool placement; a manually pinned pilot
does not qualify that automatic scheduling path.

Check the policy engine's identity-label configuration too. The existing Porter
worker pool recognized `porter.run/egress-slot` but filtered out Faraday's custom
labels. A policy using ignored selectors blocked the intended positive control.
Use supported identity labels for the qualification jobs and policies, and verify
the exact selectors generated by the managed renderer before enabling its profile.

Require several fresh pods to block public destinations, instance metadata, pod
identity, the Kubernetes API and unrelated workloads from their first connection.
Include a reachable permitted control and a listening-but-denied port on that same
control server. A network outage must not count as isolation. Preserve logs, image
digests, pod/node identities and cleanup results. Qualify the private inference
path and its authentication separately.

The managed worker also probes fixed public and AWS metadata IPv4 destinations
before reading its execution claim or loading model work. Any successful TCP
connection stops training or serving. This tripwire sends no application data,
applies to SFT and RL alike, and does not replace the qualification above. It is
not a continuous monitor or an IPv6 isolation test, and it cannot distinguish a
blocked destination from an unavailable one.

This release adds scheduling fields to the immutable profile and Job contracts.
Drain and reconcile any runs created by an older image before upgrading an enabled
managed operator. The current hosted operator has no enabled profile or managed runs.

Create `aws-setup.yaml` with the reviewed destination details. Replace every
placeholder; the renderer rejects incomplete IDs and broad API egress ranges.

```yaml
aws_account_id: "ACCOUNT_ID"
aws_region: us-east-1
efs_filesystem_id: fs-FILESYSTEM_ID
efs_access_point_id: fsap-ACCESS_POINT_ID
operator_claim: managed-artifacts
operator_container: web
service_account: faraday-managed
api_server_cidrs:
  - PRIVATE_API_DESTINATION_IP/32
storage_gib: 100
approval_ref: reviewed-infrastructure-change-reference
```

```sh
faraday managed prepare profile.yaml aws-setup.yaml --output-dir reviewed-setup
```

This creates a new private directory containing:

- `resources.yaml`: the worker namespace, default-deny policy, resource quota,
  two retained RWX volumes/claims, a dedicated service account, scoped RBAC, an
  immutable config map and additional operator egress rules.
- `operator-patch.json`: a **strategic merge Deployment patch** for the existing
  operator, mounting artifacts, configuration and a rotating projected identity.
- `review.json`: the complete bundle, configuration digest and remaining steps.

Existing output directories are never overwritten. Nothing is applied. There are
no long-lived credentials in the files. The kubeconfig reads the projected token
through `tokenFile`, retains TLS verification and names the explicit context.
The patch preserves the operator's existing volumes and settings when merged by
name. It assumes the operator runs as UID/GID 10000 and sets `fsGroup: 10000` so it
can read the projected identity. Review container/volume names for collisions.

The dedicated worker namespace enforces restricted pod security and limits GPU,
CPU, memory, pod and Job requests. The operator can create/get/delete Jobs,
ConfigMaps, candidate Secrets/Services and policies only in that namespace. Its
cluster permissions are `get` on the named worker namespace, the two named PVs
and the EFS CSI registration. It gets no node, role, namespace creation, exec,
cluster-admin or general secret access. Review existing bindings of the chosen
service account too; Kubernetes permissions are additive.

## Review the actual AWS destination

Verify the declared account and region against the authenticated cluster. These
fields are a review record; neither the renderer nor a successful Kubernetes read
proves the AWS account. Confirm EFS encryption at rest, mount targets/security
groups and access-point root permissions for UID/GID 10000. `tls` requests encrypted
mount traffic. `storage_gib` is the Kubernetes binding size, **not an EFS quota or
prepaid capacity**. Retained files and shared infrastructure can continue to cost
money after a run stops.

Use individual private API destinations in the egress rule, including the addresses
required by this cluster's CNI/service translation. Qualify and maintain them as EKS
endpoint addresses change. The added policy permits API traffic on 443, DNS to the
cluster DNS pods, and candidate traffic on 8000. It does not replace the existing
operator's authentication/provider rules. NetworkPolicy grants are additive, so
verify the complete effective policy rather than one generated file.

After review, apply `resources.yaml` with the recorded context and merge the pod
patch through the existing deployment manager, including Porter Helm overrides.
Do not replace the complete Porter override document or bypass its durable config.
The patch sets the explicit context but leaves `FARADAY_MANAGED_PROFILE`, the write
gate and the network attestation unchanged. An already-enabled operator should be
drained and reviewed before changing any managed configuration.

## Check inside the operator

The operator image includes checksum-pinned `kubectl` 1.35.9 for Linux amd64/arm64.
The check compares its actual minor version with the server and blocks unsupported
skew. Run as the operator identity with the mounted config:

```sh
faraday managed doctor /etc/faraday-managed/profile.json /etc/faraday-managed/setup.json
```

The JSON report separates observed checks, blockers and unverified items. It checks
context/tenant, client/server compatibility, namespace ownership, both exact bound
storage contracts, the separate local mount, CSI registration and worker permissions.
It never writes files or starts jobs. Add `--verify-models` to hash every local
registered snapshot; this reads all model bytes and does not download anything.
Missing write/isolation gates are reported, not changed. Exit status is 1 for a
blocker and 0 when no blocker was observed; unverified items remain in the report.

The controller is not granted node inventory access just for diagnostics. With an
administrator identity, doctor can also report matching ready GPU nodes. Zero nodes
remain unverified because a qualified pool can scale from zero. Inventory does not
prove free capacity, memory fit, CUDA compatibility, autoscaling behavior or price.
Local mount permissions do not prove both pods can read the same files. Verify that
with a bounded worker qualification and compare the exact written/read digests.

No doctor result sets `cloud_run_qualified` to true. Before a customer run, qualify
the actual GPU image/model, shared storage, enforced isolation, inference budget,
bounded training/evaluation/serving lifecycle, stop/restart, source withdrawal and
cleanup. Record the billable cost, including retained storage. Enable
`FARADAY_MANAGED_PROFILE=/etc/faraday-managed/profile.json`, `FARADAY_APPLY_ENABLED`
and both network gates only for that reviewed configuration and spend limit.

Primary references: [Kubernetes PV/PVC binding](https://kubernetes.io/docs/concepts/storage/persistent-volumes/),
[scoped RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/),
[kubectl installation and version compatibility](https://kubernetes.io/docs/tasks/tools/install-kubectl-linux/),
and [EFS CSI on EKS](https://docs.aws.amazon.com/eks/latest/userguide/efs-csi.html).
