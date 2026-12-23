"""Сборка закадровой дорожки из записанных абзацев и подмешивание в видео.

Запись:  powershell -ExecutionPolicy Bypass -File pitch/record_voice.ps1 -Lang ru
         -> pitch/_voice/ru/p_01.wav ... p_08.wav
Сборка:  python pitch/build_voice.py --lang ru
         -> pitch/voice-ru.wav (дорожка по таймлайну видео)
         -> pitch/video-ru.srt (таймкоды по фактической речи)
         -> pitch/video-ru.mp4 (видео с голосом)

Каждый абзац ставится на старт своего сегмента видео (абзац 1 — вступление на
титул, абзац 2 — встык за ним на Incident, абзац 3 — на Agents, абзац 4 — на
Context, абзац 5 — на терминал, абзац 6 — встык за 5-м (второй инцидент в том
же терминале), абзац 7 — на деградацию, абзац 8 — на Audit, абзац 9 — на
финальную карточку).
"""

from __future__ import annotations

import argparse
import shutil
import sys
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from build_srt import (  # noqa: E402
    PARAGRAPHS_EN,
    PARAGRAPHS_RU,
    _wrap_cue,
    fmt_time,
    split_into_cues,
)
from build_video import FFMPEG, mix_voice  # noqa: E402
from shots import build_shots  # noqa: E402

SAMPLE_RATE = 44100
SAMPLE_WIDTH = 2  # 16 бит
LEAD_IN = 0.3  # пауза перед первым абзацем (титульная карточка)
GAP = 0.4  # пауза между абзацами, стоящими встык (абзацы 4 и 5)
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"

#: Абзац -> сегмент, на старте которого он звучит. None — встык за предыдущим.
#: Сегменты build_shots: 0 титул, 1 incident, 2 agents, 3 context, 4 terminal,
#: 5 degraded, 6 audit, 7 pytest, 8 финальная карточка.
ANCHOR_SEGMENT = (0, None, 2, 3, 4, None, 5, 6, 8)

#: Окно, в которое абзац должен уложиться: (первый сегмент, последний сегмент).
WINDOW_SPAN = {
    0: (0, 1),
    1: (0, 1),
    2: (2, 2),
    3: (3, 3),
    4: (4, 4),
    5: (4, 4),
    6: (5, 5),
    7: (6, 7),
    8: (8, 8),
}


def segment_windows(shots: list[dict]) -> tuple[list[tuple[float, float]], float]:
    """[(start, end)] для каждого сегмента и общая длительность видео."""
    t = 0.0
    windows: list[tuple[float, float]] = []
    for shot in shots:
        if shot["type"] == "card":
            dur = float(shot["dur"])
        else:
            speed = float(shot.get("speed", 1.0))
            dur = (shot["end"] - shot["start"]) / speed
        windows.append((t, t + dur))
        t += dur
    return windows, t


def schedule(
    durations: list[float], windows: list[tuple[float, float]], total: float
) -> list[float]:
    """Стартовые времена абзацев на таймлайне видео."""
    starts: list[float] = []
    for index, dur in enumerate(durations):
        anchor = ANCHOR_SEGMENT[index]
        if anchor is None:
            start = starts[-1] + durations[index - 1] + GAP
        else:
            start = windows[anchor][0] + (LEAD_IN if anchor == 0 else 0.0)
        starts.append(min(start, max(total - dur, 0.0)))
    return starts


def _run(cmd: list[str]) -> None:
    import subprocess

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        sys.exit(f"ffmpeg ошибка: {proc.stderr[-500:]}")


def load_pcm(path: Path, tmp: Path) -> bytes:
    """PCM-данные WAV в формате 44100/16/моно; иной формат конвертируется ffmpeg."""
    with wave.open(str(path), "rb") as wav:
        params = (wav.getnchannels(), wav.getframerate(), wav.getsampwidth())
        data = wav.readframes(wav.getnframes())
    if params == (1, SAMPLE_RATE, SAMPLE_WIDTH):
        return data
    out = tmp / f"{path.stem}_norm.wav"
    _run(
        [
            FFMPEG,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(path),
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(out),
        ]
    )
    with wave.open(str(out), "rb") as wav:
        return wav.readframes(wav.getnframes())


