"""Окно настроек и активации лицензии NO ITMO v5 с живым переключением тем Void / Invert."""

from __future__ import annotations

import copy
import datetime as dt
import html
import sys
import threading
import webbrowser
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .api_client import APIError, fetch_profile
from .art_backdrop import BackdropAnimator, draw_brand_mark
from .audio_capture import AUDIO_SOURCE_LABELS
from .config import (
    APP_BRAND,
    APP_VERSION,
    DEFAULT_HOTKEYS,
    DIRECT_PROVIDERS,
    GEMINI_FREE_API_URL,
    GEMINI_FREE_GUIDE_HTML,
    STEALTH_TITLE,
    clear_saved_login,
    direct_api_key_for,
    normalize_config,
    save_config,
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
from .stealth_combo import StealthComboBox
from .stealth_input import StealthInputMixin, is_stealth_mode
from .winapi import apply_capture_stealth

# Временно скрываем вкладку/переключатель «Свой API» в клиенте (синхронно с BYOK_PLAN_ENABLED на сервере).
BYOK_UI_ENABLED: bool = False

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
    int(QtCore.Qt.Key.Key_Plus): 0x6B,
    int(QtCore.Qt.Key.Key_Asterisk): 0x6A,
}
_QT_KEYPAD_TO_VK: dict[int, int] = {
    int(QtCore.Qt.Key.Key_Plus): 0x6B,
    int(QtCore.Qt.Key.Key_Minus): 0x6D,
    int(QtCore.Qt.Key.Key_Asterisk): 0x6A,
    int(QtCore.Qt.Key.Key_Slash): 0x6F,
    int(QtCore.Qt.Key.Key_Period): 0x6E,
}
for _nd in range(10):
    _QT_KEYPAD_TO_VK[int(getattr(QtCore.Qt.Key, f"Key_{_nd}"))] = 0x60 + _nd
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


class _RefreshProfileWorker(QtCore.QObject):
    finished = QtCore.Signal(bool, str, object)

    def __init__(self, server_url: str, license_key: str):
        super().__init__()
        self._server_url = server_url
        self._key = license_key

    def run(self) -> None:
        try:
            lic = fetch_profile(self._server_url, self._key, timeout=(6, 10))
            self.finished.emit(True, "Баланс обновлён", lic)
        except APIError as exc:
            self.finished.emit(False, str(exc), exc.status_code)
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, f"Ошибка сети: {exc}", 0)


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


