#!/usr/bin/env python3
"""Проверка сокрытия окна из записи экрана на macOS.

Запуск на Mac из папки v4/mac:
    python3 verify_stealth_mac.py

Нужно разрешение «Запись экрана» для Terminal/Python. Скрипт создаёт яркое
тестовое окно, помечает его NSWindow.sharingType = .none и сравнивает
скриншоты через системный `screencapture` до/после показа окна.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "client"
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageChops, ImageStat  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402
from src.winapi import apply_capture_stealth, get_window_capture_affinity  # noqa: E402


class _TestOverlay(QtWidgets.QWidget):
    def __init__(self):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setGeometry(220, 220, 520, 320)

    def paintEvent(self, _event):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor(255, 0, 255))
        p.end()


def _screencapture(path: Path) -> bool:
    res = subprocess.run(["screencapture", "-x", str(path)], capture_output=True)
    return res.returncode == 0 and path.exists() and path.stat().st_size > 100


def main() -> int:
    app = QtWidgets.QApplication(sys.argv)
    rect = (220, 220, 740, 540)
    with tempfile.TemporaryDirectory() as tmp:
        tmp_p = Path(tmp)
        before = tmp_p / "before.png"
        after = tmp_p / "after.png"
        if not _screencapture(before):
            print("Не удалось сделать screencapture. Дайте разрешение «Запись экрана».")
            return 2
        win = _TestOverlay()
        win.show()
        app.processEvents()
        apply_capture_stealth(win, True)
        time.sleep(0.7)
        app.processEvents()
        aff = get_window_capture_affinity(int(win.winId()))
        print("sharingType/affinity:", hex(aff), "(0x11 = исключено через NSWindowSharingNone)")
        if not _screencapture(after):
            print("Не удалось сделать screencapture после показа окна.")
            return 2
        a = Image.open(before).convert("RGB")
        b = Image.open(after).convert("RGB")
        if a.size != b.size:
            b = b.resize(a.size)
        diff = ImageStat.Stat(ImageChops.difference(a.crop(rect), b.crop(rect))).mean
        print("mean diff in overlay rect:", tuple(round(float(v), 3) for v in diff[:3]))
        win.close()
        if aff == 0x11 and max(diff[:3]) < 1.0:
            print("OK: окно не попало в screencapture.")
            return 0
        print("ВНИМАНИЕ: окно могло попасть в захват (или фон менялся).")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
