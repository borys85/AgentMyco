"""Список сегментов демо-видео AgentMyco (RU и EN сборки).

Видеоряд собирается из дублей своего языка: RU-дубли содержат русский вывод
сценария и русский дашборд, EN-дубли — английский (``--lang en`` и ``?lang=en``).
Поэтому EN-ролик не содержит ни одного русского слова. Отличаются и цифры:
живая Ollama на английском промпте даёт ``score=0.88`` (RU-дубль — 0.82).

Длительности и цифры сверены с фактическими дублями (ffprobe/OCR).
"""

from __future__ import annotations

W, H, FPS = 1920, 1080, 30

#: Замедление экранных дублей. Дубли сняты с запасом по времени, а речь идёт
#: спокойно (~140 слов/мин): при обычной скорости ролик выходил 3:06 (RU) /
#: 2:55 (EN) — меньше критерия приёмки 3:30–5:00. Замедление до 0.85/0.80
#: добирает хронометраж и заодно даёт прочитать вывод терминала.
SPEED = {"ru": 0.85, "en": 0.8}


def build_shots(language: str) -> list[dict]:
    """Список сегментов в порядке монтажа.

    language: "ru" или "en" — определяет дубли, плашки и текст карточек.
    """
    en = language == "en"
    speed = SPEED[language]
    title_lines = TITLE_LINES[language]
    closing_lines = CLOSING_LINES[language]
    return [
        {"type": "card", "dur": 8, "lines": title_lines},
        {
            "type": "take",
            "file": "01-incident-en" if en else "01-incident-take5",
            "start": 0,
            "end": 20 if en else 25,
            "speed": speed,
            "captions": [
                {
                    "text": "2h  ->  25 min" if en else "2 ч  ->  25 мин",
                    "at": 4,
                    "dur": 6,
                }
            ],
        },
        {
            "type": "take",
            "file": "02-agents-en" if en else "02-agents-take2",
            "start": 0,
            "end": 18,
            "speed": speed,
        },
        {
            "type": "take",
            "file": "03-context-search-en" if en else "03-context-search-take6",
            "start": 0,
            "end": 20,
            "speed": speed,
            "captions": [{"text": "recall@3 = 0.83", "at": 4, "dur": 6}],
        },
        {
            "type": "take",
            # RU: дубль с русским выводом сценария (take10, 75.9 с).
            # EN: дубль с локализованным выводом (--lang en, живая Ollama, 63.1 с).
            "file": "04-terminal-en-ollama-take4" if en else "04-terminal-ollama-take10",
            "start": 0,
            "end": 63.1 if en else 75.9,
            "speed": speed,
            "captions": [
                {
                    "text": "plan source: llm" if en else "источник плана: llm",
                    "at": 6,
                    "dur": 7,
                },
                {
                    # Факт дублей (живая Ollama): score=0.88, Ops + Support + Analytics.
                    "text": (
                        "score 0.88  ·  Ops + Support + Analytics"
                        if en
                        else "score 0.88  ·  Ops + Support + Analytics"
                    ),
                    "at": 22,
                    "dur": 8,
                },
            ],
        },
        {
            "type": "take",
            "file": "06-degraded-en-ollama-take1" if en else "06-degraded-ollama-take1",
            "start": 0,
            "end": 28.7 if en else 30,
            "speed": speed,
            "captions": [
                {
                    "text": (
                        "degraded=True  ·  substitution visible in audit"
                        if en
                        else "degraded=True  ·  подмена видна в аудите"
                    ),
                    "at": 10 if en else 5,
                    "dur": 10 if en else 8,
                }
            ],
        },
        {
            "type": "take",
            "file": "06-audit-en" if en else "06-audit-take3",
            "start": 0,
            "end": 16,
            "speed": speed,
        },
        {
            "type": "take",
            "file": "07-pytest-en-ollama-take1" if en else "07-pytest-ollama-take5",
            # Зелёная сводка pytest: RU — на 48-54 с (окно 46-56 с),
            # EN — на 42-46 с (окно 37-49 с, подписи окна английские).
            "start": 37 if en else 46,
            "end": 49 if en else 56,
            "speed": speed,
            "captions": [
                {"text": "256 tests" if en else "256 тестов", "at": 5 if en else 3, "dur": 5}
            ],
        },
        {"type": "card", "dur": 12, "lines": closing_lines},
    ]


