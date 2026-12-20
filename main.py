"""Точка входа ITMO Helper."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler


def _setup_logging() -> None:
    from app.config import APP_NAME, LOG_PATH
    from app.winapi import hide_file

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    try:
        handler = RotatingFileHandler(LOG_PATH, maxBytes=500_000, backupCount=1, encoding="utf-8")
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)
        hide_file(LOG_PATH)
    except OSError:
        pass
    if sys.stderr is not None:
        stream = logging.StreamHandler()
        stream.setFormatter(formatter)
        root_logger.addHandler(stream)


def _show_fatal_error(message: str) -> None:
    logging.getLogger("main").error("Критическая ошибка:\n%s", message)
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(0, message, "RuntimeBroker — ошибка", 0x10)
        except Exception:
            pass


def main() -> int:
    _setup_logging()
    log = logging.getLogger("main")
    try:
        from app.config import load_config
        from app.overlay import OverlayApp
        from app.winapi import set_app_user_model_id, set_dpi_awareness

        set_app_user_model_id()
        set_dpi_awareness()
        cfg = load_config()
        app = OverlayApp(cfg)
        app.run()
        return 0
    except Exception:
        log.exception("Приложение аварийно завершилось")
        _show_fatal_error(
            "Приложение аварийно завершилось.\n\n"
            "Подробности записаны в RuntimeBroker.log рядом с приложением."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
