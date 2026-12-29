"""Win32 утилиты для StudyLens AI: DPI, активное окно, click-through, поверх окон."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import time
from ctypes import wintypes

log = logging.getLogger("v4.winapi")

IS_WINDOWS = sys.platform == "win32"

WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

GWL_EXSTYLE = -20
GWL_STYLE = -16
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000
WS_SYSMENU = 0x00080000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1
HWND_TOP = 0

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    _CURRENT_PID = int(ctypes.windll.kernel32.GetCurrentProcessId())

    if hasattr(_user32, "GetWindowLongPtrW"):
        _get_long = _user32.GetWindowLongPtrW
        _set_long = _user32.SetWindowLongPtrW
        _get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        _get_long.restype = ctypes.c_ssize_t
        _set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        _set_long.restype = ctypes.c_ssize_t
    else:  # pragma: no cover
        _get_long = _user32.GetWindowLongW
        _set_long = _user32.SetWindowLongW
        _get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        _get_long.restype = ctypes.c_long
        _set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        _set_long.restype = ctypes.c_long

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
    _user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.EnumWindows.argtypes = [
        ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM),
        wintypes.LPARAM,
    ]
    _user32.EnumWindows.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetParent.argtypes = [wintypes.HWND]
    _user32.GetParent.restype = wintypes.HWND
    _user32.SetParent.argtypes = [wintypes.HWND, wintypes.HWND]
    _user32.SetParent.restype = wintypes.HWND
    _user32.MapWindowPoints.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.POINTER(wintypes.POINT),
        wintypes.UINT,
    ]
    _user32.MapWindowPoints.restype = ctypes.c_int
    _user32.MoveWindow.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.BOOL,
    ]
    _user32.MoveWindow.restype = wintypes.BOOL
    _user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL
    _user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
    _user32.GetThreadDesktop.restype = wintypes.HANDLE
    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = wintypes.HANDLE
    _user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
    _user32.SetThreadDesktop.restype = wintypes.BOOL
    _user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _user32.CloseDesktop.restype = wintypes.BOOL
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.GetDC.argtypes = [wintypes.HWND]
    _user32.GetDC.restype = wintypes.HDC
    _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    _user32.ReleaseDC.restype = ctypes.c_int
    _user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
    _user32.PrintWindow.restype = wintypes.BOOL
else:  # pragma: no cover
    _user32 = None
    _dwmapi = None
    _CURRENT_PID = 0


def set_dpi_awareness() -> None:
    if not IS_WINDOWS or _user32 is None:
        return
    try:
        fn = _user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


def set_exstyle_flag(hwnd: int, flag: int, enabled: bool) -> None:
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(_get_long(hwnd, GWL_EXSTYLE))
        new_style = (style | flag) if enabled else (style & ~flag)
        if new_style != style:
            _set_long(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def _set_affinity(hwnd: int, mode: int) -> bool:
    """SetWindowDisplayAffinity с обработкой ошибки 8 у layered-окон (WA_TranslucentBackground).

    Qt рисует прозрачные окна через WS_EX_LAYERED/UpdateLayeredWindow, и Windows
    может отказывать в WDA с ERROR_NOT_ENOUGH_MEMORY. Временно снимаем бит
    WS_EX_LAYERED, применяем affinity и сразу возвращаем стиль обратно.
    """
    if _user32 is None:
        return False
    try:
        if _user32.SetWindowDisplayAffinity(hwnd, mode):
            return True
    except Exception:
        pass
    try:
        style = int(_get_long(hwnd, GWL_EXSTYLE))
        if style & WS_EX_LAYERED:
            _set_long(hwnd, GWL_EXSTYLE, style & ~WS_EX_LAYERED)
            try:
                return bool(_user32.SetWindowDisplayAffinity(hwnd, mode))
            finally:
                _set_long(hwnd, GWL_EXSTYLE, style)
    except Exception:
        pass
    return False


def set_window_capture_exclusion(hwnd: int, exclude: bool) -> bool:
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    if not exclude:
        return _set_affinity(hwnd, WDA_NONE)
    # Основной режим: окно видно пользователю, но отсутствует на скриншотах/в захвате.
    if _set_affinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return True
    # Фолбэк для старых Windows 10: чёрный прямоугольник в захвате вместо содержимого.
    return _set_affinity(hwnd, WDA_MONITOR)


def get_window_capture_affinity(hwnd: int) -> int:
    """Текущий режим SetWindowDisplayAffinity (для диагностики и тестов)."""
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return WDA_NONE
    try:
        if not hasattr(_user32, "GetWindowDisplayAffinity"):
            return WDA_NONE
        value = wintypes.DWORD(0)
        if _user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
            return int(value.value)
    except Exception:
        pass
    return WDA_NONE


def apply_capture_stealth(window, exclude: bool = True) -> int:
    """Применить к Qt-окну сокрытие из захвата, tool-window стиль и topmost."""
    try:
        hwnd = int(window.winId())
    except Exception:
        return WDA_NONE
    if not hwnd:
        return WDA_NONE
    set_exstyle_flag(hwnd, WS_EX_TOOLWINDOW, True)
    set_window_capture_exclusion(hwnd, bool(exclude))
    bring_to_top(hwnd)
    return get_window_capture_affinity(hwnd)


def bring_to_top(hwnd: int) -> None:
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return
    try:
        child = bool(_user32.GetParent(hwnd))
        insert_after = wintypes.HWND(HWND_TOP if child else HWND_TOPMOST)
        _user32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
    except Exception:
        pass


def get_cursor_pos() -> tuple[int, int] | None:
    if not IS_WINDOWS or _user32 is None:
        return None
    pt = wintypes.POINT()
    if _user32.GetCursorPos(ctypes.byref(pt)):
        return int(pt.x), int(pt.y)
    return None


def get_window_class_name(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(128)
        n = int(_user32.GetClassNameW(hwnd, buf, 128))
        return buf.value[:n] if n > 0 else ""
    except Exception:
        return ""


def get_window_rect_raw(hwnd: int) -> tuple[int, int, int, int] | None:
    """Точный GetWindowRect (включая рамку) — нужен для PrintWindow."""
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return None
    try:
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None


def get_foreground_target_window() -> int:
    """Вернуть HWND видимого активного окна другого процесса (или 0)."""
    if not IS_WINDOWS or _user32 is None:
        return 0
    try:
        fg = int(_user32.GetForegroundWindow() or 0)
        if not fg or _user32.IsIconic(fg) or not _user32.IsWindowVisible(fg):
            return 0
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if int(pid.value) == _CURRENT_PID:
            return 0
        return fg
    except Exception:
        return 0


def find_top_windows_in_rect(rect: tuple[int, int, int, int], limit: int = 3) -> list[int]:
    """Найти до limit крупнейших видимых окон других процессов на текущем desktop, пересекающих rect."""
    if not IS_WINDOWS or _user32 is None:
        return []
    rl, rt, rr, rb = rect
    found: list[tuple[int, int]] = []
    ignore_classes = {"progman", "workerw", "shell_traywnd", "shell_secondarytraywnd", "dv2controlhost"}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        try:
            if not _user32.IsWindowVisible(hwnd) or _user32.IsIconic(hwnd):
                return True
            pid = wintypes.DWORD(0)
            _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == _CURRENT_PID:
                return True
            cls = get_window_class_name(int(hwnd)).lower()
            if cls in ignore_classes:
                return True
            wr = get_window_rect_raw(int(hwnd))
            if wr is None:
                return True
            wl, wt, wr_r, wb = wr
            if (wr_r - wl) < 320 or (wb - wt) < 220:
                return True
            ix = max(0, min(rr, wr_r) - max(rl, wl))
            iy = max(0, min(rb, wb) - max(rt, wt))
            area = ix * iy
            if area > 0:
                found.append((area, int(hwnd)))
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_cb, 0)
    except Exception:
        pass
    found.sort(key=lambda item: item[0], reverse=True)
    return [hwnd for _area, hwnd in found[: max(1, int(limit))]]


def find_largest_window_in_rect(rect: tuple[int, int, int, int]) -> int:
    """Найти крупнейшее видимое окно другого процесса на текущем desktop, пересекающее rect."""
    top = find_top_windows_in_rect(rect, limit=1)
    return top[0] if top else 0


def get_active_window_rect() -> tuple[int, int, int, int] | None:
    """Точные границы активного окна другого приложения (без теней Windows 10/11)."""
    if not IS_WINDOWS or _user32 is None:
        return None
    try:
        fg = _user32.GetForegroundWindow()
        if not fg or _user32.IsIconic(fg):
            return None
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(fg, ctypes.byref(pid))
        if int(pid.value) == _CURRENT_PID:
            return None
        rect = wintypes.RECT()
        # DWMWA_EXTENDED_FRAME_BOUNDS = 9 — точные видимые границы без невидимых теней.
        res = _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(fg), ctypes.DWORD(9), ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if res != 0:
            if not _user32.GetWindowRect(fg, ctypes.byref(rect)):
                return None
        w = rect.right - rect.left
        h = rect.bottom - rect.top
        # Отсекаем крошечные всплывающие окна и меню.
        if w < 320 or h < 220:
            return None
        return int(rect.left), int(rect.top), int(rect.right), int(rect.bottom)
    except Exception:
        return None


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    if not IS_WINDOWS or _user32 is None:
        return 0, 0, 1920, 1080
    left = _user32.GetSystemMetrics(76)
    top = _user32.GetSystemMetrics(77)
    width = _user32.GetSystemMetrics(78)
    height = _user32.GetSystemMetrics(79)
    if width <= 0 or height <= 0:
        return 0, 0, 1920, 1080
    return left, top, left + width, top + height


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


def _win32_monitor_rects_by_name() -> dict[str, tuple[int, int, int, int]]:
    """Физические прямоугольники всех мониторов Windows по имени устройства (\\\\.\\DISPLAY1 и т.д.)."""
    if not IS_WINDOWS or _user32 is None:
        return {}
    out: dict[str, tuple[int, int, int, int]] = {}
    try:
        enum_cb_t = ctypes.WINFUNCTYPE(
            wintypes.BOOL, wintypes.HANDLE, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM
        )

        @enum_cb_t
        def _cb(hmon, _hdc, _lprc, _data):
            info = _MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
            if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                rc = info.rcMonitor
                out[str(info.szDevice)] = (int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
            return True

        _user32.EnumDisplayMonitors(None, None, _cb, 0)
    except Exception:
        pass
    return out


def _dpi_screen_mappings() -> list[tuple[tuple[int, int, int, int], tuple[int, int, int, int], float]]:
    """Вернуть список (phys_rect, logical_rect, dpr) для каждого монитора Qt на Windows."""
    if not IS_WINDOWS:
        return []
    try:
        from PySide6 import QtGui

        if QtGui.QGuiApplication.instance() is None:
            return []
        screens = QtGui.QGuiApplication.screens()
        if not screens:
            return []
        by_name = _win32_monitor_rects_by_name()
        mappings: list[tuple[tuple[int, int, int, int], tuple[int, int, int, int], float]] = []
        for scr in screens:
            g = scr.geometry()
            dpr = float(scr.devicePixelRatio() or 1.0)
            l_rect = (int(g.left()), int(g.top()), int(g.left() + g.width()), int(g.top() + g.height()))
            p_rect = by_name.get(str(scr.name()))
            if p_rect is None:
                pw = max(1, int(round(g.width() * dpr)))
                ph = max(1, int(round(g.height() * dpr)))
                px = int(round(g.left() * dpr)) if len(screens) == 1 else int(g.left())
                py = int(round(g.top() * dpr)) if len(screens) == 1 else int(g.top())
                p_rect = (px, py, px + pw, py + ph)
            mappings.append((p_rect, l_rect, dpr))
        return mappings
    except Exception:
        return []


def physical_to_logical_point(x: int, y: int) -> tuple[int, int]:
    """Перевести физические экранные координаты (mss/Win32) в логические DIP-координаты Qt."""
    if not IS_WINDOWS:
        return int(x), int(y)
    maps = _dpi_screen_mappings()
    if not maps or all(abs(dpr - 1.0) < 1e-3 for _p, _l, dpr in maps):
        return int(x), int(y)
    chosen = maps[0]
    for m in maps:
        pl, pt, pr, pb = m[0]
        if pl <= x < pr and pt <= y < pb:
            chosen = m
            break
    else:
        chosen = min(
            maps,
            key=lambda m: (x - (m[0][0] + m[0][2]) / 2.0) ** 2 + (y - (m[0][1] + m[0][3]) / 2.0) ** 2,
        )
    (pl, pt, _pr, _pb), (ll, lt, _lr, _lb), dpr = chosen
    return int(round(ll + (x - pl) / dpr)), int(round(lt + (y - pt) / dpr))


def physical_to_logical_rect(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Перевести прямоугольник (l, t, r, b) из физических пикселей в логические DIP-координаты Qt."""
    if not IS_WINDOWS:
        return rect
    maps = _dpi_screen_mappings()
    if not maps or all(abs(dpr - 1.0) < 1e-3 for _p, _l, dpr in maps):
        return rect
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    chosen = maps[0]
    for m in maps:
        pl, pt, pr, pb = m[0]
        if pl <= cx < pr and pt <= cy < pb:
            chosen = m
            break
    else:
        chosen = min(
            maps,
            key=lambda m: (cx - (m[0][0] + m[0][2]) / 2.0) ** 2 + (cy - (m[0][1] + m[0][3]) / 2.0) ** 2,
        )
    (pl, pt, _pr, _pb), (ll, lt, _lr, _lb), dpr = chosen
    l = int(round(ll + (rect[0] - pl) / dpr))
    t = int(round(lt + (rect[1] - pt) / dpr))
    r = max(l + 1, int(round(ll + (rect[2] - pl) / dpr)))
    b = max(t + 1, int(round(lt + (rect[3] - pt) / dpr)))
    return l, t, r, b


