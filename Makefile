.PHONY: install format lint build test e2e

install:
	uv run --frozen python -m tools.tasks install

format:
	uv run --frozen python -m tools.tasks format

lint:
	uv run --frozen python -m tools.tasks lint

build:
	uv run --frozen python -m tools.tasks build

test:
	uv run --frozen python -m tools.tasks test

e2e:
	uv run --frozen python -m tools.tasks e2e
