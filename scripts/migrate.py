"""Миграции БД из любого каталога.

Запуск:

    python scripts/migrate.py                      # alembic upgrade head
    python scripts/migrate.py downgrade base
    python scripts/migrate.py revision -m "add table x"   # автогенерация
    python scripts/migrate.py current
    python scripts/migrate.py history

URL берётся из настроек приложения (``DATABASE_URL`` / ``.env``), каталог
ревизий — из корня репозитория, поэтому команда не зависит от текущего каталога
(удобно в Docker и в CI).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def main() -> int:
    from alembic import command

    from agentmyco.config import get_settings
    from agentmyco.core.migrations import alembic_config

    parser = argparse.ArgumentParser(description="Миграции схемы AgentMyco")
    commands = parser.add_subparsers(dest="cmd")

    upgrade = commands.add_parser("upgrade", help="применить ревизии (по умолчанию head)")
    upgrade.add_argument("revision", nargs="?", default="head")

    downgrade = commands.add_parser("downgrade", help="откатить ревизии")
    downgrade.add_argument("revision")

    revision = commands.add_parser("revision", help="создать ревизию")
    revision.add_argument("-m", "--message", required=True)
    revision.add_argument(
        "--no-autogenerate",
        action="store_true",
        help="не сравнивать схему с моделями (пустая ревизия)",
    )

    commands.add_parser("current", help="текущая ревизия в БД")
    commands.add_parser("history", help="история ревизий")

    args = parser.parse_args()
    config = alembic_config(get_settings().database_url, configure_logger=True)

    if args.cmd == "downgrade":
        command.downgrade(config, args.revision)
    elif args.cmd == "revision":
        command.revision(config, args.message, autogenerate=not args.no_autogenerate)
    elif args.cmd == "current":
        command.current(config)
    elif args.cmd == "history":
        command.history(config)
    else:
        command.upgrade(config, "head" if args.cmd is None else args.revision)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
