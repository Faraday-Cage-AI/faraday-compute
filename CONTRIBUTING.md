# Contributing

Start with a narrow workflow or reproducible failure. Keep customer data and credentials out of
issues, tests, commits and logs. Use synthetic fixtures. Preserve the distinction between planned,
submitted, observed ready, evaluation passed, release eligible, and production traffic changed.

Use Python 3.12 and Node.js 22.17+ (for building and testing Studio, and for executing its
generated SDK examples in the HTTP integration checks). CI runs Node.js 24 only, so 22.17 is
the declared minimum rather than a tested one. Durable trace outbox checks use a POSIX
local filesystem.

The tests need Postgres 17 or newer. `FARADAY_TEST_DATABASE_URL` points at a role that can create
databases; each test gets a disposable copy of a migrated template, and pytest refuses to start
without it. For example:

```bash
docker run -d --name faraday-test-db -p 127.0.0.1:5432:5432 \
  -e POSTGRES_PASSWORD=postgres postgres:17
export FARADAY_TEST_DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:5432/postgres
```

`uv run faraday serve`, the demos and the Studio end-to-end tests use `FARADAY_DATABASE_URL`
instead; run `make db` once to migrate it. See [the operator database](docs/database.md).

`make check` and `make test` run pytest in parallel (`-n auto`). Each worker copies its own
template database, so the server needs a few connections per CPU. Tests marked `benchmark` cover
the competitive benchmark study code; skip them with `uv run pytest -n auto -m "not benchmark"`.

```bash
uv sync --locked --dev
npm ci --prefix packages/telemetry-node --ignore-scripts
npm ci --prefix packages/studio --ignore-scripts
make check
uv build
```

Studio's source is in `packages/studio` (SvelteKit, Svelte 5, TypeScript, Tailwind CSS and
shadcn-svelte). `make studio` builds it into `src/faraday_compute/studio/`, which git ignores.
`make check` builds it too, and `uv build` fails without that build. For hot reload, run
`uv run faraday serve` and, in a second terminal, `make studio-dev`; the Vite server proxies `/v1`,
`/openapi.json` and `/docs` to port 8080 (`FARADAY_STUDIO_API` overrides the target). From
`packages/studio`:

```bash
npm run check                    # svelte-kit sync and svelte-check
npm run lint                     # Prettier and ESLint
npm run test:unit                # Vitest in Node
npx playwright install chromium  # once, for the next two commands
npm run test:component           # Vitest browser mode
npm run test:e2e                 # builds Studio, then Playwright at desktop and 390 px widths
```

The end-to-end tests start `faraday serve` on port 18765 (`FARADAY_E2E_PORT`) with a random token
and a temporary data directory.

For training changes, also run `uv run --extra training pytest tests/test_data_training.py -q`.
Tests should cover data leakage, scoring, approval/integrity, tenant boundaries, network policy,
idempotency or failure recovery where the change affects those behaviors. Do not add a provider
or algorithm claiming validation without documenting the environment and actual run evidence.

Keep training backends replaceable and use upstream libraries. Update `uv.lock` with dependency
changes. A new cloud apply operation must require an explicit target and leave an audit record.
Release descriptions should identify whether checks were local, synthetic, CPU, GPU or live cloud.
