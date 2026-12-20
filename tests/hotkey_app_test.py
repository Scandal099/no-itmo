"""Проверка глобальных горячих клавиш в реальном приложении (Windows, интерактивный стол)."""

from __future__ import annotations

import copy
import ctypes
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tests.integration_test import Handler, ThreadingHTTPServer, ANSWER  # noqa: E402
from app.config import DEFAULTS, normalize_config  # noqa: E402
from app.overlay import OverlayApp  # noqa: E402

user32 = ctypes.windll.user32

VK = {"solve": 0x77, "auto": 0x75, "collapse": 0x76, "toggle": 0x78, "clear": 0x79}


def press(action: str) -> None:
    vk = VK[action]
    user32.keybd_event(vk, 0, 0, 0)
    time.sleep(0.04)
    user32.keybd_event(vk, 0, 2, 0)


def main() -> int:
    import tempfile
    import threading

    from app import config as config_module

    tmp_dir = tempfile.TemporaryDirectory()
    config_module.CONFIG_PATH = Path(tmp_dir.name) / "config.json"

    Handler.requests = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update(
        {
            "provider": "openai",
            "api_key": "sk-test-123456",
            "model": "mock-vision",
            "base_url": f"http://127.0.0.1:{port}/v1",
            "auto_interval": 0.5,
            "auto_cooldown": 0.3,
        }
    )
    cfg["overlay"].update({"x": 1100, "y": 140, "w": 430, "h": 510})
    app = OverlayApp(normalize_config(cfg))
    failed: list[str] = []

    def check(cond: bool, msg: str):
        if not cond:
            print("FAIL:", msg, flush=True)
            failed.append(msg)

    def step1():
        print("hotkey errors:", app._hotkey_errors, flush=True)
        check(not app._hotkey_errors, "hotkey registration errors")
        press("solve")
        app.root.after(150, step2)

    def step2():
        if not app._busy and app._last_answer == ANSWER.strip() and len(Handler.requests) == 1:
            print("F8 -> solve OK, requests:", len(Handler.requests), "status:", app.status_label.cget("text"), flush=True)
            press("collapse")
            app.root.after(250, step3)
        elif time.monotonic() - t0 > 10:
            check(False, "F8 did not produce answer")
            app.quit()
        else:
            app.root.after(100, step2)

    def step3():
        check(app._collapsed is True and app.root.winfo_height() == app.compact_h, "F7 collapse failed")
        press("collapse")
        app.root.after(250, step4)

    def step4():
        check(app._collapsed is False and app.root.winfo_height() == 510, "F7 expand failed")
        press("clear")
        app.root.after(250, step5)

    def step5():
        check(app._last_answer == "" and app._answer_text == "", "F10 clear failed")
        press("toggle")
        app.root.after(250, step6)

    def step6():
        check(app._visible is False, "F9 hide failed")
        before = len(Handler.requests)
        press("solve")
        app.root.after(200, lambda: step7(before))

    def step7(before: int):
        check(app._visible is True, "F8 while hidden did not show overlay")
        if not app._busy and len(Handler.requests) == before + 1 and app._last_answer == ANSWER.strip():
            print("F8 while hidden -> shown + solved OK, requests:", len(Handler.requests), flush=True)
            press("auto")
            app.root.after(250, step8)
        elif time.monotonic() - t0 > 18:
            check(False, "F8 while hidden did not solve")
            app.quit()
        else:
            app.root.after(100, lambda: step7(before))

    def step8():
        check(app._auto_enabled is True, "F6 auto on failed")
        press("auto")
        app.root.after(250, step9)

    def step9():
        check(app._auto_enabled is False, "F6 auto off failed")
        print("hotkey flow:", "OK" if not failed else failed, flush=True)
        app.quit()

    t0 = time.monotonic()
    app.root.after(500, step1)
    app.root.after(25000, lambda: (failed.append("watchdog"), app.quit()))
    try:
        app.run()
    except Exception:
        traceback.print_exc()
        failed.append("exception")
    srv.shutdown()
    tmp_dir.cleanup()
    print("RESULT:", "OK" if not failed else "FAILED", failed, flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
