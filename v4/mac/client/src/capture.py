"""Быстрый захват экрана v4: активное окно, активный монитор, выделенная область (Alt+S).

Использует subsampling=0 (4:4:4), чтобы формулы, индексы и цветной код оставались идеально чёткими.
"""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from typing import Any

import mss
from PIL import Image, ImageChops, ImageStat

from .winapi import (
    IS_MACOS,
    IS_WINDOWS,
    get_active_window_rect,
    has_screen_capture_permission,
    open_screen_recording_settings,
    request_screen_capture_permission,
    virtual_screen_bounds,
)


class ScreenCapturePermissionError(RuntimeError):
    """Исключение при отсутствии системного разрешения «Запись экрана» (macOS Screen Recording TCC)."""


_MAC_PERM_PROMPTED = False
_MAC_PERM_MSG = (
    "macOS блокирует захват окон — без разрешения «Запись экрана» система отдаёт только обои рабочего стола.\n\n"
    "Как исправить за 10 секунд:\n"
    "1. Откройте Системные настройки → Конфиденциальность и безопасность → Запись экрана.\n"
    "2. Если SystemUIServer уже есть в списке: выделите его → нажмите «–» (минус) → затем «+» → выберите /Applications/SystemUIServer.app.\n"
    "3. Если его нет: нажмите «+» → выберите /Applications/SystemUIServer.app и включите тумблер.\n"
    "4. Полностью перезапустите NO ITMO (кнопка ✕ или Cmd+Q) и нажмите F8 снова."
)

if IS_WINDOWS:
    from ctypes import wintypes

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
    bounds: tuple[int, int, int, int]
    signature: Image.Image


def _get_mss() -> mss.MSS:
    sct = getattr(_TLS, "sct", None)
    if sct is None:
        sct = mss.MSS()
        _TLS.sct = sct
    return sct


def close_thread_mss() -> None:
    sct = getattr(_TLS, "sct", None)
    if sct is not None:
        _TLS.sct = None
        try:
            sct.close()
        except Exception:
            pass


def _mon_rect(mon: dict[str, Any]) -> tuple[int, int, int, int]:
    left = int(mon["left"])
    top = int(mon["top"])
    return left, top, left + int(mon["width"]), top + int(mon["height"])


def get_monitors(force: bool = False) -> list[tuple[int, int, int, int]]:
    global _MONITORS_CACHE
    now = time.monotonic()
    with _MONITORS_LOCK:
        cached_at, cached = _MONITORS_CACHE
        if not force and cached and now - cached_at < _MONITOR_CACHE_TTL:
            return [_mon_rect(m) for m in cached]
    try:
        raw = [dict(m) for m in _get_mss().monitors]
    except Exception:
        close_thread_mss()
        try:
            raw = [dict(m) for m in _get_mss().monitors]
        except Exception:
            return [virtual_screen_bounds()]
    individual = raw[1:] if len(raw) > 1 else raw
    with _MONITORS_LOCK:
        _MONITORS_CACHE = (now, individual)
    return [_mon_rect(m) for m in individual]


def get_active_monitor_bounds() -> tuple[int, int, int, int] | None:
    if IS_MACOS:
        try:
            from .winapi import get_cursor_pos

            pos = get_cursor_pos()
            if pos is not None:
                for rect in get_monitors():
                    if rect[0] <= pos[0] < rect[2] and rect[1] <= pos[1] < rect[3]:
                        return rect
        except Exception:
            pass
        return None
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


