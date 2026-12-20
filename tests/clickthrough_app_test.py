"""Проверка прозрачности 50%, click-through текста (в т.ч. в другое приложение), колеса мыши,
F4-переключателя и полного скрытия по F9/кнопке (Windows, рабочий стол).

Фоновое окно «страницы с тестом» запускается в отдельном процессе (bg_helper.py),
чтобы проверить реальное прохождение кликов и прокрутки сквозь оверлей.
"""

from __future__ import annotations

import copy
import ctypes
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import config as config_module  # noqa: E402
from app.config import DEFAULTS, normalize_config  # noqa: E402
from app.overlay import OverlayApp  # noqa: E402
from app.winapi import get_capture_affinity, get_exstyle, get_toplevel_hwnd, WS_EX_TRANSPARENT  # noqa: E402

user32 = ctypes.windll.user32
user32.SetWindowPos.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_uint,
]
user32.SetWindowPos.restype = ctypes.c_int
HELPER = Path(__file__).resolve().parent / "bg_helper.py"


def move_to(x: int, y: int, settle: float = 0.25) -> None:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(settle)


def click(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.12)
    user32.mouse_event(0x0002, 0, 0, 0, 0)  # left down
    time.sleep(0.04)
    user32.mouse_event(0x0004, 0, 0, 0, 0)  # left up
    time.sleep(0.22)


def click_here() -> None:
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.04)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.25)


def wheel_at(x: int, y: int, delta: int = -120, times: int = 2) -> None:
    user32.SetCursorPos(int(x), int(y))
    time.sleep(0.2)
    for _ in range(times):
        user32.mouse_event(0x0800, 0, 0, ctypes.c_uint(delta & 0xFFFFFFFF).value, 0)
        time.sleep(0.12)
    time.sleep(0.25)


