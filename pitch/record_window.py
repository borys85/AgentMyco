"""Запись окна через PrintWindow: не зависит от z-порядка и DPI.

Захват региона экрана зависит от того, какое окно оказалось сверху: любой
терминал, поднятый во время съёмки, попадает в кадр. PrintWindow рисует
содержимое конкретного окна в память, поэтому кадр всегда содержит продукт,
даже если окно перекрыто.

Для Chrome и других GPU-композитных окон нужен флаг PW_RENDERFULLCONTENT (2):
без него окно отдаёт пустое изображение.

Запуск:
    python pitch/record_window.py --title "AgentMyco Dashboard" --seconds 25 --out x.mp4
"""

from __future__ import annotations

import argparse
import ctypes
import subprocess
import sys
import time
from ctypes import wintypes

from record_region import set_dpi_awareness

# Без DPI-awareness окно рапортует виртуализованный размер (1707x960 вместо
# физических 2560x1440), и PrintWindow отдаёт пустое изображение.
set_dpi_awareness()

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

PW_RENDERFULLCONTENT = 0x00000002
BI_RGB = 0
DIB_RGB_COLORS = 0
SRCCOPY = 0x00CC0020


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def find_window(title: str) -> int:
    """HWND самого крупного видимого окна, в заголовке которого есть ``title``.

    Совпадений бывает несколько (подсказки, превью панели задач), поэтому
    выбираем окно с наибольшей площадью, а не первое найденное.
    """
    found: list[int] = []
    proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if title.lower() in buffer.value.lower():
            found.append(hwnd)
        return True

    user32.EnumWindows(proto(callback), 0)

    def area(hwnd: int) -> int:
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return 0
        return max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)

    return max(found, key=area) if found else 0


def grab(hwnd: int) -> tuple[bytes, int, int] | None:
    """Кадр окна в формате BGRA (сверху вниз)."""
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None

    window_dc = user32.GetWindowDC(hwnd)
    if not window_dc:
        return None
    memory_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    gdi32.SelectObject(memory_dc, bitmap)

    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    # Отрицательная высота — строки сверху вниз, как ждёт ffmpeg.
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = BI_RGB

    printed = user32.PrintWindow(hwnd, memory_dc, PW_RENDERFULLCONTENT)
    if not printed:
        gdi32.BitBlt(memory_dc, 0, 0, width, height, window_dc, 0, 0, SRCCOPY)

    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(info), DIB_RGB_COLORS)

    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory_dc)
    user32.ReleaseDC(hwnd, window_dc)
    return buffer.raw, width, height


def main() -> int:
    parser = argparse.ArgumentParser(description="Запись окна через PrintWindow")
    parser.add_argument("--title", required=True)
    parser.add_argument("--seconds", type=float, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fps", type=int, default=15)
    args = parser.parse_args()

    hwnd = find_window(args.title)
    if not hwnd:
        sys.stderr.write(f"Окно '{args.title}' не найдено\n")
        return 1

    # Первый кадр нужен, чтобы узнать размер окна и запустить ffmpeg.
    first = None
    deadline = time.time() + 10
    while time.time() < deadline:
        first = grab(hwnd)
        if first and first[1] > 100 and first[2] > 100:
            break
        time.sleep(0.2)
    if not first:
        sys.stderr.write("Не удалось получить кадр окна\n")
        return 1

    import imageio_ffmpeg

    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    _, width, height = first
    # Размер кадра должен быть чётным: libx264 не кодирует нечётные стороны.
    width -= width % 2
    height -= height % 2
    print(f"window hwnd={hwnd} {width}x{height} fps={args.fps}")

    command = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "bgra",
        "-s",
        f"{width}x{height}",
        "-r",
        str(args.fps),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "20",
        "-pix_fmt",
        "yuv420p",
        args.out,
    ]
    proc = subprocess.Popen(command, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    frames = 0
    started = time.time()
    try:
        while time.time() - started < args.seconds:
            frame = grab(hwnd)
            if frame is None:
                break
            data, frame_width, frame_height = frame
            if frame_width != width or frame_height != height:
                # Окно изменило размер посреди записи — добиваем кадр до прежнего.
                data = data[: width * height * 4].ljust(width * height * 4, b"\x00")
            else:
                data = data[: width * height * 4]
            # PrintWindow большого окна консоли может не успевать за 1/fps.
            # Если просто писать по кадру на итерацию, видео получится ускоренным
            # (кадры «убегают» от реального времени). Поэтому добиваем отставание
            # повторами последнего кадра: длительность ролика равна времени съёмки.
            slot = int((time.time() - started) * args.fps) + 1
            repeat = max(1, slot - frames)
            for _ in range(repeat):
                proc.stdin.write(data)
                frames += 1
            target = started + frames / args.fps
            delay = target - time.time()
            if delay > 0:
                time.sleep(delay)
    finally:
        proc.stdin.close()
        proc.wait()

    if proc.returncode != 0:
        sys.stderr.write("ffmpeg завершился с ошибкой\n")
        return proc.returncode
    print(f"OK frames={frames} -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
