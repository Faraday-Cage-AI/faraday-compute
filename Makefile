.PHONY: setup check test demo serve

setup:
	uv sync --locked --dev
	npm ci --prefix packages/telemetry-node --ignore-scripts

check:
	uv run ruff check .
	uv run ruff format --check .
	npm test --prefix packages/telemetry-node
	npm run typecheck --prefix packages/telemetry-node
	uv run pytest -q

test:
	uv run pytest -q

demo:
	uv run faraday learn demo .faraday/learning-demo

serve:
	uv run faraday serve
