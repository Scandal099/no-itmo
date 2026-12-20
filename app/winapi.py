"""Win32-хелперы: невидимость в захвате экрана, tool-window стиль, DPI."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

IS_WINDOWS = sys.platform == "win32"

# SetWindowDisplayAffinity
WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011  # Windows 10 2004+

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_NOACTIVATE = 0x08000000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    _user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
    _user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowDisplayAffinity.restype = wintypes.BOOL

    if hasattr(_user32, "GetWindowLongPtrW"):
        _get_long = _user32.GetWindowLongPtrW
        _set_long = _user32.SetWindowLongPtrW
        _get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        _get_long.restype = ctypes.c_ssize_t
        _set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        _set_long.restype = ctypes.c_ssize_t
    else:  # pragma: no cover - 32-битная Windows
        _get_long = _user32.GetWindowLongW
        _set_long = _user32.SetWindowLongW
        _get_long.argtypes = [wintypes.HWND, ctypes.c_int]
        _get_long.restype = ctypes.c_long
        _set_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        _set_long.restype = ctypes.c_long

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

    _user32.GetParent.argtypes = [wintypes.HWND]
    _user32.GetParent.restype = wintypes.HWND
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
else:  # pragma: no cover
    _user32 = None


def set_dpi_awareness() -> None:
    """Сообщить Windows, что приложение само управляет DPI (чёткий текст, верные координаты)."""
    if not IS_WINDOWS:
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        fn = _user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = wintypes.BOOL
        if fn(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        _user32.SetProcessDPIAware()
    except Exception:
        pass


def get_toplevel_hwnd(window) -> int:
    """Вернуть HWND-обёртку Tk toplevel (именно её нужно прятать от захвата)."""
    if not IS_WINDOWS:
        return 0
    try:
        frame = window.wm_frame()
        if frame:
            value = int(str(frame), 16)
            if value:
                return value
    except Exception:
        pass
    try:
        hwnd = int(window.winfo_id())
        parent = _user32.GetParent(hwnd)
        return int(parent) if parent else hwnd
    except Exception:
        return 0


def get_class_name(hwnd: int) -> str:
    if not IS_WINDOWS or not hwnd:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def set_excluded_from_capture(hwnd: int, exclude: bool = True) -> int:
    """Включить/выключить невидимость окна в захвате. Возвращает применённый режим WDA."""
    if not IS_WINDOWS or not hwnd:
        return WDA_NONE
    if not exclude:
        _user32.SetWindowDisplayAffinity(hwnd, WDA_NONE)
        return WDA_NONE

    # Основной режим: окно видно пользователю, но отсутствует на скриншотах и в шаринге.
    if _user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return WDA_EXCLUDEFROMCAPTURE
    # Фолбэк для старых Windows: окно станет чёрным прямоугольником в захвате.
    if _user32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR):
        return WDA_MONITOR
    return WDA_NONE


def get_capture_affinity(hwnd: int) -> int:
    if not IS_WINDOWS or not hwnd:
        return WDA_NONE
    value = wintypes.DWORD(0)
    if _user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
        return int(value.value)
    return WDA_NONE


def is_excluded_from_capture(hwnd: int) -> bool:
    return get_capture_affinity(hwnd) == WDA_EXCLUDEFROMCAPTURE


def make_tool_window(hwnd: int) -> None:
    """Убрать окно с панели задач и из Alt+Tab."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(_get_long(hwnd, GWL_EXSTYLE))
        new_style = (style | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
        if new_style != style:
            _set_long(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def bring_to_top(hwnd: int) -> None:
    """Поднять окно поверх остальных, не забирая фокус."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        _user32.SetWindowPos(
            hwnd,
            wintypes.HWND(HWND_TOPMOST),
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def apply_stealth(window, exclude: bool = True) -> int:
    """Применить к Tk-окну tool-window стиль и невидимость в захвате. Вернуть режим WDA."""
    hwnd = get_toplevel_hwnd(window)
    if not hwnd:
        return WDA_NONE
    make_tool_window(hwnd)
    mode = set_excluded_from_capture(hwnd, exclude)
    bring_to_top(hwnd)
    return mode


def set_dark_titlebar(window) -> None:
    """Тёмная системная рамка окна в Windows 10/11 (если поддерживается)."""
    if not IS_WINDOWS:
        return
    hwnd = get_toplevel_hwnd(window)
    if not hwnd:
        return
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
        enabled = ctypes.c_int(1)
        for attribute in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (новый и старый ID)
            result = dwmapi.DwmSetWindowAttribute(
                wintypes.HWND(hwnd), ctypes.DWORD(attribute), ctypes.byref(enabled), ctypes.sizeof(enabled)
            )
            if result == 0:
                break
    except Exception:
        pass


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


def get_exstyle(hwnd: int) -> int:
    """Extended window style (для диагностики/тестов)."""
    if not IS_WINDOWS or not hwnd:
        return 0
    try:
        return int(_get_long(hwnd, GWL_EXSTYLE))
    except Exception:
        return 0


def set_exstyle_flag(hwnd: int, flag: int, enabled: bool) -> None:
    """Включить/выключить один бит расширенного стиля окна (например, WS_EX_TRANSPARENT)."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        style = int(_get_long(hwnd, GWL_EXSTYLE))
        new_style = (style | flag) if enabled else (style & ~flag)
        if new_style != style:
            _set_long(hwnd, GWL_EXSTYLE, new_style)
    except Exception:
        pass


def is_exstyle_flag(hwnd: int, flag: int) -> bool:
    return bool(get_exstyle(hwnd) & flag)


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Границы виртуального рабочего стола (left, top, right, bottom) в физических пикселях."""
    if not IS_WINDOWS:
        return 0, 0, 1920, 1080
    left = _user32.GetSystemMetrics(76)  # SM_XVIRTUALSCREEN
    top = _user32.GetSystemMetrics(77)  # SM_YVIRTUALSCREEN
    width = _user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
    height = _user32.GetSystemMetrics(79)  # SM_CYVIRTUALSCREEN
    if width <= 0 or height <= 0:
        return 0, 0, 1920, 1080
    return left, top, left + width, top + height
