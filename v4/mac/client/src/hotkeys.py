"""Глобальные горячие клавиши и кнопки мыши (Win32 RegisterHotKey + WH_MOUSE_LL)."""

from __future__ import annotations

import ctypes
import threading
from dataclasses import dataclass

from .winapi import IS_MACOS, IS_WINDOWS

if IS_WINDOWS:
    from ctypes import wintypes

WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
WM_APP_MOUSE_HOTKEY = 0x8001

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# Виртуальные коды мыши (>= 0x1000 — не пересекаются с клавиатурными Win32 VK 0x01..0xFF)
MOUSE_RIGHT = 0x1002
MOUSE_MIDDLE = 0x1003
MOUSE_X1 = 0x1004
MOUSE_X2 = 0x1005

WH_MOUSE_LL = 14
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_XBUTTONDOWN = 0x020B
WM_XBUTTONUP = 0x020C

VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C

_MOD_NAMES = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
}

_MOUSE_VK = {
    "mousemid": MOUSE_MIDDLE,
    "mousemiddle": MOUSE_MIDDLE,
    "middle": MOUSE_MIDDLE,
    "mbutton": MOUSE_MIDDLE,
    "mmb": MOUSE_MIDDLE,
    "mouse3": MOUSE_MIDDLE,
    "скм": MOUSE_MIDDLE,
    "mouse4": MOUSE_X1,
    "xbutton1": MOUSE_X1,
    "mb4": MOUSE_X1,
    "xb1": MOUSE_X1,
    "mouseback": MOUSE_X1,
    "mouse5": MOUSE_X2,
    "xbutton2": MOUSE_X2,
    "mb5": MOUSE_X2,
    "xb2": MOUSE_X2,
    "mouseforward": MOUSE_X2,
    "rmb": MOUSE_RIGHT,
    "mouseright": MOUSE_RIGHT,
    "rbutton": MOUSE_RIGHT,
    "mouse2": MOUSE_RIGHT,
    "пкм": MOUSE_RIGHT,
}

_SPECIAL_VK = {
    "space": 0x20,
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "backspace": 0x08,
    "esc": 0x1B,
    "escape": 0x1B,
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
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "capslock": 0x14,
    "caps": 0x14,
    "pause": 0x13,
    "scrolllock": 0x91,
    "printscreen": 0x2C,
    "num0": 0x60,
    "num1": 0x61,
    "num2": 0x62,
    "num3": 0x63,
    "num4": 0x64,
    "num5": 0x65,
    "num6": 0x66,
    "num7": 0x67,
    "num8": 0x68,
    "num9": 0x69,
    "num*": 0x6A,
    "num+": 0x6B,
    "num-": 0x6D,
    "num.": 0x6E,
    "num/": 0x6F,
    "`": 0xC0,
    "~": 0xC0,
    "tilde": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
}

# Обратная таблица Win32 VK -> каноничное имя клавиши (для интерактивной записи хоткеев)
VK_TO_CANONICAL: dict[int, str] = {
    0x20: "Space",
    0x0D: "Enter",
    0x09: "Tab",
    0x08: "Backspace",
    0x2D: "Insert",
    0x2E: "Delete",
    0x24: "Home",
    0x23: "End",
    0x21: "PageUp",
    0x22: "PageDown",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x14: "CapsLock",
    0x13: "Pause",
    0x2C: "PrintScreen",
    0xC0: "`",
    0xBD: "-",
    0xBB: "=",
    0xDB: "[",
    0xDD: "]",
    0xDC: "\\",
    0xBA: ";",
    0xDE: "'",
    0xBC: ",",
    0xBE: ".",
    0xBF: "/",
    0x6A: "Num*",
    0x6B: "Num+",
    0x6D: "Num-",
    0x6E: "Num.",
    0x6F: "Num/",
    MOUSE_MIDDLE: "MouseMid",
    MOUSE_X1: "Mouse4",
    MOUSE_X2: "Mouse5",
    MOUSE_RIGHT: "RMB",
}
for _i in range(1, 25):
    VK_TO_CANONICAL[0x70 + _i - 1] = f"F{_i}"
