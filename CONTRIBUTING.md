# Contributing

Start with a narrow workflow or reproducible failure. Keep customer data and credentials out of
issues, tests, commits and logs. Use synthetic fixtures. Preserve the distinction between planned,
submitted, observed ready, evaluation passed, release eligible, and production traffic changed.

Use Python 3.11+ and Node.js 22.15+ (for executing Studio's generated SDK examples in the
HTTP integration checks). Durable trace outbox checks use a POSIX local filesystem.

```bash
uv sync --locked --dev
npm ci --prefix packages/telemetry-node --ignore-scripts
make check
uv build
```

For training changes, also run `uv run --extra training pytest tests/test_data_training.py -q`.
Tests should cover data leakage, scoring, approval/integrity, tenant boundaries, network policy,
idempotency or failure recovery where the change affects those behaviors. Do not add a provider
or algorithm claiming validation without documenting the environment and actual run evidence.

Keep training backends replaceable and use upstream libraries. Update `uv.lock` with dependency
changes. A new cloud apply operation must require an explicit target and leave an audit record.
Release descriptions should identify whether checks were local, synthetic, CPU, GPU or live cloud.
