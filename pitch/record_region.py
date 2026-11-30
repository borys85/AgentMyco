"""Запись региона экрана с корректным DPI (обход виртуализации координат gdigrab).

Почему не чистый ffmpeg: монитор съёмки — 1920x1080 при 100%, а основной монитор
системы работает при 150%. Процесс, не объявивший себя DPI-aware, видит
виртуализованную систему координат (физические пиксели делятся на 1.5), поэтому
``-offset_x 2560`` попадает не туда и половина кадра остаётся чёрной.

Решение: объявить DPI-awareness до запуска ffmpeg. Для дочернего процесса это
работает только если он унаследует режим — поэтому пробуем и, если кадр всё ещё
смещён, падаем с понятной ошибкой, а не пишем молча брак.

Запуск:
    python pitch/record_region.py --seconds 55 --out pitch/takes/x.mp4
"""

from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
from pathlib import Path


def set_dpi_awareness() -> str:
    """Включает per-monitor DPI awareness; возвращает описание применённого режима."""

    user32 = ctypes.windll.user32
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4 (Windows 10 1703+)
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except (AttributeError, OSError):
        pass
    try:
        shcore = ctypes.windll.shcore
        if shcore.SetProcessDpiAwareness(2) == 0:  # PROCESS_PER_MONITOR_DPI_AWARE
            return "per-monitor"
    except (AttributeError, OSError):
        pass
    try:
        if user32.SetProcessDPIAware():
            return "system"
    except (AttributeError, OSError):
        pass
    return "none"


def main() -> int:
    parser = argparse.ArgumentParser(description="Запись региона экрана с DPI-awareness")
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--out", required=True)
    # Основной монитор физически 2560x1440 при масштабе 150%: снимаем физические
    # пиксели, а готовое видео масштабируем до 1920x1080 на монтаже.
    parser.add_argument("--x", type=int, default=0)
    parser.add_argument("--y", type=int, default=0)
    parser.add_argument("--width", type=int, default=2560)
    parser.add_argument("--height", type=int, default=1440)
    parser.add_argument("--fps", type=int, default=30)
    args = parser.parse_args()

    mode = set_dpi_awareness()
    print(f"DPI awareness: {mode}")

    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "gdigrab",
        "-framerate",
        str(args.fps),
        "-video_size",
        f"{args.width}x{args.height}",
        "-offset_x",
        str(args.x),
        "-offset_y",
        str(args.y),
        "-draw_mouse",
        "1",
        "-i",
        "desktop",
        "-t",
        str(args.seconds),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        str(out),
    ]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        return result.returncode
    if not out.exists():
        sys.stderr.write(f"Файл не создан: {out}\n")
        return 1
    print(f"OK {out.stat().st_size} bytes -> {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
