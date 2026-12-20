"""Проверка окна настроек: валидация, сохранение, смена провайдера, закрытие (Windows, рабочий стол)."""

from __future__ import annotations

import copy
import json
import logging
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config as config_module  # noqa: E402
from app.config import DEFAULTS, PROVIDERS, normalize_config  # noqa: E402
from app.overlay import OverlayApp  # noqa: E402
from app.winapi import get_capture_affinity, get_toplevel_hwnd  # noqa: E402


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    tmp_dir = tempfile.TemporaryDirectory()
    config_module.CONFIG_PATH = Path(tmp_dir.name) / "config.json"

    cfg = copy.deepcopy(DEFAULTS)
    cfg["api_key"] = "old-gemini-key-123456"
    cfg["overlay"].update({"x": 650, "y": 160, "w": 430, "h": 510})
    app = OverlayApp(normalize_config(cfg))
    failed: list[str] = []
    state = {"step": 0}

    def check(cond: bool, msg: str) -> None:
        if not cond:
            print("FAIL:", msg, flush=True)
            failed.append(msg)

    def tick():
        try:
            d = app._settings_dialog
            step = state["step"]
            if d is None and step != 2:
                app.root.after(80, tick)
                return
            if d is not None:
                d.top.update_idletasks()
                d.top.update()
            if step == 0:
                print(
                    "dialog:",
                    d.top.geometry(),
                    "override=",
                    bool(d.top.overrideredirect()),
                    "affinity=",
                    hex(get_capture_affinity(get_toplevel_hwnd(d.top))),
                    "grab=",
                    bool(d.top.grab_current()),
                    "focus=",
                    app.root.focus_get() is not None,
                    flush=True,
                )
                check(d.top.overrideredirect() is True, "settings not borderless")
                check(get_capture_affinity(get_toplevel_hwnd(d.top)) == 0x11, "settings not excluded from capture")
                check(d.top.grab_current() is not None, "settings grab not set")
                check(int(d.top.geometry().split("x")[1].split("+")[0]) <= 760, "settings window taller than expected")
                # Переключение провайдера: модель/URL по умолчанию, ключ очищен.
                d.provider_var.set(PROVIDERS["openai"]["label"])
                d._on_provider_change()
                check(d.model_var.get() == PROVIDERS["openai"]["model"], "openai model default not applied")
                check(d.base_var.get() == PROVIDERS["openai"]["base_url"], "openai base default not applied")
                check(d.key_var.get() == "", "key should be cleared on provider switch")
                check("OpenAI" in d.hint_var.get(), "hint not updated")
                # Неверное число -> ошибка, диалог открыт.
                d.provider_var.set(PROVIDERS["gemini"]["label"])
                d._on_provider_change()
                check(d.model_var.get() == PROVIDERS["gemini"]["model"], "gemini model default not applied")
                d.key_var.set("  new-key-abcdef  ")
                d.max_side_var.set("abc")
                d._on_save()
                check(not d._closed, "dialog closed despite invalid number")
                check(bool(d.error_var.get().strip()), "error message not shown")
                # Исправляем и сохраняем.
                d.max_side_var.set("2560")
                d.quality_var.set("90")
                d.interval_var.set("0,8")
                d.cooldown_var.set("2")
                d.diff_var.set("4.5")
                d.prompt_text.delete("1.0", "end")
                d.prompt_text.insert("1.0", "Мой системный промпт")
                d._on_save()
                check(d._closed, "dialog did not close after valid save")
                check(app._settings_dialog is None, "overlay still holds dialog ref")
                check(app.cfg["api_key"] == "new-key-abcdef", "key not trimmed/saved")
                check(app.cfg["provider"] == "gemini", "provider not saved")
                check(app.cfg["image_max_side"] == 2560 and app.cfg["jpeg_quality"] == 90, "ints not saved")
                check(abs(app.cfg["auto_interval"] - 0.8) < 1e-9, "comma float not parsed")
                check(abs(app.cfg["auto_diff_threshold"] - 4.5) < 1e-9, "diff not saved")
                check(app.cfg["system_prompt"] == "Мой системный промпт", "prompt not saved")
                saved = json.loads((Path(tmp_dir.name) / "config.json").read_text(encoding="utf-8"))
                check(saved["api_key"] == "new-key-abcdef" and saved["image_max_side"] == 2560, "file not saved")
                check("Готов" in app.status_label.cget("text"), "status not reset to idle after save")
                print("saved cfg OK; status:", app.status_label.cget("text"), "| dialog ref:", app._settings_dialog, flush=True)
                # Открываем снова и закрываем Escape.
                app.open_settings()
                state["step"] = 1
                app.root.after(250, tick)
            elif step == 1:
                print("second dialog is open:", d.top.geometry(), "grab:", bool(d.top.grab_current()), flush=True)
                check(d.top.grab_current() is not None, "second dialog grab missing")
                # Проверка, что сохранённые значения подставились в поля.
                check(d.key_var.get() == "new-key-abcdef", "saved key not loaded into dialog")
                check(d.prompt_text.get("1.0", "end-1c").strip() == "Мой системный промпт", "saved prompt not loaded")
                check(d.max_side_var.get() == "2560", "saved max side not loaded")
                d._close()  # эквивалент Escape / Отмена
                state["step"] = 2
                app.root.after(200, tick)
            else:
                check(app._settings_dialog is None, "dialog not closed")
                check(app.cfg["api_key"] == "new-key-abcdef", "cancel changed config")
                print("RESULT:", "OK" if not failed else "FAILED", failed, flush=True)
                state["finished"] = True
                app.quit()
        except Exception:
            traceback.print_exc()
            failed.append("exception")
            app.quit()

    app.root.after(500, app.open_settings)
    app.root.after(1100, tick)
    app.root.after(20000, lambda: (failed.append("watchdog"), app.quit()))
    try:
        app.run()
    finally:
        tmp_dir.cleanup()
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
