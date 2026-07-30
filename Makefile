.PHONY: sync lock check api worker test lint format build

sync:
	uv sync --all-extras

lock:
	uv lock

check:
	uv run siebel-parser check

api:
	uv run siebel-parser api

worker:
	uv run siebel-parser worker

test:
	uv run pytest --cov=siebel_parser_service --cov-report=term-missing

lint:
	uv run ruff check src tests
	uv run mypy src

format:
	uv run ruff format src tests
	uv run ruff check --fix src tests

build:
	uv build
