.PHONY: setup start test lint check

setup:
	uv sync --all-extras

start:
	uv run uvicorn incident_agent.http:app --host $${HOST:-0.0.0.0} --port $${PORT:-8080}

test:
	uv run pytest

lint:
	uv run ruff check .
	uv run ruff format --check .

check: lint test
