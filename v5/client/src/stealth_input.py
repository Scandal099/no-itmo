"""Ввод для окон, которые не должны активироваться (SEB: без foreground/capture-start).

Окно с WS_EX_NOACTIVATE не становится foreground-окном при клике, но обычные
QMouseEvent/QKeyEvent тогда не приходят: Qt-плагин не получает активацию, а
пользователь не может печатать. Здесь клики доставляются в виджеты напрямую
через QApplication.sendEvent (без SetCapture), а клавиатура — через
WH_KEYBOARD_LL, пока выбран текстовый виджет.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

from PySide6 import QtCore, QtGui, QtWidgets

from .winapi import IS_WINDOWS, WS_EX_NOACTIVATE, set_exstyle_flag


def is_stealth_mode() -> bool:
    """True, когда оверлей работает на отдельном input-desktop (SEB и т.п.)."""
    return sys.platform == "win32" and os.environ.get("NOITMO_DESKTOP_CHILD") == "1"


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, wintypes.HINSTANCE, wintypes.DWORD]
    _user32.SetWindowsHookExW.restype = ctypes.c_void_p
    _user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    _user32.CallNextHookEx.restype = ctypes.c_ssize_t
    _user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    _user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    _user32.ToUnicodeEx.argtypes = [
        wintypes.UINT,
        wintypes.UINT,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        ctypes.c_int,
        wintypes.UINT,
        wintypes.HKL,
    ]
    _user32.ToUnicodeEx.restype = ctypes.c_int
    _user32.GetKeyboardLayout.argtypes = [wintypes.DWORD]
    _user32.GetKeyboardLayout.restype = wintypes.HKL
    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    class _KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", wintypes.DWORD),
            ("scanCode", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

_WM_KEYDOWN = 0x0100
_WM_KEYUP = 0x0101
_WM_SYSKEYDOWN = 0x0104
_WM_SYSKEYUP = 0x0105
_WH_KEYBOARD_LL = 13
_VK_LBUTTON = 0x01
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_CAPITAL = 0x14

_SPECIAL_KEYS = {
    0x08: QtCore.Qt.Key.Key_Backspace,
    0x09: QtCore.Qt.Key.Key_Tab,
    0x0D: QtCore.Qt.Key.Key_Return,
    0x1B: QtCore.Qt.Key.Key_Escape,
    0x2D: QtCore.Qt.Key.Key_Insert,
    0x2E: QtCore.Qt.Key.Key_Delete,
    0x21: QtCore.Qt.Key.Key_PageUp,
    0x22: QtCore.Qt.Key.Key_PageDown,
    0x23: QtCore.Qt.Key.Key_End,
    0x24: QtCore.Qt.Key.Key_Home,
    0x25: QtCore.Qt.Key.Key_Left,
    0x26: QtCore.Qt.Key.Key_Up,
    0x27: QtCore.Qt.Key.Key_Right,
    0x28: QtCore.Qt.Key.Key_Down,
}


def _qt_key_for_vk(vk: int):
    key = _SPECIAL_KEYS.get(vk)
    if key is not None:
        return key
    if 0x41 <= vk <= 0x5A:
        return QtCore.Qt.Key(QtCore.Qt.Key.Key_A.value + vk - 0x41)
    if 0x30 <= vk <= 0x39:
        return QtCore.Qt.Key(QtCore.Qt.Key.Key_0.value + vk - 0x30)
    if 0x60 <= vk <= 0x69:
        return QtCore.Qt.Key(QtCore.Qt.Key.Key_0.value + vk - 0x60)
    return QtCore.Qt.Key.Key_unknown


def _current_mod_active(vk: int) -> bool:
    try:
        return bool(_user32.GetAsyncKeyState(vk) & 0x8000)
    except Exception:
        return False


def _root_window_at_cursor() -> int:
    try:
        pt = wintypes.POINT()
        _user32.GetCursorPos(ctypes.byref(pt))
        hwnd = int(_user32.WindowFromPoint(pt) or 0)
        if hwnd:
            root = int(_user32.GetAncestor(hwnd, 2) or 0)
            return root or hwnd
    except Exception:
        pass
    return 0


def _window_process_id(hwnd: int) -> int:
    try:
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def _is_text_input(widget: QtWidgets.QWidget | None) -> bool:
    if widget is None:
        return False
    return isinstance(
        widget,
        (
            QtWidgets.QLineEdit,
            QtWidgets.QTextEdit,
            QtWidgets.QPlainTextEdit,
            QtWidgets.QAbstractSpinBox,
        ),
    )


class _StealthInputRouter(QtCore.QObject):
    """Один роутер на приложение: перехват клавиатуры и сброс при клике мимо."""

    def __init__(self) -> None:
        super().__init__()
        self._window: QtWidgets.QWidget | None = None
        self._mouse_target: QtWidgets.QWidget | None = None
        self._key_target: QtWidgets.QWidget | None = None
        self._hook = None
        self._hook_proc = None
        self._was_down = False
        self._pid = os.getpid()
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(40)
        self._timer.timeout.connect(self._poll)
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        # В SEB-режиме всплывающие подсказки — это отдельные top-level окна Qt.
        if event.type() == QtCore.QEvent.Type.ToolTip and is_stealth_mode():
            return True
        # Контекстные меню QLineEdit/QTextEdit тоже создают popup-окна.
        if event.type() == QtCore.QEvent.Type.ContextMenu and is_stealth_mode():
            return True
        return False

    # ------------------------------------------------------------------ state
    def activate(
        self,
        window: QtWidgets.QWidget,
        mouse_target: QtWidgets.QWidget | None = None,
        key_target: QtWidgets.QWidget | None = None,
    ) -> None:
        self._window = window
        self._mouse_target = mouse_target
        self._key_target = key_target if _is_text_input(key_target) else None
        self._install_hook()
        if not self._timer.isActive():
            self._timer.start()

    def clear(self, window: QtWidgets.QWidget | None = None) -> None:
        if window is not None and self._window is not window:
            return
        self._window = None
        self._mouse_target = None
        self._key_target = None

    def set_key_target(self, target: QtWidgets.QWidget | None) -> None:
        self._key_target = target if _is_text_input(target) else None

    # ------------------------------------------------------------------ hooks
    def _install_hook(self) -> None:
        if not IS_WINDOWS or self._hook is not None:
            return
        try:
            self._hook_proc = _HOOKPROC(self._keyboard_hook)
            self._hook = _user32.SetWindowsHookExW(
                _WH_KEYBOARD_LL, ctypes.cast(self._hook_proc, ctypes.c_void_p), None, 0
            )
        except Exception:
            self._hook = None

    def _call_next(self, n_code: int, w_param: int, l_param: int) -> int:
        try:
            return int(_user32.CallNextHookEx(None, n_code, w_param, l_param))
        except Exception:
            return 0

    def _keyboard_hook(self, n_code: int, w_param: int, l_param: int) -> int:
        try:
            if n_code >= 0 and self._window is not None and self._key_target is not None:
                try:
                    if not self._window.isVisible():
                        self.clear()
                        return self._call_next(n_code, w_param, l_param)
                except Exception:
                    self.clear()
                    return self._call_next(n_code, w_param, l_param)
                if w_param in (_WM_KEYDOWN, _WM_SYSKEYDOWN):
                    kb = ctypes.cast(l_param, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                    self._dispatch_key(int(kb.vkCode), int(kb.scanCode))
                    return 1
                if w_param in (_WM_KEYUP, _WM_SYSKEYUP):
                    return 1
            return self._call_next(n_code, w_param, l_param)
        except Exception:
            return self._call_next(n_code, w_param, l_param)

    def _dispatch_key(self, vk: int, scan_code: int) -> None:
        target = self._key_target
        if target is None:
            return
        mods = QtCore.Qt.KeyboardModifier.NoModifier
        if _current_mod_active(_VK_CONTROL):
            mods |= QtCore.Qt.KeyboardModifier.ControlModifier
        if _current_mod_active(_VK_SHIFT):
            mods |= QtCore.Qt.KeyboardModifier.ShiftModifier
        if _current_mod_active(_VK_MENU):
            mods |= QtCore.Qt.KeyboardModifier.AltModifier
        text = ""
        if not (
            mods
            & (
                QtCore.Qt.KeyboardModifier.ControlModifier
                | QtCore.Qt.KeyboardModifier.AltModifier
            )
        ):
            try:
                state = (ctypes.c_ubyte * 256)()
                if _current_mod_active(_VK_SHIFT):
                    state[0x10] = 0x80
                if _current_mod_active(_VK_CAPITAL):
                    state[0x14] = 0x01
                buf = ctypes.create_unicode_buffer(8)
                fg = _user32.GetForegroundWindow()
                hkl = _user32.GetKeyboardLayout(_user32.GetWindowThreadProcessId(fg, None))
                n = _user32.ToUnicodeEx(
                    vk, scan_code, ctypes.cast(state, ctypes.c_void_p), buf, 8, 0, hkl
                )
                if n > 0:
                    text = buf.value[:n]
            except Exception:
                text = ""
        key = _qt_key_for_vk(vk)
        if vk == 0x0D:
            text = "\r"
        elif vk == 0x1B:
            text = "\x1b"
        event = QtGui.QKeyEvent(QtCore.QEvent.Type.KeyPress, key, mods, text)
        QtWidgets.QApplication.sendEvent(target, event)

    def _poll(self) -> None:
        if self._window is None:
            self._timer.stop()
            return
        try:
            down = bool(_user32.GetAsyncKeyState(_VK_LBUTTON) & 0x8000)
            if down and not self._was_down:
                root = _root_window_at_cursor()
                if root and _window_process_id(root) != self._pid:
                    self.clear()
            self._was_down = down
        except Exception:
            pass


_ROUTER: _StealthInputRouter | None = None


def _router() -> _StealthInputRouter:
    global _ROUTER
    if _ROUTER is None:
        _ROUTER = _StealthInputRouter()
    return _ROUTER


def stealth_router() -> _StealthInputRouter:
    """Общий роутер ввода (нужен и главному окну для поля уточнения)."""
    return _router()


class StealthInputMixin:
    """Миксин для QDialog: NOACTIVATE-окно, но клики и ввод работают."""

    def _init_stealth_input(self, *, enabled: bool = True) -> None:
        self._stealth_input_enabled = bool(enabled and is_stealth_mode())
        self._stealth_mouse_target: QtWidgets.QWidget | None = None
        if self._stealth_input_enabled:
            _router()
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
            self.setWindowFlag(QtCore.Qt.WindowType.WindowDoesNotAcceptFocus, True)

    def _stealth_apply_win32(self) -> None:
        if not getattr(self, "_stealth_input_enabled", False):
            return
        try:
            hwnd = int(self.winId())
            if hwnd:
                set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
        except Exception:
            pass

    def _stealth_resolve_children(self, target: QtWidgets.QWidget, pos: QtCore.QPointF):
        """target + его предки до этого окна включительно."""
        out = []
        w: QtWidgets.QWidget | None = target
        while w is not None:
            out.append(w)
            if w is self:
                break
            w = w.parentWidget()
        return out

    def _stealth_send_mouse_to_children(
        self,
        event_type: QtCore.QEvent.Type,
        local_pos: QtCore.QPointF,
        global_pos: QtCore.QPointF,
        button: QtCore.Qt.MouseButton,
        buttons: QtCore.Qt.MouseButtons,
        modifiers: QtCore.Qt.KeyboardModifier,
        *,
        target_hint: QtWidgets.QWidget | None = None,
    ) -> QtWidgets.QWidget | None:
        target = target_hint
        if target is None:
            target = self.childAt(local_pos.toPoint()) or self
        accepted_widget: QtWidgets.QWidget | None = None
        for widget in self._stealth_resolve_children(target, local_pos):
            try:
                local = QtCore.QPointF(widget.mapFrom(self, local_pos.toPoint()))
                ev = QtGui.QMouseEvent(event_type, local, global_pos, button, buttons, modifiers)
                QtWidgets.QApplication.sendEvent(widget, ev)
                if ev.isAccepted():
                    accepted_widget = widget
                    break
            except Exception:
                continue
        return accepted_widget

    def nativeEvent(self, eventType, message):
        if getattr(self, "_stealth_input_enabled", False) and sys.platform == "win32":
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message in (0x0200, 0x0201, 0x0202, 0x0203, 0x0204, 0x0205):
                        # WM_MOUSEMOVE без нажатой кнопки отдаём Qt как обычно (hover).
                        if msg.message == 0x0200 and not (int(msg.wParam) & 0x0001):
                            return super().nativeEvent(eventType, message)
                        if msg.message == 0x0200 and self._stealth_mouse_target is None:
                            return super().nativeEvent(eventType, message)
                        global_pt = QtGui.QCursor.pos()
                        local_pt = self.mapFromGlobal(global_pt)
                        local_pos = QtCore.QPointF(local_pt)
                        global_pos = QtCore.QPointF(global_pt)
                        mods = QtCore.Qt.KeyboardModifier.NoModifier
                        if _current_mod_active(_VK_CONTROL):
                            mods |= QtCore.Qt.KeyboardModifier.ControlModifier
                        if _current_mod_active(_VK_SHIFT):
                            mods |= QtCore.Qt.KeyboardModifier.ShiftModifier
                        if _current_mod_active(_VK_MENU):
                            mods |= QtCore.Qt.KeyboardModifier.AltModifier
                        left = QtCore.Qt.MouseButton.LeftButton
                        right = QtCore.Qt.MouseButton.RightButton
                        none = QtCore.Qt.MouseButton.NoButton
                        if msg.message in (0x0201, 0x0203):
                            target = self.childAt(local_pt) or self
                            accepted = self._stealth_send_mouse_to_children(
                                QtCore.QEvent.Type.MouseButtonPress,
                                local_pos,
                                global_pos,
                                left,
                                left,
                                mods,
                                target_hint=target,
                            )
                            self._stealth_mouse_target = accepted or target
                            _router().activate(self, self._stealth_mouse_target, accepted)
                            return True, 0
                        if msg.message == 0x0202:
                            target = self._stealth_mouse_target or self
                            self._stealth_send_mouse_to_children(
                                QtCore.QEvent.Type.MouseButtonRelease,
                                local_pos,
                                global_pos,
                                left,
                                none,
                                mods,
                                target_hint=target,
                            )
                            self._stealth_mouse_target = None
                            return True, 0
                        if msg.message in (0x0204, 0x0205):
                            target = self.childAt(local_pt) or self
                            if msg.message == 0x0204:
                                self._stealth_mouse_target = target
                                _router().activate(self, target, None)
                                self._stealth_send_mouse_to_children(
                                    QtCore.QEvent.Type.MouseButtonPress,
                                    local_pos,
                                    global_pos,
                                    right,
                                    right,
                                    mods,
                                    target_hint=target,
                                )
                            else:
                                self._stealth_send_mouse_to_children(
                                    QtCore.QEvent.Type.MouseButtonRelease,
                                    local_pos,
                                    global_pos,
                                    right,
                                    none,
                                    mods,
                                    target_hint=target,
                                )
                                self._stealth_mouse_target = None
                            return True, 0
                        if msg.message == 0x0200:
                            target = self._stealth_mouse_target
                            if target is not None:
                                self._stealth_send_mouse_to_children(
                                    QtCore.QEvent.Type.MouseMove,
                                    local_pos,
                                    global_pos,
                                    none,
                                    left,
                                    mods,
                                    target_hint=target,
                                )
                                return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def _stealth_shutdown(self) -> None:
        if getattr(self, "_stealth_input_enabled", False):
            _router().clear(self)