for _i in range(10):
    VK_TO_CANONICAL[0x60 + _i] = f"Num{_i}"
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    VK_TO_CANONICAL[ord(_ch)] = _ch


def is_mouse_vk(vk: int) -> bool:
    return int(vk) >= 0x1000


def format_combo(modifiers: int, vk: int) -> str:
    """Собрать каноничную строку хоткея из флагов модификаторов и кода клавиши/мыши."""
    parts: list[str] = []
    if modifiers & MOD_CONTROL:
        parts.append("Ctrl")
    if modifiers & MOD_ALT:
        parts.append("Alt")
    if modifiers & MOD_SHIFT:
        parts.append("Shift")
    if modifiers & MOD_WIN:
        parts.append("Win")
    key_name = VK_TO_CANONICAL.get(vk)
    if not key_name:
        raise ValueError(f"неподдерживаемый код {vk:#x}")
    parts.append(key_name)
    return "+".join(parts)


def parse_hotkey(combo: str) -> tuple[int, int]:
    if not isinstance(combo, str) or not combo.strip():
        raise ValueError("пустая комбинация")
    raw = combo.strip().replace(" ", "")
    # Защищаем «Num+» перед разбиением по «+», чтобы «Num+» / «Ctrl+Num+» не превращались в «num»!
    low_raw = raw.lower()
    if low_raw == "num+" or low_raw.endswith("+num+"):
        raw = raw[:-4] + "__NUMPLUS__"
    tokens = [
        ("num+" if p == "__numplus__" else p)
        for p in (part.strip().lower() for part in raw.split("+"))
        if p
    ]
    modifiers = 0
    key: str | None = None
    for part in tokens:
        if part in _MOD_NAMES:
            modifiers |= _MOD_NAMES[part]
        elif key is None:
            key = part
        else:
            raise ValueError(f"лишняя клавиша «{part}»")
    if key is None:
        raise ValueError("нет основной клавиши")

    if key in _MOUSE_VK:
        vk = _MOUSE_VK[key]
        if vk == MOUSE_RIGHT and modifiers == 0:
            raise ValueError("ПКМ (RMB) требует модификатор, например Alt+RMB или Ctrl+RMB")
        return modifiers, vk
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

    @property
    def is_mouse(self) -> bool:
        return is_mouse_vk(self.vk)


def build_bindings(hotkey_map: dict[str, str]) -> tuple[list[HotkeyBinding], list[tuple[str, str, str]]]:
    bindings: list[HotkeyBinding] = []
    errors: list[tuple[str, str, str]] = []
    used: dict[tuple[int, int], str] = {}
    for action, combo in hotkey_map.items():
        try:
            mods, vk = parse_hotkey(combo)
        except ValueError as exc:
            errors.append((action, str(combo), str(exc)))
            continue
        sig = (mods | MOD_NOREPEAT, vk)
        if sig in used:
            errors.append((action, combo, f"дублирует {used[sig]}"))
            continue
        used[sig] = action
        bindings.append(HotkeyBinding(action=action, label=str(combo), modifiers=mods, vk=vk))
    return bindings, errors


if IS_WINDOWS:
    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    _HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
else:
    _MSLLHOOKSTRUCT = None
    _HOOKPROC = None


def _fourcc(text: str) -> int:
    raw = text.encode("ascii")
    return (raw[0] << 24) | (raw[1] << 16) | (raw[2] << 8) | raw[3]


