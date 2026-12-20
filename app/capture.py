"""Захват экрана, подготовка JPEG для vision-модели и «подпись» кадра для авто-режима."""

from __future__ import annotations

import ctypes
import io
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any

import mss
from PIL import Image, ImageChops, ImageStat

from .winapi import IS_WINDOWS

SIGNATURE_SIZE = (96, 54)
_MONITOR_CACHE_TTL = 2.0

_TLS = threading.local()
_MONITORS_LOCK = threading.Lock()
_MONITORS_CACHE: tuple[float, list[dict[str, int]]] = (0.0, [])


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    _MONITOR_DEFAULTTONEAREST = 2
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HANDLE
    _user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    _user32.MonitorFromPoint.restype = wintypes.HANDLE
    _user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MONITORINFO)]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
    _CURRENT_PID = int(ctypes.windll.kernel32.GetCurrentProcessId())
else:  # pragma: no cover
    _user32 = None
    _CURRENT_PID = 0


@dataclass
class PreparedCapture:
    jpeg: bytes
    width: int
    height: int
    raw_width: int
    raw_height: int
    signature: Image.Image


def _get_mss() -> mss.MSS:
    """Переиспользуемый экземпляр mss.MSS на поток (экономит создание GDI DC)."""
    sct = getattr(_TLS, "sct", None)
    if sct is None:
        sct = mss.MSS()
        _TLS.sct = sct
    return sct


def close_thread_mss() -> None:
    """Закрыть кэшированный mss.MSS текущего потока (при остановке фонового потока)."""
    sct = getattr(_TLS, "sct", None)
    if sct is not None:
        _TLS.sct = None
        try:
            sct.close()
        except Exception:
            pass


def _monitor_bounds(mon: dict[str, Any]) -> tuple[int, int, int, int]:
    left = int(mon["left"])
    top = int(mon["top"])
    return left, top, left + int(mon["width"]), top + int(mon["height"])


def get_monitors(force: bool = False) -> list[tuple[int, int, int, int]]:
    """Список прямоугольников отдельных мониторов [(left, top, right, bottom), ...]."""
    global _MONITORS_CACHE
    now = time.monotonic()
    with _MONITORS_LOCK:
        cached_at, cached = _MONITORS_CACHE
        if not force and cached and now - cached_at < _MONITOR_CACHE_TTL:
            return [_monitor_bounds(m) for m in cached]
    try:
        sct = _get_mss()
        raw = [dict(m) for m in sct.monitors]
    except Exception:
        close_thread_mss()
        try:
            sct = _get_mss()
            raw = [dict(m) for m in sct.monitors]
        except Exception:
            return [(0, 0, 1920, 1080)]
    individual = raw[1:] if len(raw) > 1 else raw
    with _MONITORS_LOCK:
        _MONITORS_CACHE = (now, individual)
    return [_monitor_bounds(m) for m in individual]


def get_active_monitor_bounds() -> tuple[int, int, int, int] | None:
    """Прямоугольник монитора с активным окном (или курсором, если в фокусе оверлей)."""
    if not IS_WINDOWS or _user32 is None:
        return None
    try:
        hmon = None
        fg = _user32.GetForegroundWindow()
        if fg:
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
            if int(pid.value) != _CURRENT_PID:
                hmon = _user32.MonitorFromWindow(fg, _MONITOR_DEFAULTTONEAREST)
        if not hmon:
            pt = wintypes.POINT()
            if _user32.GetCursorPos(ctypes.byref(pt)):
                hmon = _user32.MonitorFromPoint(pt, _MONITOR_DEFAULTTONEAREST)
        if hmon:
            info = _MONITORINFO()
            info.cbSize = ctypes.sizeof(_MONITORINFO)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                rc = info.rcMonitor
                if rc.right > rc.left and rc.bottom > rc.top:
                    return int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)
    except Exception:
        pass
    return None


def _grab_box(region: dict[str, int]) -> Image.Image:
    for attempt in range(2):
        sct = _get_mss()
        try:
            raw = sct.grab(region)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            close_thread_mss()
            if attempt == 1:
                raise
    raise RuntimeError("Не удалось выполнить захват экрана")  # pragma: no cover


