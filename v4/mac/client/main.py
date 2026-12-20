"""Точка входа NO ITMO v4 (PySide6)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler

from PySide6 import QtCore, QtWidgets

from src.api_client import APIError, fetch_profile
from src.config import LOG_PATH, clear_saved_login, is_configured, load_config, save_config
from src.login_dialog import LoginDialog
from src.overlay_window import OverlayWindow
from src.theme import build_global_qss, load_bundled_fonts
from src.winapi import (
    hide_file,
    kill_previous_instances,
    request_screen_capture_permission,
    set_app_user_model_id,
    set_dpi_awareness,
)


def _setup_logging() -> None:
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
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
    if "--smoke-check" in sys.argv:
        import certifi
        from src import anchors, api_client, config, hotkeys, login_dialog, overlay_window, settings_dialog, winapi  # noqa: F401
        assert certifi.where()
        print("MACOS_SMOKE_OK", config.APP_VERSION)
        return 0
    kill_previous_instances()
    set_dpi_awareness()
    _setup_logging()
    QtWidgets.QApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QtWidgets.QApplication(sys.argv)
    set_app_user_model_id()
    request_screen_capture_permission()
    app.setQuitOnLastWindowClosed(False)
    load_bundled_fonts()

    notice = ""
    while True:
        cfg = load_config()
        app.setStyleSheet(build_global_qss(cfg["ui"].get("theme", "dark")))

        initial_license: dict | None = None
        # Проверяем сохранённую сессию на сервере при запуске — битый или просроченный ключ
        # не пускаем в оверлей, а сразу возвращаем на чистое окно входа.
        if is_configured(cfg):
            srv = str(cfg.get("server_url", "") or "").strip()
            key = str(cfg.get("license_key", "") or "").strip()
            if srv and key:
                try:
                    lic = fetch_profile(srv, key, timeout=(4, 6))
                    if isinstance(lic, dict) and lic:
                        initial_license = lic
                        tg_u = str(lic.get("tg_username") or "").strip().lstrip("@")
                        if tg_u and tg_u != cfg.get("tg_username"):
                            cfg["tg_username"] = tg_u
                            try:
                                save_config(cfg)
                            except OSError:
                                pass
                except APIError as exc:
                    if exc.status_code in (401, 403):
                        cfg = clear_saved_login(cfg)
                        notice = str(exc) or "Сессия недействительна — войдите заново."

        # Первый запуск или после «Выйти»: показываем ТОЛЬКО чистое окно логина (без оверлея).
        if not is_configured(cfg):
            login_dlg = LoginDialog(cfg, notice=notice)
            notice = ""
            if login_dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
                return 0
            cfg = login_dlg.result_config
            initial_license = login_dlg.result_license
            app.setStyleSheet(build_global_qss(cfg["ui"].get("theme", "dark")))

        win = OverlayWindow(cfg)
        if isinstance(initial_license, dict):
            win._on_profile_loaded(initial_license)

        relogin = {"requested": False, "reason": ""}

        def _on_logged_out() -> None:
            relogin["requested"] = True
            relogin["reason"] = win.logout_reason
            QtCore.QTimer.singleShot(0, app.quit)

        win.logged_out.connect(_on_logged_out)
        win.show()
        win.start_background()
        rc = app.exec()
        win.deleteLater()
        app.processEvents()

        if relogin["requested"]:
            notice = relogin["reason"]
            continue
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
