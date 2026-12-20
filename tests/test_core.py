"""Юнит-тесты ядра: конфиг, хоткеи, захват, промпты, все три AI-провайдера (через mock HTTP)."""

from __future__ import annotations

import copy
import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw  # noqa: E402

from app.ai import AIError, stream_answer  # noqa: E402
from app.anchors import (  # noqa: E402
    AnchorSpec,
    box_to_frame_px,
    build_template,
    match_anchors,
    match_anchors_frame,
    parse_anchors,
    place_card,
    strip_anchor_block,
)
from app.capture import encode_jpeg, make_signature, prepare_capture, signature_diff  # noqa: E402
from app.config import (  # noqa: E402
    DEFAULTS,
    PROVIDERS,
    api_key_for,
    load_config,
    normalize_config,
    save_config,
)
from app.hotkeys import build_bindings, parse_hotkey  # noqa: E402
from app.prompts import DEFAULT_SYSTEM_PROMPT, build_followup_prompt  # noqa: E402


class MockServer:
    """Маленький HTTP-сервер: responder(handler, path, body) сам пишет ответ."""

    def __init__(self, responder):
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except ValueError:
                    body = raw
                record = {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
                outer.requests.append(record)
                responder(self, self.path, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def send_sse(handler, events: list[str], status: int = 200, delay: float = 0.0):
    handler.send_response(status)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.end_headers()
    try:
        for event in events:
            handler.wfile.write(event.encode("utf-8"))
            handler.wfile.flush()
            if delay:
                time.sleep(delay)
    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        pass
    handler.close_connection = True


def send_json(handler, payload, status: int = 200):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.wfile.write(data)
    handler.wfile.flush()
    handler.close_connection = True


def openai_cfg(base: str, **extra):
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update({"provider": "openai", "api_key": "sk-test-abcdef123456", "model": "mock-vision", "base_url": f"{base}/v1"})
    cfg.update(extra)
    return normalize_config(cfg)


def gemini_cfg(base: str, **extra):
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update({"provider": "gemini", "api_key": "AIza-test-key-123456", "model": "gemini-4-hydrogen", "base_url": f"{base}/v1beta"})
    cfg.update(extra)
    return normalize_config(cfg)


def anthropic_cfg(base: str, **extra):
    cfg = copy.deepcopy(DEFAULTS)
    cfg.update({"provider": "anthropic", "api_key": "sk-ant-test-123456", "model": "claude-sonnet-5-5", "base_url": f"{base}/v1"})
    cfg.update(extra)
    return normalize_config(cfg)


JPEG = b"\xff\xd8\xff\xe0FAKEJPEG"


class ConfigTests(unittest.TestCase):
    def test_defaults_and_merge(self):
        cfg = normalize_config({"provider": "openai", "api_key": "  key  ", "overlay": {"w": 500}})
        self.assertEqual(cfg["provider"], "openai")
        self.assertEqual(cfg["api_key"], "  key  ")  # ключ не обрезаем при нормализации
        self.assertEqual(cfg["overlay"]["w"], 500)
        self.assertEqual(cfg["overlay"]["h"], DEFAULTS["overlay"]["h"])
        self.assertEqual(cfg["hotkeys"], DEFAULTS["hotkeys"])
        self.assertIn("экспертная система", cfg["system_prompt"])

    def test_invalid_values_fixed(self):
        cfg = normalize_config(
            {
                "provider": "nope",
                "model": "   ",
                "base_url": "",
                "image_max_side": 999999,
                "jpeg_quality": "abc",
                "auto_interval": -5,
                "hotkeys": {"solve": "ctrl+shift+s", "auto": ""},
                "overlay": {"w": 10, "h": 5, "alpha": 9, "x": "bad"},
                "system_prompt": "  ",
            }
        )
        self.assertEqual(cfg["provider"], "gemini")
        self.assertEqual(cfg["model"], PROVIDERS["gemini"]["model"])
        self.assertEqual(cfg["base_url"], PROVIDERS["gemini"]["base_url"])
        self.assertEqual(cfg["image_max_side"], 4096)
        self.assertEqual(cfg["jpeg_quality"], 82)
        self.assertEqual(cfg["auto_interval"], 0.4)
        self.assertEqual(cfg["hotkeys"]["solve"], "ctrl+shift+s")
        self.assertEqual(cfg["hotkeys"]["auto"], "F6")
        self.assertEqual((cfg["overlay"]["w"], cfg["overlay"]["h"]), (400, 230))
        self.assertEqual(cfg["overlay"]["alpha"], 1.0)
        self.assertIsNone(cfg["overlay"]["x"])
        self.assertEqual(cfg["system_prompt"], DEFAULT_SYSTEM_PROMPT)

    def test_save_and_load_roundtrip(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = normalize_config({"api_key": "secret-123456", "system_prompt": "Мой промпт", "auto_interval": 2.5})
            save_config(cfg, path)
            raw = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(raw["system_prompt"], "Мой промпт")
            loaded = load_config(path)
            self.assertEqual(loaded["api_key"], "secret-123456")
            self.assertEqual(loaded["auto_interval"], 2.5)
            # битый файл не роняет приложение (файл скрытый, поэтому сначала удаляем)
            path.unlink()
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(load_config(path)["provider"], "gemini")

    def test_api_key_env_fallback(self):
        import os

        cfg = normalize_config({"provider": "openai", "api_key": ""})
        old = os.environ.get("OPENAI_API_KEY")
        os.environ["OPENAI_API_KEY"] = "env-key-123"
        try:
            self.assertEqual(api_key_for(cfg), "env-key-123")
            cfg["api_key"] = "cfg-key-456"
            self.assertEqual(api_key_for(cfg), "cfg-key-456")
        finally:
            if old is None:
                os.environ.pop("OPENAI_API_KEY", None)
            else:
                os.environ["OPENAI_API_KEY"] = old


class HotkeyTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_hotkey("F8"), (0, 0x77))
        self.assertEqual(parse_hotkey("ctrl+shift+s"), (0x2 | 0x4, ord("S")))
        self.assertEqual(parse_hotkey("Alt+F10"), (0x1, 0x79))
        self.assertEqual(parse_hotkey("win+space"), (0x8, 0x20))
        for bad in ("", "ctrl", "ctrl+a+b", "F25", "foo", "ctrl+"):
            with self.assertRaises(ValueError, msg=bad):
                parse_hotkey(bad)

    def test_build_bindings_reports_errors(self):
        bindings, errors = build_bindings({"solve": "F8", "auto": "F8", "clear": "bad", "toggle": "F9"})
        self.assertEqual([b.action for b in bindings], ["solve", "toggle"])
        reasons = {action: reason for action, _combo, reason in errors}
        self.assertIn("auto", reasons)
        self.assertIn("clear", reasons)


class CaptureTests(unittest.TestCase):
    def test_signature_and_diff(self):
        img = Image.new("RGB", (400, 300), (255, 255, 255))
        sig = make_signature(img)
        self.assertEqual(sig.size, (96, 54))
        self.assertEqual(signature_diff(sig, sig), 0.0)
        changed = img.copy()
        for x in range(0, 400, 2):
            for y in range(0, 300, 2):
                changed.putpixel((x, y), (0, 0, 0))
        self.assertGreater(signature_diff(sig, make_signature(changed)), 30)
        # небольшое локальное изменение (курсор/часы) не должно сильно менять подпись
        small = img.copy()
        for x in range(10, 40):
            for y in range(10, 30):
                small.putpixel((x, y), (0, 0, 0))
        self.assertLess(signature_diff(sig, make_signature(small)), 2.0)

    def test_prepare_capture_resizes_and_encodes(self):
        img = Image.new("RGB", (3840, 2160), (240, 240, 240))
        for x in range(100, 3000, 9):
            for y in range(100, 2000, 13):
                img.putpixel((x, y), (20, 20, 20))
        cap = prepare_capture(img, max_side=1920, quality=85)
        self.assertEqual((cap.width, cap.height), (1920, 1080))
        self.assertEqual((cap.raw_width, cap.raw_height), (3840, 2160))
        self.assertTrue(cap.jpeg.startswith(b"\xff\xd8"))
        decoded = Image.open(__import__("io").BytesIO(cap.jpeg))
        self.assertEqual(decoded.size, (1920, 1080))
        # маленькое изображение не апскейлится
        data, w, h = encode_jpeg(Image.new("RGB", (320, 200), "white"), 1920, 80)
        self.assertEqual((w, h), (320, 200))


class PromptTests(unittest.TestCase):
    def test_followup_prompt(self):
        p = build_followup_prompt("  Почему не В?  ", "**1. Б) 42**\nКратко: 6×7=42.")
        self.assertIn("Почему не В?", p)
        self.assertIn("6×7=42", p)
        self.assertIn("Ранее по этому же снимку", p)
        p2 = build_followup_prompt("Что на фото?")
        self.assertIn("Что на фото?", p2)
        self.assertNotIn("Ранее", p2)
        from app.prompts import SOLVE_USER_PROMPT, build_solve_prompt

        self.assertIn("<<<ANCHORS>>>", SOLVE_USER_PROMPT)
        self.assertIn("<<<END_ANCHORS>>>", SOLVE_USER_PROMPT)
        fast_p = build_solve_prompt(anchors_enabled=True, fast_mode=True)
        self.assertIn("<<<ANCHORS>>>", fast_p)
        self.assertIn("БЕЗ блока «Пояснения»", fast_p)
        no_anc = build_solve_prompt(anchors_enabled=False, fast_mode=False)
        self.assertNotIn("<<<ANCHORS>>>", no_anc)
        fast_no_anc = build_solve_prompt(anchors_enabled=False, fast_mode=True)
        self.assertNotIn("<<<ANCHORS>>>", fast_no_anc)


class AnchorTests(unittest.TestCase):
    def test_parse_markers_and_remove_service_block(self):
        text = (
            "**Ответы:**\n1. Б) 42\n\n**Пояснения:**\n1. 6 × 7 = 42.\n\n"
            "<<<ANCHORS>>>\n"
            '[{"n": "1", "answer": "Б) 42", "x": 100, "y": 200, "w": 500, "h": 100}]\n'
            "<<<END_ANCHORS>>>"
        )
        clean, anchors = parse_anchors(text)
        self.assertNotIn("ANCHORS", clean)
        self.assertTrue(clean.endswith("6 × 7 = 42."))
        self.assertEqual(anchors, [AnchorSpec("1", "Б) 42", 100, 200, 500, 100)])
        self.assertEqual(strip_anchor_block(text), clean)

    def test_parse_percent_answers_and_fenced_json(self):
        text = (
            "Ответы:\n1. А) Верно\n\n"
            "<<<ANCHORS>>>\n```json\n"
            '{"items": [{"n": 1, "x": 10, "y": 20, "w": 50, "h": 15}]}\n'
            "```\n<<<END_ANCHORS>>>"
        )
        clean, anchors = parse_anchors(text)
        self.assertNotIn("ANCHORS", clean)
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0].answer, "А) Верно")
        self.assertEqual((anchors[0].x, anchors[0].y, anchors[0].w, anchors[0].h), (100, 200, 500, 150))

    def test_parse_broken_json_still_hides_block(self):
        text = "Ответ\n<<<ANCHORS>>>\n{not json}\n<<<END_ANCHORS>>>"
        clean, anchors = parse_anchors(text)
        self.assertEqual(clean, "Ответ")
        self.assertEqual(anchors, [])
        self.assertEqual(parse_anchors("Без блока")[0], "Без блока")
        # незакрытый маркер во время стриминга тоже не должен попадать на экран
        self.assertEqual(strip_anchor_block("Ответ\n<<<ANCHORS>>>\n[{\"n\": \"1\""), "Ответ")

    def test_parse_anchor_block_before_explanations_streams_early(self):
        # Новый порядок: блок координат идёт сразу после «Ответов», до «Пояснений».
        head = (
            "**Ответы:**\n1. Б) 42\n\n"
            "<<<ANCHORS>>>\n"
            '[{"n": "1", "answer": "Б) 42", "x": 100, "y": 200, "w": 500, "h": 100}]\n'
        )
        # Пока END_ANCHORS ещё не пришёл, но JSON уже закрыт — координаты уже можно
        # использовать, а служебный блок не должен попадать на экран.
        clean_partial, partial_anchors = parse_anchors(head)
        self.assertEqual(clean_partial, "**Ответы:**\n1. Б) 42")
        self.assertEqual(partial_anchors, [AnchorSpec("1", "Б) 42", 100, 200, 500, 100)])

        full = head + "<<<END_ANCHORS>>>\n\n**Пояснения:**\n1. 6 × 7 = 42.\n"
        clean, anchors = parse_anchors(full)
        self.assertEqual(len(anchors), 1)
        self.assertIn("**Ответы:**", clean)
        self.assertIn("**Пояснения:**", clean)
        self.assertNotIn("ANCHORS", clean)

    def _sample_screen(self) -> Image.Image:
        image = Image.new("RGB", (800, 600), "white")
        draw = ImageDraw.Draw(image)
        for row in range(8):
            y = 90 + row * 55
            draw.rectangle((60, y, 740, y + 36), fill=(235, 238, 245), outline=(30, 30, 30))
            draw.text((72, y + 8), f"Question {row + 1}: sample text for matching {row * 17}", fill=(15, 15, 15))
            draw.line((80, y + 20, 700 - row * 30, y + 20), fill=(90, 90, 90), width=1)
        return image

    def test_template_matching_tracks_vertical_scroll_and_hides_absent_question(self):
        screen = self._sample_screen()
        # Прямоугольник первого вопроса в тысячных долях: x=75, y=150, w=850, h=65.
        spec = AnchorSpec("1", "Б) 42", 75, 150, 850, 65)
        box = box_to_frame_px(spec, *screen.size)
        template, offset = build_template(screen, box, 320 / screen.width)
        self.assertIsNotNone(template)
        snapshot = [(0, template, offset)]

        self.assertEqual(match_anchors(snapshot, screen)[0][1], box[1])

        # Вопрос сдвинулся вниз на 120 px (страница прокручена вверх).
        shifted = Image.new("RGB", screen.size, "white")
        shifted.paste(screen, (0, 120))
        matched_y = match_anchors(snapshot, shifted)[0][1]
        self.assertIsNotNone(matched_y)
        self.assertLessEqual(abs(matched_y - (box[1] + 120)), 2)

        # Вопрос ушёл за пределы кадра — совпадения нет.
        blank = Image.new("RGB", screen.size, "white")
        self.assertEqual(match_anchors(snapshot, blank), [(0, None)])

    def test_template_matching_returns_after_scroll_away_and_back(self):
        screen = self._sample_screen()
        spec = AnchorSpec("1", "Б) 42", 75, 150, 850, 65)
        box = box_to_frame_px(spec, *screen.size)
        template, _offset = build_template(screen, box, 320 / screen.width)
        self.assertIsNotNone(template)
        snap = [(0, template, box[1], box[3] - box[1], True, 0)]
        previous_gray = None

        def step(frame):
            nonlocal snap, previous_gray
            results, previous_gray, _shift = match_anchors_frame(snap, frame, previous_gray)
            _index, y, visible, misses = results[0]
            if y is not None:
                snap = [(0, template, int(y), snap[0][3], visible, misses)]
            else:
                snap = [(0, template, snap[0][2], snap[0][3], visible, misses)]
            return visible, y

        visible, y = step(screen)
        self.assertTrue(visible)
        self.assertEqual(y, box[1])
        # Вопрос ушёл за пределы кадра.
        blank = Image.new("RGB", screen.size, "white")
        visible, _y = step(blank)
        self.assertFalse(visible)
        # Прокрутили обратно — карточка должна снова найти вопрос.
        visible, y = step(screen)
        self.assertTrue(visible)
        self.assertLessEqual(abs(int(y) - box[1]), 2)

    def test_place_card_stays_on_screen_and_prefers_side(self):
        bounds = (0, 0, 1920, 1080)
        box = (100, 200, 900, 320)
        x, y = place_card(box, (160, 40), bounds)
        self.assertEqual((x, y), (910, 200))  # справа от вопроса

        # Справа и слева места нет — карточка уходит над вопросом.
        x, y = place_card((100, 200, 1800, 320), (160, 40), bounds)
        self.assertEqual((x, y), (100, 150))

        # Для широкого вопроса карточка остаётся внутри экрана.
        x, y = place_card((0, 0, 1920, 1080), (160, 40), bounds)
        self.assertTrue(0 <= x <= 1920 - 160)
        self.assertTrue(0 <= y <= 1080 - 40)

    def test_place_card_avoids_overlap_and_stays_on_same_monitor(self):
        # Двухмониторная конфигурация: вопрос на первом мониторе (0..1920), не должен улетать на второй.
        monitors = [(0, 0, 1920, 1080), (1920, 0, 3840, 1080)]
        x, y = place_card((100, 200, 1850, 320), (160, 40), (0, 0, 3840, 1080), monitors=monitors)
        self.assertLessEqual(x + 160, 1920)

        # Две карточки рядом не перекрываются.
        occupied = [(910, 200, 1070, 240)]
        x2, y2 = place_card((100, 200, 900, 320), (160, 40), (0, 0, 1920, 1080), occupied=occupied)
        self.assertNotEqual((x2, y2), (910, 200))

    def test_parse_incremental_pixel_and_box2d(self):
        # Незакрытый массив во время стриминга: первый готовый объект уже разбирается.
        partial = (
            "**Ответы:**\n1. Б) 42\n\n<<<ANCHORS>>>\n"
            '[{"n":"1","answer":"Б) 42","x":100,"y":200,"w":500,"h":100}, {"n":"2","ans'
        )
        clean, anchors = parse_anchors(partial)
        self.assertEqual(clean, "**Ответы:**\n1. Б) 42")
        self.assertEqual(anchors, [AnchorSpec("1", "Б) 42", 100, 200, 500, 100)])

        # Координаты в пикселях нормализуются в 0..1000 по image_dims.
        _c, px_anchors = parse_anchors(
            '<<<ANCHORS>>>\n[{"n":"1","answer":"А","x":384,"y":216,"w":960,"h":216}]\n<<<END_ANCHORS>>>',
            image_dims=(1920, 1080),
        )
        self.assertEqual(px_anchors, [AnchorSpec("1", "А", 200, 200, 500, 200)])

        # Нативный формат Gemini box_2d = [ymin, xmin, ymax, xmax].
        _c, b2d = parse_anchors(
            '<<<ANCHORS>>>\n[{"n":"1","answer":"В","box_2d":[200,100,400,600]}]\n<<<END_ANCHORS>>>'
        )
        self.assertEqual(b2d, [AnchorSpec("1", "В", 100, 200, 500, 200)])

    def _modern_quiz_screen(self, w: int = 1920, h: int = 1080) -> Image.Image:
        img = Image.new("RGB", (w, h), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle((0, 0, w, 100), fill=(32, 33, 36))
        for i in range(4):
            y = 130 + i * 230
            draw.text((320, y + 10), f"Question {i + 1}: What is the result of expression {i * 7 + 13}?", fill=(20, 24, 31))
            for j, opt in enumerate(("A) First option", "B) Second option", "C) Third option", "D) Fourth option")):
                oy = y + 50 + j * 32
                draw.ellipse((325, oy, 339, oy + 14), outline=(100, 110, 130))
                draw.text((348, oy), opt, fill=(40, 45, 55))
        return img

    def test_anchor_survives_hover_partial_clip_hshift_jumpback_and_2k(self):
        img = self._modern_quiz_screen(1920, 1080)
        w, h = img.size
        specs = [
            AnchorSpec(str(i + 1), "B) Second", int(300 / w * 1000), int((130 + i * 230) / h * 1000), int(700 / w * 1000), int(180 / h * 1000))
            for i in range(4)
        ]
        snap = []
        for i, s in enumerate(specs):
            box = box_to_frame_px(s, w, h)
            tpl, _ = build_template(img, box, 320 / w)
            self.assertIsNotNone(tpl)
            snap.append((i, tpl, box[1], box[3] - box[1], True, 0))
        _res0, g0, _ = match_anchors_frame(snap, img, None)

        # 1) Наведение и выбор варианта ответа не прячет и не сдвигает карточку.
        img_sel = img.copy()
        d = ImageDraw.Draw(img_sel)
        d.rectangle((318, 130 + 78, 980, 130 + 104), fill=(195, 215, 250))
        d.ellipse((325, 130 + 82, 339, 130 + 96), fill=(37, 99, 235))
        d.text((348, 130 + 82), "B) Second option", fill=(15, 40, 120))
        res_sel, _, _ = match_anchors_frame(snap, img_sel, g0)
        self.assertTrue(all(r[2] for r in res_sel))
        self.assertEqual([r[1] for r in res_sel], [130, 360, 590, 820])

        # 2) Прокрутка на -80 px: верх Q1 уходит под шапку браузера, но карточка держится!
        img_s80 = self._modern_quiz_screen(1920, 1080)
        content = img.crop((0, 100, 1920, 1080))
        img_s80.paste((255, 255, 255), (0, 100, 1920, 1080))
        img_s80.paste(content, (0, 20))
        img_s80.paste(img.crop((0, 0, 1920, 100)), (0, 0))
        res_s80, _, _ = match_anchors_frame(snap, img_s80, g0)
        self.assertTrue(all(r[2] for r in res_s80))
        self.assertEqual([r[1] for r in res_s80], [50, 280, 510, 740])

        # 3) Горизонтальный сдвиг -8 px (появился скроллбар) — карточки остаются!
        img_h8 = Image.new("RGB", (1920, 1080), (255, 255, 255))
        img_h8.paste(img, (-8, 0))
        res_h8, _, _ = match_anchors_frame(snap, img_h8, g0)
        self.assertTrue(all(r[2] for r in res_h8))
        for _i, tpl, *_rest in snap:
            tpl.last_dx = 0

        # 4) Возврат на вопрос после ухода за экран (box_y=-300) и переключения вкладки.
        dark = Image.new("RGB", (1920, 1080), (30, 32, 38))
        _, g_dark, _ = match_anchors_frame([], dark, None)
        res_back, _, _ = match_anchors_frame([(0, snap[0][1], -300, snap[0][3], False, 0)], img, g_dark)
        self.assertTrue(res_back[0][2])
        self.assertEqual(res_back[0][1], 130)

        # 5) 2560x1440 сдвиг +4 px (раньше попадало в мёртвую зону квантования).
        img2k = self._modern_quiz_screen(2560, 1440)
        s0 = AnchorSpec("1", "B) Second", int(300 / 2560 * 1000), int(130 / 1440 * 1000), int(700 / 2560 * 1000), int(180 / 1440 * 1000))
        b0 = box_to_frame_px(s0, 2560, 1440)
        t_2k, _ = build_template(img2k, b0, 320 / 2560)
        self.assertIsNotNone(t_2k)
        img2k_s4 = Image.new("RGB", (2560, 1440), (255, 255, 255))
        img2k_s4.paste(img2k, (0, 4))
        res_2k, _, _ = match_anchors_frame([(0, t_2k, b0[1], b0[3] - b0[1], True, 0)], img2k_s4, None)
        self.assertTrue(res_2k[0][2])
        self.assertEqual(res_2k[0][1], 134)


class OpenAITests(unittest.TestCase):
    def test_stream_success_and_request_shape(self):
        chunks = ["**1. Б)", " 42**\n", "Кратко: 6 × 7 = 42."]
        events = []
        for i, chunk in enumerate(chunks):
            payload = {"choices": [{"delta": {"content": chunk}, "finish_reason": None}]}
            if i == 0:
                payload["choices"][0]["delta"]["reasoning"] = "thinking..."  # должно игнорироваться
            events.append("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n")
        events.append("data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}]}) + "\n\n")
        events.append("data: [DONE]\n\n")
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            cfg = openai_cfg(srv.base, system_prompt="SYS PROMPT")
            got = "".join(stream_answer(cfg, JPEG, "PROMPT"))
            self.assertEqual(got, "".join(chunks))
            req = srv.requests[0]
            self.assertEqual(req["path"], "/v1/chat/completions")
            self.assertEqual(req["headers"]["authorization"], "Bearer sk-test-abcdef123456")
            self.assertEqual(req["body"]["model"], "mock-vision")
            self.assertTrue(req["body"]["stream"])
            self.assertEqual(req["body"]["messages"][0], {"role": "system", "content": "SYS PROMPT"})
            content = req["body"]["messages"][1]["content"]
            self.assertEqual(content[0], {"type": "text", "text": "PROMPT"})
            self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,"))
        finally:
            srv.close()

    def test_full_endpoint_url_and_non_stream_json_fallback(self):
        srv = MockServer(
            lambda h, p, b: send_json(
                h,
                {
                    "choices": [
                        {
                            "message": {"role": "assistant", "content": [{"type": "text", "text": "Ответ: А"}]},
                            "finish_reason": "stop",
                        }
                    ]
                },
            )
        )
        try:
            cfg = openai_cfg(srv.base, base_url=f"{srv.base}/custom/chat/completions")
            got = "".join(stream_answer(cfg, JPEG, "P"))
            self.assertEqual(got, "Ответ: А")
            self.assertEqual(srv.requests[0]["path"], "/custom/chat/completions")
        finally:
            srv.close()

    def test_http_error_message(self):
        srv = MockServer(
            lambda h, p, b: send_json(h, {"error": {"message": "Invalid API key sk-test-abcdef123456"}}, 401)
        )
        try:
            cfg = openai_cfg(srv.base)
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(cfg, JPEG, "P"))
            msg = str(ctx.exception)
            self.assertIn("401", msg)
            self.assertIn("Invalid API key", msg)
            self.assertNotIn("sk-test-abcdef123456", msg)  # ключ замаскирован
        finally:
            srv.close()

    def test_empty_answer_raises(self):
        events = ["data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "content_filter"}]}) + "\n\n", "data: [DONE]\n\n"]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(openai_cfg(srv.base), JPEG, "P"))
            self.assertIn("content_filter", str(ctx.exception))
        finally:
            srv.close()

    def test_error_inside_stream(self):
        events = ["data: " + json.dumps({"error": {"message": "quota exceeded"}}) + "\n\n"]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(openai_cfg(srv.base), JPEG, "P"))
            self.assertIn("quota exceeded", str(ctx.exception))
        finally:
            srv.close()

    def test_cancel_stops_stream(self):
        events = [
            "data: " + json.dumps({"choices": [{"delta": {"content": f"c{i} "}, "finish_reason": None}]}) + "\n\n"
            for i in range(20)
        ]
        srv = MockServer(lambda h, p, b: send_sse(h, events, delay=0.02))
        try:
            cancel = threading.Event()
            got = []
            for chunk in stream_answer(openai_cfg(srv.base), JPEG, "P", cancel):
                got.append(chunk)
                if len(got) == 2:
                    cancel.set()
            self.assertEqual(len(got), 2)
        finally:
            srv.close()

    def test_reasoning_effort_is_optional(self):
        events = [
            "data: " + json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": None}]}) + "\n\n",
            "data: [DONE]\n\n",
        ]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            cfg = openai_cfg(srv.base, openai_reasoning_effort="low")
            self.assertEqual("".join(stream_answer(cfg, JPEG, "P")), "ok")
            self.assertEqual(srv.requests[0]["body"].get("reasoning_effort"), "low")
        finally:
            srv.close()

    def test_retries_without_temperature_on_400_and_caches(self):
        events = [
            "data: " + json.dumps({"choices": [{"delta": {"content": "ok"}, "finish_reason": None}]}) + "\n\n",
            "data: [DONE]\n\n",
        ]

        def responder(handler, path, body):
            if "temperature" in body:
                send_json(handler, {"error": {"message": "Unsupported parameter: temperature"}}, 400)
            else:
                send_sse(handler, events)

        srv = MockServer(responder)
        try:
            cfg = openai_cfg(srv.base)
            self.assertEqual("".join(stream_answer(cfg, JPEG, "P")), "ok")
            self.assertEqual(len(srv.requests), 2)
            self.assertEqual("".join(stream_answer(cfg, JPEG, "P")), "ok")
            self.assertEqual(len(srv.requests), 3)  # второй вызов сразу без temperature
        finally:
            srv.close()


class GeminiTests(unittest.TestCase):
    def test_stream_success_skips_thoughts(self):
        events = [
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "думаю...", "thought": True}, {"text": "**1. Б)**\n"}]}}]}) + "\n\n",
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "Кратко: верно."}]}, "finishReason": "STOP"}]}) + "\n\n",
        ]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            cfg = gemini_cfg(srv.base)
            got = "".join(stream_answer(cfg, JPEG, "PROMPT"))
            self.assertEqual(got, "**1. Б)**\nКратко: верно.")
            req = srv.requests[0]
            parsed = urlparse(req["path"])
            self.assertEqual(parsed.path, "/v1beta/models/gemini-4-hydrogen:streamGenerateContent")
            self.assertEqual(parse_qs(parsed.query)["alt"], ["sse"])
            self.assertEqual(parse_qs(parsed.query)["key"], ["AIza-test-key-123456"])
            self.assertEqual(req["body"]["systemInstruction"]["parts"][0]["text"], cfg["system_prompt"])
            parts = req["body"]["contents"][0]["parts"]
            self.assertEqual(parts[0]["inlineData"]["mimeType"], "image/jpeg")
            self.assertEqual(parts[1]["text"], "PROMPT")
            self.assertEqual(req["body"]["generationConfig"]["thinkingConfig"], {"thinkingBudget": 0})
        finally:
            srv.close()

    def test_retries_without_thinking_config_on_400(self):
        events = [
            "data: " + json.dumps({"candidates": [{"content": {"parts": [{"text": "быстро"}]}}]}) + "\n\n",
        ]

        def responder(handler, path, body):
            gen = body.get("generationConfig") or {}
            if "thinkingConfig" in gen:
                send_json(handler, {"error": {"code": 400, "message": "Unknown name thinkingConfig"}}, 400)
            else:
                send_sse(handler, events)

        srv = MockServer(responder)
        try:
            cfg = gemini_cfg(srv.base)
            self.assertEqual("".join(stream_answer(cfg, JPEG, "P")), "быстро")
            self.assertEqual(len(srv.requests), 2)
            self.assertNotIn("thinkingConfig", srv.requests[1]["body"]["generationConfig"])
            # Второй запрос к той же модели сразу идёт без thinkingConfig (кэширование 400).
            self.assertEqual("".join(stream_answer(cfg, JPEG, "P")), "быстро")
            self.assertEqual(len(srv.requests), 3)
            self.assertNotIn("thinkingConfig", srv.requests[2]["body"]["generationConfig"])
        finally:
            srv.close()

    def test_models_prefix_stripped_and_blocked(self):
        events = ["data: " + json.dumps({"promptFeedback": {"blockReason": "SAFETY"}}) + "\n\n"]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            cfg = gemini_cfg(srv.base, model="models/gemini-4-carbon")
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(cfg, JPEG, "P"))
            self.assertIn("SAFETY", str(ctx.exception))
            self.assertEqual(urlparse(srv.requests[0]["path"]).path, "/v1beta/models/gemini-4-carbon:streamGenerateContent")
        finally:
            srv.close()

    def test_non_stream_list_fallback(self):
        payload = [
            {"candidates": [{"content": {"parts": [{"text": "Часть 1. "}]}}]},
            {"candidates": [{"content": {"parts": [{"text": "Часть 2."}]}, "finishReason": "STOP"}]},
        ]
        srv = MockServer(lambda h, p, b: send_json(h, payload))
        try:
            got = "".join(stream_answer(gemini_cfg(srv.base), JPEG, "P"))
            self.assertEqual(got, "Часть 1. Часть 2.")
        finally:
            srv.close()

    def test_error_response(self):
        srv = MockServer(lambda h, p, b: send_json(h, {"error": {"code": 400, "message": "API key not valid"}}, 400))
        try:
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(gemini_cfg(srv.base), JPEG, "P"))
            self.assertIn("API key not valid", str(ctx.exception))
            self.assertNotIn("AIza-test-key-123456", str(ctx.exception))
        finally:
            srv.close()


