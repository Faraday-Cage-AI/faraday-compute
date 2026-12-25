# Operator database

The operator keeps its records in Postgres: workspaces, datasets and drafts
metadata, plans, budgets, inference requests, traces, credentials and audit
events. Artifact files (uploaded data, exported datasets, reports, model
outputs) stay in `FARADAY_DATA_DIR`. A complete backup needs both.

Use PostgreSQL 17 as in CI, including for local development and tests.
Before making changes the installer checks for the built-in
`pg_input_is_valid(text,text)` used by the first workspace migration.
Only the client-side trace SDK outbox (`outbox.sqlite3`) still uses SQLite,
because it runs inside customer services.

## Layout

| Schema | Holds |
| --- | --- |
| `control` | Installation-wide tables: workspaces, membership, workspace events, test billing accounts, budget email preferences and migration history |
| `home` | The default workspace's records |
| `ws_<16 hex>` | One schema per additional workspace, created when the workspace is created |
| `tmp_<16 hex>` | Scratch workspaces for demos and dataset checks. A process empties and reuses up to two for checks and drops them when it exits |

Each request opens a connection with `search_path` set to one workspace schema,
so one workspace's queries cannot read another's tables by accident. Writes take
a transaction-scoped advisory lock per schema, which gives the same one-writer
ordering the SQLite version had.

## Configure

Set one of:

- `FARADAY_DATABASE_URL`: a `postgresql://` connection string.
- `FARADAY_DATABASE_URL_FILE`: a file containing it. Use this for mounted secrets;
  setting both is an error.

`FARADAY_DATABASE_SCHEMA` selects the workspace schema for CLI commands (default
`home`). `FARADAY_DATABASE_POOL_SIZE` (default 10) bounds connections per process,
and `FARADAY_DATABASE_LOCK_POOL_SIZE` (default 32) bounds the extra sessions that
hold long-running runner locks.

On Neon, use the **direct** endpoint with `sslmode=verify-full&sslrootcert=system` (libpq 17+). The operator refuses
a `-pooler` host: transaction pooling does not keep a session's `search_path`,
which would break workspace isolation.

For local development:

```sh
docker run -d --name faraday-postgres -p 127.0.0.1:5432:5432 \
  -e POSTGRES_HOST_AUTH_METHOD=trust postgres:17
export FARADAY_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres
make db
```

Tests need `FARADAY_TEST_DATABASE_URL`, a connection that may create databases.
Each test gets its own database copied from a migrated template.

For a private AWS deployment, see the [Neon staging and verification steps](../deploy/aws/studio/postgres.md).

## Migrate

Use a direct owner connection and keep writers stopped through the upgrade.
First rehearse against an isolated copy of the installation with the same roles.

```sh
faraday db migrate --rehearse --runtime-role faraday_compute
```

Rehearsal executes the release SQL and grants in a transaction, checks every
registered workspace and rolls back even on success. The output counts the
control migrations and workspaces that would change. Rehearsal takes real
database locks. Keep external calls, explicit transaction control and changes
to existing sequences out of migration SQL. PostgreSQL cannot roll back all
such effects. Verify the backup and recovery window before applying changes.

```sh
faraday db migrate --runtime-role faraday_compute
```

The installer applies numbered files from
`src/faraday_compute/migrations/{control,workspace}/` in one transaction.
The SQL catalog, schema versions, role grants and workspace upgrades commit
together. A failed workspace rolls the whole transaction back. Registration
waits while the installer enumerates and upgrades workspaces. A lock wait
over ten seconds aborts the transaction. Rehearsal exits immediately if
another installer owns the migration lock. Investigate active writers before
retrying. If the connection fails during commit, confirm the installed
versions before retrying.

The installer refuses unknown versions and edits to previously registered
workspace SQL. After upgrading, switch to the runtime login and run
`faraday db check-runtime`. An older application can reject the new schema
even when the migration only adds tables. Rehearse the recovery path too.

The server checks the control version and required workspace migrations at
startup. It checks home and every named workspace, including when the release
only changes workspace tables. An interrupted upgrade stops startup with
`Run faraday db migrate first`. Rerun the migration with the owner role
before starting the new release. The server never applies migrations itself.

## Roles

Use two roles in production:

