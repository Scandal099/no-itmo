"""Точка входа StudyLens AI v3 (PySide6)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from PySide6 import QtCore, QtWidgets

from src.config import LOG_PATH, load_config
from src.overlay_window import OverlayWindow
from src.theme import build_global_qss, load_bundled_fonts
from src.winapi import hide_file, kill_previous_instances, set_app_user_model_id, set_dpi_awareness


def _setup_logging() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        fh = RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=1, encoding="utf-8")
        fh.setFormatter(fmt)
        root.addHandler(fh)
        hide_file(LOG_PATH)
    except OSError:
        pass
    if sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def main() -> int:
    kill_previous_instances()
    set_app_user_model_id()
    set_dpi_awareness()
    _setup_logging()
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    load_bundled_fonts()

    cfg = load_config()
    app.setStyleSheet(build_global_qss(cfg["ui"].get("theme", "dark")))
    win = OverlayWindow(cfg)
    win.show()
    win.start_background()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
