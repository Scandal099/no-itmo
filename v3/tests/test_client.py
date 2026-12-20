"""Тесты клиента StudyLens AI v3 + генерация реальных PNG-скриншотов обеих тем (Void и Invert) для визуальной проверки."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

V3_CLIENT = Path(__file__).resolve().parent.parent / "client"
sys.path.insert(0, str(V3_CLIENT))

from PIL import Image, ImageChops, ImageDraw  # noqa: E402
from PySide6 import QtCore, QtWidgets  # noqa: E402

import src.config as cfg_mod  # noqa: E402
from src.anchors import AnchorSpec, AnchoredAnswersManager, AnswerBadgeWidget, box_to_frame_px, build_template, match_anchors_frame, parse_anchors  # noqa: E402
from src.config import DEFAULTS, normalize_config  # noqa: E402
from src.markdown_render import is_in_thinking_phase, render_answer_html  # noqa: E402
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
        cfg_mod.CONFIG_PATH = Path(cls._tmp_dir.name) / "test_noitmo_config.json"
        cls._app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        load_bundled_fonts()
        cls._app.setStyleSheet(build_global_qss("dark"))

    @classmethod
    def tearDownClass(cls) -> None:
        cfg_mod.CONFIG_PATH = cls._orig_cfg_path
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
        self.assertEqual(anchors, [AnchorSpec("1", "Б) 64", 120, 200, 500, 120)])

        for tname in ("dark", "light"):
            html_out = render_answer_html(raw, theme_name=tname)
            self.assertIn("ОТВЕТЫ", html_out)
            self.assertIn("ПОЯСНЕНИЯ", html_out)
            self.assertIn("2⁶ = 64", html_out)

    def test_theme_config_normalization(self) -> None:
        c_dark = normalize_config({"ui": {"theme": "dark"}})
        c_light = normalize_config({"ui": {"theme": "light"}})
        c_bad = normalize_config({"ui": {"theme": "neon"}})
        self.assertEqual(c_dark["ui"]["theme"], "dark")
        self.assertEqual(c_light["ui"]["theme"], "light")
        self.assertEqual(c_bad["ui"]["theme"], "dark")

    def test_system_prompt_has_gost_verification(self) -> None:
        for subject in ("auto", "math", "code", "english", "humanities"):
            prompt = build_system_prompt(subject, use_scratchpad=True)
            self.assertIn("ГОСТ-СВЕРКА", prompt)
            self.assertIn("ГОСТ 2.105", prompt)
            self.assertIn("ГОСТ 8.417", prompt)

    def test_capture_exclusion_default_and_all_windows(self) -> None:
        cfg = normalize_config({})
        self.assertTrue(cfg["ui"]["exclude_from_capture"])
        if sys.platform != "win32":
            self.skipTest("Win32 capture exclusion")

        win = OverlayWindow(cfg)
        dlg = SettingsDialog(cfg)
        badge = AnswerBadgeWidget(AnchorSpec("1", "Б) 42", 100, 100, 300, 100))
        snip = SnipOverlay(exclude_from_capture=True)
        widgets = [win, dlg, badge, snip]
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

    def test_v3_anchor_tracking_robustness(self) -> None:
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
            "1. Б) O(n log n) в худшем\n"
            "2. 9\n"
            "3. В) Сортировка слиянием\n\n"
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
            "plan": "pro",
            "plan_title": "Pro · 30 дней",
            "credits_left": 942,
            "pro_credits_left": 188,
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

            # Плавающий бейдж ответа
            badge = AnswerBadgeWidget(AnchorSpec("1", "Б) O(n log n) в худшем", 100, 100, 300, 100), theme_name=theme_name)
            badge.show()
            badge.finish_entrance_animation()
            self._app.processEvents()
            f_badge = f"{theme_name}_03_badge.png"
            badge.grab().save(str(SHOTS_DIR / f_badge))
            badge.close()
            expected_files.append(f_badge)

            # Диалог настроек (для dark покажем вкладку Дизайн и хоткеи, для light тоже — чтобы увидеть карточки тем + лицензию)
            dlg = SettingsDialog(cfg, lic_demo)
            if theme_name == "light":
                dlg.tabs.setCurrentIndex(2)  # Дизайн и хоткеи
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
                "server_url": "https://no-itmo-scandal099.waw0.amvera.tech",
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
        self.assertNotEqual(badge._text.text(), "Б) O(n log n) в худшем")
        shot_badge = SHOTS_DIR / "anim_04_badge_45.png"
        badge.grab().save(str(shot_badge))
        badge.finish_entrance_animation()
        self.assertEqual(badge._text.text(), "Б) O(n log n) в худшем")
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
        cfg = normalize_config({**DEFAULTS, "auto_enabled": True, "ui": {**DEFAULTS["ui"], "collapsed": False}})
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
        """Проверка: режим «Свой API» заблокирован без allow_byok и открывается с пресетом/гайдом после BYOK-ключа."""
        from src.api_client import APIError, clear_byok_cache, verify_byok_access

        clear_byok_cache()
        cfg = normalize_config({**DEFAULTS, "server_url": "https://api.noitmo.app", "license_key": "SL-STD-0001"})
        # Без ключа / без allow_byok — клиент блокирует прямой режим
        with self.assertRaises(APIError):
            verify_byok_access({**cfg, "license_key": ""})

        # 1. Заблокированный BYOK (обычная подписка без allow_byok)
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
        dlg_locked = SettingsDialog(cfg, license_info=std_lic)
        dlg_locked.rb_direct.setChecked(True)
        dlg_locked.show()
        dlg_locked.finish_entrance_animation()
        self._app.processEvents()
        self.assertTrue(dlg_locked.byok_lock_box.isVisible())
        self.assertFalse(dlg_locked.byok_tools_box.isVisible())
        self.assertFalse(dlg_locked.direct_form_box.isEnabled())
        dlg_locked._on_save()
        self.assertIn("2500", dlg_locked.error_lbl.text())
        shot_lock = SHOTS_DIR / "dark_05_byok_locked.png"
        dlg_locked.grab().save(str(shot_lock))
        dlg_locked.close()

        # 2. Разблокированный BYOK («Свой API · Навсегда») — пресет бесплатного Gemini + гайд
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

    def test_light_theme_no_stretch_mouse_hotkeys_auto_countdown_history_and_guide(self) -> None:
        """Проверка: белая тема не растягивает окно, хоткеи биндятся по клику (в т.ч. мышь), таймер авто, история и гайд."""
        from PySide6 import QtCore, QtGui
        from src.hotkeys import MOUSE_MIDDLE, MOUSE_RIGHT, MOUSE_X1, MOUSE_X2, build_bindings, parse_hotkey

        # 1. Парсинг хоткеев мыши и клавиатуры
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
        cfg = normalize_config({"ui": {"collapsed": False, "theme": "dark", "w": 624, "h": 556}})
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

        # Кнопка «Гайд: РФ-хост без VPN + 0 ₽ Gemini» открывается без ошибок
        guide_dlg = dlg._build_gemini_guide_dialog()
        guide_dlg.show()
        self._app.processEvents()
        self.assertTrue(guide_dlg.isVisible())
        guide_dlg.close()

        dlg.close()
        win.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
