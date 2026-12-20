"""macOS-утилиты для NO ITMO v4: сокрытие из захвата, click-through, курсор, single-instance.

Файл сохраняет имя `winapi.py`, чтобы остальной код клиента (overlay, anchors,
settings_dialog, snip_overlay, config) не пришлось переписывать: на macOS
реализованы те же функции, что и в Windows-версии.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys
import time

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"

WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
HWND_TOPMOST = -1

BUNDLE_ID = "com.apple.systemuiserver.agent"
PROCESS_NAME = "SystemUIServer"

# Константы AppKit (числа, чтобы не падать, если PyObjC ещё не импортирован).
_NS_WINDOW_SHARING_NONE = 0
_NS_WINDOW_SHARING_READ_WRITE = 2
_NS_SCREEN_SAVER_WINDOW_LEVEL = 1000
_NS_COLLECTION_CAN_JOIN_ALL_SPACES = 1 << 0
_NS_COLLECTION_FULL_SCREEN_AUXILIARY = 1 << 8
_NS_ACTIVATION_POLICY_ACCESSORY = 1
_UF_HIDDEN = 0x8000


class _CGPoint(ctypes.Structure):
    _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]


class _CGSize(ctypes.Structure):
    _fields_ = [("width", ctypes.c_double), ("height", ctypes.c_double)]


class _CGRect(ctypes.Structure):
    _fields_ = [("origin", _CGPoint), ("size", _CGSize)]


_CGS_LIB = None
_CGS_TRIED = False


def _cgs_lib():
    """CoreGraphics (в нём экспортируется приватный CGS capture-exclude API)."""
    global _CGS_LIB, _CGS_TRIED
    if not IS_MACOS:
        return None
    if _CGS_TRIED:
        return _CGS_LIB
    _CGS_TRIED = True
    for path in (
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics",
        "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight",
    ):
        try:
            candidate = ctypes.CDLL(path)
            # Проверяем, что именно этот фреймворк экспортирует нужные символы.
            getattr(candidate, "CGSMainConnectionID")
            getattr(candidate, "CGSSetWindowCaptureExcludeShape")
            _CGS_LIB = candidate
            break
        except Exception:
            continue
    return _CGS_LIB


def _cgs_set_capture_exclude(ns_win, exclude: bool) -> bool:
    """Приватный WindowServer-фильтр: исключает окно и из ScreenCaptureKit.

    `NSWindow.sharingType = .none` не всегда учитывается современными
    ScreenCaptureKit-рекордерами. `CGSSetWindowCaptureExcludeShape` исключает
    область окна уже на уровне WindowServer — это тот же приём, что использует
    Chromium для privacy overlay.
    """
    if not IS_MACOS:
        return False
    lib = _cgs_lib()
    if lib is None:
        return False
    try:
        cid_fn = lib.CGSMainConnectionID
        cid_fn.argtypes = []
        cid_fn.restype = ctypes.c_uint32
        cid = int(cid_fn())
        wid = int(ns_win.windowNumber())
        if not cid or not wid:
            return False
        set_fn = lib.CGSSetWindowCaptureExcludeShape
        set_fn.argtypes = [ctypes.c_uint32, ctypes.c_long, ctypes.c_void_p]
        set_fn.restype = ctypes.c_int32
        if not exclude:
            return int(set_fn(cid, wid, None)) == 0

        # Большой регион в локальных координатах окна: покрывает окно при любом
        # изменении размера (WindowServer сам обрезает регион по границам окна).
        rect = _CGRect(_CGPoint(0.0, 0.0), _CGSize(100000.0, 100000.0))
        region = ctypes.c_void_p()
        created = False
        if hasattr(lib, "CGSNewRegionWithRect"):
            new_fn = lib.CGSNewRegionWithRect
            new_fn.argtypes = [ctypes.POINTER(_CGRect), ctypes.POINTER(ctypes.c_void_p)]
            new_fn.restype = ctypes.c_int32
            if int(new_fn(ctypes.byref(rect), ctypes.byref(region))) == 0 and region.value:
                created = True
        if not created and hasattr(lib, "CGRegionCreateWithRect"):
            create_fn = lib.CGRegionCreateWithRect
            create_fn.argtypes = [_CGRect]
            create_fn.restype = ctypes.c_void_p
            region = ctypes.c_void_p(create_fn(rect))
            created = bool(region.value)
        if not created or not region.value:
            return False
        try:
            err = int(set_fn(cid, wid, region))
        finally:
            try:
                if hasattr(lib, "CGSReleaseRegion"):
                    rel = lib.CGSReleaseRegion
                    rel.argtypes = [ctypes.c_void_p]
                    rel.restype = ctypes.c_int32
                    rel(region)
                else:
                    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
                    cf.CFRelease.argtypes = [ctypes.c_void_p]
                    cf.CFRelease(region)
            except Exception:
                pass
        return err == 0
    except Exception:
        return False


def _appkit():
    try:
        import AppKit  # type: ignore
        return AppKit
    except Exception:
        return None


def _quartz():
    try:
        import Quartz  # type: ignore
        return Quartz
    except Exception:
        return None


def _objc():
    try:
        import objc  # type: ignore
        return objc
    except Exception:
        return None


def _ns_window(obj_or_hwnd):
    """Получить NSWindow из QWidget/QMenu или из нативного winId (NSView*)."""
    AppKit = _appkit()
    objc = _objc()
    if AppKit is None or objc is None:
        return None
    try:
        if hasattr(obj_or_hwnd, "winId"):
            raw = int(obj_or_hwnd.winId())
        else:
            raw = int(obj_or_hwnd)
        if not raw:
            return None
        view = objc.objc_object(c_void_p=raw)
        # winId() у Qt на macOS — это NSView*; окно получаем через -window.
        try:
            if view.respondsToSelector_(b"window"):
                win = view.window()
                if win is not None:
                    return win
        except Exception:
            pass
        # Иногда передают уже NSWindow* — пробуем использовать как окно.
        if hasattr(view, "setSharingType_"):
            return view
    except Exception:
        pass
    return None


def _apply_mac_window_policy(window, exclude: bool) -> int:
    ns_win = _ns_window(window)
    if ns_win is None:
        return 0
    try:
        ns_win.setSharingType_(
            _NS_WINDOW_SHARING_NONE if exclude else _NS_WINDOW_SHARING_READ_WRITE
        )
    except Exception:
        pass
    try:
        ns_win.setLevel_(_NS_SCREEN_SAVER_WINDOW_LEVEL)
    except Exception:
        pass
    try:
        behavior = int(ns_win.collectionBehavior() or 0)
        ns_win.setCollectionBehavior_(
            behavior
            | _NS_COLLECTION_CAN_JOIN_ALL_SPACES
            | _NS_COLLECTION_FULL_SCREEN_AUXILIARY
        )
    except Exception:
        pass
    try:
        ns_win.setHidesOnDeactivate_(False)
    except Exception:
        pass
    try:
        _cgs_set_capture_exclude(ns_win, bool(exclude))
    except Exception:
        pass
    return WDA_EXCLUDEFROMCAPTURE if exclude else WDA_NONE


def set_dpi_awareness() -> None:
    # На macOS HiDPI-масштабирование делает Qt/Cocoa, отдельный вызов не нужен.
    return


def physical_to_logical_point(px: int, py: int) -> tuple[int, int]:
    """Совместимость с Windows High-DPI API: на macOS Quartz и Qt оба работают в points."""
    return int(px), int(py)


def physical_to_logical_rect(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Совместимость с Windows High-DPI API: на macOS Quartz и Qt оба работают в points."""
    return int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])