def grab_screen(monitor_index: int = 0) -> Image.Image:
    """Снять экран (monitor_index=0 — все мониторы, 1 — основной и т.д.)."""
    sct = _get_mss()
    monitors = sct.monitors
    index = monitor_index if 0 <= monitor_index < len(monitors) else 0
    return _grab_box(monitors[index])


def grab_screen_with_bounds(
    active_only: bool = False,
    bounds: tuple[int, int, int, int] | None = None,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Снять указанную область, активный монитор или весь рабочий стол.

    Возвращает (изображение, (left, top, right, bottom)).
    """
    if bounds is not None:
        left, top, right, bottom = bounds
        region = {"left": left, "top": top, "width": max(1, right - left), "height": max(1, bottom - top)}
        return _grab_box(region), (left, top, left + region["width"], top + region["height"])

    if active_only:
        active = get_active_monitor_bounds()
        if active is not None:
            left, top, right, bottom = active
            region = {"left": left, "top": top, "width": right - left, "height": bottom - top}
            return _grab_box(region), active

    sct = _get_mss()
    mon = sct.monitors[0]
    return _grab_box(mon), _monitor_bounds(mon)


def make_signature(image: Image.Image) -> Image.Image:
    """Маленькое grayscale-изображение для быстрого сравнения кадров."""
    gray = image if image.mode == "L" else image.convert("L")
    return gray.resize(SIGNATURE_SIZE, Image.Resampling.BOX)


def signature_diff(first: Image.Image, second: Image.Image) -> float:
    """Средняя абсолютная разница яркости двух подписей (0..255)."""
    if first.size != second.size:
        second = second.resize(first.size, Image.Resampling.BOX)
    first_l = first if first.mode == "L" else first.convert("L")
    second_l = second if second.mode == "L" else second.convert("L")
    diff = ImageChops.difference(first_l, second_l)
    return float(ImageStat.Stat(diff).mean[0])


def encode_jpeg(
    image: Image.Image,
    max_side: int = 1920,
    quality: int = 82,
    *,
    fast: bool = False,
) -> tuple[bytes, int, int]:
    """Уменьшить снимок до max_side по длинной стороне и сжать в JPEG."""
    img = image if image.mode == "RGB" else image.convert("RGB")
    if max(img.size) > max_side:
        img = img.copy()
        resampling = Image.Resampling.BILINEAR if fast else Image.Resampling.HAMMING
        img.thumbnail((max_side, max_side), resampling)
    buf = io.BytesIO()
    # subsampling=2 (4:2:0) сохраняет полное разрешение яркости (чёткий текст),
    # но уменьшает размер файла на ~25% и ускоряет кодирование в ~2 раза.
    img.save(buf, format="JPEG", quality=int(quality), subsampling=2, optimize=False)
    return buf.getvalue(), img.width, img.height


def prepare_capture(
    image: Image.Image,
    max_side: int = 1920,
    quality: int = 82,
    *,
    fast: bool = False,
) -> PreparedCapture:
    img = image if image.mode == "RGB" else image.convert("RGB")
    resized = img
    if max(img.size) > max_side:
        resized = img.copy()
        resampling = Image.Resampling.BILINEAR if fast else Image.Resampling.HAMMING
        resized.thumbnail((max_side, max_side), resampling)
    buf = io.BytesIO()
    resized.save(buf, format="JPEG", quality=int(quality), subsampling=2, optimize=False)
    # Строим подпись из уже уменьшенного кадра — быстрее в разы, результат тот же.
    sig = make_signature(resized)
    return PreparedCapture(
        jpeg=buf.getvalue(),
        width=resized.width,
        height=resized.height,
        raw_width=image.width,
        raw_height=image.height,
        signature=sig,
    )


def describe_capture_mode() -> dict[str, Any]:
    """Диагностика: какие мониторы видит mss."""
    sct = _get_mss()
    return {"monitors": [dict(m) for m in sct.monitors]}