class _FramelessGuideDialog(StealthInputMixin, QtWidgets.QDialog):
    """Безрамочный 1-bit диалог гайда РФ-хоста и бесплатного Gemini (без системной полоски Windows сверху)."""

    def __init__(self, *, server_url: str, theme_name: str, exclude_from_capture: bool, parent=None):
        super().__init__(parent)
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self._exclude = bool(exclude_from_capture)
        self._drag_pos: QtCore.QPoint | None = None
        self._bg_anim = BackdropAnimator(count=24, seed=7102)

        self.setWindowTitle(STEALTH_TITLE)
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
        )
        self._init_stealth_input()
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(False)
        self.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        self.resize(664, 652)

        p = theme.get_palette(self._theme_name)
        self.setStyleSheet(theme.build_global_qss(self._theme_name))

        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 16)
        lay.setSpacing(10)

        # Фирменная 1-bit шапка вместо системного заголовка Windows
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(8)
        tag = "VOID // ГАЙД 0 ₽" if p.is_dark else "INVERT // ГАЙД 0 ₽"
        title_lbl = QtWidgets.QLabel(
            f"{html.escape(APP_BRAND)}  "
            f"<span style='font-family:\"{theme.FONT_MONO_NAME}\",Consolas,monospace;"
            f"color:{p.text_muted};font-weight:500;font-size:10.5px;letter-spacing:0.8px;'>"
            f"РФ-ХОСТ БЕЗ VPN · {tag}</span>"
        )
        title_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        title_lbl.setStyleSheet(f"font-family:{theme.FONT_PIXEL};font-size:15px;font-weight:700;color:{p.text_primary};")
        close_btn = QtWidgets.QPushButton("✕")
        close_btn.setProperty("variant", "danger_ghost")
        close_btn.setFixedSize(28, 26)
        close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.reject)
        hdr.addWidget(title_lbl, 1)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        srv = str(server_url or "").rstrip("/")
        host_url = f"{srv}/byok/gemini"
        host_box = QtWidgets.QFrame()
        host_box.setStyleSheet(
            f"QFrame {{ background:{p.bg_surface}; border:1px solid {p.border}; border-radius:2px; }}"
        )
        host_row = QtWidgets.QHBoxLayout(host_box)
        host_row.setContentsMargins(10, 7, 8, 7)
        host_row.setSpacing(8)
        host_lbl = QtWidgets.QLabel(f"<b>Ваш РФ-хост Gemini:</b> <code>{html.escape(host_url)}</code>")
        host_lbl.setWordWrap(True)
        host_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        host_lbl.setStyleSheet(f"color:{p.text_primary}; background:transparent; border:none; font-size:12px;")
        self._copy_host_btn = QtWidgets.QPushButton("Копировать хост")
        self._copy_host_btn.setFixedHeight(26)
        self._copy_host_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._copy_host_btn.clicked.connect(lambda: self._copy_host(host_url))
        host_row.addWidget(host_lbl, 1)
        host_row.addWidget(self._copy_host_btn)
        lay.addWidget(host_box)

        # Прокручиваемая карточка гайда (никогда не обрежется даже при 125–150% DPI Windows)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        scroll.setStyleSheet(
            f"QScrollArea {{ background:{p.ans_card_bg}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; border-radius:2px; }}"
            f"QScrollArea > QWidget > QWidget {{ background:transparent; }}"
        )
        body = QtWidgets.QLabel(GEMINI_FREE_GUIDE_HTML)
        body.setTextFormat(QtCore.Qt.TextFormat.RichText)
        body.setWordWrap(True)
        body.setAlignment(QtCore.Qt.AlignmentFlag.AlignTop | QtCore.Qt.AlignmentFlag.AlignLeft)
        body.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setStyleSheet(
            f"background:transparent; color:{p.ans_card_text}; border:none; "
            f"padding:10px 13px; font-size:12px; line-height:1.42;"
        )
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

        row = QtWidgets.QHBoxLayout()
        row.setSpacing(8)
        open_btn = QtWidgets.QPushButton("Открыть aistudio.google.com/apikey →")
        open_btn.setProperty("variant", "primary")
        open_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        open_btn.clicked.connect(lambda: webbrowser.open(GEMINI_FREE_API_URL))
        ok_btn = QtWidgets.QPushButton("Понятно")
        ok_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        ok_btn.clicked.connect(self.accept)
        row.addWidget(open_btn)
        row.addStretch()
        row.addWidget(ok_btn)
        lay.addLayout(row)

    def _copy_host(self, host_url: str) -> None:
        QtWidgets.QApplication.clipboard().setText(host_url)
        self._copy_host_btn.setText("Скопировано ✓")
        QtCore.QTimer.singleShot(1400, lambda: self._copy_host_btn.setText("Копировать хост"))

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._stealth_apply_win32()
        apply_capture_stealth(self, self._exclude)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._stealth_shutdown()
        super().hideEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme_name)
        self._bg_anim.paint(p, self.width(), self.height(), theme_name=self._theme_name, kind="dialog", radius=2.0)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal.border_strong), 1.0))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            selectable = isinstance(child, QtWidgets.QLabel) and bool(
                child.textInteractionFlags() & QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            )
            if event.position().y() <= 54 or (not selectable and (child is None or isinstance(child, (QtWidgets.QLabel, QtWidgets.QFrame)))):
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class SettingsDialog(StealthInputMixin, QtWidgets.QDialog):
    """Скруглённый диалог настроек с вкладками, проверкой ключа и живым превью тем Void / Белая инверсия."""

    settings_saved = QtCore.Signal(dict, object)
    logout_triggered = QtCore.Signal()

    def __init__(self, cfg: dict[str, Any], license_info: dict[str, Any] | None = None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(STEALTH_TITLE)
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.Dialog
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
        )
        self._init_stealth_input()
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(False)
        self.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        self.resize(668, 624)

        self._cfg = copy.deepcopy(cfg)
        self._theme_name = "light" if str(self._cfg.get("ui", {}).get("theme", "dark")).lower() == "light" else "dark"
        self._lic = copy.deepcopy(license_info) if isinstance(license_info, dict) else None
        self.logout_requested: bool = False
        self._drag_pos: QtCore.QPoint | None = None
        self._guide_dlg: QtWidgets.QDialog | None = None
        self._refresh_worker: _RefreshProfileWorker | None = None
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
        self._stealth_apply_win32()
        apply_capture_stealth(self, bool(self._cfg.get("ui", {}).get("exclude_from_capture", True)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self.play_entrance_animation(mode="materialize")

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._stealth_shutdown()
        self._hide_combo_popups()
        self._stop_hotkey_record()
        if self._guide_dlg is not None:
            self._guide_dlg.close()
            self._guide_dlg = None
        self._anim_timer.stop()
        self.finish_entrance_animation()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self._stealth_shutdown()
        self._hide_combo_popups()
        self._stop_hotkey_record()
        if self._guide_dlg is not None:
            self._guide_dlg.close()
            self._guide_dlg = None
        self._anim_timer.stop()
        self.finish_entrance_animation()
        super().closeEvent(event)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._hide_combo_popups()
        self._dissolve.sync_geometry()

    def _hide_combo_popups(self) -> None:
        for combo in (
            getattr(self, "prov_combo", None),
            getattr(self, "scope_combo", None),
            getattr(self, "subject_combo", None),
            getattr(self, "audio_source_combo", None),
            getattr(self, "auto_mode_combo", None),
        ):
            if combo is not None:
                try:
                    combo.hidePopup()
                except Exception:
                    pass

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
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            child = self.childAt(event.position().toPoint())
            selectable = isinstance(child, QtWidgets.QLabel) and bool(
                child.textInteractionFlags() & QtCore.Qt.TextInteractionFlag.TextSelectableByMouse
            )
            in_header = event.position().y() <= 54
            on_empty_bg = (
                not selectable
                and (
                    child is None
                    or isinstance(child, (QtWidgets.QLabel, QtWidgets.QFrame))
                    or type(child) is QtWidgets.QWidget
                )
            )
            if in_header or on_empty_bg:
                self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)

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
        self.tabs.addTab(self._build_account_tab(), "Аккаунт и API" if BYOK_UI_ENABLED else "Аккаунт")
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

        self.mode_row_widget = QtWidgets.QWidget()
        mode_row = QtWidgets.QHBoxLayout(self.mode_row_widget)
        mode_row.setContentsMargins(0, 0, 0, 0)
        self.rb_server = QtWidgets.QRadioButton("Лицензионный ключ (сервер — без VPN в РФ)")
        self.rb_direct = QtWidgets.QRadioButton("Свой API-ключ (временно закрыт)")
        self.rb_server.toggled.connect(self._update_mode_stack)
        mode_row.addWidget(self.rb_server)
        mode_row.addSpacing(10)
        mode_row.addWidget(self.rb_direct)
        mode_row.addStretch()
        self.mode_row_widget.setVisible(BYOK_UI_ENABLED)
        lay.addWidget(self.mode_row_widget)

        self.mode_stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.mode_stack, 1)

        # Страница 0: Чистая карточка аккаунта (без полей ввода юзернейма, ключа и сервера)
        srv_page = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(srv_page)
        sl.setContentsMargins(0, 6, 0, 0)
        sl.setSpacing(12)

        self.lic_card = QtWidgets.QLabel("")
        self.lic_card.setWordWrap(True)
        self.lic_card.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.lic_card.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        sl.addWidget(self.lic_card)

        # Компактная строка только для чтения с ключом и кнопкой копирования
        self.key_info_box = QtWidgets.QFrame()
        kb_lay = QtWidgets.QHBoxLayout(self.key_info_box)
        kb_lay.setContentsMargins(12, 8, 10, 8)
        kb_lay.setSpacing(10)
        self.key_value_lbl = QtWidgets.QLabel("")
        self.key_value_lbl.setTextInteractionFlags(QtCore.Qt.TextInteractionFlag.TextSelectableByMouse)
        self.copy_key_btn = QtWidgets.QPushButton("Копировать ключ")
        self.copy_key_btn.setFixedHeight(26)
        self.copy_key_btn.clicked.connect(self._copy_license_key)
        kb_lay.addWidget(self.key_value_lbl, 1)
        kb_lay.addWidget(self.copy_key_btn)
        sl.addWidget(self.key_info_box)

        bot_row = QtWidgets.QHBoxLayout()
        bot_row.setSpacing(8)
        self.refresh_btn = QtWidgets.QPushButton("Обновить баланс")
        self.refresh_btn.setProperty("variant", "primary")
        self.refresh_btn.clicked.connect(lambda: self._on_refresh_profile(silent=False))
        bot_btn = QtWidgets.QPushButton("Шоп / Продлить →")
        bot_btn.clicked.connect(lambda: webbrowser.open(u) if str(u := self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot")).startswith("https://") else None)
        self.logout_btn = QtWidgets.QPushButton("Выйти из аккаунта")
        self.logout_btn.setToolTip("Выйти из аккаунта и вернуться на экран входа")
        self.logout_btn.clicked.connect(self._on_logout)
        bot_row.addWidget(self.refresh_btn)
        bot_row.addWidget(bot_btn)
        bot_row.addStretch()
        bot_row.addWidget(self.logout_btn)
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
            "<b>РЕЖИМ «СВОЙ API» ВРЕМЕННО ОТКЛЮЧЁН</b><br>"
            "Используйте серверные подписки и пакеты решений в <b>@no_itmo_bot</b> — "
            "они работают в РФ без VPN и без настройки API-ключей."
        )
        self.byok_lock_lbl.setWordWrap(True)
        lock_lay.addWidget(self.byok_lock_lbl)
        lock_btns = QtWidgets.QHBoxLayout()
        self.byok_buy_btn = QtWidgets.QPushButton("Открыть тарифы в боте ->")
        self.byok_buy_btn.setProperty("variant", "primary")
        self.byok_buy_btn.clicked.connect(lambda: webbrowser.open(u) if str(u := self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot")).startswith("https://") else None)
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
        self.byok_unlimited_lbl = QtWidgets.QLabel("")
        self.byok_unlimited_lbl.setWordWrap(True)
        bt_outer.addWidget(self.byok_unlimited_lbl)
        dir_outer.addWidget(self.byok_tools_box)

        self.direct_form_box = QtWidgets.QWidget()
        dl = QtWidgets.QGridLayout(self.direct_form_box)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setHorizontalSpacing(10)
        dl.setVerticalSpacing(7)

        dl.addWidget(self._muted("Провайдер"), 0, 0)
        self.prov_combo = StealthComboBox()
        for pk in _PROVIDER_KEYS:
            self.prov_combo.addItem(DIRECT_PROVIDERS[pk]["label"], pk)
        self.prov_combo.currentIndexChanged.connect(self._on_provider_changed)
        dl.addWidget(self.prov_combo, 0, 1)

        dl.addWidget(self._muted("API-ключ"), 1, 0)
        dk_row = QtWidgets.QHBoxLayout()
        self.direct_key_edit = QtWidgets.QLineEdit()
        self.direct_key_edit.setEchoMode(QtWidgets.QLineEdit.EchoMode.Password)
        self.direct_key_edit.setPlaceholderText("API-ключ (можно 2–3 ключа Gemini через запятую для ротации)")
        self.direct_key_edit.setToolTip(
            "Вставьте ключ Google AI Studio (AIza…), OpenRouter (sk-or-…) или несколько ключей через запятую "
            "для автоматической ротации на gemini-helium при пиковой нагрузке."
        )
        self.direct_key_edit.textChanged.connect(self._on_direct_key_changed)
        self.show_key_btn = QtWidgets.QPushButton("Показать")
        self.show_key_btn.setFixedWidth(78)
        self.show_key_btn.clicked.connect(self._toggle_key_echo)
        dk_row.addWidget(self.direct_key_edit, 1)
        dk_row.addWidget(self.show_key_btn)
        dl.addLayout(dk_row, 1, 1)

        dl.addWidget(self._muted("Base URL"), 2, 0)
        self.direct_url_edit = QtWidgets.QLineEdit()
        dl.addWidget(self.direct_url_edit, 2, 1)

        dl.addWidget(self._muted("Модель Fast (MEDIUM)"), 3, 0)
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
        self.scope_combo = StealthComboBox()
        for val, lbl in _SCOPE_ITEMS:
            self.scope_combo.addItem(lbl, val)
        grid.addWidget(self.scope_combo, 0, 1)

        grid.addWidget(self._muted("Профиль предмета"), 1, 0)
        self.subject_combo = StealthComboBox()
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

        grid.addWidget(self._muted("Источник звука («Слушать»)"), 4, 0)
        self.audio_source_combo = StealthComboBox()
        for val, lbl in AUDIO_SOURCE_LABELS.items():
            self.audio_source_combo.addItem(lbl, val)
        grid.addWidget(self.audio_source_combo, 4, 1)
        lay.addLayout(grid)

        self.chk_anchors = QtWidgets.QCheckBox("Показывать плавающие карточки ответов возле вопросов")
        self.chk_explain = QtWidgets.QCheckBox("Выводить краткие пояснения (в режимах Fast, Pro и Ultra)")
        self.chk_exclude = QtWidgets.QCheckBox(
            f"Режим невидимости — скрывать окна {APP_BRAND} на захвате экрана, записи и скриншотах"
        )
        self.chk_exclude.toggled.connect(self._sync_stealth_warning)
        self.stealth_warn_lbl = QtWidgets.QLabel("")
        self.stealth_warn_lbl.setWordWrap(True)
        lay.addWidget(self.chk_anchors)
        lay.addWidget(self.chk_explain)
        lay.addWidget(self.chk_exclude)
        lay.addWidget(self.stealth_warn_lbl)

        # Настройки Авто-режима (F6)
        self.auto_sec_title = QtWidgets.QLabel("Авто-режим (F6)")
        lay.addWidget(self.auto_sec_title)
        ag = QtWidgets.QGridLayout()
        ag.setHorizontalSpacing(12)
        ag.setVerticalSpacing(7)
        ag.setColumnMinimumWidth(0, 215)
        ag.setColumnStretch(1, 1)

        ag.addWidget(self._muted("Режим авто-скринов"), 0, 0)
        self.auto_mode_combo = StealthComboBox()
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
            ("listen", "Слушать аудио"),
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
        self.key_info_box.setStyleSheet(
            f"QFrame {{ background:{p.bg_surface}; border:1px solid {p.border}; border-radius:2px; }}"
        )
        self.key_value_lbl.setStyleSheet(
            f"font-family:{theme.FONT_MONO}; color:{p.text_secondary}; background:transparent; border:none; font-size:11.5px;"
        )
        self.byok_lock_box.setStyleSheet(
            f"QFrame {{ background:{p.ans_card_bg}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; border-radius:2px; }}"
        )
        self.byok_lock_lbl.setStyleSheet(f"color:{p.ans_card_text}; background:transparent; border:none; font-size:12px;")
        self._render_license_card(self._lic)
        self._sync_byok_ui()
        self._sync_stealth_warning()
        for combo in (
            self.prov_combo,
            self.scope_combo,
            self.subject_combo,
            self.audio_source_combo,
            self.auto_mode_combo,
        ):
            combo.set_menu_theme(self._theme_name)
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

            is_keypad = bool(event.modifiers() & QtCore.Qt.KeyboardModifier.KeypadModifier)
            if sys.platform == "darwin":
                # На macOS nativeVirtualKey() возвращает Carbon-коды (F8=0x64 != Win32 0x77),
                # поэтому сначала берём точный Qt.Key!
                vk = _QT_KEYPAD_TO_VK.get(key, 0) if is_keypad else 0
                if vk not in VK_TO_CANONICAL:
                    vk = _QT_KEY_TO_VK.get(key, 0)
            else:
                vk = int(event.nativeVirtualKey())
                if vk not in VK_TO_CANONICAL:
                    vk = (_QT_KEYPAD_TO_VK.get(key, 0) if is_keypad else 0) or _QT_KEY_TO_VK.get(key, 0)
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
        if BYOK_UI_ENABLED and c.get("connection_mode") == "direct":
            self.rb_direct.setChecked(True)
        else:
            self.rb_server.setChecked(True)
        self._update_mode_stack()

        self.chk_rf_host.setChecked(bool(c.get("use_rf_host", True)))
        self._render_license_card(self._lic)
        self._sync_byok_ui()
        self._sync_stealth_warning()

        pidx = self.prov_combo.findData(c.get("direct_provider", "gemini"))
        self.prov_combo.blockSignals(True)
        self.prov_combo.setCurrentIndex(max(0, pidx))
        self.prov_combo.blockSignals(False)
        self.direct_key_edit.blockSignals(True)
        self.direct_key_edit.setText(c.get("direct_api_key", ""))
        self.direct_key_edit.blockSignals(False)
        self.direct_url_edit.setText(c.get("direct_base_url", ""))
        self.model_fast_edit.setText(c.get("direct_model_fast", ""))
        self.model_pro_edit.setText(c.get("direct_model_pro", ""))
        self.model_ultra_edit.setText(c.get("direct_model_ultra", ""))
        self._sync_byok_ui()
        self._render_license_card(self._lic)

        sidx = self.scope_combo.findData(c.get("capture_scope", "active_window"))
        self.scope_combo.setCurrentIndex(max(0, sidx))
        sub_idx = self.subject_combo.findData(c.get("subject", "auto"))
        self.subject_combo.setCurrentIndex(max(0, sub_idx))
        self.max_side_spin.setValue(int(c.get("image_max_side", 1920)))
        self.quality_spin.setValue(int(c.get("jpeg_quality", 90)))
        as_idx = self.audio_source_combo.findData(c.get("audio_source", "system"))
        self.audio_source_combo.setCurrentIndex(max(0, as_idx))
        self.chk_anchors.setChecked(bool(c.get("anchors_enabled", True)))
        self.chk_explain.setChecked(bool(c.get("with_explanations", True)))
        self.chk_exclude.setChecked(bool(c["ui"].get("exclude_from_capture", True)))
        self._sync_stealth_warning()
        am_idx = self.auto_mode_combo.findData(c.get("auto_mode", "on_change"))
        self.auto_mode_combo.setCurrentIndex(max(0, am_idx))
        self.auto_cooldown_spin.setValue(float(c.get("auto_cooldown", 3.0)))
        self.auto_interval_spin.setValue(float(c.get("auto_interval", 1.2)))
        self.auto_diff_spin.setValue(float(c.get("auto_diff_threshold", 3.2)))

        self.opacity_slider.setValue(int(round(float(c["ui"].get("opacity", 0.95)) * 100)))
        for act, ed in self._hk_edits.items():
            ed.setText(str(c["hotkeys"].get(act, "")))

    def _sync_stealth_warning(self, _checked: bool | None = None) -> None:
        if not hasattr(self, "stealth_warn_lbl") or not hasattr(self, "chk_exclude"):
            return
        p = theme.get_palette(self._theme_name)
        if self.chk_exclude.isChecked():
            self.stealth_warn_lbl.setText(
                "Все окна скрыты от захвата экрана (OBS, Discord, прокторинг). После перезапуска всегда включается автоматически."
            )
            self.stealth_warn_lbl.setStyleSheet(
                f"color:{p.text_muted}; background:transparent; border:none; font-size:11px; padding:0 2px;"
            )
        else:
            self.stealth_warn_lbl.setText(
                "⚠ РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН — окна видны на записи и захвате экрана! "
                "После перезапуска приложения невидимость включится снова автоматически."
            )
            self.stealth_warn_lbl.setStyleSheet(
                "background:#B91C1C; color:#FFFFFF; border:2px solid #FF4D4F; border-radius:2px; "
                "font-size:11.5px; font-weight:700; padding:6px 10px;"
            )

    def _update_mode_stack(self) -> None:
        if not BYOK_UI_ENABLED:
            if not self.rb_server.isChecked():
                self.rb_server.blockSignals(True)
                self.rb_server.setChecked(True)
                self.rb_server.blockSignals(False)
            self.mode_stack.setCurrentIndex(0)
        else:
            self.mode_stack.setCurrentIndex(0 if self.rb_server.isChecked() else 1)
        if hasattr(self, "lic_card"):
            self._render_license_card(self._lic)

    def _on_direct_key_changed(self, text: str) -> None:
        key = text.strip()
        if key:
            # Автоопределение провайдера по формату вставленного ключа
            detected: str | None = None
            if key.startswith("sk-or-"):
                detected = "openrouter"
            elif key.startswith("sk-ant-"):
                detected = "anthropic"
            elif key.startswith(("AIza", "AQ.")):
                detected = "gemini"
            elif key.startswith("sk-"):
                detected = "openai"
            if detected and self.prov_combo.currentData() != detected:
                idx = self.prov_combo.findData(detected)
                if idx >= 0:
                    self.prov_combo.setCurrentIndex(idx)
            if self._has_byok() and not self.rb_direct.isChecked():
                self.rb_direct.setChecked(True)
        self._sync_byok_unlimited_banner()
        self._render_license_card(self._lic)

    def _sync_byok_unlimited_banner(self) -> None:
        if not hasattr(self, "byok_unlimited_lbl"):
            return
        p = theme.get_palette(self._theme_name)
        has_key = bool(self.direct_key_edit.text().strip()) or bool(direct_api_key_for(self._cfg))
        if has_key:
            self.byok_unlimited_lbl.setText(
                "∞ БЕЗЛИМИТНЫЕ РЕШЕНИЯ АКТИВНЫ — запросы идут через ваш API-ключ, лимиты NO ITMO не списываются"
            )
            self.byok_unlimited_lbl.setStyleSheet(
                f"font-family:{theme.FONT_MONO}; background:{p.ans_card_bg}; color:{p.ans_card_text}; "
                f"border:1px solid {p.ans_card_border}; border-left:3px solid {p.ans_card_rail}; "
                f"border-radius:2px; padding:6px 10px; font-size:11px; font-weight:700;"
            )
        else:
            self.byok_unlimited_lbl.setText(
                "Вставьте свой API-ключ ниже — решения станут бесконечными (∞), без списания лимитов NO ITMO."
            )
            self.byok_unlimited_lbl.setStyleSheet(
                f"font-family:{theme.FONT_UI}; background:{p.bg_surface}; color:{p.text_secondary}; "
                f"border:1px solid {p.border}; border-radius:2px; padding:6px 10px; font-size:11.5px;"
            )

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
        cur_key = str(self._cfg.get("license_key", "") or "").strip().upper()
        if isinstance(self._lic, dict):
            if not bool(self._lic.get("allow_byok", False)):
                return False
            lic_key = str(self._lic.get("license_key", "") or "").strip().upper()
            if lic_key and cur_key and lic_key != cur_key:
                return False
            return True
        # Офлайн / пока профиль ещё грузится: сохраняем доступ для уже подтверждённой BYOK-сессии
        return bool(cur_key) and (
            bool(self._cfg.get("byok_verified", False))
            or self._cfg.get("connection_mode") == "direct"
        )

    def _sync_byok_ui(self) -> None:
        if hasattr(self, "mode_row_widget"):
            self.mode_row_widget.setVisible(BYOK_UI_ENABLED)
        unlocked = BYOK_UI_ENABLED and self._has_byok()
        self.byok_lock_box.setVisible(BYOK_UI_ENABLED and not unlocked)
        self.byok_tools_box.setVisible(unlocked)
        self.direct_form_box.setEnabled(unlocked)
        self._sync_byok_unlimited_banner()

    def _apply_free_gemini_preset(self) -> None:
        idx = self.prov_combo.findData("gemini")
        if idx >= 0:
            self.prov_combo.setCurrentIndex(idx)
            self._on_provider_changed()
        self.direct_key_edit.setFocus()

    def _build_gemini_guide_dialog(self) -> QtWidgets.QDialog:
        return _FramelessGuideDialog(
            server_url=str(self._cfg.get("server_url", "") or ""),
            theme_name=self._theme_name,
            exclude_from_capture=bool(self._cfg.get("ui", {}).get("exclude_from_capture", True)),
            parent=self,
        )

    def _open_gemini_guide(self) -> None:
        if not self._has_byok():
            return
        if self._guide_dlg is not None and self._guide_dlg.isVisible():
            self._guide_dlg.raise_()
            if not is_stealth_mode():
                self._guide_dlg.activateWindow()
            return
        dlg = self._build_gemini_guide_dialog()
        dlg.finished.connect(lambda _r=0: setattr(self, "_guide_dlg", None))
        self._guide_dlg = dlg
        dlg.show()
        dlg.raise_()
        if not is_stealth_mode():
            dlg.activateWindow()

    def _copy_license_key(self) -> None:
        key = str((self._lic or {}).get("license_key") or self._cfg.get("license_key") or "").strip()
        if not key:
            return
        QtWidgets.QApplication.clipboard().setText(key)
        self.copy_key_btn.setText("Скопировано ✓")
        QtCore.QTimer.singleShot(1400, lambda: self.copy_key_btn.setText("Копировать ключ"))

    def _render_license_card(self, lic: dict[str, Any] | None) -> None:
        p = theme.get_palette(self._theme_name)
        key = str((lic or {}).get("license_key") or self._cfg.get("license_key") or "").strip().upper()
        tg_u = str((lic or {}).get("tg_username") or self._cfg.get("tg_username") or "").strip().lstrip("@")
        tg_first = str((lic or {}).get("tg_first_name") or "").strip()
        tg_id = (lic or {}).get("telegram_user_id")
        if tg_u:
            user_disp = f"@{html.escape(tg_u)}"
        elif tg_first:
            user_disp = html.escape(tg_first)
        elif tg_id:
            user_disp = f"TG ID {html.escape(str(tg_id))}"
        else:
            user_disp = "Лицензия активна"

        if key:
            self.key_value_lbl.setText(f"Ключ: {key}")
            self.key_info_box.setVisible(True)
        else:
            self.key_info_box.setVisible(False)

        if not lic:
            self.lic_card.setStyleSheet(
                f"background:{p.ans_card_bg};border:1px solid {p.ans_card_border};"
                f"border-left:3px solid {p.ans_card_rail};border-radius:2px;"
                f"padding:14px;color:{p.ans_card_text};line-height:1.55;"
            )
            self.lic_card.setText(
                f"<b style='font-family:\"{theme.FONT_MONO_NAME}\",Consolas,monospace;color:{p.ans_card_text};'>АККАУНТ · {user_disp}</b><br>"
                "Данные баланса загружаются… Нажмите «Обновить баланс», чтобы получить актуальные остатки."
            )
            return

        exp = "Навсегда ♾" if lic.get("is_lifetime") else dt.datetime.fromtimestamp(float(lic.get("expires_at", 0))).strftime("%d.%m.%Y")
        fast_left = int(lic.get("credits_left", 0))
        pro_left = int(lic.get("pro_credits_left", 0))
        ultra_left = int(lic.get("ultra_credits_left", 0))
        ultra_part = f"  ·  Ultra: <b>{ultra_left}</b>" if ultra_left > 0 else ""
        byok_tag = " · <b>Свой API + РФ-хост ✓</b>" if lic.get("allow_byok") else ""
        plan_title = html.escape(str(lic.get("plan_title") or lic.get("plan") or "Активен"))
        entered_key = (
            self.direct_key_edit.text().strip()
            if hasattr(self, "direct_key_edit")
            else str(self._cfg.get("direct_api_key", "") or "").strip()
        )
        using_own_api = (
            bool(lic.get("allow_byok"))
            and bool(entered_key or direct_api_key_for(self._cfg))
            and (self.rb_direct.isChecked() if hasattr(self, "rb_direct") else self._cfg.get("connection_mode") == "direct")
        )
        if using_own_api:
            quota_html = (
                f"<div style='margin-top:4px;font-size:13px;'>"
                f"Решения: <b>∞ Безлимит (Свой API)</b></div>"
                f"<div style='margin-top:2px;font-size:11px;opacity:0.82;'>"
                f"Серверный резерв (не тратится): Fast {fast_left} · Pro {pro_left}{ultra_part}</div>"
            )
        else:
            quota_html = (
                f"<div style='margin-top:4px;font-size:13px;'>"
                f"Осталось решений — Fast: <b>{fast_left}</b>  ·  Pro: <b>{pro_left}</b>{ultra_part}</div>"
            )

        self.lic_card.setStyleSheet(
            f"background:{p.ans_card_bg};border:1px solid {p.ans_card_border};"
            f"border-left:3px solid {p.ans_card_rail};border-radius:2px;"
            f"padding:14px;color:{p.ans_card_text};line-height:1.6;"
        )
        self.lic_card.setText(
            f"<div style='font-family:\"{theme.FONT_MONO_NAME}\",Consolas,monospace;font-size:13px;font-weight:700;color:{p.ans_card_text};'>"
            f"✓ {user_disp}</div>"
            f"<div style='margin-top:6px;font-size:12.5px;'>Тариф: <b>{plan_title}</b>{byok_tag}</div>"
            f"{quota_html}"
            f"<div style='margin-top:4px;font-size:11.5px;opacity:0.85;'>"
            f"Действует до: <b>{exp}</b>  ·  Устройства: <b>{lic.get('devices_used', 1)}/{lic.get('max_devices', 2)}</b></div>"
        )

    def _on_refresh_profile(self, *, silent: bool = False) -> None:
        srv = str(self._cfg.get("server_url", "") or "").strip().rstrip("/")
        key = str(self._cfg.get("license_key", "") or "").strip().upper()
        if not srv or not key:
            if not silent:
                self.error_lbl.setText("Нет активной сессии — выйдите и войдите заново.")
            return
        if not silent:
            self.error_lbl.setText("")
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("Обновление…")
        worker = _RefreshProfileWorker(srv, key)
        worker.finished.connect(lambda ok, msg, payload, s=silent: self._on_refresh_done(ok, msg, payload, silent=s))
        self._refresh_worker = worker
        threading.Thread(target=worker.run, name="v4-refresh-profile", daemon=True).start()

    def _on_refresh_done(self, ok: bool, msg: str, payload: Any, *, silent: bool = False) -> None:
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("Обновить баланс")
        if ok and isinstance(payload, dict):
            self._lic = payload
            tg_u = str(payload.get("tg_username") or "").strip().lstrip("@")
            byok_ok = bool(payload.get("allow_byok", False))
            self._cfg["byok_verified"] = byok_ok
            if not byok_ok and self._cfg.get("connection_mode") == "direct":
                self._cfg["connection_mode"] = "server"
                self.rb_server.setChecked(True)
                self._update_mode_stack()
            if tg_u:
                self._cfg["tg_username"] = tg_u
            try:
                save_config(self._cfg)
            except OSError:
                pass
            self._render_license_card(payload)
            self._sync_byok_ui()
            if not silent:
                self.error_lbl.setText("")
        else:
            if isinstance(payload, int) and payload in (401, 403):
                self._on_logout()
                return
            if not silent:
                self.error_lbl.setText(msg)

    def _on_logout(self) -> None:
        self._lic = None
        self._cfg = clear_saved_login(self._cfg)
        self.logout_requested = True
        self.logout_triggered.emit()
        self.accept()

    def _on_save(self) -> None:
        self.error_lbl.setText("")
        new_cfg = copy.deepcopy(self._cfg)
        new_cfg["connection_mode"] = (
            ("server" if self.rb_server.isChecked() else "direct") if BYOK_UI_ENABLED else "server"
        )
        if isinstance(self._lic, dict):
            new_cfg["byok_verified"] = bool(self._lic.get("allow_byok", False))
            tg_u = str(self._lic.get("tg_username") or "").strip().lstrip("@")
            if tg_u:
                new_cfg["tg_username"] = tg_u
        new_cfg["use_rf_host"] = self.chk_rf_host.isChecked()
        new_cfg["direct_provider"] = self.prov_combo.currentData() or "gemini"
        new_cfg["direct_api_key"] = self.direct_key_edit.text().strip()
        new_cfg["direct_base_url"] = self.direct_url_edit.text().strip()
        new_cfg["direct_model_fast"] = self.model_fast_edit.text().strip()
        new_cfg["direct_model_balanced"] = self.model_fast_edit.text().strip()
        new_cfg["direct_model_pro"] = self.model_pro_edit.text().strip()
        new_cfg["direct_model_ultra"] = self.model_ultra_edit.text().strip()

        if new_cfg["connection_mode"] == "direct":
            if not self._has_byok():
                self.error_lbl.setText(
                    "Режим «Свой API» временно недоступен — переключитесь на «Лицензионный ключ (сервер)»."
                )
                return
            if not new_cfg["direct_api_key"] and not direct_api_key_for(new_cfg):
                self.error_lbl.setText(
                    "Вставьте ваш API-ключ (или переключитесь на «Лицензионный ключ»)."
                )
                self.direct_key_edit.setFocus()
                return
            if not new_cfg["direct_base_url"].startswith(("http://", "https://")):
                self.error_lbl.setText("Base URL должен начинаться с http:// или https://")
                return

        new_cfg["capture_scope"] = self.scope_combo.currentData() or "active_window"
        new_cfg["subject"] = self.subject_combo.currentData() or "auto"
        new_cfg["audio_source"] = self.audio_source_combo.currentData() or "system"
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
