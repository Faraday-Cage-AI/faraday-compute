.PHONY: setup check test demo serve studio studio-dev db

setup:
	uv sync --locked --dev
	npm ci --prefix packages/telemetry-node --ignore-scripts
	npm ci --prefix packages/studio --ignore-scripts

check:
	uv run ruff check .
	uv run ruff format --check .
	npm test --prefix packages/telemetry-node
	npm run typecheck --prefix packages/telemetry-node
	npm run check --prefix packages/studio
	npm run lint --prefix packages/studio
	npm run test:unit --prefix packages/studio
	npm run build --prefix packages/studio
	uv run pytest -q -n auto

test: studio
	uv run pytest -q -n auto

db:
	uv run faraday db migrate

demo: db
	uv run faraday learn demo .faraday/learning-demo

serve: studio db
	uv run faraday serve

studio:
	npm run build --prefix packages/studio

# Vite dev server with hot reload; run the API separately (`make serve`) on port 8080.
studio-dev:
	npm run dev --prefix packages/studio