def build_demo_shots(language: str) -> list[dict]:
    """Короткая демо-раскладка ≤ 2 минут для чемпионата (демо-видео до 2 мин).

    В отличие от полной сборки (build_shots), здесь нет замедления: дубли идут
    в реальной скорости, чтобы ролик уложился в лимит. Закадрового голоса нет —
    только плашки с цифрами; полный ролик со звуком остаётся питч-видео.
    Тайм-коды эксперта: 0:00 вступление, 0:20 демо, 0:55 ключевой момент, 1:35 итог.
    """
    en = language == "en"
    title_lines = TITLE_LINES[language]
    closing_lines = CLOSING_LINES[language]
    return [
        {"type": "card", "dur": 5, "lines": title_lines},
        {
            "type": "take",
            "file": "01-incident-en" if en else "01-incident-take5",
            "start": 0,
            "end": 15,
            "speed": 1.0,
            "captions": [
                {
                    "text": "2h  ->  25 min" if en else "2 ч  ->  25 мин",
                    "at": 4,
                    "dur": 6,
                }
            ],
        },
        {
            "type": "take",
            "file": "03-context-search-en" if en else "03-context-search-take6",
            "start": 0,
            "end": 15,
            "speed": 1.0,
            "captions": [{"text": "recall@3 = 0.83", "at": 4, "dur": 6}],
        },
        {
            "type": "take",
            # Ядро демо: живой прогон сценария (real-time, без замедления).
            "file": "04-terminal-en-ollama-take4" if en else "04-terminal-ollama-take10",
            "start": 0,
            "end": 60 if en else 68,
            "speed": 1.0,
            "captions": [
                {
                    "text": "plan source: llm" if en else "источник плана: llm",
                    "at": 6,
                    "dur": 7,
                },
                {
                    "text": "score 0.88  ·  Ops + Support + Analytics",
                    "at": 22,
                    "dur": 8,
                },
                {
                    "text": "act: MSK-4 118 -> 70.8" if en else "act: MSK-4 118 -> 70.8",
                    "at": 38,
                    "dur": 8,
                },
            ],
        },
        {
            "type": "take",
            "file": "06-audit-en" if en else "06-audit-take3",
            "start": 0,
            "end": 12,
            "speed": 1.0,
            "captions": [
                {
                    "text": "tamper-evident audit" if en else "tamper-evident аудит",
                    "at": 3,
                    "dur": 6,
                }
            ],
        },
        {"type": "card", "dur": 5, "lines": closing_lines},
    ]


# Текст карточек: (строка, размер шрифта, цвет). Крупная первая строка — заголовок.
TITLE_LINES = {
    "ru": [
        ("AgentMyco", 96, "#E6EDF3"),
        ("Инфраструктура координации ИИ-агентов", 40, "#8B949E"),
        ("Демо", 34, "#58A6FF"),
    ],
    "en": [
        ("AgentMyco", 96, "#E6EDF3"),
        ("Agent coordination infrastructure", 40, "#8B949E"),
        ("Demo", 34, "#58A6FF"),
    ],
}

CLOSING_LINES = {
    "ru": [
        ("AgentMyco", 88, "#E6EDF3"),
        ("Борис Кравченко", 44, "#8B949E"),
        ("bk.kravchenko@yandex.ru", 40, "#58A6FF"),
        ("Пилот: 1 процесс  ·  1 инцидент", 34, "#8B949E"),
    ],
    "en": [
        ("AgentMyco", 88, "#E6EDF3"),
        ("Borys Kravchenko", 44, "#8B949E"),
        ("bk.kravchenko@yandex.ru", 40, "#58A6FF"),
        ("Pilot: 1 process  ·  1 incident", 34, "#8B949E"),
    ],
}