def _clamp_to_virtual(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    vl, vt, vr, vb = virtual_screen_bounds()
    l = max(vl, min(vr - 2, rect[0]))
    t = max(vt, min(vb - 2, rect[1]))
    r = max(l + 2, min(vr, rect[2]))
    b = max(t + 2, min(vb, rect[3]))
    return l, t, r, b


def _ensure_mac_screen_permission() -> None:
    """Проверить разрешение «Запись экрана» на macOS перед захватом (не отправлять обои в модель!)."""
    global _MAC_PERM_PROMPTED
    if not IS_MACOS:
        return
    if has_screen_capture_permission():
        return
    if not _MAC_PERM_PROMPTED:
        _MAC_PERM_PROMPTED = True
        try:
            request_screen_capture_permission()
            open_screen_recording_settings()
        except Exception:
            pass
    raise ScreenCapturePermissionError(_MAC_PERM_MSG)


def _grab_rect_screencapture_mac(l: int, t: int, r: int, b: int) -> Image.Image:
    """Резервный захват экрана через нативный `/usr/sbin/screencapture` (поддерживает ScreenCaptureKit в macOS 15 Sequoia)."""
    w = max(2, r - l)
    h = max(2, b - t)
    fd, tmp_path = tempfile.mkstemp(prefix="noitmo_cap_", suffix=".png")
    os.close(fd)
    try:
        res = subprocess.run(
            ["/usr/sbin/screencapture", "-x", "-t", "png", "-R", f"{l},{t},{w},{h}", tmp_path],
            capture_output=True,
            timeout=5,
            check=False,
        )
        if res.returncode != 0 or not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) < 64:
            raise RuntimeError(f"screencapture failed (rc={res.returncode})")
        with Image.open(tmp_path) as im:
            img = im.convert("RGB")
        target_size = (w, h)
        if img.size != target_size:
            img = img.resize(target_size, Image.Resampling.LANCZOS)
        return img
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _grab_rect(rect: tuple[int, int, int, int]) -> tuple[Image.Image, tuple[int, int, int, int]]:
    _ensure_mac_screen_permission()
    l, t, r, b = _clamp_to_virtual(rect)
    region = {"left": l, "top": t, "width": r - l, "height": b - t}
    target_size = (max(1, r - l), max(1, b - t))
    for attempt in range(2):
        sct = _get_mss()
        try:
            raw = sct.grab(region)
            img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
            # На macOS Retina CGImage может прийти в 2x-пикселях, а координаты окон
            # Qt/Cocoa — в points. Приводим кадр к logical-размеру региона через LANCZOS (без мыла),
            # чтобы координаты вопросов и карточек совпадали 1:1.
            if img.size != target_size:
                img = img.resize(target_size, Image.Resampling.LANCZOS)
            return img, (l, t, r, b)
        except Exception:
            close_thread_mss()
            if attempt == 1:
                if IS_MACOS:
                    return _grab_rect_screencapture_mac(l, t, r, b), (l, t, r, b)
                raise
    raise RuntimeError("Не удалось выполнить захват экрана.")  # pragma: no cover


def grab_screen_scoped(
    scope: str = "active_window",
    bounds: tuple[int, int, int, int] | None = None,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Захватить выбранную область: явный rect, активное окно, активный монитор или все мониторы."""
    if bounds is not None:
        return _grab_rect(bounds)
    if scope == "active_window":
        win_rect = get_active_window_rect()
        if win_rect is not None:
            return _grab_rect(win_rect)
        mon = get_active_monitor_bounds()
        if mon is not None:
            return _grab_rect(mon)
    elif scope == "active_monitor":
        mon = get_active_monitor_bounds()
        if mon is not None:
            return _grab_rect(mon)
    mon0 = _get_mss().monitors[0]
    return _grab_rect(_mon_rect(mon0))


def make_signature(image: Image.Image) -> Image.Image:
    gray = image if image.mode == "L" else image.convert("L")
    return gray.resize(SIGNATURE_SIZE, Image.Resampling.BOX)


def signature_diff(first: Image.Image, second: Image.Image) -> float:
    if first.size != second.size:
        second = second.resize(first.size, Image.Resampling.BOX)
    a = first if first.mode == "L" else first.convert("L")
    b = second if second.mode == "L" else second.convert("L")
    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


def prepare_capture(
    image: Image.Image,
    bounds: tuple[int, int, int, int],
    *,
    max_side: int = 1920,
    quality: int = 90,
) -> PreparedCapture:
    """Подготовить чёткий JPEG (4:4:4) для vision-модели: формулы, индексы и код без мыла."""
    img = image if image.mode == "RGB" else image.convert("RGB")
    resized = img
    if max(img.size) > max_side:
        resized = img.copy()
        resized.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    # subsampling=0 (4:4:4) критически важен для мелких цветных формул, индексов и подсветки кода.
    resized.save(buf, format="JPEG", quality=int(quality), subsampling=0, optimize=False)
    return PreparedCapture(
        jpeg=buf.getvalue(),
        width=resized.width,
        height=resized.height,
        raw_width=image.width,
        raw_height=image.height,
        bounds=bounds,
        signature=make_signature(resized),
    )