def logical_to_physical_rect(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Перевести прямоугольник (l, t, r, b) из логических DIP-координат Qt в физические пиксели (mss/Win32)."""
    if not IS_WINDOWS:
        return rect
    maps = _dpi_screen_mappings()
    if not maps or all(abs(dpr - 1.0) < 1e-3 for _p, _l, dpr in maps):
        return rect
    cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
    chosen = maps[0]
    for m in maps:
        ll, lt, lr, lb = m[1]
        if ll <= cx < lr and lt <= cy < lb:
            chosen = m
            break
    else:
        chosen = min(
            maps,
            key=lambda m: (cx - (m[1][0] + m[1][2]) / 2.0) ** 2 + (cy - (m[1][1] + m[1][3]) / 2.0) ** 2,
        )
    (pl, pt, _pr, _pb), (ll, lt, _lr, _lb), dpr = chosen
    l = int(round(pl + (rect[0] - ll) * dpr))
    t = int(round(pt + (rect[1] - lt) * dpr))
    r = max(l + 1, int(round(pl + (rect[2] - ll) * dpr)))
    b = max(t + 1, int(round(pt + (rect[3] - lt) * dpr)))
    return l, t, r, b


def set_app_user_model_id(app_id: str = "Microsoft.Windows.RuntimeBroker") -> None:
    """Представиться системе как системный компонент (группировка в панели задач и т.п.)."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id))
    except Exception:
        pass


def hide_file(path) -> None:
    """Пометить файл скрытым (Windows FILE_ATTRIBUTE_HIDDEN), не меняя остальные атрибуты."""
    if not IS_WINDOWS:
        return
    try:
        attrs = ctypes.windll.kernel32.GetFileAttributesW(ctypes.c_wchar_p(str(path)))
        if attrs not in (-1, 0xFFFFFFFF):
            ctypes.windll.kernel32.SetFileAttributesW(ctypes.c_wchar_p(str(path)), attrs | 0x02)
    except Exception:
        pass


# --------------------------------------------------------------------------- single instance

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002


class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _terminate_pid(pid: int) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL
        handle = k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
        if not handle:
            return False
        try:
            return bool(k32.TerminateProcess(handle, 0))
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


def _kill_by_window_titles() -> set[int]:
    """Найти и завершить прошлые экземпляры приложения по заголовкам его окон."""
    if not IS_WINDOWS or _user32 is None:
        return set()
    self_pid = os.getpid()
    targets: set[int] = set()
    exact = {"runtimebroker", "no itmo"}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        try:
            length = int(_user32.GetWindowTextLengthW(hwnd))
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(hwnd, buf, length + 1)
                low = buf.value.strip().lower()
                if (
                    low in exact
                    or low.startswith("настройки — runtimebroker")
                    or low.startswith("настройки — no itmo")
                ):
                    pid = wintypes.DWORD(0)
                    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    if int(pid.value) and int(pid.value) != self_pid:
                        targets.add(int(pid.value))
        except Exception:
            pass
        return True

    try:
        _user32.EnumWindows(_callback, 0)
    except Exception:
        pass
    killed: set[int] = set()
    for pid in targets:
        if _terminate_pid(pid):
            killed.add(pid)
    return killed


def _kill_same_exe_path() -> set[int]:
    """Завершить прошлые процессы с тем же путём RuntimeBroker.exe (кроме себя и родителя)."""
    if not IS_WINDOWS:
        return set()
    current = os.path.normcase(os.path.abspath(sys.executable))
    if os.path.basename(current) != "runtimebroker.exe":
        return set()
    self_pid = os.getpid()
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = wintypes.BOOL
        k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = wintypes.BOOL
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        k32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k32.TerminateProcess.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not snap:
            return set()
        killed: set[int] = set()
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            parent_pid = 0
            candidates: list[int] = []
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                if pid == self_pid:
                    parent_pid = int(entry.th32ParentProcessID)
                elif pid:
                    candidates.append(pid)
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
            for pid in candidates:
                if pid == parent_pid:
                    continue
                handle = k32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE, False, pid
                )
                if not handle:
                    continue
                try:
                    buf = ctypes.create_unicode_buffer(32768)
                    size = wintypes.DWORD(len(buf))
                    if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                        if os.path.normcase(os.path.abspath(buf.value)) == current:
                            if k32.TerminateProcess(handle, 0):
                                killed.add(pid)
                finally:
                    k32.CloseHandle(handle)
        finally:
            k32.CloseHandle(snap)
        return killed
    except Exception:
        return set()