def logical_to_physical_rect(rect: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """Совместимость с Windows High-DPI API: на macOS Quartz и Qt оба работают в points."""
    return int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])


_SYSTEM_WINDOW_OWNERS: frozenset[str] = frozenset(
    {
        "window server",
        "dock",
        "wallpaper",
        "wallpaperagent",
        "control center",
        "notification center",
        "systemuiserver",
        "spotlight",
        "loginwindow",
        "universalcontrol",
        "screensaverengine",
        "screensaver",
        "screencaptureui",
    }
)


def has_screen_capture_permission() -> bool:
    """Проверить, реально ли действует разрешение macOS «Запись экрана» (включая детект протухшей ad-hoc подписи!).

    На macOS после обновления ad-hoc `.pkg` тумблер в «Запись экрана» может выглядеть включённым,
    но TCC молча отдаёт только обои рабочего стола и скрывает `kCGWindowName` у всех чужих окон.
    """
    if not IS_MACOS:
        return True
    Quartz = _quartz()
    if Quartz is None:
        return True
    try:
        if hasattr(Quartz, "CGPreflightScreenCaptureAccess"):
            if not bool(Quartz.CGPreflightScreenCaptureAccess()):
                return False
    except Exception:
        pass
    try:
        opts = (
            getattr(Quartz, "kCGWindowListOptionOnScreenOnly", 1 << 0)
            | getattr(Quartz, "kCGWindowListExcludeDesktopElements", 1 << 4)
        )
        windows = Quartz.CGWindowListCopyWindowInfo(opts, getattr(Quartz, "kCGNullWindowID", 0))
        if not windows:
            return True
        my_pid = os.getpid()
        foreign_normal = 0
        named_foreign = 0
        for w in windows:
            try:
                owner_pid = int(w.get(Quartz.kCGWindowOwnerPID, 0))
                layer = int(w.get(Quartz.kCGWindowLayer, 0))
                if owner_pid == my_pid or layer != 0:
                    continue
                alpha = float(w.get(Quartz.kCGWindowAlpha, 1.0))
                if alpha <= 0.05:
                    continue
                owner_name = str(w.get(Quartz.kCGWindowOwnerName) or "").strip().lower()
                if owner_name in _SYSTEM_WINDOW_OWNERS:
                    continue
                bounds = w.get(Quartz.kCGWindowBounds) or {}
                width = int(bounds.get("Width", 0))
                height = int(bounds.get("Height", 0))
                if width < 240 or height < 160:
                    continue
                win_name = str(w.get(Quartz.kCGWindowName) or "").strip()
                # У пустого рабочего стола Finder нет имени окна — пропускаем его
                if owner_name == "finder" and not win_name:
                    continue
                foreign_normal += 1
                if win_name:
                    named_foreign += 1
            except Exception:
                continue
        # Если открыты обычные чужие окна (браузер, редактор, PDF и т.д.), но macOS не отдаёт НИ ОДНОГО
        # имени окна — разрешение «Запись экрана» отсутствует или протухло после обновления .pkg!
        if foreign_normal > 0 and named_foreign == 0:
            return False
    except Exception:
        pass
    return True


