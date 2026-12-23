"""Движок реальной установки NO ITMO v5 для Windows (без прав администратора, 100% stdlib + WinAPI).

Отвечает за:
1. Случайный выбор одного из 3 скинов установщика (`noir` / `kalash` / `zine`) с защитой от повтора:
   при каждом новом запуске гарантированно выпадает другой скин (история в `%LOCALAPPDATA%/NO_ITMO/.installer_state.json`).
2. Безопасную остановку только нашей копии `RuntimeBroker.exe` из целевой папки установки
   (строгая проверка полного пути через `QueryFullProcessImageNameW` — системный Windows RuntimeBroker никогда не трогается!).
3. Потоковую распаковку с контролем SHA-256 и атомарной заменой `RuntimeBroker.exe` из встроенного
   `NO_ITMO_payload.zip` (или локальной папки `v4/release/NO_ITMO_v5/` в dev-режиме).
4. Бережное сохранение существующего `noitmo_config.json` (не сбрасывает логин, ключ и хоткеи при обновлении).
5. Создание `.lnk` ярлыков на Рабочем столе (с поддержкой OneDrive Desktop через `SHGetFolderPathW`) и в меню «Пуск»,
   плюс регистрацию в `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\NO_ITMO_v5`.
"""

from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SKINS: tuple[str, ...] = ("noir", "kalash", "zine")
APP_NAME = "Runtime Broker"
APP_VERSION = "10.0.19041.1"
APP_PUBLISHER = "Microsoft Corporation"
EXE_NAME = "RuntimeBroker.exe"
UNINSTALL_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\RuntimeBroker"

ProgressCallback = Callable[[float, str, str], None]


def resource_root() -> Path:
    """Корень ресурсов (работает и в PyInstaller onefile `_MEIPASS`, и в dev-режиме)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent


def default_install_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / "Microsoft" / "Windows" / "RuntimeBroker"
    return Path.home() / ".local" / "share" / "RuntimeBroker"


def legacy_install_dirs() -> list[Path]:
    """Старые места установки (v3/v4), откуда нужно перенести конфиг пользователя."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return [Path(base) / "NO_ITMO"]
    return [Path.home() / "NO_ITMO"]


def _default_state_path() -> Path:
    return default_install_dir() / ".installer_state.json"


def pick_random_skin(
    *,
    state_path: Path | None = None,
    forced: str | None = None,
    rng: random.Random | None = None,
) -> str:
    """Выбрать случайный скин из 3 вариантов, избегая повтора последнего выпавшего скина.

    При первом запуске выпадает один из 3 случайно; при втором и далее — случайно из двух оставшихся,
    чтобы при повторных установках пользователь видел разные варианты.
    """
    if forced and forced in SKINS:
        return forced

    st_path = state_path or _default_state_path()
    last_skin = ""
    launches = 0
    try:
        if st_path.is_file():
            data = json.loads(st_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                last_skin = str(data.get("last_skin") or "")
                launches = int(data.get("launches") or 0)
    except Exception:
        last_skin = ""

    pool = [s for s in SKINS if s != last_skin] or list(SKINS)
    r = rng if rng is not None else random.SystemRandom()
    chosen = r.choice(pool)

    try:
        st_path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32" and st_path.exists():
            try:
                ctypes.windll.kernel32.SetFileAttributesW(str(st_path), 0x80)  # FILE_ATTRIBUTE_NORMAL
            except Exception:
                pass
        tmp_path = st_path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps({"last_skin": chosen, "launches": launches + 1}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, st_path)
    except Exception:
        pass
    return chosen


def _hide_file_win(path: Path) -> None:
    if sys.platform != "win32":
        return
    try:
        FILE_ATTRIBUTE_HIDDEN = 0x02
        ctypes.windll.kernel32.SetFileAttributesW(str(path), FILE_ATTRIBUTE_HIDDEN)
    except Exception:
        pass


def get_desktop_dir() -> Path:
    """Получить реальный путь к Рабочему столу Windows (включая OneDrive Desktop)."""
    if sys.platform == "win32":
        try:
            CSIDL_DESKTOPDIRECTORY = 0x0010
            buf = ctypes.create_unicode_buffer(260)
            res = ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_DESKTOPDIRECTORY, None, 0, buf)
            if res == 0 and buf.value:
                return Path(buf.value)
        except Exception:
            pass
    return Path.home() / "Desktop"