def kill_previous_instances() -> int:
    """Закрыть все прошлые экземпляры приложения при новом запуске."""
    if not IS_WINDOWS:
        return 0
    killed = _kill_by_window_titles()
    killed |= _kill_same_exe_path()
    if killed:
        # Даём Windows отпустить горячие клавиши и уничтожить старые окна.
        time.sleep(0.25)
    return len(killed)


# --------------------------------------------------------------------------- Desktops

DESKTOP_READOBJECTS = 0x0001
DESKTOP_CREATEWINDOW = 0x0002
DESKTOP_ENUMERATE = 0x0040
DESKTOP_WRITEOBJECTS = 0x0080
DESKTOP_SWITCHDESKTOP = 0x0100
UOI_NAME = 2


def _desktop_name(handle) -> str:
    if not IS_WINDOWS or not handle or _user32 is None:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(256)
        needed = wintypes.DWORD(0)
        if _user32.GetUserObjectInformationW(
            handle, UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)
        ):
            return buf.value
    except Exception:
        pass
    return ""


def current_desktop_name() -> str:
    """Имя desktop, к которому привязан текущий поток."""
    if not IS_WINDOWS or _user32 is None:
        return ""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetCurrentThreadId.restype = wintypes.DWORD
        handle = _user32.GetThreadDesktop(k32.GetCurrentThreadId())
        return _desktop_name(handle)
    except Exception:
        return ""


