"""Click-through для области текста ответа.

Использует WS_EX_TRANSPARENT на top-level окне: пока курсор находится над текстом
ответа, окно становится «прозрачным» для мыши — клики и колесо уходят в окно под
ним (браузер с тестом), в том числе в другое приложение. Когда курсор над шапкой,
статусом, скроллбаром или нижней панелью, стиль снимается и оверлей кликабелен.

Позиция курсора опрашивается по таймеру (GetCursorPos), поэтому не важно, что
прозрачное окно само не получает мышиных событий.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from .winapi import (
    IS_WINDOWS,
    WS_EX_TRANSPARENT,
    get_toplevel_hwnd,
    set_exstyle_flag,
)

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetCursorPos.restype = wintypes.BOOL


class ClickThroughController:
    """Включает WS_EX_TRANSPARENT, только пока курсор внутри заданной области."""

    def __init__(self, window):
        self.window = window
        self._enabled = True
        self._zone: tuple[int, int, int, int] | None = None
        self._transparent = False

    # ---------------------------------------------------------------- public

    def install(self) -> None:
        self._apply_state()

    def refresh(self) -> None:
        # HWND верхнего уровня у Tk не меняется; метод оставлен для совместимости.
        return

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self._apply_state()

    def set_zone(self, zone: tuple[int, int, int, int] | None) -> None:
        """Экранный прямоугольник (left, top, right, bottom) текста ответа."""
        self._zone = zone
        self._apply_state()

    def clear_zone(self) -> None:
        self._zone = None
        self._apply_state()

    def update_pointer(self) -> None:
        """Вызывается по таймеру: переключает прозрачность при входе/выходе курсора из зоны."""
        self._apply_state()

    # ---------------------------------------------------------------- internal

    def _cursor_in_zone(self) -> bool:
        if self._zone is None or not IS_WINDOWS:
            return False
        point = wintypes.POINT()
        if not _user32.GetCursorPos(ctypes.byref(point)):
            return False
        left, top, right, bottom = self._zone
        return left <= point.x < right and top <= point.y < bottom

    def _apply_state(self) -> None:
        if not IS_WINDOWS:
            return
        should_be_transparent = bool(self._enabled and self._zone is not None and self._cursor_in_zone())
        if should_be_transparent == self._transparent:
            return
        hwnd = get_toplevel_hwnd(self.window)
        if not hwnd:
            return
        set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, should_be_transparent)
        self._transparent = should_be_transparent