# Windows VK -> macOS Carbon virtual key code (ANSI layout).
_MAC_KEYCODES: dict[int, int] = {
    0x20: 49, 0x0D: 36, 0x09: 48, 0x08: 51, 0x1B: 53, 0x2E: 117,
    0x24: 115, 0x23: 119, 0x21: 116, 0x22: 121, 0x25: 123, 0x26: 126,
    0x27: 124, 0x28: 125,
    0x41: 0, 0x53: 1, 0x44: 2, 0x46: 3, 0x48: 4, 0x47: 5, 0x5A: 6,
    0x58: 7, 0x43: 8, 0x56: 9, 0x42: 11, 0x51: 12, 0x57: 13, 0x45: 14,
    0x52: 15, 0x59: 16, 0x54: 17, 0x31: 18, 0x32: 19, 0x33: 20, 0x34: 21,
    0x36: 22, 0x35: 23, 0x39: 25, 0x37: 26, 0x38: 28, 0x30: 29, 0x4F: 31,
    0x55: 32, 0x49: 34, 0x50: 35, 0x4C: 37, 0x4A: 38, 0x4B: 40, 0x4E: 45,
    0x4D: 46,
    0x70: 122, 0x71: 120, 0x72: 99, 0x73: 118, 0x74: 96, 0x75: 97,
    0x76: 98, 0x77: 100, 0x78: 101, 0x79: 109, 0x7A: 103, 0x7B: 111,
    0x7C: 105, 0x7D: 107, 0x7E: 113,  # F13..F15
    0xC0: 50, 0xBD: 27, 0xBB: 24, 0xDB: 33, 0xDD: 30, 0xDC: 42,
    0xBA: 41, 0xDE: 39, 0xBC: 43, 0xBE: 47, 0xBF: 44,
    0x60: 82, 0x61: 83, 0x62: 84, 0x63: 85, 0x64: 86, 0x65: 87,
    0x66: 88, 0x67: 89, 0x68: 91, 0x69: 92,
    0x6A: 67, 0x6B: 69, 0x6D: 78, 0x6E: 65, 0x6F: 75,
}


def _mac_modifiers(windows_mods: int) -> int:
    mods = 0
    if windows_mods & MOD_CONTROL:
        mods |= 0x1000  # controlKey
    if windows_mods & MOD_ALT:
        mods |= 0x0800  # optionKey
    if windows_mods & MOD_SHIFT:
        mods |= 0x0200  # shiftKey
    if windows_mods & MOD_WIN:
        mods |= 0x0100  # cmdKey (Win -> Cmd на Mac)
    return mods


