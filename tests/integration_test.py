"""Интеграционный тест оверлея с локальным mock-сервером (запускать вручную на Windows).

Проверяет: захват экрана без оверлея, SSE-стриминг, follow-up, авто-режим,
карточки ответов возле вопросов и их невидимость в захвате. Требует интерактивный рабочий стол.
"""

from __future__ import annotations

import base64
import copy
import io
import json
import sys
import threading
import time
import tkinter as tk
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageChops, ImageGrab, ImageStat  # noqa: E402

from app.capture import grab_screen  # noqa: E402
from app.config import DEFAULTS, normalize_config  # noqa: E402
from app.overlay import OverlayApp  # noqa: E402
from app.winapi import (  # noqa: E402
    get_capture_affinity,
    get_toplevel_hwnd,
    set_excluded_from_capture,
    virtual_screen_bounds,
)

OUT = Path(__file__).resolve().parent / "output"
OUT.mkdir(exist_ok=True)

ANSWER = """**1. Б) 42**
Кратко: 6 × 7 = 42.

**2. А) Верно**
Кратко: это следует из условия.

**3. 12 и 18**
Кратко: сумма 30, разность 6.

- Проверьте знаки в формуле.
- Если нужно, нажмите «Решить» ещё раз."""

ANCHOR_BLOCK = """

<<<ANCHORS>>>
[{"n": "1", "answer": "Б) 42", "x": 60, "y": 130, "w": 240, "h": 260}]
<<<END_ANCHORS>>>"""


