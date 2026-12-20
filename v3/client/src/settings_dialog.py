"""Окно настроек и активации лицензии StudyLens AI v3 с живым переключением тем Void / Invert."""

from __future__ import annotations

import copy
import datetime as dt
import html
import threading
import webbrowser
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .api_client import APIError, activate_license, poll_tg_login, start_tg_login
from .art_backdrop import BackdropAnimator, draw_brand_mark
from .config import (
    APP_BRAND,
    APP_VERSION,
    DEFAULT_HOTKEYS,
    DIRECT_PROVIDERS,
    GEMINI_FREE_API_URL,
    GEMINI_FREE_GUIDE_HTML,
    STEALTH_TITLE,
    normalize_config,
)
from .hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    MOUSE_MIDDLE,
    MOUSE_RIGHT,
    MOUSE_X1,
    MOUSE_X2,
    VK_TO_CANONICAL,
    build_bindings,
    format_combo,
    parse_hotkey,
)
from .pixel_fx import PIXEL_GLYPHS, UI_GLYPHS, PixelDissolveOverlay, TextScrambleGroup
from .prompts import SUBJECT_LABELS
from .winapi import apply_capture_stealth

_QT_KEY_TO_VK: dict[int, int] = {
    int(QtCore.Qt.Key.Key_Space): 0x20,
    int(QtCore.Qt.Key.Key_Return): 0x0D,
    int(QtCore.Qt.Key.Key_Enter): 0x0D,
    int(QtCore.Qt.Key.Key_Tab): 0x09,
    int(QtCore.Qt.Key.Key_Backspace): 0x08,
    int(QtCore.Qt.Key.Key_Insert): 0x2D,
    int(QtCore.Qt.Key.Key_Delete): 0x2E,
    int(QtCore.Qt.Key.Key_Home): 0x24,
    int(QtCore.Qt.Key.Key_End): 0x23,
    int(QtCore.Qt.Key.Key_PageUp): 0x21,
    int(QtCore.Qt.Key.Key_PageDown): 0x22,
    int(QtCore.Qt.Key.Key_Left): 0x25,
    int(QtCore.Qt.Key.Key_Up): 0x26,
    int(QtCore.Qt.Key.Key_Right): 0x27,
    int(QtCore.Qt.Key.Key_Down): 0x28,
    int(QtCore.Qt.Key.Key_CapsLock): 0x14,
    int(QtCore.Qt.Key.Key_Pause): 0x13,
    int(QtCore.Qt.Key.Key_Print): 0x2C,
    int(QtCore.Qt.Key.Key_QuoteLeft): 0xC0,
    int(QtCore.Qt.Key.Key_AsciiTilde): 0xC0,
    int(QtCore.Qt.Key.Key_Minus): 0xBD,
    int(QtCore.Qt.Key.Key_Equal): 0xBB,
    int(QtCore.Qt.Key.Key_BracketLeft): 0xDB,
    int(QtCore.Qt.Key.Key_BracketRight): 0xDD,
    int(QtCore.Qt.Key.Key_Backslash): 0xDC,
    int(QtCore.Qt.Key.Key_Semicolon): 0xBA,
    int(QtCore.Qt.Key.Key_Apostrophe): 0xDE,
    int(QtCore.Qt.Key.Key_Comma): 0xBC,
    int(QtCore.Qt.Key.Key_Period): 0xBE,
    int(QtCore.Qt.Key.Key_Slash): 0xBF,
}
for _fi in range(1, 25):
    _QT_KEY_TO_VK[int(getattr(QtCore.Qt.Key, f"Key_F{_fi}"))] = 0x70 + _fi - 1
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789":
    _QT_KEY_TO_VK[int(getattr(QtCore.Qt.Key, f"Key_{_ch}"))] = ord(_ch)

_QT_MOD_KEYS = {
    int(QtCore.Qt.Key.Key_Control),
    int(QtCore.Qt.Key.Key_Shift),
    int(QtCore.Qt.Key.Key_Alt),
    int(QtCore.Qt.Key.Key_AltGr),
    int(QtCore.Qt.Key.Key_Meta),
}


def _qt_mods_to_win(mods: QtCore.Qt.KeyboardModifier) -> int:
    out = 0
    if mods & QtCore.Qt.KeyboardModifier.ControlModifier:
        out |= MOD_CONTROL
    if mods & QtCore.Qt.KeyboardModifier.AltModifier:
        out |= MOD_ALT
    if mods & QtCore.Qt.KeyboardModifier.ShiftModifier:
        out |= MOD_SHIFT
    if mods & QtCore.Qt.KeyboardModifier.MetaModifier:
        out |= MOD_WIN
    return out


class _HotkeyCaptureButton(QtWidgets.QPushButton):
    """Интерактивная кнопка-рекордер: нажал -> нажал клавишу или кнопку мыши -> забиндилось."""

    def __init__(self, action: str, title: str, parent=None):
        super().__init__(parent)
        self.action = action
        self.action_title = title
        self._combo = ""
        self._recording = False
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self.setMinimumHeight(28)
        self.setMinimumWidth(124)
        self.setMaximumWidth(148)
        self.setToolTip("Нажмите, затем нажмите любую клавишу/комбинацию или кнопку мыши (СКМ / Mouse4 / Mouse5 / Alt+RMB)")

    def combo(self) -> str:
        return self._combo

    def text(self) -> str:  # Совместимость с тестами и сохранением конфига
        return self._combo

    def setText(self, val: str) -> None:
        self._combo = str(val or "").strip()
        if not self._recording:
            super().setText(self._combo or "—")

    def set_recording(self, active: bool, preview: str = "") -> None:
        self._recording = bool(active)
        if self._recording:
            super().setText(preview or "Жми клавишу / мышь…")
        else:
            super().setText(self._combo or "—")

_PROVIDER_KEYS = list(DIRECT_PROVIDERS.keys())
_SCOPE_ITEMS = [
    ("active_window", "Активное окно (рекомендуется — чётче формулы)"),
    ("active_monitor", "Активный монитор"),
    ("all_monitors", "Весь рабочий стол (все мониторы)"),
]


class _ActivateWorker(QtCore.QObject):
    finished = QtCore.Signal(bool, str, object)

    def __init__(self, server_url: str, license_key: str):
        super().__init__()
        self._server_url = server_url
        self._key = license_key

    def run(self) -> None:
        try:
            lic = activate_license(self._server_url, self._key)
            self.finished.emit(True, "Лицензия активна", lic)
        except APIError as exc:
            self.finished.emit(False, str(exc), None)
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, f"Ошибка: {exc}", None)


class _TgStartWorker(QtCore.QObject):
    finished = QtCore.Signal(bool, str, object)

    def __init__(self, server_url: str, username: str):
        super().__init__()
        self._server_url = server_url
        self._username = username

    def run(self) -> None:
        try:
            res = start_tg_login(self._server_url, self._username)
            self.finished.emit(True, "OK", res)
        except APIError as exc:
            self.finished.emit(False, str(exc), None)
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, f"Ошибка: {exc}", None)


class _TgPollWorker(QtCore.QObject):
    finished = QtCore.Signal(bool, str, object)

    def __init__(self, server_url: str, request_id: str):
        super().__init__()
        self._server_url = server_url
        self._request_id = request_id

    def run(self) -> None:
        try:
            res = poll_tg_login(self._server_url, self._request_id)
            self.finished.emit(True, "OK", res)
        except APIError as exc:
            self.finished.emit(False, str(exc), None)
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, f"Ошибка: {exc}", None)