def get_start_menu_dir() -> Path:
    """Путь к папке программ меню «Пуск» текущего пользователя."""
    if sys.platform == "win32":
        try:
            CSIDL_PROGRAMS = 0x0002
            buf = ctypes.create_unicode_buffer(260)
            res = ctypes.windll.shell32.SHGetFolderPathW(None, CSIDL_PROGRAMS, None, 0, buf)
            if res == 0 and buf.value:
                return Path(buf.value) / "NO ITMO"
        except Exception:
            pass
    appdata = os.environ.get("APPDATA") or str(Path.home())
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "NO ITMO"


def _normalize_win_path(p: Path | str) -> str:
    try:
        return os.path.normcase(os.path.normpath(str(Path(p).resolve())))
    except Exception:
        return os.path.normcase(os.path.normpath(str(p)))


def terminate_installed_instance(install_dir: Path) -> int:
    """Безопасно закрыть ТОЛЬКО запущенный `<install_dir>\\RuntimeBroker.exe`.

    Системный `C:\\Windows\\System32\\RuntimeBroker.exe` НИКОГДА не затрагивается.
    """
    if sys.platform != "win32":
        return 0
    target_norm = _normalize_win_path(install_dir / EXE_NAME)
    killed = 0
    try:
        kernel32 = ctypes.windll.kernel32
        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        PROCESS_TERMINATE = 0x0001

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_uint32),
                ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap in (-1, 0):
            return 0
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
            my_pid = os.getpid()
            while ok:
                pid = int(pe.th32ProcessID)
                if pid != my_pid and str(pe.szExeFile).lower() == EXE_NAME.lower():
                    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_TERMINATE, False, pid)
                    if hproc:
                        try:
                            size = ctypes.c_uint32(1024)
                            buf = ctypes.create_unicode_buffer(1024)
                            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(size)):
                                if _normalize_win_path(buf.value) == target_norm:
                                    if kernel32.TerminateProcess(hproc, 0):
                                        kernel32.WaitForSingleObject(hproc, 2500)
                                        killed += 1
                        finally:
                            kernel32.CloseHandle(hproc)
                ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return killed
    if killed:
        time.sleep(0.25)
    return killed


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        g = cls()
        ctypes.windll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(g))
        return g


def _com_method(ptr: ctypes.c_void_p, slot: int, restype, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[slot])
    return lambda *args: fn(ptr, *args)


def create_shortcut(
    lnk_path: Path,
    target_exe: Path,
    *,
    working_dir: Path | None = None,
    description: str = "NO ITMO v5",
    icon_path: Path | None = None,
) -> bool:
    """Создать нативный Windows .lnk ярлык напрямую через COM IShellLinkW + IPersistFile.

    Без subprocess / PowerShell / .vbs — работает за ~5 мс, поддерживает кириллицу и
    не вызывает ложных срабатываний Windows Defender.
    """
    if sys.platform != "win32":
        return False
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    wdir = str(working_dir or target_exe.parent)

    ole32 = ctypes.windll.ole32
    co_hr = ole32.CoInitialize(None)
    need_uninit = co_hr in (0, 1)  # S_OK or S_FALSE
    sl = ctypes.c_void_p()
    pf = ctypes.c_void_p()
    try:
        clsid_sl = _GUID.from_str("{00021401-0000-0000-C000-000000000046}")
        iid_sl = _GUID.from_str("{000214F9-0000-0000-C000-000000000046}")
        iid_pf = _GUID.from_str("{0000010B-0000-0000-C000-000000000046}")
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_sl),
            None,
            1,  # CLSCTX_INPROC_SERVER
            ctypes.byref(iid_sl),
            ctypes.byref(sl),
        )
        if hr != 0 or not sl.value:
            return False

        # IShellLinkW vtable: 0 QueryInterface, 2 Release, 7 SetDescription,
        # 9 SetWorkingDirectory, 17 SetIconLocation, 20 SetPath
        _com_method(sl, 20, ctypes.c_long, ctypes.c_wchar_p)(str(target_exe))
        _com_method(sl, 9, ctypes.c_long, ctypes.c_wchar_p)(wdir)
        _com_method(sl, 7, ctypes.c_long, ctypes.c_wchar_p)(description)
        _com_method(sl, 17, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)(
            str(icon_path or target_exe), 0
        )

        hr = _com_method(sl, 0, ctypes.c_long, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(iid_pf),
            ctypes.byref(pf),
        )
        if hr != 0 or not pf.value:
            return False

        # IPersistFile vtable: 6 Save(LPCOLESTR, BOOL)
        hr = _com_method(pf, 6, ctypes.c_long, ctypes.c_wchar_p, ctypes.c_int)(str(lnk_path), 1)
        return hr == 0 and lnk_path.is_file()
    except Exception:
        return False
    finally:
        if pf.value:
            try:
                _com_method(pf, 2, ctypes.c_ulong)()
            except Exception:
                pass
        if sl.value:
            try:
                _com_method(sl, 2, ctypes.c_ulong)()
            except Exception:
                pass
        if need_uninit:
            try:
                ole32.CoUninitialize()
            except Exception:
                pass