def _open_input_desktop(*, for_capture: bool = False):
    if not IS_WINDOWS or _user32 is None:
        return None
    # Если приложение работает на отдельном desktop, его можно открыть как
    # input desktop. Для UI-потока нужен DESKTOP_CREATEWINDOW; для потока захвата
    # дополнительно пробуем минимальные права чтения/привязки.
    masks: list[int] = [
        DESKTOP_READOBJECTS | DESKTOP_CREATEWINDOW | DESKTOP_ENUMERATE | DESKTOP_WRITEOBJECTS,
        DESKTOP_READOBJECTS | DESKTOP_CREATEWINDOW | DESKTOP_ENUMERATE | DESKTOP_WRITEOBJECTS | DESKTOP_SWITCHDESKTOP,
        0x10000000,  # GENERIC_ALL
    ]
    if for_capture:
        masks.extend(
            [
                DESKTOP_READOBJECTS | DESKTOP_WRITEOBJECTS | DESKTOP_ENUMERATE,
                DESKTOP_READOBJECTS | DESKTOP_WRITEOBJECTS,
                DESKTOP_READOBJECTS,
            ]
        )
    for access in masks:
        try:
            handle = _user32.OpenInputDesktop(0, False, access)
        except Exception:
            handle = None
        if handle:
            return handle
    return None


