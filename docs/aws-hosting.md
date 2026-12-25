# Start the operator on AWS

One EC2 instance runs Studio and the API in an existing VPC. PostgreSQL stores
workspace records. Keep the artifact volume and database on the same recovery
timeline. [SageMaker](managed-aws.md) handles managed training and inference.

## Choose the deployment path

* **Private Studio on EC2 and Neon.** Follow the [private operator and database setup](../deploy/aws/studio/postgres.md).
  Use a private subnet and `--neon-host`.
  Follow its cutover checks before enabling the writer.
* **Standalone host with public egress.** The [first-host plan below](#what-the-plan-creates)
  needs a public IPv4 address and a route to an internet gateway. Use Session
  Manager for access. Skip this plan for private subnets.
* **Production release.** [Release Studio](#release-an-existing-studio-installation-from-github)
  updates only the instance already enrolled in the production pipeline.
  Neither installation path registers a new target with that pipeline.

## What the plan creates

| Resource | Configuration |
| --- | --- |
| Operator | One `t3.small`, CPU credits in standard mode; container capped at 1 CPU / 1 GiB |
| Root disk | 20 GiB encrypted gp3; deleted with the instance |
| Data disk | Separate 20 GiB encrypted gp3 in the subnet's AZ; retained on stack deletion |
| Secret | A generated 64-character operator token in Secrets Manager; retained |
| Database | Your existing secret holding the runtime role's Postgres URL; read at boot |
| Source and backups | Private, encrypted, versioned S3 bucket; retained |
| Network | One public IPv4 for outbound HTTPS and Postgres (TCP 5432); no inbound ports or SSH keys |
| Access | IAM-authenticated Session Manager port forwarding plus the operator token |
| Backup | Daily offline snapshot of artifact files at approximately 03:00 UTC; current S3 backups expire after 30 days, noncurrent versions after 7. Records use the database's own point-in-time recovery |

The host has no inbound web or SSH listener. Session Manager provides the
[encrypted connection to localhost](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-sessions-start.html).
The public IPv4 supplies egress for SSM, package/image downloads and AWS APIs;
this is not an air-gapped or private-egress deployment. The launcher requires an
existing active internet-gateway route and does not add a NAT gateway or change
the subnet's routes. NACLs, organizational policies and quotas can still prevent
startup and need live verification.

The instance role uses AWS's standard `AmazonSSMManagedInstanceCore` policy, plus
access to its own operator secret and the database URL secret, the exact pinned source archive, and writes to
its own backup prefix. The SSM managed policy has broader management API access;
it is not a custom least-privilege SSM policy. No Bedrock or cluster permissions
are granted. IMDSv2 is required with hop limit 1; the application also disables
EC2 credential discovery. Never mount administrator credentials into the image.

## Cost basis

At the Ohio list prices checked on 8 December 2026, the fixed base is approximately
**$22.43/month** using 730 hours: instance $15.184, both disks $3.20, IPv4 $3.65,
and one secret $0.40. This excludes S3 backups/requests, secret API requests,
data transfer, taxes and operating work. GPU and model calls are separate.
The prepare output records this dated estimate; reprice before a later launch.
It is not a billing cap or a comparison with managed inference providers.
[EC2](https://aws.amazon.com/ec2/pricing/on-demand/),
[EBS](https://aws.amazon.com/ebs/pricing/),
[IPv4](https://aws.amazon.com/vpc/pricing/),
[Secrets Manager](https://aws.amazon.com/secrets-manager/pricing/).

## Prepare, review, launch

Use AWS CLI v2 and a clean checkout of the reviewed revision. Authenticate with
the deployment profile outside Faraday; the internal platform uses `faraday-sso`.
That profile must have access to the intended account, not merely another account
in the organization. Creating the stack needs EC2, CloudFormation, S3, Secrets
Manager, role/instance-profile creation and role passing. The script never grants
human access or changes a login profile. A root identity can inspect a plan but
cannot create it.

First create the database and its roles, run `faraday db migrate --runtime-role ...`
with the owner URL, and store the runtime role's direct connection string as a
Secrets Manager secret in the same account and Region (see
[the operator database](database.md)). A secret encrypted with a customer-managed
KMS key also needs `kms:Decrypt` for the instance role, which this template does
not grant.

```sh
aws sso login --profile faraday-sso
python3 scripts/aws_operator.py prepare \
  --account YOUR_AWS_ACCOUNT --region us-east-2 --subnet YOUR_EXISTING_SUBNET \
  --tenant faraday --database-url-secret YOUR_DATABASE_URL_SECRET_ARN \
  --output .faraday/aws-launch
```

`prepare` only reads AWS. It verifies the account and subnet route, resolves and
pins the Amazon Linux AMI, packages committed source, records its hash and asks
CloudFormation to validate the exact template. It prints the plan digest and
saves `plan.json`, `template.json` and `source.tar.gz` in a private local directory.
The AWS source package contains tracked repository files; inspect it for private
content before launch. Basic credential-filename checks are not a secret scanner.

Review the account, Region, subnet, cost, IAM policies, retention and source
revision. Then use the printed digest:

```sh
python3 scripts/aws_operator.py create .faraday/aws-launch/plan.json \
  --confirm REVIEWED_PLAN_DIGEST
python3 scripts/aws_operator.py status .faraday/aws-launch/plan.json
```

Creation rechecks identity and network evidence, refuses changed artifacts and
creates only this reviewed stack. It can resume creation of the same plan. An
existing stack with a different plan, parameters or template is rejected; this
command does not update an existing installation. Partial failures retain
resources for inspection and may incur costs. Inspect CloudFormation events
before retrying; do not assume a timeout means creation failed.

When CloudFormation finishes, the launcher uploads the hashed source. The host
waits for that upload, verifies it, builds the locked operator and starts it.
`infrastructure_created_bootstrap_pending` is deliberately not a ready result.
Check the bootstrap and authenticated health before importing any real data.

## Connect and verify

Install the official [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html).
The profile needs session access to this instance and the AWS port-forwarding
document. Retrieve the `OperatorSecretArn` from the receipt into a restricted
local file or password manager; never print the token in logs, paste it into an
issue or include it in a URL.

```sh
python3 scripts/aws_operator.py connect .faraday/aws-launch/plan.json --port 8080
```

Keep the session open and visit `http://127.0.0.1:8080/studio/`. HTTP is confined to
loopback on each end of the encrypted SSM session. Connect with the operator token.
Create the synthetic workflow example and a test budget. Confirm unauthorized
API access is rejected. Through an authorized SSM shell or Run Command, check
`docker exec faraday-compute faraday host check`, restart the service, then verify
the same environment and budget through the browser. No model call is needed.

This is an operator access path. A shared public URL and enterprise user/role
management require a separate private gateway and governance work.

## Check backup and recovery

Run `/usr/local/sbin/faraday-backup` on the instance for the first backup. It stops
the operator, takes a consistent local snapshot of the artifact files, restarts the
operator and streams the archive to the private S3 backup prefix. Pair each snapshot
with a database restore point from the same stop: on Neon, note the snapshot time
and recover to it. A trap restarts the service on failure.
It needs enough free disk space for an extra copy of the data plus 256 MiB; it
refuses before stopping the operator if there is insufficient space. Successful
local snapshots are removed only after upload; failed uploads retain their local
snapshot for investigation and can consume space.

Inspect `systemctl status faraday-backup.timer`, the backup service's exit status
and S3 objects. There is no automatic failure alert in this first-host setup.
An enabled timer is not proof of a completed or recoverable backup.

For a paired PostgreSQL backup, [check it against the stopped operator](database.md#back-up-and-recover)
before changing schemas. Stop all writers. Set `BUCKET`, `KEY` and `VERSION`
to the pinned backup object and `VERIFIER_IMAGE` to a locally staged, reviewed
operator image with `--current` and the **pre-upgrade** migrations. On the
private EC2 host, run this in Bash with the authorized operator profile.
Use a one-off container with the original mount and restricted login.
Both mounts are read-only. The installed service stays stopped.

```bash
set -euo pipefail
mountpoint -q /var/lib/faraday-compute/volume
aws s3api get-object --bucket "$BUCKET" --key "$KEY" --version-id "$VERSION" \
  --checksum-mode ENABLED /dev/fd/3 3>&1 >/dev/null |
  docker run --rm -i --pull=never --read-only --no-healthcheck --cap-drop ALL \
    --security-opt no-new-privileges --tmpfs /tmp:rw,noexec,nosuid,size=64m,mode=1777 \
    --mount type=bind,src=/var/lib/faraday-compute/volume/operator,dst=/data,readonly \
    --mount type=bind,src=/etc/faraday-compute/database-url,dst=/run/database-url,readonly \
    -e AWS_EC2_METADATA_DISABLED=true -e FARADAY_DATABASE_URL_FILE=/run/database-url \
    "$VERIFIER_IMAGE" host verify-backup - --current
```

If either command fails, stop the release. The automatic backup timer normally
restarts the writer after copying, so check again with writers stopped. A match
does not prove that the database provider can restore to the recorded time.

Before admitting customer data, download one snapshot with the authorized
operator profile, extract it with Python's `tarfile` **data** extraction filter,
and restore its snapshot directory into a fresh empty volume mounted at `/data`.
Restore the database to the same time first. Use the
[host recovery procedure](hosting.md#back-up-and-recover) to validate the file
hashes, then replay the saved workflow and inspect budgets.
Record the S3 object version, snapshot time, source revision and observed result.
Reconcile later provider charges before enabling inference after an older restore.

Deleting the CloudFormation stack intentionally retains the data volume, S3
bucket and secret, and never touches the database. They continue to incur storage/secret charges. Review and
remove them separately only after the ownership and recovery decision is settled.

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

### Check operator storage

The operator image groups its locked Python environment and tools in one
layer, Studio media and the handoff binary in another, and the bytecode for
imported dependencies in a third. The build imports the CLI, API and probe
offline without starting a server. Python checks cached bytecode against the
source hash at import time. Application bytecode ships with its source in the
final layer. Editing application code should replace only that layer unless
the set of imported dependencies also changes. The first release
with this layout still needs room for a complete pull alongside the previous
image. A build with new dependencies, assets or base images can also require
more space. Keep the existing free-space and rollback checks.

When the packaging inputs change, the operator CI job builds a second image
with a source edit and freshly installed dependencies. It compares the ordered
filesystem layer digests and runs the changed code under the unprivileged
operator account. To repeat locally, start from a clean checkout of the commit
to test and run these commands from the repository root with Docker Buildx.

```bash
bash scripts/build_ci_image.sh -f deploy/operator.Dockerfile -t faraday-compute:check .
bash scripts/check_operator_layers.sh
```

Compare consecutive deployed images on the same platform to confirm reuse
on the host. Check actual free space on the Docker volume before and after
release. Summing displayed image sizes counts shared layers repeatedly.

### Check an EC2 release

* Before a database change, record the schema version and ledger totals. Verify a
  [paired file backup and database recovery point](#check-backup-and-recovery)
  with `host verify-backup --current`. Rehearse pending SQL in a rollback
  transaction. Apply it with the migration identity and verify the
  runtime login can read the upgraded schema. The release job cannot migrate data.
* Check that the immutable image matches the requested commit. The release
  workflow sends a versioned Systems Manager command to one instance. Only
  the mode and full commit SHA are inputs. The operator checks active work,
  image identity, storage mounts and database compatibility before stopping
  its current writer.
* Verify company sign-in, rejection of an anonymous API call, worker readiness
  and the running revision. Compare workspace counts, open holds and amounts to
  the pre-release snapshot. Check the next credential refresh and backup.
* If activation fails, inspect the command result and confirm which image is
  serving before retrying. Application rollback does not undo a schema change.
  Keep the previous image compatible with the migrated schema or use the
  [recovery procedure](#check-backup-and-recovery) after reconciling new writes.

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