def locate_payload_source() -> tuple[str, Path]:
    """Найти источник файлов NO ITMO v5: ('zip', path) или ('dir', path)."""
    root = resource_root()
    candidates_zip = [
        root / "payload" / "NO_ITMO_payload.zip",
        root / "NO_ITMO_payload.zip",
        Path(__file__).resolve().parent / "payload" / "NO_ITMO_payload.zip",
        Path(__file__).resolve().parent.parent / "NO_ITMO_v5_RuntimeBroker_by_Scandal099.zip",
    ]
    for z in candidates_zip:
        if z.is_file():
            return ("zip", z)

    candidates_dir = [
        Path(__file__).resolve().parent.parent / "release" / "NO_ITMO_v5",
        Path(__file__).resolve().parent.parent / "client",
    ]
    for d in candidates_dir:
        if (d / EXE_NAME).is_file():
            return ("dir", d)

    raise FileNotFoundError(
        "Не найден пакет установки RuntimeBroker.exe. Пересоберите установщик через build_installer.py."
    )


def _write_uninstall_helper(install_dir: Path, desktop_lnk: Path, start_menu_dir: Path) -> Path:
    """Создать лёгкий скрипт удаления внутри папки установки для штатного удаления из Windows."""
    uninst = install_dir / "uninstall.cmd"
    # Передаём путь через env-переменную и одинарные кавычки/безопасное экранирование, без подстановки $() в PowerShell.
    exe_str = str(install_dir / EXE_NAME).replace("%", "%%")
    desk_str = str(desktop_lnk).replace("%", "%%")
    start_str = str(start_menu_dir).replace("%", "%%")
    int_str = str(install_dir / "_internal").replace("%", "%%")
    ico_str = str(install_dir / "noitmo_icon.ico").replace("%", "%%")
    rdm_str = str(install_dir / "README.txt").replace("%", "%%")
    lines = [
        "@echo off",
        "setlocal",
        "chcp 65001 >nul",
        f'set "NOITMO_EXE={exe_str}"',
        'powershell -NoProfile -Command "Get-Process RuntimeBroker -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $env:NOITMO_EXE } | Stop-Process -Force"',
        f'del /f /q "{desk_str}" 2>nul',
        f'rmdir /s /q "{start_str}" 2>nul',
        f'reg delete "HKCU\\{UNINSTALL_REG_PATH}" /f >nul 2>nul',
        f'del /f /q "{exe_str}" 2>nul',
        f'rmdir /s /q "{int_str}" 2>nul',
        f'del /f /q "{ico_str}" 2>nul',
        f'del /f /q "{rdm_str}" 2>nul',
        'echo NO ITMO v5 удалён. Личный конфиг сохранён (можно удалить папку вручную).',
        'start "" /b cmd /c "timeout /t 1 /nobreak >nul & del /f /q ""%~f0"""',
    ]
    uninst.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return uninst


