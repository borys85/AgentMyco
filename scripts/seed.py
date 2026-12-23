"""Демо-наполнение БД (логика — ``agentmyco.seed``).

Запуск:

    python scripts/seed.py                  # пустая БД: 5 агентов + 1000 контекстов
    python scripts/seed.py --reset          # очистить данные приложения и наполнить
    python scripts/seed.py --contexts 5000  # другой объём контекста

Скрипт использует ``DATABASE_URL`` из окружения / ``.env`` — ту же базу, что и
API. После наполнения запустите ``agentmyco``: in-memory векторный индекс
собирается из БД на старте.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

# Windows-консоль по умолчанию работает в cp1251 и падает на юникоде вывода.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from agentmyco.seed import DEFAULT_CONTEXTS, RNG_SEED, SeedStats, seed  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Наполнить БД демо-данными AgentMyco")
    parser.add_argument(
        "--contexts",
        type=int,
        default=DEFAULT_CONTEXTS,
        metavar="N",
        help=f"сгенерированных записей контекста (по умолчанию {DEFAULT_CONTEXTS})",
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="удалить данные приложения перед наполнением (схема сохраняется)",
    )
    parser.add_argument(
        "--rng-seed",
        type=int,
        default=RNG_SEED,
        help=f"зерно генератора: фиксирует тексты и распределения (по умолчанию {RNG_SEED})",
    )
    parser.add_argument(
        "--index",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="считать векторы сразу (по умолчанию: да для chroma, нет для memory)",
    )
    parser.add_argument(
        "--lang",
        choices=["ru", "en"],
        default="ru",
        help="язык демо-данных (en — английский набор текстов для видео EN)",
    )
    return parser.parse_args()


def report(stats: SeedStats, *, vector_store: str) -> None:
    if stats.skipped:
        print("Демо-данные уже есть — наполнение пропущено.")
        print("Пересоздать набор: python scripts/seed.py --reset")
        return

    print("Демо-данные загружены:")
    print(f"  Агенты        : {stats.agents}")
    print(f"  Контекст      : {stats.contexts}")
    print(f"  Задачи        : {stats.tasks}")
    print(f"  События       : {stats.events} (подписок: {stats.subscriptions})")
    print(f"  Audit         : {stats.audit}")
    if stats.indexed:
        print(f"  Векторный индекс: {stats.indexed} записей")
    elif vector_store == "memory":
        print("  Векторный индекс: соберётся при старте API (memory)")
    print(f"Готово за {stats.elapsed:.1f} с")


async def run(args: argparse.Namespace) -> int:
    from agentmyco.config import get_settings
    from agentmyco.core.database import dispose_engine

    settings = get_settings()
    print(f"База данных: {settings.database_url}")
    try:
        try:
            stats = await seed(
                args.contexts,
                reset=args.reset,
                index_vectors=args.index,
                rng_seed=args.rng_seed,
                lang=args.lang,
            )
        except RuntimeError as error:
            # Пользовательская ошибка (например, половина набора уже в БД):
            # понятная строка вместо трейсбека, который пугает на демо.
            print(f"Наполнение прервано: {error}", file=sys.stderr)
            return 2
    finally:
        await dispose_engine()
    report(stats, vector_store=settings.vector_store)
    return 0


def main() -> int:
    return asyncio.run(run(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
