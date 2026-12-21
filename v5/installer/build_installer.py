"""Сборщик автономного Windows-установщика `v4/NO_ITMO_v5_Setup.exe` (PyInstaller onefile).

Запуск:
    python v4/installer/build_installer.py

Шаги:
1. Пересобирает запечённые H3+ спрайты (`baked/`) и `.ico` иконку (`bake_sprites.py`).
2. Упаковывает `v4/release/NO_ITMO_v5/` (`RuntimeBroker.exe`, `noitmo_config.json`, `README.txt`)
   в `v4/installer/payload/NO_ITMO_payload.zip`.
3. Собирает единый `v4/NO_ITMO_v5_Setup.exe` (без консоли, без Pillow/cv2/QtWebEngine, с иконкой камеры NO ITMO).
4. Выполняет автоматический headless smoke-тест распаковки из собранного `.exe` в временную папку и проверяет SHA-256!
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

INSTALLER_DIR = Path(__file__).resolve().parent
V4_DIR = INSTALLER_DIR.parent
RELEASE_DIR = V4_DIR / "release" / "NO_ITMO_v5"
FONTS_DIR = V4_DIR / "client" / "assets" / "fonts"
BAKED_DIR = INSTALLER_DIR / "baked"
PAYLOAD_DIR = INSTALLER_DIR / "payload"
PAYLOAD_ZIP = PAYLOAD_DIR / "NO_ITMO_payload.zip"
ICO_PATH = INSTALLER_DIR / "assets" / "no_itmo_setup.ico"
OUT_EXE = V4_DIR / "NO_ITMO_v5_Setup.exe"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def build_payload_zip() -> str:
    src_exe = RELEASE_DIR / "RuntimeBroker.exe"
    if not src_exe.is_file():
        raise FileNotFoundError(f"Не найден {src_exe} — сначала соберите клиент v4!")

    # Жёсткая проверка: в релизном конфиге не должно быть личных ключей, токенов или юзернеймов!
    cfg_path = RELEASE_DIR / "noitmo_config.json"
    if cfg_path.is_file():
        cfg_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        for secret_field in ("license_key", "direct_api_key", "tg_username"):
            if str(cfg_data.get(secret_field) or "").strip():
                raise RuntimeError(
                    f"ОПАСНОСТЬ УТЕЧКИ: {cfg_path} содержит непустое поле {secret_field!r}! "
                    "Очистите noitmo_config.json перед упаковкой установщика."
                )
    cacert = RELEASE_DIR / "_internal" / "certifi" / "cacert.pem"
    if not cacert.is_file():
        raise FileNotFoundError(f"В релизе отсутствует {cacert} — пересоберите клиент v4!")

    PAYLOAD_DIR.mkdir(parents=True, exist_ok=True)
    # Onedir-клиент: RuntimeBroker.exe + папка _internal. Упаковываем всё дерево
    # (логи и мусор не берём), установщик потом распакует его в папку установки.
    with zipfile.ZipFile(PAYLOAD_ZIP, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for fpath in sorted(RELEASE_DIR.rglob("*")):
            if not fpath.is_file():
                continue
            rel = fpath.relative_to(RELEASE_DIR)
            if rel.name.lower().startswith("noitmo.log"):
                continue
            if "__pycache__" in rel.parts or rel.suffix.lower() == ".pyc":
                continue
            zf.write(fpath, arcname=rel.as_posix())
    sha = _sha256(src_exe)
    print(f"[1/4] Payload готов: {PAYLOAD_ZIP.name} ({PAYLOAD_ZIP.stat().st_size / 1048576:.1f} МБ, exe sha256={sha[:12]})")
    return sha


def run_pyinstaller() -> Path:
    build_work = INSTALLER_DIR / "_build_tmp"
    dist_out = INSTALLER_DIR / "_dist_tmp"
    shutil.rmtree(build_work, ignore_errors=True)
    shutil.rmtree(dist_out, ignore_errors=True)

    excludes = [
        "PIL",
        "Pillow",
        "cv2",
        "scipy",
        "matplotlib",
        "tkinter",
        "httpx",
        "httpcore",
        "anyio",
        "asyncio",
        "unittest",
        "pytest",
        "pydoc",
        "doctest",
        "PySide6.QtWebEngine",
        "PySide6.QtWebEngineCore",
        "PySide6.QtWebEngineWidgets",
        "PySide6.QtQml",
        "PySide6.QtQuick",
        "PySide6.QtQuickWidgets",
        "PySide6.QtMultimedia",
        "PySide6.QtMultimediaWidgets",
        "PySide6.QtSql",
        "PySide6.QtNetwork",
        "PySide6.QtOpenGL",
        "PySide6.QtOpenGLWidgets",
        "PySide6.QtSvg",
        "PySide6.QtPdf",
        "PySide6.Qt3DCore",
        "PySide6.QtCharts",
        "PySide6.QtDataVisualization",
        "PySide6.QtDesigner",
        "PySide6.QtHelp",
        "PySide6.QtTest",
        "PySide6.QtXml",
    ]

    sep = ";" if sys.platform == "win32" else ":"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        "NO_ITMO_v5_Setup",
        "--distpath",
        str(dist_out),
        "--workpath",
        str(build_work),
        "--specpath",
        str(build_work),
        "--paths",
        str(INSTALLER_DIR),
        "--paths",
        str(V4_DIR.parent),
        "--hidden-import",
        "install_engine",
        "--add-data",
        f"{INSTALLER_DIR / 'install_engine.py'}{sep}.",
        "--add-data",
        f"{BAKED_DIR}{sep}baked",
        "--add-data",
        f"{FONTS_DIR}{sep}fonts",
        "--add-data",
        f"{PAYLOAD_ZIP}{sep}payload",
        "--add-data",
        f"{ICO_PATH}{sep}assets",
    ]
    if ICO_PATH.is_file():
        cmd += ["--icon", str(ICO_PATH)]
    for ex in excludes:
        cmd += ["--exclude-module", ex]
    cmd.append(str(INSTALLER_DIR / "setup_app.py"))

    print("[2/4] Запуск PyInstaller onefile…")
    res = subprocess.run(cmd, cwd=str(INSTALLER_DIR))
    if res.returncode != 0:
        raise RuntimeError(f"PyInstaller завершился с кодом {res.returncode}")

    built_exe = dist_out / "NO_ITMO_v5_Setup.exe"
    if not built_exe.is_file():
        raise FileNotFoundError(f"Не найден собранный {built_exe}")
    shutil.copy2(built_exe, OUT_EXE)
    shutil.rmtree(build_work, ignore_errors=True)
    shutil.rmtree(dist_out, ignore_errors=True)
    print(f"[3/4] Собран {OUT_EXE} ({OUT_EXE.stat().st_size / 1048576:.1f} МБ)")
    return OUT_EXE


def smoke_test_exe(exe_path: Path, expected_sha: str) -> None:
    print("[4/4] Smoke-тест реальной распаковки из собранного NO_ITMO_v5_Setup.exe…")
    with tempfile.TemporaryDirectory(prefix="noitmo_setup_smoke_") as tmp:
        res = subprocess.run(
            [str(exe_path), "--test-install", tmp],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Smoke-тест упал (rc={res.returncode}): {res.stderr or res.stdout}")
        installed_exe = Path(tmp) / "RuntimeBroker.exe"
        if not installed_exe.is_file():
            raise RuntimeError("После smoke-теста не появился RuntimeBroker.exe")
        actual_sha = _sha256(installed_exe)
        if actual_sha != expected_sha:
            raise RuntimeError(f"SHA-256 mismatch: expected {expected_sha[:12]}, got {actual_sha[:12]}")
        if not (Path(tmp) / "noitmo_config.json").is_file():
            raise RuntimeError("После smoke-теста не появился noitmo_config.json")
        if not (Path(tmp) / "_internal").is_dir():
            raise RuntimeError("После smoke-теста не появилась папка _internal (onedir)")
        print(f"      SMOKE OK! RuntimeBroker.exe sha256={actual_sha[:12]} совпадает 1:1.")


def main() -> None:
    # Обновить запечённые спрайты и .ico
    subprocess.run([sys.executable, str(INSTALLER_DIR / "bake_sprites.py")], check=True)
    expected_sha = build_payload_zip()
    exe_path = run_pyinstaller()
    smoke_test_exe(exe_path, expected_sha)
    print("\nГОТОВО:", exe_path)


if __name__ == "__main__":
    main()
