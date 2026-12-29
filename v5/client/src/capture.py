"""Быстрый захват экрана v5: активное окно, активный монитор, выделенная область (Alt+S).

Использует subsampling=0 (4:4:4), чтобы формулы, индексы и цветной код оставались идеально чёткими.
На Windows при пустом/чёрном кадре от mss (например, на вторичном desktop или при аппаратном
рендере) автоматически пробует стандартные фолбэки GDI GetDC(0)+SRCCOPY, PrintWindow и UI-поток,
а если экран защищён системой (WDA) — не отправляет чёрный кадр и не сжигает баланс решений.
"""

from __future__ import annotations

import ctypes
import io
import logging
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Callable

import mss
from PIL import Image, ImageChops, ImageStat

from .winapi import (
    IS_WINDOWS,
    active_input_desktop_name,
    current_desktop_name,
    ensure_thread_on_active_desktop,
    find_top_windows_in_rect,
    get_active_window_rect,
    get_foreground_target_window,
    get_window_class_name,
    get_window_rect_raw,
    virtual_screen_bounds,
)

log = logging.getLogger("v4.capture")


class ScreenCapturePermissionError(RuntimeError):
    """Исключение при отсутствии системного разрешения на запись экрана (macOS Screen Recording TCC)."""


class ScreenCaptureBlockedError(RuntimeError):
    """Исключение, когда все стандартные методы захвата вернули чёрный/защищённый кадр."""


SIGNATURE_SIZE = (96, 54)
_MONITOR_CACHE_TTL = 2.0

_TLS = threading.local()
_MONITORS_LOCK = threading.Lock()
_MONITORS_CACHE: tuple[float, list[dict[str, int]]] = (0.0, [])