class AnthropicTests(unittest.TestCase):
    def test_stream_success(self):
        events = [
            "event: message_start\ndata: " + json.dumps({"type": "message_start", "message": {"id": "m"}}) + "\n\n",
            "event: content_block_start\ndata: " + json.dumps({"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}) + "\n\n",
            "event: content_block_delta\ndata: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "**1. А)** "}}) + "\n\n",
            "event: content_block_delta\ndata: " + json.dumps({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Верно."}}) + "\n\n",
            "event: message_delta\ndata: " + json.dumps({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}) + "\n\n",
            "event: message_stop\ndata: " + json.dumps({"type": "message_stop"}) + "\n\n",
        ]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            cfg = anthropic_cfg(srv.base)
            got = "".join(stream_answer(cfg, JPEG, "PROMPT"))
            self.assertEqual(got, "**1. А)** Верно.")
            req = srv.requests[0]
            self.assertEqual(req["path"], "/v1/messages")
            self.assertEqual(req["headers"]["x-api-key"], "sk-ant-test-123456")
            self.assertEqual(req["headers"]["anthropic-version"], "2023-06-01")
            self.assertEqual(req["body"]["model"], "claude-sonnet-5-5")
            self.assertEqual(req["body"]["max_tokens"], 8192)
            self.assertEqual(req["body"]["system"], cfg["system_prompt"])
            self.assertTrue(req["body"]["stream"])
            content = req["body"]["messages"][0]["content"]
            self.assertEqual(content[0]["type"], "image")
            self.assertEqual(content[0]["source"]["media_type"], "image/jpeg")
            self.assertEqual(content[1], {"type": "text", "text": "PROMPT"})
        finally:
            srv.close()

    def test_error_event_and_http_error(self):
        events = [
            "event: content_block_delta\ndata: "
            + json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "часть"}})
            + "\n\n",
            "event: error\ndata: " + json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}) + "\n\n",
        ]
        srv = MockServer(lambda h, p, b: send_sse(h, events))
        try:
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(anthropic_cfg(srv.base), JPEG, "P"))
            self.assertIn("Overloaded", str(ctx.exception))
        finally:
            srv.close()

        srv2 = MockServer(lambda h, p, b: send_json(h, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}, 401))
        try:
            with self.assertRaises(AIError) as ctx:
                list(stream_answer(anthropic_cfg(srv2.base), JPEG, "P"))
            self.assertIn("invalid x-api-key", str(ctx.exception))
            self.assertIn("401", str(ctx.exception))
        finally:
            srv2.close()

    def test_non_stream_fallback(self):
        srv = MockServer(
            lambda h, p, b: send_json(
                h, {"content": [{"type": "text", "text": "Ответ Claude"}], "stop_reason": "end_turn"}
            )
        )
        try:
            self.assertEqual("".join(stream_answer(anthropic_cfg(srv.base), JPEG, "P")), "Ответ Claude")
        finally:
            srv.close()


class CommonAITests(unittest.TestCase):
    def test_missing_key(self):
        import os

        old = os.environ.pop("GEMINI_API_KEY", None)
        try:
            cfg = gemini_cfg("http://127.0.0.1:9", api_key="")
            with self.assertRaises(AIError) as ctx:
                stream_answer(cfg, JPEG, "P")
            self.assertIn("GEMINI_API_KEY", str(ctx.exception))
        finally:
            if old is not None:
                os.environ["GEMINI_API_KEY"] = old

    def test_connection_error_is_friendly(self):
        cfg = openai_cfg("http://127.0.0.1:9")
        with self.assertRaises(AIError) as ctx:
            list(stream_answer(cfg, JPEG, "P"))
        self.assertIn("Не удалось подключиться", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
