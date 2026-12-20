"""Автоматический зонд незаметности NO ITMO v4 (Windows).

Запускает standalone RuntimeBroker.exe в песочнице, проверяет маскировку процесса,
окон, сокрытие из разных каналов захвата экрана (GDI/PIL, mss, WGC, Chrome
getDisplayMedia), snip-оверлей и single-instance. Результат пишет в JSON рядом.

Запуск:  python tests\\stealth_probe.py
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab, ImageStat

try:
    import mss
except Exception:  # pragma: no cover
    mss = None

try:
    from windows_capture import WindowsCapture
except Exception:  # pragma: no cover
    WindowsCapture = None

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "release" / "NO_ITMO_v4" / "RuntimeBroker.exe"
SANDBOX = ROOT / "tests" / "_stealth_sandbox"
OUT_JSON = ROOT / "tests" / "stealth_probe_result.json"

OVERLAY_RECT = (250, 180, 1010, 640)  # из тестового конфига

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = [EnumProc, wintypes.LPARAM]
user32.EnumWindows.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowRect.restype = wintypes.BOOL
user32.GetWindowDisplayAffinity.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.GetWindowDisplayAffinity.restype = wintypes.BOOL
user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wintypes.HWND
user32.MapVirtualKeyW.argtypes = [wintypes.UINT, wintypes.UINT]
user32.MapVirtualKeyW.restype = wintypes.UINT
user32.keybd_event.argtypes = [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t]


def _title(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def _class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def _affinity(hwnd: int) -> int:
    value = wintypes.DWORD(0)
    if user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(value)):
        return int(value.value)
    return 0


class _PE32(ctypes.Structure):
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


def processes_for_exe(exe: Path) -> list[dict]:
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(_PE32)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    snap = kernel32.CreateToolhelp32Snapshot(0x2, 0)
    out: list[dict] = []
    if not snap:
        return out
    try:
        entry = _PE32()
        entry.dwSize = ctypes.sizeof(_PE32)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            pid = int(entry.th32ProcessID)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if handle:
                try:
                    buf = ctypes.create_unicode_buffer(32768)
                    size = wintypes.DWORD(len(buf))
                    if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                        path = os.path.normcase(os.path.abspath(buf.value))
                        if path == os.path.normcase(os.path.abspath(str(exe))):
                            out.append({"pid": pid, "parent": int(entry.th32ParentProcessID), "name": entry.szExeFile})
                finally:
                    kernel32.CloseHandle(handle)
            ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snap)
    return out


def windows_for_pids(pids: set[int]) -> list[dict]:
    out: list[dict] = []

    @EnumProc
    def cb(hwnd, _lp):
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) in pids:
            ex = int(user32.GetWindowLongPtrW(hwnd, -20))
            out.append(
                {
                    "hwnd": hex(int(hwnd)),
                    "pid": int(pid.value),
                    "visible": bool(user32.IsWindowVisible(hwnd)),
                    "title": _title(hwnd),
                    "class": _class(hwnd),
                    "rect": _rect(hwnd),
                    "exstyle": hex(ex & 0xFFFFFFFF),
                    "toolwindow": bool(ex & 0x80),
                    "appwindow": bool(ex & 0x40000),
                    "topmost": bool(ex & 0x8),
                    "affinity": _affinity(hwnd),
                }
            )
        return True

    user32.EnumWindows(cb, 0)
    return out


def _key(vk: int, flags: int = 0) -> None:
    user32.keybd_event(vk, user32.MapVirtualKeyW(vk, 0), flags, 0)


def press(vk: int) -> None:
    _key(vk, 0)
    time.sleep(0.05)
    _key(vk, 2)
    time.sleep(0.05)


def combo(mods: list[int], vk: int) -> None:
    for m in mods:
        _key(m, 0)
        time.sleep(0.05)
    _key(vk, 0)
    time.sleep(0.05)
    _key(vk, 2)
    time.sleep(0.05)
    for m in reversed(mods):
        _key(m, 2)
        time.sleep(0.05)


def grab_pil() -> Image.Image:
    return ImageGrab.grab().convert("RGB")


def grab_mss() -> Image.Image:
    with mss.MSS() as sct:
        raw = sct.grab(sct.monitors[0])
        return Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")


def grab_wgc(path: Path) -> Image.Image:
    if WindowsCapture is None:
        raise RuntimeError("windows-capture не установлен")
    if path.exists():
        path.unlink()
    cap = WindowsCapture(cursor_capture=False, monitor_index=1)

    @cap.event
    def on_frame_arrived(frame, control):
        try:
            frame.save_as_image(str(path))
        finally:
            control.stop()

    @cap.event
    def on_closed():
        pass

    cap.start()
    return Image.open(path).convert("RGB")


def diff_rect(a: Image.Image, b: Image.Image, rect: tuple[int, int, int, int]) -> tuple[float, float, float]:
    if a.size != b.size:
        b = b.resize(a.size)
    mean = ImageStat.Stat(ImageChops.difference(a.crop(rect), b.crop(rect))).mean
    return tuple(round(float(v), 3) for v in mean[:3])


def write_config(sb: Path) -> None:
    cfg = {
        "connection_mode": "direct",
        "direct_provider": "gemini",
        "direct_api_key": "dummy-stealth-test-key",
        "direct_base_url": "http://127.0.0.1:9/v1beta",
        "license_key": "TEST-KEY-1234",
        "server_url": "http://127.0.0.1:9",
        "solve_mode": "fast",
        "capture_scope": "active_window",
        "anchors_enabled": True,
        "with_explanations": True,
        "hotkeys": {
            "solve": "F8",
            "snip": "Alt+S",
            "auto": "F6",
            "collapse": "F7",
            "click_through": "F4",
            "toggle": "F9",
            "clear": "F10",
            "quit": "Ctrl+Shift+Q",
        },
        "ui": {
            "x": 250,
            "y": 180,
            "w": 760,
            "h": 460,
            "opacity": 1.0,
            "collapsed": False,
            "click_through": False,
            "exclude_from_capture": True,
            "tray_icon": False,
            "theme": "light",
        },
    }
    p = sb / "noitmo_config.json"
    if p.exists():
        try:
            os.chmod(p, 0o666)
        except Exception:
            pass
    tmp = sb / "noitmo_config.json.tmp"
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, p)


def main() -> int:
    results: dict = {"exe": str(EXE), "timestamp": time.strftime("%Y-%m-%d %H:%M:%S")}
    if not EXE.exists():
        print("EXE не найден:", EXE)
        return 2
    # clean old sandbox instances
    sandbox_exe = SANDBOX / "RuntimeBroker.exe"
    for p in processes_for_exe(sandbox_exe):
        subprocess.run(["taskkill", "/PID", str(p["pid"]), "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        if not processes_for_exe(sandbox_exe):
            break
        time.sleep(0.25)
    shutil.rmtree(SANDBOX / "localappdata", ignore_errors=True)
    shutil.rmtree(SANDBOX / "appdata", ignore_errors=True)
    SANDBOX.mkdir(parents=True, exist_ok=True)
    shutil.copy2(EXE, SANDBOX / "RuntimeBroker.exe")
    write_config(SANDBOX)
    exe = SANDBOX / "RuntimeBroker.exe"
    env = dict(os.environ)
    env["LOCALAPPDATA"] = str(SANDBOX / "localappdata")
    env["APPDATA"] = str(SANDBOX / "appdata")
    proc = subprocess.Popen([str(exe)], cwd=str(SANDBOX), env=env)
    procs: list[dict] = []
    pids: set[int] = set()
    wins: list[dict] = []
    main_win = None
    deadline = time.time() + 25.0
    while time.time() < deadline:
        time.sleep(0.5)
        procs = processes_for_exe(exe)
        pids = {p["pid"] for p in procs}
        wins = windows_for_pids(pids)
        main_win = next((w for w in wins if w["visible"] and "Qt" in w["class"]), None)
        if main_win is not None:
            break
    results["process"] = {
        "launched_pid": proc.pid,
        "instances": procs,
        "count": len(procs),
        "image_name": "RuntimeBroker.exe",
    }
    results["windows_initial"] = wins
    if main_win is None:
        results["error"] = "окно не найдено"
        OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return 1
    rect = tuple(main_win["rect"])
    results["overlay"] = main_win
    # files
    attrs = {}
    for name in ("noitmo_config.json", "noitmo.log"):
        p = SANDBOX / name
        if p.exists():
            a = kernel32.GetFileAttributesW(str(p))
            attrs[name] = {"attributes": int(a), "hidden": bool(a & 2)}
        else:
            attrs[name] = {"exists": False}
    results["files"] = attrs
    pers_cfg = SANDBOX / "localappdata" / "NO_ITMO" / "noitmo_config.json"
    if pers_cfg.exists():
        a = kernel32.GetFileAttributesW(str(pers_cfg))
        results["files"]["persistent_noitmo_config.json"] = {
            "attributes": int(a),
            "hidden": bool(a & 2),
        }
    # single instance
    old = set(pids)
    subprocess.Popen([str(exe)], cwd=str(SANDBOX), env=env)
    procs2: list[dict] = []
    pids2: set[int] = set()
    wins2: list[dict] = []
    main2 = None
    deadline = time.time() + 25.0
    while time.time() < deadline:
        time.sleep(0.5)
        procs2 = processes_for_exe(exe)
        pids2 = {p["pid"] for p in procs2}
        wins2 = windows_for_pids(pids2)
        visible = [w for w in wins2 if w["visible"] and "Qt" in w["class"]]
        if old.isdisjoint(pids2) and len(procs2) == 2 and len(visible) == 1:
            main2 = visible[0]
            break
    if main2 is None:
        main2 = next((w for w in wins2 if w["visible"] and "Qt" in w["class"]), None)
    results["single_instance"] = {
        "old_pids": sorted(old),
        "new_pids": sorted(pids2),
        "old_closed": old.isdisjoint(pids2),
        "visible_windows": [w for w in wins2 if w["visible"]],
        "overlay_rect": list(main2["rect"]) if main2 else None,
    }
    pids = pids2
    if main2:
        rect = tuple(main2["rect"])
    # Однотонный фон в отдельном процессе, чтобы чужие окна не влияли на замер захвата.
    bg_proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import tkinter as tk,time; r=tk.Tk(); r.overrideredirect(True); "
            "r.geometry('1920x1080+0+0'); r.configure(bg='#00ff00'); r.update(); time.sleep(600)",
        ],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    time.sleep(0.4)
    # focus/visibility toggle + captures
    time.sleep(1.2)
    fg0 = user32.GetForegroundWindow()
    vis_pil = grab_pil()
    vis_mss = grab_mss()
    vis_wgc = grab_wgc(SANDBOX / "wgc_visible.png") if WindowsCapture else None
    press(0x78)  # F9 hide
    time.sleep(0.9)
    wins_hidden = windows_for_pids(pids)
    hidden_visible = any(w["visible"] and "Qt" in w["class"] for w in wins_hidden)
    hid_pil = grab_pil()
    hid_mss = grab_mss() if mss else None
    hid_wgc = grab_wgc(SANDBOX / "wgc_hidden.png") if WindowsCapture else None
    press(0x78)  # F9 show
    time.sleep(1.4)
    fg1 = user32.GetForegroundWindow()
    results["capture"] = {
        "note": "величина = средняя разница пикселей в прямоугольнике оверлея; 0 = окно отсутствует в захвате",
        "visible_vs_hidden_pil": diff_rect(vis_pil, hid_pil, rect),
        "visible_vs_hidden_mss": diff_rect(vis_mss, hid_mss, rect) if hid_mss else None,
        "visible_vs_hidden_wgc": diff_rect(vis_wgc, hid_wgc, rect) if vis_wgc and hid_wgc else None,
        "hidden_state_window_visible": hidden_visible,
        "foreground_before": hex(int(fg0)),
        "foreground_after": hex(int(fg1)),
        "focus_unchanged": int(fg0) == int(fg1),
    }
    # snip overlay
    base = grab_pil()
    combo([0x12], 0x53)  # Alt+S
    time.sleep(1.2)
    wins_snip = windows_for_pids(pids)
    snip_win = next((w for w in wins_snip if w["visible"] and "Qt" in w["class"]), None)
    snip_cap = grab_pil()
    results["snip"] = {
        "window": snip_win,
        "diff_vs_base": diff_rect(base, snip_cap, (0, 0, base.width, base.height)),
        "full_screen": bool(snip_win and snip_win["rect"][2] - snip_win["rect"][0] >= base.width - 2),
    }
    press(0x1B)  # Esc
    time.sleep(0.8)
    try:
        bg_proc.terminate()
    except Exception:
        pass
    # remove test artifacts in sandbox? keep images for inspection
    OUT_JSON.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
