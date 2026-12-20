# Run Studio and the API directly on AWS

Use an existing EKS cluster for the CPU operator. The operator submits GPU work to
[SageMaker](managed-aws.md). The installer calls AWS and Kubernetes directly.
It does not use a deployment broker, open public ingress or create a GPU.
An existing journal can resume pending work. Inspect it before activation.

This is an initial installation path. The manifest and guards have offline tests.
Verify the target cluster, private gateway, isolation and recovery before switching traffic.

## Prepare the workspace

* Use an approved namespace, Linux amd64 capacity, AWS CLI v2 and kubectl. Set up
  [EKS Pod Identity](https://docs.aws.amazon.com/eks/latest/userguide/pod-identities.html)
  for the service account and the exact workload role in the managed profile.
  Keep the training and cleanup roles separate. Scope access to the workspace.
* Use two different, encrypted, bound EBS claims in one zone. The operator
  mounts state at `/data` and model artifacts at `/artifacts`. Prepare the
  registered model files and inference budget per the [managed setup](managed-aws.md).
  Keep the profile, approved rate table and access configuration in a private directory.
* Provision the named Kubernetes Secret from the workspace secret store.
  Include `FARADAY_API_TOKEN`, `FARADAY_DATABASE_URL`, `FARADAY_ACCESS_TEAM`,
  `FARADAY_ACCESS_AUDIENCE`, `FARADAY_ACCESS_EMAILS` and `FARADAY_STUDIO_ORIGIN`. See the
  [hosting guide](hosting.md). The installer references those keys by name.
* Confirm the cluster enforces [network policies](https://docs.aws.amazon.com/eks/latest/userguide/cni-network-policy.html).
  Check for overlapping policies. Only the authenticated gateway in the same
  namespace should carry the label `faraday.compute/gateway=faraday-aws`.
  Allow HTTPS only to reviewed network ranges for AWS endpoints and company
  sign-in, and TCP 5432 only to the Postgres database's ranges (`database_cidrs`).
  The operator also needs cluster DNS and the IPv4 Pod Identity agent.
  Check that node metadata remains inaccessible.
* Build the operator using `deploy/operator.Dockerfile` from the tested commit.
  Push to the account's regional ECR registry and record the image digest.
  Keep the approved training and serving images in the same account and region.

## Review and install

Save the following shape as `install.json`. Replace the example values,
including the example network ranges and both digests. Use an existing SageMaker
profile in `managed.json` and the [reviewed rate table](managed-aws.md) in
`rates.json`. The rendered file contains deployment details. Keep it private.

```json
{
  "cluster": "compute",
  "namespace": "studio",
  "service_account": "faraday-operator",
  "access_secret": "faraday-access",
  "data_claim": "faraday-data",
  "artifacts_claim": "faraday-artifacts",
  "operator_image": "123456789012.dkr.ecr.us-east-1.amazonaws.com/faraday-compute@sha256:REPLACE",
  "serving_digest": "sha256:REPLACE",
  "https_cidrs": ["192.0.2.0/24"],
  "database_cidrs": ["198.51.100.0/24"]
}
```

Run from the checkout with `PRIVATE` pointing to this directory and `AWS_PROFILE`
set to a named non-root profile in the same account as the managed profile.

```bash
umask 077
studio_aws() {
  uv run scripts/aws_eks.py "$@" --profile "$AWS_PROFILE" \
    --install "$PRIVATE/install.json" --managed "$PRIVATE/managed.json" \
    --rates "$PRIVATE/rates.json"
}
studio_aws render > "$PRIVATE/manifests.json"
studio_aws check
```

`render` works offline. `check` verifies the account, cluster, workload role,
ECR digests, claims and detached volumes, then uses server-side dry runs.
The temporary kubeconfig uses the selected AWS profile and cluster certificate.
The default kubectl context stays unchanged.

After reviewing the generated resources, use the exact digest from the check.

```bash
studio_aws install --approve "$INSTALL_SHA256"
studio_aws status
```

Install repeats the checks and creates the network policy, immutable configuration,
ClusterIP service and single-writer Deployment in that order. Creation is sequential.
If interrupted, inspect any staged resources before retrying. The installer won't
overwrite existing objects or delete volumes. A created deployment can still fail
to start. Run `status` after rollout to check the live image, ready replica,
service account, mounts, configuration and private service. It does not test
network enforcement or invoke a model.

## Move an existing workspace safely

1. Verify the new path using separate, isolated synthetic state first. Never
   run a second copy of a live journal or duplicate its active jobs or budget.
2. Finish active runs, settle pending requests, confirm SageMaker cleanup and
   drain writes. Make a consistent backup and verify restore before handoff.
   Retain both EBS volumes and the prior rollout definition for rollback.
3. Retire the previous writer and its reconciler before reusing its claims.
   A remaining controller or a mounted disk blocks installation. For a different
   cluster, restore the verified backup to new claims in the target zone.
4. Check the restored models, artifact hashes, request receipts and remaining
   allowances. Verify denial without company sign-in, restricted egress and a
   successful authenticated, no-spend training preview. Route the private
   gateway to `faraday-aws:8080` only after verification.
5. For rollback, drain the new operator first. Reconcile any intervening writes,
   wait for detachment and restore the previous single writer and gateway.
   Keep the newest consistent state and preserve the budget ledger.

## Release an existing Studio installation from GitHub

The **Release Studio** workflow is a manual handoff to an existing AWS release
pipeline. It has no checkout, accepts no image or command, and never runs
training. Installing Studio does not automatically grant GitHub deployment access.

1. On the Actions tab, choose **Release Studio**, select `main` and run **Verify**.
   This checks the production path without replacing the running image.
2. To ship, run **Deploy** on `main`. Both **Checks** and **Cloud Studio bundle**
   must pass for that exact commit. If the bundle was skipped by its path filter,
   dispatch it manually on `main` first.
3. Wait for the AWS result in the run summary. A branch change, failed check or
   failed AWS operation blocks a successful release. Canceling a GitHub run does
   not cancel an AWS execution already started. Inspect that execution before
   dispatching again. The application has one writer, so schedule the restart
   between active jobs. A brief interruption is possible during replacement.

### Operator setup

Create a `studio-production` GitHub environment with a deployment branch rule
for `main` only. Set its `STUDIO_RELEASE_ROLE` and `STUDIO_RELEASE_MACHINE`
secrets to the ARNs for the federation role and Standard Step Functions workflow
in us-east-1. The identifiers are sufficient. Never add AWS keys or SSO tokens.
Configure [GitHub OIDC in AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws)
for audience `sts.amazonaws.com`. Match the exact environment subject issued by
GitHub, repository and owner IDs, main ref, workflow and approved release actors.
Do not use wildcard subjects. The role only needs `states:StartExecution` on
the designated state machine and `states:DescribeExecution` on its executions.

The AWS workflow accepts only a revision and mode. Keep the project names,
build commands, private assets, deployment target, health checks and rollback
policy inside AWS. Revalidate the main tip inside AWS before switching images.
Keep the build identity separate from the workload update identity. Never give
the GitHub role access to cluster credentials or registry contents. Restrict
execution metadata to non-sensitive summaries and keep diagnostics in private logs.