def build_track(pcms: list[bytes], starts: list[float], total: float, out: Path) -> None:
    """Кладёт PCM абзацев на таймлайн: тишина между ними, обрезка по концу видео."""
    track = bytearray(int(total * SAMPLE_RATE) * SAMPLE_WIDTH)
    for data, start in zip(pcms, starts, strict=True):
        offset = int(start * SAMPLE_RATE) * SAMPLE_WIDTH
        if offset >= len(track):
            continue
        data = data[: len(track) - offset]
        track[offset : offset + len(data)] = data
    with wave.open(str(out), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(SAMPLE_WIDTH)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(bytes(track))


def build_timed_srt(paragraphs: list[str], starts: list[float], durations: list[float]) -> str:
    """SRT по фактическим временам абзацев: реплики делят окно абзаца."""
    blocks: list[str] = []
    number = 0
    for para, start, dur in zip(paragraphs, starts, durations, strict=True):
        cues = split_into_cues([para])
        total_chars = sum(len(cue) for cue in cues) or 1
        t = start
        for cue in cues:
            share = dur * len(cue) / total_chars
            number += 1
            blocks.append(f"{number}\n{fmt_time(t)} --> {fmt_time(t + share)}\n{_wrap_cue(cue)}\n")
            t += share
    return "\n".join(blocks)


def main() -> None:
    ap = argparse.ArgumentParser(description="Сборка закадровой дорожки и видео с голосом")
    ap.add_argument("--lang", choices=["ru", "en"], default="ru")
    ap.add_argument(
        "--voice-dir", default=None, help="каталог с p_NN.wav (по умолчанию _voice/<lang>)"
    )
    ap.add_argument(
        "--video", default=None, help="видео без голоса (по умолчанию video-<lang>-draft.mp4)"
    )
    ap.add_argument("--out", default=None, help="итоговое видео (по умолчанию video-<lang>.mp4)")
    ap.add_argument("--no-mix", action="store_true", help="только собрать дорожку и SRT")
    ap.add_argument("--keep-tmp", action="store_true", help="не удалять временные файлы")
    args = ap.parse_args()

    paragraphs = PARAGRAPHS_RU if args.lang == "ru" else PARAGRAPHS_EN
    voice_dir = Path(args.voice_dir) if args.voice_dir else ROOT / "_voice" / args.lang
    video = Path(args.video) if args.video else ROOT / f"video-{args.lang}-draft.mp4"
    out_video = Path(args.out) if args.out else ROOT / f"video-{args.lang}.mp4"
    voice_wav = ROOT / f"voice-{args.lang}.wav"
    srt_out = ROOT / f"video-{args.lang}.srt"

    files = [voice_dir / f"p_{index + 1:02d}.wav" for index in range(len(paragraphs))]
    missing = [path.name for path in files if not path.exists()]
    if missing:
        sys.exit(
            f"Не хватает записанных абзацев в {voice_dir}: {', '.join(missing)}.\n"
            f"Запустите: powershell -ExecutionPolicy Bypass -File pitch/record_voice.ps1 "
            f"-Lang {args.lang}"
        )

    tmp = ROOT / "_voice_tmp"
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir()

    pcms = [load_pcm(path, tmp) for path in files]
    durations = [len(data) / (SAMPLE_RATE * SAMPLE_WIDTH) for data in pcms]

    windows, total = segment_windows(build_shots(args.lang))
    starts = schedule(durations, windows, total)

    print(f"Таймлайн ({args.lang}, видео {total:.1f} с):")
    for index, (start, dur) in enumerate(zip(starts, durations, strict=True)):
        first, last = WINDOW_SPAN[index]
        win_start, win_end = windows[first][0], windows[last][1]
        end = start + dur
        flag = "" if end <= win_end + 0.05 else f"  ! выходит за окно на {end - win_end:.1f} с"
        window = f"{win_start:.1f}-{win_end:.1f}"
        print(f"  абзац {index + 1}: {start:6.1f} -> {end:6.1f}  (окно {window}){flag}")

    build_track(pcms, starts, total, voice_wav)
    print(f"Дорожка -> {voice_wav}")

    srt_out.write_text(build_timed_srt(paragraphs, starts, durations), encoding="utf-8")
    print(f"SRT -> {srt_out}")

    if not args.no_mix:
        if not video.exists():
            hint = f"python pitch/build_video.py --lang {args.lang}"
            sys.exit(f"Видео не найдено: {video} (соберите черновик: {hint})")
        mix_voice(video, voice_wav, out_video, af=LOUDNORM)
        print(f"Видео с голосом -> {out_video}")

    if not args.keep_tmp:
        shutil.rmtree(tmp)
    print("Готово.")


if __name__ == "__main__":
    main()
