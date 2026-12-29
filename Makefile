.PHONY: install format lint test e2e

install:
	uv run --frozen python -m tools.tasks install

format:
	uv run --frozen python -m tools.tasks format

lint:
	uv run --frozen python -m tools.tasks lint

test:
	uv run --frozen python -m tools.tasks test

e2e:
	uv run --frozen python -m tools.tasks e2e $(CHECK)
