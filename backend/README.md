# Go operator

Run `go run ./cmd/operator` or `go test -race ./...` from this directory.
Build with `docker build -t faraday-operator .`. The server exposes probes,
sessions, workspace administration, trace ingestion (`POST /v1/traces`,
`POST /v1/trace-outcomes`), trace list and detail, and trace and inference
credential management. The Python operator still serves production traffic.

- `PORT` defaults to 8080 and must be between 1 and 65535.
- `FARADAY_DRAIN_DELAY` defaults to `5s` and can be zero.
- `FARADAY_SHUTDOWN_TIMEOUT` defaults to `30s` and must be positive.

On SIGTERM or SIGINT, readiness (`/healthz`, `/readyz`) and new work return
503 while `/livez` stays healthy. After the drain delay the listener closes
and active requests have up to the shutdown timeout to finish. Allow more
than the sum of both durations before forcing termination.

Each request gets a fresh `X-Faraday-Request-ID`. Match it to `request_id`
in the JSON logs on stdout.

Set `FARADAY_API_TOKEN` or `FARADAY_API_TOKEN_FILE` (at least 32 characters)
when using a database. Configured servers authenticate `/healthz` and
`/livez`. The Go readiness probe `/readyz` stays public. Set `FARADAY_TENANT`
to match the Python installation (default `demo`). For company sign-in, set
`FARADAY_ACCESS_TEAM`, `FARADAY_ACCESS_AUDIENCE`, `FARADAY_ACCESS_EMAILS` and
`FARADAY_STUDIO_ORIGIN` together. Startup initializes the home directory and configured administrators
without restoring removed memberships. Manage workspaces and invitations at
`/v1/workspaces`. Unprefixed credential routes use `FARADAY_DATABASE_SCHEMA`
(default `home`). Named workspace requests use `/w/ws-<id>/v1/...` and resolve
their schema independently through the directory.

Issue, list, inspect and revoke credentials at `/v1/trace-credentials` and
`/v1/inference/credentials`. Issuance returns a bearer secret once. Reusing the
request ID returns 409. Home-only chat grants at `/v1/inference/credentials/members`
bind to company identity and never return a secret.


Authorization runs before dispatch. When adding handlers, check their own
resource permissions and recheck grants in the transaction that consumes
capacity. Model dispatch still runs in Python.

For SDK and Studio testing, route `POST /v1/traces`, `POST /v1/trace-outcomes`,
authenticated `GET /v1/traces` and `GET /v1/traces/{uuid}` to Go. Go reproduces
Python's stored trace body byte for byte (ASCII-escaped `json.dumps`), its digests,
redaction, 413/422/409/429 responses and credential accounting; a retry that
replays a stored record returns the original receipt without charging the
credential again. Go has no startup writer for the trace owner table, so it
claims `trace_owner` on the first write and rejects a different tenant.
Known deviations: JSON strings holding lone surrogates and non-finite numbers
are rejected, and Unicode word boundaries in redaction follow Go's tables. Keep the other Studio reads, including
`/v1/traces/retention`, on Python against the same database. Both trace
reads run retention cleanup under the workspace writer lock.

When configured with `FARADAY_DATABASE_URL` or `FARADAY_DATABASE_URL_FILE`,
the operator checks migration versions and review cleanup triggers before
listening. With neither set, it can still serve probes. Use the existing
`faraday db migrate` owner command for upgrades. Keep
`internal/database/ready.sql` in sync with the Python migrations and
`review_cleanup_ready`. See [database setup](../docs/database.md).

Use `DB.Read` and `DB.Write` with an authorized schema name. Writes acquire
the same transaction lock as Python before the callback runs. Keep all
queries inside that callback. The pool defaults to 10 connections and accepts
`FARADAY_DATABASE_POOL_SIZE`.

For the upgrade and concurrency test, activate the repository Python
environment and set `FARADAY_TEST_DATABASE_URL` to a disposable PostgreSQL 17
instance before running `go test -race ./...` here. The fixture creates and
drops a database and the Python migrator can create a cluster-wide group role.

## Python–Go contract tests

From the repository root, with Go, uv and a disposable Postgres admin connection
that can create databases, run the same check as the go-operator CI job:

```sh
FARADAY_TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/postgres \
  uv run --locked --dev pytest -q tests/operator_contract.py
```

Use a numeric host so the Python fixture does not append libpq's hostaddr
option to the Go connection string. The explicit filename keeps Go optional
for the normal Python suite.

Each side gets a separate copy of the migrated database and a seeded artifact
directory. The driver sends the same authenticated request to FastAPI and the
Go handler on loopback. It compares status, repeated headers, parsed JSON
(including errors) or raw bytes, and the rows and files added or removed
during each request. Rows retain duplicate counts. Files use relative paths
and SHA-256. Startup writes, sequences and filesystem metadata are outside
the comparison. For self-inspection and revocation, the driver checks generated timestamps
against the request interval before comparing the other fields exactly.

Date and Server vary by transport. Content-Length can differ with JSON
whitespace. Go generates a request ID, checked separately as 32 lowercase
hex digits. Only the draining health probe gets two extra Go headers, checked
for exact values before comparison (Retry-After 5 and X-Faraday-Request-Accepted
false).

Coverage includes probes, operator sessions, signed company assertions,
origin and role checks, scoped access, wrong workspaces and revocation.
Trace cases cover pagination, integrity failures, provenance, outcome and export
lineage, expiration, and workspace isolation. Ingestion cases send the same
requests to both servers and compare responses, stored rows and credential
counters: retries, duplicate IDs, conflicts, scoped credentials, concurrent
replays, a field-by-field fuzz of malformed values, and the real Python
`TraceClient` and Node `FaradaySpanExporter` through a proxy that injects 503s,
lost replies and dropped connections. The driver verifies that denials leave storage unchanged and repeated
revocation creates no duplicate audit event.
