# Host Faraday Compute

The CPU operator hosts Studio, datasets, evaluations, plans and accounting. GPU
training and model serving run separately. Start with one operator, one tenant,
one Postgres database for records and one persistent local block volume for
artifact files. See [the operator database](database.md). The API supports a host operator token,
configured company sign-in and scoped trace credentials. Human role separation
and retention across exported artifacts and backups remain separate work.

`deploy/operator.Dockerfile` installs the locked Harbor runtime without training extras.
Harbor runs environment checks and model comparisons inside the operator; model compute
remains at separately authorized endpoints. It does not require a second service or GPU
in the operator. Source installs need the `harbor` extra and
`FARADAY_WORKFLOW_ENGINE=harbor` to match the image. See [runtime details](harbor.md).
`faraday host run` requires a mounted data directory and a migrated database. It
holds an exclusive process lock on the directory and checks that writes can be
flushed before serving. The container runs as
uid/gid 10000, with a read-only root filesystem, no Linux capabilities and bounded
memory/CPU in Compose. HTTP access logs are off to avoid retaining query strings.
All operational routes, including `/healthz`, require authentication. Studio's
static files and the API schema remain public; put the whole service behind a
private TLS gateway before remote access.

## Start on a host

On an encrypted Linux host with Docker Compose, generate a dedicated token file
and a database password outside the checkout. These commands do not print them:

```sh
sudo install -d -m 700 /etc/faraday-compute
cd /etc/faraday-compute
sudo sh -c 'umask 077; openssl rand -hex 32 > operator-token'
sudo sh -c 'umask 077; openssl rand -hex 24 > database-password'
sudo sh -c 'umask 077; printf "postgresql://faraday:%s@postgres:5432/faraday\n" \
  "$(cat database-password)" > database-url'
sudo chown 10000:10000 operator-token database-url
sudo chmod 400 operator-token database-url database-password
cd -
export FARADAY_TOKEN_FILE=/etc/faraday-compute/operator-token
export FARADAY_DATABASE_PASSWORD_FILE=/etc/faraday-compute/database-password
export FARADAY_DATABASE_URL_FILE=/etc/faraday-compute/database-url
export FARADAY_TENANT=faraday
FARADAY_ENV=FARADAY_TOKEN_FILE,FARADAY_DATABASE_PASSWORD_FILE,FARADAY_DATABASE_URL_FILE,FARADAY_TENANT
sudo --preserve-env=$FARADAY_ENV docker compose -f deploy/compose.yaml up --build -d
sudo --preserve-env=$FARADAY_ENV \
  docker compose -f deploy/compose.yaml exec operator faraday host check
```

Compose starts Postgres, runs `faraday db migrate` once, then starts the operator.
Postgres has no published port; only this project's containers reach it. To use
Neon or another managed database instead, put its direct connection string in the
`database-url` file and remove the `postgres` service and its dependency.

Keep the token in your password manager and enter it in Studio's connection form.
Do not pass it in a URL or commit it. `FARADAY_API_TOKEN_FILE` reads an explicitly
mounted secret; setting both it and `FARADAY_API_TOKEN` is an error. To rotate,
replace the secret file and recreate the container. Existing tabs must reconnect.
The health probe reads the secret internally; it prints only `ready`.

Compose creates persistent `operator-data` (files) and `database-data` (records)
volumes and publishes `127.0.0.1:8080` only. A same-host private TLS proxy or an
authenticated tunnel can reach it. **Do not use `docker compose down -v`**: that
deletes both volumes.
The named volume lives on the host disk; use encrypted EBS for AWS and back it up
off-host. A container restart does not protect against losing the host volume.

