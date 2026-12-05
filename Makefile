.PHONY: setup check test demo serve

setup:
	uv sync --locked --dev

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run pytest -q

test:
	uv run pytest -q

demo:
	uv run faraday plan examples/evaluation.yaml

serve:
	uv run faraday serve
