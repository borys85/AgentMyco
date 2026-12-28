"""Сборка экранной части питч-видео: слайды дека + вставка демо-ролика.

Питч-видео чемпионата: ≤ 6 минут вместе с демо, лицо выступающего видно на
протяжении питча. Поэтому экранная часть собирается отдельно (этот скрипт), а
камеру выступающий записывает в OBS поверх неё (см. PITCH-SCRIPT-RU.md).

Таймлайн один на RU и EN (демо-ролик RU 120 с, EN 112 с — длительность берётся
из файла), поэтому таймкоды сценария совпадают с экранным видео.

Запуск:
  python pitch/build_pitch_screen.py            # RU и EN
  python pitch/build_pitch_screen.py --lang ru  # только RU
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from build_video import FFMPEG, FPS, H, W, concat_segments, run  # noqa: E402

CHROME = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
SLIDE_W, SLIDE_H = 1280, 720

#: Таймлайн питча (секунды на слайд). Слайд 4 — вставка демо-ролика.
#: Сумма для RU: 20+30+20+120+18+16+24+14+18+16+17+14+20 = 347 с (5:47).
PITCH_TIMELINE: list[dict] = [
    {"slide": 1, "dur": 20},
    {"slide": 2, "dur": 30},
    {"slide": 3, "dur": 20},
    {"slide": 4, "demo": True},
    {"slide": 5, "dur": 18},
    {"slide": 6, "dur": 16},
    {"slide": 7, "dur": 24},
    {"slide": 8, "dur": 14},
    {"slide": 9, "dur": 18},
    {"slide": 10, "dur": 16},
    {"slide": 11, "dur": 17},
    {"slide": 12, "dur": 14},
    {"slide": 13, "dur": 20},
]


def fmt_time(seconds: float) -> str:
    """mm:ss для таймкодов сценария."""
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def timeline_seconds(lang: str) -> list[dict]:
    """Таймлайн с фактической длительностью демо-ролика для языка."""
    demo = ROOT / f"video-demo-{lang}.mp4"
    demo_dur = probe_duration(demo)
    out: list[dict] = []
    t = 0.0
    for item in PITCH_TIMELINE:
        dur = demo_dur if item.get("demo") else float(item["dur"])
        out.append({"slide": item["slide"], "demo": bool(item.get("demo")), "start": t, "dur": dur})
        t += dur
    return out


def probe_duration(path: Path) -> float:
    ffprobe = Path(FFMPEG).with_name("ffprobe.exe")
    proc = subprocess.run(
        [
            str(ffprobe),
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        sys.exit(f"ffprobe не смог прочитать {path}: {proc.stderr[-300:]}")
    return float(proc.stdout.strip().replace(",", "."))


def split_deck(html: str) -> tuple[str, list[str]]:
    """Отделяет <head> от списка <section class="slide">...</section>."""
    head_match = re.search(r"<head>(.*?)</head>", html, re.S)
    if not head_match:
        sys.exit("В деке не найден <head>")
    head = head_match.group(1)
    slides = re.findall(r'(<section class="slide">.*?</section>)', html, re.S)
    if not slides:
        sys.exit("В деке не найдены слайды")
    return head, slides


def render_slides(lang: str, tmp: Path) -> list[Path]:
    """Рендерит каждый слайд дека в PNG 1280x720 через headless Chrome."""
    html = (ROOT / f"deck-{lang}.html").read_text(encoding="utf-8")
    head, slides = split_deck(html)
    base = f'<base href="file:///{ROOT.as_posix()}/">'
    override = (
        "<style>html,body{margin:0;padding:0;background:#0f1115}"
        ".slide{border:0!important;border-radius:0!important;box-shadow:none!important}"
        "aside.notes{display:none!important}"
        "</style>"
    )
    images: list[Path] = []
    for index, slide in enumerate(slides, start=1):
        page = tmp / f"slide_{index:02d}.html"
        page.write_text(
            f'<!DOCTYPE html><html lang="{lang}"><head>{base}{head}{override}</head>'
            f"<body>{slide}</body></html>",
            encoding="utf-8",
        )
        png = tmp / f"slide_{index:02d}.png"
        proc = subprocess.run(
            [
                str(CHROME),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                f"--window-size={SLIDE_W},{SLIDE_H}",
                f"--screenshot={png}",
                "--virtual-time-budget=4000",
                f"file:///{page.as_posix()}",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        if proc.returncode != 0 or not png.exists():
            sys.exit(f"Chrome не отрисовал слайд {index}: {proc.stderr[-500:]}")
        images.append(png)
    return images


def render_slide_segment(png: Path, dur: float, out: Path, tmp: Path) -> None:
    """Слайд -> сегмент 1920x1080@30, длительность dur секунд."""
    cmd = [
        FFMPEG,
        "-y",
        "-loop",
        "1",
        "-framerate",
        str(FPS),
        "-t",
        f"{dur}",
        "-i",
        str(png),
        "-vf",
        f"scale={W}:{H}:flags=lanczos,fps={FPS},setsar=1,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        str(out),
    ]
    run(cmd, tmp)


def render_demo_segment(lang: str, out: Path, tmp: Path) -> None:
    """Демо-ролик -> нормализованный сегмент 1920x1080@30."""
    src = ROOT / f"video-demo-{lang}.mp4"
    cmd = [
        FFMPEG,
        "-y",
        "-i",
        str(src),
        "-vf",
        f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black,fps={FPS},setsar=1,format=yuv420p",
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        str(out),
    ]
    run(cmd, tmp)


def build(lang: str) -> Path:
    timeline = timeline_seconds(lang)
    total = timeline[-1]["start"] + timeline[-1]["dur"]
    print(f"Питч-экран ({lang}): {fmt_time(total)} ({total:.0f} с)")
    for item in timeline:
        kind = "демо" if item["demo"] else f"слайд {item['slide']}"
        print(f"  {fmt_time(item['start'])}–{fmt_time(item['start'] + item['dur'])}  {kind}")

    tmp = ROOT / f"_pitch_tmp_{lang}"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    try:
        images = render_slides(lang, tmp)
        segments: list[Path] = []
        for index, item in enumerate(timeline):
            out = tmp / f"seg_{index:02d}.mp4"
            if item["demo"]:
                render_demo_segment(lang, out, tmp)
            else:
                render_slide_segment(images[item["slide"] - 1], item["dur"], out, tmp)
            segments.append(out)
        result = ROOT / f"pitch-screen-{lang}.mp4"
        # concat_segments пишет список относительными именами и запускается из
        # каталога результата, поэтому склеиваем внутри tmp и переносим.
        concat_segments(segments, tmp / result.name)
        shutil.move(str(tmp / result.name), str(result))
        print(f"Готово -> {result}")
        return result
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="Экранная часть питч-видео (слайды + демо)")
    ap.add_argument("--lang", choices=["ru", "en"], default=None, help="язык (по умолчанию оба)")
    args = ap.parse_args()
    for lang in [args.lang] if args.lang else ["ru", "en"]:
        build(lang)


if __name__ == "__main__":
    main()
