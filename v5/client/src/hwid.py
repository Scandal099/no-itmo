"""Стабильный анонимный HWID Windows для привязки лицензии (без передачи персональных данных)."""

from __future__ import annotations

import hashlib
import os
import platform
import socket
import uuid


def get_hwid() -> str:
    """Вычислить стабильный SHA-256 хэш текущего ПК."""
    parts: list[str] = [platform.system(), platform.machine()]
    # MachineGuid в реестре Windows — самый стабильный идентификатор установки ОС.
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                guid, _ = winreg.QueryValueEx(key, "MachineGuid")
                if guid:
                    parts.append(str(guid))
        except Exception:
            pass
    parts.append(str(uuid.getnode()))
    raw = "|".join(parts).encode("utf-8", errors="ignore")
    return hashlib.sha256(raw).hexdigest()[:32]


def get_device_name() -> str:
    try:
        return f"{socket.gethostname()} ({platform.system()})"[:80]
    except Exception:
        return platform.system()[:80]
