"""Сборка демо-видео AgentMyco из снятых дублей.

Конвейер (три прохода ffmpeg):
  1. Каждый сегмент рендерится в нормализованный intermediat 1920x1080@30 fps
     (yuv420p, без звука). Реальные дубли обрезаются и масштабируются с
     паддингом; титульная и финальная плашки генерируются из color-источника.
     Плашки с цифрами вжигаются на этом же шаге (локальный тайминг сегмента).
  2. Сегменты склеиваются concat-деmuxer'ом (формат уже одинаковый).
  3. Опционально поверх подмешивается закадровый голос (--voice).

Почему так, а не одним filter_complex: разнородные входы (15/30 fps, разные
разрешения) проще выровнять по отдельности, а глобальный filtergraph с
кириллицей и Unicode-стрелками ловит проблемы кодировки на Windows. Плашки
задаются локально для сегмента — не нужно считать абсолютный таймлайн.

Запуск:
  python pitch/build_video.py                 # RU-черновик без голоса
  python pitch/build_video.py --lang en       # EN-черновик (тот же видеоряд)
  python pitch/build_video.py --voice voice/ru.wav
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

# --- Расположение ffmpeg ---------------------------------------------------
# winget ставит ffmpeg в пакетный каталог и не всегда добавляет его в PATH
# текущего процесса, поэтому ищем явно: сначала PATH, затем известное место.
_FFMPEG_PKG = (
    "Microsoft/WinGet/Packages/Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe/"
    "ffmpeg-9.1-full_build/bin/ffmpeg.exe"
)
_FFMPEG_FALLBACK = Path(os.environ.get("LOCALAPPDATA", "")) / _FFMPEG_PKG


def find_ffmpeg() -> str:
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    if _FFMPEG_FALLBACK.exists():
        return str(_FFMPEG_FALLBACK)
    sys.exit("ffmpeg не найден: установите (winget install Gyan.FFmpeg) или задайте PATH")


FFMPEG = find_ffmpeg()

# Каталог с дублями. Шрифты копируются в _build_tmp/fonts и подключаются
# относительным путём: абсолютный путь C:/... содержит двоеточие, которое
# filtergraph ffmpeg принимает за разделитель опций drawtext (даже в кавычках).
ROOT = Path(__file__).resolve().parent  # pitch/
TAKES = ROOT / "takes"
FONT_REL = "fonts/arial.ttf"
FONT_BOLD_REL = "fonts/arialbd.ttf"
FONT_SRC = Path("C:/Windows/Fonts")

# Целевой формат выхода (по ТЗ сценария: 1920x1080, 30 fps, H.264).
W, H, FPS = 1920, 1080, 30

# Список сегментов (порядок, длительности, цифры, текст карточек) вынесен в
# shots.py — общий для RU и EN сборок. Видеоряд одинаков, различается только
# текст титульной/финальной карточки (задаётся параметром language).
from shots import build_demo_shots, build_shots  # noqa: E402


def run(cmd: list[str], cwd: Path | None = None) -> None:
    """Запуск ffmpeg. cwd задаёт каталог, откуда относительный путь к шрифту."""
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd else None,
    )
    if proc.returncode != 0:
        sys.exit(f"ffmpeg failed:\n{' '.join(cmd)}\n\n{proc.stderr[-3000:]}")


def copy_fonts(tmp: Path) -> None:
    """Копирует Arial в _build_tmp/fonts — для относительного fontfile без двоеточия."""
    fonts = tmp / "fonts"
    fonts.mkdir(exist_ok=True)
    for name in ("arial.ttf", "arialbd.ttf"):
        src = FONT_SRC / name
        if not src.exists():
            sys.exit(f"Шрифт не найден: {src}")
        shutil.copyfile(src, fonts / name)


def drawtext_filter(
    text: str,
    x: str,
    y: str,
    size: int,
    color: str,
    at: float | None = None,
    dur: float | None = None,
    bold: bool = False,
) -> str:
    """Один drawtext с экранированием спецсимволов filtergraph.

    Экранируем : \\ ' и % — иначе фильтр-парсер ffmpeg их съедает.
    """
    safe = text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'").replace("%", "\\%")
    font = FONT_BOLD_REL if bold else FONT_REL
    parts = [
        f"fontfile='{font}'",
        f"text='{safe}'",
        f"fontsize={size}",
        f"fontcolor={color}",
        f"x={x}",
        f"y={y}",
    ]
    if at is not None:
        end = at + (dur if dur is not None else 5)
        parts.append(f"enable='between(t,{at},{end})'")
    return "drawtext=" + ":".join(parts)


def render_take(shot: dict, out: Path, tmp: Path) -> None:
    """Рендер реального дубля: обрезка -> нормализация -> замедление -> плашки."""
    src = TAKES / f"{shot['file']}.mp4"
    speed = float(shot.get("speed", 1.0))
    vf = [
        f"scale={W}:{H}:force_original_aspect_ratio=decrease",
        f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2:color=black",
        f"fps={FPS}",
        "setsar=1",
        "format=yuv420p",
    ]
    if speed != 1.0:
        # setpts растягивает таймстемпы, fps пересэмплирует на постоянные 30 кадров.
        vf += [f"setpts=PTS/{speed}", f"fps={FPS}"]
    # Плашки задаются в времени исходного дубля: при замедлении масштабируем.
    time_scale = 1.0 / speed
    for cap in shot.get("captions", []):
        vf.append(
            drawtext_filter(
                cap["text"],
                "(w-text_w)/2",
                "h-th-60",
                44,
                "#E6EDF3",
                at=cap["at"] * time_scale,
                dur=cap["dur"] * time_scale if cap.get("dur") is not None else None,
                bold=True,
            )
        )
    cmd = [
        FFMPEG,
        "-y",
        "-ss",
        str(shot["start"]),
        "-to",
        str(shot["end"]),
        "-i",
        str(src),
        "-vf",
        ",".join(vf),
        "-an",  # звука в дублях нет, но на случай записей с системным звуком
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        str(out),
    ]
    run(cmd, tmp)


def render_card(shot: dict, out: Path, tmp: Path) -> None:
    """Рендер генерируемой плашки из цветного источника."""
    dur = shot["dur"]
    lines: list[tuple[str, int, str]] = shot["lines"]
    # Распределяем строки по вертикали: заголовок выше, подпись ниже.
    total_h = sum(size for _, size, _ in lines)
    y = (H - total_h) // 2 - 40
    vf = ["format=yuv420p"]
    for text, size, color in lines:
        vf.append(drawtext_filter(text, "(w-text_w)/2", str(y), size, color, bold=(size >= 80)))
        y += size + 30
    cmd = [
        FFMPEG,
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=0x0D1117:s={W}x{H}:r={FPS}:d={dur}",
        "-vf",
        ",".join(vf),
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-t",
        str(dur),
        str(out),
    ]
    run(cmd, tmp)


def concat_segments(segments: list[Path], out: Path) -> None:
    """Склейка нормализованных сегментов concat-деmuxer'ом.

    Пути в списке — относительные имена (сегменты лежат в tmp), запускаем с
    cwd=tmp: абсолютный путь C:/... с двоеточием concat-деmuxer ест плохо.
    """
    listfile = out.parent / "concat_list.txt"
    with open(listfile, "w", encoding="utf-8") as f:
        for seg in segments:
            f.write(f"file '{seg.name}'\n")
    cmd = [
        FFMPEG,
        "-y",
        "-f",
        "concat",
        "-safe",
        "0",
        "-i",
        listfile.name,
        "-c",
        "copy",
        out.name,
    ]
    run(cmd, out.parent)


def mix_voice(video: Path, voice: Path, out: Path, af: str | None = None) -> None:
    """Подмешивает закадровый голос поверх видео (видео без звука).

    ``af`` — аудиофильтр ffmpeg (например, loudnorm для выравнивания громкости).
    """
    cmd = [
        FFMPEG,
        "-y",
        "-i",
        str(video),
        "-i",
        str(voice),
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-c:v",
        "copy",
    ]
    if af:
        cmd += ["-af", af]
    cmd += [
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-shortest",
        str(out),
    ]
    run(cmd)


def main() -> None:
    ap = argparse.ArgumentParser(description="Сборка демо-видео AgentMyco")
    ap.add_argument("--lang", choices=["ru", "en"], default="ru", help="язык карточек и подписей")
    ap.add_argument(
        "--demo",
        action="store_true",
        help="короткая демо-раскладка ≤ 2 мин (без голоса, real-time) для чемпионата",
    )
    ap.add_argument("--voice", help="путь к закадровому голосу (wav/mp3), подмешивается поверх")
    ap.add_argument(
        "--out", default=None, help="итоговый файл (по умолчанию video-<lang>-draft.mp4)"
    )
    ap.add_argument("--keep-tmp", action="store_true", help="не удалять промежуточные сегменты")
    args = ap.parse_args()

    shots = build_demo_shots(args.lang) if args.demo else build_shots(args.lang)
    suffix = "demo-" if args.demo else ""
    out_path = Path(args.out) if args.out else ROOT / f"video-{suffix}{args.lang}-draft.mp4"

    tmp = ROOT / "_build_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()
    copy_fonts(tmp)

    segments: list[Path] = []
    for i, shot in enumerate(shots):
        out = tmp / f"seg_{i:02d}.mp4"
        if shot["type"] == "take":
            render_take(shot, out, tmp)
        else:
            render_card(shot, out, tmp)
        segments.append(out)
        kind = "дубль" if shot["type"] == "take" else "плашка"
        print(f"  [{i + 1}/{len(shots)}] {kind}: {out.name} готов")

    base = tmp / "base_no_voice.mp4"
    concat_segments(segments, base)
    print("Склейка завершена.")

    if args.voice:
        voice = Path(args.voice)
        if not voice.exists():
            sys.exit(f"Голос не найден: {voice}")
        mix_voice(base, voice, out_path)
        print(f"Голос подмешан -> {out_path}")
    else:
        # Черновик без голоса: просто переименуем базу в целевой файл.
        shutil.copyfile(base, out_path)
        print(f"Черновик (без голоса) -> {out_path}")

    if not args.keep_tmp:
        shutil.rmtree(tmp)
    print("Готово.")


if __name__ == "__main__":
    main()