Compose allows 360 seconds for shutdown. On SIGTERM the server stops accepting
connections and gives in-flight requests up to 200 seconds before worker cleanup.
For a controlled handover, run `python -m faraday_compute.operator_drain` inside
the container before stopping it. This authenticated hook rejects new writes
without reserving budget, fails readiness and leaves liveness responsive. Restart
clears the drain flag. Interrupted requests with an unknown provider outcome keep
their holds; never retry automatically on the assumption that disconnection means
no charge. See the [release and shutdown checks](porter-hosting.md#finish-requests-during-a-release).

Apply remains disabled. No cloud credentials, model API key, Kubernetes context
or customer data are included in the image. This image does not install `kubectl`;
adding cluster execution requires a separately reviewed operator image and role.
Provider configuration is an explicit later step, with inference budget admission
and AWS IAM/private-route checks. Mounting host credentials is not required for
data preparation or synthetic environment verification.

## Back up and recover

The running API automatically clears expired trace content. Inspect **Trace inbox
→ Retention** or `GET /v1/traces/retention` for worker health and the last completed
check. Cleanup resumes at startup and cannot operate while the host is stopped.
This is logical inbox cleanup; database/WAL remnants, exported files and backups
have separate lifecycles. See [retention behavior](trace-inbox.md#retention-and-withdrawal-boundaries).

A backup has two parts taken at the same stop: the database and the artifact
files. Back up the database as described in [the operator database](database.md#back-up-and-recover):
a Neon restore point, or `pg_dump` for self-hosted Postgres, including the
bundled Compose database.

Stop the operator and every CLI writer first. File backup is deliberately offline:
it is refused while `faraday host run` owns the volume. The lock does not prevent
an independently invoked data CLI from writing, so all writers must be stopped.

`faraday host backup /backups/snapshot` copies all artifact files with a SHA-256
inventory and its original absolute data path. It contains private data: use
encrypted backup storage and restricted access. The manifest detects changed
files; it is not a digital signature against a malicious backup owner.

For example, with the bundled database and a host backup directory owned by
uid/gid 10000, stop the operator, dump the database and copy the files before
restarting:

```sh
sudo install -d -o 10000 -g 10000 -m 700 /var/backups/faraday-compute
sudo --preserve-env=$FARADAY_ENV docker compose -f deploy/compose.yaml stop operator
sudo --preserve-env=$FARADAY_ENV docker compose -f deploy/compose.yaml exec -T postgres \
  pg_dump -U faraday --format=custom faraday \
  | sudo dd of=/var/backups/faraday-compute/before-upgrade.dump status=none
sudo --preserve-env=$FARADAY_ENV docker compose -f deploy/compose.yaml run --rm \
  --no-deps -v /var/backups/faraday-compute:/backups \
  operator host backup /backups/before-upgrade
sudo --preserve-env=$FARADAY_ENV docker compose -f deploy/compose.yaml start operator
```

Use a new snapshot directory each time. Copy the verified snapshot to approved,
encrypted off-host storage. Automated scheduling and off-host replication must
be configured and observed on the chosen host; this command does not provide them.

Recovery requires a **fresh empty volume** mounted at the same path (`/data`).
Fresh ext4 volumes may contain an empty `lost+found` directory. Restore leaves
that filesystem directory intact. A nonempty directory, symlink, or file by that
name still counts as existing data and blocks restore.

Restore the database from the same stop first (`pg_restore` into an empty
database, or a Neon branch at that time), then run `faraday db migrate`. Mount the
snapshot parent read-only at `/backups`, then run the image with
`host restore /backups/before-upgrade`. It validates file hashes and paths before
copying, refuses existing files, and leaves a startup-blocking marker if copying
is interrupted. Start `host run`, reconnect, verify the retained
workflow and budget and inspect the audit history before using real data. Keep the
original volume until the restored host has been accepted. Point-in-time recovery
does not recreate later budget charges: reconcile provider billing before allowing
inference after restoring an older snapshot.

## AWS and Cloudflare

The [AWS first-host launcher](aws-hosting.md) prepares a reviewed CloudFormation
plan for an existing VPC, encrypted disks, private access and S3 backups. Its
template and launch guards are verified; the real cloud bootstrap remains to be qualified.

For AWS, use a small CPU host with encrypted EBS in the selected Region, no public
application ingress, and a private TLS gateway. The full cost includes compute,
storage, backup, networking and any gateway, separately from GPU/model costs.
Compose's 1 CPU / 1 GiB limits are operator limits, not a cloud billing cap.

For an existing Kubernetes cluster, use one replica, a local block-backed
ReadWriteOnce volume for artifact files and a `Recreate` rollout strategy. Records
live in Postgres, so losing the volume no longer loses budgets or history, but
files on it are still single-writer. Mount the whole data root at `/data`, set
fsGroup 10000 and mount the token and database URL read-only. Use the exec readiness
probe `python -m faraday_compute.health_probe`, add `--live` for liveness, and apply
the pre-stop hook and 360-second termination grace from the Porter template.
Never run concurrent replicas: background workers still assume one operator.
Never place the data volume on an object-storage FUSE/NFS mount. Maintain retention on the volume and test its
restore procedure before customer data is admitted.

The [Porter deployment guide](porter-hosting.md) reuses an existing cluster and
registry, with staged rollout, explicit exec probes and no public ingress.

Cloudflare can provide private access/TLS, but its Workers runtime cannot directly
host this Python/filesystem operator. Records now live in Postgres, but Cloudflare
Container disk is ephemeral by default and artifact files still need a durable
volume. Moving the operator there needs a durable file storage adapter first. [Cloudflare's storage documentation](https://developers.cloudflare.com/containers/faq/#is-disk-persistent-what-happens-to-my-disk-when-my-container-sleeps).

## Repeat the deployment checks

```sh
docker build -f deploy/operator.Dockerfile -t faraday-compute:check .
python3 scripts/operator_smoke.py faraday-compute:check
```

The smoke check uses disposable synthetic volumes and a throwaway Postgres
container on a private Docker network. It tests authentication, static Studio
delivery, environment creation/replay, saved budget retention, rejection of an
ephemeral filesystem, a missing database and a second operator, SIGKILL/recreation,
and artifact restore onto a fresh volume. It removes only its own randomly named
test containers, network and volumes.
CI runs the same checks on Linux. These checks do not certify a cloud deployment,
customer-data handling, provider quality, GPU training or live inference.
