# Go operator

Run `go run ./cmd/operator` or `go test -race ./...` from this directory.
Build with `docker build -t faraday-operator .`. The server currently exposes
only probes. The Python operator still serves production traffic.

- `PORT` defaults to 8080 and must be between 1 and 65535.
- `FARADAY_DRAIN_DELAY` defaults to `5s` and can be zero.
- `FARADAY_SHUTDOWN_TIMEOUT` defaults to `30s` and must be positive.

On SIGTERM or SIGINT, readiness (`/healthz`, `/readyz`) and new work return
503 while `/livez` stays healthy. After the drain delay the listener closes
and active requests have up to the shutdown timeout to finish. Allow more
than the sum of both durations before forcing termination.

Each request gets a fresh `X-Faraday-Request-ID`. Match it to `request_id`
in the JSON logs on stdout.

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