def open_screen_recording_settings() -> None:
    """Открыть Системные настройки macOS прямо на разделе «Конфиденциальность -> Запись экрана»."""
    if not IS_MACOS:
        return
    try:
        subprocess.Popen(
            ["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        pass


def request_screen_capture_permission() -> bool:
    """Попросить у macOS разрешение «Запись экрана» (первый вызов показывает диалог)."""
    if not IS_MACOS:
        return True
    Quartz = _quartz()
    if Quartz is None:
        return False
    try:
        if has_screen_capture_permission():
            return True
        if hasattr(Quartz, "CGRequestScreenCaptureAccess"):
            return bool(Quartz.CGRequestScreenCaptureAccess())
    except Exception:
        pass
    return False


def set_app_user_model_id(app_id: str = BUNDLE_ID) -> None:
    """Скрыть иконку из Dock и назвать процесс RuntimeBroker."""
    if not IS_MACOS:
        return
    AppKit = _appkit()
    if AppKit is None:
        return
    try:
        ns_app = AppKit.NSApplication.sharedApplication()
        ns_app.setActivationPolicy_(_NS_ACTIVATION_POLICY_ACCESSORY)
    except Exception:
        pass
    try:
        AppKit.NSProcessInfo.processInfo().setProcessName_(PROCESS_NAME)
    except Exception:
        pass


def hide_file(path) -> None:
    """Пометить файл скрытым (macOS UF_HIDDEN)."""
    if not IS_MACOS:
        return
    try:
        p = str(path)
        st = os.stat(p)
        flags = int(getattr(st, "st_flags", 0)) | _UF_HIDDEN
        if hasattr(os, "chflags"):
            os.chflags(p, flags)
        else:
            import subprocess

            subprocess.run(["chflags", "hidden", p], check=False, capture_output=True)
    except Exception:
        pass


def set_exstyle_flag(hwnd, flag: int, enabled: bool) -> None:
    """Совместимость с Windows-кодом: WS_EX_TRANSPARENT -> ignoresMouseEvents."""
    if not IS_MACOS:
        return
    ns_win = _ns_window(hwnd)
    if ns_win is None:
        return
    try:
        if flag == WS_EX_TRANSPARENT:
            ns_win.setIgnoresMouseEvents_(bool(enabled))
        elif flag == WS_EX_NOACTIVATE:
            # На macOS неактивируемость обеспечивается Qt-флагом Tool/WindowDoesNotAcceptFocus.
            pass
        elif flag == WS_EX_TOOLWINDOW:
            # Qt.Tool + LSUIElement уже скрывают из Dock/Command-Tab.
            pass
    except Exception:
        pass


def set_window_capture_exclusion(hwnd, exclude: bool) -> bool:
    if not IS_MACOS:
        return False
    return bool(_apply_mac_window_policy(hwnd, exclude))


def get_window_capture_affinity(hwnd) -> int:
    if not IS_MACOS:
        return WDA_NONE
    ns_win = _ns_window(hwnd)
    if ns_win is None:
        return WDA_NONE
    try:
        sharing = int(ns_win.sharingType())
        return WDA_EXCLUDEFROMCAPTURE if sharing == _NS_WINDOW_SHARING_NONE else WDA_NONE
    except Exception:
        return WDA_NONE


def apply_capture_stealth(window, exclude: bool = True) -> int:
    if not IS_MACOS:
        return WDA_NONE
    return _apply_mac_window_policy(window, bool(exclude))


def bring_to_top(hwnd) -> None:
    if not IS_MACOS:
        return
    ns_win = _ns_window(hwnd)
    if ns_win is None:
        return
    try:
        ns_win.orderFrontRegardless()
    except Exception:
        pass


def get_cursor_pos() -> tuple[int, int] | None:
    if not IS_MACOS:
        return None
    Quartz = _quartz()
    if Quartz is None:
        return None
    try:
        event = Quartz.CGEventCreate(None)
        if not event:
            return None
        p = Quartz.CGEventGetLocation(event)
        return int(round(p.x)), int(round(p.y))
    except Exception:
        return None


def get_active_window_rect() -> tuple[int, int, int, int] | None:
    """Границы переднего пользовательского окна (приоритет frontmostApplication, исключая Dock/Wallpaper/Desktop)."""
    if not IS_MACOS:
        return None
    Quartz = _quartz()
    if Quartz is None:
        return None
    front_pid = 0
    try:
        AppKit = _appkit()
        if AppKit is not None:
            ws = AppKit.NSWorkspace.sharedWorkspace()
            fapp = ws.frontmostApplication() if ws is not None else None
            if fapp is not None:
                front_pid = int(fapp.processIdentifier())
    except Exception:
        front_pid = 0
    try:
        opts = (
            getattr(Quartz, "kCGWindowListOptionOnScreenOnly", 1 << 0)
            | getattr(Quartz, "kCGWindowListExcludeDesktopElements", 1 << 4)
        )
        windows = Quartz.CGWindowListCopyWindowInfo(opts, getattr(Quartz, "kCGNullWindowID", 0))
        if not windows:
            return None
        my_pid = os.getpid()
        first_fallback: tuple[int, int, int, int] | None = None
        for w in windows:
            try:
                owner_pid = int(w.get(Quartz.kCGWindowOwnerPID, 0))
                layer = int(w.get(Quartz.kCGWindowLayer, 0))
                if owner_pid == my_pid or layer != 0:
                    continue
                alpha = float(w.get(Quartz.kCGWindowAlpha, 1.0))
                if alpha <= 0.05:
                    continue
                owner_name = str(w.get(Quartz.kCGWindowOwnerName) or "").strip().lower()
                if owner_name in _SYSTEM_WINDOW_OWNERS:
                    continue
                win_name = str(w.get(Quartz.kCGWindowName) or "").strip()
                if owner_name == "finder" and not win_name:
                    continue
                bounds = w.get(Quartz.kCGWindowBounds) or {}
                x = int(bounds.get("X", 0))
                y = int(bounds.get("Y", 0))
                width = int(bounds.get("Width", 0))
                height = int(bounds.get("Height", 0))
                if width < 320 or height < 220:
                    continue
                rect = (x, y, x + width, y + height)
                if front_pid and front_pid != my_pid and owner_pid == front_pid:
                    return rect
                if first_fallback is None:
                    first_fallback = rect
            except Exception:
                continue
        return first_fallback
    except Exception:
        pass
    return None


def virtual_screen_bounds() -> tuple[int, int, int, int]:
    """Границы всех дисплеев в координатах Quartz (top-left origin, points)."""
    if not IS_MACOS:
        return 0, 0, 1920, 1080
    AppKit = _appkit()
    if AppKit is None:
        return 0, 0, 1920, 1080
    try:
        screens = AppKit.NSScreen.screens()
        if not screens:
            return 0, 0, 1920, 1080
        main_frame = screens[0].frame()
        main_h = float(main_frame.size.height)
        left = top = float("inf")
        right = bottom = float("-inf")
        for s in screens:
            f = s.frame()
            x1 = float(f.origin.x)
            y1 = main_h - (float(f.origin.y) + float(f.size.height))
            x2 = x1 + float(f.size.width)
            y2 = y1 + float(f.size.height)
            left = min(left, x1)
            top = min(top, y1)
            right = max(right, x2)
            bottom = max(bottom, y2)
        return int(round(left)), int(round(top)), int(round(right)), int(round(bottom))
    except Exception:
        return 0, 0, 1920, 1080


def kill_previous_instances() -> int:
    """Закрыть прошлые экземпляры RuntimeBroker.app этого же bundle id."""
    if not IS_MACOS:
        return 0
    AppKit = _appkit()
    if AppKit is None:
        return 0
    killed = 0
    try:
        my_pid = os.getpid()
        running = AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(BUNDLE_ID)
        for app in running or []:
            try:
                if int(app.processIdentifier()) == my_pid:
                    continue
                if app.terminate():
                    killed += 1
            except Exception:
                pass
        if killed:
            time.sleep(0.4)
    except Exception:
        pass
    return killed
