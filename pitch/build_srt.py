"""Генератор субтитров (SRT) для демо-видео AgentMyco.

Таймкоды ОЦЕНОЧНЫЕ: раздаем длительность видео пропорционально длине реплик.
После записи закадрового голоса таймкоды нужно сверить с речью (сценарий
требует, чтобы субтитры совпадали с фактической начиткой, а не с планом).

Запуск:
  python pitch/build_srt.py                      # -> pitch/video-ru-draft.srt
  python pitch/build_srt.py --duration 225 --lang en
"""

from __future__ import annotations

import argparse
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# Закадровый текст (RU) — абзацы из VIDEO-SCRIPT-RU.md, порядок = порядок montaje.
# score уже исправлен на 0.82 (факт из дубля take6, см. сценарий).
PARAGRAPHS_RU = [
    "Я — Борис Кравченко, я разрабатываю AgentMyco — платформу координации ИИ-агентов "
    "для компаний. Она даёт агентам общий контекст, распределяет задачи по компетенциям "
    "и записывает каждый шаг в tamper-evident журнал, где подмена заметна. "
    "Покажу, как это работает на реальном "
    "инциденте.",
    "47 жалоб на доставку за один час. Support-агент видит проблему. Аналитик — нет. "
    "Логист — не в курсе. Обычно это два часа ручной координации. "
    "AgentMyco закрывает такой инцидент за 25 минут.",
    "Проблема не в том, что агентов мало. Проблема в том, что они изолированы: "
    "у каждого своя память, свои данные, свой вендор. Компания покупает инструменты — "
    "а получает набор одиночек. Люди тратят часы, чтобы свести их вместе: чаты, письма, совещания.",
    "AgentMyco — общая нервная система для парка агентов. Четыре столпа: общий "
    "семантический контекст, маршрутизация задач по компетенциям, права доступа и "
    "tamper-evident аудит. Любой агент публикует находку. Любой другой находит её по смыслу. "
    "Платформа решает, кто исполнитель, и записывает каждый шаг.",
    "Смотрим живой прогон. Три агента: поддержка, аналитика и операции. "
    "Support публикует критический инцидент в общий контекст. Аналитик и операционист "
    "ищут по смыслу — и возвращают находки в сеть, а не в свою память. "
    "Дальше — единственный шаг, где работает языковая модель: она строит план. "
    "Severity — critical. Нужны компетенции логистики и коммуникации. "
    "Роутер сам собирает исполнителей: Ops-агент и Support-агент, score — 0.82. "
    "Задача стартует, решение возвращается в контекст. Контур замкнут.",
    "И вот главный эффект сети. Второй инцидент стартует уже с решением первого: "
    "сеть накопила опыт. Агента можно заменить — знание остаётся в компании. "
    "Именно поэтому это не ещё один чат-бот, а инфраструктура.",
    "Про надёжность. Если Ollama недоступна — контур не падает: план строит "
    "встроенный фолбэк, а подмена честно видна в аудит-логе. Ключи агентов хранятся "
    "хешированными. Всё локально: данные не покидают контур. 256 автотестов, и "
    "приёмочный тест проходит при выключенной модели.",
    "Цифры. Время реакции: два часа против 25 минут. Оценка экономии — около 10 тысяч "
    "долларов на инцидент, 250–350 тысяч в год при двух-трёх инцидентах в месяц. "
    "Качество поиска: recall@3 — 0.83 на multilingual-эмбеддингах. "
    "Всё воспроизводится: репозиторий, тесты, Docker.",
    "AgentMyco. Не ещё один агент — сеть для всех агентов компании. "
    "Я ищу пилот: один процесс, один инцидент. "
    "Давайте сделаем парк агентов системой.",
]