def active_input_desktop_name() -> str:
    """Имя desktop, который сейчас видит пользователь (input desktop)."""
    if not IS_WINDOWS or _user32 is None:
        return ""
    handle = _open_input_desktop()
    if not handle:
        return ""
    try:
        return _desktop_name(handle)
    finally:
        try:
            _user32.CloseDesktop(handle)
        except Exception:
            pass


def attach_to_active_input_desktop(*, for_capture: bool = False) -> bool:
    """Перепривязать текущий поток к активному input desktop (до создания окон!)."""
    if not IS_WINDOWS or _user32 is None:
        return False
    try:
        active_name = active_input_desktop_name()
        cur_name = current_desktop_name()
        if active_name and active_name == cur_name:
            return True
        handle = _open_input_desktop(for_capture=for_capture)
        if not handle:
            err = ctypes.get_last_error()
            log.warning(
                "OpenInputDesktop не удалось (cur=%s, active=%s, err=%s)",
                cur_name or "?",
                active_name or "?",
                err,
            )
            return False
        try:
            ok = bool(_user32.SetThreadDesktop(handle))
            if not ok:
                err = ctypes.get_last_error()
                if err != 170:
                    log.warning(
                        "SetThreadDesktop не удалось (cur=%s -> active=%s, err=%s)",
                        cur_name or "?",
                        active_name or "?",
                        err,
                    )
            return ok
        finally:
            try:
                _user32.CloseDesktop(handle)
            except Exception:
                pass
    except Exception:
        return False


