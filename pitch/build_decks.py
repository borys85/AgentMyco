"""Собирает питч-деки RU/EN: node build-deck.js -> пост-обработка -> PDF.

Запуск: python pitch/build_decks.py
Требования: Node.js и Chrome/Edge (пути ниже — под текущую машину).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NODE = Path(r"C:\Program Files\nodejs\node.exe")
BUILD = Path(r"C:\Users\Admin\.agenthere\skills\presentations\scripts\build-deck.js")
CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")

PRINT_PATCH = (
    "<style>@media print{@page{size:1280px 720px;margin:0}"
    "html,body{-webkit-print-color-adjust:exact;print-color-adjust:exact}"
    ".deck{gap:0!important;padding:0!important}.meta{display:none!important}"
    ".slide{page-break-after:always;break-after:page}"
    "aside.notes{display:none!important}"
    ".slide:last-of-type{page-break-after:auto!important;break-after:auto!important}}"
    "</style></head>"
)

# Генератор даёт картинке max-height 420px. Слайд имеет фиксированные 720px и
# overflow:hidden, поэтому картинка вместе с четырьмя тезисами (заголовок 63px +
# 4×52px + отступ) молча обрезалась бы снизу на ~50px. Для снимков экрана это
# критично: у дашборда отсекается нижняя часть таблиц.
SHOT_PATCH = "<style>.slide-img.shot{max-height:300px;width:auto}</style>"


def build(lang: str) -> None:
    html_path = ROOT / f"deck-{lang}.html"
    pdf_path = ROOT / f"deck-{lang}.pdf"

    subprocess.run(
        [str(NODE), str(BUILD), "--input", f"slides.{lang}.json", "--out", html_path.name],
        cwd=ROOT,
        check=True,
    )

    html = html_path.read_text(encoding="utf-8")
    html = html.replace('<html lang="ru">', f'<html lang="{lang}">')
    html = re.sub(
        r'<div style="font-size:13px;margin-top:6px">Собрано в AgentHere · \d+ слайд\(ов\)</div>',
        "",
        html,
    )
    if lang == "en":
        html = html.replace("<strong>Заметки:</strong>", "<strong>Notes:</strong>")
    # Локальным снимкам экрана добавляем класс shot (см. SHOT_PATCH выше).
    html = re.sub(
        r'<img class="slide-img" src="(screenshots/[^"]+)"',
        r'<img class="slide-img shot" src="\1"',
        html,
    )
    if "size:1280px 720px" not in html:
        html = html.replace("</head>", SHOT_PATCH + PRINT_PATCH, 1)
    html_path.write_text(html, encoding="utf-8")

    subprocess.run(
        [
            str(CHROME),
            "--headless",
            "--disable-gpu",
            "--no-pdf-header-footer",
            f"--print-to-pdf={pdf_path}",
            "--virtual-time-budget=10000",
            f"file:///{html_path.as_posix()}",
        ],
        check=False,
    )

    if not pdf_path.exists():
        sys.exit(f"PDF не создан: {pdf_path}")

    data = pdf_path.read_bytes()
    pages = len(re.findall(rb"/Type\s*/Page[^s]", data))
    slides = len(re.findall(rb'<section class="slide">', html.encode()))
    print(f"{lang}: slides={slides}, pdf_pages={pages}, size={len(data) / 1e6:.1f} MB")


if __name__ == "__main__":
    for code in ("ru", "en"):
        build(code)