| Role | Used by | Can |
| --- | --- | --- |
| Owner (for example `neondb_owner`) | `faraday db migrate`, `faraday db import-sqlite` | Create and change schemas |
| Runtime login (for example `faraday_compute`) | The operator, workers and CLI | Read and write rows only |

`faraday db migrate --runtime-role faraday_compute` grants the runtime login
membership in the `faraday_runtime` group role. That role can read and write
rows (including the `control` billing tables), call
`control.provision_workspace` to create a new workspace schema, and
call `control.reset_scratch` and `control.drop_scratch`, which empty or drop only
`tmp_` schemas. It cannot create
tables, alter schemas or drop workspaces. Create the login role itself (with a
generated password) in the Neon console or with `CREATE ROLE ... LOGIN`.

## Check an existing installation

After migrating, use the candidate release with the restricted runtime login
in `FARADAY_DATABASE_URL_FILE`. Run `faraday db check-runtime` before
opening traffic. The check runs a read-only transaction on the primary. It
checks migrations and runtime permissions, compares daily totals with inference
receipts, and checks for reviews linked to withdrawn or redacted traces. It
prints only counts of workspaces and migrations. Allow time to scan reviews and
receipts. A timeout or any failure means verification is incomplete.

Studio also checks review triggers, workspace bindings and deletion privileges
when it opens its database pool. If a check fails, keep the candidate stopped.
Check the release revision, grants and backup. Re-enabling a trigger cannot
erase votes and suggested replies left over from earlier withdrawals. Verify
the affected records in the restricted environment and repeat the check after
repair. A pass still requires the separate source comparison for SQLite imports
and a paired restore test for backups.

## Back up and recover

**Neon.** Point-in-time recovery is built in, within the project's history
retention window. To recover, create a branch at the chosen time, run
`faraday db migrate` against it if the release is newer, point a stopped
operator at the branch's direct endpoint and verify records before switching
traffic. Restoring the main branch in place (Neon's restore with a backup
branch) keeps the pre-restore state as a branch for comparison.

**Self-hosted Postgres.** Take logical backups with
`pg_dump --format=custom --no-owner` from the owner role and restore into an
empty database with `pg_restore --single-transaction --no-owner`, then rerun
`faraday db migrate --runtime-role ...` to restore grants. Use WAL archiving
(for example pgBackRest) when you need point-in-time recovery. When restoring to
another cluster, prepare the same restricted roles first. Keep access controls
in the dump, including the restrictions on the workspace provisioning functions.

