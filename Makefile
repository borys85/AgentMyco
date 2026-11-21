.PHONY: install dev migrate revision seed seed-reset test lint format scenario serve clean backup audit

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

# Резервная копия истории: один файл, восстанавливается через git clone.
#
# Каталог по умолчанию — уровнем выше репозитория: бандл не должен попадать
# в git status и в коммит (переопределяется: make backup BACKUP_DIR=D:/backups).
#
# Дата берётся из git, а не из date: на Windows make запускает рецепты в cmd.exe,
# где date — интерактивная команда и повесила бы сборку. git есть в любой рабочей
# копии, поэтому имя одинаково получается на Windows, Linux и macOS.
# Хеш коммита в имени однозначно указывает на срез истории: без новых коммитов
# повторный запуск перезаписывает тот же файл, после коммитов появляется новый.
BACKUP_DIR ?= ..
BACKUP_STAMP = $(shell git log -1 --date=short --format=%cd)-$(shell git rev-parse --short HEAD)
BACKUP_FILE = $(BACKUP_DIR)/agentmyco-backup-$(BACKUP_STAMP).bundle

backup:
	git bundle create "$(BACKUP_FILE)" --branches --tags
	git bundle verify "$(BACKUP_FILE)"
	@echo Готово: $(BACKUP_FILE)

# Аудит известных уязвимостей в зависимостях.
#
# pip-audit проверяет УСТАНОВЛЕННЫЕ пакеты, поэтому запускать его нужно из
# чистого venv с проектом: pip install -e . && pip-audit. Глобальное окружение
# разработчика содержит aiogram, kubernetes, flask и другие пакеты, не
# относящиеся к AgentMyco, - их находки здесь шум.
#
# Ядро (fastapi, sqlalchemy, httpx, alembic, pydantic) чисто. Находки в extras
# (chromadb, pillow, filelock) и dev (pytest) не блокируют демо-запуск.
audit:
	pip-audit