class _DialogMark(QtWidgets.QWidget):
    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self._theme = theme_name

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        draw_brand_mark(p, QtCore.QRectF(1, 1, 16, 16), theme.get_palette(self._theme))


class SettingsDialog(QtWidgets.QDialog):
    """Скруглённый диалог настроек с вкладками, проверкой ключа и живым превью тем Void / Белая инверсия."""

    settings_saved = QtCore.Signal(dict, object)

    def __init__(self, cfg: dict[str, Any], license_info: dict[str, Any] | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Настройки — {STEALTH_TITLE}")
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self.resize(668, 578)

        self._cfg = copy.deepcopy(cfg)
        self._theme_name = "light" if str(self._cfg.get("ui", {}).get("theme", "dark")).lower() == "light" else "dark"
        self._lic = license_info
        self._drag_pos: QtCore.QPoint | None = None
        self._act_worker: _ActivateWorker | None = None
        self._tg_start_worker: _TgStartWorker | None = None
        self._tg_poll_worker: _TgPollWorker | None = None
        self._tg_req_id: str = ""
        self._tg_deep_link: str = ""
        self._tg_poll_busy: bool = False
        self._tg_poll_timer = QtCore.QTimer(self)
        self._tg_poll_timer.setInterval(1500)
        self._tg_poll_timer.timeout.connect(self._poll_tg_login)
        self._recording_action: str | None = None
        self._hk_action_btns: dict[str, QtWidgets.QPushButton] = {}
        self._muted_labels: list[QtWidgets.QLabel] = []

        self._bg_anim = BackdropAnimator(count=38, seed=9091)
        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(50)
        self._anim_timer.timeout.connect(self._tick_anim)
        self._scrambler = TextScrambleGroup(self, interval_ms=48)

        self._build_ui()
        self._dissolve = PixelDissolveOverlay(self, cell_size=6, theme_name=self._theme_name)
        self._load_values()
        self._apply_dialog_theme(self._theme_name)

    def _tick_anim(self) -> None:
        if self.isVisible():
            self._bg_anim.step(0.05)
            self.update()

    def _set_title_parts(self, brand_txt: str, meta_txt: str) -> None:
        p = theme.get_palette(self._theme_name)
        # Обязательно экранируем HTML-символы (<, >, &) из scramble-пула, иначе Qt ломает <span> и растягивает окно!
        safe_brand = html.escape(brand_txt)
        safe_meta = html.escape(meta_txt)
        self.title_lbl.setText(
            f"{safe_brand}  <span style='font-family:\"{theme.FONT_MONO_NAME}\",Consolas,monospace;"
            f"color:{p.text_muted};font-weight:400;font-size:10px;letter-spacing:0.8px;'>"
            f"{safe_meta}</span>"
        )

    def play_entrance_animation(self, *, mode: str = "materialize", swap_from_dark: bool | None = None) -> None:
        p = theme.get_palette(self._theme_name)
        tag = "VOID // 1-BIT" if p.is_dark else "INVERT // 1-BIT"
        meta_full = f"v{APP_VERSION} · {tag}"
        note_full = "maked by scandal099  ·  noitmo_config.json"
        cur = [APP_BRAND, meta_full]

        def _set_b(txt: str) -> None:
            cur[0] = txt
            self._set_title_parts(cur[0], cur[1])

        def _set_m(txt: str) -> None:
            cur[1] = txt
            self._set_title_parts(cur[0], cur[1])

        dur = 0.68 if mode == "materialize" else 0.52
        self._dissolve.play(
            mode=mode,
            duration=dur,
            cell_size=6,
            theme_name=self._theme_name,
            swap_from_dark=swap_from_dark,
        )
        self._scrambler.start("brand", APP_BRAND, _set_b, glyph_pool=PIXEL_GLYPHS, duration=1.20, delay=0.10, wave=0.40)
        self._scrambler.start("meta", meta_full, _set_m, glyph_pool=UI_GLYPHS, duration=1.12, delay=0.18, wave=0.45)
        self._scrambler.start("note", note_full, self.note_lbl.setText, glyph_pool=PIXEL_GLYPHS, duration=1.30, delay=0.22, wave=0.45)

    def set_entrance_progress(self, progress: float, *, tick: int = 4) -> None:
        p = max(0.0, min(1.0, float(progress)))
        self._dissolve.set_progress(min(1.0, p * 1.55), tick=tick)
        self._scrambler.set_progress(p, tick=tick)

    def finish_entrance_animation(self) -> None:
        self._dissolve.finish()
        self._scrambler.finish_all()

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        apply_capture_stealth(self, bool(self._cfg.get("ui", {}).get("exclude_from_capture", True)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.play_entrance_animation(mode="materialize")

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._stop_hotkey_record()
        self._tg_poll_timer.stop()
        self._anim_timer.stop()
        self.finish_entrance_animation()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._stop_hotkey_record()
        self._tg_poll_timer.stop()
        self._anim_timer.stop()
        self.finish_entrance_animation()
        super().closeEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._dissolve.sync_geometry()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = theme.get_palette(self._theme_name)
        self._bg_anim.paint(p, self.width(), self.height(), theme_name=self._theme_name, kind="dialog", radius=2.0)
        rect = self.rect().adjusted(1, 1, -1, -1)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal.border_strong), 1.0))
        p.drawRoundedRect(rect, 2, 2)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and event.position().y() <= 46:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None:
            self.move(event.globalPosition().toPoint() - self._drag_pos)

    def mouseReleaseEvent(self, _event: QtGui.QMouseEvent) -> None:
        self._drag_pos = None

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 16)
        root.setSpacing(12)

        # Заголовок (без квадратной иконки лого — только чистый пиксельный вордмарк)
        header = QtWidgets.QHBoxLayout()
        self.title_lbl = QtWidgets.QLabel()
        self.title_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.title_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        self.title_lbl.setMinimumHeight(24)
        close_btn = QtWidgets.QPushButton("✕")
        close_btn.setProperty("variant", "danger_ghost")
        close_btn.setFixedSize(30, 28)
        close_btn.clicked.connect(self.reject)
        header.addWidget(self.title_lbl, 1)
        header.addWidget(close_btn)
        root.addLayout(header)

        # Вкладки
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._build_account_tab(), "Аккаунт и API")
        self.tabs.addTab(self._build_capture_tab(), "Захват и точность")
        self.tabs.addTab(self._build_ui_tab(), "Дизайн и хоткеи")
        root.addWidget(self.tabs, 1)

        # Статус / ошибки + кнопки
        self.error_lbl = QtWidgets.QLabel("")
        self.error_lbl.setWordWrap(True)
        root.addWidget(self.error_lbl)

        footer = QtWidgets.QHBoxLayout()
        self.note_lbl = QtWidgets.QLabel("maked by scandal099  ·  noitmo_config.json")
        self.note_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.note_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Fixed)
        cancel_btn = QtWidgets.QPushButton("Отмена")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QtWidgets.QPushButton("Сохранить")
        save_btn.setProperty("variant", "primary")
        save_btn.setMinimumWidth(116)
        save_btn.clicked.connect(self._on_save)
        footer.addWidget(self.note_lbl, 1)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

    def _build_account_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        mode_row = QtWidgets.QHBoxLayout()
        self.rb_server = QtWidgets.QRadioButton("Лицензионный ключ (сервер — без VPN в РФ)")
        self.rb_direct = QtWidgets.QRadioButton("Свой API-ключ (BYOK · 2500 ₽ навсегда)")
        self.rb_server.toggled.connect(self._update_mode_stack)
        mode_row.addWidget(self.rb_server)
        mode_row.addSpacing(10)
        mode_row.addWidget(self.rb_direct)
        mode_row.addStretch()
        lay.addLayout(mode_row)

        self.mode_stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.mode_stack, 1)

        # Страница 0: Вход по Telegram + резервный ключ + сервер
        srv_page = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(srv_page)
        sl.setContentsMargins(0, 4, 0, 0)
        sl.setSpacing(10)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)

        grid.addWidget(self._muted("Вход по Telegram"), 0, 0)
        tg_row = QtWidgets.QHBoxLayout()
        self.tg_user_edit = QtWidgets.QLineEdit()
        self.tg_user_edit.setPlaceholderText("@username или Telegram ID")
        self.tg_login_btn = QtWidgets.QPushButton("Войти через Telegram")
        self.tg_login_btn.setProperty("variant", "primary")
        self.tg_login_btn.clicked.connect(self._on_tg_login)
        self.tg_cancel_btn = QtWidgets.QPushButton("Отмена")
        self.tg_cancel_btn.setVisible(False)
        self.tg_cancel_btn.clicked.connect(self._cancel_tg_login)
        tg_row.addWidget(self.tg_user_edit, 1)
        tg_row.addWidget(self.tg_login_btn)
        tg_row.addWidget(self.tg_cancel_btn)
        grid.addLayout(tg_row, 0, 1)

        self.tg_status_lbl = QtWidgets.QLabel("")
        self.tg_status_lbl.setWordWrap(True)
        self.tg_status_lbl.setVisible(False)
        grid.addWidget(self.tg_status_lbl, 1, 0, 1, 2)

        grid.addWidget(self._muted("Ключ (резерв)"), 2, 0)
        key_row = QtWidgets.QHBoxLayout()
        self.license_edit = QtWidgets.QLineEdit()
        self.license_edit.setPlaceholderText("SL-XXXX-XXXX-XXXX (подставится сам после входа)")
        self.activate_btn = QtWidgets.QPushButton("Активировать")
        self.activate_btn.clicked.connect(self._on_activate)
        key_row.addWidget(self.license_edit, 1)
        key_row.addWidget(self.activate_btn)
        grid.addLayout(key_row, 2, 1)

        grid.addWidget(self._muted("Адрес сервера"), 3, 0)
        self.server_url_edit = QtWidgets.QLineEdit()
        self.server_url_edit.setPlaceholderText("https://no-itmo-scandal099.waw0.amvera.tech")
        grid.addWidget(self.server_url_edit, 3, 1)
        sl.addLayout(grid)

        self.lic_card = QtWidgets.QLabel("Введите ваш Telegram @username и подтвердите вход в боте @no_itmo_bot.")
        self.lic_card.setWordWrap(True)
        sl.addWidget(self.lic_card)

        bot_row = QtWidgets.QHBoxLayout()
        self.tg_open_bot_btn = QtWidgets.QPushButton("Открыть @no_itmo_bot для подтверждения →")
        self.tg_open_bot_btn.setVisible(False)
        self.tg_open_bot_btn.clicked.connect(lambda: webbrowser.open(self._tg_deep_link or self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot")))
        bot_btn = QtWidgets.QPushButton("Шоп / Кабинет в Telegram-боте →")
        bot_btn.clicked.connect(lambda: webbrowser.open(self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot")))
        bot_row.addWidget(self.tg_open_bot_btn)
        bot_row.addWidget(bot_btn)
        bot_row.addStretch()
        sl.addLayout(bot_row)
        sl.addStretch()
        self.mode_stack.addWidget(srv_page)

        # Страница 1: Прямой API (BYOK — закрыт лицензией «Свой API · Навсегда» + РФ-хост без VPN)
        dir_page = QtWidgets.QWidget()
        dir_outer = QtWidgets.QVBoxLayout(dir_page)
        dir_outer.setContentsMargins(0, 4, 0, 0)
        dir_outer.setSpacing(10)

        # Плашка блокировки (показывается, пока не активирован BYOK-ключ)
        self.byok_lock_box = QtWidgets.QFrame()
        lock_lay = QtWidgets.QVBoxLayout(self.byok_lock_box)
        lock_lay.setContentsMargins(12, 10, 12, 10)
        lock_lay.setSpacing(8)
        self.byok_lock_lbl = QtWidgets.QLabel(
            "<b>ДОСТУП ЗАКРЫТ · Режим «Свой API» + РФ-хост без VPN</b><br>"
            "Оформите тариф <b>«Свой API · Навсегда» (2500 ₽)</b> в @no_itmo_bot и войдите через Telegram. "
            "В комплекте — наш РФ-хост для Google Gemini/OpenRouter (работает без VPN!) и гайд 0 ₽."
        )
        self.byok_lock_lbl.setWordWrap(True)
        lock_lay.addWidget(self.byok_lock_lbl)
        lock_btns = QtWidgets.QHBoxLayout()
        self.byok_buy_btn = QtWidgets.QPushButton("Купить доступ навсегда в боте ->")
        self.byok_buy_btn.setProperty("variant", "primary")
        self.byok_buy_btn.clicked.connect(lambda: webbrowser.open(self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot")))
        lock_btns.addWidget(self.byok_buy_btn)
        lock_btns.addStretch()
        lock_lay.addLayout(lock_btns)
        dir_outer.addWidget(self.byok_lock_box)

        # Панель быстрого пресета, РФ-хоста и гайда бесплатного Gemini (для владельцев BYOK)
        self.byok_tools_box = QtWidgets.QWidget()
        bt_outer = QtWidgets.QVBoxLayout(self.byok_tools_box)
        bt_outer.setContentsMargins(0, 0, 0, 0)
        bt_outer.setSpacing(6)
        bt_lay = QtWidgets.QHBoxLayout()
        bt_lay.setContentsMargins(0, 0, 0, 0)
        bt_lay.setSpacing(8)
        self.gemini_preset_btn = QtWidgets.QPushButton("Пресет: Gemini")
        self.gemini_preset_btn.setProperty("variant", "primary")
        self.gemini_preset_btn.clicked.connect(self._apply_free_gemini_preset)
        self.gemini_guide_btn = QtWidgets.QPushButton("Гайд: РФ-хост без VPN + 0 ₽ Gemini")
        self.gemini_guide_btn.clicked.connect(self._open_gemini_guide)
        bt_lay.addWidget(self.gemini_preset_btn)
        bt_lay.addWidget(self.gemini_guide_btn)
        bt_lay.addStretch()
        bt_outer.addLayout(bt_lay)
        self.chk_rf_host = QtWidgets.QCheckBox("Через наш РФ-хост NO ITMO (работает в РФ без VPN)")
        bt_outer.addWidget(self.chk_rf_host)
        dir_outer.addWidget(self.byok_tools_box)

        self.direct_form_box = QtWidgets.QWidget()
        dl = QtWidgets.QGridLayout(self.direct_form_box)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setHorizontalSpacing(10)
        dl.setVerticalSpacing(7)

        dl.addWidget(self._muted("Провайдер"), 0, 0)
        self.prov_combo = QtWidgets.QComboBox()
        for pk in _PROVIDER_KEYS:
            self.prov_combo.addItem(DIRECT_PROVIDERS[pk]["label"], pk)
        self.prov_combo.currentIndexChanged.connect(self._on_provider_changed)
        dl.addWidget(self.prov_combo, 0, 1)

        dl.addWidget(self._muted("API-ключ"), 1, 0)
        dk_row = QtWidgets.QHBoxLayout()
        self.direct_key_edit = QtWidgets.QLineEdit()
        self.direct_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.show_key_btn = QtWidgets.QPushButton("Показать")
        self.show_key_btn.setFixedWidth(78)
        self.show_key_btn.clicked.connect(self._toggle_key_echo)
        dk_row.addWidget(self.direct_key_edit, 1)
        dk_row.addWidget(self.show_key_btn)
        dl.addLayout(dk_row, 1, 1)

        dl.addWidget(self._muted("Base URL"), 2, 0)
        self.direct_url_edit = QtWidgets.QLineEdit()
        dl.addWidget(self.direct_url_edit, 2, 1)

        dl.addWidget(self._muted("Модель Fast (LOW)"), 3, 0)
        self.model_fast_edit = QtWidgets.QLineEdit()
        dl.addWidget(self.model_fast_edit, 3, 1)

        dl.addWidget(self._muted("Модель Pro (HIGH)"), 4, 0)
        self.model_pro_edit = QtWidgets.QLineEdit()
        dl.addWidget(self.model_pro_edit, 4, 1)

        dl.addWidget(self._muted("Модель Ultra"), 5, 0)
        self.model_ultra_edit = QtWidgets.QLineEdit()
        dl.addWidget(self.model_ultra_edit, 5, 1)
        self.model_bal_edit = self.model_fast_edit

        dir_outer.addWidget(self.direct_form_box)
        dir_outer.addStretch()
        self.mode_stack.addWidget(dir_page)
        return w

    def _build_capture_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)
        grid.setColumnMinimumWidth(0, 215)
        grid.setColumnStretch(1, 1)

        grid.addWidget(self._muted("Область захвата по F8"), 0, 0)
        self.scope_combo = QtWidgets.QComboBox()
        for val, lbl in _SCOPE_ITEMS:
            self.scope_combo.addItem(lbl, val)
        grid.addWidget(self.scope_combo, 0, 1)

        grid.addWidget(self._muted("Профиль предмета"), 1, 0)
        self.subject_combo = QtWidgets.QComboBox()
        for val, lbl in SUBJECT_LABELS.items():
            self.subject_combo.addItem(lbl, val)
        grid.addWidget(self.subject_combo, 1, 1)

        grid.addWidget(self._muted("Макс. сторона снимка, px"), 2, 0)
        self.max_side_spin = QtWidgets.QSpinBox()
        self.max_side_spin.setRange(640, 2560)
        self.max_side_spin.setSingleStep(128)
        grid.addWidget(self.max_side_spin, 2, 1)

        grid.addWidget(self._muted("Качество JPEG (4:4:4), %"), 3, 0)
        self.quality_spin = QtWidgets.QSpinBox()
        self.quality_spin.setRange(55, 95)
        grid.addWidget(self.quality_spin, 3, 1)
        lay.addLayout(grid)

        self.chk_anchors = QtWidgets.QCheckBox("Показывать плавающие карточки ответов возле вопросов")
        self.chk_explain = QtWidgets.QCheckBox("Выводить краткие пояснения (в режимах Fast, Pro и Ultra)")
        self.chk_exclude = QtWidgets.QCheckBox(f"Исключать окна {APP_BRAND} из захвата экрана (чтобы не перекрывали снимок)")
        lay.addWidget(self.chk_anchors)
        lay.addWidget(self.chk_explain)
        lay.addWidget(self.chk_exclude)

        # Настройки Авто-режима (F6)
        self.auto_sec_title = QtWidgets.QLabel("Авто-режим (F6)")
        lay.addWidget(self.auto_sec_title)
        ag = QtWidgets.QGridLayout()
        ag.setHorizontalSpacing(12)
        ag.setVerticalSpacing(7)
        ag.setColumnMinimumWidth(0, 215)
        ag.setColumnStretch(1, 1)

        ag.addWidget(self._muted("Режим авто-скринов"), 0, 0)
        self.auto_mode_combo = QtWidgets.QComboBox()
        self.auto_mode_combo.addItem("Умный (при смене задания на экране)", "on_change")
        self.auto_mode_combo.addItem("По таймеру (каждые N сек после ответа)", "timer")
        ag.addWidget(self.auto_mode_combo, 0, 1)

        ag.addWidget(self._muted("Пауза после ответа (сек)"), 1, 0)
        self.auto_cooldown_spin = QtWidgets.QDoubleSpinBox()
        self.auto_cooldown_spin.setRange(1.0, 60.0)
        self.auto_cooldown_spin.setSingleStep(0.5)
        self.auto_cooldown_spin.setDecimals(1)
        self.auto_cooldown_spin.setToolTip("Через сколько секунд после ответа можно делать следующий скриншот")
        ag.addWidget(self.auto_cooldown_spin, 1, 1)

        ag.addWidget(self._muted("Интервал проверки (сек)"), 2, 0)
        self.auto_interval_spin = QtWidgets.QDoubleSpinBox()
        self.auto_interval_spin.setRange(0.5, 30.0)
        self.auto_interval_spin.setSingleStep(0.5)
        self.auto_interval_spin.setDecimals(1)
        self.auto_interval_spin.setToolTip("Как часто проверять экран в умном режиме (или задержка первого скрина)")
        ag.addWidget(self.auto_interval_spin, 2, 1)

        ag.addWidget(self._muted("Чувствительность экрана"), 3, 0)
        self.auto_diff_spin = QtWidgets.QDoubleSpinBox()
        self.auto_diff_spin.setRange(0.5, 15.0)
        self.auto_diff_spin.setSingleStep(0.2)
        self.auto_diff_spin.setDecimals(1)
        self.auto_diff_spin.setToolTip("Чем меньше число — тем быстрее реагирует на смену вопроса (рекомендуется 2.5–4.0)")
        ag.addWidget(self.auto_diff_spin, 3, 1)

        lay.addLayout(ag)
        lay.addStretch()
        return w

    def _build_ui_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        # Переключатель двух авторских тем
        lay.addWidget(self._muted("Визуальная тема (мгновенное переключение)"))
        theme_row = QtWidgets.QHBoxLayout()
        theme_row.setSpacing(10)

        self.btn_theme_dark = QtWidgets.QPushButton("ЧЁРНАЯ")
        self.btn_theme_dark.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_theme_dark.setMinimumHeight(40)
        self.btn_theme_dark.clicked.connect(lambda: self._apply_dialog_theme("dark"))

        self.btn_theme_light = QtWidgets.QPushButton("БЕЛАЯ")
        self.btn_theme_light.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_theme_light.setMinimumHeight(40)
        self.btn_theme_light.clicked.connect(lambda: self._apply_dialog_theme("light"))

        theme_row.addWidget(self.btn_theme_dark, 1)
        theme_row.addWidget(self.btn_theme_light, 1)
        lay.addLayout(theme_row)

        op_row = QtWidgets.QHBoxLayout()
        op_row.addWidget(self._muted("Непрозрачность окна"))
        self.opacity_slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
        self.opacity_slider.setRange(35, 100)
        self.opacity_lbl = QtWidgets.QLabel("95%")
        self.opacity_lbl.setFixedWidth(38)
        self.opacity_slider.valueChanged.connect(lambda v: self.opacity_lbl.setText(f"{v}%"))
        op_row.addWidget(self.opacity_slider, 1)
        op_row.addWidget(self.opacity_lbl)
        lay.addLayout(op_row)

        hk_head = QtWidgets.QHBoxLayout()
        self.hk_title = QtWidgets.QLabel("Горячие клавиши и мышь (нажми на пункт → нажми клавишу / СКМ / Mouse4 / Mouse5)")
        self.hk_title.setWordWrap(True)
        self.hk_reset_btn = QtWidgets.QPushButton("Сброс")
        self.hk_reset_btn.setFixedHeight(24)
        self.hk_reset_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.hk_reset_btn.setToolTip("Вернуть стандартные горячие клавиши")
        self.hk_reset_btn.clicked.connect(self._reset_default_hotkeys)
        hk_head.addWidget(self.hk_title, 1)
        hk_head.addWidget(self.hk_reset_btn)
        lay.addLayout(hk_head)

        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(7)
        self._hk_edits: dict[str, _HotkeyCaptureButton] = {}
        labels = [
            ("solve", "Решить экран"),
            ("snip", "Выделить область"),
            ("auto", "Авто-режим"),
            ("collapse", "Свернуть в капсулу"),
            ("click_through", "Клики сквозь текст"),
            ("toggle", "Скрыть / показать"),
            ("clear", "Очистить"),
            ("quit", "Выход"),
        ]
        for idx, (act, text) in enumerate(labels):
            r, c = divmod(idx, 2)
            act_btn = QtWidgets.QPushButton(text)
            act_btn.setFlat(True)
            act_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
            act_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            act_btn.setToolTip(f"Нажмите, чтобы назначить клавишу или кнопку мыши для «{text}»")
            act_btn.clicked.connect(lambda _c=False, a=act: self._start_hotkey_record(a))
            self._hk_action_btns[act] = act_btn
            grid.addWidget(act_btn, r, c * 2)

            cap_btn = _HotkeyCaptureButton(act, text)
            cap_btn.clicked.connect(lambda _c=False, a=act: self._start_hotkey_record(a))
            self._hk_edits[act] = cap_btn
            grid.addWidget(cap_btn, r, c * 2 + 1)
        lay.addLayout(grid)
        lay.addStretch()
        return w

    def _muted(self, text: str) -> QtWidgets.QLabel:
        lbl = QtWidgets.QLabel(text)
        self._muted_labels.append(lbl)
        return lbl

    # ------------------------------------------------------------------ Live Theme Styling

    def _apply_dialog_theme(self, theme_name: str) -> None:
        saved_size = self.size()
        prev_dark = self._theme_name == "dark"
        nxt = "light" if str(theme_name).lower() == "light" else "dark"
        changed = nxt != self._theme_name
        self._theme_name = nxt
        self._dissolve.set_theme(self._theme_name)
        p = theme.get_palette(self._theme_name)
        self.setStyleSheet(theme.build_global_qss(self._theme_name))
        tag = "VOID // 1-BIT" if p.is_dark else "INVERT // 1-BIT"
        self.title_lbl.setStyleSheet(f"font-family:{theme.FONT_PIXEL};font-size:16px;font-weight:700;letter-spacing:1.6px;")
        self._set_title_parts(APP_BRAND, f"v{APP_VERSION} · {tag}")
        self.error_lbl.setStyleSheet(f"color:{p.text_primary};font-weight:600;font-size:12px;")
        self.note_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL};color:{p.text_muted};background:transparent;"
            f"font-size:11px;letter-spacing:0.6px;"
        )
        self.hk_title.setStyleSheet(f"color:{p.text_secondary};font-weight:600;font-size:11.5px;margin-top:2px;")
        self.auto_sec_title.setStyleSheet(f"color:{p.text_primary};font-weight:700;font-size:12px;margin-top:4px;")
        for lbl in self._muted_labels:
            lbl.setStyleSheet(f"color:{p.text_secondary};font-size:12px;")
        self._style_hotkey_widgets()

        # Строго ЧБ пиксельные карточки выбора темы
        def _card_qss(active: bool, is_dark_card: bool) -> str:
            if is_dark_card:
                border = "#F5F5F5" if active else "#333333"
                bw = "2px" if active else "1px"
                return (
                    f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:#050505; color:#F5F5F5; border:{bw} solid {border}; "
                    f"border-radius:2px; padding:8px 12px; font-size:13px; font-weight:600; letter-spacing:1.2px; text-align:center; }}"
                    f"QPushButton:hover {{ background:#121212; border-color:#FFFFFF; }}"
                )
            border = "#080808" if active else "#BFBFBF"
            bw = "2px" if active else "1px"
            return (
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:#FAFAFA; color:#080808; border:{bw} solid {border}; "
                f"border-radius:2px; padding:8px 12px; font-size:13px; font-weight:600; letter-spacing:1.2px; text-align:center; }}"
                f"QPushButton:hover {{ background:#ECECEC; border-color:#080808; }}"
            )

        self.btn_theme_dark.setStyleSheet(_card_qss(self._theme_name == "dark", True))
        self.btn_theme_light.setStyleSheet(_card_qss(self._theme_name == "light", False))
        self.byok_lock_box.setStyleSheet(
            f"QFrame {{ background:{p.ans_card_bg}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; border-radius:2px; }}"
        )
        self.byok_lock_lbl.setStyleSheet(f"color:{p.ans_card_text}; background:transparent; border:none; font-size:12px;")
        self._render_license_card(self._lic)
        self._sync_byok_ui()
        if self.isVisible() and saved_size.width() >= 600 and self.size() != saved_size:
            self.resize(saved_size)
        if changed and self.isVisible():
            self.play_entrance_animation(mode="swap", swap_from_dark=prev_dark)
        self.update()

    # ------------------------------------------------------------------ Interactive Key & Mouse Hotkey Recorder

    def _style_hotkey_widgets(self) -> None:
        p = theme.get_palette(self._theme_name)
        act_qss = (
            f"QPushButton {{ background:transparent; border:none; color:{p.text_secondary}; "
            f"font-size:12px; text-align:left; padding:3px 2px; }}"
            f"QPushButton:hover {{ color:{p.text_primary}; text-decoration:underline; }}"
        )
        idle_cap_qss = (
            f"QPushButton {{ font-family:{theme.FONT_MONO}; background:{p.bg_input}; color:{p.text_primary}; "
            f"border:1px solid {p.border_strong}; border-radius:2px; padding:3px 8px; font-size:11.5px; font-weight:700; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_active}; }}"
        )
        rec_cap_qss = (
            f"QPushButton {{ font-family:{theme.FONT_MONO}; background:{p.accent}; color:{p.accent_fg}; "
            f"border:2px solid {p.accent}; border-radius:2px; padding:3px 6px; font-size:11px; font-weight:700; }}"
        )
        for act, btn in self._hk_action_btns.items():
            btn.setStyleSheet(act_qss)
        for act, cap in self._hk_edits.items():
            cap.setStyleSheet(rec_cap_qss if self._recording_action == act else idle_cap_qss)

    def _reset_default_hotkeys(self) -> None:
        self._stop_hotkey_record()
        for act, val in DEFAULT_HOTKEYS.items():
            if act in self._hk_edits:
                self._hk_edits[act].setText(val)
        self.error_lbl.setText("Горячие клавиши сброшены по умолчанию.")

    def _start_hotkey_record(self, action: str) -> None:
        if self._recording_action == action:
            self._stop_hotkey_record()
            return
        self._stop_hotkey_record()
        self._recording_action = action
        cap = self._hk_edits[action]
        cap.set_recording(True)
        self._style_hotkey_widgets()
        self.error_lbl.setText(
            f"Назначение «{cap.action_title}»: нажмите клавишу/комбинацию или кнопку мыши (СКМ / Mouse4 / Mouse5 / Alt+RMB). Esc — отмена."
        )
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _stop_hotkey_record(self) -> None:
        prev = self._recording_action
        self._recording_action = None
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        if prev and prev in self._hk_edits:
            self._hk_edits[prev].set_recording(False)
        self._style_hotkey_widgets()

    def _commit_recorded_combo(self, mods: int, vk: int) -> None:
        act = self._recording_action
        if not act or act not in self._hk_edits:
            return
        try:
            combo = format_combo(mods, vk)
            parse_hotkey(combo)
        except ValueError as exc:
            self.error_lbl.setText(str(exc))
            return
        # Проверяем дубликат среди остальных действий
        norm_new = parse_hotkey(combo)
        for other_act, other_btn in self._hk_edits.items():
            if other_act == act:
                continue
            try:
                if parse_hotkey(other_btn.text()) == norm_new:
                    self.error_lbl.setText(
                        f"Комбинация «{combo}» уже занята действием «{other_btn.action_title}». Выберите другую."
                    )
                    return
            except ValueError:
                pass
        cap = self._hk_edits[act]
        cap.setText(combo)
        self._stop_hotkey_record()
        self.error_lbl.setText(f"Назначено: {cap.action_title} → {combo}")

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if not self._recording_action:
            return super().eventFilter(obj, event)

        et = event.type()
        if et == QtCore.QEvent.Type.KeyPress and isinstance(event, QtGui.QKeyEvent):
            if event.isAutoRepeat():
                return True
            key = int(event.key())
            mods = _qt_mods_to_win(event.modifiers())
            if key == int(QtCore.Qt.Key.Key_Escape) and mods == 0:
                self._stop_hotkey_record()
                self.error_lbl.setText("")
                return True
            if key in _QT_MOD_KEYS:
                preview_parts = []
                if mods & MOD_CONTROL or key == int(QtCore.Qt.Key.Key_Control):
                    preview_parts.append("Ctrl")
                if mods & MOD_ALT or key in (int(QtCore.Qt.Key.Key_Alt), int(QtCore.Qt.Key.Key_AltGr)):
                    preview_parts.append("Alt")
                if mods & MOD_SHIFT or key == int(QtCore.Qt.Key.Key_Shift):
                    preview_parts.append("Shift")
                if mods & MOD_WIN or key == int(QtCore.Qt.Key.Key_Meta):
                    preview_parts.append("Win")
                self._hk_edits[self._recording_action].set_recording(True, "+".join(preview_parts) + "+…")
                return True

            vk = int(event.nativeVirtualKey())
            if vk not in VK_TO_CANONICAL:
                vk = _QT_KEY_TO_VK.get(key, 0)
            if vk in VK_TO_CANONICAL:
                self._commit_recorded_combo(mods, vk)
            else:
                self.error_lbl.setText("Эта клавиша не поддерживается — попробуйте другую или кнопку мыши.")
            return True

        if et == QtCore.QEvent.Type.MouseButtonPress and isinstance(event, QtGui.QMouseEvent):
            btn = event.button()
            mods = _qt_mods_to_win(event.modifiers())
            if btn == QtCore.Qt.MouseButton.MiddleButton:
                self._commit_recorded_combo(mods, MOUSE_MIDDLE)
                return True
            if btn == QtCore.Qt.MouseButton.BackButton:
                self._commit_recorded_combo(mods, MOUSE_X1)
                return True
            if btn == QtCore.Qt.MouseButton.ForwardButton:
                self._commit_recorded_combo(mods, MOUSE_X2)
                return True
            if btn == QtCore.Qt.MouseButton.RightButton:
                if mods == 0:
                    self.error_lbl.setText(
                        "ПКМ можно забиндить с модификатором (Alt+RMB / Ctrl+RMB / Shift+RMB). Без модификатора — Mouse4, Mouse5 или СКМ."
                    )
                else:
                    self._commit_recorded_combo(mods, MOUSE_RIGHT)
                return True
            if btn == QtCore.Qt.MouseButton.LeftButton:
                # Клик ЛКМ по другой строке хоткея переключает запись на неё; клик мимо — отменяет запись
                for act, cap in self._hk_edits.items():
                    if obj is cap or obj is self._hk_action_btns.get(act):
                        if act == self._recording_action:
                            self._stop_hotkey_record()
                            self.error_lbl.setText("")
                            return True
                        self._start_hotkey_record(act)
                        return True
                self._stop_hotkey_record()
                self.error_lbl.setText("")
                return False

        return super().eventFilter(obj, event)

    # ------------------------------------------------------------------ State

    def _load_values(self) -> None:
        c = self._cfg
        if c.get("connection_mode") == "direct":
            self.rb_direct.setChecked(True)
        else:
            self.rb_server.setChecked(True)
        self._update_mode_stack()

        self.server_url_edit.setText(c.get("server_url", ""))
        tg_u = str(c.get("tg_username", "") or "").strip().lstrip("@")
        self.tg_user_edit.setText(f"@{tg_u}" if tg_u else "")
        self.license_edit.setText(c.get("license_key", ""))
        self.license_edit.textChanged.connect(self._sync_byok_ui)
        self.chk_rf_host.setChecked(bool(c.get("use_rf_host", True)))
        self._render_license_card(self._lic)
        self._sync_byok_ui()

        pidx = self.prov_combo.findData(c.get("direct_provider", "gemini"))
        self.prov_combo.blockSignals(True)
        self.prov_combo.setCurrentIndex(max(0, pidx))
        self.prov_combo.blockSignals(False)
        self.direct_key_edit.setText(c.get("direct_api_key", ""))
        self.direct_url_edit.setText(c.get("direct_base_url", ""))
        self.model_fast_edit.setText(c.get("direct_model_fast", ""))
        self.model_pro_edit.setText(c.get("direct_model_pro", ""))
        self.model_ultra_edit.setText(c.get("direct_model_ultra", ""))

        sidx = self.scope_combo.findData(c.get("capture_scope", "active_window"))
        self.scope_combo.setCurrentIndex(max(0, sidx))
        sub_idx = self.subject_combo.findData(c.get("subject", "auto"))
        self.subject_combo.setCurrentIndex(max(0, sub_idx))
        self.max_side_spin.setValue(int(c.get("image_max_side", 1536)))
        self.quality_spin.setValue(int(c.get("jpeg_quality", 85)))
        self.chk_anchors.setChecked(bool(c.get("anchors_enabled", True)))
        self.chk_explain.setChecked(bool(c.get("with_explanations", True)))
        self.chk_exclude.setChecked(bool(c["ui"].get("exclude_from_capture", True)))
        am_idx = self.auto_mode_combo.findData(c.get("auto_mode", "on_change"))
        self.auto_mode_combo.setCurrentIndex(max(0, am_idx))
        self.auto_cooldown_spin.setValue(float(c.get("auto_cooldown", 3.0)))
        self.auto_interval_spin.setValue(float(c.get("auto_interval", 1.2)))
        self.auto_diff_spin.setValue(float(c.get("auto_diff_threshold", 3.2)))

        self.opacity_slider.setValue(int(round(float(c["ui"].get("opacity", 0.95)) * 100)))
        for act, ed in self._hk_edits.items():
            ed.setText(str(c["hotkeys"].get(act, "")))

    def _update_mode_stack(self) -> None:
        self.mode_stack.setCurrentIndex(0 if self.rb_server.isChecked() else 1)

    def _on_provider_changed(self) -> None:
        pk = self.prov_combo.currentData()
        meta = DIRECT_PROVIDERS.get(pk)
        if not meta:
            return
        self.direct_url_edit.setText(meta["base_url"])
        self.model_fast_edit.setText(meta["model_fast"])
        self.model_pro_edit.setText(meta["model_pro"])
        self.model_ultra_edit.setText(meta["model_ultra"])

    def _toggle_key_echo(self) -> None:
        if self.direct_key_edit.echoMode() == QtWidgets.QLineEdit.EchoMode.Password:
            self.direct_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Normal)
            self.show_key_btn.setText("Скрыть")
        else:
            self.direct_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
            self.show_key_btn.setText("Показать")

    def _has_byok(self) -> bool:
        if not isinstance(self._lic, dict) or not bool(self._lic.get("allow_byok", False)):
            return False
        lic_key = str(self._lic.get("license_key", "") or "").strip().upper()
        cur_key = self.license_edit.text().strip().upper()
        if lic_key and cur_key and lic_key != cur_key:
            return False
        return True

    def _sync_byok_ui(self) -> None:
        unlocked = self._has_byok()
        self.byok_lock_box.setVisible(not unlocked)
        self.byok_tools_box.setVisible(unlocked)
        self.direct_form_box.setEnabled(unlocked)

    def _apply_free_gemini_preset(self) -> None:
        idx = self.prov_combo.findData("gemini")
        if idx >= 0:
            self.prov_combo.setCurrentIndex(idx)
            self._on_provider_changed()
        self.direct_key_edit.setFocus()

    def _build_gemini_guide_dialog(self) -> QtWidgets.QDialog:
        p = theme.get_palette(self._theme_name)
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle(f"Гайд: РФ-хост без VPN + бесплатный Gemini — {STEALTH_TITLE}")
        dlg.setModal(True)
        dlg.resize(560, 440)
        dlg.setStyleSheet(
            theme.build_global_qss(self._theme_name)
            + f"QDialog {{ background:{p.bg_base}; border:1px solid {p.border_strong}; }}"
        )
        lay = QtWidgets.QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        srv = (self.server_url_edit.text().strip() or self._cfg.get("server_url", "")).rstrip("/")
        host_url = f"{srv}/byok/gemini"
        host_row = QtWidgets.QHBoxLayout()
        host_lbl = QtWidgets.QLabel(f"<b>Ваш РФ-хост Gemini:</b> <code>{html.escape(host_url)}</code>")
        host_lbl.setWordWrap(True)
        host_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        host_lbl.setStyleSheet(f"color:{p.text_primary}; font-size:12px;")
        copy_host_btn = QtWidgets.QPushButton("Копировать хост")
        copy_host_btn.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(host_url))
        host_row.addWidget(host_lbl, 1)
        host_row.addWidget(copy_host_btn)
        lay.addLayout(host_row)

        body = QtWidgets.QLabel(GEMINI_FREE_GUIDE_HTML)
        body.setWordWrap(True)
        body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(
            f"background:{p.ans_card_bg}; color:{p.ans_card_text}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; padding:12px; font-size:12.5px; line-height:1.45;"
        )
        lay.addWidget(body, 1)
        row = QtWidgets.QHBoxLayout()
        open_btn = QtWidgets.QPushButton("Открыть aistudio.google.com/apikey →")
        open_btn.setProperty("variant", "primary")
        open_btn.clicked.connect(lambda: webbrowser.open(GEMINI_FREE_API_URL))
        ok_btn = QtWidgets.QPushButton("Понятно")
        ok_btn.clicked.connect(dlg.accept)
        row.addWidget(open_btn)
        row.addStretch()
        row.addWidget(ok_btn)
        lay.addLayout(row)
        apply_capture_stealth(dlg, bool(self._cfg.get("ui", {}).get("exclude_from_capture", True)))
        return dlg

    def _open_gemini_guide(self) -> None:
        if not self._has_byok():
            return
        dlg = self._build_gemini_guide_dialog()
        dlg.exec()

    def _render_license_card(self, lic: dict[str, Any] | None) -> None:
        p = theme.get_palette(self._theme_name)
        if not lic:
            self.lic_card.setStyleSheet(
                f"background:{p.bg_surface};border:1px solid {p.border};border-radius:8px;"
                f"padding:12px;color:{p.text_secondary};line-height:1.45;"
            )
            self.lic_card.setText("Введите ключ из Telegram-бота и нажмите «Активировать».")
            return
        exp = "Навсегда ♾" if lic.get("is_lifetime") else dt.datetime.fromtimestamp(float(lic.get("expires_at", 0))).strftime("%d.%m.%Y")
        ultra_left = int(lic.get("ultra_credits_left", 0))
        ultra_part = f" · Ultra: <b>{ultra_left}</b>" if ultra_left > 0 else ""
        byok_tag = " · <b>Свой API + РФ-хост ✓</b>" if lic.get("allow_byok") else ""
        # В светлой теме карточка активной лицензии — чистый ЧБ негатив, в тёмной — контрастная с белой рейкой
        self.lic_card.setStyleSheet(
            f"background:{p.ans_card_bg};border:1px solid {p.ans_card_border};"
            f"border-left:3px solid {p.ans_card_rail};border-radius:2px;"
            f"padding:12px;color:{p.ans_card_text};"
        )
        self.lic_card.setText(
            f"<b style='font-family:\"{theme.FONT_MONO_NAME}\",Consolas,monospace;color:{p.ans_card_text};'>✓ ДОСТУП АКТИВЕН</b> · "
            f"Тариф: <b>{lic.get('plan_title', lic.get('plan', ''))}</b>{byok_tag}<br>"
            f"Fast: <b>{lic.get('credits_left', 0)}</b> · "
            f"Pro: <b>{lic.get('pro_credits_left', 0)}</b>{ultra_part} · "
            f"До: <b>{exp}</b> · ПК: {lic.get('devices_used', 1)}/{lic.get('max_devices', 2)}"
        )

    def _on_tg_login(self) -> None:
        srv = self.server_url_edit.text().strip().rstrip("/")
        uname = self.tg_user_edit.text().strip()
        if not srv.startswith(("http://", "https://")):
            self.error_lbl.setText("Укажите корректный адрес сервера (http:// или https://).")
            return
        if not uname:
            self.error_lbl.setText("Введите ваш Telegram @username (или Telegram ID).")
            return
        self.error_lbl.setText("")
        self._cancel_tg_login()
        self.tg_login_btn.setEnabled(False)
        self.tg_login_btn.setText("Отправка…")
        worker = _TgStartWorker(srv, uname)
        worker.finished.connect(self._on_tg_start_done)
        self._tg_start_worker = worker
        threading.Thread(target=worker.run, name="v3-tg-start", daemon=True).start()

    def _on_tg_start_done(self, ok: bool, msg: str, res: Any) -> None:
        self.tg_login_btn.setEnabled(True)
        self.tg_login_btn.setText("Войти через Telegram")
        if not ok or not isinstance(res, dict):
            self.error_lbl.setText(msg)
            return
        self._tg_req_id = str(res.get("request_id") or "")
        self._tg_deep_link = str(res.get("deep_link") or "")
        code = str(res.get("code") or "----")
        bot_u = str(res.get("bot_username") or "no_itmo_bot")
        delivery = str(res.get("delivery") or "deeplink")
        p = theme.get_palette(self._theme_name)
        self.tg_status_lbl.setStyleSheet(
            f"background:{p.ans_card_bg}; color:{p.ans_card_text}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; padding:8px 10px; font-size:12px;"
        )
        if delivery == "push":
            self.tg_status_lbl.setText(
                f"<b>Запрос отправлен в @{bot_u}!</b> Код проверки: <b>{code}</b>.<br>"
                "Нажмите <b>«Подтвердить вход»</b> в боте или в Mini App (02 Кабинет) — ждём ответ…"
            )
            self.tg_open_bot_btn.setVisible(True)
        else:
            self.tg_status_lbl.setText(
                f"Вы ещё не запускали @{bot_u}. Код проверки: <b>{code}</b>.<br>"
                "Нажмите кнопку <b>«Открыть @no_itmo_bot»</b> ниже → Старт → «Подтвердить вход»."
            )
            self.tg_open_bot_btn.setVisible(True)
            if self._tg_deep_link:
                webbrowser.open(self._tg_deep_link)
        self.tg_status_lbl.setVisible(True)
        self.tg_cancel_btn.setVisible(True)
        self._tg_poll_timer.start()

    def _cancel_tg_login(self) -> None:
        self._tg_poll_timer.stop()
        self._tg_req_id = ""
        self._tg_poll_busy = False
        self.tg_cancel_btn.setVisible(False)
        self.tg_open_bot_btn.setVisible(False)
        self.tg_status_lbl.setVisible(False)

    def _poll_tg_login(self) -> None:
        if not self._tg_req_id or self._tg_poll_busy:
            return
        self._tg_poll_busy = True
        srv = self.server_url_edit.text().strip().rstrip("/")
        worker = _TgPollWorker(srv, self._tg_req_id)
        worker.finished.connect(self._on_tg_poll_done)
        self._tg_poll_worker = worker
        threading.Thread(target=worker.run, name="v3-tg-poll", daemon=True).start()

    def _on_tg_poll_done(self, ok: bool, _msg: str, res: Any) -> None:
        self._tg_poll_busy = False
        if not ok or not isinstance(res, dict) or not self._tg_req_id:
            return
        status = str(res.get("status") or "pending")
        if status == "pending":
            return
        self._tg_poll_timer.stop()
        self._tg_req_id = ""
        self.tg_cancel_btn.setVisible(False)
        self.tg_open_bot_btn.setVisible(False)
        if status == "approved" and isinstance(res.get("license"), dict):
            lic = res["license"]
            self._lic = lic
            self.license_edit.setText(str(lic.get("license_key") or ""))
            tg_u = (res.get("tg_user") or {}).get("username")
            if tg_u:
                self.tg_user_edit.setText(f"@{tg_u}")
            self._render_license_card(lic)
            self._sync_byok_ui()
            self.tg_status_lbl.setText("<b>✓ Вход через Telegram подтверждён!</b> Нажмите «Сохранить» ниже.")
            self.tg_status_lbl.setVisible(True)
            self.error_lbl.setText("")
        else:
            err = str(res.get("error") or "Вход отклонён или время ожидания истекло.")
            self.tg_status_lbl.setVisible(False)
            self.error_lbl.setText(err)

    def _on_activate(self) -> None:
        srv = self.server_url_edit.text().strip()
        key = self.license_edit.text().strip().upper()
        if not srv.startswith(("http://", "https://")):
            self.error_lbl.setText("Укажите корректный адрес сервера (http:// или https://).")
            return
        if not key:
            self.error_lbl.setText("Введите лицензионный ключ.")
            return
        self.error_lbl.setText("")
        self.activate_btn.setEnabled(False)
        self.activate_btn.setText("Проверка…")
        worker = _ActivateWorker(srv, key)
        worker.finished.connect(self._on_activate_done)
        self._act_worker = worker
        threading.Thread(target=worker.run, name="v3-activate", daemon=True).start()

    def _on_activate_done(self, ok: bool, msg: str, lic: Any) -> None:
        self.activate_btn.setEnabled(True)
        self.activate_btn.setText("Активировать")
        if ok and isinstance(lic, dict):
            self._lic = lic
            self._render_license_card(lic)
            self._sync_byok_ui()
            self.error_lbl.setText("")
        else:
            self.error_lbl.setText(msg)

    def _on_save(self) -> None:
        self.error_lbl.setText("")
        new_cfg = copy.deepcopy(self._cfg)
        new_cfg["connection_mode"] = "server" if self.rb_server.isChecked() else "direct"
        new_cfg["server_url"] = self.server_url_edit.text().strip().rstrip("/")
        new_cfg["tg_username"] = self.tg_user_edit.text().strip().lstrip("@")
        new_cfg["license_key"] = self.license_edit.text().strip().upper()
        new_cfg["use_rf_host"] = self.chk_rf_host.isChecked()
        new_cfg["direct_provider"] = self.prov_combo.currentData() or "gemini"
        new_cfg["direct_api_key"] = self.direct_key_edit.text().strip()
        new_cfg["direct_base_url"] = self.direct_url_edit.text().strip()
        new_cfg["direct_model_fast"] = self.model_fast_edit.text().strip()
        new_cfg["direct_model_balanced"] = self.model_fast_edit.text().strip()
        new_cfg["direct_model_pro"] = self.model_pro_edit.text().strip()
        new_cfg["direct_model_ultra"] = self.model_ultra_edit.text().strip()

        if new_cfg["connection_mode"] == "server":
            if not new_cfg["server_url"].startswith(("http://", "https://")):
                self.error_lbl.setText("Адрес сервера должен начинаться с http:// или https://")
                return
        else:
            if not self._has_byok():
                self.error_lbl.setText(
                    "Режим «Свой API» требует активированный ключ «Свой API · Навсегда» (2500 ₽)."
                )
                return
            if not new_cfg["direct_base_url"].startswith(("http://", "https://")):
                self.error_lbl.setText("Base URL должен начинаться с http:// или https://")
                return

        new_cfg["capture_scope"] = self.scope_combo.currentData() or "active_window"
        new_cfg["subject"] = self.subject_combo.currentData() or "auto"
        new_cfg["image_max_side"] = int(self.max_side_spin.value())
        new_cfg["jpeg_quality"] = int(self.quality_spin.value())
        new_cfg["anchors_enabled"] = self.chk_anchors.isChecked()
        new_cfg["with_explanations"] = self.chk_explain.isChecked()
        new_cfg["auto_mode"] = self.auto_mode_combo.currentData() or "on_change"
        new_cfg["auto_cooldown"] = round(float(self.auto_cooldown_spin.value()), 1)
        new_cfg["auto_interval"] = round(float(self.auto_interval_spin.value()), 1)
        new_cfg["auto_diff_threshold"] = round(float(self.auto_diff_spin.value()), 1)
        new_cfg["ui"]["exclude_from_capture"] = self.chk_exclude.isChecked()
        new_cfg["ui"]["opacity"] = round(self.opacity_slider.value() / 100.0, 2)
        new_cfg["ui"]["theme"] = self._theme_name
        self._stop_hotkey_record()
        for act, ed in self._hk_edits.items():
            val = ed.text().strip()
            if val:
                new_cfg["hotkeys"][act] = val

        _bindings, hk_errors = build_bindings(new_cfg["hotkeys"])
        if hk_errors:
            act, combo, reason = hk_errors[0]
            self.error_lbl.setText(f"Ошибка хоткея «{combo}» ({act}): {reason}")
            return

        normalized = normalize_config(new_cfg)
        self.settings_saved.emit(normalized, self._lic)
        self.accept()