PARAGRAPHS_EN = [
    "I'm Borys Kravchenko, I'm building AgentMyco — an AI agent coordination platform "
    "for companies. It gives agents a shared context, routes tasks by capabilities and "
    "records every step in a tamper-evident audit. I'll show how it works on a real incident.",
    "47 delivery complaints in one hour. The support agent sees the problem. "
    "Analytics doesn't. Logistics is unaware. Usually this means two hours of manual "
    "coordination. AgentMyco closes such an incident in 25 minutes.",
    "The problem is not that companies have too few agents. It's that agents are "
    "isolated: each has its own memory, its own data, its own vendor. Companies buy "
    "tools — and get a set of loners. People spend hours connecting them: chats, emails, meetings.",
    "AgentMyco is a shared nervous system for the agent fleet. Four pillars: shared "
    "semantic context, capability-based task routing, access control, and tamper-evident audit. "
    "Any agent publishes a finding. Any other agent finds it by meaning. "
    "The platform decides who executes, and records every step.",
    "Here is a live run. Three agents: support, analytics and operations. "
    "Support publishes a critical incident to shared context. Analytics and Ops search "
    "by meaning — and return findings to the network, not to their own memory. "
    "Then the only step that uses an LLM: it builds the plan. Severity — critical. "
    "Required capabilities — logistics and communication. The router assembles the "
    "executors itself: Ops agent and Support agent, score — 0.88. The task starts, "
    "the resolution returns to context. The loop is closed.",
    "And here is the key effect of the network. The second incident starts with the "
    "resolution of the first: the network has accumulated experience. You can replace "
    "the agent — the knowledge stays with the company. That's why this is infrastructure, "
    "not another chatbot.",
    "On reliability. If Ollama is unavailable, the loop doesn't break: the built-in "
    "fallback builds the plan, and the substitution is honestly visible in the audit log. "
    "Agent keys are stored hashed. Everything is local: data never leaves the perimeter. "
    "256 automated tests, and the acceptance test passes with the model switched off.",
    "The numbers. Response time: two hours versus 25 minutes. Estimated savings — about "
    "$10K per incident, $250–350K per year at two or three incidents a month. "
    "Search quality: recall@3 — 0.83 on multilingual embeddings. "
    "Everything is reproducible: repository, tests, Docker.",
    "AgentMyco. Not another agent — a network for all agents in the company. "
    "I am looking for a pilot: one process, one incident. "
    "Let's turn the agent fleet into a system.",
]

MAX_CHARS_PER_CUE = 42  # максимум символов в строке субтитра (переносим по предложениям)


def split_into_cues(paragraphs: list[str]) -> list[str]:
    """Режет абзацы на реплики по предложениям, склеивая короткие."""
    cues: list[str] = []
    for para in paragraphs:
        # Разбиваем по границам предложений (точка/вопросительный/восклицательный + пробел).
        sentences = [s.strip() for s in _split_sentences(para) if s.strip()]
        buf = ""
        for sent in sentences:
            if not buf:
                buf = sent
            elif len(buf) + 1 + len(sent) <= MAX_CHARS_PER_CUE * 2:
                buf += " " + sent
            else:
                cues.append(buf)
                buf = sent
        if buf:
            cues.append(buf)
    return cues


def _split_sentences(text: str) -> list[str]:
    """Простое разделение по предложениям без учёта сокращений (агентных имён)."""
    out, cur = [], ""
    i = 0
    while i < len(text):
        cur += text[i]
        if text[i] in ".!?：" and i + 1 < len(text) and text[i + 1] == " ":
            out.append(cur)
            cur = ""
        i += 1
    if cur:
        out.append(cur)
    return out


def fmt_time(seconds: float) -> str:
    """Секунды -> SRT-таймкод HH:MM:SS,mmm."""
    if seconds < 0:
        seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt(cues: list[str], duration: float, gap: float = 0.25) -> str:
    """Раздаёт реплики по длительности пропорционально длине текста."""
    total_chars = sum(len(c) for c in cues)
    usable = duration - gap * len(cues)
    t = 0.0
    lines: list[str] = []
    for idx, cue in enumerate(cues):
        share = usable * len(cue) / total_chars
        start = t
        end = start + share
        # Переносим длинную реплику на две строки по пробелу.
        text = _wrap_cue(cue)
        lines.append(f"{idx + 1}\n{fmt_time(start)} --> {fmt_time(end)}\n{text}\n")
        t = end + gap
    return "\n".join(lines)


def _wrap_cue(cue: str) -> str:
    if len(cue) <= MAX_CHARS_PER_CUE:
        return cue
    return "\n".join(textwrap.wrap(cue, width=MAX_CHARS_PER_CUE))


def main() -> None:
    ap = argparse.ArgumentParser(description="Генератор SRT для демо-видео")
    ap.add_argument("--lang", choices=["ru", "en"], default="ru")
    ap.add_argument(
        "--duration",
        type=float,
        default=186.0,
        help="длительность видео в секундах (по умолчанию 186 = черновик 3:06)",
    )
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    paragraphs = PARAGRAPHS_RU if args.lang == "ru" else PARAGRAPHS_EN
    cues = split_into_cues(paragraphs)
    srt = build_srt(cues, args.duration)

    out = Path(args.out) if args.out else ROOT / f"video-{args.lang}-draft.srt"
    out.write_text(srt, encoding="utf-8")
    print(f"SRT -> {out}  (реплик: {len(cues)}, длительность: {args.duration}s)")
    print("ВНИМАНИЕ: таймкоды оценочные — сверить с записанным голосом.")


if __name__ == "__main__":
    main()
