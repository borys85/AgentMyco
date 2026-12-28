"""План Б: офлайн-демо на ноутбукe без Ollama и без внешних сервисов.

Всё переключается переменными окружения, код не меняется:
  LLM_BACKEND=mock          — план строит платформа, подмена видна в аудите
  EMBEDDING_BACKEND=hash    — эмбеддинги без sentence-transformers/сети
  VECTOR_STORE=memory       — векторное хранилище в памяти (демо-режим)

Скрипт:
  1. Засевает БД демо-данными (scripts/seed.py --reset).
  2. Прогоняет оба сценария (scenario_demo, scenario_incident) как smoke-тест.
  3. Готовит запуск API + Streamlit для живого показа.

Запуск (из корня репозитория):
  python pitch/plan_b_offline.py check     # seed + smoke-прогон сценариев
  python pitch/plan_b_offline.py serve     # API + Streamlit (для живого показа)
  python pitch/plan_b_offline.py bundle    # упаковка комплекта в pitch/_offline/
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent  # корень репозитория
PITCH = ROOT / "pitch"
BUNDLE = PITCH / "_offline"

# Переменные окружения для офлайн-режима (демо без инфраструктуры).
OFFLINE_ENV = {
    "LLM_BACKEND": "mock",
    "EMBEDDING_BACKEND": "hash",
    "VECTOR_STORE": "memory",
    "PYTHONIOENCODING": "utf-8",
}


def env_with_offline() -> dict[str, str]:
    env = os.environ.copy()
    env.update(OFFLINE_ENV)
    return env


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    print(f"  $ {' '.join(cmd)}")
    return subprocess.run(cmd, env=env_with_offline(), cwd=str(ROOT), **kw)


def check() -> None:
    """Seed + smoke-прогон сценариев на mock. Доказывает, что контур жив без Ollama."""
    print("=== План Б: проверка офлайн-контура ===")
    print("[1/3] seed --reset")
    r = run([sys.executable, "scripts/seed.py", "--reset"])
    if r.returncode != 0:
        sys.exit("seed упал — демо-данные не готовы")

    print("[2/3] scenario_demo (mock)")
    r = run([sys.executable, "scripts/scenario_demo.py"])
    if r.returncode != 0:
        sys.exit("scenario_demo упал")

    print("[3/3] scenario_incident (mock)")
    r = run([sys.executable, "scripts/scenario_incident.py"])
    if r.returncode != 0:
        sys.exit("scenario_incident упал")

    print("\nОК: контур работает без Ollama (mock + hash + memory).")
    print("Подмена модели видна в аудите: workflow.incident success при LLM_BACKEND=mock.")


def serve() -> None:
    """API + Streamlit для живого показа на площадке (порт 8000 и 8501)."""
    print("=== План Б: живой показ (API + Streamlit) ===")
    print("Окно 1: uvicorn agentmyco.main:app --port 8000")
    print("Окно 2: streamlit run src/dashboard/app.py")
    print("Health: http://localhost:8000/health  (ожидаем green)")
    print("Дашборд: http://localhost:8501")
    print("\nЗапуск API в фоне...")
    api = subprocess.Popen(
        ["uvicorn", "agentmyco.main:app", "--port", "8000"],
        env=env_with_offline(),
        cwd=str(ROOT),
    )
    time.sleep(4)
    print("Запуск Streamlit...")
    try:
        subprocess.run(
            ["streamlit", "run", "src/dashboard/app.py", "--server.port", "8501"],
            env=env_with_offline(),
            cwd=str(ROOT),
        )
    finally:
        api.terminate()


def bundle() -> None:
    """Упаковка офлайн-комплекта: деков, видео, сценариев, seed-БД."""
    print("=== План Б: сборка комплекта ===")
    if BUNDLE.exists():
        shutil.rmtree(BUNDLE)
    BUNDLE.mkdir(parents=True)

    # Что кладём в комплект (проверяем наличие, отсутствующие пропускаем).
    # Финальные ролики с голосом (video-<lang>.mp4 + .srt) — основной вариант;
    # черновики без голоса остаются запасными, если финала ещё нет.
    wanted = [
        "deck-ru.pdf",
        "deck-en.pdf",
        "video-ru.mp4",
        "video-en.mp4",
        "video-ru.srt",
        "video-en.srt",
        "video-demo-ru.mp4",
        "video-demo-en.mp4",
        "VIDEO-SCRIPT-RU.md",
        "VIDEO-SCRIPT-EN.md",
        "PHASE4-PLAN.md",
        "RECORDING-TAKES.md",
    ]
    copied, missing = [], []
    for name in wanted:
        src = PITCH / name
        if src.exists():
            shutil.copyfile(src, BUNDLE / name)
            copied.append(name)
        else:
            missing.append(name)

    # README-памятка для площадки.
    readme = BUNDLE / "PLAN-B-README.md"
    readme.write_text(
        "# План Б — офлайн-демо\n\n"
        "## Что в комплекте\n"
        + "\n".join(f"- {n}" for n in copied)
        + (
            "\n\n## Отсутствует (доделать)\n" + "\n".join(f"- {n}" for n in missing)
            if missing
            else ""
        )
        + "\n\n## Запуск на площадке (без интернета и Ollama)\n"
        "```bash\n"
        'pip install -e ".[dev]"          # один раз, из корня репозитория\n'
        "python scripts/seed.py --reset     # демо-данные\n"
        "python scripts/scenario_incident.py  # smoke: контур жив на mock\n"
        "uvicorn agentmyco.main:app --port 8000   # API\n"
        "streamlit run src/dashboard/app.py       # дашборд (второй терминал)\n"
        "```\n\n"
        "Переменные для офлайна уже зашиты в `pitch/plan_b_offline.py`:\n"
        "`LLM_BACKEND=mock`, `EMBEDDING_BACKEND=hash`, `VECTOR_STORE=memory`.\n\n"
        "## Если подвёл ноутбук/проектор\n"
        "Показать `video-ru.mp4` / `video-en.mp4` (4:09 / 4:02, с голосом и "
        "субтитрами `.srt`) с локального диска — звук и воспроизведение проверить "
        "заранее на VLC. Короткое демо для регламента ≤ 2 мин — `video-demo-ru.mp4` "
        "(2:00) / `video-demo-en.mp4` (1:52), без голоса, с плашками. Черновики без "
        "голоса `*-draft.mp4` — только запасной вариант.\n\n"
        "## Резерв\n"
        "- Второй экземпляр этого комплекта — на флешку и в облако.\n"
        "- Заряженный ноутбук + переходники (HDMI/USB-C).\n",
        encoding="utf-8",
    )

    print(f"Комплект -> {BUNDLE}")
    print(f"Скопировано: {len(copied)} файлов")
    if missing:
        print(f"Не найдено (доделать): {', '.join(missing)}")
    print("Памятка: PLAN-B-README.md")


def main() -> None:
    ap = argparse.ArgumentParser(description="План Б: офлайн-демо AgentMyco")
    ap.add_argument("mode", choices=["check", "serve", "bundle"], help="что сделать")
    args = ap.parse_args()
    {"check": check, "serve": serve, "bundle": bundle}[args.mode]()


if __name__ == "__main__":
    main()
