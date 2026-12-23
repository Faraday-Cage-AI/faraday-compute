# Private PostgreSQL for Studio on AWS

Use [postgres.yaml](postgres.yaml) to prepare a dedicated RDS instance for the operator.
It creates a PostgreSQL 17 primary and a standby, a subnet group, a parameter group
that requires TLS, and separate database, runtime and migration security groups.
Creating the stack leaves the current operator, data and traffic unchanged.

## Check the network before provisioning

Use the production account and region for Studio. Identify the expected VPC from
the operator deployment, independently of the database stack. Select two private
subnets in different availability zones. Run from the repository root with the
project's Python dependencies and the approved AWS identity.

```sh
python deploy/aws/studio/check_postgres.py --account "$EXPECTED_ACCOUNT" \
  --region "$REGION" --vpc "$STUDIO_VPC" --subnets "$SUBNET_A" "$SUBNET_B"
```

The check reads the caller identity, VPC DNS configuration, subnet capacity and
effective route tables, including the main table when there is no subnet override.
It rejects public IP assignment, direct internet gateway routes and inactive routes.
Review other network paths, transit routing and access controls in the intended VPC.

Review the regional [RDS price](https://aws.amazon.com/rds/postgresql/pricing/) and
available minor versions. The template fixes the instance size at `db.t4g.small`
and allocates 20 GiB of gp3 without automatic growth. Include Secrets Manager,
CPU credits, additional backup storage and transfer in the budget. Monitor free
storage before any import. An AWS budget by itself cannot enforce a spending cap.

Create a CloudFormation change set with `Vpc`, `PrivateSubnetA` and
`PrivateSubnetB`. For a new installation expect eight additions. Stop on any
replacement or deletion. Review before execution. The stack retains a snapshot on
replacement or deletion and protects the instance from deletion.

## Verify the deployed database

Wait for the standby, a fresh point-in-time recovery window and the first automated
snapshot. Repeat the command with `--stack "$STACK_NAME"`. The check also reads
CloudFormation, RDS and EC2 security groups. It never reads a password or executes
SQL. A failure during initial setup can mean AWS is still creating the standby or
the backup. Investigate pending changes before retrying.

Attach the `RuntimeClientGroup` output only to the operator's dedicated network
interface or isolated pod. Attach `MigrationClientGroup` only to the approved
migration job. Neither belongs on a shared node, GPU worker or general runner.
These groups only allow outbound TCP 5432 to the database. Inspect all other
groups attached to each client. Test access from both approved clients, and verify
that an unrelated client in the same VPC cannot open a database connection.

## Prepare the roles and rehearse

Use the RDS-managed administrator secret solely for bootstrap in the private VPC.
Create separate migration and runtime logins without superuser, database creation,
role creation, replication or row security bypass privileges. Restrict database
access to the required roles. Precreate the `faraday_runtime` group with
`NOLOGIN`. Grant the migration login schema creation on the dedicated database
and admin option on that group so it can run `faraday db migrate --runtime-role`.
The runtime login gets connect and inherits the group. Verify it cannot create
tables, create roles or assume the owner role.

Keep each connection URL in its own secret. Mount only the appropriate one with
`FARADAY_DATABASE_URL_FILE`. Require `sslmode=verify-full`, the RDS hostname
and an explicit `sslrootcert` path to the mounted
[regional CA bundle](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/UsingWithRDS.SSL.html).
Verify TLS in the session and confirm an unencrypted connection is denied.

Follow the [cutover runbook](../../../docs/database.md#cutover-runbook) for a
rehearsal with an offline copy, the final import, and recovery of both the
database and matching artifact volume. A passing infrastructure check alone
cannot confirm workspace authorization, data integrity or the ability to restore.

## Stage a private EC2 operator before switching traffic

For installations with an existing NAT gateway, use a private subnet from the
database stack. The plan attaches the stack's runtime security group to a
dedicated host with two encrypted 20 GiB gp3 volumes. The host has no public
address or inbound ports. Its other security group allows HTTPS egress. The
migration group stays separate. Account for the instance, storage, operator
secret, backups, data transfer and NAT usage separately from RDS.

From a clean checkout, review the AWS regional CA bundle and obtain the ARN
of the existing secret named `faraday/studio/postgres/runtime`. Use a new stack
name and a new output directory. The following command only reads AWS metadata
and validates the proposed template.

```sh
uv run --locked python scripts/aws_operator.py --profile "$PROFILE" prepare \
  --account "$EXPECTED_ACCOUNT" --region "$REGION" --subnet "$PRIVATE_SUBNET" \
  --studio-database-stack "$DB_STACK" --rds-ca-bundle "$REGIONAL_PEM" \
  --database-url-secret "$RUNTIME_SECRET_ARN" --tenant "$TENANT" \
  --name "$HOST_STACK" --output "$PLAN_DIRECTORY"
```

The plan pins the database stack identity, endpoint, runtime group and CA
checksum. The existing `create` command rechecks the AWS evidence and requires
the saved digest. Provisioning is billable. The machine starts with the Studio
service and backup timer **stopped**. Once Systems Manager is online, verify
the installation from the same reviewed checkout.

```sh
uv run --locked python scripts/aws_operator.py --profile "$PROFILE" verify-staged "$PLAN_DIRECTORY/plan.json" \
  --confirm "$PLAN_DIGEST"
```

Use the digest from `prepare`. The caller needs permission to send a fixed
`AWS-RunShellScript` command to the reviewed instance and read its result.
The check validates the mounted EBS volume, archive checksum and image tag.
It checks the service and backup timer before and after running the read-only
PostgreSQL check. An incomplete installation, active writer, mismatched disk
or failed TLS check stops verification. Only the current step names leave
the instance. The same database check runs at each service start.

Match the stack's `SourceCommit` and the installed image to the candidate
before relying on this check. An older image checks its own schema version.
Run the candidate's [database check](../../../docs/database.md#check-an-existing-installation)
inside the private network with the restricted runtime secret after migration.
Keep the host, TLS, backup and import checks in the release procedure.

A result of `staged` keeps `cloud_ready` false. It covers the stopped operator
only. Use the migration procedure below before routing traffic.

The secret must contain the canonical URI below, with a percent-encoded
password. Store the actual value only in Secrets Manager. Replace the hostname
and region with the stack values.

```text
postgresql://faraday_compute:PASSWORD@HOST:5432/faraday_studio?sslmode=verify-full&sslrootcert=/etc/faraday/rds/REGION-bundle.pem&connect_timeout=7
```

The host is for staging. It has no GPU provisioning permissions. Keep the old
writer authoritative until the offline backup and import steps in the cutover
runbook. Verify the paired artifacts, runtime data checksums and outstanding
holds before starting the new service. Verify private gateway authentication
and human access separately before changing traffic. Keep the backup timer
disabled until the replacement has been accepted.

## Backups after cutover

Once enabled, the private operator's backup timer requires a running service.
It stops the writer, runs [paired backup](../../../docs/database.md) with the
runtime login and the regional CA bundle, restarts the service and uploads
the archive. Stop other writers separately. Check the timer result and the
uploaded object after the first backup. A failed upload leaves a local copy.

Before relying on the archive, confirm its `postgres.restore_at` falls between
the earliest and latest times in the [RDS recovery window](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/USER_PIT.html).
The latest time can lag. Keep the database recovery window aligned with
artifact retention. Rehearse a restore on an isolated RDS instance using
`host verify-backup` and `host restore --require-postgres`. Review restored
access and outstanding holds before any writer starts.

## Check the replacement operator under concurrent reads

Run this on the AWS host with a disposable copy of the database and a private
operator container. Keep writes on the existing service. The replacement
needs a separate, synthetic-only SageMaker profile, one run slot, enabled
request accounting and a renewable workload role. Leave the normal launch
budget and Cloudflare route unchanged. The stopped host from
`verify-staged` alone cannot run this check.

Use the same revision for the operator image and the check. Mount
`deploy/aws/studio/canary_check.py` at `/canary.py` read-only. Configure
the disposable database and file copy, an operator token file, a
read-only workload role, `FARADAY_CLOUD_ONLY=1` and
`FARADAY_APPLY_ENABLED=false`. Keep ports unpublished and disable
the image's standard health check for this temporary container.

Replace the normal `faraday host run` entrypoint with this command.

```sh
python -I /canary.py --serve-read-only
```

This mode binds only to loopback. It checks the workload identity and
storage, refuses active runs, and leaves the run controller, comparison
worker, retention and email workers off. Only the four GET routes used
by the check are exposed. The normal operator still requires permission
to provision the managed backend. Never point this check at the primary
database or route production traffic here.

Set `CANARY_CONTAINER` to the running test container name on the AWS host.
Keep credentials inside the container.

```sh
docker exec "${CANARY_CONTAINER:?select a private test operator}" python -I /canary.py
```

The check verifies the workload identity, storage safeguards and matching
profile digest. Expect `read_only` to be true, the catalog to report
`available=false` and both workers to remain stopped. The response marker
distinguishes a read-only check from a broken normal service. On a separately
approved, provisioning-enabled synthetic operator the same client expects
both workers to be ready and idle instead.

Six clients exercise 360 loopback reads over at least 30 seconds, plus
opening and closing budget checks. Expect 120 authorized responses and
240 refusals with HTTP 401. Redirects, unexpected access, worker state
mismatches or changes to allowances and holds fail the check.

The latency figures cover authenticated catalog and worker reads only.
The check makes no GPU reservation. Test company sign-in, workspace
isolation, real training, inference, cleanup and provider failover separately
before enabling customer traffic.

## Verify company sign-in on the replacement

Use a dedicated Cloudflare Access application, audience and test hostname.
Keep the production DNS record and Access application unchanged. Run the check
on a **disposable** database and artifact copy with the same controls as the
read-only canary above. Startup initializes workspace membership on that copy.
The separate Access audience creates its own membership records. Recheck
production grants during the handoff.

1. Pin the reviewed operator image by digest. Compute its fingerprint offline
   on a trusted machine. Mount the same reviewed script for both commands.

```sh
PROBE="$PWD/deploy/aws/studio/sign_in.py"
RELEASE=$(docker run --rm --network none --entrypoint python \
  -v "$PROBE:/sign_in.py:ro" "${IMAGE:?select the reviewed operator digest}" \
  -I /sign_in.py --fingerprint)
```

2. On the disposable host, set `FARADAY_ACCESS_TEAM`, `FARADAY_ACCESS_AUDIENCE`,
   `FARADAY_ACCESS_EMAILS` and `FARADAY_STUDIO_ORIGIN` for the test application.
   Limit the application policy and email list to the reviewers. Preserve the
   original HTTPS host header. Use the same private container configuration
   as above, mount `sign_in.py` at `/sign_in.py` read-only and replace its normal
   entrypoint with `python -I /sign_in.py --serve`. Keep health checks off.
   Connect the test Access tunnel to port 8080 over loopback within that network
   namespace. Do not publish a port or connect the tunnel to the normal operator.

3. On the reviewer's machine, install Studio's pinned npm dependencies and
   Playwright Chromium. Set `ORIGIN` to the test HTTPS origin without a trailing
   slash and `TEAM` to the Access team slug. Use the offline digest from step 1.

```sh
node deploy/aws/studio/sign_in.cjs "${ORIGIN:?}" "${TEAM:?}" "${RELEASE:?}"
```

Sign in in the temporary browser. The command checks the Access login redirect
and anonymous API refusal before and after sign-in. The only available route
is a challenge on `GET /v1/session`. It requires company authentication, an
allowlisted identity and an active operator or admin role. It discards the
session body and returns a fresh challenge with the image's Python and Studio
file fingerprint. A shared token, viewer, cached reply, unexpected redirect or
different build fails the check. Keep only the final JSON from a successful
command. Remove the temporary route and container after the test.

This checks access and build identity. It does not exercise the production
directory, a database cutover, workload credential refresh or any model calls.