class HotkeyThread(threading.Thread):
    """Глобальный перехват клавиатуры (RegisterHotKey) и кнопок мыши (WH_MOUSE_LL)."""

    def __init__(self, bindings: list[HotkeyBinding], on_hotkey):
        super().__init__(name="v4-hotkeys", daemon=True)
        self.bindings = bindings
        self.on_hotkey = on_hotkey
        self.errors: list[tuple[str, str, str]] = []
        self.registered: list[HotkeyBinding] = []
        self.ready = threading.Event()
        self._thread_id: int | None = None
        self._paused: bool = False
        self._hook_proc_ref = None
        self._user32 = ctypes.WinDLL("user32", use_last_error=True) if IS_WINDOWS else None
        self._mac_stop = threading.Event()
        self._mac_refs: list = []
        self._mac_callback = None

    def set_paused(self, paused: bool) -> None:
        """Временно приостановить глобальный перехват (например, пока открыта запись хоткея)."""
        self._paused = bool(paused)

    def _current_modifiers(self) -> int:
        if self._user32 is None:
            return 0
        get_key = self._user32.GetAsyncKeyState
        mods = 0
        if get_key(VK_CONTROL) & 0x8000:
            mods |= MOD_CONTROL
        if get_key(VK_MENU) & 0x8000:
            mods |= MOD_ALT
        if get_key(VK_SHIFT) & 0x8000:
            mods |= MOD_SHIFT
        if (get_key(VK_LWIN) & 0x8000) or (get_key(VK_RWIN) & 0x8000):
            mods |= MOD_WIN
        return mods

    def run(self) -> None:  # pragma: no cover
        if IS_MACOS:
            self._run_mac()
            return
        if not IS_WINDOWS or self._user32 is None:
            self.ready.set()
            return
        user32 = self._user32
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._thread_id = int(kernel32.GetCurrentThreadId())
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        kb_by_id: dict[int, HotkeyBinding] = {}
        mouse_bindings: list[tuple[int, HotkeyBinding]] = []
        mouse_by_id: dict[int, HotkeyBinding] = {}

        for idx, b in enumerate(self.bindings, start=1):
            if b.is_mouse:
                mouse_bindings.append((idx, b))
                mouse_by_id[idx] = b
            else:
                if user32.RegisterHotKey(None, idx, b.modifiers | MOD_NOREPEAT, b.vk):
                    kb_by_id[idx] = b
                    self.registered.append(b)
                else:
                    code = ctypes.get_last_error()
                    reason = "занята другой программой" if code == 1409 else f"ошибка Windows {code}"
                    self.errors.append((b.action, b.label, reason))

        mouse_hook = None
        if mouse_bindings and _HOOKPROC is not None:
            user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL

            mouse_lookup: dict[tuple[int, int], int] = {
                (b.modifiers, b.vk): idx for idx, b in mouse_bindings
            }
            suppressed_ups: set[int] = set()

            def _mouse_proc(n_code: int, w_param: int, l_param: int) -> int:
                if n_code >= 0 and not self._paused:
                    wp = int(w_param)
                    if wp in (WM_MBUTTONDOWN, WM_XBUTTONDOWN, WM_RBUTTONDOWN):
                        vk = 0
                        if wp == WM_MBUTTONDOWN:
                            vk = MOUSE_MIDDLE
                        elif wp == WM_RBUTTONDOWN:
                            vk = MOUSE_RIGHT
                        elif wp == WM_XBUTTONDOWN and l_param:
                            info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                            xbtn = (int(info.mouseData) >> 16) & 0xFFFF
                            vk = MOUSE_X1 if xbtn == 1 else (MOUSE_X2 if xbtn == 2 else 0)
                        if vk:
                            mods = self._current_modifiers()
                            hit_id = mouse_lookup.get((mods, vk))
                            if hit_id is not None and self._thread_id:
                                suppressed_ups.add(vk)
                                user32.PostThreadMessageW(self._thread_id, WM_APP_MOUSE_HOTKEY, hit_id, 0)
                                return 1
                    elif wp in (WM_MBUTTONUP, WM_XBUTTONUP, WM_RBUTTONUP):
                        vk = 0
                        if wp == WM_MBUTTONUP:
                            vk = MOUSE_MIDDLE
                        elif wp == WM_RBUTTONUP:
                            vk = MOUSE_RIGHT
                        elif wp == WM_XBUTTONUP and l_param:
                            info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                            xbtn = (int(info.mouseData) >> 16) & 0xFFFF
                            vk = MOUSE_X1 if xbtn == 1 else (MOUSE_X2 if xbtn == 2 else 0)
                        if vk and vk in suppressed_ups:
                            suppressed_ups.discard(vk)
                            return 1
                return int(user32.CallNextHookEx(None, n_code, w_param, l_param))

            self._hook_proc_ref = _HOOKPROC(_mouse_proc)
            mouse_hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_proc_ref, None, 0)
            if mouse_hook:
                for _idx, b in mouse_bindings:
                    self.registered.append(b)
            else:
                code = ctypes.get_last_error()
                for _idx, b in mouse_bindings:
                    self.errors.append((b.action, b.label, f"ошибка хука мыши {code}"))

        self.ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if self._paused:
                    continue
                if msg.message == WM_HOTKEY:
                    b = kb_by_id.get(int(msg.wParam))
                    if b is not None:
                        try:
                            self.on_hotkey(b.action)
                        except Exception:
                            pass
                elif msg.message == WM_APP_MOUSE_HOTKEY:
                    b = mouse_by_id.get(int(msg.wParam))
                    if b is not None:
                        try:
                            self.on_hotkey(b.action)
                        except Exception:
                            pass
        finally:
            if mouse_hook:
                user32.UnhookWindowsHookEx(mouse_hook)
            self._hook_proc_ref = None
            for idx in kb_by_id:
                user32.UnregisterHotKey(None, idx)

    def stop(self) -> None:  # pragma: no cover
        if IS_MACOS:
            self._mac_stop.set()
            return
        if IS_WINDOWS and self._user32 is not None and self._thread_id:
            self._user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    # ------------------------------------------------------------------ macOS

    def _run_mac(self) -> None:
        """Carbon RegisterEventHotKey: не требует Accessibility-разрешения."""
        try:
            carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
        except Exception as exc:
            self.errors.append(("*", "macOS", f"Carbon недоступен: {exc}"))
            self.ready.set()
            return

        class EventTypeSpec(ctypes.Structure):
            _fields_ = [("eventClass", ctypes.c_uint32), ("eventKind", ctypes.c_uint32)]

        class EventHotKeyID(ctypes.Structure):
            _fields_ = [("signature", ctypes.c_uint32), ("id", ctypes.c_uint32)]

        EventHandlerUPP = ctypes.CFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        carbon.GetApplicationEventTarget.argtypes = []
        carbon.GetApplicationEventTarget.restype = ctypes.c_void_p
        carbon.InstallEventHandler.argtypes = [
            ctypes.c_void_p, EventHandlerUPP, ctypes.c_ulong, ctypes.POINTER(EventTypeSpec),
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        carbon.InstallEventHandler.restype = ctypes.c_int32
        carbon.RegisterEventHotKey.argtypes = [
            ctypes.c_uint32, ctypes.c_uint32, EventHotKeyID, ctypes.c_void_p, ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        carbon.RegisterEventHotKey.restype = ctypes.c_int32
        carbon.UnregisterEventHotKey.argtypes = [ctypes.c_void_p]
        carbon.UnregisterEventHotKey.restype = ctypes.c_int32
        carbon.GetEventParameter.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
            ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.c_void_p,
        ]
        carbon.GetEventParameter.restype = ctypes.c_int32
        carbon.RemoveEventHandler.argtypes = [ctypes.c_void_p]
        carbon.RemoveEventHandler.restype = ctypes.c_int32

        target = carbon.GetApplicationEventTarget()
        hotspot_by_id: dict[int, HotkeyBinding] = {}
        handler_ref = ctypes.c_void_p()
        signature = _fourcc("NOIT")
        spec = EventTypeSpec(_fourcc("keyb"), 5)  # kEventHotKeyPressed

        def _on_event(_call_ref, event, _user_data):
            try:
                hk = EventHotKeyID()
                actual = ctypes.c_uint32(0)
                status = carbon.GetEventParameter(
                    event, _fourcc("----"), _fourcc("hkid"), ctypes.byref(actual),
                    ctypes.sizeof(EventHotKeyID), None, ctypes.byref(hk),
                )
                if status == 0 and not self._paused:
                    b = hotspot_by_id.get(int(hk.id))
                    if b is not None:
                        try:
                            self.on_hotkey(b.action)
                        except Exception:
                            pass
            except Exception:
                pass
            return 0

        self._mac_callback = EventHandlerUPP(_on_event)
        try:
            status = carbon.InstallEventHandler(
                target, self._mac_callback, 1, ctypes.byref(spec), None, ctypes.byref(handler_ref)
            )
            if status != 0:
                self.errors.append(("*", "macOS", f"InstallEventHandler: ошибка {status}"))
                self.ready.set()
                return

            for idx, b in enumerate(self.bindings, start=1):
                if b.is_mouse:
                    self.errors.append((b.action, b.label, "кнопки мыши на macOS не поддерживаются"))
                    continue
                keycode = _MAC_KEYCODES.get(int(b.vk))
                if keycode is None:
                    self.errors.append((b.action, b.label, "клавиша не поддерживается на macOS"))
                    continue
                ref = ctypes.c_void_p()
                hk_id = EventHotKeyID(signature, idx)
                status = carbon.RegisterEventHotKey(
                    keycode, _mac_modifiers(int(b.modifiers)), hk_id, target, 0, ctypes.byref(ref)
                )
                if status == 0 and ref.value:
                    self._mac_refs.append(ref)
                    hotspot_by_id[idx] = b
                    self.registered.append(b)
                else:
                    self.errors.append((b.action, b.label, f"занята или ошибка macOS {status}"))
            self.ready.set()
            while not self._mac_stop.wait(0.25):
                pass
        finally:
            for ref in self._mac_refs:
                try:
                    carbon.UnregisterEventHotKey(ref)
                except Exception:
                    pass
            self._mac_refs.clear()
            if handler_ref.value:
                try:
                    carbon.RemoveEventHandler(handler_ref)
                except Exception:
                    pass