**Artifact files.** `faraday host backup` copies `FARADAY_DATA_DIR` while the
operator is stopped (see [hosting](hosting.md#back-up-and-recover)). Take it at
the same stop as a database restore point, and record both together. Restoring
records without their files, or files without their records, leaves references
to missing artifacts.

For a PostgreSQL operator with point-in-time recovery, use the restricted
runtime connection and stop **every** writer. Keep the operator stopped until
the backup finishes.

```sh
faraday host backup /backups/stopped-operator --pair-postgres
```

The v2 manifest records a whole UTC second from the database clock and a
digest of application records in control and registered workspace tables.
The backup reads those tables twice and checks the artifact copy. Allow
time for two full scans. It fails on changes between the checks. This is
a consistency check. Keep the original archive protected against replacement,
and retain a separate database backup covering the recorded time.

Before a migration, keep every writer stopped and check that the backup still
covers the original volume and database. Run this with the **pre-migration**
schema and the restricted runtime login. An ordinary restore check can pass
even when someone added an artifact to the original volume after the backup.

```sh
faraday host verify-backup /backups/stopped-operator --current
```

This takes the existing operator lock on the original mount and reads
the database and files twice. It compares content hashes, including changes
that preserve row and file counts. On a mismatch, stop the release and take
a new paired backup. Keep writers stopped through the migration. A successful
check covers the observed state only. Verify the database provider's recovery
window separately and rehearse recovery on an isolated instance.

Both verification modes also accept an absolute path to the operator's
single-directory `.tar.gz` archive or `-` on stdin. The reader streams regular
files without extracting them and rejects links, repeated paths and incomplete
archives. The archive limits are 100,000 entries and a 16 MiB manifest. Use the
directory check for larger backups. Restore still requires an extracted directory.

Recover the database separately into an isolated instance at
`postgres.restore_at`. Configure the runtime connection for the recovered
instance. With all writers still stopped, check the extracted backup and
restore into an empty directory at the original absolute path.

```sh
faraday host verify-backup /backups/stopped-operator
faraday host restore /backups/stopped-operator --require-postgres
```

A failed check after copying leaves `.restore-in-progress` in place to block
startup. Investigate the mismatch and retry with a clean destination. For a
legacy v1 file backup, follow the original manual procedure without the flag
and verify the matching database independently. Paired backups always check
the database on restore.

Restoring any older state can bring back revoked credentials, withdrawn traces
and released budget holds. Reapply revocations and reconcile provider billing
before accepting traffic. See [application access](application-access.md).

## Move an existing SQLite installation

Releases before this change stored records in `state.sqlite3` and
`workspaces/ws-*/state.sqlite3` inside `FARADAY_DATA_DIR`.
`faraday db import-sqlite` copies them into Postgres:

- It opens each SQLite file read-only and runs its integrity check first.
- It requires a migrated database whose target tables are empty.
- It copies every row in one transaction, keeping row identities, and moves
  installation tables (workspaces, membership, workspace events, test billing
  records and budget email preferences, including delivered thresholds and
  pending handoffs) to `control`.
- It skips the SQLite daily inference totals and rebuilds them from the copied
  receipts.
- It compares the row count and a SHA-256 checksum of every table against the
  source, and rolls back on any difference.
- For files that predate the comparison provenance or dataset history indexes,
  it rebuilds those indexes from the saved reports and environment manifests.
  Run it with the operator's `FARADAY_TENANT` (or pass `--tenant`) so the home
  workspace's manifests are found.

### Check the source before import

Run `faraday db check-sqlite --data-dir <data dir>` on the offline backup.
It needs no Postgres connection. It checks SQLite integrity and reports counts of
state files, tables and outstanding compute holds. Compare open holds with the
restored operator before allowing new jobs. Two stages of one job can have
separate holds. The import rebuilds daily totals, so table counts can differ.

Both commands reject shared state files, linked workspace paths and workspace
files missing from the home registry. Registered workspaces that never created
a state file still receive an empty schema. Each file is read in one transaction.
A concurrent SQLite commit detected during that read aborts the import. Stop
all writers before taking the final backup, since a transaction on one file
cannot freeze changes to another workspace or to artifacts.

### Cutover runbook

1. **Prepare.** Create the database and roles. Run
   `faraday db migrate --runtime-role <runtime login>` with the owner URL.
   Deploy nothing yet.
2. **Rehearse.** Copy a recent offline host backup to a scratch machine, import
   it into a throwaway database or Neon branch, start an operator against it and
   check Studio, budgets and inference history. Delete the rehearsal database.
3. **Drain.** Run `python -m faraday_compute.operator_drain`, wait for
   in-flight requests, then stop the operator and every CLI writer.
4. **Back up.** Take `faraday host backup` of the stopped data directory. This is
   the rollback point.
5. **Import and verify.** Point `FARADAY_DATABASE_URL_FILE` at the owner secret
   and run `faraday db import-sqlite --data-dir <data dir>`. With writers still
   stopped, switch the secret to the **runtime login** and run
   `faraday db verify-import --data-dir <same data dir>`. Use a clean process
   with no owner credentials. The command reads one read-only Postgres snapshot,
   checks the primary, runtime grants and accounting triggers, compares the
   copied tables with SQLite, and checks daily totals against receipts. Compare
   `open_compute_holds` with `check-sqlite`. Stop on any error or mismatch.
   This is a pre-write check. It cannot compare the original backup to a
   database that has since accepted new records. Check artifact files separately.
6. **Switch.** Start the new release with the runtime role's URL. Verify
   authenticated health, workspaces, budgets, pending inference requests and
   recent audit events. Then reopen traffic.
7. **Retire.** Keep the SQLite files read-only and unchanged until the new
   installation has been accepted. The new release ignores them. Remove them
   only after the rollback window ends.

### Roll back

Before step 6 reopens traffic, rolling back means starting the previous release
on the untouched data directory. After traffic resumes on Postgres, new records
exist only there. Rolling back then means losing them, so prefer a fix-forward
release. If you must roll back, stop the operator, restore the step 4 backup to
a fresh volume, start the previous release and reconcile everything recorded
since the cutover (budgets, inference requests, credential changes) by hand.
