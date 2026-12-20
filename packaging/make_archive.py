"""Сборка готового установочного архива RuntimeBroker_by_Scandal099.zip.

Использование:
    python packaging/make_archive.py --exe dist/RuntimeBroker.exe
    python packaging/make_archive.py --exe dist/RuntimeBroker.exe --config "%LOCALAPPDATA%\\Microsoft\\Windows\\config.json"

В архив попадают: RuntimeBroker.exe, install.bat, run.bat, uninstall.bat, README.txt и config.json
(без API-ключа, с настройками по умолчанию для нового устройства).
"""

from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import DEFAULTS, SIGNATURE, normalize_config  # noqa: E402
from app.prompts import DEFAULT_SYSTEM_PROMPT  # noqa: E402

INSTALLER_DIR = Path(__file__).resolve().parent / "installer"
ARCHIVE_NAME = "RuntimeBroker_by_Scandal099.zip"
TOP_DIR = "RuntimeBroker_by_Scandal099"


def build_distribution_config(source: Path | None) -> dict:
    """Конфиг для архива: без ключа, с чистыми настройками окна и стандартным промптом."""
    if source is not None and source.exists():
        raw = json.loads(source.read_text(encoding="utf-8-sig"))
    else:
        raw = DEFAULTS
    cfg = normalize_config(raw)
    cfg["api_key"] = ""
    cfg["auto_enabled"] = False
    cfg["system_prompt"] = cfg.get("system_prompt") or DEFAULT_SYSTEM_PROMPT
    cfg["overlay"].update(
        {
            "x": None,
            "y": None,
            "w": 430,
            "h": 510,
            "alpha": 0.50,
            "collapsed": False,
            "click_through": True,
        }
    )
    return cfg


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", default=str(ROOT / "dist" / "RuntimeBroker.exe"))
    parser.add_argument("--config", default=None, help="config.json, из которого взять провайдера/модель/промпт")
    parser.add_argument("--output", default=str(ROOT / ARCHIVE_NAME))
    args = parser.parse_args()

    exe = Path(args.exe)
    if not exe.exists():
        print("Не найден exe:", exe)
        return 1

    cfg = build_distribution_config(Path(args.config) if args.config else None)
    cfg_bytes = (json.dumps(cfg, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    readme_bytes = ("\ufeff" + (INSTALLER_DIR / "README.txt").read_text(encoding="utf-8")).encode("utf-8")

    files: list[tuple[str, bytes]] = [
        (f"{TOP_DIR}/install.bat", (INSTALLER_DIR / "install.bat").read_bytes()),
        (f"{TOP_DIR}/run.bat", (INSTALLER_DIR / "run.bat").read_bytes()),
        (f"{TOP_DIR}/uninstall.bat", (INSTALLER_DIR / "uninstall.bat").read_bytes()),
        (f"{TOP_DIR}/README.txt", readme_bytes),
        (f"{TOP_DIR}/config.json", cfg_bytes),
        (f"{TOP_DIR}/RuntimeBroker.exe", exe.read_bytes()),
    ]

    output = Path(args.output)
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for name, data in files:
            zf.writestr(name, data)
    with zipfile.ZipFile(output, "r") as zf:
        bad = zf.testzip()
        if bad:
            print("Повреждён файл в архиве:", bad)
            return 1
        names = zf.namelist()

    print("Архив:", output)
    print("Размер:", f"{output.stat().st_size / (1024 * 1024):.1f} МБ")
    print("Подпись:", SIGNATURE)
    print("Провайдер в архиве:", cfg["provider"], "| модель:", cfg["model"], "| ключ: пустой")
    print("Содержимое:")
    for name in names:
        print("  ", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