def ensure_thread_on_active_desktop(*, for_capture: bool = False) -> bool:
    """Привязать текущий поток к активному input desktop, если он на другом."""
    if not IS_WINDOWS or _user32 is None:
        return False
    try:
        active = active_input_desktop_name()
        current = current_desktop_name()
        if not active or not current or active == current:
            return False
        return attach_to_active_input_desktop(for_capture=for_capture)
    except Exception:
        return False


def foreign_input_desktop_active() -> tuple[bool, str]:
    """(активен ли чужой desktop, его имя). Winlogon/secure desktop игнорируем."""
    if not IS_WINDOWS or _user32 is None:
        return False, ""
    active = active_input_desktop_name()
    current = current_desktop_name()
    if not active or not current or active == current:
        return False, active
    if active.lower() in ("winlogon", "screen-saver", "screensaver"):
        return False, active
    return True, active


def terminate_process(pid: int) -> bool:
    return _terminate_pid(int(pid))


def is_window_visible(hwnd: int) -> bool:
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    try:
        return bool(_user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def show_window_no_activate(hwnd: int) -> bool:
    """Показать окно, не забирая фокус после того, как его скрыли."""
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    try:
        _user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
        child = bool(_user32.GetParent(hwnd))
        insert_after = wintypes.HWND(HWND_TOP if child else HWND_TOPMOST)
        _user32.SetWindowPos(
            hwnd, insert_after, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE
        )
        return True
    except Exception:
        return False
