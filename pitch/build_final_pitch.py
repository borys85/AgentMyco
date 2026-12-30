"""Сборка финального питч-видео: экранная часть + камера выступающего (PiP).

Берёт бесшумную экранную часть (pitch-screen-<lang>.mp4) и запись камеры
(camera-<lang>.mp4), накладывает камеру в правый нижний угол и подставляет
звук камеры как единственный аудиоканал.

Длительность записи подгоняется под экранную часть через atempo (скорость с
сохранением тона), чтобы итог укладывался в регламент жюри (≤ 6:00 вместе с
демо) и речь шла по таймлайну слайдов. Аудио нормализуется до -16 LUFS.

Запуск:
  python pitch/build_final_pitch.py            # RU и EN
  python pitch/build_final_pitch.py --lang ru  # только RU
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from build_video import FFMPEG, H, W  # noqa: E402

#: Параметры PiP: размер окна камеры и отступ от края кадра.
PIP_W, PIP_H = 400, 225
MARGIN = 32
BORDER = 3  # тонкая рамка вокруг окна камеры
BORDER_COLOR = "0xCCCCCC"


def probe_duration(path: Path) -> float:
    """Длительность медиафайла в секундах через ffprobe."""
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


def fmt_time(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def build(lang: str) -> Path:
    screen = ROOT / f"pitch-screen-{lang}.mp4"
    camera = ROOT / f"camera-{lang}.mp4"
    for path in (screen, camera):
        if not path.exists():
            sys.exit(f"Нет файла: {path}")

    screen_dur = probe_duration(screen)
    cam_dur = probe_duration(camera)
    factor = cam_dur / screen_dur
    print(f"Питч ({lang}): экран {fmt_time(screen_dur)}, камера {fmt_time(cam_dur)}")
    print(f"  ускорение камеры: {factor:.3f}x -> итог {fmt_time(screen_dur)}")
    if factor > 1.3:
        print(f"  ВНИМАНИЕ: ускорение {factor:.2f}x заметное — речь будет быстрой")

    out = ROOT / f"pitch-final-{lang}.mp4"
    # Камера -> PiP с рамкой; поверх экрана в правом нижнем углу.
    # Аудио камеры: ускорение под длительность экрана + нормализация громкости.
    filter_complex = (
        f"[1:v]scale={PIP_W}:{PIP_H},"
        f"pad={PIP_W + 2 * BORDER}:{PIP_H + 2 * BORDER}:"
        f"{BORDER}:{BORDER}:color={BORDER_COLOR},"
        f"setpts=PTS/{factor:.6f}[cam];"
        f"[0:v][cam]overlay=x=W-w-{MARGIN}:y=H-h-{MARGIN}[v];"
        f"[1:a]atempo={factor:.6f},"
        f"loudnorm=I=-16:TP=-1.5:LRA=11[a]"
    )
    cmd = [
        FFMPEG,
        "-y",
        "-i",
        str(screen),
        "-i",
        str(camera),
        "-filter_complex",
        filter_complex,
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "20",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-movflags",
        "+faststart",
        str(out),
    ]
    subprocess.run(cmd, check=True)
    final_dur = probe_duration(out)
    print(f"Готово -> {out}  ({fmt_time(final_dur)}, {final_dur:.1f} с)")
    if final_dur > 360:
        print("  ВНИМАНИЕ: итог длиннее 6:00 — превышен регламент!")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="Финальное питч-видео (экран + камера PiP)")
    ap.add_argument("--lang", choices=["ru", "en"], default=None, help="язык (по умолчанию оба)")
    args = ap.parse_args()
    for lang in [args.lang] if args.lang else ["ru", "en"]:
        build(lang)


if __name__ == "__main__":
    main()