_SRCCOPY = 0x00CC0020
_DIB_RGB_COLORS = 0
_PW_RENDERFULLCONTENT = 0x00000002


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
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

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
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
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL

    _gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    _gdi32.CreateCompatibleDC.restype = wintypes.HDC
    _gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(_BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    _gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    _gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    _gdi32.SelectObject.restype = wintypes.HGDIOBJ
    _gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    _gdi32.BitBlt.restype = wintypes.BOOL
    _gdi32.GdiFlush.argtypes = []
    _gdi32.GdiFlush.restype = wintypes.BOOL
    _gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    _gdi32.DeleteObject.restype = wintypes.BOOL
    _gdi32.DeleteDC.argtypes = [wintypes.HDC]
    _gdi32.DeleteDC.restype = wintypes.BOOL

    _CURRENT_PID = int(ctypes.windll.kernel32.GetCurrentProcessId())
else:  # pragma: no cover
    _user32 = None
    _gdi32 = None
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


def is_frame_black(image: Image.Image | None) -> bool:
    """Вернуть True, если кадр полностью (или >99.5%) чёрный — захват пустой/заблокирован."""
    if image is None or image.width <= 0 or image.height <= 0:
        return True
    sample = image.convert("L")
    if sample.width > 160 or sample.height > 90:
        sample = sample.resize((160, 90), Image.Resampling.BILINEAR)
    stat = ImageStat.Stat(sample)
    max_val = float(stat.extrema[0][1])
    if max_val <= 6.0:
        return True
    mean_val = float(stat.mean[0])
    std_val = float(stat.stddev[0])
    # Защита от чёрного экрана с мелким артефактом (например, 1px рамка или курсор)
    if mean_val < 1.2 and std_val < 3.0:
        hist = sample.histogram()
        total = max(1, sum(hist))
        dark_ratio = sum(hist[:8]) / total
        if dark_ratio >= 0.995:
            return True
    return False


def frame_luma_summary(image: Image.Image | None) -> str:
    if image is None or image.width <= 0 or image.height <= 0:
        return "empty"
    sample = image.convert("L")
    if sample.width > 160 or sample.height > 90:
        sample = sample.resize((160, 90), Image.Resampling.BILINEAR)
    stat = ImageStat.Stat(sample)
    lo, hi = stat.extrema[0]
    return f"{image.width}x{image.height} luma[min={lo},max={hi},mean={stat.mean[0]:.2f},std={stat.stddev[0]:.2f}]"


def _get_mss() -> mss.MSS:
    sct = getattr(_TLS, "sct", None)
    if sct is None:
        sct = mss.MSS()
        _TLS.sct = sct
    return sct


def _ensure_capture_desktop() -> None:
    """Потоки захвата наследуют Default-desktop — перепривязываем к активному desktop."""
    try:
        if ensure_thread_on_active_desktop(for_capture=True):
            close_thread_mss()
    except Exception:
        pass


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
    _ensure_capture_desktop()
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


def _create_dib_target(ref_dc: int, width: int, height: int):
    """Создать memdc + 32-bit top-down DIBSection (возвращает memdc, hbmp, old_obj, bits_ptr)."""
    if not IS_WINDOWS or _gdi32 is None or width <= 0 or height <= 0:
        return None
    memdc = _gdi32.CreateCompatibleDC(ref_dc)
    if not memdc:
        return None
    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = int(width)
    bmi.bmiHeader.biHeight = -int(height)  # top-down
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = 0  # BI_RGB
    bits = ctypes.c_void_p()
    hbmp = _gdi32.CreateDIBSection(memdc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    if not hbmp or not bits.value:
        if hbmp:
            _gdi32.DeleteObject(hbmp)
        _gdi32.DeleteDC(memdc)
        return None
    old_obj = _gdi32.SelectObject(memdc, hbmp)
    return memdc, hbmp, old_obj, bits


def _dib_to_image(bits: ctypes.c_void_p, width: int, height: int) -> Image.Image:
    _gdi32.GdiFlush()
    raw = ctypes.string_at(bits.value, int(width) * int(height) * 4)
    return Image.frombytes("RGB", (int(width), int(height)), raw, "raw", "BGRX")


def _cleanup_dib(memdc: int, hbmp: int, old_obj: int) -> None:
    try:
        if old_obj:
            _gdi32.SelectObject(memdc, old_obj)
    except Exception:
        pass
    try:
        if hbmp:
            _gdi32.DeleteObject(hbmp)
    except Exception:
        pass
    try:
        if memdc:
            _gdi32.DeleteDC(memdc)
    except Exception:
        pass


def grab_gdi_srccopy(rect: tuple[int, int, int, int]) -> Image.Image | None:
    """Фолбэк-захват через чистый GDI GetDC(0) + BitBlt(SRCCOPY без CAPTUREBLT)."""
    if not IS_WINDOWS or _user32 is None or _gdi32 is None:
        return None
    l, t, r, b = rect
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return None
    srcdc = _user32.GetDC(0)
    if not srcdc:
        return None
    try:
        dib = _create_dib_target(srcdc, w, h)
        if dib is None:
            return None
        memdc, hbmp, old_obj, bits = dib
        try:
            if not _gdi32.BitBlt(memdc, 0, 0, w, h, srcdc, l, t, _SRCCOPY):
                return None
            return _dib_to_image(bits, w, h)
        finally:
            _cleanup_dib(memdc, hbmp, old_obj)
    except Exception:
        return None
    finally:
        try:
            _user32.ReleaseDC(0, srcdc)
        except Exception:
            pass


def _grab_print_window_hwnd(hwnd: int, rect: tuple[int, int, int, int], flags: int) -> Image.Image | None:
    if not IS_WINDOWS or _user32 is None or _gdi32 is None or not hwnd:
        return None
    wrect = get_window_rect_raw(hwnd)
    if wrect is None:
        return None
    wl, wt, wr, wb = wrect
    ww, wh = wr - wl, wb - wt
    if ww <= 0 or wh <= 0 or ww > 12000 or wh > 12000:
        return None
    srcdc = _user32.GetDC(0)
    if not srcdc:
        return None
    try:
        dib = _create_dib_target(srcdc, ww, wh)
        if dib is None:
            return None
        memdc, hbmp, old_obj, bits = dib
        try:
            if not _user32.PrintWindow(hwnd, memdc, flags):
                return None
            full_img = _dib_to_image(bits, ww, wh)
        finally:
            _cleanup_dib(memdc, hbmp, old_obj)
    except Exception:
        return None
    finally:
        try:
            _user32.ReleaseDC(0, srcdc)
        except Exception:
            pass

    # Обрезаем до пересечения запрошенного rect (включая Alt+S) с границами окна.
    rl, rt, rr, rb = rect
    cl = max(0, rl - wl)
    ct = max(0, rt - wt)
    cr = min(ww, rr - wl)
    cb = min(wh, rb - wt)
    if cr - cl >= 16 and cb - ct >= 16 and (cl > 0 or ct > 0 or cr < ww or cb < wh):
        return full_img.crop((cl, ct, cr, cb))
    return full_img


def grab_print_window(rect: tuple[int, int, int, int]) -> Image.Image | None:
    """Фолбэк-захват активного/крупнейших окон через DWM PrintWindow(PW_RENDERFULLCONTENT).

    Используется ТОЛЬКО PW_RENDERFULLCONTENT (чтение поверхности DWM без синхронного WM_PRINT),
    чтобы не блокировать и не затрагивать цикл сообщений чужого окна (SEB и др.).
    """
    if not IS_WINDOWS or _user32 is None:
        return None
    candidates: list[int] = []
    fg = get_foreground_target_window()
    if fg:
        candidates.append(fg)
    for hwnd in find_top_windows_in_rect(rect, limit=3):
        if hwnd and hwnd not in candidates:
            candidates.append(hwnd)
    for hwnd in candidates:
        img = _grab_print_window_hwnd(hwnd, rect, _PW_RENDERFULLCONTENT)
        if img is not None and not is_frame_black(img):
            log.info(
                "Захват восстановлен через PrintWindow(PW_RENDERFULLCONTENT, class=%s, %s)",
                get_window_class_name(hwnd) or "?",
                frame_luma_summary(img),
            )
            return img
    return None


def _grab_mss_rect(clamped: tuple[int, int, int, int]) -> Image.Image:
    l, t, r, b = clamped
    region = {"left": l, "top": t, "width": r - l, "height": b - t}
    for attempt in range(2):
        sct = _get_mss()
        try:
            raw = sct.grab(region)
            return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        except Exception:
            close_thread_mss()
            if attempt == 1:
                raise
    raise RuntimeError("Не удалось выполнить захват экрана.")  # pragma: no cover


def _grab_rect(
    rect: tuple[int, int, int, int],
    *,
    ui_fallback: Callable[[tuple[int, int, int, int]], Image.Image | None] | None = None,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    _ensure_capture_desktop()
    clamped = _clamp_to_virtual(rect)
    mss_exc: Exception | None = None
    img: Image.Image | None = None
    try:
        img = _grab_mss_rect(clamped)
    except Exception as exc:
        mss_exc = exc
        log.warning("mss захват не удался (%s) — пробую фолбэки", exc)

    if img is not None and not is_frame_black(img):
        return img, clamped

    # Primary mss вернул чёрный кадр или упал — пробуем документированные фолбэки.
    if IS_WINDOWS:
        gdi_img = grab_gdi_srccopy(clamped)
        if gdi_img is not None and not is_frame_black(gdi_img):
            log.info("Захват восстановлен через GDI GetDC(0)+SRCCOPY (%s)", frame_luma_summary(gdi_img))
            return gdi_img, clamped

        pw_img = grab_print_window(clamped)
        if pw_img is not None and not is_frame_black(pw_img):
            return pw_img, clamped

    if ui_fallback is not None:
        try:
            ui_img = ui_fallback(clamped)
            if ui_img is not None and not is_frame_black(ui_img):
                log.info("Захват восстановлен через UI-поток (%s)", frame_luma_summary(ui_img))
                return ui_img, clamped
        except Exception:
            log.exception("Ошибка UI-фолбэка захвата экрана")

    fg = get_foreground_target_window() if IS_WINDOWS else 0
    log.warning(
        "Захват экрана вернул чёрный кадр после всех методов "
        "(cur_desktop=%s, active_desktop=%s, fg_class=%s, rect=%s, %s)",
        current_desktop_name() or "?",
        active_input_desktop_name() or "?",
        get_window_class_name(fg) if fg else "none",
        clamped,
        frame_luma_summary(img),
    )
    if img is None:
        if mss_exc is not None:
            raise mss_exc
        w = max(2, clamped[2] - clamped[0])
        h = max(2, clamped[3] - clamped[1])
        img = Image.new("RGB", (w, h), (0, 0, 0))
    return img, clamped


def grab_screen_scoped(
    scope: str = "active_window",
    bounds: tuple[int, int, int, int] | None = None,
    *,
    ui_fallback: Callable[[tuple[int, int, int, int]], Image.Image | None] | None = None,
    allow_black: bool = True,
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """Захватить выбранную область: явный rect, активное окно, активный монитор или все мониторы."""
    _ensure_capture_desktop()
    if bounds is not None:
        img, rect = _grab_rect(bounds, ui_fallback=ui_fallback)
    elif scope == "active_window":
        win_rect = get_active_window_rect()
        if win_rect is not None:
            img, rect = _grab_rect(win_rect, ui_fallback=ui_fallback)
        else:
            mon = get_active_monitor_bounds()
            if mon is not None:
                img, rect = _grab_rect(mon, ui_fallback=ui_fallback)
            else:
                mon0 = _get_mss().monitors[0]
                img, rect = _grab_rect(_mon_rect(mon0), ui_fallback=ui_fallback)
    elif scope == "active_monitor":
        mon = get_active_monitor_bounds()
        if mon is not None:
            img, rect = _grab_rect(mon, ui_fallback=ui_fallback)
        else:
            mon0 = _get_mss().monitors[0]
            img, rect = _grab_rect(_mon_rect(mon0), ui_fallback=ui_fallback)
    else:
        mon0 = _get_mss().monitors[0]
        img, rect = _grab_rect(_mon_rect(mon0), ui_fallback=ui_fallback)

    if not allow_black and is_frame_black(img):
        raise ScreenCaptureBlockedError(
            "Активное окно вернуло полностью чёрный кадр во всех способах захвата.\n"
            "Решение НЕ списано — баланс остался прежним.\n\n"
            "Причина: окно защищено от захвата экрана системой Windows (например, Safe Exam Browser 3.10+ "
            "с запретом захвата экрана в .seb-конфиге или DRM-плеер). "
            "Для аудио-заданий можно использовать «Слушать» (Alt+A), либо ввести вопрос текстом в поле ниже."
        )
    return img, rect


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
    max_bytes: int = 1_600_000,
) -> PreparedCapture:
    """Подготовить чёткий JPEG (4:4:4) для vision-модели: формулы, индексы, чертежи без мыла и без переполнения лимитов."""
    img = image if image.mode == "RGB" else image.convert("RGB")

    def _encode(src: Image.Image, side: int, q: int, sub: int = 0) -> tuple[Image.Image, bytes]:
        cur = src
        if max(src.size) > side:
            cur = src.copy()
            cur.thumbnail((side, side), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        cur.save(buf, format="JPEG", quality=int(q), subsampling=sub, optimize=False)
        return cur, buf.getvalue()

    resized, jpeg_bytes = _encode(img, int(max_side), int(quality), sub=0)
    # Если плотный HD-чертёж (2400px 4:4:4) получился тяжелее 1.6 МБ, плавно ужимаем без потери читаемости размеров,
    # чтобы запрос не обрывался по лимиту тела прокси/токенов.
    if max_bytes > 0 and len(jpeg_bytes) > max_bytes:
        attempts = [
            (int(max_side), min(int(quality), 86), 0),
            (min(int(max_side), 2048), min(int(quality), 86), 0),
            (min(int(max_side), 1920), min(int(quality), 84), 0),
            (min(int(max_side), 1920), 80, 2),
            (min(int(max_side), 1600), 78, 2),
        ]
        for s_try, q_try, sub_try in attempts:
            resized, jpeg_bytes = _encode(img, s_try, q_try, sub=sub_try)
            if len(jpeg_bytes) <= max_bytes:
                break

    return PreparedCapture(
        jpeg=jpeg_bytes,
        width=resized.width,
        height=resized.height,
        raw_width=image.width,
        raw_height=image.height,
        bounds=bounds,
        signature=make_signature(resized),
    )