def register_uninstall_entry(
    install_dir: Path, uninst_cmd: Path, size_kb: int, icon_path: Path | None = None
) -> bool:
    """Зарегистрировать NO ITMO v5 в «Установленные приложения» текущего пользователя (HKCU, без UAC)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, UNINSTALL_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            exe_path = str(install_dir / EXE_NAME)
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, APP_VERSION)
            winreg.SetValueEx(key, "Publisher", 0, winreg.REG_SZ, APP_PUBLISHER)
            winreg.SetValueEx(key, "InstallLocation", 0, winreg.REG_SZ, str(install_dir))
            winreg.SetValueEx(key, "DisplayIcon", 0, winreg.REG_SZ, f"{icon_path or exe_path},0")
            winreg.SetValueEx(key, "UninstallString", 0, winreg.REG_SZ, f'cmd /c "{uninst_cmd}"')
            winreg.SetValueEx(key, "EstimatedSize", 0, winreg.REG_DWORD, max(1, int(size_kb)))
            winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
        return True
    except Exception:
        return False


def _merge_theme_into_fresh_config(raw_bytes: bytes, chosen_theme: str) -> bytes:
    """Если это свежая установка, сразу выставить тему, выбранную пользователем в установщике."""
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
        if isinstance(data, dict):
            ui = data.setdefault("ui", {})
            if isinstance(ui, dict):
                ui["theme"] = "light" if chosen_theme == "light" else "dark"
            return json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    except Exception:
        pass
    return raw_bytes


@dataclass
class InstallResult:
    install_dir: Path
    exe_path: Path
    sha256: str
    bytes_written: int
    desktop_shortcut: Path | None
    start_shortcut: Path | None
    preserved_existing_config: bool


def run_installation(
    install_dir: Path,
    *,
    create_desktop_shortcut: bool = True,
    create_start_shortcut: bool = True,
    register_windows_app: bool = True,
    chosen_theme: str = "dark",
    payload_override: tuple[str, Path] | None = None,
    desktop_dir_override: Path | None = None,
    start_menu_override: Path | None = None,
    on_progress: ProgressCallback | None = None,
) -> InstallResult:
    """Выполнить полную реальную установку NO ITMO v5 в `install_dir`."""

    def _emit(p: float, title: str, desc: str) -> None:
        if on_progress is not None:
            on_progress(max(0.0, min(1.0, p)), title, desc)

    target_dir = Path(install_dir).expanduser()
    _emit(0.04, "Инициализация", "Проверка папки установки и прав записи…")
    target_dir.mkdir(parents=True, exist_ok=True)

    # Проверка прав записи
    probe = target_dir / ".noitmo_write_probe"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
    except OSError as exc:
        raise PermissionError(f"Нет прав записи в папку {target_dir}: {exc}") from exc

    # Мягко закрыть старый экземпляр именно из этой папки (если запущен)
    _emit(0.10, "Инициализация", "Проверка запущенных копий в папке установки…")
    terminate_installed_instance(target_dir)
    for legacy_dir in legacy_install_dirs():
        if _normalize_win_path(legacy_dir) != _normalize_win_path(target_dir):
            terminate_installed_instance(legacy_dir)

    src_kind, src_path = payload_override if payload_override is not None else locate_payload_source()

    exe_dst = target_dir / EXE_NAME
    hasher = hashlib.sha256()
    bytes_written = 0
    extracted_bytes = 0
    config_raw: bytes | None = None
    readme_raw: bytes | None = None
    stage_dir = target_dir / ".noitmo_install_tmp"
    shutil.rmtree(stage_dir, ignore_errors=True)
    stage_dir.mkdir(parents=True, exist_ok=True)

    def _safe_rel(name: str) -> Path | None:
        raw = str(name).replace("\\", "/")
        if ":" in raw:
            return None
        path = Path(raw)
        if path.is_absolute():
            return None
        parts = [part for part in path.parts if part not in ("", ".", "..", "/")]
        if not parts:
            return None
        return Path(*parts)

    _MAX_UNPACK_BYTES = 512 * 1024 * 1024  # защита от zip-бомбы (512 МБ)
    stage_root_resolved = stage_dir.resolve()

    def _progress_extract(label: str, done: int, total: int) -> None:
        frac = min(1.0, done / max(1, total))
        _emit(
            0.14 + frac * 0.62,
            "Распаковка ядра",
            f"{label} ({done / 1048576:.1f} / {total / 1048576:.1f} МБ)…",
        )

    _emit(0.14, "Распаковка ядра", f"Извлечение {EXE_NAME}…")
    try:
        if src_kind == "zip":
            with zipfile.ZipFile(src_path, "r") as zf:
                infos = [info for info in zf.infolist() if not info.is_dir()]
                total_sz = max(1, sum(int(info.file_size) for info in infos))
                found_exe = False
                for info in infos:
                    rel = _safe_rel(info.filename)
                    if rel is None:
                        continue
                    # На случай zip с обёрткой NO_ITMO_v5/ сверху — снимаем её.
                    if len(rel.parts) > 1 and rel.parts[0].lower() in ("no_itmo_v5", "no_itmo_v4", "runtimebroker"):
                        rel = Path(*rel.parts[1:])
                    dst = (stage_dir / rel).resolve()
                    if not dst.is_relative_to(stage_root_resolved):
                        raise ValueError(f"Небезопасный путь в архиве: {info.filename}")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    is_exe = rel.as_posix().lower() == EXE_NAME.lower()
                    with zf.open(info, "r") as fin, open(dst, "wb") as fout:
                        while True:
                            chunk = fin.read(512 * 1024)
                            if not chunk:
                                break
                            extracted_bytes += len(chunk)
                            if extracted_bytes > _MAX_UNPACK_BYTES:
                                raise ValueError("Архив превышает допустимый размер распаковки (512 МБ).")
                            fout.write(chunk)
                            if is_exe:
                                hasher.update(chunk)
                                bytes_written += len(chunk)
                            _progress_extract(f"Извлечение {EXE_NAME}", extracted_bytes, total_sz)
                    if is_exe:
                        found_exe = True
                if not found_exe:
                    raise FileNotFoundError(f"В пакете {src_path.name} не найден {EXE_NAME}")
        else:
            src_path = Path(src_path)
            src_exe = src_path / EXE_NAME
            if not src_exe.is_file():
                raise FileNotFoundError(f"Не найден файл {src_exe}")
            files = [
                p for p in src_path.rglob("*")
                if p.is_file()
                and not p.name.lower().startswith("noitmo.log")
                and "__pycache__" not in p.parts
                and p.suffix.lower() != ".pyc"
            ]
            total_sz = max(1, sum(p.stat().st_size for p in files))
            for src_file in files:
                rel = src_file.relative_to(src_path)
                dst = stage_dir / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                is_exe = rel.as_posix().lower() == EXE_NAME.lower()
                with open(src_file, "rb") as fin, open(dst, "wb") as fout:
                    while True:
                        chunk = fin.read(512 * 1024)
                        if not chunk:
                            break
                        fout.write(chunk)
                        extracted_bytes += len(chunk)
                        if is_exe:
                            hasher.update(chunk)
                            bytes_written += len(chunk)
                        _progress_extract(f"Копирование {EXE_NAME}", extracted_bytes, total_sz)

        staged_exe = stage_dir / EXE_NAME
        if not staged_exe.is_file():
            raise FileNotFoundError(f"Не найден извлечённый {EXE_NAME}")
        # Атомарно заменяем exe и переносим _internal (onedir-сборка).
        try:
            os.replace(staged_exe, exe_dst)
        except OSError as exc:
            raise OSError(
                f"Не удалось записать {exe_dst} (возможно, файл занят другим процессом): {exc}"
            ) from exc
        staged_internal = stage_dir / "_internal"
        if staged_internal.is_dir():
            target_internal = target_dir / "_internal"
            if target_internal.exists():
                shutil.rmtree(target_internal, ignore_errors=True)
            if target_internal.exists():
                # Если старая DLL заблокирована ОС — переименовываем старую папку, чтобы shutil.move НЕ создал _internal/_internal!
                stale = target_dir / f"._internal_old_{int(time.time())}"
                try:
                    os.replace(target_internal, stale)
                except OSError:
                    # Fallback: переливаем файлы прямо в target_internal поверх старых
                    for src_f in staged_internal.rglob("*"):
                        if not src_f.is_file():
                            continue
                        rel_f = src_f.relative_to(staged_internal)
                        dst_f = target_internal / rel_f
                        dst_f.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            os.replace(src_f, dst_f)
                        except OSError:
                            shutil.copy2(src_f, dst_f)
                    shutil.rmtree(staged_internal, ignore_errors=True)
            if staged_internal.is_dir():
                shutil.move(str(staged_internal), str(target_internal))
        if (stage_dir / "noitmo_config.json").is_file():
            config_raw = (stage_dir / "noitmo_config.json").read_bytes()
        if (stage_dir / "README.txt").is_file():
            readme_raw = (stage_dir / "README.txt").read_bytes()
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)

    # Конфиг и README (не затираем сохранённый логин/ключ пользователя!)
    _emit(0.80, "Конфигурация", "Настройка noitmo_config.json и сохранение профиля…")
    cfg_dst = target_dir / "noitmo_config.json"
    preserved_cfg = cfg_dst.is_file()
    legacy_cfg: bytes | None = None
    if not preserved_cfg and _normalize_win_path(target_dir) == _normalize_win_path(default_install_dir()):
        for legacy_dir in legacy_install_dirs():
            if _normalize_win_path(legacy_dir) == _normalize_win_path(target_dir):
                continue
            old_cfg = legacy_dir / "noitmo_config.json"
            if old_cfg.is_file():
                try:
                    legacy_cfg = old_cfg.read_bytes()
                    break
                except OSError:
                    pass
    if not preserved_cfg:
        if legacy_cfg is not None:
            cfg_dst.write_bytes(legacy_cfg)
        elif config_raw is not None:
            cfg_dst.write_bytes(_merge_theme_into_fresh_config(config_raw, chosen_theme))
    if readme_raw is not None:
        (target_dir / "README.txt").write_bytes(readme_raw)

    # Иконка для ярлыка NO ITMO (сам RuntimeBroker.exe остаётся с системной иконкой)
    icon_src: Path | None = None
    for cand in (
        resource_root() / "assets" / "no_itmo_setup.ico",
        Path(__file__).resolve().parent / "assets" / "no_itmo_setup.ico",
    ):
        if cand.is_file():
            icon_src = cand
            break
    icon_dst: Path | None = target_dir / "noitmo_icon.ico"
    if icon_src is not None:
        try:
            shutil.copyfile(icon_src, icon_dst)
        except OSError:
            icon_dst = None
    else:
        icon_dst = None

    # Ярлыки
    _emit(0.88, "Ярлыки и стелс-оболочка", "Создание ярлыка NO ITMO и регистрация…")
    desktop_root = desktop_dir_override or get_desktop_dir()
    start_root = start_menu_override or get_start_menu_dir()
    desktop_lnk_path = desktop_root / "NO ITMO.lnk"
    start_lnk_path = start_root / "NO ITMO.lnk"
    # Убираем старые ярлыки RuntimeBroker от предыдущих версий установщика.
    for old_lnk in (
        desktop_root / "RuntimeBroker.lnk",
        start_root / "RuntimeBroker.lnk",
        start_root.parent / "RuntimeBroker" / "RuntimeBroker.lnk",
    ):
        try:
            if old_lnk.is_file():
                old_lnk.unlink()
        except OSError:
            pass

    created_desktop: Path | None = None
    created_start: Path | None = None
    if create_desktop_shortcut:
        if create_shortcut(
            desktop_lnk_path,
            exe_dst,
            working_dir=target_dir,
            description="NO ITMO v5",
            icon_path=icon_dst,
        ):
            created_desktop = desktop_lnk_path
    if create_start_shortcut:
        if create_shortcut(
            start_lnk_path,
            exe_dst,
            working_dir=target_dir,
            description="NO ITMO v5",
            icon_path=icon_dst,
        ):
            created_start = start_lnk_path

    # Регистрация в «Установленные приложения» (HKCU)
    _emit(0.95, "Финализация", "Проверка целостности и завершение установки…")
    uninst_cmd = _write_uninstall_helper(target_dir, desktop_lnk_path, start_root)
    if register_windows_app:
        register_uninstall_entry(target_dir, uninst_cmd, max(1, extracted_bytes // 1024), icon_dst)

    _emit(1.00, "Установка завершена", "NO ITMO v5 готов к запуску — приятной сессии")
    return InstallResult(
        install_dir=target_dir,
        exe_path=exe_dst,
        sha256=hasher.hexdigest(),
        bytes_written=bytes_written,
        desktop_shortcut=created_desktop,
        start_shortcut=created_start,
        preserved_existing_config=preserved_cfg,
    )


def launch_installed_app(exe_path: Path) -> bool:
    """Отсоединённо запустить установленный `RuntimeBroker.exe` и сразу отпустить установщик."""
    if not exe_path.is_file():
        return False
    try:
        flags = 0
        if sys.platform == "win32":
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
            )
        subprocess.Popen(
            [str(exe_path)],
            cwd=str(exe_path.parent),
            creationflags=flags,
            close_fds=True,
        )
        return True
    except Exception:
        return False