class Handler(BaseHTTPRequestHandler):
    requests: list[dict] = []
    answer = ANSWER + ANCHOR_BLOCK

    def log_message(self, *args):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n).decode("utf-8"))
        Handler.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        text = Handler.answer
        step = 14
        for i in range(0, len(text), step):
            chunk = text[i : i + step]
            data = {"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}
            self.wfile.write(("data: " + json.dumps(data, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()
            time.sleep(0.03)
        data = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
        self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode("utf-8"))
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True


def main() -> int:
    import tempfile

    from app import config as config_module

    # Не трогаем рабочий config.json пользователя.
    tmp_dir = tempfile.TemporaryDirectory()
    config_module.CONFIG_PATH = Path(tmp_dir.name) / "config.json"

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
            "auto_interval": 0.45,
            "auto_cooldown": 0.45,
            "auto_diff_threshold": 2.0,
        }
    )
    cfg["overlay"].update({"x": 1100, "y": 140, "w": 430, "h": 510, "collapsed": False})
    app = OverlayApp(normalize_config(cfg))
    state: dict = {"phase": "wait", "failed": [], "rect": None}

    def fail(msg: str) -> None:
        print("FAIL:", msg, flush=True)
        state["failed"].append(msg)

    def rect():
        return (
            app.root.winfo_rootx(),
            app.root.winfo_rooty(),
            app.root.winfo_width(),
            app.root.winfo_height(),
        )

    def watchdog():
        if not state.get("finished"):
            fail("watchdog timeout, phase=" + str(state.get("phase")))
            app.quit()

    def tick():
        try:
            step()
        except Exception:
            traceback.print_exc()
            state["failed"].append("exception in tick")
            app.quit()

    def step():
        phase = state["phase"]
        if phase == "wait":
            # Тестовое окно создаём ДО первого снимка, чтобы оно не считалось «изменением экрана»
            # при включении авто-режима. Позже поменяем его цвет и спровоцируем авто-решение.
            noise = tk.Toplevel(app.root)
            noise.overrideredirect(True)
            noise.geometry("420x260+120+140")
            noise.configure(bg="#c0392b")
            tk.Label(
                noise, text="TEST SCREEN", bg="#c0392b", fg="white", font=("Segoe UI", 28, "bold")
            ).pack(fill="both", expand=True)
            state["noise"] = noise
            app.root.update_idletasks()
            app.root.update()
            state["rect"] = rect()
            state["baseline"] = grab_screen()
            print("overlay rect", state["rect"], "affinity", hex(app._stealth_mode), flush=True)
            app.solve_now()
            state["phase"] = "solving"
            app.root.after(120, tick)
            return

        if phase == "solving":
            if app._has_chunk and not state.get("stream_seen"):
                state["stream_seen"] = True
                print("streaming:", app.status_label.cget("text"), "chars:", len(app._answer_text), flush=True)
            if not app._busy and app._last_answer:
                txt = app.answer.get("1.0", "end-1c").strip()
                print(
                    "done status:",
                    app.status_label.cget("text"),
                    "| chars:",
                    len(txt),
                    "| matches:",
                    app._last_answer == ANSWER.strip(),
                    flush=True,
                )
                if app._last_answer != ANSWER.strip():
                    fail("last_answer mismatch")
                if "1. Б) 42" not in txt:
                    fail("answer not rendered: " + repr(txt[:80]))
                if "ANCHORS" in txt:
                    fail("service anchor block is visible in answer")
                if not app._anchors.items:
                    fail("anchored answer card was not created")
                else:
                    card = app._anchors.items[0]
                    card_hwnd = get_toplevel_hwnd(card.window)
                    affinity = get_capture_affinity(card_hwnd)
                    print(
                        "anchor card:",
                        "pos=", card.position,
                        "size=", card.size,
                        "affinity=", hex(affinity),
                        flush=True,
                    )
                    if affinity != 0x11:
                        fail("anchor card is not excluded from capture")
                    # Повторное сохранение того же вопроса не должно плодить дубли.
                    anchor_count = len(app._anchors.items)
                    app._anchors.merge_anchors(
                        [app._anchors.items[0].spec],
                        grab_screen(),
                        virtual_screen_bounds(),
                    )
                    if len(app._anchors.items) != anchor_count:
                        fail("anchor merge created a duplicate card")
                if len(Handler.requests) != 1:
                    fail(f"expected 1 request, got {len(Handler.requests)}")
                req = Handler.requests[0]
                print(
                    "request:",
                    req["path"],
                    req["headers"].get("Authorization"),
                    req["body"].get("model"),
                    "stream=",
                    req["body"].get("stream"),
                    flush=True,
                )
                url = req["body"]["messages"][1]["content"][1]["image_url"]["url"]
                raw = base64.b64decode(url.split(",", 1)[1])
                got = Image.open(io.BytesIO(raw)).convert("RGB")
                x, y, w, h = state["rect"]
                base = state["baseline"].convert("RGB")
                diff = ImageStat.Stat(
                    ImageChops.difference(base.crop((x, y, x + w, y + h)), got.crop((x, y, x + w, y + h)))
                ).mean
                print("overlay region diff in screenshot sent to AI:", tuple(round(v, 2) for v in diff), flush=True)
                if sum(diff) / 3 > 4.0:
                    fail("overlay appears in screenshot sent to AI")
                hwnd = get_toplevel_hwnd(app.root)
                state["capture_affinity"] = hex(get_capture_affinity(hwnd))
                # Снимок для визуальной проверки: временно показываем окно в захвате.
                set_excluded_from_capture(hwnd, False)
                state["phase"] = "visible"
                app.root.after(350, tick)
            else:
                app.root.after(80, tick)
            return

        if phase == "visible":
            x, y, w, h = rect()
            ImageGrab.grab().crop((x, y, x + w, y + h)).save(OUT / "answer_visible.png")
            set_excluded_from_capture(get_toplevel_hwnd(app.root), True)
            app.root.after(150, tick)
            print(
                "answer screenshot saved; lines:",
                int(app.answer.index("end-1c").split(".")[0]),
                "yview:",
                app.answer.yview(),
                flush=True,
            )
            state["phase"] = "followup"
            app._start_followup("Почему не В?")
            return

        if phase == "followup":
            if not app._busy and len(Handler.requests) >= 2 and app._last_answer == ANSWER.strip():
                req = Handler.requests[1]
                prompt = req["body"]["messages"][1]["content"][0]["text"]
                ok_question = "Почему не В?" in prompt
                ok_previous = "6 × 7 = 42" in prompt
                print("followup: question=", ok_question, "previous=", ok_previous, flush=True)
                if not (ok_question and ok_previous):
                    fail("followup prompt wrong")
                # --- авто-режим: тестовое окно уже на экране с первого снимка, поэтому
                # сразу после включения авто-режима запросов быть не должно.
                app.toggle_auto()
                state["phase"] = "auto_idle_before"
                state["checks"] = 0
                state["req_before"] = len(Handler.requests)
                print("auto on:", app._auto_enabled, "status:", app.status_label.cget("text"), flush=True)
                app.root.after(250, tick)
            else:
                app.root.after(80, tick)
            return

        if phase == "auto_idle_before":
            state["checks"] += 1
            if len(Handler.requests) != state["req_before"]:
                fail("auto triggered without screen change")
            if state["checks"] >= 6:
                print("auto idle: no requests while screen unchanged", flush=True)
                # Меняем тестовое окно на контрастное (белое) -> экран заметно меняется
                state["noise"].configure(bg="#f5f5f5")
                for child in state["noise"].winfo_children():
                    child.configure(bg="#f5f5f5", fg="#111111", text="NEW QUESTION")
                state["noise"].update_idletasks()
                app.root.update()
                state["phase"] = "auto_changed"
                state["changed_at"] = time.monotonic()
            app.root.after(250, tick)
            return

        if phase == "auto_changed":
            if len(Handler.requests) >= 3 and not app._busy and app._auto_probe_running is False:
                print(
                    "auto triggered after screen change in",
                    round(time.monotonic() - state["changed_at"], 2),
                    "s; requests:",
                    len(Handler.requests),
                    flush=True,
                )
                state["phase"] = "auto_after"
                state["checks"] = 0
                state["req_after"] = len(Handler.requests)
                app.root.after(300, tick)
            elif time.monotonic() - state["changed_at"] > 8:
                fail("auto did not trigger after screen change")
                app.quit()
            else:
                app.root.after(100, tick)
            return

        if phase == "auto_after":
            state["checks"] += 1
            if state["checks"] >= 5:
                count = len(Handler.requests)
                print("auto after solve: requests =", count, "status =", app.status_label.cget("text"), flush=True)
                if count != state["req_after"]:
                    fail("auto spammed after solve")
                state["noise"].destroy()
                state["phase"] = "collapse"
                app.root.after(200, tick)
            else:
                app.root.after(200, tick)
            return

        if phase == "collapse":
            # Проверка сворачивания и видимости
            app.toggle_collapse()
            app.root.after(250, tick)
            state["phase"] = "collapsed_check"
            return

        if phase == "collapsed_check":
            print(
                "collapsed: height =",
                app.root.winfo_height(),
                "compact_h =",
                app.compact_h,
                "button =",
                app.collapse_btn.cget("text"),
                flush=True,
            )
            if app.root.winfo_height() != app.compact_h:
                fail("collapse height mismatch")
            hwnd = get_toplevel_hwnd(app.root)
            set_excluded_from_capture(hwnd, False)
            app.root.after(300, tick)
            state["phase"] = "collapsed_shot"
            return

        if phase == "collapsed_shot":
            x, y, w, h = rect()
            ImageGrab.grab().crop((x, y, x + w, y + h)).save(OUT / "collapsed_visible.png")
            set_excluded_from_capture(get_toplevel_hwnd(app.root), True)
            app.toggle_collapse()
            state["phase"] = "expanded_back"
            app.root.after(250, tick)
            return

        if phase == "expanded_back":
            print(
                "expanded back: height =",
                app.root.winfo_height(),
                "collapsed =",
                app._collapsed,
                "status =",
                app.status_label.cget("text"),
                flush=True,
            )
            if app.root.winfo_height() < 230 or app._collapsed:
                fail("expand failed")
            state["finished"] = True
            app.quit()

    app.root.after(150, tick)
    app.root.after(30000, watchdog)
    app.run()
    try:
        srv.shutdown()
    except Exception:
        pass
    tmp_dir.cleanup()
    if state["failed"]:
        print("RESULT: FAILED", state["failed"], flush=True)
        return 1
    print("RESULT: OK", "capture_affinity=", state.get("capture_affinity"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