def main() -> int:
    tmp_dir = tempfile.TemporaryDirectory()
    tmp_path = Path(tmp_dir.name)
    config_module.CONFIG_PATH = tmp_path / "config.json"
    log_path = tmp_path / "bg_events.log"
    ready_path = tmp_path / "bg_ready.txt"

    helper = subprocess.Popen(
        [sys.executable, str(HELPER), str(log_path), str(ready_path)],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 8
        while not ready_path.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        if not ready_path.exists():
            print("FAIL: helper window did not start", flush=True)
            return 1

        cfg = copy.deepcopy(DEFAULTS)
        cfg.update({"provider": "openai", "api_key": "sk-test-123456", "model": "mock-vision", "auto_enabled": False})
        cfg["overlay"].update({"x": 1100, "y": 160, "w": 430, "h": 510, "alpha": 0.50, "click_through": True})
        app = OverlayApp(normalize_config(cfg))
        failed: list[str] = []
        state: dict = {"step": 0, "t0": time.monotonic()}

        def check(cond: bool, msg: str) -> None:
            if not cond:
                print("FAIL:", msg, flush=True)
                failed.append(msg)

        def events() -> list[str]:
            try:
                return [ln for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            except OSError:
                return []

        def clicks() -> int:
            return sum(1 for ln in events() if ln.startswith("click"))

        def wheels() -> int:
            return sum(1 for ln in events() if ln.startswith("wheel"))

        def answer_rect():
            return (
                app.answer.winfo_rootx(),
                app.answer.winfo_rooty(),
                app.answer.winfo_width(),
                app.answer.winfo_height(),
            )

        def header_point():
            return app.root.winfo_rootx() + 120, app.root.winfo_rooty() + 20

        def raise_overlay():
            """Поднять оверлей над topmost-помощником (после клика помощник может всплыть выше)."""
            hwnd = get_toplevel_hwnd(app.root)
            user32.SetWindowPos(hwnd, ctypes.c_void_p(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)
            app.root.update()
            time.sleep(0.08)

        def aim(x: int, y: int):
            """Навести курсор и дать таймеру Tk обработать положение (в тесте мы блокируем цикл Tk)."""
            user32.SetCursorPos(int(x), int(y))
            for _ in range(4):
                app.root.update()
                time.sleep(0.03)

        def tick():
            try:
                step()
            except Exception:
                traceback.print_exc()
                failed.append("exception")
                app.quit()

        def step():
            idx = state["step"]
            if idx == 0:
                if not app._visible or app.root.winfo_width() < 100:
                    app.root.after(100, tick)
                    return
                raise_overlay()
                app.root.update()
                time.sleep(0.3)
                alpha = float(app.root.attributes("-alpha"))
                check(abs(alpha - 0.50) < 1e-6, f"alpha should be 0.50, got {alpha}")
                print("alpha:", alpha, "| zone:", app._click_ctrl._zone, "| helper events:", len(events()), flush=True)
                state["step"] = 1
                app.root.after(150, tick)
                return

            if idx == 1:
                # 1) Клик по тексту проходит сквозь оверлей в ДРУГОЙ процесс.
                raise_overlay()
                x, y, w, h = answer_rect()
                cx, cy = x + w // 2, y + h // 2
                print("click text center:", (cx, cy), flush=True)
                aim(cx, cy)
                before = clicks()
                click_here()
                app.root.update()
                passed = clicks() - before
                print("click-through text -> helper clicks:", passed, "| transparent:", app._click_ctrl._transparent, flush=True)
                check(passed > 0, "click on answer text did not pass through to another process")
                state["step"] = 2
                app.root.after(100, tick)
                return

            if idx == 2:
                # 2) Колесо мыши над текстом крутит страницу под оверлеем.
                raise_overlay()
                before = wheels()
                x, y, w, h = answer_rect()
                wheel_at(x + w // 2, y + h // 2, -120, 2)
                app.root.update()
                passed = wheels() - before
                print("wheel over text -> helper wheel events:", passed, "| transparent:", app._click_ctrl._transparent, flush=True)
                check(passed > 0, "mouse wheel over answer text did not scroll the page underneath")
                state["step"] = 3
                app.root.after(100, tick)
                return

            if idx == 3:
                # 3) Над шапкой прозрачность для мыши снимается — клик ловит оверлей.
                raise_overlay()
                before = clicks()
                hx, hy = header_point()
                move_to(hx, hy, settle=0.25)
                app.root.update()
                click(hx, hy)
                app.root.update()
                passed = clicks() - before
                hwnd = get_toplevel_hwnd(app.root)
                print("header click -> helper clicks:", passed, "(expected 0) | transparent:", app._click_ctrl._transparent,
                      "| WS_EX_TRANSPARENT:", bool(get_exstyle(hwnd) & WS_EX_TRANSPARENT), flush=True)
                check(passed == 0, "header click passed through overlay")
                check(not app._click_ctrl._transparent, "WS_EX_TRANSPARENT should be off over header")
                state["step"] = 4
                app.root.after(150, tick)
                return

            if idx == 4:
                # 4) F4-переключатель (метод, чтобы тест не зависел от занятости глобальных клавиш).
                app.toggle_click_through()
                state["step"] = 5
                app.root.after(200, tick)
                return

            if idx == 5:
                check(app._click_through is False, "toggle_click_through did not disable")
                raise_overlay()
                before = clicks()
                x, y, w, h = answer_rect()
                click(x + w // 2, y + h // 2)
                app.root.update()
                passed = clicks() - before
                print("F4 off -> text click helper clicks:", passed, "(expected 0)", flush=True)
                check(passed == 0, "text click still passes through with click-through disabled")
                app.toggle_click_through()
                state["step"] = 6
                app.root.after(250, tick)
                return

            if idx == 6:
                check(app._click_through is True, "toggle_click_through did not re-enable")
                raise_overlay()
                before = clicks()
                x, y, w, h = answer_rect()
                click(x + w // 2, y + h // 2)
                app.root.update()
                passed = clicks() - before
                print("F4 on -> text click helper clicks:", passed, "(expected >0)", flush=True)
                check(passed > 0, "text click does not pass through after re-enable")
                app.toggle_visible()
                state["step"] = 7
                app.root.after(350, tick)
                return

            if idx == 7:
                hwnd = get_toplevel_hwnd(app.root)
                visible_win = bool(user32.IsWindowVisible(hwnd))
                print("after F9: _visible=", app._visible, "state=", app.root.state(), "IsWindowVisible=", visible_win, flush=True)
                check(app._visible is False, "F9 did not hide window")
                check(app.root.state() == "withdrawn", f"F9 state is {app.root.state()}")
                check(visible_win is False, "window still visible after F9")
                app.toggle_visible()
                state["step"] = 8
                app.root.after(450, tick)
                return

            if idx == 8:
                hwnd = get_toplevel_hwnd(app.root)
                print(
                    "after second F9: visible=", app._visible, "state=", app.root.state(),
                    "affinity=", hex(get_capture_affinity(hwnd)), "alpha=", app.root.attributes("-alpha"),
                    "zone=", app._click_ctrl._zone, flush=True,
                )
                check(app._visible is True, "second F9 did not show overlay")
                check(bool(user32.IsWindowVisible(hwnd)), "window not visible after second F9")
                check(get_capture_affinity(hwnd) == 0x11, "capture exclusion lost after show")
                # Проверяем, что после показа click-through снова работает.
                raise_overlay()
                before = clicks()
                x, y, w, h = answer_rect()
                click(x + w // 2, y + h // 2)
                app.root.update()
                passed = clicks() - before
                print("after show -> text click helper clicks:", passed, "(expected >0)", flush=True)
                check(passed > 0, "click-through not working after F9 show")
                # 5) Кнопка F9 в шапке тоже полностью скрывает окно.
                app.hide_btn._on_click()
                state["step"] = 9
                app.root.after(350, tick)
                return

            if idx == 9:
                hwnd = get_toplevel_hwnd(app.root)
                print("after hide button: visible=", app._visible, "IsWindowVisible=", bool(user32.IsWindowVisible(hwnd)), flush=True)
                check(app._visible is False and not user32.IsWindowVisible(hwnd), "hide button did not hide window")
                print("RESULT:", "OK" if not failed else "FAILED", failed, flush=True)
                state["done"] = True
                app.quit()

        app.root.after(150, tick)
        app.root.after(35000, lambda: (failed.append("watchdog"), app.quit()))
        try:
            app.run()
        finally:
            pass
        return 0 if not failed else 1
    finally:
        try:
            helper.terminate()
            helper.wait(timeout=3)
        except Exception:
            try:
                helper.kill()
            except Exception:
                pass
        tmp_dir.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
