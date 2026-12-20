"""Глобальные горячие клавиши через Win32 RegisterHotKey (без сторонних библиотек)."""

from __future__ import annotations

import ctypes
import threading
from ctypes import wintypes
from dataclasses import dataclass

from .winapi import IS_WINDOWS

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_MOD_NAMES = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}

_SPECIAL_VK = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "ins": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pgup": 0x21,
    "pagedown": 0x22,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "printscreen": 0x2C,
    "prtsc": 0x2C,
    "pause": 0x13,
}


def parse_hotkey(combo: str) -> tuple[int, int]:
    """'ctrl+shift+s' или 'F8' -> (modifiers, virtual-key). Бросает ValueError."""
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("пустая комбинация")
    parts = [part.strip().lower() for part in combo.replace(" ", "").split("+") if part.strip()]
    if not parts:
        raise ValueError("пустая комбинация")

    modifiers = 0
    key: str | None = None
    for part in parts:
        if part in _MOD_NAMES:
            modifiers |= _MOD_NAMES[part]
        elif key is None:
            key = part
        else:
            raise ValueError(f"лишняя клавиша «{part}»")

    if key is None:
        raise ValueError("нет основной клавиши")

    if key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif key in _SPECIAL_VK:
        vk = _SPECIAL_VK[key]
    elif len(key) == 1 and ("a" <= key <= "z" or "0" <= key <= "9"):
        vk = ord(key.upper())
    else:
        raise ValueError(f"неизвестная клавиша «{key}»")
    return modifiers, vk


@dataclass(frozen=True)
class HotkeyBinding:
    action: str
    label: str
    modifiers: int
    vk: int


def build_bindings(hotkey_map: dict[str, str]) -> tuple[list[HotkeyBinding], list[tuple[str, str, str]]]:
    """Собрать биндинги из конфига. Возвращает (bindings, errors[(action, combo, reason)])."""
    bindings: list[HotkeyBinding] = []
    errors: list[tuple[str, str, str]] = []
    used: dict[tuple[int, int], str] = {}
    for action, combo in hotkey_map.items():
        try:
            modifiers, vk = parse_hotkey(combo)
        except ValueError as exc:
            errors.append((action, str(combo), str(exc)))
            continue
        signature = (modifiers | MOD_NOREPEAT, vk)
        if signature in used:
            errors.append((action, combo, f"дублирует {used[signature]}"))
            continue
        used[signature] = action
        bindings.append(HotkeyBinding(action=action, label=str(combo), modifiers=modifiers, vk=vk))
    return bindings, errors


class HotkeyThread(threading.Thread):
    """Поток с циклом сообщений Windows, принимающий WM_HOTKEY."""

    def __init__(self, bindings: list[HotkeyBinding], on_hotkey):
        super().__init__(name="hotkeys", daemon=True)
        self.bindings = bindings
        self.on_hotkey = on_hotkey
        self.errors: list[tuple[str, str, str]] = []
        self.registered: list[HotkeyBinding] = []
        self.ready = threading.Event()
        self._thread_id: int | None = None
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WINDOWS else None

    def run(self) -> None:  # pragma: no cover - требует Windows
        if not IS_WINDOWS or self._user32 is None:
            self.ready.set()
            return
        user32 = self._user32
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = int(kernel32.GetCurrentThreadId())

        # Важно: сначала создать очередь сообщений потока.
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        for index, binding in enumerate(self.bindings, start=1):
            ok = user32.RegisterHotKey(None, index, binding.modifiers | MOD_NOREPEAT, binding.vk)
            if ok:
                self.registered.append(binding)
            else:
                error_code = ctypes.get_last_error()
                reason = (
                    "комбинация уже занята другой программой"
                    if error_code == 1409
                    else f"код ошибки Windows {error_code}"
                )
                self.errors.append((binding.action, binding.label, reason))
        self.ready.set()

        try:
            while True:
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                if msg.message == WM_HOTKEY:
                    index = int(msg.wParam)
                    if 1 <= index <= len(self.bindings):
                        binding = self.bindings[index - 1]
                        # Регистрировали по index, даже если часть не удалась.
                        try:
                            self.on_hotkey(binding.action)
                        except Exception:
                            pass
        finally:
            for index, binding in enumerate(self.bindings, start=1):
                if binding in self.registered:
                    user32.UnregisterHotKey(None, index)

    def stop(self) -> None:  # pragma: no cover - требует Windows
        if not IS_WINDOWS or self._user32 is None:
            return
        if self._thread_id:
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
