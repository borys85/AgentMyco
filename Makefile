.PHONY: install dev migrate revision seed seed-reset test lint format scenario serve clean

install:
	pip install -e .

dev:
	pip install -e ".[dev]"
	pre-commit install

migrate:
	python scripts/migrate.py upgrade head

revision:
	@test -n "$(m)" || (echo "usage: make revision m='add table x'" && exit 1)
	python scripts/migrate.py revision -m "$(m)"

seed:
	python scripts/seed.py

seed-reset:
	python scripts/seed.py --reset

test:
	pytest -q

cov:
	pytest --cov=agentmyco --cov-report=term-missing

lint:
	ruff check .
	black --check .

format:
	black .
	ruff check . --fix

scenario:
	PYTHONPATH=src python scripts/scenario_demo.py

serve:
	uvicorn agentmyco.main:app --reload

up:
	docker compose up api

up-full:
	docker compose --profile full up

clean:
	rm -rf .pytest_cache .ruff_cache .coverage agentmyco.db scenario_demo.db
	find . -type d -name __pycache__ -exec rm -rf {} +
