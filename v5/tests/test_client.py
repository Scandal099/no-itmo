"""Тесты клиента NO ITMO v5 + генерация реальных PNG-скриншотов обеих тем (Void и Invert) для визуальной проверки."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

V4_CLIENT = Path(__file__).resolve().parent.parent / "client"
sys.path.insert(0, str(V4_CLIENT))

from PIL import Image, ImageChops, ImageDraw  # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets  # noqa: E402

import src.config as cfg_mod  # noqa: E402
from src.anchors import AnchorSpec, AnchoredAnswersManager, AnswerBadgeWidget, TargetMarkerWidget, box_to_frame_px, build_template, match_anchors_frame, parse_anchors  # noqa: E402
from src.audio_capture import AudioRecorder, compute_spectrum_bands, mix_streams_to_wav  # noqa: E402
from src.config import DEFAULTS, normalize_config  # noqa: E402
from src.markdown_render import is_in_thinking_phase, render_answer_html, split_option_and_text  # noqa: E402
from src.overlay_window import OverlayWindow  # noqa: E402
from src.pixel_fx import PIXEL_GLYPHS, UI_GLYPHS, scramble_answer_lines, scramble_text, scramble_trailing_text  # noqa: E402
from src.prompts import build_system_prompt  # noqa: E402
from src.settings_dialog import SettingsDialog  # noqa: E402
from src.snip_overlay import SnipOverlay  # noqa: E402
from src.theme import build_global_qss, load_bundled_fonts  # noqa: E402
from src.winapi import WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR, get_window_capture_affinity  # noqa: E402

SHOTS_DIR = Path(__file__).resolve().parent / "screenshots"
SHOTS_DIR.mkdir(exist_ok=True)


class ClientCoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp_dir = tempfile.TemporaryDirectory()
        cls._orig_cfg_path = cfg_mod.CONFIG_PATH
        cls._orig_pers_path = cfg_mod.PERSISTENT_CONFIG_PATH
        cfg_mod.CONFIG_PATH = Path(cls._tmp_dir.name) / "test_noitmo_config.json"
        cfg_mod.PERSISTENT_CONFIG_PATH = Path(cls._tmp_dir.name) / "pers_noitmo_config.json"
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        load_bundled_fonts()
        cls._app.setStyleSheet(build_global_qss("dark"))

    @classmethod
    def tearDownClass(cls) -> None:
        cfg_mod.CONFIG_PATH = cls._orig_cfg_path
        cfg_mod.PERSISTENT_CONFIG_PATH = cls._orig_pers_path
        cls._tmp_dir.cleanup()

    def test_think_and_anchors_strip_and_parse(self) -> None:
        raw = (
            "<<<THINK>>>\n2^6 = 64, вариант Б подходит.\n<<<END_THINK>>>\n\n"
            "**Ответы:**\n1. Б) 64\n2. А) O(log N)\n\n"
            '<<<ANCHORS>>>\n[{"n":"1","answer":"Б) 64","x":120,"y":200,"w":500,"h":120}]\n<<<END_ANCHORS>>>\n\n'
            "**Пояснения:**\n1. Возводим 2 в 6-ю степень: 2⁶ = 64.\n"
        )
        self.assertTrue(is_in_thinking_phase("<<<THINK>>>\nсчитаю..."))
        self.assertFalse(is_in_thinking_phase(raw))
        clean, anchors = parse_anchors(raw)
        self.assertNotIn("THINK", clean)
        self.assertNotIn("ANCHORS", clean)
        self.assertIn("1. Б) 64", clean)
        self.assertEqual(anchors, [AnchorSpec("1", "64", 120, 200, 500, 120, option="Б")])

        # Проверка извлечения номера/буквы ответа без ложных срабатываний на формулах и числах
        self.assertEqual(split_option_and_text("Ответ 2) O(n log n)"), ("2", "O(n log n)"))
        self.assertEqual(split_option_and_text("Ответ 1, 4) Первый; Четвёртый"), ("1, 4", "Первый; Четвёртый"))
        self.assertEqual(split_option_and_text("Б) 64"), ("Б", "64"))
        self.assertEqual(split_option_and_text("9"), ("", "9"))
        self.assertEqual(split_option_and_text("3.14"), ("", "3.14"))
        self.assertEqual(split_option_and_text("O(n log n)"), ("", "O(n log n)"))
        self.assertEqual(split_option_and_text("(x + 1)²"), ("", "(x + 1)²"))

        # Проверка, что на плавающем бейдже в чипе слева показан НОМЕР ОТВЕТА (а не номер вопроса!),
        # а для открытого ответа без вариантов чип скрыт
        b_opt = AnswerBadgeWidget(AnchorSpec("5", "O(n log n)", 100, 100, 300, 70, option="2"))
        self.assertEqual(b_opt._num.text(), "2")
        self.assertEqual(b_opt._text.text(), "O(n log n)")
        self.assertFalse(b_opt._num.isHidden())
        b_opt.deleteLater()

        b_open = AnswerBadgeWidget(AnchorSpec("5", "42", 100, 100, 300, 70, option=""))
        self.assertTrue(b_open._num.isHidden())
        self.assertEqual(b_open._text.text(), "42")
        b_open.deleteLater()

        for tname in ("dark", "light"):
            html_out = render_answer_html(raw, theme_name=tname)
            self.assertIn("ОТВЕТЫ", html_out)
            self.assertIn("№1", html_out)
            self.assertIn("→", html_out)
            self.assertIn("ПОЯСНЕНИЯ", html_out)
            self.assertIn("2⁶ = 64", html_out)

    def test_theme_config_normalization(self) -> None:
        c_dark = normalize_config({"ui": {"theme": "dark"}})
        c_light = normalize_config({"ui": {"theme": "light"}})
        c_bad = normalize_config({"ui": {"theme": "neon"}, "server_url": "https://api.noitmo.app"})
        c_old_tech = normalize_config({"server_url": "https://no-itmo-scandal099.waw0.amvera.tech"})
        self.assertEqual(c_dark["ui"]["theme"], "dark")
        self.assertEqual(c_light["ui"]["theme"], "light")
        self.assertEqual(c_bad["ui"]["theme"], "dark")
        self.assertEqual(c_bad["server_url"], "https://no-itmo-scandal099.waw0.amvera.dev")
        self.assertEqual(c_old_tech["server_url"], "https://no-itmo-scandal099.waw0.amvera.dev")
        from src.api_client import _amvera_fallback_url
        self.assertEqual(
            _amvera_fallback_url("https://no-itmo-scandal099.waw0.amvera.dev/v1/me"),
            "https://no-itmo-scandal099.waw0.amvera.tech/v1/me",
        )
        self.assertEqual(
            _amvera_fallback_url("https://no-itmo-scandal099.waw0.amvera.tech/v1/me"),
            "https://no-itmo-scandal099.waw0.amvera.dev/v1/me",
        )

    def test_system_prompt_has_gost_verification(self) -> None:
        for subject in ("auto", "drawing", "humanities"):
            prompt = build_system_prompt(subject, use_scratchpad=True)
            self.assertIn("ГОСТ-СВЕРКА", prompt)
            self.assertIn("ГОСТ 2.105", prompt)
            self.assertIn("ГОСТ 8.417", prompt)
        for subject in ("math", "code", "english"):
            prompt = build_system_prompt(subject, use_scratchpad=True)
            self.assertNotIn("ГОСТ-СВЕРКА", prompt)
        p_draw_audio = build_system_prompt("drawing", has_audio=True)
        self.assertIn("ЕСКД", p_draw_audio)
        self.assertIn("ПРАВИЛА ДЛЯ АУДИОЗАДАНИЙ", p_draw_audio)

    def test_capture_exclusion_default_and_all_windows(self) -> None:
        cfg = normalize_config({})
        self.assertTrue(cfg["ui"]["exclude_from_capture"])
        if sys.platform != "win32":
            self.skipTest("Win32 capture exclusion")

        win = OverlayWindow(cfg)
        dlg = SettingsDialog(cfg)
        badge = AnswerBadgeWidget(AnchorSpec("1", "Б) 42", 100, 100, 300, 100))
        marker = TargetMarkerWidget(AnchorSpec("1", "Ошибка Ø12", 200, 200, 120, 90, kind="marker"))
        snip = SnipOverlay(exclude_from_capture=True)
        widgets = [win, dlg, badge, marker, snip]
        try:
            for w in widgets:
                w.show()
            self._app.processEvents()
            for w in widgets:
                affinity = get_window_capture_affinity(int(w.winId()))
                self.assertIn(
                    affinity,
                    (WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR),
                    f"{type(w).__name__} is visible in screen capture (affinity={hex(affinity)})",
                )
        finally:
            for w in widgets:
                w.hide()
                w.deleteLater()
            self._app.processEvents()

    def test_v4_anchor_tracking_robustness(self) -> None:
        img = Image.new("RGB", (1920, 1080), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.rectangle((0, 0, 1920, 100), fill=(32, 33, 36))
        d.text((320, 150), "Question 1: Find integral of x^2 dx from 0 to 3", fill=(20, 24, 31))
        d.text((345, 200), "A) 3   B) 9   C) 27", fill=(40, 45, 55))
        spec = AnchorSpec("1", "Б) 9", 150, 130, 400, 120)
        box = box_to_frame_px(spec, 1920, 1080)
        tpl = build_template(img, box, 320 / 1920)
        self.assertIsNotNone(tpl)
        snap = [(0, tpl, box[1], box[3] - box[1], True, 0)]
        res0, g0, _ = match_anchors_frame(snap, img, None)
        self.assertTrue(res0[0][2])

        hovered = img.copy()
        dh = ImageDraw.Draw(hovered)
        dh.rectangle((340, 195, 600, 220), fill=(195, 215, 250))
        dh.text((345, 200), "A) 3   B) 9   C) 27", fill=(15, 40, 120))
        res_h, _, _ = match_anchors_frame(snap, hovered, g0)
        self.assertTrue(res_h[0][2])

    def test_render_visual_ui_screenshots_both_themes(self) -> None:
        """Рендерим все состояния для Чёрной темы (Void) и Белой инверсии (Invert) для визуального QA."""
        sample_answer = (
            "**Ответы:**\n"
            "1. Ответ 2) O(n log n) в худшем\n"
            "2. 9\n"
            "3. Ответ 3) Сортировка слиянием\n\n"
            "**Пояснения:**\n"
            "1. Merge Sort гарантирует `O(n log n)` даже на отсортированном в обратном порядке массиве.\n"
            "2. Определённый интеграл ∫₀³ x² dx = [x³/3]₀³ = 27/3 = 9.\n"
            "```python\n"
            "def merge_sort(a):\n"
            "    if len(a) <= 1: return a\n"
            "    m = len(a) // 2\n"
            "    return merge(merge_sort(a[:m]), merge_sort(a[m:]))\n"
            "```\n"
            "3. Сортировка слиянием стабильна и сохраняет порядок равных элементов."
        )
        lic_demo = {
            "license_key": "SL-DEMO-7742-PRO",
            "tg_username": "scandal099",
            "plan": "pro",
            "plan_title": "Pro Ultra · 500 решений (30 дн.)",
            "credits_left": 440,
            "pro_credits_left": 45,
            "ultra_credits_left": 15,
            "expires_at": 1800000000,
            "devices_used": 1,
            "max_devices": 2,
        }

        expected_files: list[str] = []
        for theme_name in ("dark", "light"):
            cfg = normalize_config(
                {
                    **DEFAULTS,
                    "connection_mode": "server",
                    "server_url": "https://api.noitmo.app",
                    "license_key": "SL-DEMO-7742-PRO",
                    "solve_mode": "balanced",
                    "ui": {**DEFAULTS["ui"], "collapsed": True, "theme": theme_name},
                }
            )
            win = OverlayWindow(cfg)
            win._on_profile_loaded(lic_demo)
            win.show()
            win.finish_entrance_animation()
            self._app.processEvents()
            f_pill = f"{theme_name}_01_pill.png"
            win.grab().save(str(SHOTS_DIR / f_pill))
            expected_files.append(f_pill)

            # Развёрнутое окно + проверка живой анимации (кадр t=0 и t=1.6 реально отличаются)
            win.toggle_collapse()
            win._last_answer = sample_answer
            win._last_model = "google/gemini-4-hydrogen"
            win._last_elapsed = 2.14
            win.telemetry.set_state(elapsed=2.14, phase=0.5, active=False, mode="balanced")
            win.viewer.setHtml(render_answer_html(sample_answer, theme_name))
            win.chips_row.show()
            win._set_status("Готово · 2.1с · 3 карт. · Hydrogen", "done")
            win.finish_entrance_animation()
            win._bg_anim.step(0.6)
            win.update()
            self._app.processEvents()
            f_ws = f"{theme_name}_02_workspace.png"
            ws_path = SHOTS_DIR / f_ws
            win.grab().save(str(ws_path))
            expected_files.append(f_ws)

            # Проверяем, что фон действительно анимируется между кадрами
            img_t0 = Image.open(ws_path).convert("RGB")
            for _ in range(18):
                win._bg_anim.step(0.08, working=True)
            win.update()
            self._app.processEvents()
            f_ws_t1 = SHOTS_DIR / f"{theme_name}_02_workspace_anim.png"
            win.grab().save(str(f_ws_t1))
            img_t1 = Image.open(f_ws_t1).convert("RGB")
            self.assertIsNotNone(ImageChops.difference(img_t0, img_t1).getbbox(), f"animation static for {theme_name}")
            f_ws_t1.unlink(missing_ok=True)

            # Проверка живого переключения темы
            if theme_name == "dark":
                win.toggle_theme()
                self.assertEqual(win._theme_name, "light")
                win.finish_entrance_animation()
                win.toggle_theme()
                self.assertEqual(win._theme_name, "dark")
                win.finish_entrance_animation()

            # Плавающий бейдж ответа (в чипе слева — номер варианта ответа «2», а не номер задания!)
            badge = AnswerBadgeWidget(
                AnchorSpec("1", "O(n log n) в худшем", 100, 100, 300, 70, option="2"),
                theme_name=theme_name,
            )
            badge.show()
            badge.finish_entrance_animation()
            self._app.processEvents()
            f_badge = f"{theme_name}_03_badge.png"
            badge.grab().save(str(SHOTS_DIR / f_badge))
            badge.close()
            expected_files.append(f_badge)

            # Диалог настроек: чистая карточка аккаунта в обеих темах + вкладка Дизайн и хоткеи
            dlg = SettingsDialog(cfg, lic_demo)
            if theme_name == "light":
                dlg.show()
                dlg.finish_entrance_animation()
                self._app.processEvents()
                dlg.grab().save(str(SHOTS_DIR / "light_04_settings_account.png"))
                dlg.tabs.setCurrentIndex(2)  # Дизайн и хоткеи
                self._app.processEvents()
            else:
                dlg.show()
                dlg.finish_entrance_animation()
                self._app.processEvents()
            f_dlg = f"{theme_name}_04_settings.png"
            dlg.grab().save(str(SHOTS_DIR / f_dlg))
            dlg.close()
            expected_files.append(f_dlg)

            win.hide()
            win.deleteLater()
            self._app.processEvents()

        for fname in expected_files:
            path = SHOTS_DIR / fname
            self.assertTrue(path.exists() and path.stat().st_size > 1000, f"missing {fname}")

    def test_pixel_entrance_and_text_scramble_fx(self) -> None:
        """Проверка случайного пиксельного появления (alpha=0 в случайных ячейках) и перебора знаков -> буква."""
        # 1. Логика перебора символов
        s0 = scramble_text("NO ITMO", 0.05, tick=1, seed=42, glyph_pool=PIXEL_GLYPHS)
        s1 = scramble_text("NO ITMO", 0.05, tick=2, seed=42, glyph_pool=PIXEL_GLYPHS)
        s_mid = scramble_text("NO ITMO", 0.62, tick=5, seed=42, glyph_pool=PIXEL_GLYPHS)
        s_done = scramble_text("NO ITMO", 1.0, tick=9, seed=42, glyph_pool=PIXEL_GLYPHS)
        self.assertEqual(len(s0), len("NO ITMO"))
        self.assertEqual(s0[2], " ")
        self.assertNotEqual(s0, "NO ITMO")
        self.assertNotEqual(s0, s1)
        self.assertNotEqual(s_mid, "NO ITMO")
        self.assertEqual(s_done, "NO ITMO")
        for ch in s0:
            self.assertTrue(ch == " " or ch in PIXEL_GLYPHS)

        # 2. Перебор хвоста при стриминге + сохранение структуры блока ответов
        tail = scramble_trailing_text("1. Б) Сортировка слиянием", tick=3, tail_chars=5, glyph_pool=UI_GLYPHS)
        self.assertNotEqual(tail, "1. Б) Сортировка слиянием")
        self.assertTrue(tail.startswith("1. Б) Сортировка "))

        sample_answer = (
            "**Ответы:**\n"
            "1. Б) O(n log n) в худшем\n"
            "2. 42\n\n"
            "**Пояснения:**\n"
            "1. Merge Sort гарантирует `O(n log n)` на любых данных.\n"
        )
        scr_ans = scramble_answer_lines(sample_answer, 0.45, tick=4, glyph_pool=UI_GLYPHS)
        self.assertIn("**Ответы:**", scr_ans)
        self.assertIn("**Пояснения:**", scr_ans)
        self.assertNotEqual(scr_ans, sample_answer)
        self.assertEqual(scramble_answer_lines(sample_answer, 1.0, tick=9), sample_answer)

        # 3. Реальные PNG-кадры анимации появления в тёмной и светлой теме + бейдж + настройки
        cfg = normalize_config(
            {
                **DEFAULTS,
                "connection_mode": "server",
                "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
                "license_key": "NOITMO-TEST-0001",
                "solve_mode": "balanced",
                "ui": {**DEFAULTS["ui"], "collapsed": False, "theme": "dark"},
            }
        )
        win = OverlayWindow(cfg)
        win._last_answer = sample_answer
        win._last_rendered_clean = sample_answer
        win.viewer.setHtml(render_answer_html(sample_answer, "dark"))
        win.chips_row.show()
        win._set_status("Готово · 2.2с · Hydrogen", "done")
        win.show()

        # Кадр 1: 32% случайных пикселей — проверяем, что есть и прозрачные (alpha=0), и видимые пиксели во всех 4 четвертях
        win.play_entrance_animation(mode="materialize", scramble_answer=True)
        win.set_entrance_progress(0.32, tick=3)
        self._app.processEvents()
        self.assertNotEqual(win.brand_lbl.text(), "NO ITMO")
        self.assertNotEqual(win.credit_lbl.text(), "maked by scandal099")
        shot_32 = SHOTS_DIR / "anim_01_dark_materialize_32.png"
        pm32 = win.grab()
        pm32.save(str(shot_32))
        qimg = pm32.toImage()
        w, h = qimg.width(), qimg.height()
        for qx, qy in ((0, 0), (w // 2, 0), (0, h // 2), (w // 2, h // 2)):
            alphas = [
                qimg.pixelColor(x, y).alpha()
                for x in range(qx + 8, qx + w // 2 - 8, 12)
                for y in range(qy + 8, qy + h // 2 - 8, 12)
            ]
            self.assertTrue(any(a == 0 for a in alphas), f"no transparent cells in quadrant {(qx, qy)}")
            self.assertTrue(any(a > 200 for a in alphas), f"no visible cells in quadrant {(qx, qy)}")

        # Кадр 2: 68% — большинство пикселей проявилось, буквы дощёлкиваются из знаков
        win.set_entrance_progress(0.68, tick=8)
        self._app.processEvents()
        shot_68 = SHOTS_DIR / "anim_02_dark_decode_68.png"
        win.grab().save(str(shot_68))

        # Завершение: 100% — точный финальный текст, оверлей скрыт
        win.finish_entrance_animation()
        self._app.processEvents()
        self.assertEqual(win.brand_lbl.text(), "NO ITMO")
        self.assertEqual(win.credit_lbl.text(), "maked by scandal099")
        self.assertFalse(win._dissolve.isVisible())

        # Кадр 3: смена темы Чёрная -> Белая в случайном порядке пикселей (46%)
        win.toggle_theme()
        win.set_entrance_progress(0.46, tick=6)
        self._app.processEvents()
        shot_swap = SHOTS_DIR / "anim_03_light_swap_46.png"
        win.grab().save(str(shot_swap))
        win.finish_entrance_animation()

        # Кадр 4: плавающий бейдж ответа на 45% появления
        badge = AnswerBadgeWidget(AnchorSpec("1", "Б) O(n log n) в худшем", 100, 100, 300, 100), theme_name="dark")
        badge.show()
        badge.set_entrance_progress(0.45, tick=5)
        self._app.processEvents()
        self.assertNotEqual(badge._text.text(), "O(n log n) в худшем")
        shot_badge = SHOTS_DIR / "anim_04_badge_45.png"
        badge.grab().save(str(shot_badge))
        badge.finish_entrance_animation()
        self.assertEqual(badge._num.text(), "Б")
        self.assertEqual(badge._text.text(), "O(n log n) в худшем")
        badge.close()

        # Кадр 5: диалог настроек на 42% материализации
        dlg = SettingsDialog(cfg)
        dlg.show()
        dlg.set_entrance_progress(0.42, tick=5)
        self._app.processEvents()
        shot_dlg = SHOTS_DIR / "anim_05_settings_42.png"
        dlg.grab().save(str(shot_dlg))
        dlg.finish_entrance_animation()
        dlg.close()

        win.hide()
        win.deleteLater()
        self._app.processEvents()

        for p in (shot_32, shot_68, shot_swap, shot_badge, shot_dlg):
            self.assertTrue(p.exists() and p.stat().st_size > 1000, f"missing {p.name}")

    def test_badge_close_button_and_window_drag_resize_no_reopen(self) -> None:
        """Проверка: ✕ на бейдже убирает карточку, hide не переоткрывается от auto, края ловят 8-сторонний ресайз."""
        # 1. Закрытие конкретной плавающей карточки ответа по кнопке ✕
        mgr = AnchoredAnswersManager(enabled=True, exclude_from_capture=False, theme_name="dark")
        img = Image.new("RGB", (800, 600), (255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((80, 100), "Question 1: 2 + 2 = ?", fill=(0, 0, 0))
        d.text((80, 320), "Question 2: 3 + 3 = ?", fill=(0, 0, 0))
        specs = [
            AnchorSpec("1", "А) 4", 80, 120, 400, 120),
            AnchorSpec("2", "Б) 6", 80, 500, 400, 120),
        ]
        added = mgr.merge_anchors(specs, img, (0, 0, 800, 600))
        self.assertEqual(added, 2)
        self.assertEqual(len(mgr.items), 2)
        first_badge = mgr.items[0].widget
        first_badge._close_btn.click()
        self._app.processEvents()
        self.assertEqual(len(mgr.items), 1)
        self.assertEqual(mgr.items[0].spec.number, "2")
        mgr.clear()

        # 2. Скрытие окна останавливает авто-таймер и не даёт авто-режиму переоткрывать окно
        cfg = normalize_config({**DEFAULTS, "license_key": "SL-AUTO-0001", "auto_enabled": True, "ui": {**DEFAULTS["ui"], "collapsed": False}})
        win = OverlayWindow(cfg)
        win.show()
        win.finish_entrance_animation()
        win._auto_timer.start()
        win.hide_to_tray()
        self.assertFalse(win.isVisible())
        self.assertFalse(win._auto_timer.isActive())
        win._on_auto_probe(img, img, (0, 0, 800, 600))
        self.assertFalse(win.isVisible())

        # 3. 8-стороннее определение краёв и углов для ресайза
        win.show()
        win.finish_entrance_animation()
        w, h = float(win.width()), float(win.height())
        self.assertEqual(
            win._resize_edges_at(QtCore.QPointF(w - 2, h - 2)),
            QtCore.Qt.Edge.RightEdge | QtCore.Qt.Edge.BottomEdge,
        )
        self.assertEqual(win._resize_edges_at(QtCore.QPointF(2, h / 2)), QtCore.Qt.Edge.LeftEdge)
        self.assertEqual(win._resize_edges_at(QtCore.QPointF(w / 2, h - 2)), QtCore.Qt.Edge.BottomEdge)
        self.assertEqual(win._resize_edges_at(QtCore.QPointF(w / 2, h / 2)), QtCore.Qt.Edge(0))

        win.hide()
        win.deleteLater()
        self._app.processEvents()

    def test_byok_gate_lock_unlock_and_screenshots(self) -> None:
        """Проверка: при BYOK_UI_ENABLED=False вкладка «Свой API» полностью скрыта, а при включении флага BYOK-гейт работает."""
        from src import settings_dialog as sd_mod
        from src.api_client import APIError, clear_byok_cache, verify_byok_access

        clear_byok_cache()
        cfg = normalize_config({**DEFAULTS, "server_url": "https://api.noitmo.app", "license_key": "SL-STD-0001"})
        # Без ключа / без allow_byok — клиент блокирует прямой режим
        with self.assertRaises(APIError):
            verify_byok_access({**cfg, "license_key": ""})

        std_lic = {
            "license_key": "SL-STD-0001",
            "plan": "starter",
            "plan_title": "Старт · 100 решений (30 дн.)",
            "credits_left": 90,
            "pro_credits_left": 10,
            "expires_at": 1800000000.0,
            "max_devices": 2,
            "devices_used": 1,
            "allow_byok": False,
            "pro_tier": "hydrogen",
            "is_lifetime": False,
        }

        # 0. По умолчанию BYOK_UI_ENABLED=False — вкладка «Аккаунт» без переключателя «Свой API»
        self.assertFalse(sd_mod.BYOK_UI_ENABLED)
        dlg_hidden = SettingsDialog(
            normalize_config({**cfg, "connection_mode": "direct"}),
            license_info=std_lic,
        )
        dlg_hidden.show()
        dlg_hidden.finish_entrance_animation()
        self._app.processEvents()
        self.assertEqual(dlg_hidden.tabs.tabText(0), "Аккаунт")
        self.assertFalse(dlg_hidden.mode_row_widget.isVisible())
        self.assertFalse(dlg_hidden.rb_direct.isVisible())
        self.assertEqual(dlg_hidden.mode_stack.currentIndex(), 0)
        saved_hidden: list[dict] = []
        dlg_hidden.settings_saved.connect(lambda c, _l: saved_hidden.append(c))
        shot_clean_dark = SHOTS_DIR / "dark_05_account_no_byok.png"
        dlg_hidden.grab().save(str(shot_clean_dark))
        dlg_hidden._on_save()
        self.assertEqual(len(saved_hidden), 1)
        self.assertEqual(saved_hidden[0]["connection_mode"], "server")
        dlg_hidden.close()

        dlg_hidden_l = SettingsDialog(
            normalize_config({**cfg, "ui": {**cfg["ui"], "theme": "light"}}),
            license_info=std_lic,
        )
        dlg_hidden_l.show()
        dlg_hidden_l.finish_entrance_animation()
        self._app.processEvents()
        shot_clean_light = SHOTS_DIR / "light_05_account_no_byok.png"
        dlg_hidden_l.grab().save(str(shot_clean_light))
        dlg_hidden_l.close()
        self.assertTrue(shot_clean_dark.exists() and shot_clean_dark.stat().st_size > 1000)
        self.assertTrue(shot_clean_light.exists() and shot_clean_light.stat().st_size > 1000)

        # 1-2. Проверка, что при возврате флага BYOK_UI_ENABLED=True вся логика lock/unlock сохранена
        orig_flag = sd_mod.BYOK_UI_ENABLED
        sd_mod.BYOK_UI_ENABLED = True
        try:
            dlg_locked = SettingsDialog(cfg, license_info=std_lic)
            dlg_locked.rb_direct.setChecked(True)
            dlg_locked.show()
            dlg_locked.finish_entrance_animation()
            self._app.processEvents()
            self.assertTrue(dlg_locked.byok_lock_box.isVisible())
            self.assertFalse(dlg_locked.byok_tools_box.isVisible())
            self.assertFalse(dlg_locked.direct_form_box.isEnabled())
            dlg_locked._on_save()
            self.assertIn("Свой API", dlg_locked.error_lbl.text())
            shot_lock = SHOTS_DIR / "dark_05_byok_locked.png"
            dlg_locked.grab().save(str(shot_lock))
            dlg_locked.close()

            byok_lic = {
                "license_key": "SL-BYOK-9999",
                "plan": "byok",
                "plan_title": "Свой API · Навсегда",
                "credits_left": 15,
                "pro_credits_left": 3,
                "expires_at": 4950000000.0,
                "max_devices": 2,
                "devices_used": 1,
                "allow_byok": True,
                "pro_tier": "hydrogen",
                "is_lifetime": True,
            }
            cfg_byok = normalize_config({**cfg, "license_key": "SL-BYOK-9999", "ui": {**cfg["ui"], "theme": "light"}})
            dlg_open = SettingsDialog(cfg_byok, license_info=byok_lic)
            dlg_open.rb_direct.setChecked(True)
            dlg_open._apply_free_gemini_preset()
            dlg_open.show()
            dlg_open.finish_entrance_animation()
            self._app.processEvents()
            self.assertFalse(dlg_open.byok_lock_box.isVisible())
            self.assertTrue(dlg_open.byok_tools_box.isVisible())
            self.assertTrue(dlg_open.direct_form_box.isEnabled())
            self.assertEqual(dlg_open.prov_combo.currentData(), "gemini")
            self.assertEqual(dlg_open.model_bal_edit.text(), "gemini-helium")
            self.assertTrue(dlg_open.chk_rf_host.isChecked())
            shot_open = SHOTS_DIR / "light_05_byok_unlocked.png"
            dlg_open.grab().save(str(shot_open))
            dlg_open.close()

            self.assertTrue(shot_lock.exists() and shot_lock.stat().st_size > 1000)
            self.assertTrue(shot_open.exists() and shot_open.stat().st_size > 1000)
        finally:
            sd_mod.BYOK_UI_ENABLED = orig_flag

    def test_light_theme_no_stretch_mouse_hotkeys_auto_countdown_history_and_guide(self) -> None:
        """Проверка: белая тема не растягивает окно, хоткеи биндятся по клику (в т.ч. мышь), таймер авто, история и гайд."""
        from PySide6 import QtCore, QtGui
        from src.hotkeys import MOUSE_MIDDLE, MOUSE_RIGHT, MOUSE_X1, MOUSE_X2, build_bindings, parse_hotkey

        # 1. Парсинг хоткеев мыши и клавиатуры + версия v4.0.x
        from src.config import APP_VERSION
        self.assertTrue(APP_VERSION.startswith("5.0."))
        self.assertEqual(parse_hotkey("Mouse4"), (0, MOUSE_X1))
        self.assertEqual(parse_hotkey("Alt+Mouse5"), (1, MOUSE_X2))
        self.assertEqual(parse_hotkey("Ctrl+MouseMid"), (2, MOUSE_MIDDLE))
        self.assertEqual(parse_hotkey("Alt+RMB"), (1, MOUSE_RIGHT))
        with self.assertRaises(ValueError):
            parse_hotkey("RMB")  # голая ПКМ запрещена
        binds, errs = build_bindings({"solve": "Mouse4", "snip": "Alt+MouseMid", "quit": "Ctrl+Shift+Q"})
        self.assertEqual(errs, [])
        self.assertEqual(len(binds), 3)
        self.assertTrue(binds[0].is_mouse and binds[1].is_mouse and not binds[2].is_mouse)

        # 2. Переключение Чёрная -> Белая в SettingsDialog НЕ растягивает окно (исправлен баг 668px -> 1779px!)
        cfg = normalize_config({"license_key": "SL-AUTH-0001", "ui": {"collapsed": False, "theme": "dark", "w": 624, "h": 556}})
        win = OverlayWindow(cfg)
        win.show()
        self._app.processEvents()
        w_before = win.size()
        win.toggle_theme()
        self._app.processEvents()
        self.assertEqual(win.size(), w_before)
        win.toggle_theme()
        self._app.processEvents()
        self.assertEqual(win.size(), w_before)

        # Проверка отсутствия курсора-ладони и стрелок ресайза
        win._update_edge_cursor(QtCore.QPointF(2, 2))
        self.assertEqual(win.cursor().shape(), QtCore.Qt.CursorShape.ArrowCursor)
        win._update_edge_cursor(QtCore.QPointF(200, 12))
        self.assertEqual(win.cursor().shape(), QtCore.Qt.CursorShape.ArrowCursor)

        # 3. Авто-режим: обратный отсчёт секунд на кнопке и в статусе
        win.cfg["auto_mode"] = "timer"
        win.cfg["auto_interval"] = 5.0
        win.toggle_auto()
        self._app.processEvents()
        self.assertIn("с", win.auto_btn.text())
        self.assertIn("скрин через", win.status_lbl.text().lower())
        win.toggle_auto()
        self.assertEqual(win.auto_btn.text(), "Авто")

        # 4. История прошлых ответов (список + переключение)
        win._push_history("**Ответы:**\n1. А) Первый ответ")
        win._push_history("**Ответы:**\n1. Б) Второй ответ")
        self.assertEqual(len(win._history), 2)
        self.assertIn("(2)", win.history_btn.text())
        win._select_history_index(0)
        self.assertIn("Первый ответ", win._last_answer)

        # 5. SettingsDialog: белая тема без растягивания + click-to-bind (мышь/клава) + рабочий гайд Gemini
        byok_lic = {
            "license_key": "NOITMO-TEST-0001",
            "tg_username": "scandal099",
            "plan": "byok",
            "plan_title": "Свой API · Навсегда",
            "credits_left": 15,
            "pro_credits_left": 3,
            "ultra_credits_left": 10,
            "expires_at": 4950000000.0,
            "max_devices": 2,
            "devices_used": 1,
            "allow_byok": True,
            "pro_tier": "argon",
            "is_lifetime": True,
        }
        dlg = SettingsDialog({**cfg, "license_key": "NOITMO-TEST-0001"}, license_info=byok_lic, parent=win)
        dlg.show()
        dlg.tabs.setCurrentIndex(2)
        self._app.processEvents()
        sz_dark = dlg.size()
        dlg._apply_dialog_theme("light")
        for step in range(1, 9):
            dlg.set_entrance_progress(step / 9.0, tick=step)
            self._app.processEvents()
            self.assertLessEqual(abs(dlg.width() - sz_dark.width()), 4, f"Dialog stretched: {sz_dark} -> {dlg.size()}")
        dlg.finish_entrance_animation()
        self._app.processEvents()
        dlg.grab().save(str(SHOTS_DIR / "light_06_hotkeys_tab.png"))

        # Интерактивный бинд: нажал «Решить экран» -> нажал Mouse4 -> забиндилось Mouse4!
        dlg._start_hotkey_record("solve")
        self.assertEqual(dlg._recording_action, "solve")
        me = QtGui.QMouseEvent(
            QtCore.QEvent.Type.MouseButtonPress,
            QtCore.QPointF(10, 10),
            QtCore.QPointF(10, 10),
            QtCore.Qt.MouseButton.BackButton,
            QtCore.Qt.MouseButton.BackButton,
            QtCore.Qt.KeyboardModifier.NoModifier,
        )
        dlg.eventFilter(dlg._hk_edits["solve"], me)
        self.assertIsNone(dlg._recording_action)
        self.assertEqual(dlg._hk_edits["solve"].text(), "Mouse4")

        # Вкладка «Захват и точность» (настройки авто-режима): проверяем контраст цифр QDoubleSpinBox в обеих темах
        dlg.tabs.setCurrentIndex(1)
        self._app.processEvents()
        dlg.grab().save(str(SHOTS_DIR / "light_07_capture_auto_tab.png"))
        img_l = dlg.auto_cooldown_spin.grab().toImage()
        px_l = [img_l.pixelColor(x, y).lightness() for x in range(4, max(6, img_l.width() - 24), 2) for y in range(4, max(6, img_l.height() - 4), 2)]
        self.assertGreater(max(px_l) - min(px_l), 150, f"Low contrast in light QDoubleSpinBox: {min(px_l)}..{max(px_l)}")
        self.assertGreater(sum(px_l) / len(px_l), 180)  # светлый фон + тёмные цифры

        dlg._apply_dialog_theme("dark")
        dlg.finish_entrance_animation()
        self._app.processEvents()
        dlg.grab().save(str(SHOTS_DIR / "dark_07_capture_auto_tab.png"))
        img_d = dlg.auto_cooldown_spin.grab().toImage()
        px_d = [img_d.pixelColor(x, y).lightness() for x in range(4, max(6, img_d.width() - 24), 2) for y in range(4, max(6, img_d.height() - 4), 2)]
        self.assertGreater(max(px_d) - min(px_d), 150, f"Low contrast in dark QDoubleSpinBox: {min(px_d)}..{max(px_d)}")
        self.assertLess(sum(px_d) / len(px_d), 60)  # тёмный фон + белые цифры (не белый на белом!)

        # Кнопка «Гайд: РФ-хост без VPN + 0 ₽ Gemini» открывается как безрамочный 1-bit диалог без полоски Windows
        guide_dlg = dlg._build_gemini_guide_dialog()
        self.assertTrue(bool(guide_dlg.windowFlags() & QtCore.Qt.WindowType.FramelessWindowHint))
        guide_dlg.show()
        self._app.processEvents()
        self.assertTrue(guide_dlg.isVisible())
        guide_dlg.grab().save(str(SHOTS_DIR / "dark_11_byok_guide.png"))
        guide_dlg.close()

        # 6. Проверка LoginDialog (первый запуск без входа), строгого запрета Авто без входа,
        # чистой вкладки «Аккаунт и API» без полей ввода + мгновенного выхода на окно логина
        from src.login_dialog import LoginDialog
        from src.config import clear_saved_login, is_configured, load_config, save_config
        empty_cfg = normalize_config({"license_key": "", "ui": {"theme": "dark"}})
        self.assertFalse(is_configured(empty_cfg))

        # Без входа кнопка «Авто» НЕ включается и сразу выбрасывает на окно логина
        unauth_win = OverlayWindow(empty_cfg)
        logout_fired = []
        unauth_win.logged_out.connect(lambda: logout_fired.append(True))
        unauth_win.toggle_auto()
        self.assertFalse(unauth_win._auto_enabled)
        self.assertEqual(len(logout_fired), 1)
        unauth_win.deleteLater()

        # Авто-подтягивание @username при загрузке профиля
        win._on_profile_loaded({**byok_lic, "tg_username": "scandal099"})
        self.assertEqual(win.cfg["tg_username"], "scandal099")

        # Вкладка «Аккаунт и API»: нет полей ввода юзернейма, ключа и адреса сервера + рабочий «Выйти из аккаунта»
        self.assertFalse(hasattr(dlg, "tg_user_edit"))
        self.assertFalse(hasattr(dlg, "license_edit"))
        self.assertFalse(hasattr(dlg, "server_url_edit"))
        self.assertIn("scandal099", dlg.lic_card.text())
        self.assertIn("15", dlg.lic_card.text())
        logout_dlg = SettingsDialog({**cfg, "license_key": "NOITMO-TEST-0001", "tg_username": "scandal099"}, license_info={**byok_lic, "tg_username": "scandal099"})
        logout_dlg.logout_btn.click()
        self.assertTrue(logout_dlg.logout_requested)
        # После выхода load_config НЕ воскрешает старый локальный ключ
        save_config({**cfg, "license_key": "SL-STALE-LOCAL"}, path=cfg_mod.CONFIG_PATH)
        reloaded = load_config()
        self.assertEqual(reloaded["license_key"], "")
        self.assertFalse(is_configured(reloaded))
        logout_dlg.close()

        ld = LoginDialog(empty_cfg, save_on_success=False)
        ld.show()
        ld.finish_entrance_animation()
        self._app.processEvents()
        ld.grab().save(str(SHOTS_DIR / "dark_08_login.png"))
        # Проверяем, что при входе через Telegram инструкция с кодом и кнопка бота целиком помещаются и не обрезаются
        ld._on_tg_started(
            True,
            "OK",
            {
                "request_id": "req-demo-1",
                "code": "4821",
                "bot_username": "no_itmo_bot",
                "delivery": "push",
                "deep_link": "https://t.me/no_itmo_bot?start=login_req-demo-1",
            },
        )
        self._app.processEvents()
        ld.grab().save(str(SHOTS_DIR / "dark_08_login_pending.png"))
        btn_bottom = ld.tg_open_bot_btn.mapTo(ld, QtCore.QPoint(0, ld.tg_open_bot_btn.height())).y()
        credit_top = ld.credit_lbl.mapTo(ld, QtCore.QPoint(0, 0)).y()
        self.assertLessEqual(btn_bottom, credit_top, f"Login instruction/bot button clipped: {btn_bottom} > {credit_top}")
        ld._cancel_tg()
        ld._finish_login({"license_key": "SL-ONCE-1234-ABCD", "plan": "pro", "tg_username": "scandal099"})
        self.assertTrue(is_configured(ld.result_config))
        self.assertEqual(ld.result_config["license_key"], "SL-ONCE-1234-ABCD")
        self.assertEqual(ld.result_config["tg_username"], "scandal099")
        ld.close()

        # Проверка зазора между NO ITMO и кнопкой Fast в свёрнутой капсуле (камера не налезает под Fast)
        if not win._collapsed:
            win.toggle_collapse()
        self._app.processEvents()
        b_right = win.brand_lbl.geometry().right()
        m_left = win.mode_seg.geometry().left()
        self.assertGreaterEqual(m_left - b_right, 30, f"Too narrow gap for pill camera: {b_right}..{m_left}")

        dlg.close()
        win.close()

    def test_audio_capture_and_blueprint_target_markers(self) -> None:
        """Проверка: WASAPI аудио + DSP 16kHz WAV, парсинг kind=marker, 1-bit рамки-прицелы на чертеже и UI Слушать."""
        import io
        import time
        import wave
        import numpy as np

        # 1. DSP микс двух потоков (48kHz + 44.1kHz -> 16kHz mono 16-bit WAV)
        t1 = np.linspace(0.0, 0.5, 24000, endpoint=False, dtype=np.float32)
        t2 = np.linspace(0.0, 0.5, 22050, endpoint=False, dtype=np.float32)
        s1 = 0.35 * np.sin(2.0 * np.pi * 440.0 * t1)
        s2 = 0.25 * np.sin(2.0 * np.pi * 880.0 * t2)
        wav_bytes, dur, peak_rms = mix_streams_to_wav([(s1, 48000), (s2, 44100)])
        self.assertAlmostEqual(dur, 0.5, delta=0.02)
        self.assertGreater(peak_rms, 0.15)
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)

        # 1b. Живой FFT-эквалайзер (тишина -> 0, бас 250Hz -> левые полосы, верх 3200Hz -> правые полосы)
        sil_bands, sil_rms, sil_db = compute_spectrum_bands(np.zeros(2048, dtype=np.float32), 48000, num_bands=24)
        self.assertTrue(all(b == 0.0 for b in sil_bands))
        self.assertEqual(sil_rms, 0.0)
        self.assertLessEqual(sil_db, -59.0)

        t_eq = np.linspace(0.0, 2048.0 / 48000.0, 2048, endpoint=False, dtype=np.float32)
        low_bands, low_rms, low_db = compute_spectrum_bands(0.4 * np.sin(2.0 * np.pi * 240.0 * t_eq), 48000, num_bands=24)
        hi_bands, hi_rms, hi_db = compute_spectrum_bands(0.4 * np.sin(2.0 * np.pi * 3200.0 * t_eq), 48000, num_bands=24)
        self.assertGreater(low_rms, 0.4)
        self.assertGreater(hi_rms, 0.4)
        self.assertGreater(low_db, -20.0)
        self.assertGreater(max(low_bands[:8]), max(low_bands[16:]))
        self.assertGreater(max(hi_bands[14:]), max(hi_bands[:6]))

        # Живой smoke-тест WASAPI на Windows (системный loopback)
        if sys.platform == "win32":
            rec = AudioRecorder("system", max_seconds=3.0)
            rec.start()
            time.sleep(0.22)
            out = rec.stop()
            self.assertGreaterEqual(len(out.wav_bytes), 44)
            self.assertGreater(out.duration_sec, 0.1)

        # 2. Конфиг аудио-источника, хоткей listen и профиль drawing
        c = normalize_config({"subject": "drawing", "audio_source": "both"})
        self.assertEqual(c["subject"], "drawing")
        self.assertEqual(c["audio_source"], "both")
        self.assertEqual(c["hotkeys"]["listen"], "Alt+A")
        self.assertEqual(normalize_config({"audio_source": "bad"})["audio_source"], "system")

        # 3. Парсинг kind=marker вместе с обычным answer
        raw = (
            "**Ответы:**\n"
            "1. Ошибка: диаметр Ø12 вместо Ø14\n"
            "2. Б) ГОСТ 2.307-2011\n\n"
            "<<<ANCHORS>>>\n"
            '[{"n":"1","kind":"marker","answer":"Ошибка Ø12","x":360,"y":280,"w":220,"h":240},'
            '{"n":"2","kind":"answer","answer":"Б) ГОСТ 2.307","x":80,"y":720,"w":600,"h":120}]\n'
            "<<<END_ANCHORS>>>\n"
        )
        clean, specs = parse_anchors(raw)
        self.assertEqual(len(specs), 2)
        self.assertEqual(specs[0].kind, "marker")
        self.assertEqual(specs[1].kind, "answer")
        self.assertIn("ГОСТ 2.307-2011", clean)

        # 4. Менеджер якорей создаёт TargetMarkerWidget для marker и AnswerBadgeWidget для answer + закрытие по ✕
        bp_img = Image.new("RGB", (800, 520), (248, 249, 250))
        bd = ImageDraw.Draw(bp_img)
        # Рисуем схематичный чертёж фланца (контур, осевые, отверстие Ø12, размерные выноски)
        bd.rectangle((40, 40, 760, 480), outline=(25, 25, 25), width=2)
        bd.rectangle((510, 410, 760, 480), outline=(25, 25, 25), width=2)
        bd.text((525, 425), "ГОСТ 2.307 · ФЛАНЕЦ", fill=(20, 20, 20))
        bd.ellipse((230, 110, 520, 400), outline=(15, 15, 15), width=3)
        bd.ellipse((315, 195, 435, 315), outline=(15, 15, 15), width=2)
        bd.line((200, 255, 550, 255), fill=(110, 110, 110), width=1)
        bd.line((375, 80, 375, 430), fill=(110, 110, 110), width=1)
        bd.text((345, 175), "Ø12 H7", fill=(10, 10, 10))
        bd.text((64, 64), "Найдите ошибку в обозначении отверстия на чертеже:", fill=(10, 10, 10))

        mgr = AnchoredAnswersManager(enabled=True, exclude_from_capture=False, theme_name="dark")
        mgr.merge_anchors([specs[0]], bp_img, (0, 0, 800, 520))
        self.assertEqual(len(mgr.items), 1)
        self.assertIsInstance(mgr.items[0].widget, TargetMarkerWidget)
        mw: TargetMarkerWidget = mgr.items[0].widget  # type: ignore[assignment]
        mw.finish_entrance_animation()
        self._app.processEvents()

        # Рендерим наглядные скриншоты 1-bit рамки-прицела поверх чертежа в тёмной и светлой теме
        for tname, bg_col in (("dark", (245, 246, 248)), ("light", (22, 22, 24))):
            mw.set_theme(tname)
            mw.finish_entrance_animation()
            self._app.processEvents()
            wx, wy, _tr = mw.position_for_box((305, 175, 445, 325), (0, 0, 800, 520))
            self._app.processEvents()
            canvas = bp_img.copy() if tname == "dark" else ImageChops.invert(bp_img)
            grab_pm = mw.grab()
            buf_ba = QtCore.QBuffer()
            buf_ba.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
            grab_pm.save(buf_ba, "PNG")
            ov_img = Image.open(io.BytesIO(bytes(buf_ba.data()))).convert("RGBA")
            canvas_rgba = canvas.convert("RGBA")
            canvas_rgba.alpha_composite(ov_img, (max(0, wx), max(0, wy)))
            canvas_rgba.convert("RGB").save(str(SHOTS_DIR / f"{tname}_09_blueprint_marker.png"))

        mw._close_btn.click()
        self._app.processEvents()
        self.assertEqual(len(mgr.items), 0)

        # 5. Рендерим активное состояние прослушивания «● 0:14» и профиль «Чертёж / Схема»
        cfg = normalize_config(
            {
                **DEFAULTS,
                "connection_mode": "server",
                "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
                "license_key": "NOITMO-TEST-0001",
                "subject": "drawing",
                "audio_source": "system",
                "ui": {**DEFAULTS["ui"], "collapsed": False, "theme": "dark"},
            }
        )
        w_aud = OverlayWindow(cfg)
        w_aud._listening = True
        w_aud._sync_listen_button()
        w_aud.listen_btn.setText("● 0:14")
        w_aud.telemetry.set_state(elapsed=14.2, active=True, phase=0.72, tag_override="REC // ПК")
        w_aud._set_status("Слушаю ПК… 0:14 · «Слушать» / Alt+A — решить", "working")
        w_aud.show()
        w_aud.finish_entrance_animation()
        self._app.processEvents()
        w_aud.grab().save(str(SHOTS_DIR / "dark_10_audio_listen.png"))
        # Проверяем, что строка статуса в idle с балансом токенов НЕ обрезается
        w_aud._listening = False
        w_aud._on_profile_loaded({"credits_left": 440, "pro_credits_left": 45, "ultra_credits_left": 15})
        w_aud._render_idle()
        self._app.processEvents()
        fm_st = QtGui.QFontMetrics(w_aud.status_lbl.font())
        need_w = fm_st.horizontalAdvance(w_aud.status_lbl.text())
        self.assertGreaterEqual(
            w_aud.status_lbl.width(),
            need_w,
            f"Status text truncated by tokens pill: {w_aud.status_lbl.width()} < {need_w}",
        )
        w_aud.grab().save(str(SHOTS_DIR / "dark_10_idle_status.png"))
        w_aud.close()
        self._app.processEvents()

    def test_scroll_tracking_1line_questions_and_history_drawer(self) -> None:
        """Регрессия: 1-строчные вопросы плавают при скролле и прячутся на другой вкладке; История открывается и сохраняется."""
        from PIL import ImageFont
        from src.anchors import SEARCH_WIDTH

        try:
            font_q = ImageFont.truetype("arial.ttf", 15)
            font_o = ImageFont.truetype("arial.ttf", 14)
        except Exception:
            font_q = font_o = ImageFont.load_default()

        questions = [
            "1. Вычислите определитель матрицы второго порядка [[3, 2], [1, 4]]",
            "2. Какая сложность сортировки слиянием в худшем случае?",
            "3. Укажите стандарт ЕСКД для оформления текстовых документов",
            "4. Найдите производную функции f(x) = ln(3x^2 + 1) в точке x = 1",
        ]

        def render_page(scroll_y: int) -> Image.Image:
            img = Image.new("RGB", (1920, 1080), (255, 255, 255))
            d = ImageDraw.Draw(img)
            d.rectangle((0, 0, 1920, 100), fill=(242, 244, 247))
            d.text((40, 38), "ITMO LMS · Тест по алгоритмам", fill=(30, 30, 30), font=font_q)
            for idx, qtxt in enumerate(questions):
                qy = 150 + idx * 290 - scroll_y
                if 105 <= qy <= 1040:
                    d.text((320, qy), qtxt, fill=(20, 24, 31), font=font_q)
                for oi in range(4):
                    oy = qy + 38 + oi * 32
                    if 105 <= oy <= 1040:
                        d.text((345, oy), f"{oi + 1}) Вариант {idx + 1}.{oi + 1}", fill=(55, 60, 70), font=font_o)
            return img

        img0 = render_page(0)
        # Узкие 1-строчные боксы (h=26 в шкале 0..1000 ≈ 28px на 1080p) — раньше build_template возвращал None!
        s1 = AnchorSpec("1", "10", 160, 134, 420, 26, option="2")
        s2 = AnchorSpec("2", "O(n log n)", 160, 402, 420, 26, option="1")
        b1 = box_to_frame_px(s1, 1920, 1080)
        b2 = box_to_frame_px(s2, 1920, 1080)
        t1 = build_template(img0, b1, SEARCH_WIDTH / 1920)
        t2 = build_template(img0, b2, SEARCH_WIDTH / 1920)
        self.assertIsNotNone(t1, "1-line question box must build a trackable template")
        self.assertIsNotNone(t2, "1-line question box must build a trackable template")

        snap = [(0, t1, b1[1], b1[3] - b1[1], True, 0), (1, t2, b2[1], b2[3] - b2[1], True, 0)]
        res, g, _ = match_anchors_frame(snap, img0, None)
        self.assertTrue(res[0][2] and res[1][2])

        # Плавный скролл вниз на 35px (оба вопроса ещё под шапкой y>=105) -> обе карточки двигаются ровно на -35px
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, render_page(35), g)
        self.assertTrue(res[0][2] and res[1][2])
        self.assertLessEqual(abs(res[0][1] - (b1[1] - 35)), 3)
        self.assertLessEqual(abs(res[1][1] - (b2[1] - 35)), 3)

        # Скролл вниз на 220px -> вопрос 1 ушёл за шапку (должен скрыться!), вопрос 2 остался на y - 220
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, render_page(220), g)
        self.assertFalse(res[0][2], "Scrolled-away question 1 must hide instead of teleporting")
        self.assertTrue(res[1][2])
        self.assertLessEqual(abs(res[1][1] - (b2[1] - 220)), 4)

        # Скролл вниз на 520px -> оба вопроса ушли с экрана -> оба скрываются
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, render_page(520), g)
        self.assertFalse(res[0][2])
        self.assertFalse(res[1][2])

        # Скролл обратно в начало (0) -> обе карточки возвращаются на свои места
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, img0, g)
        self.assertTrue(res[0][2] and res[1][2])
        self.assertLessEqual(abs(res[0][1] - b1[1]), 4)
        self.assertLessEqual(abs(res[1][1] - b2[1]), 4)

        # Регрессия: нажали «Ответить» на 1-м задании -> под Q1 появился блок ответа/статуса (+90px),
        # сдвинув Q2 вниз (Q1 остался на месте!) -> ответ на Q2 НЕ должен пропасть и обязан съехать за Q2!
        reflow_img = Image.new("RGB", (1920, 1080), (255, 255, 255))
        dr_r = ImageDraw.Draw(reflow_img)
        dr_r.rectangle((0, 0, 1920, 100), fill=(242, 244, 247))
        dr_r.text((40, 38), "ITMO LMS · Тест по алгоритмам", fill=(30, 30, 30), font=font_q)
        # Q1 остался на своём y=150, но его 2-й вариант подсвечен + под Q1 добавлен баннер «Ответ сохранён»
        dr_r.text((320, 150), questions[0], fill=(20, 24, 31), font=font_q)
        for oi in range(4):
            oy = 150 + 38 + oi * 32
            if oi == 1:
                dr_r.rectangle((338, oy - 3, 620, oy + 22), fill=(224, 240, 255), outline=(45, 115, 220))
            dr_r.text((345, oy), f"{oi + 1}) Вариант 1.{oi + 1}", fill=(55, 60, 70), font=font_o)
        dr_r.rectangle((320, 326, 760, 396), fill=(230, 248, 236), outline=(40, 160, 80))
        dr_r.text((336, 352), "Ответ принят (1/1 балл)", fill=(20, 95, 45), font=font_q)
        # Q2 и последующие вопросы съехали вниз на +90px (с 440 на 530)!
        for idx in (1, 2, 3):
            qy = 150 + idx * 290 + 90
            if 105 <= qy <= 1040:
                dr_r.text((320, qy), questions[idx], fill=(20, 24, 31), font=font_q)
            for oi in range(4):
                oy = qy + 38 + oi * 32
                if 105 <= oy <= 1040:
                    dr_r.text((345, oy), f"{oi + 1}) Вариант {idx + 1}.{oi + 1}", fill=(55, 60, 70), font=font_o)
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, reflow_img, g)
        self.assertTrue(res[0][2], "Q1 must stay visible after answering Q1")
        self.assertTrue(res[1][2], "Q2 must NOT disappear when clicking Q1 pushes Q2 down!")
        self.assertLessEqual(abs(res[1][1] - (b2[1] + 90)), 5)

        # Регрессия 2: выпадающий список от Q1 на 3 кадра полностью перекрыл Q2, затем закрылся -> Q2 не пропадает
        occ_img = reflow_img.copy()
        ImageDraw.Draw(occ_img).rectangle((300, 510, 960, 670), fill=(245, 247, 250), outline=(80, 90, 110))
        for _ in range(3):
            snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
            res, g, _ = match_anchors_frame(snap, occ_img, g)
        self.assertTrue(res[1][2], "Q2 must survive brief dropdown occlusion while Q1 stays on same page")
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res, g, _ = match_anchors_frame(snap, reflow_img, g)
        self.assertTrue(res[1][2])
        self.assertLessEqual(abs(res[1][1] - (b2[1] + 90)), 5)

        # Переключение вкладки -> другой экран -> обе карточки мгновенно скрываются
        other = Image.new("RGB", (1920, 1080), (15, 18, 24))
        snap = [(i, (t1 if i == 0 else t2), y, (b1[3] - b1[1] if i == 0 else b2[3] - b2[1]), v, m) for i, y, v, m in res]
        res_other, _, _ = match_anchors_frame(snap, other, g)
        self.assertFalse(res_other[0][2])
        self.assertFalse(res_other[1][2])

        # 2. Встроенная панель истории ответов + сохранение между перезапусками
        cfg_mod.history_path().unlink(missing_ok=True)
        cfg = normalize_config(
            {
                **DEFAULTS,
                "connection_mode": "server",
                "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
                "license_key": "NOITMO-TEST-0001",
                "ui": {**DEFAULTS["ui"], "collapsed": False, "theme": "light"},
            }
        )
        w1 = OverlayWindow(cfg)
        w1.show()
        self._app.processEvents()
        # Даже при пустой истории кнопка активна и открывает панель с подсказкой
        self.assertTrue(w1.history_btn.isEnabled())
        w1.history_btn.click()
        self._app.processEvents()
        self.assertTrue(w1._history_panel.isVisible())
        w1.history_btn.click()
        self._app.processEvents()
        self.assertFalse(w1._history_panel.isVisible())

        w1._push_history("**Ответы:**\n1. Ответ 2) Определитель = 10")
        w1._push_history("**Ответы:**\n1. Ответ 1) O(n log n)")
        w1.history_btn.click()
        self._app.processEvents()
        self.assertTrue(w1._history_panel.isVisible())
        self.assertIn("(2)", w1.history_btn.text())
        w1.finish_entrance_animation()
        self._app.processEvents()
        w1.grab().save(str(SHOTS_DIR / "light_12_history_drawer.png"))
        w1.apply_theme("dark", save=False)
        self._app.processEvents()
        w1.grab().save(str(SHOTS_DIR / "dark_12_history_drawer.png"))

        # Выбор первого ответа из истории загружает его и сворачивает панель
        w1._select_history_index(0)
        self._app.processEvents()
        self.assertFalse(w1._history_panel.isVisible())
        self.assertIn("Определитель = 10", w1._last_answer)
        w1.close()
        self._app.processEvents()

        # После перезапуска окна история автоматически восстанавливается с диска
        w2 = OverlayWindow(cfg)
        self.assertEqual(len(w2._history), 2)
        self.assertIn("(2)", w2.history_btn.text())
        w2._clear_history()
        self.assertEqual(len(w2._history), 0)
        w2.close()
        self._app.processEvents()

        # 3. При вводе своего API-ключа решения становятся бесконечными (∞ · Свой API)
        lic_byok_zero = {
            "license_key": "SL-BYOK-0001-INF",
            "tg_username": "scandal099",
            "plan": "byok",
            "plan_title": "Свой API · Навсегда",
            "credits_left": 0,
            "pro_credits_left": 0,
            "ultra_credits_left": 0,
            "expires_at": 4900000000,
            "is_lifetime": True,
            "allow_byok": True,
            "devices_used": 1,
            "max_devices": 2,
        }
        cfg_byok = normalize_config(
            {
                **DEFAULTS,
                "connection_mode": "server",
                "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
                "license_key": "SL-BYOK-0001-INF",
                "ui": {**DEFAULTS["ui"], "collapsed": False, "theme": "dark"},
            }
        )
        from src import settings_dialog as _sd_mod
        _orig_byok_ui = _sd_mod.BYOK_UI_ENABLED
        _sd_mod.BYOK_UI_ENABLED = True
        try:
            dlg_b = SettingsDialog(cfg_byok, lic_byok_zero)
            dlg_b.direct_key_edit.setText("sk-or-v1-test-unlimited-key")
            self._app.processEvents()
            # Автоопределение провайдера (OpenRouter) + автопереключение на прямой режим + баннер ∞
            self.assertEqual(dlg_b.prov_combo.currentData(), "openrouter")
            self.assertTrue(dlg_b.rb_direct.isChecked())
            self.assertIn("∞", dlg_b.byok_unlimited_lbl.text())
            self.assertIn("∞ Безлимит", dlg_b.lic_card.text())
            saved_holder: list[dict] = []
            dlg_b.settings_saved.connect(lambda c, _l: saved_holder.append(c))
            dlg_b._on_save()
            self.assertEqual(len(saved_holder), 1)
            self.assertEqual(saved_holder[0]["connection_mode"], "direct")
            dlg_b.close()
        finally:
            _sd_mod.BYOK_UI_ENABLED = _orig_byok_ui

        w_inf = OverlayWindow(saved_holder[0])
        self.assertEqual(w_inf.plan_pill.text(), "∞ · Свой API")
        # Профиль с 0 серверных кредитов не сбивает плашку ∞ · Свой API
        w_inf._on_profile_loaded(lic_byok_zero)
        self.assertEqual(w_inf.plan_pill.text(), "∞ · Свой API")
        # При возврате на серверный режим плашка снова показывает серверный остаток
        srv_cfg = {**saved_holder[0], "connection_mode": "server"}
        w_inf._on_settings_saved(srv_cfg, lic_byok_zero)
        self.assertEqual(w_inf.plan_pill.text(), "0 · Pro 0")

        # 4. Кнопка «Решить СКМ» автоматически расширяется и не обрезает буквы
        w_inf.cfg["hotkeys"]["solve"] = "MouseMid"
        w_inf._sync_hotkey_labels()
        self.assertEqual(w_inf.solve_btn.text(), "Решить СКМ")
        self.assertGreater(w_inf.solve_btn.width(), 82)
        w_inf.close()
        self._app.processEvents()

        # 5. Автомиграция устаревшего gemini-hydrogen -> gemini-helium
        migrated = normalize_config({**DEFAULTS, "direct_provider": "gemini", "direct_model_fast": "gemini-hydrogen"})
        self.assertEqual(migrated["direct_model_fast"], "gemini-helium")

        # 6. Helium-first надёжность BYOK:
        #    (A) 2× HTTP 503 high demand -> повтор и успех НА САМОМ gemini-helium (без даунгрейда!)
        #    (B) Мульти-ключ через запятую: 429 на 1-м ключе -> мгновенное переключение на 2-й ключ на gemini-helium
        #    (C) Полный даунтайм Helium (все 5 попыток 503) -> прозрачный фолбэк на gemini-3.8-flash
        import json as _json
        import threading as _threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from urllib.parse import parse_qs, urlparse
        from src import api_client as _api

        calls: list[tuple[str, str]] = []
        mode_state = {"scenario": "recover_on_3", "helium_hits": 0}

        class _MockGeminiHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send_err(self, code: int, msg: str):
                raw = _json.dumps({"error": {"message": msg}}).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send_ok(self, text: str):
                body = (
                    "data: "
                    + _json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]})
                    + "\n\ndata: [DONE]\n\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                _ = self.rfile.read(n)
                parsed = urlparse(self.path)
                key_q = (parse_qs(parsed.query).get("key") or [""])[0]
                calls.append((parsed.path, key_q))
                sc = mode_state["scenario"]

                if sc == "recover_on_3" and "gemini-helium" in parsed.path:
                    mode_state["helium_hits"] += 1
                    if mode_state["helium_hits"] <= 2:
                        self._send_err(503, "This model is currently experiencing high demand. Spikes in demand are usually temporary.")
                        return
                    self._send_ok("**Ответы:**\n1. Ответ 1) Диэлектрические боты (Helium)")
                    return

                if sc == "multi_key" and "gemini-helium" in parsed.path:
                    mode_state["helium_hits"] += 1
                    if mode_state["helium_hits"] == 1:
                        self._send_err(429, "Resource exhausted for this key")
                        return
                    self._send_ok("**Ответы:**\n1. Ответ 2) Вторая пара ключей (Helium)")
                    return

                if sc == "all_helium_down" and "gemini-helium" in parsed.path:
                    self._send_err(503, "This model is currently experiencing high demand.")
                    return

                self._send_ok("**Ответы:**\n1. Ответ 3) Резерв 3.8-flash")

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockGeminiHandler)
        port = srv.server_address[1]
        _threading.Thread(target=srv.serve_forever, daemon=True).start()
        orig_verify = _api.verify_byok_access
        orig_sleep = _api._sleep_cancelable
        _api.verify_byok_access = lambda _c, **_kw: lic_byok_zero
        _api._sleep_cancelable = lambda _sec, _cancel=None: False
        try:
            base_cfg = {
                **DEFAULTS,
                "connection_mode": "direct",
                "use_rf_host": False,
                "direct_provider": "gemini",
                "direct_api_key": "AIzaTESTKEY123",
                "direct_base_url": f"http://127.0.0.1:{port}/v1beta",
                "direct_model_fast": "gemini-helium",
                "license_key": "SL-BYOK-0001-INF",
            }
            # (A) 2x 503 -> 3-я попытка успешна на gemini-helium (без слетания!)
            _api._MODEL_KEY_COOLDOWN.clear()
            _api._KEY_RPM_COOLDOWN.clear()
            evs_a = list(_api.stream_solve(normalize_config(base_cfg), b"\xff\xd8\xff\xe0JPEG", mode="fast"))
            self.assertIn("Диэлектрические боты (Helium)", "".join(p for t, p in evs_a if t == "delta"))
            self.assertEqual(len(calls), 3)
            self.assertTrue(all("gemini-helium" in path for path, _ in calls))

            # (B) Мульти-ключ через запятую -> переключение ключа на gemini-helium
            calls.clear()
            _api._MODEL_KEY_COOLDOWN.clear()
            _api._KEY_RPM_COOLDOWN.clear()
            mode_state.update({"scenario": "multi_key", "helium_hits": 0})
            cfg_mk = normalize_config({**base_cfg, "direct_api_key": "AIzaKEY_ONE, AIzaKEY_TWO"})
            evs_b = list(_api.stream_solve(cfg_mk, b"\xff\xd8\xff\xe0JPEG", mode="fast"))
            self.assertIn("Вторая пара ключей (Helium)", "".join(p for t, p in evs_b if t == "delta"))
            self.assertEqual(len(calls), 2)
            self.assertNotEqual(calls[0][1], calls[1][1])
            self.assertTrue(all("gemini-helium" in path for path, _ in calls))

            # (C) Все 3 мягкие попытки Helium 503 -> резерв gemini-3.8-flash (без 9-ударов в минуту!)
            calls.clear()
            _api._MODEL_KEY_COOLDOWN.clear()
            _api._KEY_RPM_COOLDOWN.clear()
            mode_state.update({"scenario": "all_helium_down", "helium_hits": 0})
            evs_c = list(_api.stream_solve(normalize_config(base_cfg), b"\xff\xd8\xff\xe0JPEG", mode="fast"))
            self.assertIn("Резерв 3.8-flash", "".join(p for t, p in evs_c if t == "delta"))
            self.assertEqual(len(calls), 4)
            self.assertTrue(all("gemini-helium" in path for path, _ in calls[:3]))
            self.assertIn("gemini-3.8-flash", calls[3][0])
        finally:
            _api._MODEL_KEY_COOLDOWN.clear()
            _api._KEY_RPM_COOLDOWN.clear()
            _api.verify_byok_access = orig_verify
            _api._sleep_cancelable = orig_sleep
            srv.shutdown()
            srv.server_close()

    def test_v403_regressions_nonmodal_settings_parser_rpm_and_hotkeys(self) -> None:
        """Регрессии v4.0.3: оба окна двигаются одновременно, парсер multi-select/LaTeX/unclosed, Num+, RPM/RPD, OpenAI."""
        from src.hotkeys import parse_hotkey
        from src.markdown_render import strip_service_blocks
        from src import api_client as _api

        # 1. Парсер: multi-select «1 и 3», unclosed <<<ANCHORS>>>, «Ответ 5 см» не чип, LaTeX -> Unicode, __init__
        self.assertEqual(split_option_and_text("Ответ 1 и 3) Вариант А; Вариант В"), ("1, 3", "Вариант А; Вариант В"))
        self.assertEqual(split_option_and_text("Ответ 2 and 4) Foo; Bar"), ("2, 4", "Foo; Bar"))
        self.assertEqual(split_option_and_text("Ответ: 2) Правильный"), ("2", "Правильный"))
        self.assertEqual(split_option_and_text("Ответ 5 см"), ("", "Ответ 5 см"))
        self.assertEqual(split_option_and_text("Ответ x = 5"), ("", "Ответ x = 5"))

        unclosed = "**Ответы:**\n1. 42\n<<<ANCHORS>>>\n[{\"n\":\"1\",\"x\":100}\n**Пояснения:**\n1. Проверка!"
        stripped = strip_service_blocks(unclosed)
        self.assertIn("1. 42", stripped)
        self.assertIn("Проверка!", stripped)
        self.assertNotIn("<<<ANCHORS>>>", stripped)

        html_lx = render_answer_html(
            "**Ответы:**\n1. \\frac{1}{2} \\le x \\implies \\alpha + \\beta\n\n**Пояснения:**\n1. Метод `__init__` и `a__b__c`.",
            "dark",
        )
        self.assertIn("1/2", html_lx)
        self.assertIn("≤", html_lx)
        self.assertIn("α", html_lx)
        self.assertIn("__init__", html_lx)

        # 2. parse_hotkey("Num+") и "Ctrl+Num+"
        self.assertEqual(parse_hotkey("Num+"), (0, 0x6B))
        self.assertEqual(parse_hotkey("Ctrl+Num+"), (2, 0x6B))

        # 3. Немодальные Настройки: при открытии SettingsDialog оба окна видны, немодальны и двигаются одновременно!
        cfg = normalize_config({"license_key": "SL-MOVE-0001", "byok_verified": True, "ui": {"collapsed": False, "theme": "dark"}})
        win = OverlayWindow(cfg)
        win.show()
        win.finish_entrance_animation()
        win.open_settings()
        self._app.processEvents()
        dlg = win._settings_dlg
        self.assertIsNotNone(dlg)
        self.assertFalse(dlg.isModal())
        self.assertEqual(dlg.windowModality(), QtCore.Qt.WindowModality.NonModal)
        self.assertTrue(dlg.isVisible())
        # Перемещаем оба окна независимо
        p_win0 = win.pos()
        p_dlg0 = dlg.pos()
        win.move(p_win0.x() + 25, p_win0.y() + 15)
        dlg.move(p_dlg0.x() - 25, p_dlg0.y() + 20)
        self._app.processEvents()
        self.assertEqual(win.pos(), QtCore.QPoint(p_win0.x() + 25, p_win0.y() + 15))
        self.assertEqual(dlg.pos(), QtCore.QPoint(p_dlg0.x() - 25, p_dlg0.y() + 20))

        # Офлайн BYOK доступен (byok_verified=True даже при license_info=None) + автоопределение sk-proj- -> openai
        self.assertTrue(dlg._has_byok())
        dlg.direct_key_edit.setText("sk-proj-testkey12345")
        self._app.processEvents()
        self.assertEqual(dlg.prov_combo.currentData(), "openai")

        dlg.reject()
        self._app.processEvents()
        self.assertIsNone(win._settings_dlg)

        # Выход очищает историю с диска и из памяти
        win._push_history("**Ответы:**\n1. Секрет")
        self.assertEqual(len(win._history), 1)
        win._force_logout("test")
        self.assertEqual(len(win._history), 0)
        self.assertFalse(cfg_mod.history_path().exists())
        win.deleteLater()
        self._app.processEvents()

        # 4. BYOK RPD vs RPM классификация (не бомбим региональный лимит!)
        self.assertTrue(_api._is_rpm_error("Quota exceeded for quota metric 'API requests' and limit 'Request limit per minute for a region'"))
        self.assertTrue(_api._is_quota_error(429, "You exceeded your current quota, requests per day"))
        self.assertFalse(_api._is_rpm_error("This model is currently experiencing high demand."))

    def test_v404_no_card_hijack_and_byok_auto_fallback(self) -> None:
        """Регрессии v4.0.4: карточки не перепрыгивают на чужое/похожее задание (OpenEdu) + автопереключение BYOK -> Сервер."""
        from PIL import Image, ImageDraw, ImageFont
        from src.anchors import _build_unique_template, _prepare_pair, match_anchors_frame
        from src import api_client as _api
        from src.config import DEFAULTS, normalize_config
        from src.overlay_window import OverlayWindow

        try:
            font_q = ImageFont.truetype("arial.ttf", 18)
            font_h = ImageFont.truetype("arial.ttf", 15)
        except OSError:
            font_q = font_h = ImageFont.load_default()

        def _render(scroll_y: int, *, reflow: int = 0) -> Image.Image:
            img = Image.new("L", (1280, 720), 252)
            dr = ImageDraw.Draw(img)
            dr.rectangle((0, 0, 1280, 46), fill=236)
            dr.text((20, 14), "apps.openedu.ru / Тест", fill=40, font=font_h)
            items = [
                (90 - scroll_y, "Выберите один или несколько ответов:", "Какие основные средства индивидуальной защиты может взять Шишкин?"),
                (310 - scroll_y + reflow, "Выберите один или несколько ответов:", "Какие дополнительные средства индивидуальной защиты может взять Шишкин?"),
            ]
            for y, hdr, stem in items:
                if y + 150 > 46 and y < 720:
                    dr.rectangle((90, y, 1180, y + 150), fill=255, outline=200, width=1)
                    dr.text((112, y + 10), hdr, fill=85, font=font_h)
                    dr.text((112, y + 36), stem, fill=18, font=font_q)
            return img

        fr0 = _render(0)
        g0, s0, sc = _prepare_pair(fr0)
        # Специально даём узкий бокс на ОДИНАКОВЫЙ заголовок «Выберите один или несколько ответов:» —
        # _build_unique_template обязан сам расшириться на уникальный текст вопроса ниже!
        b0 = (108, 98, 620, 124)
        b1 = (108, 318, 620, 344)
        t0 = _build_unique_template(g0, s0, b0, sc)
        t1 = _build_unique_template(g0, s0, b1, sc)
        self.assertIsNotNone(t0)
        self.assertIsNotNone(t1)
        self.assertFalse(t0.ambiguous)

        state = [
            (0, t0, b0[1], b0[3] - b0[1], True, 0, b0[1], False),
            (1, t1, b1[1], b1[3] - b1[1], True, 0, b1[1], False),
        ]
        prev = s0
        # Плавный скролл по 28px/кадр: Q1 уходит за верхний край -> НЕ имеет права перепрыгнуть на Q2!
        for step in range(1, 10):
            sy = step * 28
            fr = _render(sy)
            res, prev, _ = match_anchors_frame(state, fr, prev)
            state = [
                (i, old[1], ny if ny is not None else old[2], old[3], vis, m, old[6], old[7])
                for (i, ny, vis, m), old in zip(res, state)
            ]
            if 98 - sy < -20:
                self.assertFalse(state[0][4], f"Off-top Q1 hijacked Q2 at scroll={sy}, y={state[0][2]}")
            self.assertTrue(state[1][4])
            self.assertLessEqual(abs(state[1][2] - (318 - sy)), 6)

        # Рефлоу +230px после клика по Q1 -> Q1 остаётся на месте, Q2 не теряется!
        state_r = [
            (0, t0, b0[1], b0[3] - b0[1], True, 0, b0[1], False),
            (1, t1, b1[1], b1[3] - b1[1], True, 0, b1[1], False),
        ]
        fr_ref = _render(0, reflow=230)
        res_r, _, _ = match_anchors_frame(state_r, fr_ref, s0)
        self.assertTrue(res_r[0][2])
        self.assertLessEqual(abs(res_r[0][1] - b0[1]), 5)
        self.assertTrue(res_r[1][2])
        self.assertLessEqual(abs(res_r[1][1] - (b1[1] + 230)), 6)

        # Автопереключение BYOK -> Сервер при отзыве allow_byok (кейс @ssokurov)
        orig_act = _api.activate_license
        orig_srv = _api._stream_server
        try:
            _api.clear_byok_cache()
            _api.activate_license = lambda url, key: {
                "license_key": key,
                "plan": "pack250",
                "allow_byok": False,
                "expired": False,
                "credits_left": 231,
                "pro_credits_left": 30,
                "ultra_credits_left": 0,
            }

            def _fake_srv(*_a, **_kw):
                yield ("meta", {"model": "google/gemini-helium", "credits_left": 230, "pro_credits_left": 30})
                yield ("delta", "**Ответы:**\n1. Ответ 1) выговор")

            _api._stream_server = _fake_srv
            cfg_fb = normalize_config(
                {
                    **DEFAULTS,
                    "connection_mode": "direct",
                    "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
                    "license_key": "SL-KCF4-2YFA-5YM3",
                    "direct_api_key": "AIzaFakeKey",
                    "byok_verified": True,
                }
            )
            evs = list(_api.stream_solve(cfg_fb, b"jpeg-bytes", mode="fast"))
            self.assertEqual(cfg_fb["connection_mode"], "server")
            self.assertFalse(cfg_fb["byok_verified"])
            self.assertTrue(any(e[0] == "meta" and e[1].get("fallback_to_server") for e in evs))
            self.assertTrue(any(e[0] == "delta" and "выговор" in e[1] for e in evs))

            # OverlayWindow._on_profile_loaded также автоматически переводит direct -> server
            win = OverlayWindow(
                normalize_config({**DEFAULTS, "connection_mode": "direct", "license_key": "SL-KCF4-2YFA-5YM3", "byok_verified": True})
            )
            win._on_profile_loaded({"allow_byok": False, "credits_left": 231, "pro_credits_left": 30, "ultra_credits_left": 0})
            self.assertEqual(win.cfg["connection_mode"], "server")
            self.assertFalse(win.cfg["byok_verified"])
            self.assertIn("231", win.plan_pill.text())
            win.deleteLater()
            self._app.processEvents()
        finally:
            _api.activate_license = orig_act
            _api._stream_server = orig_srv
            _api.clear_byok_cache()

    def test_stealth_off_warning_banner_and_reset_on_restart(self) -> None:
        """Проверка: отключение режима невидимости показывает огромную постоянную плашку, а после перезапуска всегда ВКЛ."""
        import json as _json
        from src.config import load_config, save_config
        from src.winapi import WDA_NONE

        # 1. Сохранение и загрузка конфига НИКОГДА не оставляют exclude_from_capture=False после перезапуска
        tmp_cfg = Path(self._tmp_dir.name) / "stealth_reset_test.json"
        cfg_off = normalize_config({**DEFAULTS, "license_key": "SL-STEALTH-1", "ui": {**DEFAULTS["ui"], "exclude_from_capture": False}})
        save_config(cfg_off, path=tmp_cfg)
        raw_saved = _json.loads(tmp_cfg.read_text(encoding="utf-8"))
        self.assertTrue(raw_saved["ui"]["exclude_from_capture"], "save_config must never persist stealth OFF")

        # Даже если файл на диске вручную содержит exclude_from_capture: false, load_config при запуске сбрасывает в True
        tmp_cfg_manual = Path(self._tmp_dir.name) / "stealth_manual_off.json"
        raw_saved["ui"]["exclude_from_capture"] = False
        tmp_cfg_manual.write_text(_json.dumps(raw_saved), encoding="utf-8")
        reloaded = load_config(path=tmp_cfg_manual)
        self.assertTrue(reloaded["ui"]["exclude_from_capture"], "load_config must always boot with stealth ON")

        # 2. Живое переключение в OverlayWindow: огромная плашка наверху экрана + внутренняя плашка + сброс по кнопке «ВКЛЮЧИТЬ»
        cfg = normalize_config({**DEFAULTS, "license_key": "SL-STEALTH-1", "ui": {**DEFAULTS["ui"], "collapsed": False, "theme": "dark"}})
        win = OverlayWindow(cfg)
        try:
            win.show()
            win.finish_entrance_animation()
            self._app.processEvents()

            # По умолчанию невидимость ВКЛ -> предупреждений нет
            self.assertTrue(win._exclude_from_capture)
            self.assertFalse(win.stealth_warn_bar.isVisible())
            self.assertFalse(win._stealth_off_banner.isVisible())
            self.assertEqual(win.stealth_btn.text(), "Стелс: ВКЛ")

            # Выключаем режим невидимости
            win.stealth_btn.click()
            self._app.processEvents()
            self.assertFalse(win._exclude_from_capture)
            self.assertTrue(win.stealth_warn_bar.isVisible())
            self.assertTrue(win._stealth_off_banner.isVisible())
            self.assertGreaterEqual(win._stealth_off_banner.width(), 480)
            self.assertGreaterEqual(win._stealth_off_banner.height(), 68)
            self.assertIn("РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН", win._stealth_off_banner.title_lbl.text())
            self.assertEqual(win.stealth_btn.text(), "⚠ ВИДНО")
            if sys.platform == "win32":
                self.assertEqual(get_window_capture_affinity(int(win.winId())), WDA_NONE)

            # Сохраняем реальные скриншоты для визуального QA (огромная плашка + окно оверлея с предупреждением)
            shot_banner = SHOTS_DIR / "stealth_off_01_floating_banner.png"
            shot_overlay = SHOTS_DIR / "stealth_off_02_overlay_dark.png"
            win._stealth_off_banner.grab().save(str(shot_banner))
            win.grab().save(str(shot_overlay))
            self.assertTrue(shot_banner.exists() and shot_banner.stat().st_size > 1000)
            self.assertTrue(shot_overlay.exists() and shot_overlay.stat().st_size > 1000)

            # Даже если главное окно свернуть в капсулу или скрыть по F9, огромная плашка всё равно висит на экране!
            win.hide_to_tray()
            self._app.processEvents()
            self.assertFalse(win.isVisible())
            self.assertTrue(win._stealth_off_banner.isVisible())

            # Клик по «ВКЛЮЧИТЬ» на огромной плашке мгновенно возвращает невидимость и убирает плашки
            win._stealth_off_banner.enable_btn.click()
            self._app.processEvents()
            self.assertTrue(win._exclude_from_capture)
            self.assertFalse(win._stealth_off_banner.isVisible())
            self.assertFalse(win.stealth_warn_bar.isVisible())
            self.assertEqual(win.stealth_btn.text(), "Стелс: ВКЛ")
            if sys.platform == "win32":
                win.toggle_visible()
                self._app.processEvents()
                aff = get_window_capture_affinity(int(win.winId()))
                self.assertIn(aff, (WDA_EXCLUDEFROMCAPTURE, WDA_MONITOR))

            # 3. SettingsDialog: снятие галочки показывает красное предупреждение прямо в окне настроек
            dlg = SettingsDialog(cfg)
            dlg.show()
            dlg.finish_entrance_animation()
            dlg.tabs.setCurrentIndex(1)
            dlg.chk_exclude.setChecked(False)
            self._app.processEvents()
            self.assertIn("РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН", dlg.stealth_warn_lbl.text())
            shot_settings = SHOTS_DIR / "stealth_off_03_settings.png"
            dlg.grab().save(str(shot_settings))
            self.assertTrue(shot_settings.exists() and shot_settings.stat().st_size > 1000)
            dlg.close()
        finally:
            win._stealth_off_banner.hide_warning()
            win._stealth_off_banner.close()
            win.hide()
            win.deleteLater()
            self._app.processEvents()

    def test_teleport_to_cursor_hotkey_and_geometry(self) -> None:
        """Проверка: хоткей «Окно к курсору» телепортирует верхнюю полосу перетаскивания на курсор и настраивается в Settings."""
        from src.config import DEFAULT_HOTKEYS
        from src.hotkeys import build_bindings

        # 1. Дефолтный хоткей валиден, без конфликтов, и дописывается в старые конфиги
        self.assertEqual(DEFAULT_HOTKEYS["teleport"], "Alt+C")
        binds, errs = build_bindings(DEFAULT_HOTKEYS)
        self.assertEqual(errs, [])
        self.assertTrue(any(b.action == "teleport" for b in binds))

        legacy = normalize_config({"hotkeys": {"solve": "F8"}})
        self.assertEqual(legacy["hotkeys"]["teleport"], "Alt+C")

        # 2. SettingsDialog показывает пункт «Окно к курсору» и сохраняет новый бинд
        cfg = normalize_config({**DEFAULTS, "license_key": "SL-TELEPORT-1", "ui": {**DEFAULTS["ui"], "collapsed": False}})
        dlg = SettingsDialog(cfg)
        try:
            self.assertIn("teleport", dlg._hk_edits)
            self.assertEqual(dlg._hk_edits["teleport"].text(), "Alt+C")
            dlg._hk_edits["teleport"].setText("Mouse5")
            dlg._reset_default_hotkeys()
            self.assertEqual(dlg._hk_edits["teleport"].text(), "Alt+C")
        finally:
            dlg.close()
            dlg.deleteLater()

        # 3. OverlayWindow.teleport_to_cursor: развёрнутый режим, капсула, края экрана и показ скрытого окна
        win = OverlayWindow(cfg)
        try:
            win.show()
            win.finish_entrance_animation()
            self._app.processEvents()

            screen = win.screen() or QtGui.QGuiApplication.primaryScreen()
            avail = screen.availableGeometry()
            cx = avail.left() + avail.width() // 2
            cy = avail.top() + min(260, max(80, avail.height() // 3))

            drag_x, drag_y = win._drag_handle_offset()
            # Точка перетаскивания НЕ попадает в зону ресайза и НЕ нажимает кнопки
            self.assertEqual(win._resize_edges_at(QtCore.QPointF(drag_x, drag_y)), QtCore.Qt.Edge(0))
            hit = win.childAt(drag_x, drag_y)
            self.assertNotIsInstance(hit, QtWidgets.QAbstractButton)

            win.teleport_to_cursor(QtCore.QPoint(cx, cy))
            self._app.processEvents()
            expected_x = max(avail.left(), min(cx - drag_x, max(avail.left(), avail.left() + avail.width() - win.width())))
            expected_y = max(avail.top(), min(cy - drag_y, max(avail.top(), avail.top() + avail.height() - win.height())))
            self.assertEqual(win.x(), expected_x)
            self.assertEqual(win.y(), expected_y)
            self.assertEqual(win.cfg["ui"]["x"], expected_x)
            self.assertEqual(win.cfg["ui"]["y"], expected_y)

            # Края экрана: окно не улетает за границы монитора
            win.teleport_to_cursor(QtCore.QPoint(avail.left() - 200, avail.top() - 200))
            self._app.processEvents()
            self.assertEqual(win.x(), avail.left())
            self.assertEqual(win.y(), avail.top())

            win.teleport_to_cursor(QtCore.QPoint(avail.right() + 500, avail.bottom() + 500))
            self._app.processEvents()
            self.assertLessEqual(win.x() + win.width(), avail.left() + avail.width())
            self.assertLessEqual(win.y() + win.height(), avail.top() + avail.height())

            # В свёрнутой капсуле сохраняет свёрнутость и телепортируется на курсор
            win.toggle_collapse()
            win.finish_entrance_animation()
            self._app.processEvents()
            self.assertTrue(win._collapsed)
            cy_pill = avail.top() + avail.height() // 2
            win.teleport_to_cursor(QtCore.QPoint(cx, cy_pill))
            self._app.processEvents()
            self.assertTrue(win._collapsed)
            dx2, dy2 = win._drag_handle_offset()
            self.assertEqual(win.x(), max(avail.left(), min(cx - dx2, max(avail.left(), avail.left() + avail.width() - win.width()))))
            self.assertEqual(win.y(), max(avail.top(), min(cy_pill - dy2, max(avail.top(), avail.top() + avail.height() - win.height()))))

            # Если окно было скрыто по F9, телепорт показывает его прямо на курсоре
            win.hide_to_tray()
            self._app.processEvents()
            self.assertFalse(win.isVisible())
            win.teleport_to_cursor(QtCore.QPoint(cx, cy))
            self._app.processEvents()
            self.assertTrue(win.isVisible())
        finally:
            win.hide()
            win.deleteLater()
            self._app.processEvents()

    def test_capture_black_frame_detection_fallbacks_and_credit_protection(self) -> None:
        """Проверка: детектор чёрного кадра, каскад фолбэков (GDI -> PrintWindow -> UI) и защита баланса."""
        from unittest import mock

        import src.capture as cap_mod

        # 1. Детектор чёрного кадра: чистый чёрный и чёрный с мелким курсором -> True; тёмная тема с текстом -> False
        pure_black = Image.new("RGB", (640, 360), (0, 0, 0))
        self.assertTrue(cap_mod.is_frame_black(pure_black))

        black_with_cursor = Image.new("RGB", (1920, 1080), (0, 0, 0))
        ImageDraw.Draw(black_with_cursor).rectangle((500, 500, 508, 512), fill=(255, 255, 255))
        self.assertTrue(cap_mod.is_frame_black(black_with_cursor))

        dark_ide = Image.new("RGB", (640, 360), (22, 24, 28))
        ImageDraw.Draw(dark_ide).text((40, 40), "Question 1: 2 + 2 = ?", fill=(230, 230, 230))
        self.assertFalse(cap_mod.is_frame_black(dark_ide))

        oled_text = Image.new("RGB", (640, 360), (0, 0, 0))
        d_oled = ImageDraw.Draw(oled_text)
        for y in range(40, 220, 24):
            d_oled.rectangle((40, y, 560, y + 10), fill=(240, 240, 240))
        self.assertFalse(cap_mod.is_frame_black(oled_text))

        # 2. Каскад фолбэков: mss -> чёрный, GDI -> чёрный, PrintWindow -> валидный кадр!
        good_img = Image.new("RGB", (400, 300), (245, 245, 245))
        with (
            mock.patch.object(cap_mod, "_ensure_capture_desktop"),
            mock.patch.object(cap_mod, "_clamp_to_virtual", side_effect=lambda r: r),
            mock.patch.object(cap_mod, "_grab_mss_rect", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_gdi_srccopy", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_print_window", return_value=good_img) as m_pw,
        ):
            img, rect = cap_mod.grab_screen_scoped(bounds=(0, 0, 400, 300), allow_black=False)
            self.assertEqual(rect, (0, 0, 400, 300))
            self.assertFalse(cap_mod.is_frame_black(img))
            m_pw.assert_called_once()

        # 2b. Если mss упал с исключением (например, BitBlt err=6 на вторичном desktop) -> фолбэк PrintWindow спасает!
        with (
            mock.patch.object(cap_mod, "_ensure_capture_desktop"),
            mock.patch.object(cap_mod, "_clamp_to_virtual", side_effect=lambda r: r),
            mock.patch.object(cap_mod, "_grab_mss_rect", side_effect=RuntimeError("BitBlt failed")),
            mock.patch.object(cap_mod, "grab_gdi_srccopy", return_value=None),
            mock.patch.object(cap_mod, "grab_print_window", return_value=good_img) as m_pw2,
        ):
            img_exc, _ = cap_mod.grab_screen_scoped(bounds=(0, 0, 400, 300), allow_black=False)
            self.assertFalse(cap_mod.is_frame_black(img_exc))
            m_pw2.assert_called_once()

        # 3. Если PrintWindow тоже чёрный, срабатывает UI-фолбэк (главный поток Qt)
        ui_called = []

        def _ui_fb(r):
            ui_called.append(r)
            return good_img

        with (
            mock.patch.object(cap_mod, "_ensure_capture_desktop"),
            mock.patch.object(cap_mod, "_clamp_to_virtual", side_effect=lambda r: r),
            mock.patch.object(cap_mod, "_grab_mss_rect", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_gdi_srccopy", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_print_window", return_value=None),
        ):
            img2, _ = cap_mod.grab_screen_scoped(bounds=(10, 20, 410, 320), ui_fallback=_ui_fb, allow_black=False)
            self.assertEqual(ui_called, [(10, 20, 410, 320)])
            self.assertFalse(cap_mod.is_frame_black(img2))

        # 4. Если ВСЕ способы вернули чёрный кадр -> ScreenCaptureBlockedError (решение НЕ списывается!)
        with (
            mock.patch.object(cap_mod, "_ensure_capture_desktop"),
            mock.patch.object(cap_mod, "_clamp_to_virtual", side_effect=lambda r: r),
            mock.patch.object(cap_mod, "_grab_mss_rect", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_gdi_srccopy", return_value=pure_black),
            mock.patch.object(cap_mod, "grab_print_window", return_value=None),
        ):
            with self.assertRaises(cap_mod.ScreenCaptureBlockedError) as ctx:
                cap_mod.grab_screen_scoped(
                    bounds=(0, 0, 400, 300),
                    ui_fallback=lambda _r: pure_black,
                    allow_black=False,
                )
            self.assertIn("НЕ списано", str(ctx.exception))

        # 5. UI корректно отображает ошибку __screen_blocked__ и сбрасывает busy
        cfg = normalize_config({"ui": {"collapsed": False}})
        win = OverlayWindow(cfg)
        try:
            win._gen = 7
            win._busy = True
            win._on_solve_error(7, "__screen_blocked__", "Решение НЕ списано.")
            self.assertFalse(win._busy)
            self.assertIsNotNone(win._last_error)
            self.assertIn("защищён от захвата", win._last_error[0])
            self.assertIn("не списано", win._last_status_text.lower())
        finally:
            win.hide()
            win.deleteLater()
            self._app.processEvents()


if __name__ == "__main__":
    unittest.main(verbosity=2)
