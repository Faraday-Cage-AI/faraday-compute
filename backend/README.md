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
