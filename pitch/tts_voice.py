"""Озвучка закадрового текста мужским голосом по абзацам.

Два движка:
  piper (по умолчанию) — офлайн, стабильный: модели лежат в pitch/_voice/models/
      ru_RU-ruslan-medium.onnx (мужской), en_US-ryan-high.onnx (мужской);
  edge — онлайн-голоса Microsoft (ru-RU-DmitryNeural / en-US-AndrewMultilingualNeural),
      но сервис периодически рвёт соединение.

Запуск:
  python pitch/tts_voice.py --lang ru
  python pitch/tts_voice.py --lang en
  python pitch/tts_voice.py --lang ru --engine edge

Результат: pitch/_voice/<lang>/p_01.wav ... p_09.wav (44100 Гц, моно, 16 бит) —
тот же формат, что пишет record_voice.ps1, поэтому дальше сразу:
  python pitch/build_voice.py --lang ru
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from build_srt import PARAGRAPHS_EN, PARAGRAPHS_RU  # noqa: E402
from build_video import FFMPEG  # noqa: E402

MODELS_DIR = ROOT / "_voice" / "models"

#: Офлайн-модели piper (мужские голоса).
PIPER_MODEL = {
    "ru": MODELS_DIR / "ru_RU-ruslan-medium.onnx",
    "en": MODELS_DIR / "en_US-ryan-high.onnx",
}

#: Мужские голоса edge-tts по умолчанию для каждого языка.
DEFAULT_VOICE = {
    "ru": "ru-RU-DmitryNeural",
    "en": "en-US-AndrewMultilingualNeural",
}


def _piper_paragraph(text: str, model: Path, tmp: Path, length_scale: float) -> bytes:
    """Озвучка абзаца piper -> PCM 44100/16/моно."""
    txt = tmp / "para.txt"
    raw = tmp / "para.wav"
    txt.write_text(text, encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "piper",
        "-m",
        str(model),
        "-i",
        str(txt),
        "-f",
        str(raw),
        "--length-scale",
        str(length_scale),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        sys.exit(f"piper ошибка: {proc.stderr[-500:]}")
    return _to_pcm(raw, tmp)


async def _synth(text: str, voice: str, rate: str, mp3: Path, attempts: int = 10) -> None:
    """Синтез одной фразы с повторами: сервис периодически рвёт соединение."""
    import edge_tts

    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            communicate = edge_tts.Communicate(text, voice, rate=rate)
            await communicate.save(str(mp3))
            if mp3.exists() and mp3.stat().st_size > 0:
                return
        except Exception as error:  # noqa: BLE001
            last = error
        await asyncio.sleep(0.6 * attempt)
    raise RuntimeError(f"edge-tts не ответил после {attempts} попыток: {last}")


def _sentences(text: str) -> list[str]:
    """Режет абзац на предложения (граница — . ! ? … + пробел)."""
    out: list[str] = []
    cur = ""
    for i, ch in enumerate(text):
        cur += ch
        if ch in ".!?…" and i + 1 < len(text) and text[i + 1] == " ":
            out.append(cur.strip())
            cur = ""
    if cur.strip():
        out.append(cur.strip())
    return [s for s in out if s]


def _to_pcm(mp3: Path, tmp: Path) -> bytes:
    """Аудиофайл (mp3/wav) -> PCM 44100/16/моно (сырые сэмплы)."""
    wav = tmp / f"{mp3.stem}_44.wav"
    cmd = [
        FFMPEG,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(mp3),
        "-ac",
        "1",
        "-ar",
        "44100",
        "-c:a",
        "pcm_s16le",
        str(wav),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        sys.exit(f"ffmpeg ошибка: {proc.stderr[-400:]}")
    with wave.open(str(wav), "rb") as handle:
        return handle.readframes(handle.getnframes())


def _synthesize_paragraph(text: str, voice: str, rate: str, tmp: Path) -> bytes:
    """Абзац по предложениям: каждое с повторами, между ними пауза 0.25 с."""
    silence = b"\x00\x00" * int(44100 * 0.25)
    chunks: list[bytes] = []
    for index, sentence in enumerate(_sentences(text), start=1):
        mp3 = tmp / f"s_{index:02d}.mp3"
        asyncio.run(_synth(sentence, voice, rate, mp3))
        chunks.append(_to_pcm(mp3, tmp))
    return silence.join(chunks)


def main() -> None:
    ap = argparse.ArgumentParser(description="Озвучка абзацев мужским голосом")
    ap.add_argument("--lang", choices=["ru", "en"], default="ru")
    ap.add_argument("--engine", choices=["piper", "edge"], default="piper")
    ap.add_argument("--voice", default=None, help="голос edge-tts (по умолчанию мужской для языка)")
    ap.add_argument("--rate", default="+0%", help="темп edge-tts, например +10%% или -5%%")
    ap.add_argument(
        "--length-scale",
        type=float,
        default=1.0,
        help="piper: длина речи (1.0 — обычная, 1.1 — медленнее, 0.9 — быстрее)",
    )
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--force", action="store_true", help="перезаписать уже готовые абзацы")
    args = ap.parse_args()

    paragraphs = PARAGRAPHS_RU if args.lang == "ru" else PARAGRAPHS_EN
    out_dir = Path(args.out_dir) if args.out_dir else ROOT / "_voice" / args.lang
    out_dir.mkdir(parents=True, exist_ok=True)

    if args.engine == "piper":
        model = PIPER_MODEL[args.lang]
        if not model.exists():
            sys.exit(f"Модель piper не найдена: {model}")
        voice = model.name
    else:
        voice = args.voice or DEFAULT_VOICE[args.lang]

    tmp = Path(tempfile.mkdtemp(prefix="tts_"))
    try:
        for index, text in enumerate(paragraphs, start=1):
            wav = out_dir / f"p_{index:02d}.wav"
            if wav.exists() and wav.stat().st_size > 1000 and not args.force:
                print(f"  [{index}/{len(paragraphs)}] {wav.name}: уже есть — пропуск", flush=True)
                continue
            if args.engine == "piper":
                pcm = _piper_paragraph(text, model, tmp, args.length_scale)
            else:
                pcm = _synthesize_paragraph(text, voice, args.rate, tmp)
            with wave.open(str(wav), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(44100)
                handle.writeframes(pcm)
            seconds = len(pcm) / (44100 * 2)
            print(
                f"  [{index}/{len(paragraphs)}] {wav.name}: {seconds:.1f} с ({voice})", flush=True
            )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"Готово: {out_dir} ({len(paragraphs)} абзацев, голос {voice})")
    print(f"Дальше: python pitch/build_voice.py --lang {args.lang}")


if __name__ == "__main__":
    main()
