# Start the operator on AWS

This first-host path uses one small CPU instance in an existing VPC/subnet. It
provides Studio without creating an EKS cluster. Records live in an existing
Postgres database (Neon in production); the instance keeps artifact files. Training,
model inference and customer-system connections remain separate, explicit setup.

**Current validation:** CloudFormation accepted the generated template, and
`cfn-lint` plus bootstrap syntax and launch-guard tests pass. The operator image's
authentication, crash recovery and restore pass local and Linux CI checks. An
actual EC2 bootstrap, Session Manager connection and S3 recovery have **not** been
verified yet. Template validation does not establish a running cloud service.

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
