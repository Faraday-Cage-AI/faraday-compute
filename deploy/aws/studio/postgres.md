# Private Studio on EC2 with Neon Postgres

Use a dedicated Neon project with PostgreSQL 17 or newer. Select the direct
read-write endpoint for the intended branch. Record the project, branch and
hostname independently of the secret. Check the recovery window, compute
limits and available connections against the [operator pools](../../../docs/database.md).
Keep one writer and an independent artifact volume.

## Prepare the roles and rehearse

Use database `faraday` owned by `faraday_owner`. Create `faraday_compute` as a
restricted SQL login with a generated password and no administrative memberships.
On an isolated branch, as the database owner, run
`REVOKE TEMPORARY ON DATABASE faraday FROM PUBLIC` and verify that the runtime
cannot create objects in public. Review other users before changing existing
grants. Run `faraday db migrate --runtime-role faraday_compute` with the owner
URL and `faraday db check-runtime` in a separate process with the runtime URL.
Use the [database runbook](../../../docs/database.md) for import and recovery.

For a Postgres source, rehearse a full logical restore into an empty database
before downtime. Stop all writers, take a matched artifact backup and final
owner dump, then restore with the destination owner and prepared roles.
Compare schema versions, row counts, outstanding holds and artifact checksums.
For SQLite follow the offline import and verification procedure instead.
Keep the old database and volume intact. Once the replacement accepts writes,
reconcile those writes before any rollback.

## Stage a private EC2 operator before switching traffic

Use a private subnet with existing NAT. The host allows outbound HTTPS and
TCP 5432 to public addresses. Restrict access at Neon to the NAT addresses
where available. No inbound ports are opened. Store the canonical URI below
in Secrets Manager under `faraday/studio/postgres/runtime`. Use a new host
stack name and a clean checkout. Set NEON_HOST to the direct hostname only.

```sh
uv run --locked python scripts/aws_operator.py --profile "$PROFILE" prepare \
  --account "$EXPECTED_ACCOUNT" --region "$REGION" --subnet "$PRIVATE_SUBNET" \
  --neon-host "$NEON_HOST" \
  --database-url-secret "$RUNTIME_SECRET_ARN" --tenant "$TENANT" \
  --name "$HOST_STACK" --output "$PLAN_DIRECTORY"
```

The plan pins the direct hostname and runtime secret ARN. The existing `create` command rechecks the AWS evidence and requires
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
only. Use the migration procedure above before routing traffic.

The secret must contain the canonical URI below, with a percent-encoded
password. Store the actual value only in Secrets Manager. Replace HOST with the reviewed endpoint.

```text
postgresql://faraday_compute:PASSWORD@HOST:5432/faraday?sslmode=verify-full&sslrootcert=system&connect_timeout=7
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
runtime login and system trust store, restarts the service and uploads
the archive. Stop other writers separately. Check the timer result and the
uploaded object after the first backup. A failed upload leaves a local copy.

Before relying on the archive, confirm its `postgres.restore_at` falls between
the earliest and latest times in the Neon project recovery window.
The latest time can lag. Keep the database recovery window aligned with
artifact retention. Rehearse a restore on an isolated Neon branch using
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
