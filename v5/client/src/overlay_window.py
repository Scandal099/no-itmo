"""Главное окно NO ITMO v5: плавающая Command Pill + раскрывающаяся панель с темами Void и Белая инверсия."""

from __future__ import annotations

import copy
import ctypes
import datetime as dt
import logging
import math
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from PIL import Image
from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .anchors import AnchoredAnswersManager, match_anchors_frame, parse_anchors
from .api_client import APIError, fetch_profile, stream_solve, warmup_connection
from .art_backdrop import BackdropAnimator, draw_brand_mark, draw_hud_reticle
from .audio_capture import AudioCaptureError, AudioRecorder, MAX_RECORD_SECONDS
from .capture import (
    ScreenCaptureBlockedError,
    ScreenCapturePermissionError,
    close_thread_mss,
    grab_gdi_srccopy,
    grab_print_window,
    grab_screen_scoped,
    is_frame_black,
    make_signature,
    prepare_capture,
    signature_diff,
)
from .config import (
    APP_BRAND,
    DEFAULT_HOTKEYS,
    STEALTH_TITLE,
    clear_saved_login,
    direct_api_key_for,
    history_path,
    is_configured,
    load_config,
    load_history,
    normalize_config,
    save_config,
    save_history,
)
from .hotkeys import HotkeyThread, build_bindings
from .markdown_render import (
    is_in_thinking_phase,
    render_answer_html,
    render_error_html,
    render_placeholder_html,
    strip_service_blocks,
)
from .pixel_fx import (
    PIXEL_GLYPHS,
    UI_GLYPHS,
    PixelDissolveOverlay,
    TextScrambleGroup,
    ease_out_cubic,
    scramble_answer_lines,
    scramble_trailing_text,
)
from .prompts import SUBJECT_LABELS
from .settings_dialog import SettingsDialog
from .snip_overlay import SnipOverlay
from .stealth_input import is_stealth_mode, stealth_router
from .winapi import (
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    apply_capture_stealth,
    bring_to_top,
    foreign_input_desktop_active,
    get_cursor_pos,
    is_window_visible,
    physical_to_logical_point,
    physical_to_logical_rect,
    set_exstyle_flag,
    show_window_no_activate,
    terminate_process,
    virtual_screen_bounds,
)

log = logging.getLogger("v4.ui")

PILL_HEIGHT = 48
MIN_EXPANDED_W = 704
MIN_EXPANDED_H = 372
RESIZE_MARGIN = 8
CORNER_MARGIN = 16


class _Bridge(QtCore.QObject):
    """Потокобезопасный мост фоновых потоков в главный Qt event loop."""

    hotkey = QtCore.Signal(str)
    solve_started = QtCore.Signal(int, str, object, tuple, bytes, object, tuple)
    solve_meta = QtCore.Signal(int, dict)
    solve_chunk = QtCore.Signal(int, str)
    solve_done = QtCore.Signal(int, str, float)
    solve_error = QtCore.Signal(int, str, str)
    anchor_result = QtCore.Signal(int, object, object, int)
    auto_probe = QtCore.Signal(object, object, object)
    profile_loaded = QtCore.Signal(dict)
    auth_invalid = QtCore.Signal(str)
    ui_capture_req = QtCore.Signal(tuple, object)


class _BrandMarkWidget(QtWidgets.QWidget):
    """Геометрический фирменный знак StudyLens (адаптируется под Void / Invert)."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self._theme = theme_name
        self._working = False

    def set_state(self, theme_name: str, working: bool = False) -> None:
        self._theme = theme_name
        self._working = working
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        draw_brand_mark(p, QtCore.QRectF(1, 1, 16, 16), theme.get_palette(self._theme), working=self._working)


class _ThemeToggleButton(QtWidgets.QPushButton):
    """Кнопка 1-клик инверсии темы с идеально чётким векторным символом контраста."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__("", parent)
        self.setFixedSize(26, 28)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._theme = theme_name
        self._hovered = False

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.setToolTip(
            "Переключить на Белую инверсию (Invert / Stipple)"
            if theme_name == "dark"
            else "Переключить на Чёрную тему (Void / Spectrogram)"
        )
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        r = self.rect().adjusted(1, 1, -1, -1)
        if self._hovered:
            p.setBrush(theme.qcolor(pal.bg_hover))
            p.setPen(QtGui.QPen(theme.qcolor(pal.border_strong), 1.0))
        else:
            p.setBrush(theme.qcolor(pal.bg_surface))
            p.setPen(QtGui.QPen(theme.qcolor(pal.border), 1.0))
        p.drawRect(r)

        # 1-bit пиксельная иконка инверсии (левая половина — сплошная, правая — Bayer-шахматка 2x2)
        ink = theme.qcolor(pal.text_primary)
        x0, y0 = 7, 8
        p.setPen(QtGui.QPen(ink, 1.0))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRect(x0, y0, 11, 11)
        if pal.is_dark:
            p.fillRect(x0 + 1, y0 + 1, 5, 10, ink)
            for ry in range(y0 + 1, y0 + 11, 2):
                for rx in range(x0 + 6, x0 + 11, 2):
                    if ((rx + ry) // 2) % 2 == 0:
                        p.fillRect(rx, ry, 2, 2, ink)
        else:
            p.fillRect(x0 + 6, y0 + 1, 5, 10, ink)
            for ry in range(y0 + 1, y0 + 11, 2):
                for rx in range(x0 + 1, x0 + 6, 2):
                    if ((rx + ry) // 2) % 2 == 0:
                        p.fillRect(rx, ry, 2, 2, ink)


class _SettingsIconButton(QtWidgets.QPushButton):
    """Чёткая 1-bit пиксельная кнопка настроек (квадратные слайдеры на 2px сетке)."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__("", parent)
        self.setFixedSize(26, 28)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._theme = theme_name
        self._hovered = False

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        if self._hovered:
            p.setBrush(theme.qcolor(pal.bg_hover))
            p.setPen(QtGui.QPen(theme.qcolor(pal.border), 1.0))
            p.drawRect(self.rect().adjusted(1, 1, -1, -1))
        ink = theme.qcolor(pal.text_primary if self._hovered else pal.text_secondary)
        bg = theme.qcolor(pal.bg_base)
        for y, kx in ((8, 15), (13, 9), (18, 14)):
            p.fillRect(7, y + 1, 12, 2, ink)
            p.fillRect(kx, y, 4, 4, bg)
            p.setPen(QtGui.QPen(ink, 1.0))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawRect(kx, y, 3, 3)


class _TelemetryStrip(QtWidgets.QWidget):
    """Тонкая строка HUD-телеметрии (0.000 · [  ■  ] · VOID // H4) в эстетике TouchDesigner."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedHeight(16)
        self._theme = theme_name
        self._elapsed = 0.0
        self._phase = 0.5
        self._active = False
        self._mode = "fast"
        self._tag_override: str | None = None

    def current_tag(self) -> str:
        pal = theme.get_palette(self._theme)
        mode_tag = {"fast": "FAST", "pro": "PRO", "ultra": "ULTRA"}.get(self._mode, "FAST")
        theme_tag = "VOID" if pal.is_dark else "INVERT"
        return f"{theme_tag} // {mode_tag} · v5"

    def set_state(
        self,
        *,
        theme_name: str | None = None,
        elapsed: float | None = None,
        phase: float | None = None,
        active: bool | None = None,
        mode: str | None = None,
        tag_override: str | None = None,
        clear_tag_override: bool = False,
    ) -> None:
        if theme_name is not None:
            self._theme = theme_name
        if elapsed is not None:
            self._elapsed = max(0.0, float(elapsed))
        if phase is not None:
            self._phase = max(0.0, min(1.0, float(phase)))
        if active is not None:
            self._active = bool(active)
        if mode is not None:
            self._mode = mode
        if clear_tag_override:
            self._tag_override = None
        elif tag_override is not None:
            self._tag_override = tag_override
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        w, h = self.width(), self.height()

        # Пиксельный пунктирный разделитель (вместо сплошной тонкой линии)
        dot_col = QtGui.QColor(pal.border_strong)
        dot_col.setAlpha(155)
        for x in range(0, w - 1, 4):
            p.fillRect(x, 0, 2, 1, dot_col)

        font_num = QtGui.QFont(theme.FONT_MONO_NAME, 8)
        p.setFont(font_num)
        p.setPen(QtGui.QColor(pal.hud_ink if self._active else pal.hud_subtle))

        p.drawText(
            QtCore.QRect(2, 2, 86, h - 2),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            f"{self._elapsed:0.3f}",
        )

        rw, rh = 44.0, 4.0
        rx = (w - rw) / 2.0
        ry = (h - rh) / 2.0 + 1.0
        draw_hud_reticle(p, QtCore.QRectF(rx, ry, rw, rh), self._phase, pal, active=self._active)

        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 9))
        p.drawText(
            QtCore.QRect(w - 150, 2, 148, h - 2),
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._tag_override if self._tag_override is not None else self.current_tag(),
        )


class _ListenEqualizerButton(QtWidgets.QPushButton):
    """Кнопка «Слушать» со встроенным 5-полосным 1-bit мини-эквалайзером (виден даже в свёрнутой 48px плашке!)."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__("Слушать", parent)
        self.setFixedSize(64, 28)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._theme = theme_name
        self._listening = False
        self._hovered = False
        self._timer_text = "0:00"
        self._bars: list[float] = [0.0] * 5

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def set_listening(self, active: bool) -> None:
        self._listening = bool(active)
        if not self._listening:
            self._bars = [0.0] * 5
            self._timer_text = "0:00"
            self.setText("Слушать")
            self.setFixedSize(64, 28)
        else:
            self.setText("")
            self.setFixedSize(82, 28)
        self.update()

    def update_levels(self, bands: list[float], timer_text: str) -> None:
        self._timer_text = timer_text
        if bands:
            # Сжимаем N полос в 5 репрезентативных полос (бас -> нижняя середина -> речь -> верх -> шипящие)
            n = len(bands)
            for i in range(5):
                a = int(i * n / 5)
                b = max(a + 1, int((i + 1) * n / 5))
                v = max(bands[a:b]) if a < n else 0.0
                prev = self._bars[i]
                self._bars[i] = prev + (v - prev) * (0.65 if v > prev else 0.25)
        else:
            self._bars = [v * 0.72 for v in self._bars]
        self.update()

    def enterEvent(self, event: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event: QtGui.QPaintEvent) -> None:
        if not self._listening:
            super().paintEvent(event)
            return
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        r = self.rect().adjusted(0, 0, -1, -1)
        bg = theme.qcolor(pal.accent_hover if self._hovered else pal.accent)
        fg = theme.qcolor(pal.accent_fg)
        fg_dim = QtGui.QColor(fg)
        fg_dim.setAlpha(95)

        p.fillRect(r, bg)
        p.setPen(QtGui.QPen(bg, 1.0))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRect(r)

        # 5 живых 1-bit пиксельных столбиков (шаг 4px, сегменты по 2px)
        base_y = self.height() - 6
        max_h = 16
        for i, lvl in enumerate(self._bars):
            bx = 7 + i * 4
            p.fillRect(bx, base_y - 1, 2, 2, fg_dim)
            bar_h = int(round(max(0.0, min(1.0, lvl)) * max_h))
            segs = bar_h // 3
            for s in range(segs + (1 if lvl > 0.05 else 0)):
                sy = base_y - 1 - s * 3
                if sy >= 5:
                    p.fillRect(bx, sy, 2, 2, fg)

        # Таймер справа от эквалайзера
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8, QtGui.QFont.Weight.Bold))
        p.setPen(fg)
        p.drawText(
            QtCore.QRect(30, 0, self.width() - 34, self.height()),
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._timer_text,
        )


class _AudioEqualizerBar(QtWidgets.QWidget):
    """Живой 28-полосный 1-bit пиксельный эквалайзер для панели NO ITMO v5 (реальный FFT WASAPI/микрофона).

    Показывает в реальном времени, что приложение действительно слышит звук:
    - слева: мигающий 1-bit REC-квадрат, таймер и источник (ПК / МИК / ПК+МИК);
    - по центру: 28 пиксельных полос (2px сегменты) + падающие peak-hold крышечки;
    - справа: живой индикатор «СЛЫШУ / ТИШИНА», точный уровень в dB и кнопка отмены ✕.
    """

    cancel_requested = QtCore.Signal()

    NUM_BANDS = 28

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedHeight(48)
        self.setMouseTracking(True)
        self._theme = theme_name
        self._source_tag = "ПК"
        self._elapsed = 0.0
        self._db = -60.0
        self._has_signal = False
        self._signal_hold = 0.0
        self._bars: list[float] = [0.0] * self.NUM_BANDS
        self._peaks: list[float] = [0.0] * self.NUM_BANDS
        self._peak_vel: list[float] = [0.0] * self.NUM_BANDS
        self._close_rect = QtCore.QRect()
        self._close_hovered = False

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def reset(self, source_tag: str = "ПК") -> None:
        self._source_tag = source_tag
        self._elapsed = 0.0
        self._db = -60.0
        self._has_signal = False
        self._signal_hold = 0.0
        self._bars = [0.0] * self.NUM_BANDS
        self._peaks = [0.0] * self.NUM_BANDS
        self._peak_vel = [0.0] * self.NUM_BANDS
        self.update()

    def update_frame(
        self,
        bands: list[float],
        *,
        elapsed: float,
        db_val: float,
        has_signal: bool,
        source_tag: str,
        dt: float = 0.033,
    ) -> None:
        self._elapsed = max(0.0, float(elapsed))
        self._db = max(-60.0, min(0.0, float(db_val)))
        self._source_tag = source_tag
        if has_signal or (bands and max(bands) > 0.08):
            self._signal_hold = 0.45
        else:
            self._signal_hold = max(0.0, self._signal_hold - dt)
        self._has_signal = self._signal_hold > 0.0

        for i in range(self.NUM_BANDS):
            target = float(bands[i]) if i < len(bands) else 0.0
            cur = self._bars[i]
            # Быстрая атака + плавное затухание как в студийном анализаторе
            if target > cur:
                cur = cur + (target - cur) * 0.64
            else:
                cur = cur + (target - cur) * 0.24
            if cur < 0.006:
                cur = 0.0
            self._bars[i] = cur

            # Пиковая 1-bit крышечка с мягкой гравитацией
            if cur >= self._peaks[i]:
                self._peaks[i] = cur
                self._peak_vel[i] = 0.0
            else:
                self._peak_vel[i] += 1.8 * dt
                self._peaks[i] = max(0.0, self._peaks[i] - self._peak_vel[i] * dt)
        self.update()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        over = self._close_rect.contains(event.position().toPoint())
        if over != self._close_hovered:
            self._close_hovered = over
            self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor if over else QtCore.Qt.CursorShape.ArrowCursor)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QtCore.QEvent) -> None:
        if self._close_hovered:
            self._close_hovered = False
            self.setCursor(QtCore.Qt.CursorShape.ArrowCursor)
            self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and self._close_rect.contains(event.position().toPoint()):
            self.cancel_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        w, h = self.width(), self.height()

        bg = theme.qcolor(pal.bg_input)
        bg.setAlpha(244)
        bdr = theme.qcolor(pal.border_strong if self._has_signal else pal.border)
        ink = theme.qcolor(pal.text_primary)
        ink_mid = theme.qcolor(pal.text_secondary)
        ink_dim = theme.qcolor(pal.border_strong)
        ink_dim.setAlpha(130)

        r = self.rect().adjusted(0, 0, -1, -1)
        p.fillRect(r, bg)
        p.setPen(QtGui.QPen(bdr, 1.0))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRect(r)

        # Пиксельные 2px маркеры в левом-верхнем и правом-нижнем углах карточки
        p.fillRect(3, 3, 4, 2, ink)
        p.fillRect(3, 3, 2, 4, ink)

        # ---------- Левая колонка: [■] REC + таймер + источник
        left_w = 96
        blink_on = int(self._elapsed * 2.5) % 2 == 0 or self._has_signal
        if blink_on:
            p.fillRect(10, 11, 6, 6, ink)
        else:
            p.setPen(QtGui.QPen(ink_mid, 1.0))
            p.drawRect(10, 11, 5, 5)

        mm = int(self._elapsed) // 60
        ss = int(self._elapsed) % 60
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 10, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(QtCore.QRect(21, 6, 70, 18), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, f"{mm}:{ss:02d}")

        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 8))
        p.setPen(ink_mid)
        p.drawText(QtCore.QRect(10, 26, left_w - 12, 16), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter, f"REC // {self._source_tag}")

        # Вертикальный 2px пунктирный разделитель
        for y in range(6, h - 6, 4):
            p.fillRect(left_w, y, 1, 2, ink_dim)

        # ---------- Правая колонка: бейдж «СЛЫШУ / ТИШИНА» + dB + кнопка ✕
        right_w = 114
        rx0 = w - right_w
        for y in range(6, h - 6, 4):
            p.fillRect(rx0, y, 1, 2, ink_dim)

        badge_rect = QtCore.QRect(rx0 + 8, 7, 74, 17)
        if self._has_signal:
            p.fillRect(badge_rect, theme.qcolor(pal.accent))
            p.setPen(theme.qcolor(pal.accent_fg))
            badge_txt = "СЛЫШУ"
        else:
            p.setPen(QtGui.QPen(theme.qcolor(pal.border_strong), 1.0))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawRect(badge_rect.adjusted(0, 0, -1, -1))
            p.setPen(ink_mid)
            badge_txt = "ТИШИНА"
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8, QtGui.QFont.Weight.Bold))
        p.drawText(badge_rect, QtCore.Qt.AlignmentFlag.AlignCenter, badge_txt)

        db_str = f"{int(round(self._db)):+d} dB" if self._db > -59.0 else "— dB"
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8))
        p.setPen(ink if self._has_signal else ink_mid)
        p.drawText(QtCore.QRect(rx0 + 8, 26, 74, 15), QtCore.Qt.AlignmentFlag.AlignCenter, db_str)

        # Кнопка отмены записи ✕
        self._close_rect = QtCore.QRect(w - 26, 11, 20, 26)
        if self._close_hovered:
            p.fillRect(self._close_rect, theme.qcolor(pal.bg_hover))
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 9))
        p.setPen(ink if self._close_hovered else ink_mid)
        p.drawText(self._close_rect, QtCore.Qt.AlignmentFlag.AlignCenter, "✕")

        # ---------- Центр: 28-полосный 1-bit сегментированный пиксельный эквалайзер + peak-hold!
        eq_l = left_w + 10
        eq_r = rx0 - 10
        eq_w = max(40, eq_r - eq_l)
        top_y = 7
        bot_y = h - 7
        avail_h = max(12, bot_y - top_y)
        seg_step = 3  # 2px блок + 1px просвет
        max_segs = max(4, avail_h // seg_step)

        n = self.NUM_BANDS
        slot_w = eq_w / float(n)
        bar_w = max(2, min(8, int(slot_w) - 2))
        if bar_w > 2 and bar_w % 2 == 1:
            bar_w -= 1  # Чётная ширина на 2px сетке

        for i in range(n):
            bx = int(eq_l + i * slot_w + (slot_w - bar_w) / 2.0)
            # Базовая 2px точка-канал внизу (всегда видна, даже в тишине)
            p.fillRect(bx, bot_y - 2, bar_w, 2, ink_dim)

            lvl = self._bars[i]
            segs = int(round(lvl * max_segs))
            if lvl > 0.04 and segs == 0:
                segs = 1
            for s in range(segs):
                sy = bot_y - 2 - s * seg_step
                if sy < top_y:
                    break
                # Верхние сегменты чуть ярче, нижние — в классическом 1-bit контрасте
                col = ink if s >= max(0, segs - 3) else ink_mid
                p.fillRect(bx, sy, bar_w, 2, col)

            # Парящая 1-bit peak-hold крышечка (2px)
            pk = self._peaks[i]
            if pk > 0.06:
                pk_seg = min(max_segs - 1, int(round(pk * max_segs)))
                py = bot_y - 2 - pk_seg * seg_step
                if py >= top_y and pk_seg >= segs:
                    p.fillRect(bx, py, bar_w, 2, ink)


class _StealthOffBannerWindow(QtWidgets.QWidget):
    """Огромная постоянно видимая красная плашка-предупреждение, пока режим невидимости выключен."""

    re_enable_requested = QtCore.Signal()

    def __init__(self) -> None:
        flags = (
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
        )
        super().__init__(None, flags)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(STEALTH_TITLE)
        self._pulse_phase = 0.0
        self._drag_offset: QtCore.QPoint | None = None
        self._user_moved = False

        self.setFixedSize(736, 76)

        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(18, 12, 16, 12)
        lay.setSpacing(14)

        self.icon_lbl = QtWidgets.QLabel("⚠")
        self.icon_lbl.setStyleSheet(
            f"font-family:{theme.FONT_UI}; color:#FEF08A; font-size:28px; font-weight:900; background:transparent;"
        )
        self.icon_lbl.setFixedWidth(34)
        self.icon_lbl.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self.icon_lbl)

        txt_col = QtWidgets.QVBoxLayout()
        txt_col.setContentsMargins(0, 0, 0, 0)
        txt_col.setSpacing(3)

        self.title_lbl = QtWidgets.QLabel("РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН")
        self.title_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.title_lbl.setStyleSheet(
            f"font-family:{theme.FONT_UI}; color:#FFFFFF; font-size:17px; font-weight:800; "
            f"letter-spacing:0.8px; background:transparent;"
        )
        txt_col.addWidget(self.title_lbl)

        self.sub_lbl = QtWidgets.QLabel("ОКНА ВИДНЫ НА ЗАПИСИ И ЗАХВАТЕ ЭКРАНА · ПРИ ПЕРЕЗАПУСКЕ ВКЛЮЧИТСЯ СНОВА")
        self.sub_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.sub_lbl.setStyleSheet(
            f"font-family:{theme.FONT_UI}; color:#FFE4E6; font-size:10.5px; font-weight:600; "
            f"letter-spacing:0.2px; background:transparent;"
        )
        txt_col.addWidget(self.sub_lbl)
        lay.addLayout(txt_col, 1)

        self.enable_btn = QtWidgets.QPushButton("ВКЛЮЧИТЬ")
        self.enable_btn.setFixedSize(118, 38)
        self.enable_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.enable_btn.setToolTip("Мгновенно вернуть режим невидимости на захвате экрана")
        self.enable_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_UI}; background:#FFFFFF; color:#991B1B; "
            f"border:2px solid #FEF2F2; border-radius:2px; font-size:12.5px; font-weight:800; letter-spacing:0.7px; }}"
            f"QPushButton:hover {{ background:#FEF2F2; color:#7F1D1D; border-color:#FFFFFF; }}"
            f"QPushButton:pressed {{ background:#FECACA; }}"
        )
        self.enable_btn.clicked.connect(self.re_enable_requested.emit)
        lay.addWidget(self.enable_btn)

        self._pulse_timer = QtCore.QTimer(self)
        self._pulse_timer.setInterval(65)
        self._pulse_timer.timeout.connect(self._tick_pulse)

    def position_top_center(self) -> None:
        scr = QtGui.QGuiApplication.primaryScreen()
        if scr is None:
            return
        avail = scr.availableGeometry()
        w = min(736, max(500, avail.width() - 32))
        if self.width() != w:
            self.setFixedWidth(w)
        x = avail.left() + (avail.width() - self.width()) // 2
        y = avail.top() + 14
        self.move(x, y)

    def show_warning(self) -> None:
        if not self._user_moved:
            self.position_top_center()
        self.show()
        self.raise_()
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd:
                    set_exstyle_flag(hwnd, WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, True)
                    apply_capture_stealth(self, False)
                    bring_to_top(hwnd)
            except Exception:
                pass
        if not self._pulse_timer.isActive():
            self._pulse_timer.start()
        self.update()

    def hide_warning(self) -> None:
        self._pulse_timer.stop()
        self.hide()

    def _tick_pulse(self) -> None:
        if not self.isVisible():
            self._pulse_timer.stop()
            return
        self._pulse_phase = (self._pulse_phase + 0.22) % (math.tau)
        if sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd:
                    bring_to_top(hwnd)
            except Exception:
                pass
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        w, h = self.width(), self.height()
        pulse = 0.5 + 0.5 * math.sin(self._pulse_phase)

        # Глубокий сигнальный алый фон
        bg_r = int(148 + 34 * pulse)
        bg = QtGui.QColor(bg_r, 16, 22, 248)
        p.fillRect(0, 0, w, h, bg)

        # Диагональные сигнальные полосы предупреждения по верхнему и нижнему краю (5px)
        stripe_h = 5
        stripe_c1 = QtGui.QColor(255, 214, 10, 235)
        stripe_c2 = QtGui.QColor(30, 8, 10, 240)
        p.fillRect(0, 0, w, stripe_h, stripe_c2)
        p.fillRect(0, h - stripe_h, w, stripe_h, stripe_c2)
        step = 18
        for x in range(-h, w + step, step):
            poly_top = QtGui.QPolygon(
                [
                    QtCore.QPoint(x, 0),
                    QtCore.QPoint(x + 9, 0),
                    QtCore.QPoint(x + 4, stripe_h),
                    QtCore.QPoint(x - 5, stripe_h),
                ]
            )
            p.setBrush(stripe_c1)
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawPolygon(poly_top)
            poly_bot = QtGui.QPolygon(
                [
                    QtCore.QPoint(x, h - stripe_h),
                    QtCore.QPoint(x + 9, h - stripe_h),
                    QtCore.QPoint(x + 4, h),
                    QtCore.QPoint(x - 5, h),
                ]
            )
            p.drawPolygon(poly_bot)

        # Пульсирующая ярко-красная рамка
        border_col = QtGui.QColor(255, int(72 + 120 * pulse), int(72 + 110 * pulse), 255)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(border_col, 2.0))
        p.drawRect(1, 1, w - 2, h - 2)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self._user_moved = True
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class OverlayWindow(QtWidgets.QWidget):
    """Плавающая капсула StudyLens AI с мгновенным переключением Чёрная (Void) / Белая инверсия (Invert)."""

    logged_out = QtCore.Signal()

    def __init__(self, cfg: dict[str, Any] | None = None):
        is_desktop_child = os.environ.get("NOITMO_DESKTOP_CHILD") == "1"
        flags = (
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
        )
        if is_desktop_child:
            # На отдельном desktop нельзя забирать foreground: внешний монитор
            # реагирует на смену foreground и может скрыть/закрыть окно,
            # из-за чего не срабатывают кнопки. NOACTIVATE позволяет кликать
            # по кнопкам, не активируя окно.
            flags |= QtCore.Qt.WindowType.WindowDoesNotAcceptFocus
        super().__init__(
            None,
            flags,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if is_desktop_child:
            self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(STEALTH_TITLE)
        theme.load_bundled_fonts()

        self.cfg = normalize_config(cfg if cfg is not None else load_config())
        self._theme_name = self.cfg["ui"].get("theme", "dark")
        self._closing = False
        self._allow_close = False
        self._applying_collapse = False
        self._collapsed = bool(self.cfg["ui"].get("collapsed", True))
        self._click_through = bool(self.cfg["ui"].get("click_through", False))
        self._exclude_from_capture = bool(self.cfg["ui"].get("exclude_from_capture", True))
        self._transparent_active = False
        self._expanded_w = max(MIN_EXPANDED_W, int(self.cfg["ui"].get("w", 708)))
        self._expanded_h = max(MIN_EXPANDED_H, int(self.cfg["ui"].get("h", 556)))
        self._auto_enabled = bool(self.cfg.get("auto_enabled", False)) and is_configured(self.cfg)
        self._listening = False
        self._recorder: AudioRecorder | None = None
        self._license_info: dict[str, Any] | None = None
        self.logout_reason: str = ""
        self._last_status_text = "Готов · F8 — решить"
        self._last_status_state = "idle"
        self._last_error: tuple[str, str] | None = None
        self._last_elapsed = 0.0

        self._gen = 0
        self._cancel_event: threading.Event | None = None
        self._busy = False
        self._solve_started_at = 0.0
        self._current_mode = self.cfg.get("solve_mode", "fast")
        self._raw_answer = ""
        self._last_answer = ""
        self._last_model = ""
        self._last_rendered_clean = ""
        self._stream_braces = 0
        self._stream_anchor_sigs: set[tuple] = set()
        self._stream_anchors_merged = False

        self._last_jpeg: bytes | None = None
        self._last_dims: tuple[int, int] | None = None
        self._last_raw_image: Image.Image | None = None
        self._last_bounds: tuple[int, int, int, int] | None = None
        self._last_solved_sig: Image.Image | None = None
        self._pending_sig: Image.Image | None = None
        self._cooldown_until = 0.0
        self._next_auto_at = 0.0

        self._history: list[dict[str, str]] = load_history()
        self._history_idx = len(self._history) - 1 if self._history else -1
        self._history_open = False
        self._drag_offset: QtCore.QPoint | None = None
        self._resize_origin: tuple[QtCore.QPoint, QtCore.QRect, QtCore.Qt.Edge] | None = None
        self._hotkey_thread: HotkeyThread | None = None
        self._settings_dlg: SettingsDialog | None = None
        self.setMouseTracking(True)

        self._anchor_req_q: queue.Queue[tuple | None] = queue.Queue(maxsize=1)
        self._anchor_probe_busy = False
        self._anchor_delay_ms = 90
        self._anchor_worker: threading.Thread | None = None
        self._auto_probe_busy = False

        self._bridge = _Bridge()
        self._bridge.hotkey.connect(self._on_hotkey)
        self._bridge.solve_started.connect(self._on_solve_started)
        self._bridge.solve_meta.connect(self._on_solve_meta)
        self._bridge.solve_chunk.connect(self._on_solve_chunk)
        self._bridge.solve_done.connect(self._on_solve_done)
        self._bridge.solve_error.connect(self._on_solve_error)
        self._bridge.anchor_result.connect(self._on_anchor_result)
        self._bridge.auto_probe.connect(self._on_auto_probe)
        self._bridge.profile_loaded.connect(self._on_profile_loaded)
        self._bridge.auth_invalid.connect(self._on_auth_invalid)
        self._bridge.ui_capture_req.connect(self._on_ui_capture_req)

        self._anchors = AnchoredAnswersManager(
            enabled=bool(self.cfg.get("anchors_enabled", True)),
            exclude_from_capture=bool(self.cfg["ui"].get("exclude_from_capture", True)),
            theme_name=self._theme_name,
        )
        self._snip = SnipOverlay(
            theme_name=self._theme_name,
            exclude_from_capture=bool(self.cfg["ui"].get("exclude_from_capture", True)),
        )
        self._snip.region_selected.connect(self._on_snip_selected)
        self._snip.cancelled.connect(self._on_snip_cancelled)

        self._status_timer = QtCore.QTimer(self)
        self._status_timer.setInterval(120)
        self._status_timer.timeout.connect(self._tick_working_timer)

        self._render_timer = QtCore.QTimer(self)
        self._render_timer.setInterval(45)
        self._render_timer.timeout.connect(self._flush_stream_render)

        self._anchor_timer = QtCore.QTimer(self)
        self._anchor_timer.setSingleShot(True)
        self._anchor_timer.timeout.connect(self._tick_anchors)

        self._auto_timer = QtCore.QTimer(self)
        self._auto_timer.setInterval(max(450, int(float(self.cfg.get("auto_interval", 1.2)) * 1000)))
        self._auto_timer.timeout.connect(self._tick_auto)

        self._auto_ui_timer = QtCore.QTimer(self)
        self._auto_ui_timer.setInterval(200)
        self._auto_ui_timer.timeout.connect(self._tick_auto_countdown)

        self._listen_timer = QtCore.QTimer(self)
        self._listen_timer.setInterval(33)  # ~30 FPS живой 1-bit FFT-эквалайзер (0% CPU вне записи)
        self._listen_timer.timeout.connect(self._tick_listen)

        self._click_timer = QtCore.QTimer(self)
        self._click_timer.setInterval(18)
        self._click_timer.timeout.connect(self._tick_click_through)

        self._save_timer = QtCore.QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(450)
        self._save_timer.timeout.connect(self._save_now)

        # Живая 24 FPS анимация ЧБ-фона (автоматически ставится на паузу в трее)
        self._bg_anim = BackdropAnimator(count=76, seed=2026)
        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(42)
        self._anim_timer.timeout.connect(self._tick_backdrop_anim)

        # Приложение может работать на отдельном desktop: окно на Default-desktop
        # там не видно. Родительский экземпляр следит за активным input desktop
        # и запускает копию оверлея уже на нём.
        self._desktop_child = os.environ.get("NOITMO_DESKTOP_CHILD") == "1"
        self._desktop_watcher_pid = int(os.environ.get("NOITMO_WATCHER_PID", "0") or 0)
        self._desktop_child_proc: subprocess.Popen | None = None
        self._desktop_child_target = ""
        self._desktop_last_spawn = 0.0
        self._desktop_missing_since = 0.0
        self._desktop_migrating = False
        self._native_pressed_btn = None
        self._native_text_target: QtWidgets.QWidget | None = None
        self._desktop_timer = QtCore.QTimer(self)
        self._desktop_timer.setInterval(300)
        self._desktop_timer.timeout.connect(self._tick_desktop_watch)
        # Внешний монитор может прятать чужие окна через ShowWindow(SW_HIDE).
        # Отдельный таймер работает даже после такого скрытия и возвращает окно на экран.
        self._expect_visible = False
        self._rescue_hidden_since = 0.0
        self._rescue_timer = QtCore.QTimer(self)
        self._rescue_timer.setInterval(10)
        self._rescue_timer.timeout.connect(self._tick_visibility_rescue)

        # 1-bit пиксельное появление и случайный перебор символов -> буква
        self._scrambler = TextScrambleGroup(self, interval_ms=48)
        self._stream_tick = 0
        self._answer_decode_target = ""
        self._answer_decode_started = 0.0
        self._answer_decode_dur = 0.88
        self._answer_decode_tick = 0
        self._answer_decode_timer = QtCore.QTimer(self)
        self._answer_decode_timer.setInterval(48)
        self._answer_decode_timer.timeout.connect(self._tick_answer_decode)

        self._tray: QtWidgets.QSystemTrayIcon | None = None
        self._stealth_off_banner = _StealthOffBannerWindow()
        self._stealth_off_banner.re_enable_requested.connect(lambda: self.set_capture_stealth(True))
        self.destroyed.connect(self._stealth_off_banner.deleteLater)
        self._build_ui()
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        if is_stealth_mode():
            stealth_router()
        self._sync_history_button()
        self._sync_plan_pill()
        self._dissolve = PixelDissolveOverlay(self, cell_size=6, theme_name=self._theme_name)
        self._build_tray()
        self._apply_opacity()
        self._init_position()
        self._apply_collapsed_state(initial=True)
        self.apply_theme(self._theme_name, save=False)
        self._render_idle()

    # ================================================================== UI

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(10, 7, 10, 8)
        outer.setSpacing(6)

        # ---------- Верхняя капсула (Command Pill) — без иконки лого, только пиксельный вордмарк NO ITMO
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(4)

        self.brand_lbl = QtWidgets.QLabel(APP_BRAND)
        self.brand_lbl.setToolTip(f"{APP_BRAND} v5")
        self.brand_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.brand_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self.brand_lbl.installEventFilter(self)
        top.addWidget(self.brand_lbl)

        # Выделенная пустая ячейка под мини-камеру между NO ITMO и кнопкой Fast
        top.addSpacing(36)
        top.addStretch(1)

        # Сегментный переключатель режимов: Fast / Pro / Ultra
        self.mode_seg = QtWidgets.QFrame()
        seg_lay = QtWidgets.QHBoxLayout(self.mode_seg)
        seg_lay.setContentsMargins(2, 2, 2, 2)
        seg_lay.setSpacing(2)
        self._mode_btns: dict[str, QtWidgets.QPushButton] = {}
        for code, label, bw, tip in (
            ("fast", "Fast", 36, "Fast · Gemini Helium MEDIUM (точно и быстро)"),
            ("pro", "Pro", 32, "Pro · Gemini Helium глубокое мышление HIGH"),
            ("ultra", "Ultra", 42, "Ultra · Gemini 4 Carbon флагман (матан/код/ГОСТ)"),
        ):
            btn = QtWidgets.QPushButton(label)
            btn.setToolTip(tip)
            btn.setFixedSize(bw, 24)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, m=code: self.set_solve_mode(m))
            seg_lay.addWidget(btn)
            self._mode_btns[code] = btn
        top.addWidget(self.mode_seg)

        self.solve_btn = QtWidgets.QPushButton("Решить F8")
        self.solve_btn.setProperty("variant", "primary")
        self.solve_btn.setFixedHeight(28)
        self.solve_btn.setMinimumWidth(82)
        self.solve_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.solve_btn.clicked.connect(self.solve_now)
        top.addWidget(self.solve_btn)

        self.snip_btn = QtWidgets.QPushButton("Зона")
        self.snip_btn.setToolTip("Выделить область экрана мышкой (Alt+S)")
        self.snip_btn.setFixedSize(42, 28)
        self.snip_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.snip_btn.clicked.connect(self.start_snip)
        top.addWidget(self.snip_btn)

        self.listen_btn = _ListenEqualizerButton(self._theme_name)
        self.listen_btn.setToolTip("Слушать звуковое задание: аудирование / устный вопрос (Alt+A)")
        self.listen_btn.clicked.connect(self.toggle_listen)
        top.addWidget(self.listen_btn)

        self.auto_btn = QtWidgets.QPushButton("Авто")
        self.auto_btn.setToolTip("Авто-режим с таймером и отслеживанием экрана (F6)")
        self.auto_btn.setFixedSize(54, 28)
        self.auto_btn.clicked.connect(self.toggle_auto)
        top.addWidget(self.auto_btn)

        self.theme_btn = _ThemeToggleButton(self._theme_name)
        self.theme_btn.clicked.connect(self.toggle_theme)
        top.addWidget(self.theme_btn)

        self.collapse_btn = QtWidgets.QPushButton("▾")
        self.collapse_btn.setProperty("variant", "ghost")
        self.collapse_btn.setToolTip("Свернуть / развернуть панель (F7)")
        self.collapse_btn.setFixedSize(26, 28)
        self.collapse_btn.clicked.connect(self.toggle_collapse)
        top.addWidget(self.collapse_btn)

        self.settings_btn = _SettingsIconButton(self._theme_name)
        self.settings_btn.setToolTip("Настройки, темы и лицензия")
        self.settings_btn.clicked.connect(self.open_settings)
        top.addWidget(self.settings_btn)

        self.hide_btn = QtWidgets.QPushButton("—")
        self.hide_btn.setProperty("variant", "ghost")
        self.hide_btn.setToolTip("Скрыть окно (F9 — вернуть)")
        self.hide_btn.setFixedSize(24, 28)
        self.hide_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.hide_btn.clicked.connect(self.hide_to_tray)
        top.addWidget(self.hide_btn)

        self.close_btn = QtWidgets.QPushButton("✕")
        self.close_btn.setProperty("variant", "danger_ghost")
        self.close_btn.setToolTip("Закрыть приложение (Ctrl+Shift+Q)")
        self.close_btn.setFixedSize(26, 28)
        self.close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.quit_app)
        top.addWidget(self.close_btn)

        outer.addLayout(top)

        # ---------- Раскрываемая рабочая область
        self.workspace = QtWidgets.QWidget()
        ws = QtWidgets.QVBoxLayout(self.workspace)
        ws.setContentsMargins(0, 1, 0, 0)
        ws.setSpacing(6)

        # Крупная красная предупреждающая плашка внутри оверлея при выключенном режиме невидимости
        self.stealth_warn_bar = QtWidgets.QFrame()
        self.stealth_warn_bar.setObjectName("stealthWarnBar")
        sw_lay = QtWidgets.QHBoxLayout(self.stealth_warn_bar)
        sw_lay.setContentsMargins(10, 7, 8, 7)
        sw_lay.setSpacing(8)
        self.stealth_warn_lbl = QtWidgets.QLabel("⚠ РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН · ВИДНО НА ЗАХВАТЕ ЭКРАНА")
        self.stealth_warn_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.stealth_warn_lbl.setWordWrap(True)
        sw_lay.addWidget(self.stealth_warn_lbl, 1)
        self.stealth_restore_btn = QtWidgets.QPushButton("Включить")
        self.stealth_restore_btn.setFixedHeight(26)
        self.stealth_restore_btn.setMinimumWidth(84)
        self.stealth_restore_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.stealth_restore_btn.setToolTip("Вернуть режим невидимости на захвате экрана")
        self.stealth_restore_btn.clicked.connect(lambda: self.set_capture_stealth(True))
        sw_lay.addWidget(self.stealth_restore_btn)
        self.stealth_warn_bar.hide()
        ws.addWidget(self.stealth_warn_bar)

        self.telemetry = _TelemetryStrip(self._theme_name)
        self.telemetry.installEventFilter(self)
        ws.addWidget(self.telemetry)

        # Строка 1: статус (на всю ширину без обрезки) + баланс токенов справа
        st_top = QtWidgets.QHBoxLayout()
        st_top.setSpacing(8)
        self.status_lbl = QtWidgets.QLabel("Готов · F8 — решить · Alt+A — слушать")
        self.status_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.status_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        self.status_lbl.installEventFilter(self)
        st_top.addWidget(self.status_lbl, 1)

        self.plan_pill = QtWidgets.QLabel("")
        self.plan_pill.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        self.plan_pill.hide()
        st_top.addWidget(self.plan_pill)
        ws.addLayout(st_top)

        # Строка 2: профиль предмета и утилиты (не конкурируют со статусом за ширину)
        st_tools = QtWidgets.QHBoxLayout()
        st_tools.setSpacing(5)

        self.subject_btn = QtWidgets.QPushButton("Авто")
        self.subject_btn.setFixedHeight(24)
        self.subject_btn.setMinimumWidth(116)
        self.subject_btn.setMaximumWidth(148)
        self.subject_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.subject_btn.setToolTip("Профиль предмета: нажмите, чтобы выбрать")
        self.subject_btn.clicked.connect(self._toggle_subject_menu)
        st_tools.addWidget(self.subject_btn)

        self.click_btn = QtWidgets.QPushButton("F4")
        self.click_btn.setToolTip("Клики сквозь текст ответа (F4)")
        self.click_btn.setFixedSize(28, 24)
        self.click_btn.clicked.connect(self.toggle_click_through)
        st_tools.addWidget(self.click_btn)

        self.stealth_btn = QtWidgets.QPushButton("Стелс: ВКЛ")
        self.stealth_btn.setFixedHeight(24)
        self.stealth_btn.setMinimumWidth(82)
        self.stealth_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.stealth_btn.clicked.connect(self.toggle_capture_stealth)
        st_tools.addWidget(self.stealth_btn)

        self.history_btn = QtWidgets.QPushButton("История ▾")
        self.history_btn.setProperty("variant", "ghost")
        self.history_btn.setFixedHeight(24)
        self.history_btn.setToolTip("Открыть или скрыть список прошлых ответов")
        self.history_btn.clicked.connect(self._toggle_history_drawer)
        st_tools.addWidget(self.history_btn)

        self.prev_btn = QtWidgets.QPushButton("‹")
        self.prev_btn.setProperty("variant", "ghost")
        self.prev_btn.setFixedSize(22, 24)
        self.prev_btn.setToolTip("Предыдущий ответ")
        self.prev_btn.clicked.connect(self._history_prev)
        st_tools.addWidget(self.prev_btn)

        self.next_btn = QtWidgets.QPushButton("›")
        self.next_btn.setProperty("variant", "ghost")
        self.next_btn.setFixedSize(22, 24)
        self.next_btn.setToolTip("Следующий ответ")
        self.next_btn.clicked.connect(self._history_next)
        st_tools.addWidget(self.next_btn)

        st_tools.addStretch(1)

        self.clear_btn = QtWidgets.QPushButton("✕ Ответы")
        self.clear_btn.setProperty("variant", "danger_ghost")
        self.clear_btn.setFixedHeight(24)
        self.clear_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.clear_btn.setToolTip("Убрать ответы и все плавающие карточки (F10)")
        self.clear_btn.clicked.connect(self.clear_answer)
        st_tools.addWidget(self.clear_btn)
        ws.addLayout(st_tools)

        # Встроенная 1-bit выдвижная панель истории ответов (без Win32 QMenu-багов и 100% скрыта из захвата)
        self._history_panel = QtWidgets.QFrame()
        self._history_panel.hide()
        h_lay = QtWidgets.QVBoxLayout(self._history_panel)
        h_lay.setContentsMargins(7, 6, 7, 6)
        h_lay.setSpacing(5)
        h_head = QtWidgets.QHBoxLayout()
        h_head.setContentsMargins(0, 0, 0, 0)
        h_head.setSpacing(6)
        self._history_title = QtWidgets.QLabel("ИСТОРИЯ ОТВЕТОВ")
        h_head.addWidget(self._history_title)
        h_head.addStretch(1)
        self._history_clear_btn = QtWidgets.QPushButton("✕ Очистить")
        self._history_clear_btn.setProperty("variant", "danger_ghost")
        self._history_clear_btn.setFixedHeight(20)
        self._history_clear_btn.clicked.connect(self._clear_history)
        h_head.addWidget(self._history_clear_btn)
        self._history_close_btn = QtWidgets.QPushButton("✕")
        self._history_close_btn.setProperty("variant", "ghost")
        self._history_close_btn.setFixedSize(20, 20)
        self._history_close_btn.setToolTip("Свернуть список истории")
        self._history_close_btn.clicked.connect(self._close_history_drawer)
        h_head.addWidget(self._history_close_btn)
        h_lay.addLayout(h_head)

        self._history_scroll = QtWidgets.QScrollArea()
        self._history_scroll.setWidgetResizable(True)
        self._history_scroll.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self._history_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._history_scroll.setMaximumHeight(190)
        self._history_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._history_list_host = QtWidgets.QWidget()
        self._history_list_host.setStyleSheet("background: transparent;")
        self._history_list_lay = QtWidgets.QVBoxLayout(self._history_list_host)
        self._history_list_lay.setContentsMargins(0, 0, 2, 0)
        self._history_list_lay.setSpacing(3)
        self._history_scroll.setWidget(self._history_list_host)
        h_lay.addWidget(self._history_scroll)
        ws.addWidget(self._history_panel)

        # Живой 28-полосный 1-bit эквалайзер (виден во время записи звука, скрыт в покое)
        self.audio_eq_bar = _AudioEqualizerBar(self._theme_name)
        self.audio_eq_bar.cancel_requested.connect(self.cancel_listen)
        self.audio_eq_bar.hide()
        ws.addWidget(self.audio_eq_bar)

        # Область ответа (HTML)
        self.viewer = QtWidgets.QTextBrowser()
        self.viewer.setOpenExternalLinks(False)
        self.viewer.setFrameShape(QtWidgets.QFrame.Shape.NoFrame)
        self.viewer.setStyleSheet("background:transparent;border:none;padding:2px;")
        ws.addWidget(self.viewer, 1)

        # Быстрые чипы действий
        self.chips_row = QtWidgets.QWidget()
        chips = QtWidgets.QHBoxLayout(self.chips_row)
        chips.setContentsMargins(0, 0, 0, 0)
        chips.setSpacing(6)
        self.recheck_chip = QtWidgets.QPushButton("Перепроверить (Pro)")
        self.recheck_chip.setProperty("variant", "chip")
        self.recheck_chip.clicked.connect(self.recheck_pro)
        self.simpler_chip = QtWidgets.QPushButton("Объясни проще")
        self.simpler_chip.setProperty("variant", "chip")
        self.simpler_chip.clicked.connect(lambda: self._start_followup("Объясни решение максимально просто и по шагам."))
        self.copy_chip = QtWidgets.QPushButton("Копировать ответ")
        self.copy_chip.setProperty("variant", "chip")
        self.copy_chip.clicked.connect(self.copy_answer)
        self.close_ans_chip = QtWidgets.QPushButton("✕ Убрать")
        self.close_ans_chip.setProperty("variant", "chip")
        self.close_ans_chip.setToolTip("Закрыть текущий ответ и все карточки возле заданий (F10)")
        self.close_ans_chip.clicked.connect(self.clear_answer)
        chips.addWidget(self.recheck_chip)
        chips.addWidget(self.simpler_chip)
        chips.addWidget(self.copy_chip)
        chips.addWidget(self.close_ans_chip)
        chips.addStretch()
        self.chips_row.hide()
        ws.addWidget(self.chips_row)

        # Нижнее поле уточнения + ручка размера
        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(6)
        self.followup_edit = QtWidgets.QLineEdit()
        self.followup_edit.setPlaceholderText("Уточнить по снимку… (Enter)")
        self.followup_edit.returnPressed.connect(self._submit_followup)
        bottom.addWidget(self.followup_edit, 1)

        self.send_btn = QtWidgets.QPushButton("→")
        self.send_btn.setProperty("variant", "primary")
        self.send_btn.setFixedSize(34, 30)
        self.send_btn.clicked.connect(self._submit_followup)
        bottom.addWidget(self.send_btn)
        ws.addLayout(bottom)

        # Тонкая нижняя подпись автора + ручка изменения размера
        sig_row = QtWidgets.QHBoxLayout()
        sig_row.setContentsMargins(2, 0, 0, 0)
        sig_row.setSpacing(4)
        self.credit_lbl = QtWidgets.QLabel("maked by scandal099")
        self.credit_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.credit_lbl.installEventFilter(self)
        sig_row.addWidget(self.credit_lbl)
        sig_row.addStretch(1)

        self.grip = QtWidgets.QLabel("◢")
        self.grip.setFixedSize(24, 18)
        self.grip.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignBottom)
        self.grip.setToolTip("Потяните за угол или любой край окна, чтобы изменить размер")
        self.grip.installEventFilter(self)
        sig_row.addWidget(self.grip)
        ws.addLayout(sig_row)

        outer.addWidget(self.workspace, 1)

        # Выпадающий список профиля — дочернее окно внутри оверлея (без отдельного
        # top-level окна и без перехвата мыши, чтобы не палиться в SEB).
        self.subject_menu = QtWidgets.QFrame(self)
        self.subject_menu.setObjectName("subjectMenu")
        self.subject_menu.setVisible(False)
        self.subject_menu.setStyleSheet("QFrame#subjectMenu { border:1px solid #555; }")
        sm_lay = QtWidgets.QVBoxLayout(self.subject_menu)
        sm_lay.setContentsMargins(3, 3, 3, 3)
        sm_lay.setSpacing(2)
        self._subject_menu_buttons: dict[str, QtWidgets.QPushButton] = {}
        for code, lbl in SUBJECT_LABELS.items():
            b = QtWidgets.QPushButton(lbl)
            b.setFixedHeight(26)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, c=code: self._set_subject(c))
            sm_lay.addWidget(b)
            self._subject_menu_buttons[code] = b
        self._sync_subject_btn()

    def _make_tray_icon(self) -> QtGui.QIcon:
        pm = QtGui.QPixmap(24, 24)
        pm.fill(QtCore.Qt.GlobalColor.transparent)
        p = QtGui.QPainter(pm)
        draw_brand_mark(p, QtCore.QRectF(2, 2, 20, 20), theme.get_palette(self._theme_name))
        p.end()
        return QtGui.QIcon(pm)

    def _build_tray(self) -> None:
        if not self.cfg["ui"].get("tray_icon", False):
            self._tray = None
            return
        if not QtWidgets.QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QtWidgets.QSystemTrayIcon(self._make_tray_icon(), self)
        tray.setToolTip(STEALTH_TITLE)
        menu = QtWidgets.QMenu()
        menu.addAction("Показать / скрыть (F9)", self.toggle_visible)
        menu.addAction("Решить экран (F8)", self.solve_now)
        menu.addAction("Выделить область (Alt+S)", self.start_snip)
        menu.addAction("Слушать звук (Alt+A)", self.toggle_listen)
        menu.addAction("Сменить тему (Void / Invert)", self.toggle_theme)
        menu.addSeparator()
        menu.addAction("Настройки и аккаунт", self.open_settings)
        menu.addAction("Выход", self.quit_app)
        tray.setContextMenu(menu)
        tray.activated.connect(
            lambda reason: self.toggle_visible()
            if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger
            else None
        )
        tray.show()
        self._tray = tray

    # ================================================================== Dual Theme Engine

    def toggle_theme(self) -> None:
        prev_dark = self._theme_name == "dark"
        nxt = "light" if prev_dark else "dark"
        self.apply_theme(nxt, save=True)
        if not self._busy:
            lbl = "Тема: Чёрная (Void / 1-Bit)" if nxt == "dark" else "Тема: Белая инверсия (Invert / 1-Bit)"
            self._set_status(lbl, "idle", animate=False)
        if self.isVisible():
            self.play_entrance_animation(mode="swap", swap_from_dark=prev_dark, scramble_answer=bool(self._last_answer))

    def apply_theme(self, theme_name: str, *, save: bool = True) -> None:
        saved_size = self.size()
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self.cfg["ui"]["theme"] = self._theme_name
        self._dissolve.set_theme(self._theme_name)
        p = theme.get_palette(self._theme_name)

        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.build_global_qss(self._theme_name))

        self.brand_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL};color:{p.text_primary};font-size:16px;font-weight:700;letter-spacing:1.8px;"
        )
        # Фиксируем ширину под финальный вордмарк, чтобы кнопки в шапке не дёргались при переборе знаков
        brand_fm = QtGui.QFontMetrics(QtGui.QFont(theme.FONT_PIXEL_NAME, 12, QtGui.QFont.Weight.Bold))
        self.brand_lbl.setMinimumWidth(max(92, brand_fm.horizontalAdvance(APP_BRAND) + 18))
        self.mode_seg.setStyleSheet(
            f"QFrame {{ background:{p.bg_elevated}; border:1px solid {p.border}; border-radius:2px; }}"
        )
        self.solve_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.accent}; color:{p.accent_fg}; border:1px solid {p.accent}; border-radius:2px; "
            f"padding:0 8px; font-size:13px; font-weight:500; }}"
            f"QPushButton:hover {{ background:{p.accent_hover}; border-color:{p.accent_hover}; }}"
        )
        self.snip_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_primary}; "
            f"border:1px solid {p.border}; border-radius:2px; padding:0 5px; font-size:12px; font-weight:500; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
        )
        self.plan_pill.setStyleSheet(
            f"font-family:{theme.FONT_MONO};background:{p.signal_bg};color:{p.text_primary};"
            f"border:1px solid {p.border};border-radius:1px;padding:1px 7px;font-size:10px;font-weight:700;"
        )
        self.subject_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_UI}; background:{p.bg_surface}; border:1px solid {p.border}; "
            f"border-radius:2px; padding:1px 6px; font-size:11px; color:{p.text_secondary}; text-align:left; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
        )
        self.subject_menu.setStyleSheet(
            f"QFrame#subjectMenu {{ background:{p.bg_base}; border:1px solid {p.border_strong}; border-radius:2px; }}"
            f"QPushButton {{ font-family:{theme.FONT_UI}; font-size:12px; text-align:left; padding:0 8px; "
            f"background:{p.bg_surface}; color:{p.text_primary}; border:1px solid {p.border}; border-radius:1px; }}"
            f"QPushButton:hover {{ background:{p.accent}; color:{p.accent_fg}; border-color:{p.accent}; }}"
        )
        self.credit_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL};color:{p.text_muted};background:transparent;"
            f"font-size:10px;letter-spacing:0.8px;"
        )
        self.credit_lbl.setMinimumWidth(148)
        self.grip.setStyleSheet(f"color:{p.text_muted};font-size:10px;")

        self.theme_btn.set_theme(self._theme_name)
        self.settings_btn.set_theme(self._theme_name)
        self.listen_btn.set_theme(self._theme_name)
        self.audio_eq_bar.set_theme(self._theme_name)
        self.telemetry.set_state(
            theme_name=self._theme_name,
            elapsed=self._last_elapsed,
            active=self._busy,
            mode=self.cfg.get("solve_mode", "fast"),
        )
        self._sync_mode_buttons()
        self._sync_listen_button()
        self._sync_auto_button()
        self._sync_click_button()
        self._sync_stealth_ui(show_floating=False)
        self._style_history_drawer()
        if self._history_open:
            self._rebuild_history_drawer()
        self._set_status(self._last_status_text, self._last_status_state)
        self._anchors.set_theme(self._theme_name)
        self._snip.set_theme(self._theme_name)
        if self._tray is not None:
            self._tray.setIcon(self._make_tray_icon())

        # Перерисовываем текущий HTML под новую тему
        if self._last_error is not None:
            self.viewer.setHtml(render_error_html(self._last_error[0], self._last_error[1], self._theme_name))
        elif self._busy and self._raw_answer:
            self.viewer.setHtml(render_answer_html(self._raw_answer, self._theme_name))
        elif self._busy:
            self.viewer.setHtml(
                render_placeholder_html("Решаю задачу…", "Снимок отправлен в модель, ответ появится через 1–3 сек.", self._theme_name)
            )
        elif self._last_answer:
            self.viewer.setHtml(render_answer_html(self._last_answer, self._theme_name))
        else:
            self._render_idle()

        self._sync_hotkey_labels()
        if save:
            self._schedule_save()
        if self.isVisible() and saved_size.width() >= MIN_EXPANDED_W and self.size() != saved_size:
            self.resize(saved_size)
        self.update()

    def _sync_hotkey_labels(self) -> None:
        hk_solve = str(self.cfg.get("hotkeys", {}).get("solve", "F8") or "F8").strip()
        hk_snip = str(self.cfg.get("hotkeys", {}).get("snip", "Alt+S") or "Alt+S").strip()
        hk_listen = str(self.cfg.get("hotkeys", {}).get("listen", "Alt+A") or "Alt+A").strip()
        short_map = {"MouseMid": "СКМ", "Mouse4": "M4", "Mouse5": "M5"}
        short_s = short_map.get(hk_solve, hk_solve)
        btn_txt = f"Решить {short_s}" if len(short_s) <= 3 else "Решить"
        self.solve_btn.setText(btn_txt)
        fm_btn = QtGui.QFontMetrics(QtGui.QFont(theme.FONT_PIXEL_NAME, 10, QtGui.QFont.Weight.Medium))
        self.solve_btn.setFixedWidth(max(82, fm_btn.horizontalAdvance(btn_txt) + 22))
        self.solve_btn.setToolTip(f"Решить активное окно ({hk_solve})")
        self.snip_btn.setToolTip(f"Выделить область мышкой ({hk_snip})")
        src_map = {"system": "ПК", "mic": "Микрофон", "both": "ПК + Микрофон"}
        src_lbl = src_map.get(str(self.cfg.get("audio_source", "system")), "ПК")
        self.listen_btn.setToolTip(
            f"Слушать аудио ({hk_listen} · {src_lbl}): 1-е нажатие — старт, 2-е — стоп и решение"
        )

    # ================================================================== Pixel Reveal & Text Scramble FX

    def _idle_copy(self) -> tuple[str, str]:
        if not is_configured(self.cfg):
            return (
                f"Добро пожаловать в {APP_BRAND} v5",
                "Войдите через Telegram или введите лицензионный ключ\n"
                "из @no_itmo_bot.",
            )
        hk_s = self.cfg["hotkeys"].get("solve", "F8")
        hk_sn = self.cfg["hotkeys"].get("snip", "Alt+S")
        hk_l = self.cfg["hotkeys"].get("listen", "Alt+A")
        return (
            f"Нажмите {hk_s} или «Решить»",
            f"{hk_sn} — выделить зону · {hk_l} — слушать звук\n"
            "Профиль «Чертёж / Схема» — HD-захват и прицелы",
        )

    def _start_answer_decode(self, final_text: str, *, duration: float = 0.92) -> None:
        self._scrambler.cancel("idle_title")
        self._stop_answer_decode(render_final=False)
        if not final_text:
            return
        self._answer_decode_target = final_text
        self._answer_decode_dur = max(0.20, float(duration))
        self._answer_decode_started = time.monotonic()
        self._answer_decode_tick = 1
        self._render_answer_decode_frame(0.14)
        if not self._answer_decode_timer.isActive():
            self._answer_decode_timer.start()

    def _render_answer_decode_frame(self, progress: float) -> None:
        if not self._answer_decode_target:
            return
        sb = self.viewer.verticalScrollBar()
        prev_val = sb.value()
        if progress >= 1.0:
            self.viewer.setHtml(render_answer_html(self._answer_decode_target, self._theme_name))
        else:
            scrambled = scramble_answer_lines(
                self._answer_decode_target,
                progress,
                self._answer_decode_tick,
                glyph_pool=UI_GLYPHS,
            )
            self.viewer.setHtml(render_answer_html(scrambled, self._theme_name))
        sb.setValue(0 if not self._last_rendered_clean else prev_val)

    def _tick_answer_decode(self) -> None:
        if not self._answer_decode_target or self._busy or not self.isVisible():
            self._stop_answer_decode(render_final=bool(self._answer_decode_target and not self._busy))
            return
        self._answer_decode_tick += 1
        raw = (time.monotonic() - self._answer_decode_started) / self._answer_decode_dur
        if raw >= 1.0:
            self._stop_answer_decode(render_final=True)
            return
        # Начинаем с 0.18 -> 1.0, чтобы структура ответа считывалась сразу, а буквы хрустко дощёлкивались
        p = 0.18 + 0.82 * ease_out_cubic(raw)
        self._render_answer_decode_frame(p)

    def _stop_answer_decode(self, *, render_final: bool = True) -> None:
        self._answer_decode_timer.stop()
        target = self._answer_decode_target
        self._answer_decode_target = ""
        if render_final and target and not self._busy:
            sb = self.viewer.verticalScrollBar()
            prev_val = sb.value()
            self.viewer.setHtml(render_answer_html(target, self._theme_name))
            sb.setValue(prev_val)

    def play_entrance_animation(
        self,
        *,
        mode: str = "materialize",
        swap_from_dark: bool | None = None,
        scramble_answer: bool = False,
        duration: float | None = None,
    ) -> None:
        """Запустить 2-тактную анимацию: случайная сборка пикселей -> чёткий перебор знаков в буквы."""
        if self._closing:
            return
        is_pill = self._collapsed
        cell = 4 if is_pill else 6
        if duration is None:
            # Такт 1: пиксели собираются плавно (~0.78с), затем текст чисто дешифруется из знаков в буквы
            dur = (0.62 if is_pill else 0.78) if mode == "materialize" else 0.56
        else:
            dur = max(0.14, float(duration))

        self._dissolve.play(
            mode=mode,
            duration=dur,
            cell_size=cell,
            theme_name=self._theme_name,
            swap_from_dark=swap_from_dark,
        )
        self._scrambler.start(
            "brand",
            APP_BRAND,
            self.brand_lbl.setText,
            glyph_pool=PIXEL_GLYPHS,
            duration=1.35 if not is_pill else 1.05,
            delay=0.12,
            wave=0.38,
        )
        if not is_pill:
            self._scrambler.start(
                "credit",
                "maked by scandal099",
                self.credit_lbl.setText,
                glyph_pool=PIXEL_GLYPHS,
                duration=1.50,
                delay=0.22,
                wave=0.42,
            )
            if self._last_status_text and not self._busy:
                self._scrambler.start(
                    "status",
                    self._last_status_text,
                    self.status_lbl.setText,
                    glyph_pool=UI_GLYPHS,
                    duration=1.15,
                    delay=0.18,
                    wave=0.48,
                )
            if not self._listening:
                tag_target = self.telemetry.current_tag()
                self._scrambler.start(
                    "telemetry_tag",
                    tag_target,
                    lambda s: self.telemetry.set_state(
                        tag_override=None if s == tag_target else s,
                        clear_tag_override=(s == tag_target),
                    ),
                    glyph_pool=PIXEL_GLYPHS,
                    duration=1.10,
                    delay=0.18,
                    wave=0.40,
                )
            if not self._busy and self._last_error is None:
                if scramble_answer and self._last_answer:
                    self._start_answer_decode(self._last_answer, duration=1.20)
                elif not self._last_answer:
                    title, subtitle = self._idle_copy()

                    def _set_idle_title(s: str, sub: str = subtitle) -> None:
                        if self._busy or self._last_answer or self._last_error is not None:
                            return
                        self.viewer.setHtml(render_placeholder_html(s, sub, self._theme_name))

                    self._scrambler.start(
                        "idle_title",
                        title,
                        _set_idle_title,
                        glyph_pool=PIXEL_GLYPHS,
                        duration=1.28,
                        delay=0.22,
                        wave=0.45,
                    )

    def set_entrance_progress(self, progress: float, *, tick: int = 4) -> None:
        """Выставить точный кадр [0..1] 2-тактной анимации (пиксели завершаются раньше, текст дощёлкивается чисто)."""
        p = max(0.0, min(1.0, float(progress)))
        self._dissolve.set_progress(min(1.0, p * 1.65), tick=tick)
        self._scrambler.set_progress(p, tick=tick)
        if self._answer_decode_target:
            self._answer_decode_timer.stop()
            self._answer_decode_tick = tick
            if p >= 1.0:
                self._stop_answer_decode(render_final=True)
            else:
                self._render_answer_decode_frame(p)

    def finish_entrance_animation(self) -> None:
        """Мгновенно завершить анимацию появления и зафиксировать финальный текст."""
        self._dissolve.finish()
        self._scrambler.finish_all()
        self._stop_answer_decode(render_final=bool(self._answer_decode_target and not self._busy))
        if not self._listening:
            self.telemetry.set_state(clear_tag_override=True)

    # ================================================================== Paint / Live Animation / Drag / Resize

    def _tick_backdrop_anim(self) -> None:
        if self._closing or not self.isVisible():
            return
        # Переподнимаем окно в верх topmost-слоя (без активации и без фокуса).
        # Пока открыт диалог настроек — не трогаем, чтобы не перекрыть сам диалог.
        if sys.platform == "win32" and self._settings_dlg is None:
            try:
                bring_to_top(int(self.winId()))
            except Exception:
                pass
        self._bg_anim.step(0.042, working=self._busy)
        if not self._collapsed and not self._busy:
            # Нежное дыхание HUD-прицела даже в покое
            idle_phase = 0.5 + 0.14 * math.sin(self._bg_anim.t * 0.9)
            self.telemetry.set_state(phase=idle_phase)
        self.update()

    # ================================================================== Input desktop

    def _tick_desktop_watch(self) -> None:
        """Родитель на Default-desktop запускает копию оверлея на активном desktop."""
        if self._closing:
            return
        if self._desktop_child:
            self._ensure_overlay_stealth()
            # Запуск сразу на чужом desktop (SEB уже был открыт): родительского
            # watcher-процесса нет, поэтому сами следим за сменой активного desktop
            # (например, SEB упал/перезапустился) и переезжаем на новый.
            if self._desktop_watcher_pid == 0:
                self._migrate_to_active_desktop_if_needed()
            return
        try:
            foreign, active = foreign_input_desktop_active()
        except Exception:
            foreign, active = False, ""
        proc = self._desktop_child_proc
        if not foreign:
            if proc is not None:
                now = time.monotonic()
                if self._desktop_missing_since <= 0.0:
                    self._desktop_missing_since = now
                if now - self._desktop_missing_since >= 1.5:
                    self._stop_desktop_child()
            return
        self._desktop_missing_since = 0.0
        if proc is not None and proc.poll() is None and self._desktop_child_target == active:
            return
        if proc is not None:
            if proc.poll() is not None:
                log.warning("Дочерний оверлей завершился (код %s) — перезапускаю", proc.returncode)
            self._stop_desktop_child(restart_hotkeys=False)
        # Пока дочерний оверлей отсутствует/упал, возвращаем хоткеи родителю,
        # чтобы F9 не переставала работать в этот промежуток.
        if self._hotkey_thread is None and not self._closing:
            try:
                self._restart_hotkeys()
            except Exception:
                pass
        now = time.monotonic()
        if now - self._desktop_last_spawn < 1.0:
            return
        self._spawn_desktop_child(active)

    def _migrate_to_active_desktop_if_needed(self) -> None:
        if self._closing or self._desktop_migrating:
            return
        try:
            foreign, active = foreign_input_desktop_active()
        except Exception:
            return
        if not foreign or not active:
            return
        self._desktop_migrating = True
        env = dict(os.environ)
        env["NOITMO_DESKTOP_CHILD"] = "1"
        env.pop("NOITMO_WATCHER_PID", None)
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.abspath(sys.argv[0])]
        try:
            subprocess.Popen(cmd, cwd=os.getcwd(), env=env, close_fds=True)
            log.info("Активный desktop изменился (%s) — перезапускаю оверлей на нём", active)
        except Exception:
            log.exception("Не удалось перезапустить оверлей на активном desktop")
            self._desktop_migrating = False
            return
        self.quit_app()

    def _spawn_desktop_child(self, active_desktop: str) -> None:
        if self._closing:
            return
        env = dict(os.environ)
        env["NOITMO_DESKTOP_CHILD"] = "1"
        env["NOITMO_WATCHER_PID"] = str(os.getpid())
        try:
            env["NOITMO_PARENT_X"] = str(int(self.x()))
            env["NOITMO_PARENT_Y"] = str(int(self.y()))
        except Exception:
            pass
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.abspath(sys.argv[0])]
        try:
            proc = subprocess.Popen(cmd, cwd=os.getcwd(), env=env, close_fds=True)
        except Exception:
            log.exception("Не удалось запустить оверлей для активного desktop")
            self._desktop_last_spawn = time.monotonic()
            if self._hotkey_thread is None and not self._closing:
                try:
                    self._restart_hotkeys()
                except Exception:
                    pass
            return
        self._desktop_child_proc = proc
        self._desktop_child_target = active_desktop
        self._desktop_last_spawn = time.monotonic()
        self._desktop_missing_since = 0.0
        log.info("Активный desktop обнаружен (%s): запущен оверлей pid=%s", active_desktop, proc.pid)
        # Родительские хоткеи временно освобождаем — их регистрирует оверлей.
        if self._hotkey_thread is not None:
            thread = self._hotkey_thread
            self._hotkey_thread = None
            try:
                thread.stop()
                thread.join(0.6)
            except Exception:
                pass

    def _ensure_overlay_stealth(self) -> None:
        """Держать окно на активном desktop с WDA и без активации/захвата мыши.

        Внешний монитор слушает foreground/capture-start события, а не список
        окон. NOACTIVATE + WA_ShowWithoutActivating + перехват мыши в nativeEvent
        не дают ему увидеть окно, а WDA исключает окно из захвата экрана.
        """
        if self._closing or sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
            apply_capture_stealth(
                self, bool(self.cfg["ui"].get("exclude_from_capture", True))
            )
        except Exception:
            pass

    def _stop_desktop_child(self, *, restart_hotkeys: bool = True) -> None:
        proc = self._desktop_child_proc
        self._desktop_child_proc = None
        self._desktop_child_target = ""
        self._desktop_missing_since = 0.0
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                pass
        if restart_hotkeys and not self._closing and not self._desktop_child:
            try:
                self._restart_hotkeys()
            except Exception:
                pass

    def _tick_visibility_rescue(self) -> None:
        """Вернуть окно, если внешний монитор скрыл его через ShowWindow(SW_HIDE)."""
        if self._closing or not self._expect_visible or sys.platform != "win32":
            return
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return
            if is_window_visible(hwnd):
                self._rescue_hidden_since = 0.0
                return
            now = time.monotonic()
            if self._rescue_hidden_since <= 0.0:
                # Даём монитору зафиксировать успешное скрытие.
                self._rescue_hidden_since = now
                return
            if now - self._rescue_hidden_since < 0.01:
                return
            self._rescue_hidden_since = 0.0
            # Qt может уже считать окно скрытым — show() поднимет showEvent/анимацию,
            # затем нативный SW_SHOWNOACTIVATE гарантированно возвращает окно на экран.
            if not self.isVisible():
                self.show()
            show_window_no_activate(hwnd)
            if not self._anim_timer.isActive():
                self._anim_timer.start()
            self._sync_click_timer()
            self.update()
        except Exception:
            pass

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme_name)
        kind = "pill" if self._collapsed else "panel"
        pill_gap: tuple[int, int] | None = None
        if self._collapsed and hasattr(self, "brand_lbl") and hasattr(self, "mode_seg"):
            b_geo = self.brand_lbl.geometry()
            m_geo = self.mode_seg.geometry()
            if b_geo.width() > 0 and m_geo.left() > b_geo.right():
                # Реальный правый край текста «NO ITMO» внутри brand_lbl, чтобы камера стояла по центру просвета
                fm = QtGui.QFontMetrics(self.brand_lbl.font())
                txt_right = b_geo.left() + fm.horizontalAdvance(self.brand_lbl.text() or APP_BRAND) + 6
                pill_gap = (min(b_geo.right(), txt_right), m_geo.left() - 3)
        self._bg_anim.paint(
            p,
            self.width(),
            self.height(),
            theme_name=self._theme_name,
            kind=kind,
            radius=2.0,
            working=self._busy,
            pill_cam_gap=pill_gap,
        )
        rect = self.rect().adjusted(1, 1, -1, -1)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        if not self._exclude_from_capture:
            p.setPen(QtGui.QPen(QtGui.QColor("#FF3B30"), 2.0))
        else:
            p.setPen(QtGui.QPen(QtGui.QColor(pal.border_strong), 1.0))
        p.drawRect(rect)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._expect_visible = True
        apply_capture_stealth(self, self._exclude_from_capture)
        if not self._exclude_from_capture and not self._closing:
            self._stealth_off_banner.show_warning()
        if sys.platform == "win32" and self._desktop_child:
            hwnd = int(self.winId())
            if hwnd:
                set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self._sync_click_timer()
        self._update_avoid_rect()
        self.play_entrance_animation(mode="materialize", scramble_answer=bool(self._last_answer))

    def _button_at(self, pt: QtCore.QPoint):
        w = self.childAt(pt)
        while w is not None and w is not self:
            if isinstance(w, QtWidgets.QAbstractButton) and w.isEnabled() and w.isVisible():
                return w
            w = w.parentWidget()
        return None

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32" and self._desktop_child:
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message in (0x0200, 0x0201, 0x0202, 0x0203, 0x0204, 0x0205, 0x0207, 0x0208):
                        # lParam — физические клиентские координаты; берём логические
                        # координаты Qt из курсора, чтобы не было сдвига при масштабировании.
                        global_pt = QtGui.QCursor.pos()
                        pt = self.mapFromGlobal(global_pt)
                        x, y = pt.x(), pt.y()
                        global_pt = self.mapToGlobal(pt)
                        if msg.message == 0x0200:
                            if self._apply_pointer_move(global_pt):
                                return True, 0
                            return super().nativeEvent(eventType, message)
                        if msg.message == 0x0201:
                            btn = self._button_at(pt)
                            self._native_pressed_btn = btn
                            if btn is not None:
                                stealth_router().clear(self)
                                self._native_text_target = None
                                try:
                                    btn.setDown(True)
                                except Exception:
                                    pass
                            else:
                                text_target = self.childAt(pt)
                                if isinstance(text_target, (QtWidgets.QLineEdit, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit)):
                                    local = QtCore.QPointF(text_target.mapFrom(self, pt))
                                    ev = QtGui.QMouseEvent(
                                        QtCore.QEvent.Type.MouseButtonPress,
                                        local,
                                        QtCore.QPointF(global_pt),
                                        QtCore.Qt.MouseButton.LeftButton,
                                        QtCore.Qt.MouseButton.LeftButton,
                                        QtCore.Qt.KeyboardModifier.NoModifier,
                                    )
                                    QtWidgets.QApplication.sendEvent(text_target, ev)
                                    self._native_text_target = text_target
                                    stealth_router().activate(self, text_target, text_target)
                                    return True, 0
                                stealth_router().clear(self)
                                self._native_text_target = None
                                edges = self._resize_edges_at(QtCore.QPointF(x, y))
                                if edges:
                                    self._begin_native_resize(edges, global_pt)
                                elif y <= PILL_HEIGHT + 18:
                                    self._begin_native_move(global_pt)
                        elif msg.message == 0x0202:
                            if self._native_text_target is not None:
                                target = self._native_text_target
                                self._native_text_target = None
                                local = QtCore.QPointF(target.mapFrom(self, pt))
                                ev = QtGui.QMouseEvent(
                                    QtCore.QEvent.Type.MouseButtonRelease,
                                    local,
                                    QtCore.QPointF(global_pt),
                                    QtCore.Qt.MouseButton.LeftButton,
                                    QtCore.Qt.MouseButton.NoButton,
                                    QtCore.Qt.KeyboardModifier.NoModifier,
                                )
                                QtWidgets.QApplication.sendEvent(target, ev)
                                return True, 0
                            btn = self._button_at(pt)
                            pressed = self._native_pressed_btn
                            self._native_pressed_btn = None
                            if self._resize_origin is not None:
                                self._resize_origin = None
                                self._remember_geometry()
                                return True, 0
                            if self._drag_offset is not None:
                                self._drag_offset = None
                                self._remember_geometry()
                                return True, 0
                            if pressed is not None:
                                try:
                                    pressed.setDown(False)
                                except Exception:
                                    pass
                            if btn is not None and btn is pressed:
                                btn.click()
                        # Левая/правая/средняя кнопки мыши не должны доходить до Qt:
                        # иначе он делает SetCapture и внешний монитор снова видит окно.
                        return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self._hide_subject_menu()
        self._anim_timer.stop()
        self.finish_entrance_animation()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        # Внешний монитор может прислать WM_CLOSE чужому окну, если не смог его
        # скрыть. Не завершаем приложение из-за этого, пока окно должно быть видимо.
        if not self._closing and not self._allow_close:
            event.ignore()
            return
        if not self._closing:
            self.quit_app()
        event.accept()

    def moveEvent(self, event: QtGui.QMoveEvent) -> None:
        super().moveEvent(event)
        self._update_avoid_rect()

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        if not self._collapsed and not self._applying_collapse:
            self._expanded_w = max(MIN_EXPANDED_W, self.width())
            self._expanded_h = max(MIN_EXPANDED_H, self.height())
        self._dissolve.sync_geometry()
        self._update_avoid_rect()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape:
            if self._history_open:
                self._close_history_drawer()
                return
            if self._listening:
                self.cancel_listen()
                self._set_status("Запись звука отменена", "idle")
                return
            if self._busy:
                self._cancel_active()
                self._set_status("Отменено", "idle")
                return
        super().keyPressEvent(event)

    def _resize_edges_at(self, pos: QtCore.QPointF) -> QtCore.Qt.Edge:
        """Определить край/угол окна для 8-стороннего ресайза (в свёрнутой плашке — только левый/правый край)."""
        x, y = pos.x(), pos.y()
        w, h = float(self.width()), float(self.height())
        edges = QtCore.Qt.Edge(0)
        if self._collapsed:
            if x <= RESIZE_MARGIN:
                edges |= QtCore.Qt.Edge.LeftEdge
            elif x >= w - RESIZE_MARGIN:
                edges |= QtCore.Qt.Edge.RightEdge
            return edges
        if x <= RESIZE_MARGIN or (x <= CORNER_MARGIN and (y <= CORNER_MARGIN or y >= h - CORNER_MARGIN)):
            edges |= QtCore.Qt.Edge.LeftEdge
        elif x >= w - RESIZE_MARGIN or (x >= w - CORNER_MARGIN and (y <= CORNER_MARGIN or y >= h - CORNER_MARGIN)):
            edges |= QtCore.Qt.Edge.RightEdge
        if y <= RESIZE_MARGIN or (y <= CORNER_MARGIN and (x <= CORNER_MARGIN or x >= w - CORNER_MARGIN)):
            edges |= QtCore.Qt.Edge.TopEdge
        elif y >= h - RESIZE_MARGIN or (y >= h - CORNER_MARGIN and (x <= CORNER_MARGIN or x >= w - CORNER_MARGIN)):
            edges |= QtCore.Qt.Edge.BottomEdge
        return edges

    def _update_edge_cursor(self, _pos: QtCore.QPointF) -> None:
        # Оставляем обычную стрелку Windows — никакой ладони и никаких стрелок ресайза
        self.unsetCursor()

    def _begin_native_move(self, global_pos: QtCore.QPoint) -> None:
        self.finish_entrance_animation()
        self._drag_offset = global_pos - self.frameGeometry().topLeft()

    def _begin_native_resize(self, edges: QtCore.Qt.Edge, global_pos: QtCore.QPoint) -> None:
        if not edges:
            return
        self.finish_entrance_animation()
        self._resize_origin = (global_pos, QtCore.QRect(self.geometry()), edges)

    def _begin_resize(self, edges: QtCore.Qt.Edge, global_pos: QtCore.QPoint) -> bool:
        """Начать изменение размера: в обычном режиме — нативно, в SEB — вручную."""
        if not edges:
            return False
        if not self._desktop_child:
            try:
                wh = self.windowHandle()
                if wh is not None and wh.startSystemResize(edges):
                    self._remember_geometry()
                    return True
            except Exception:
                pass
        self._begin_native_resize(edges, global_pos)
        return True

    def _apply_pointer_move(self, global_pos: QtCore.QPoint) -> bool:
        if self._resize_origin is not None:
            origin_pt, origin_rect, edges = self._resize_origin
            diff = global_pos - origin_pt
            g = QtCore.QRect(origin_rect)
            min_w = MIN_EXPANDED_W
            min_h = PILL_HEIGHT if self._collapsed else MIN_EXPANDED_H
            if edges & QtCore.Qt.Edge.RightEdge:
                g.setRight(g.left() + max(min_w, origin_rect.width() + diff.x()) - 1)
            if edges & QtCore.Qt.Edge.LeftEdge:
                nw = max(min_w, origin_rect.width() - diff.x())
                g.setLeft(origin_rect.right() - nw + 1)
            if not self._collapsed:
                if edges & QtCore.Qt.Edge.BottomEdge:
                    g.setBottom(g.top() + max(min_h, origin_rect.height() + diff.y()) - 1)
                if edges & QtCore.Qt.Edge.TopEdge:
                    nh = max(min_h, origin_rect.height() - diff.y())
                    g.setTop(origin_rect.bottom() - nh + 1)
            self.setGeometry(g)
            return True
        if self._drag_offset is not None:
            self.move(global_pos - self._drag_offset)
            return True
        return False

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            edges = self._resize_edges_at(event.position())
            if edges:
                self._begin_resize(edges, event.globalPosition().toPoint())
                event.accept()
                return
            if event.position().y() <= PILL_HEIGHT + 18:
                self._begin_native_move(event.globalPosition().toPoint())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._apply_pointer_move(event.globalPosition().toPoint()):
            event.accept()
            return
        self._update_edge_cursor(event.position())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._resize_origin is not None:
            self._resize_origin = None
            self._remember_geometry()
            self._update_edge_cursor(event.position())
            event.accept()
            return
        if self._drag_offset is not None:
            self._drag_offset = None
            self._remember_geometry()
            self._update_edge_cursor(event.position())
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            delta = 0.05 if event.angleDelta().y() > 0 else -0.05
            op = round(max(0.35, min(1.0, float(self.cfg["ui"]["opacity"]) + delta)), 2)
            self.cfg["ui"]["opacity"] = op
            self._apply_opacity()
            self._schedule_save()
            event.accept()
            return
        super().wheelEvent(event)

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        etype = event.type()
        if etype == QtCore.QEvent.Type.MouseButtonPress and isinstance(obj, QtWidgets.QWidget):
            menu = getattr(self, "subject_menu", None)
            if menu is not None and menu.isVisible():
                if not (obj is menu or menu.isAncestorOf(obj) or obj is getattr(self, "subject_btn", None)):
                    menu.hide()
            if (
                not self._desktop_child
                and obj.window() is self
                and isinstance(event, QtGui.QMouseEvent)
                and event.button() == QtCore.Qt.MouseButton.LeftButton
                and self._resize_origin is None
            ):
                gpos = event.globalPosition().toPoint()
                lpt = self.mapFromGlobal(gpos)
                edges = self._resize_edges_at(QtCore.QPointF(lpt))
                if edges and self._begin_resize(edges, gpos):
                    return True
        if not self._desktop_child and self._resize_origin is not None:
            if etype == QtCore.QEvent.Type.MouseMove and isinstance(event, QtGui.QMouseEvent):
                if self._apply_pointer_move(event.globalPosition().toPoint()):
                    return True
            elif etype == QtCore.QEvent.Type.MouseButtonRelease and isinstance(event, QtGui.QMouseEvent):
                self._resize_origin = None
                self._remember_geometry()
                return True
        grip = getattr(self, "grip", None)
        if grip is not None and obj is grip and not self._collapsed:
            if etype == QtCore.QEvent.Type.MouseButtonPress:
                me = event  # type: ignore[assignment]
                if me.button() == QtCore.Qt.MouseButton.LeftButton:
                    self._begin_resize(
                        QtCore.Qt.Edge.BottomEdge | QtCore.Qt.Edge.RightEdge,
                        me.globalPosition().toPoint(),
                    )
                    return True
            if etype == QtCore.QEvent.Type.MouseMove and self._resize_origin is not None:
                me = event  # type: ignore[assignment]
                origin_pt, origin_rect, _edges = self._resize_origin
                diff = me.globalPosition().toPoint() - origin_pt
                nw = max(MIN_EXPANDED_W, origin_rect.width() + diff.x())
                nh = max(MIN_EXPANDED_H, origin_rect.height() + diff.y())
                self._expanded_w, self._expanded_h = nw, nh
                self.resize(nw, nh)
                return True
            if etype == QtCore.QEvent.Type.MouseButtonRelease and self._resize_origin is not None:
                self._resize_origin = None
                self._remember_geometry()
                return True
        elif obj in (
            getattr(self, "brand_lbl", None),
            getattr(self, "telemetry", None),
            getattr(self, "status_lbl", None),
            getattr(self, "credit_lbl", None),
        ):
            if etype == QtCore.QEvent.Type.MouseButtonPress:
                me = event  # type: ignore[assignment]
                if me.button() == QtCore.Qt.MouseButton.LeftButton:
                    self._begin_native_move(me.globalPosition().toPoint())
                    return True
            elif etype == QtCore.QEvent.Type.MouseMove and self._drag_offset is not None:
                me = event  # type: ignore[assignment]
                self.move(me.globalPosition().toPoint() - self._drag_offset)
                return True
            elif etype == QtCore.QEvent.Type.MouseButtonRelease and self._drag_offset is not None:
                self._drag_offset = None
                self._remember_geometry()
                return True
        return super().eventFilter(obj, event)

    # ================================================================== Geometry & Layout

    def _init_position(self) -> None:
        l, t, r, b = physical_to_logical_rect(virtual_screen_bounds())
        screen = QtGui.QGuiApplication.primaryScreen()
        sw = screen.availableGeometry().width() if screen else 1920
        x = self.cfg["ui"].get("x")
        y = self.cfg["ui"].get("y")
        if self._desktop_child:
            px = os.environ.get("NOITMO_PARENT_X")
            py = os.environ.get("NOITMO_PARENT_Y")
            if px is not None and py is not None:
                try:
                    x, y = int(px), int(py)
                except Exception:
                    pass
        if x is None or y is None:
            x = sw - self._expanded_w - 28
            y = 32
        # Держим окно целиком в пределах виртуального экрана, чтобы оно не
        # оказывалось под панелью задач / за экраном и кнопки оставались кликабельными.
        w = max(MIN_EXPANDED_W, int(self._expanded_w))
        h = max(PILL_HEIGHT, int(self._expanded_h))
        x = max(l, min(int(x), max(l, r - w)))
        y = max(t, min(int(y), max(t, b - h)))
        self.move(x, y)

    def _apply_opacity(self) -> None:
        self.setWindowOpacity(float(self.cfg["ui"].get("opacity", 0.95)))

    def _apply_collapsed_state(self, *, initial: bool = False) -> None:
        self._applying_collapse = True
        try:
            if self._collapsed:
                self._hide_subject_menu()
                self.workspace.hide()
                self.collapse_btn.setText("▾")
                self.setFixedHeight(PILL_HEIGHT)
                self.setMinimumWidth(MIN_EXPANDED_W)
                self.setMaximumHeight(PILL_HEIGHT)
                self.resize(max(MIN_EXPANDED_W, self._expanded_w), PILL_HEIGHT)
            else:
                self.setMinimumWidth(MIN_EXPANDED_W)
                self.setMinimumHeight(MIN_EXPANDED_H)
                self.setMaximumHeight(1400)
                self.workspace.show()
                self.collapse_btn.setText("▴")
                self.resize(self._expanded_w, self._expanded_h)
        finally:
            self._applying_collapse = False
        self.cfg["ui"]["collapsed"] = self._collapsed
        self._sync_click_timer()
        self._update_avoid_rect()
        self.update()
        if not initial:
            self._schedule_save()

    def _remember_geometry(self) -> None:
        if not self._collapsed:
            self._expanded_w = max(MIN_EXPANDED_W, self.width())
            self._expanded_h = max(MIN_EXPANDED_H, self.height())
        geom = {
            "x": self.x(),
            "y": self.y(),
            "w": self._expanded_w,
            "h": self._expanded_h,
            "collapsed": self._collapsed,
        }
        self.cfg["ui"].update(geom)
        self._schedule_save()

    def _update_avoid_rect(self) -> None:
        if not self.isVisible() or self._collapsed:
            self._anchors.set_avoid_rect(None)
        else:
            g = self.frameGeometry()
            self._anchors.set_avoid_rect((g.left(), g.top(), g.right(), g.bottom()))

    # ================================================================== Click-through

    def _sync_click_timer(self) -> None:
        should_poll = self._click_through and self.isVisible() and not self._collapsed
        if should_poll:
            if not self._click_timer.isActive():
                self._click_timer.start()
        else:
            self._click_timer.stop()
            if self._transparent_active:
                hwnd = int(self.winId())
                if hwnd:
                    set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, False)
                self._transparent_active = False

    def _tick_click_through(self) -> None:
        pos = get_cursor_pos()
        if pos is None:
            return
        lx, ly = physical_to_logical_point(pos[0], pos[1])
        tl = self.viewer.mapToGlobal(QtCore.QPoint(0, 0))
        rect = QtCore.QRect(tl, self.viewer.size())
        inside = rect.contains(lx, ly)
        if inside != self._transparent_active:
            hwnd = int(self.winId())
            if hwnd:
                set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, inside)
            self._transparent_active = inside

    def toggle_click_through(self) -> None:
        self._click_through = not self._click_through
        self.cfg["ui"]["click_through"] = self._click_through
        self._sync_click_button()
        self._sync_click_timer()
        self._schedule_save()
        if not self._busy:
            self._set_status("Клики сквозь текст: вкл" if self._click_through else "Клики сквозь текст: выкл", "done", animate=True)

    # ================================================================== Mode / Buttons

    def set_solve_mode(self, mode: str) -> None:
        if mode == "balanced":
            mode = "fast"
        if mode not in ("fast", "pro", "ultra"):
            return
        self.cfg["solve_mode"] = mode
        self._sync_mode_buttons()
        self.telemetry.set_state(mode=mode, clear_tag_override=True)
        if self.isVisible() and not self._collapsed:
            tag_target = self.telemetry.current_tag()
            self._scrambler.start(
                "telemetry_tag",
                tag_target,
                lambda s: self.telemetry.set_state(
                    tag_override=None if s == tag_target else s,
                    clear_tag_override=(s == tag_target),
                ),
                glyph_pool=PIXEL_GLYPHS,
                duration=0.60,
                wave=0.40,
            )
        self._schedule_save()
        names = {"fast": "Fast (Helium)", "pro": "Pro (Helium HIGH)", "ultra": "Ultra (Carbon)"}
        if not self._busy:
            self._set_status(f"Режим: {names[mode]}", "idle", animate=True)

    def _sync_mode_buttons(self) -> None:
        p = theme.get_palette(self._theme_name)
        cur = self.cfg.get("solve_mode", "fast")
        if cur == "balanced":
            cur = "fast"
        for code, btn in self._mode_btns.items():
            if code == cur:
                btn.setStyleSheet(
                    f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.seg_active_bg}; color:{p.seg_active_fg}; "
                    f"border:1px solid {p.seg_active_border}; border-radius:1px; "
                    f"padding:0; font-size:12px; font-weight:700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:transparent; color:{p.text_muted}; "
                    f"border:1px solid transparent; border-radius:1px; "
                    f"padding:0; font-size:12px; font-weight:500; }}"
                    f"QPushButton:hover {{ background:{p.bg_hover}; color:{p.text_primary}; }}"
                )

    def _sync_listen_button(self) -> None:
        p = theme.get_palette(self._theme_name)
        self.listen_btn.set_theme(self._theme_name)
        self.listen_btn.set_listening(self._listening)
        if not self._listening:
            self.listen_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_primary}; "
                f"border:1px solid {p.border}; border-radius:2px; padding:0 4px; font-size:12px; font-weight:500; }}"
                f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
            )

    def _sync_auto_button(self) -> None:
        p = theme.get_palette(self._theme_name)
        if self._auto_enabled:
            self.auto_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.seg_active_bg}; color:{p.seg_active_fg}; "
                f"border:1px solid {p.seg_active_border}; border-radius:2px; padding:0 5px; font-size:12px; font-weight:700; }}"
            )
        else:
            self.auto_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_secondary}; "
                f"border:1px solid {p.border}; border-radius:2px; padding:0 5px; font-size:12px; font-weight:600; }}"
                f"QPushButton:hover {{ background:{p.bg_hover}; color:{p.text_primary}; border-color:{p.border_strong}; }}"
            )

    def _sync_click_button(self) -> None:
        p = theme.get_palette(self._theme_name)
        if self._click_through:
            self.click_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.accent}; color:{p.accent_fg}; "
                f"border:1px solid {p.accent}; border-radius:2px; padding:0; font-size:11px; font-weight:700; }}"
            )
        else:
            self.click_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_muted}; "
                f"border:1px solid {p.border}; border-radius:2px; padding:0; font-size:11px; font-weight:600; }}"
            )

    def _sync_stealth_ui(self, *, show_floating: bool = True) -> None:
        p = theme.get_palette(self._theme_name)
        self.stealth_warn_bar.setStyleSheet(
            "QFrame#stealthWarnBar { background:#B91C1C; border:2px solid #FF4D4F; border-radius:2px; }"
        )
        self.stealth_warn_lbl.setStyleSheet(
            f"font-family:{theme.FONT_UI}; color:#FFFFFF; font-size:12px; font-weight:800; "
            f"letter-spacing:0.3px; background:transparent;"
        )
        self.stealth_restore_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_UI}; background:#FFFFFF; color:#991B1B; "
            f"border:1px solid #FFFFFF; border-radius:2px; padding:0 10px; font-size:11.5px; font-weight:700; }}"
            f"QPushButton:hover {{ background:#FEE2E2; }}"
        )
        if self._exclude_from_capture:
            self.stealth_btn.setText("Стелс: ВКЛ")
            self.stealth_btn.setToolTip(
                "Режим невидимости ВКЛ — окна скрыты на записи и захвате экрана.\n"
                "Нажмите, чтобы временно выключить (после перезапуска включится снова)."
            )
            self.stealth_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_UI}; background:{p.bg_surface}; color:{p.text_secondary}; "
                f"border:1px solid {p.border}; border-radius:2px; padding:0 8px; font-size:11px; font-weight:600; }}"
                f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; color:{p.text_primary}; }}"
            )
            self.stealth_warn_bar.hide()
            self._stealth_off_banner.hide_warning()
        else:
            self.stealth_btn.setText("⚠ ВИДНО")
            self.stealth_btn.setToolTip(
                "ВНИМАНИЕ: режим невидимости ВЫКЛЮЧЕН! Окна видны на захвате экрана.\n"
                "Нажмите, чтобы немедленно включить обратно."
            )
            self.stealth_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_UI}; background:#DC2626; color:#FFFFFF; "
                f"border:1px solid #FF6B6B; border-radius:2px; padding:0 8px; font-size:11px; font-weight:800; }}"
                f"QPushButton:hover {{ background:#B91C1C; border-color:#FFFFFF; }}"
            )
            self.stealth_warn_bar.show()
            if show_floating and not self._closing:
                self._stealth_off_banner.show_warning()

    def set_capture_stealth(self, enabled: bool) -> None:
        """Включить или временно отключить режим невидимости на захвате экрана (сбросится в ВКЛ при перезапуске)."""
        val = bool(enabled)
        self._exclude_from_capture = val
        self.cfg["ui"]["exclude_from_capture"] = val
        self._anchors.set_exclude_from_capture(val)
        self._snip.set_exclude_capture(val)
        apply_capture_stealth(self, val)
        if self._settings_dlg is not None:
            try:
                apply_capture_stealth(self._settings_dlg, val)
                if hasattr(self._settings_dlg, "chk_exclude") and self._settings_dlg.chk_exclude.isChecked() != val:
                    self._settings_dlg.chk_exclude.blockSignals(True)
                    self._settings_dlg.chk_exclude.setChecked(val)
                    self._settings_dlg.chk_exclude.blockSignals(False)
                    self._settings_dlg._sync_stealth_warning()
            except Exception:
                pass
        self._sync_stealth_ui(show_floating=True)
        if not self._busy:
            if val:
                self._set_status("Режим невидимости включён — окна скрыты от захвата экрана", "done")
            else:
                self._set_status("⚠ РЕЖИМ НЕВИДИМОСТИ ВЫКЛЮЧЕН — окна видны на захвате экрана!", "error")
        self.update()

    def toggle_capture_stealth(self) -> None:
        self.set_capture_stealth(not self._exclude_from_capture)

    def _sync_subject_btn(self) -> None:
        code = str(self.cfg.get("subject", "auto") or "auto")
        lbl = SUBJECT_LABELS.get(code, SUBJECT_LABELS["auto"])
        self.subject_btn.setText(f"{lbl}  ▾")
        self.subject_btn.setToolTip(f"Профиль предмета: {lbl}. Нажмите, чтобы выбрать.")

    def _hide_subject_menu(self) -> None:
        menu = getattr(self, "subject_menu", None)
        if menu is not None and menu.isVisible():
            menu.hide()

    def _toggle_subject_menu(self) -> None:
        menu = getattr(self, "subject_menu", None)
        if menu is None:
            return
        if menu.isVisible():
            menu.hide()
            return
        menu.adjustSize()
        mw = max(self.subject_btn.width(), min(220, max(180, menu.sizeHint().width())))
        mw = min(mw, max(120, self.width() - 12))
        menu.setFixedWidth(mw)
        menu.adjustSize()
        tl = self.subject_btn.mapTo(self, QtCore.QPoint(0, 0))
        x = max(6, min(tl.x(), self.width() - mw - 6))
        y = tl.y() + self.subject_btn.height() + 3
        if y + menu.height() > self.height() - 6:
            y = max(6, tl.y() - menu.height() - 3)
        menu.move(x, y)
        menu.raise_()
        menu.show()

    def _set_subject(self, code: str) -> None:
        if code not in SUBJECT_LABELS:
            code = "auto"
        self.cfg["subject"] = code
        self._sync_subject_btn()
        self._hide_subject_menu()
        self._schedule_save()
        self._set_status(
            f"Профиль: {SUBJECT_LABELS.get(code, SUBJECT_LABELS['auto'])}", "done", animate=True
        )

    def _set_status(self, text: str, state: str = "idle", *, animate: bool = False) -> None:
        self._last_status_text = text
        self._last_status_state = state
        p = theme.get_palette(self._theme_name)
        colors = {
            "idle": p.text_secondary,
            "working": p.text_primary,
            "done": p.signal,
            "error": p.danger,
        }
        tc = colors.get(state, p.text_secondary)
        self.status_lbl.setStyleSheet(f"color:{tc};font-size:12px;font-weight:{'700' if state != 'idle' else '400'};")
        self._scrambler.cancel("status")
        if animate and self.isVisible() and not self._collapsed:
            self._scrambler.start("status", text, self.status_lbl.setText, glyph_pool=UI_GLYPHS, duration=0.60, wave=0.52)
        else:
            self.status_lbl.setText(text)

    def _render_idle(self) -> None:
        self._last_error = None
        if not is_configured(self.cfg):
            self._set_status("Войдите через Telegram или ключ из @no_itmo_bot", "error")
            self.viewer.setHtml(
                render_placeholder_html(
                    f"Добро пожаловать в {APP_BRAND} v5",
                    "Войдите через Telegram или введите лицензионный ключ\n"
                    "из @no_itmo_bot.",
                    self._theme_name,
                )
            )
            return
        hk_s = self.cfg["hotkeys"].get("solve", "F8")
        hk_sn = self.cfg["hotkeys"].get("snip", "Alt+S")
        hk_l = self.cfg["hotkeys"].get("listen", "Alt+A")
        self._set_status(f"Готов · {hk_s} — решить · {hk_l} — слушать", "idle")
        self.viewer.setHtml(
            render_placeholder_html(
                f"Нажмите {hk_s} или «Решить»",
                f"{hk_sn} — выделить зону · {hk_l} — слушать звук\n"
                "Профиль «Чертёж / Схема» — HD-захват и прицелы",
                self._theme_name,
            )
        )

    # ================================================================== Audio listening (WASAPI)

    def toggle_listen(self) -> None:
        if self._closing:
            return
        if self._listening:
            self._finish_listen_and_solve()
            return
        if not is_configured(self.cfg):
            self._force_logout("Войдите в аккаунт для прослушивания заданий.")
            return
        if self._busy:
            self._cancel_active()

        src = str(self.cfg.get("audio_source", "system") or "system").strip().lower()
        rec = AudioRecorder(source=src, max_seconds=MAX_RECORD_SECONDS)
        try:
            rec.start()
        except AudioCaptureError as exc:
            self._last_error = ("Не удалось запустить запись звука", str(exc))
            self._set_status("Ошибка захвата аудио", "error")
            if self._collapsed:
                self._collapsed = False
                self._apply_collapsed_state()
            self.viewer.setHtml(render_error_html(*self._last_error, self._theme_name))
            return

        self._recorder = rec
        self._listening = True
        self._sync_listen_button()
        src_tag = {"system": "ПК", "mic": "МИК", "both": "ПК+МИК"}.get(src, "ПК")
        self.audio_eq_bar.reset(src_tag)
        self.audio_eq_bar.show()
        self.listen_btn.update_levels([], "0:00")
        self.telemetry.set_state(elapsed=0.0, active=True, phase=0.2, tag_override=f"REC // {src_tag}")
        hk_l = str(self.cfg.get("hotkeys", {}).get("listen", "Alt+A") or "Alt+A")
        self._set_status(f"Слушаю {src_tag}… 0:00 · «Слушать» / {hk_l} — решить", "working")
        self._listen_timer.start()

    def cancel_listen(self) -> None:
        self._listen_timer.stop()
        rec = self._recorder
        self._recorder = None
        was = self._listening
        self._listening = False
        self.audio_eq_bar.hide()
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        if was:
            self._sync_listen_button()
            self.telemetry.set_state(active=False, phase=0.5, clear_tag_override=True)

    def _tick_listen(self) -> None:
        if not self._listening or self._recorder is None or self._closing:
            self._listen_timer.stop()
            self.audio_eq_bar.hide()
            return
        el = self._recorder.elapsed_sec
        mm = int(el) // 60
        ss = int(el) % 60
        timer_str = f"{mm}:{ss:02d}"
        bands, lvl, db_val, has_sig = self._recorder.get_spectrum(num_bands=self.audio_eq_bar.NUM_BANDS)
        src = str(self._recorder.source)
        src_tag = {"system": "ПК", "mic": "МИК", "both": "ПК+МИК"}.get(src, "ПК")
        self.listen_btn.update_levels(bands, timer_str)
        self.audio_eq_bar.update_frame(
            bands,
            elapsed=el,
            db_val=db_val,
            has_signal=has_sig,
            source_tag=src_tag,
            dt=0.033,
        )
        phase = 0.08 + 0.86 * lvl
        self.telemetry.set_state(elapsed=el, active=True, phase=phase, tag_override=f"REC // {src_tag}")
        hk_l = str(self.cfg.get("hotkeys", {}).get("listen", "Alt+A") or "Alt+A")
        sig_hint = "звук есть" if has_sig else "тишина"
        self._set_status(f"Слушаю {src_tag} ({sig_hint}) · {timer_str} · {hk_l} — решить", "working")
        if el >= MAX_RECORD_SECONDS - 0.15:
            self._finish_listen_and_solve()

    def _finish_listen_and_solve(self) -> None:
        self._listen_timer.stop()
        rec_obj = self._recorder
        self._recorder = None
        self._listening = False
        self.audio_eq_bar.hide()
        self._sync_listen_button()
        self.telemetry.set_state(active=False, phase=0.5, clear_tag_override=True)
        if rec_obj is None:
            return
        recording = rec_obj.stop()
        if recording.duration_sec < 0.25:
            self._set_status("Запись слишком короткая (< 0.3с)", "idle")
            return
        if not recording.has_signal:
            msg = (
                "За время записи не зафиксировано ни одного звука.\n"
                "Проверьте громкость видео/аудио на ПК или переключите источник на «Микрофон» в настройках ⚙."
            )
            self._last_error = ("Звук не зафиксирован", msg)
            self._set_status("Тишина — запрос не отправлен", "error")
            if not self._collapsed:
                self.viewer.setHtml(render_error_html(*self._last_error, self._theme_name))
            return
        self._trigger_solve(
            region_bounds=None,
            mode_override=None,
            audio_wav=recording.wav_bytes,
            audio_duration=recording.duration_sec,
        )

    # ================================================================== Solve pipeline

    def _cancel_active(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None
        self._busy = False
        self._status_timer.stop()
        self._render_timer.stop()
        self._scrambler.cancel("idle_title")
        self._stop_answer_decode(render_final=False)
        self.telemetry.set_state(active=False, phase=0.5)

    def solve_now(self) -> None:
        self._trigger_solve(region_bounds=None, mode_override=None)

    def start_snip(self) -> None:
        if self._closing:
            return
        if not is_configured(self.cfg):
            self._force_logout("Войдите в аккаунт.")
            return
        self._anchors.set_visible(False)
        self._expect_visible = False
        self.hide()
        QtCore.QTimer.singleShot(80, self._snip.start)

    def _on_snip_selected(self, l: int, t: int, r: int, b: int) -> None:
        self.show()
        self._anchors.set_visible(True)
        self._trigger_solve(region_bounds=(l, t, r, b), mode_override=None)

    def _on_snip_cancelled(self) -> None:
        self.show()
        self._anchors.set_visible(True)

    def recheck_pro(self) -> None:
        if self._closing or self._last_jpeg is None:
            self.solve_now()
            return
        self._launch(
            solve_mode="pro",
            reuse_jpeg=self._last_jpeg,
            reuse_dims=self._last_dims,
            followup_question="Перепроверь все задания на этом снимке независимо и исправь, если прошлый ответ был неверен.",
            previous_answer=self._last_answer or None,
        )

    def _submit_followup(self) -> None:
        q = self.followup_edit.text().strip()
        if not q:
            return
        self.followup_edit.clear()
        self._start_followup(q)

    def _start_followup(self, question: str) -> None:
        if not is_configured(self.cfg):
            self._force_logout("Войдите в аккаунт.")
            return
        self._launch(
            solve_mode=self.cfg.get("solve_mode", "fast"),
            reuse_jpeg=self._last_jpeg,
            reuse_dims=self._last_dims,
            followup_question=question,
            previous_answer=self._last_answer or None,
        )

    def _trigger_solve(
        self,
        *,
        region_bounds: tuple[int, int, int, int] | None,
        mode_override: str | None,
        pre_image: Image.Image | None = None,
        pre_bounds: tuple[int, int, int, int] | None = None,
        pre_sig: Image.Image | None = None,
        audio_wav: bytes | None = None,
        audio_duration: float = 0.0,
    ) -> None:
        if self._closing:
            return
        if not is_configured(self.cfg):
            self._force_logout("Войдите в аккаунт.")
            return
        if not self.isVisible():
            self.show()
        if self._collapsed:
            self._collapsed = False
            self._apply_collapsed_state()
        self._launch(
            solve_mode=mode_override or self.cfg.get("solve_mode", "fast"),
            region_bounds=region_bounds,
            pre_image=pre_image,
            pre_bounds=pre_bounds,
            pre_sig=pre_sig,
            audio_wav=audio_wav,
            audio_duration=audio_duration,
        )

    def _launch(
        self,
        *,
        solve_mode: str,
        region_bounds: tuple[int, int, int, int] | None = None,
        pre_image: Image.Image | None = None,
        pre_bounds: tuple[int, int, int, int] | None = None,
        pre_sig: Image.Image | None = None,
        reuse_jpeg: bytes | None = None,
        reuse_dims: tuple[int, int] | None = None,
        followup_question: str | None = None,
        previous_answer: str | None = None,
        audio_wav: bytes | None = None,
        audio_duration: float = 0.0,
    ) -> None:
        self._cancel_active()
        self._gen += 1
        gen = self._gen
        cancel = threading.Event()
        self._cancel_event = cancel
        self._busy = True
        self._solve_started_at = time.monotonic()
        self._last_elapsed = 0.0
        self._current_mode = solve_mode
        self._raw_answer = ""
        self._last_rendered_clean = ""
        self._last_error = None
        self._stream_braces = 0
        self._stream_anchor_sigs = set()
        self._stream_anchors_merged = False
        self.chips_row.hide()

        self.telemetry.set_state(elapsed=0.0, active=True, mode=solve_mode, clear_tag_override=True)
        if audio_wav:
            self._set_status(f"Анализирую аудио ({audio_duration:.0f}с) и экран…", "working")
            self.viewer.setHtml(
                render_placeholder_html(
                    "Слушаю и решаю…",
                    f"Аудиозапись ({audio_duration:.1f}с) и снимок отправлены в модель, ответ появится через 2–5 сек.",
                    self._theme_name,
                )
            )
        elif self.cfg.get("subject") == "drawing":
            self._set_status("Изучаю чертёж в HD…", "working")
            self.viewer.setHtml(
                render_placeholder_html(
                    "Анализирую чертёж / схему…",
                    "Снимок повышенной чёткости (HD) отправлен в модель, ответ появится через 2–5 сек.",
                    self._theme_name,
                )
            )
        else:
            self._set_status("Анализирую задание…", "working")
            self.viewer.setHtml(
                render_placeholder_html("Решаю задачу…", "Снимок отправлен в модель, ответ появится через 1–3 сек.", self._theme_name)
            )
        self._status_timer.start()
        self._render_timer.start()

        cfg_snap = copy.deepcopy(self.cfg)
        threading.Thread(
            target=self._solve_worker,
            kwargs={
                "gen": gen,
                "cfg": cfg_snap,
                "solve_mode": solve_mode,
                "cancel": cancel,
                "region_bounds": region_bounds,
                "pre_image": pre_image,
                "pre_bounds": pre_bounds,
                "pre_sig": pre_sig,
                "reuse_jpeg": reuse_jpeg,
                "reuse_dims": reuse_dims,
                "followup_question": followup_question,
                "previous_answer": previous_answer,
                "audio_wav": audio_wav,
                "started_at": self._solve_started_at,
            },
            name=f"v4-solver-{gen}",
            daemon=True,
        ).start()

    def _capture_from_ui_thread(self, rect: tuple[int, int, int, int]) -> Image.Image | None:
        """Фолбэк-захват через главный UI-поток (уже привязанный к активному desktop)."""
        if self._closing:
            return None
        if threading.current_thread() is threading.main_thread():
            return self._do_ui_thread_capture(rect)
        ev = threading.Event()
        box: dict[str, Any] = {"event": ev, "image": None}
        self._bridge.ui_capture_req.emit(rect, box)
        ev.wait(timeout=1.5)
        return box.get("image")

    def _on_ui_capture_req(self, rect: tuple[int, int, int, int], box: dict[str, Any]) -> None:
        try:
            if not self._closing:
                box["image"] = self._do_ui_thread_capture(rect)
        except Exception:
            box["image"] = None
        finally:
            ev = box.get("event")
            if ev is not None:
                ev.set()

    def _do_ui_thread_capture(self, rect: tuple[int, int, int, int]) -> Image.Image | None:
        """Выполнить захват прямо в главном UI-потоке (Qt grabWindow + GDI/PrintWindow)."""
        try:
            screen = QtGui.QGuiApplication.primaryScreen()
            if screen is not None:
                ll, lt, lr, lb = physical_to_logical_rect(rect)
                lw, lh = max(1, lr - ll), max(1, lb - lt)
                pm = screen.grabWindow(0, ll, lt, lw, lh)
                if not pm.isNull():
                    qimg = pm.toImage().convertToFormat(QtGui.QImage.Format.Format_RGB888)
                    w, h = qimg.width(), qimg.height()
                    if w > 0 and h > 0:
                        bpl = qimg.bytesPerLine()
                        ptr = qimg.constBits()
                        buf = bytes(ptr[: bpl * h])
                        img = Image.frombytes("RGB", (w, h), buf, "raw", "RGB", bpl, 1)
                        if not is_frame_black(img):
                            return img
        except Exception:
            pass
        gdi_img = grab_gdi_srccopy(rect)
        if gdi_img is not None and not is_frame_black(gdi_img):
            return gdi_img
        return grab_print_window(rect)

    def _solve_worker(
        self,
        *,
        gen: int,
        cfg: dict[str, Any],
        solve_mode: str,
        cancel: threading.Event,
        region_bounds: tuple[int, int, int, int] | None,
        pre_image: Image.Image | None,
        pre_bounds: tuple[int, int, int, int] | None,
        pre_sig: Image.Image | None,
        reuse_jpeg: bytes | None,
        reuse_dims: tuple[int, int] | None,
        followup_question: str | None,
        previous_answer: str | None,
        audio_wav: bytes | None,
        started_at: float,
    ) -> None:
        try:
            if reuse_jpeg is not None:
                jpeg = reuse_jpeg
                dims = reuse_dims or (0, 0)
                sig = pre_sig
                raw_img = None
                bounds = (0, 0, 0, 0)
            else:
                if pre_image is not None and pre_bounds is not None:
                    raw_img, bounds = pre_image, pre_bounds
                    if not audio_wav and is_frame_black(raw_img):
                        raise ScreenCaptureBlockedError(
                            "Активное окно вернуло полностью чёрный кадр во всех способах захвата.\n"
                            "Решение НЕ списано — баланс остался прежним.\n\n"
                            "Причина: окно защищено от захвата экрана системой Windows (например, Safe Exam Browser 3.10+ "
                            "с запретом захвата экрана в .seb-конфиге или DRM-плеер). "
                            "Для аудио-заданий можно использовать «Слушать» (Alt+A), либо ввести вопрос текстом в поле ниже."
                        )
                else:
                    raw_img, bounds = grab_screen_scoped(
                        scope=cfg.get("capture_scope", "active_window"),
                        bounds=region_bounds,
                        ui_fallback=self._capture_from_ui_thread,
                        allow_black=bool(audio_wav),
                    )
                if cancel.is_set():
                    return
                max_side = int(cfg.get("image_max_side", 1920))
                quality = int(cfg.get("jpeg_quality", 90))
                if cfg.get("subject") == "drawing":
                    # Авто-повышение чёткости для чертежей, схем и мелких размеров ЕСКД
                    max_side = max(max_side, 2400)
                    quality = max(quality, 93)
                cap = prepare_capture(raw_img, bounds, max_side=max_side, quality=quality)
                jpeg = cap.jpeg
                dims = (cap.width, cap.height)
                sig = pre_sig if pre_sig is not None else cap.signature

            if cancel.is_set() or self._closing:
                return
            is_followup = bool(followup_question)
            self._bridge.solve_started.emit(gen, "followup" if is_followup else solve_mode, sig, dims, jpeg, raw_img, bounds)

            for ev_type, payload in stream_solve(
                cfg,
                jpeg,
                mode=solve_mode,
                subject=cfg.get("subject", "auto"),
                anchors_enabled=bool(cfg.get("anchors_enabled", True)) and not is_followup,
                with_explanations=bool(cfg.get("with_explanations", True)),
                followup_question=followup_question,
                previous_answer=previous_answer,
                audio_wav=audio_wav,
                cancel=cancel,
            ):
                if cancel.is_set() or self._closing:
                    return
                if ev_type == "meta" and isinstance(payload, dict):
                    self._bridge.solve_meta.emit(gen, payload)
                elif ev_type == "delta" and isinstance(payload, str):
                    self._bridge.solve_chunk.emit(gen, payload)

            if cancel.is_set() or self._closing:
                return
            self._bridge.solve_done.emit(gen, "followup" if is_followup else solve_mode, time.monotonic() - started_at)
        except ScreenCapturePermissionError as exc:
            if not cancel.is_set() and not self._closing:
                self._bridge.solve_error.emit(gen, "__screen_perm__", str(exc))
        except ScreenCaptureBlockedError as exc:
            if not cancel.is_set() and not self._closing:
                self._bridge.solve_error.emit(gen, "__screen_blocked__", str(exc))
        except APIError as exc:
            if not cancel.is_set() and not self._closing:
                self._bridge.solve_error.emit(gen, solve_mode, str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("Ошибка решения")
            if not cancel.is_set() and not self._closing:
                self._bridge.solve_error.emit(gen, solve_mode, f"Непредвиденная ошибка: {exc}")
        finally:
            close_thread_mss()

    # ------------------------------------------------------------------ Stream slots

    def _tick_working_timer(self) -> None:
        if not self._busy:
            return
        el = max(0.0, time.monotonic() - self._solve_started_at)
        self._last_elapsed = el
        phase = 0.5 + 0.45 * math.sin(el * 3.4)
        self.telemetry.set_state(elapsed=el, phase=phase, active=True)
        if is_in_thinking_phase(self._raw_answer):
            self._set_status(f"Проверяю решение…  {el:.1f}с", "working")
        else:
            model_short = f" · {self._last_model.split('/')[-1]}" if self._last_model else ""
            self._set_status(f"Решаю{model_short}…  {el:.1f}с", "working")

    def _on_solve_started(self, gen: int, kind: str, sig: Any, dims: tuple, jpeg: bytes, raw_img: Any, bounds: tuple) -> None:
        if gen != self._gen:
            return
        self._last_jpeg = jpeg
        if dims and dims != (0, 0):
            self._last_dims = dims
        if kind != "followup":
            self._last_raw_image = raw_img
            self._last_bounds = bounds if bounds != (0, 0, 0, 0) else None
            if sig is not None:
                self._last_solved_sig = sig
                self._pending_sig = None

    def _on_solve_meta(self, gen: int, meta: dict) -> None:
        if gen != self._gen:
            return
        if meta.get("fallback_to_server"):
            self.cfg["connection_mode"] = "server"
            self.cfg["byok_verified"] = False
            if isinstance(meta.get("license"), dict):
                self._license_info = meta["license"]
            self._schedule_save()
            self._sync_plan_pill()
            return
        self._last_model = str(meta.get("model", ""))
        if self._is_unlimited_byok_active() or meta.get("unlimited"):
            self._sync_plan_pill()
        elif "credits_left" in meta:
            if isinstance(self._license_info, dict):
                self._license_info["credits_left"] = int(meta["credits_left"])
                self._license_info["pro_credits_left"] = int(meta.get("pro_credits_left", self._license_info.get("pro_credits_left", 0)))
                self._license_info["ultra_credits_left"] = int(meta.get("ultra_credits_left", self._license_info.get("ultra_credits_left", 0)))
            left = int(meta["credits_left"])
            pro = int(meta.get("pro_credits_left", 0))
            ultra = int(meta.get("ultra_credits_left", 0))
            self.plan_pill.setText(f"{left} · P{pro} · U{ultra}" if ultra > 0 else f"{left} · Pro {pro}")
            self.plan_pill.show()
        else:
            self._sync_plan_pill()

    def _on_solve_chunk(self, gen: int, chunk: str) -> None:
        if gen != self._gen:
            return
        self._raw_answer += chunk
        self._try_merge_stream_anchors()

    def _flush_stream_render(self) -> None:
        if not self._busy or self._collapsed:
            return
        clean = strip_service_blocks(self._raw_answer)
        if not clean:
            return
        self._stream_tick += 1
        sb = self.viewer.verticalScrollBar()
        prev_val = sb.value()
        was_at_top = prev_val == 0
        # Хвост свежепришедших символов живо декодируется из случайных знаков в реальные буквы
        live_text = scramble_trailing_text(clean, self._stream_tick, tail_chars=7, glyph_pool=UI_GLYPHS)
        self.viewer.setHtml(render_answer_html(live_text, self._theme_name))
        sb.setValue(0 if (was_at_top or not self._last_rendered_clean) else prev_val)
        self._last_rendered_clean = clean

    def _on_solve_done(self, gen: int, kind: str, elapsed: float) -> None:
        if gen != self._gen:
            return
        self._busy = False
        self._cancel_event = None
        self._status_timer.stop()
        self._render_timer.stop()
        self._last_elapsed = elapsed
        self.telemetry.set_state(elapsed=elapsed, phase=0.5, active=False)

        final_text, anchors = parse_anchors(self._raw_answer, image_dims=self._last_dims)
        if not final_text:
            self._last_error = ("Пустой ответ", "Попробуйте повторить запрос или сменить режим.")
            self._set_status("Пустой ответ от модели", "error")
            self.viewer.setHtml(render_error_html(*self._last_error, self._theme_name))
            return

        self._last_error = None
        self._last_answer = final_text
        self._push_history(final_text)
        self._last_rendered_clean = final_text
        self._start_answer_decode(final_text, duration=0.82)
        self.chips_row.show()

        if kind != "followup":
            if anchors and self._anchors.enabled:
                if not self._stream_anchors_merged:
                    self._anchors.clear()
                remaining = [
                    a for a in anchors if (a.number, a.answer, a.x, a.y, a.w, a.h) not in self._stream_anchor_sigs
                ]
                if remaining or not self._stream_anchors_merged:
                    self._anchors.merge_anchors(
                        remaining if remaining else anchors,
                        self._last_raw_image,
                        self._last_bounds,
                        preserve_probe_gray=self._stream_anchors_merged,
                    )
                self._request_anchor_probe()
            elif not self._stream_anchors_merged:
                self._anchors.clear()
            self._last_raw_image = None
            self._last_bounds = None

        cd = float(self.cfg.get("auto_cooldown", 3.0))
        self._cooldown_until = time.monotonic() + cd
        self._next_auto_at = self._cooldown_until
        marker_cnt = sum(1 for a in anchors if a.kind == "marker")
        badge_cnt = len(anchors) - marker_cnt
        cards_parts: list[str] = []
        if kind != "followup" and anchors and self._anchors.enabled:
            if marker_cnt:
                cards_parts.append(f"{marker_cnt} марк.")
            if badge_cnt:
                cards_parts.append(f"{badge_cnt} карт.")
        cards_str = (" · " + " + ".join(cards_parts)) if cards_parts else ""
        raw_m = self._last_model.split("/")[-1]
        low_m = raw_m.lower()
        if "helium" in low_m:
            short_m = "Helium"
        elif "carbon" in low_m:
            short_m = "Carbon"
        elif "argon" in low_m:
            short_m = "Argon"
        elif "3.8-flash" in low_m:
            short_m = "3.8-Flash"
        elif "3-flash" in low_m:
            short_m = "3-Flash"
        elif "hydrogen" in low_m:
            short_m = "Hydrogen"
        elif "flash-lite" in low_m:
            short_m = "Flash-Lite (резерв)"
        elif "claude" in low_m:
            short_m = "Claude"
        elif "gpt" in low_m:
            short_m = "GPT"
        elif "qwen" in low_m:
            short_m = "Qwen3-VL"
        else:
            short_m = raw_m[:16]
        model_short = f" · {short_m}" if short_m else ""
        self._set_status(f"Готово · {elapsed:.1f}с{cards_str}{model_short}", "done", animate=True)

    def _on_solve_error(self, gen: int, kind: str, message: str) -> None:
        if gen != self._gen:
            return
        self._busy = False
        self._cancel_event = None
        self._status_timer.stop()
        self._render_timer.stop()
        self.telemetry.set_state(active=False, phase=0.5)
        if kind == "__screen_perm__":
            self._last_error = ("Нет доступа «Запись экрана» (macOS)", message)
            self._scrambler.cancel("idle_title")
            self._set_status("Включите «Запись экрана» в настройках macOS", "error", animate=True)
        elif kind == "__screen_blocked__":
            self._last_error = ("Экран защищён от захвата (чёрный кадр)", message)
            self._scrambler.cancel("idle_title")
            self._set_status("Чёрный кадр — решение не списано", "error", animate=True)
        else:
            self._last_error = ("Не удалось получить ответ", message)
            self._scrambler.cancel("idle_title")
            self._set_status("Ошибка запроса", "error", animate=True)
        self.viewer.setHtml(render_error_html(*self._last_error, self._theme_name))
        self._cooldown_until = time.monotonic() + max(2.5, float(self.cfg.get("auto_cooldown", 3.0)))
        self._next_auto_at = self._cooldown_until

    # ================================================================== Anchors & Tracker

    def _try_merge_stream_anchors(self) -> None:
        if not self._anchors.enabled or self._last_raw_image is None:
            return
        upper = self._raw_answer.upper()
        pos = upper.find("<<<ANCHORS>>>")
        if pos < 0:
            return
        braces = self._raw_answer[pos:].count("}")
        if braces == 0 or braces == self._stream_braces:
            return
        self._stream_braces = braces
        _, anchors = parse_anchors(self._raw_answer, image_dims=self._last_dims)
        fresh = [a for a in anchors if (a.number, a.answer, a.x, a.y, a.w, a.h) not in self._stream_anchor_sigs]
        if not fresh:
            return
        for a in fresh:
            self._stream_anchor_sigs.add((a.number, a.answer, a.x, a.y, a.w, a.h))
        if not self._stream_anchors_merged:
            self._anchors.clear()
        self._anchors.merge_anchors(
            fresh,
            self._last_raw_image,
            self._last_bounds,
            preserve_probe_gray=self._stream_anchors_merged,
        )
        self._stream_anchors_merged = True
        self._request_anchor_probe()

    def _ensure_anchor_worker(self) -> None:
        if self._anchor_worker is not None and self._anchor_worker.is_alive():
            return
        self._anchor_worker = threading.Thread(target=self._anchor_worker_loop, name="v4-anchors", daemon=True)
        self._anchor_worker.start()

    def _anchor_worker_loop(self) -> None:
        try:
            while not self._closing:
                task = self._anchor_req_q.get()
                if task is None or self._closing:
                    break
                gen, snap, prev_gray, probe_bounds = task
                try:
                    frame, _ = grab_screen_scoped(bounds=probe_bounds)
                    res, gray, shift = match_anchors_frame(snap, frame, prev_gray)
                    if not self._closing:
                        self._bridge.anchor_result.emit(gen, res, gray, shift)
                except Exception as exc:
                    log.warning("Ошибка трекера плавающих ответов: %s", exc)
                    if not self._closing:
                        self._bridge.anchor_result.emit(gen, None, None, 0)
        finally:
            close_thread_mss()

    def _request_anchor_probe(self) -> None:
        if self._closing or self._anchor_probe_busy or not self._anchors.has_items or not self._anchors.visible:
            return
        if not self.isVisible() or self._settings_dlg is not None:
            return
        gen, snap, prev_gray = self._anchors.match_snapshot()
        if not snap:
            return
        self._ensure_anchor_worker()
        self._anchor_probe_busy = True
        try:
            self._anchor_req_q.put_nowait((gen, snap, prev_gray, self._anchors.probe_bounds))
        except queue.Full:
            self._anchor_probe_busy = False

    def _tick_anchors(self) -> None:
        if self._closing:
            return
        self._request_anchor_probe()
        if not self._anchors.has_items or not self.isVisible():
            delay = 220
        elif self._anchors.visible_count == 0:
            delay = 160
        else:
            delay = self._anchor_delay_ms
        self._anchor_timer.start(delay)

    def _on_anchor_result(self, gen: int, res: Any, gray: Any, shift: int) -> None:
        self._anchor_probe_busy = False
        if res is not None:
            self._anchors.apply_matches(gen, res, gray)
            self._anchor_delay_ms = 50 if shift != 0 else 90

    # ================================================================== Auto-mode

    def toggle_auto(self) -> None:
        if not self._auto_enabled and not is_configured(self.cfg):
            self._force_logout("Войдите в аккаунт для использования авто-режима.")
            return
        self._auto_enabled = not self._auto_enabled
        self.cfg["auto_enabled"] = self._auto_enabled
        self._pending_sig = None
        now = time.monotonic()
        interval = max(0.5, float(self.cfg.get("auto_interval", 1.2)))
        self._cooldown_until = 0.0
        self._next_auto_at = now + interval
        self._auto_timer.setInterval(max(300, int(interval * 1000)))
        self._sync_auto_button()
        self._schedule_save()
        if self._auto_enabled:
            self._auto_timer.start()
            self._auto_ui_timer.start()
            self._tick_auto_countdown()
        else:
            self._auto_timer.stop()
            self._auto_ui_timer.stop()
            self.auto_btn.setText("Авто")
            if not self._busy:
                self._set_status("Авто-режим выключен", "idle", animate=True)

    def _tick_auto_countdown(self) -> None:
        if not self._auto_enabled or self._closing:
            self.auto_btn.setText("Авто")
            return
        if self._listening:
            self.auto_btn.setText("Авто ⏸")
            return
        if self._busy:
            self.auto_btn.setText("Авто …")
            return
        now = time.monotonic()
        mode = str(self.cfg.get("auto_mode", "on_change"))
        rem_cd = max(0.0, self._cooldown_until - now)
        rem_next = max(rem_cd, self._next_auto_at - now)
        secs_btn = max(0, int(math.ceil(rem_next)))
        self.auto_btn.setText(f"Авто {secs_btn}с" if secs_btn > 0 else "Авто ●")
        if mode == "timer":
            self._set_status(f"Авто-таймер · скрин через {rem_next:.1f}с", "done", animate=False)
        elif rem_cd > 0.05:
            self._set_status(f"Авто · пауза после ответа {rem_cd:.1f}с", "done", animate=False)
        elif self._pending_sig is not None:
            self._set_status("Авто · новое задание, фиксирую…", "done", animate=False)
        else:
            self._set_status(f"Авто · проверка через {rem_next:.1f}с", "done", animate=False)

    def _tick_auto(self) -> None:
        if (
            self._closing
            or not self.isVisible()
            or not self._auto_enabled
            or self._busy
            or self._listening
            or self._auto_probe_busy
            or self._settings_dlg is not None
        ):
            return
        now = time.monotonic()
        if now < self._cooldown_until or not is_configured(self.cfg):
            return
        mode = str(self.cfg.get("auto_mode", "on_change"))
        if mode == "timer":
            self._next_auto_at = now + max(1.0, float(self.cfg.get("auto_cooldown", 3.0)))
        else:
            interval = max(0.5, float(self.cfg.get("auto_interval", 1.2)))
            self._next_auto_at = now + interval
        self._auto_probe_busy = True
        scope = self.cfg.get("capture_scope", "active_window")
        threading.Thread(target=self._auto_probe_worker, args=(scope,), name="v4-auto", daemon=True).start()

    def _auto_probe_worker(self, scope: str) -> None:
        try:
            img, bounds = grab_screen_scoped(
                scope=scope,
                ui_fallback=self._capture_from_ui_thread,
                allow_black=True,
            )
            if is_frame_black(img):
                if not self._closing:
                    self._bridge.auto_probe.emit(None, None, None)
                return
            sig = make_signature(img)
            if not self._closing:
                self._bridge.auto_probe.emit(sig, img, bounds)
        except Exception:
            if not self._closing:
                self._bridge.auto_probe.emit(None, None, None)
        finally:
            close_thread_mss()

    def _on_auto_probe(self, sig: Any, img: Any, bounds: Any) -> None:
        self._auto_probe_busy = False
        if not self.isVisible() or not self._auto_enabled or self._busy or sig is None or img is None:
            return
        if str(self.cfg.get("auto_mode", "on_change")) == "timer":
            self._pending_sig = None
            self._trigger_solve(region_bounds=None, mode_override=None, pre_image=img, pre_bounds=bounds, pre_sig=sig)
            return
        if self._last_solved_sig is None:
            self._trigger_solve(region_bounds=None, mode_override=None, pre_image=img, pre_bounds=bounds, pre_sig=sig)
            return
        if signature_diff(sig, self._last_solved_sig) < float(self.cfg.get("auto_diff_threshold", 3.2)):
            self._pending_sig = None
            return
        if self._pending_sig is not None and signature_diff(sig, self._pending_sig) <= float(
            self.cfg.get("auto_stable_threshold", 0.8)
        ):
            self._pending_sig = None
            self._trigger_solve(region_bounds=None, mode_override=None, pre_image=img, pre_bounds=bounds, pre_sig=sig)
            return
        self._pending_sig = sig

    # ================================================================== History / Copy / Clear

    def _history_preview(self, text: str) -> str:
        for ln in text.splitlines():
            s = ln.strip().strip("*#`—- ").strip()
            if not s or s.lower().startswith(("ответы", "пояснения", "answers")):
                continue
            return (s[:44] + "…") if len(s) > 45 else s
        return text.strip()[:44] or "Ответ"

    def _sync_history_button(self) -> None:
        n = len(self._history)
        arrow = "▴" if self._history_open else "▾"
        self.history_btn.setText(f"История ({n}) {arrow}" if n > 0 else f"История {arrow}")
        # Кнопка «История» ВСЕГДА кликабельна — даже при пустой истории открывает понятную подсказку
        self.history_btn.setEnabled(True)
        self.prev_btn.setEnabled(n > 1 and self._history_idx > 0)
        self.next_btn.setEnabled(n > 1 and 0 <= self._history_idx < n - 1)
        self._style_history_drawer()

    def _style_history_drawer(self) -> None:
        if not hasattr(self, "_history_panel"):
            return
        p = theme.get_palette(self._theme_name)
        self._history_panel.setStyleSheet(
            f"QFrame {{ background:{p.bg_base}; border:1px solid {p.border_strong}; border-radius:2px; }}"
        )
        self._history_title.setStyleSheet(
            f"font-family:{theme.FONT_MONO}; color:{p.text_secondary}; background:transparent; "
            f"border:none; font-size:10px; font-weight:700; letter-spacing:0.6px;"
        )
        self._history_clear_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_UI}; color:{p.text_secondary}; background:{p.bg_surface}; "
            f"border:1px solid {p.border}; border-radius:1px; padding:0 7px; font-size:11px; }}"
            f"QPushButton:hover {{ color:{p.accent_fg}; background:{p.accent}; border-color:{p.accent}; }}"
        )
        self._history_close_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_MONO}; color:{p.text_secondary}; background:{p.bg_surface}; "
            f"border:1px solid {p.border}; border-radius:1px; padding:0; font-size:10px; font-weight:700; }}"
            f"QPushButton:hover {{ color:{p.accent_fg}; background:{p.accent}; border-color:{p.accent}; }}"
        )
        if self._history_open:
            self.history_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_UI}; background:{p.accent}; color:{p.accent_fg}; "
                f"border:1px solid {p.accent}; border-radius:2px; padding:2px 8px; font-size:12px; font-weight:600; }}"
            )
        else:
            self.history_btn.setStyleSheet("")

    def _persist_history(self) -> None:
        try:
            save_history(self._history)
        except Exception:
            pass

    def _push_history(self, text: str) -> None:
        if not text:
            return
        if not self._history or self._history[-1]["text"] != text:
            self._history.append(
                {
                    "text": text,
                    "time": dt.datetime.now().strftime("%H:%M:%S"),
                    "mode": str(self._current_mode or "fast").upper(),
                    "preview": self._history_preview(text),
                }
            )
            if len(self._history) > 30:
                self._history = self._history[-30:]
            self._persist_history()
        self._history_idx = len(self._history) - 1
        self._sync_history_button()
        if self._history_open:
            self._rebuild_history_drawer()

    def _rebuild_history_drawer(self) -> None:
        while self._history_list_lay.count():
            child = self._history_list_lay.takeAt(0)
            w = child.widget()
            if w is not None:
                w.deleteLater()

        p = theme.get_palette(self._theme_name)
        n = len(self._history)
        self._history_title.setText(f"ИСТОРИЯ ОТВЕТОВ ({n})")
        self._history_clear_btn.setVisible(n > 0)

        if n == 0:
            empty = QtWidgets.QLabel("История пока пуста — нажмите F8 или «Решить», чтобы сохранить ответ.")
            empty.setWordWrap(True)
            empty.setStyleSheet(
                f"font-family:{theme.FONT_UI}; color:{p.text_muted}; background:transparent; "
                f"border:none; padding:6px 4px; font-size:12px;"
            )
            self._history_list_lay.addWidget(empty)
            self._history_scroll.setFixedHeight(44)
            return

        # Самые свежие ответы сверху
        for idx in range(n - 1, -1, -1):
            item = self._history[idx]
            is_cur = idx == self._history_idx
            row_w = QtWidgets.QWidget()
            row_w.setStyleSheet("background: transparent;")
            rlay = QtWidgets.QHBoxLayout(row_w)
            rlay.setContentsMargins(0, 0, 0, 0)
            rlay.setSpacing(4)

            mark = "✓ " if is_cur else "  "
            label = f"{mark}{item['time']} · {item['mode']} · {item['preview']}"
            btn = QtWidgets.QPushButton(label)
            btn.setFixedHeight(26)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            if is_cur:
                btn.setStyleSheet(
                    f"QPushButton {{ text-align:left; font-family:{theme.FONT_UI}; font-size:12px; font-weight:600; "
                    f"background:{p.accent}; color:{p.accent_fg}; border:1px solid {p.accent}; border-radius:1px; padding:0 8px; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ text-align:left; font-family:{theme.FONT_UI}; font-size:12px; font-weight:500; "
                    f"background:{p.bg_surface}; color:{p.text_primary}; border:1px solid {p.border}; border-radius:1px; padding:0 8px; }}"
                    f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
                )
            btn.clicked.connect(lambda _c=False, i=idx: self._select_history_index(i))
            rlay.addWidget(btn, 1)

            del_btn = QtWidgets.QPushButton("✕")
            del_btn.setFixedSize(22, 26)
            del_btn.setToolTip("Удалить запись из истории")
            del_btn.setStyleSheet(
                f"QPushButton {{ font-family:{theme.FONT_MONO}; font-size:10px; background:{p.bg_surface}; "
                f"color:{p.text_muted}; border:1px solid {p.border}; border-radius:1px; padding:0; }}"
                f"QPushButton:hover {{ background:{p.accent}; color:{p.accent_fg}; border-color:{p.accent}; }}"
            )
            del_btn.clicked.connect(lambda _c=False, i=idx: self._delete_history_index(i))
            rlay.addWidget(del_btn)
            self._history_list_lay.addWidget(row_w)

        row_h = min(190, max(36, n * 29 + 4))
        self._history_scroll.setFixedHeight(row_h)

    def _toggle_history_drawer(self) -> None:
        self._history_open = not self._history_open
        if self._history_open:
            self._rebuild_history_drawer()
            self._history_panel.show()
        else:
            self._history_panel.hide()
        self._sync_history_button()

    def _open_history_menu(self) -> None:
        self._toggle_history_drawer()

    def _close_history_drawer(self) -> None:
        if self._history_open:
            self._history_open = False
            self._history_panel.hide()
            self._sync_history_button()

    def _delete_history_index(self, idx: int) -> None:
        if not (0 <= idx < len(self._history)):
            return
        del self._history[idx]
        if not self._history:
            self._history_idx = -1
        elif self._history_idx >= len(self._history):
            self._history_idx = len(self._history) - 1
        elif idx < self._history_idx:
            self._history_idx -= 1
        self._persist_history()
        self._sync_history_button()
        if self._history_open:
            self._rebuild_history_drawer()

    def _select_history_index(self, idx: int) -> None:
        if not (0 <= idx < len(self._history)):
            return
        if self._busy:
            self._set_status("Дождитесь завершения ответа (или Esc)", "working")
            return
        self._history_idx = idx
        self._close_history_drawer()
        self._show_history_item()
        self._sync_history_button()

    def _clear_history(self) -> None:
        self._history.clear()
        self._history_idx = -1
        self._persist_history()
        self._close_history_drawer()
        self._sync_history_button()
        if not self._busy:
            self._set_status("История очищена", "idle", animate=True)

    def _history_prev(self) -> None:
        if self._busy or self._history_idx <= 0:
            return
        self._history_idx -= 1
        self._show_history_item()
        self._sync_history_button()

    def _history_next(self) -> None:
        if self._busy or self._history_idx < 0 or self._history_idx >= len(self._history) - 1:
            return
        self._history_idx += 1
        self._show_history_item()
        self._sync_history_button()

    def _show_history_item(self) -> None:
        item = self._history[self._history_idx]
        text = item["text"]
        self._last_error = None
        self._last_answer = text
        self._last_rendered_clean = text
        self._start_answer_decode(text, duration=0.78)
        self.chips_row.show()
        self._set_status(
            f"История {self._history_idx + 1}/{len(self._history)} · {item['time']} ({item['mode']})",
            "idle",
            animate=True,
        )

    def copy_answer(self) -> None:
        text = strip_service_blocks(self._last_answer or self._raw_answer)
        if not text:
            return
        QtWidgets.QApplication.clipboard().setText(text)
        if not self._busy:
            self._set_status("Ответ скопирован в буфер", "done", animate=True)

    def clear_answer(self) -> None:
        self._cancel_active()
        self._raw_answer = ""
        self._last_answer = ""
        self._last_rendered_clean = ""
        self._last_error = None
        self._last_elapsed = 0.0
        self._last_jpeg = None
        self._last_raw_image = None
        self._last_bounds = None
        self.telemetry.set_state(elapsed=0.0, active=False, phase=0.5)
        self.chips_row.hide()
        self._anchors.clear()
        self._render_idle()

    # ================================================================== Visibility / Settings / Hotkeys

    def toggle_collapse(self) -> None:
        self._collapsed = not self._collapsed
        self._apply_collapsed_state()
        if self.isVisible():
            self.play_entrance_animation(
                mode="materialize",
                scramble_answer=(not self._collapsed and bool(self._last_answer)),
                duration=0.56 if self._collapsed else 0.88,
            )

    def hide_to_tray(self) -> None:
        self._auto_timer.stop()
        self._auto_ui_timer.stop()
        self._anchors.set_visible(False)
        self._expect_visible = False
        self.hide()
        self._sync_click_timer()

    def toggle_visible(self) -> None:
        if self._closing:
            return
        visible = self.isVisible()
        if visible and sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd and not is_window_visible(hwnd):
                    visible = False
            except Exception:
                pass
        if visible:
            self.hide_to_tray()
        else:
            # Если окно было свёрнуто в капсулу, F9 возвращает его целиком.
            if self._collapsed:
                self._collapsed = False
                self._apply_collapsed_state()
            self.show()
            self.raise_()
            if sys.platform == "win32":
                try:
                    hwnd = int(self.winId())
                    if hwnd:
                        show_window_no_activate(hwnd)
                        bring_to_top(hwnd)
                except Exception:
                    pass
            self._anchors.set_visible(True)
            if self._auto_enabled and not self._auto_timer.isActive():
                self._auto_timer.start()
                self._auto_ui_timer.start()
            self._sync_click_timer()

    def _drag_handle_offset(self) -> tuple[int, int]:
        """Точка внутри верхней полосы перетаскивания (левее кнопок, ниже зоны ресайза)."""
        drag_y = max(CORNER_MARGIN + 6, PILL_HEIGHT // 2)
        drag_x = min(130, max(CORNER_MARGIN + 12, self.width() // 4))
        brand = getattr(self, "brand_lbl", None)
        mode_seg = getattr(self, "mode_seg", None)
        if brand is not None and mode_seg is not None:
            b_geo = brand.geometry()
            m_geo = mode_seg.geometry()
            if b_geo.width() > 0 and m_geo.left() > b_geo.left() + 24:
                if m_geo.left() - b_geo.right() >= 20:
                    drag_x = (b_geo.right() + m_geo.left()) // 2
                else:
                    drag_x = (b_geo.left() + m_geo.left()) // 2
                drag_x = max(CORNER_MARGIN + 8, min(drag_x, m_geo.left() - 8))
        return int(drag_x), int(drag_y)

    def teleport_to_cursor(self, cursor_pos: QtCore.QPoint | None = None) -> None:
        """Телепортировать окно так, чтобы верхняя полоса перетаскивания оказалась прямо под курсором."""
        if self._closing:
            return
        if cursor_pos is not None:
            cx, cy = int(cursor_pos.x()), int(cursor_pos.y())
        else:
            raw_pos = get_cursor_pos()
            if raw_pos is not None:
                cx, cy = physical_to_logical_point(raw_pos[0], raw_pos[1])
            else:
                qp = QtGui.QCursor.pos()
                cx, cy = int(qp.x()), int(qp.y())

        self._hide_subject_menu()
        self._drag_offset = None
        self._resize_origin = None
        drag_x, drag_y = self._drag_handle_offset()
        w = max(MIN_EXPANDED_W, int(self.width()))
        h = PILL_HEIGHT if self._collapsed else max(MIN_EXPANDED_H, int(self.height()))

        cur_pt = QtCore.QPoint(cx, cy)
        screen = QtGui.QGuiApplication.screenAt(cur_pt) or self.screen() or QtGui.QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            l, t = avail.left(), avail.top()
            r, b = l + avail.width(), t + avail.height()
        else:
            l, t, r, b = physical_to_logical_rect(virtual_screen_bounds())

        x = max(l, min(cx - drag_x, max(l, r - w)))
        y = max(t, min(cy - drag_y, max(t, b - h)))

        was_hidden = not self.isVisible()
        if not was_hidden and sys.platform == "win32":
            try:
                hwnd = int(self.winId())
                if hwnd and not is_window_visible(hwnd):
                    was_hidden = True
            except Exception:
                pass

        self.move(x, y)
        if was_hidden:
            self.show()
            self.raise_()
            if sys.platform == "win32":
                try:
                    hwnd = int(self.winId())
                    if hwnd:
                        show_window_no_activate(hwnd)
                        bring_to_top(hwnd)
                except Exception:
                    pass
            self._anchors.set_visible(True)
            if self._auto_enabled and not self._auto_timer.isActive():
                self._auto_timer.start()
                self._auto_ui_timer.start()
            self._sync_click_timer()
        else:
            self.raise_()
            if sys.platform == "win32":
                try:
                    hwnd = int(self.winId())
                    if hwnd:
                        bring_to_top(hwnd)
                except Exception:
                    pass

        self._remember_geometry()
        self._update_avoid_rect()

    def _position_settings_dialog(self, dlg: SettingsDialog) -> None:
        """Разместить окно настроек рядом с главным окном, чтобы оба окна сразу были видны и свободно двигались."""
        screen = self.screen() or QtGui.QGuiApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        mg = self.frameGeometry()
        dw, dh = dlg.width(), dlg.height()
        gap = 14
        if mg.left() - dw - gap >= avail.left():
            tx = mg.left() - dw - gap
        elif mg.right() + gap + dw <= avail.right():
            tx = mg.right() + gap
        else:
            tx = max(avail.left(), min(mg.left() - 36, avail.right() - dw))
        ty = max(avail.top(), min(mg.top() + 20, avail.bottom() - dh))
        dlg.move(tx, ty)

    def open_settings(self) -> None:
        if self._settings_dlg is not None:
            self._settings_dlg.show()
            self._settings_dlg.raise_()
            if not is_stealth_mode():
                self._settings_dlg.activateWindow()
            return
        self._anchors.set_visible(False)
        if self._hotkey_thread is not None:
            self._hotkey_thread.set_paused(True)
        # parent=None + NonModal -> ОБА окна (главное и Настройки) полностью независимы и двигаются одновременно!
        dlg = SettingsDialog(self.cfg, self._license_info, parent=None)
        dlg.setModal(False)
        dlg.setWindowModality(QtCore.Qt.WindowModality.NonModal)
        dlg.settings_saved.connect(self._on_settings_saved)
        dlg.finished.connect(self._on_settings_closed)
        self._settings_dlg = dlg
        self._position_settings_dialog(dlg)
        dlg.show()
        dlg.raise_()
        if not is_stealth_mode():
            dlg.activateWindow()

    def _on_settings_closed(self, _result: int = 0) -> None:
        dlg = self._settings_dlg
        self._settings_dlg = None
        logout_req = False
        if dlg is not None:
            logout_req = bool(getattr(dlg, "logout_requested", False))
            dlg.deleteLater()
        if logout_req:
            self._force_logout()
            return
        if self._hotkey_thread is not None:
            self._hotkey_thread.set_paused(False)
        if self.isVisible():
            self._anchors.set_visible(True)

    def _on_settings_saved(self, new_cfg: dict[str, Any], lic: Any) -> None:
        old_hk = copy.deepcopy(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))
        self.cfg = new_cfg
        save_config(self.cfg)
        if isinstance(lic, dict):
            self._on_profile_loaded(lic)
        else:
            self._sync_plan_pill()
            if (
                not self._is_unlimited_byok_active()
                and self._license_info is None
                and self.cfg.get("license_key")
                and self.cfg.get("server_url")
            ):
                threading.Thread(target=self._refresh_profile_bg, name="v4-profile", daemon=True).start()
        self._apply_opacity()
        self.apply_theme(self.cfg["ui"].get("theme", "dark"), save=False)
        self._sync_subject_btn()
        self._anchors.set_enabled(bool(self.cfg.get("anchors_enabled", True)))
        exclude = bool(self.cfg["ui"].get("exclude_from_capture", True))
        self.set_capture_stealth(exclude)
        self._auto_timer.setInterval(max(300, int(float(self.cfg.get("auto_interval", 1.2)) * 1000)))
        if self.cfg.get("hotkeys") != old_hk:
            self._restart_hotkeys()
            self._sync_hotkey_labels()
        warmup_connection(self.cfg)

    def _is_unlimited_byok_active(self) -> bool:
        return (
            self.cfg.get("connection_mode") == "direct"
            and bool(self.cfg.get("byok_verified", False))
            and bool(direct_api_key_for(self.cfg))
        )

    def _sync_plan_pill(self) -> None:
        if self._is_unlimited_byok_active():
            self.plan_pill.setText("∞ · Свой API")
            self.plan_pill.setToolTip("Безлимитные решения через ваш API-ключ — серверные лимиты не списываются")
            self.plan_pill.show()
            return
        lic = self._license_info
        if isinstance(lic, dict):
            ultra = int(lic.get("ultra_credits_left", 0))
            self.plan_pill.setText(
                f"{lic.get('credits_left', 0)} · P{lic.get('pro_credits_left', 0)} · U{ultra}"
                if ultra > 0
                else f"{lic.get('credits_left', 0)} · Pro {lic.get('pro_credits_left', 0)}"
            )
            self.plan_pill.setToolTip("Остаток серверных решений по тарифу")
            self.plan_pill.show()
            return
        self.plan_pill.hide()

    def _on_profile_loaded(self, lic: dict) -> None:
        self._license_info = lic
        changed = False
        tg_u = str(lic.get("tg_username") or "").strip().lstrip("@")
        if tg_u and tg_u != self.cfg.get("tg_username"):
            self.cfg["tg_username"] = tg_u
            changed = True
        byok_flag = bool(lic.get("allow_byok", False))
        if bool(self.cfg.get("byok_verified", False)) != byok_flag:
            self.cfg["byok_verified"] = byok_flag
            changed = True
        if not byok_flag and self.cfg.get("connection_mode") == "direct":
            self.cfg["connection_mode"] = "server"
            changed = True
        if changed:
            self._schedule_save()
        self._sync_plan_pill()

    def _restart_hotkeys(self) -> None:
        if self._hotkey_thread is not None:
            thread = self._hotkey_thread
            self._hotkey_thread = None
            try:
                thread.stop()
                thread.join(0.6)
            except Exception:
                pass
        bindings, _errs = build_bindings(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))
        if bindings:
            self._hotkey_thread = HotkeyThread(bindings, lambda act: self._bridge.hotkey.emit(act))
            self._hotkey_thread.start()
            self._hotkey_thread.ready.wait(1.5)

    def _on_hotkey(self, action: str) -> None:
        if self._closing or self._settings_dlg is not None:
            return
        if action in ("toggle", "solve") and not self._desktop_child:
            # Если активен чужой desktop, а дочерний оверлей ещё не запущен/упал,
            # F9/F8 от родителя должны поднять оверлей, а не невидимое окно на Default.
            try:
                foreign, active = foreign_input_desktop_active()
            except Exception:
                foreign, active = False, ""
            if foreign:
                proc = self._desktop_child_proc
                if proc is None or proc.poll() is not None:
                    self._spawn_desktop_child(active)
                return
        if action == "solve":
            self.solve_now()
        elif action == "snip":
            self.start_snip()
        elif action == "listen":
            self.toggle_listen()
        elif action == "auto":
            self.toggle_auto()
        elif action == "collapse":
            self.toggle_collapse()
        elif action == "click_through":
            self.toggle_click_through()
        elif action == "toggle":
            self.toggle_visible()
        elif action == "teleport":
            self.teleport_to_cursor()
        elif action == "clear":
            self.clear_answer()
        elif action == "quit":
            self.quit_app()

    # ================================================================== Lifecycle

    def _schedule_save(self) -> None:
        if not self._closing:
            self._save_timer.start()

    def _save_now(self) -> None:
        try:
            save_config(self.cfg)
        except Exception:
            log.exception("Не удалось сохранить конфиг")

    def start_background(self) -> None:
        self._restart_hotkeys()
        self._anchor_timer.start(150)
        self._rescue_timer.start()
        self._desktop_timer.start()
        if self._auto_enabled and is_configured(self.cfg):
            self._auto_timer.start()
            self._auto_ui_timer.start()
        if is_configured(self.cfg):
            warmup_connection(self.cfg)
            if self.cfg.get("license_key") and self.cfg.get("server_url"):
                threading.Thread(target=self._refresh_profile_bg, name="v4-profile", daemon=True).start()

    def _refresh_profile_bg(self) -> None:
        try:
            lic = fetch_profile(self.cfg["server_url"], self.cfg["license_key"])
            if lic and not self._closing:
                self._bridge.profile_loaded.emit(lic)
        except APIError as exc:
            if exc.status_code in (401, 403) and not self._closing:
                self._bridge.auth_invalid.emit(str(exc))
        except Exception:
            pass

    def _on_auth_invalid(self, msg: str) -> None:
        if not self._closing:
            self._force_logout(msg or "Сессия истекла — войдите заново.")

    def _force_logout(self, reason: str = "") -> None:
        """Мгновенно закрыть оверлей, сбросить сессию и вернуть пользователя на чистое окно входа."""
        if self._closing:
            return
        self._closing = True
        self.logout_reason = str(reason or "").strip()
        self._auto_enabled = False
        self.cancel_listen()
        self._cancel_active()
        self.finish_entrance_animation()
        self._anim_timer.stop()
        self._anchor_timer.stop()
        self._auto_timer.stop()
        self._auto_ui_timer.stop()
        self._click_timer.stop()
        self._save_timer.stop()
        self._desktop_timer.stop()
        if self._settings_dlg is not None:
            try:
                self._settings_dlg.close()
            except Exception:
                pass
            self._settings_dlg = None
        self._history.clear()
        self._history_idx = -1
        try:
            history_path().unlink(missing_ok=True)
        except Exception:
            try:
                save_history([])
            except Exception:
                pass
        try:
            self.cfg = clear_saved_login(self.cfg)
        except Exception:
            log.exception("Не удалось сбросить сохранённый вход")
        try:
            self._anchor_req_q.put_nowait(None)
        except queue.Full:
            pass
        self._anchors.clear()
        self._stealth_off_banner.hide_warning()
        self._stealth_off_banner.close()
        if self._hotkey_thread is not None:
            self._hotkey_thread.stop()
            self._hotkey_thread = None
        if self._tray is not None:
            self._tray.hide()
        self._expect_visible = False
        self._allow_close = True
        self.hide()
        self.close()
        self.logged_out.emit()

    def quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        self.cancel_listen()
        self._cancel_active()
        self.finish_entrance_animation()
        self._anim_timer.stop()
        self._anchor_timer.stop()
        self._auto_timer.stop()
        self._auto_ui_timer.stop()
        self._click_timer.stop()
        self._save_timer.stop()
        self._desktop_timer.stop()
        if self._settings_dlg is not None:
            try:
                self._settings_dlg.close()
            except Exception:
                pass
            self._settings_dlg = None
        self._save_now()
        try:
            self._anchor_req_q.put_nowait(None)
        except queue.Full:
            pass
        self._anchors.clear()
        self._stealth_off_banner.hide_warning()
        self._stealth_off_banner.close()
        if self._hotkey_thread is not None:
            self._hotkey_thread.stop()
            self._hotkey_thread = None
        if self._tray is not None:
            self._tray.hide()
        if self._desktop_child_proc is not None:
            self._stop_desktop_child(restart_hotkeys=False)
        if self._desktop_child and self._desktop_watcher_pid:
            try:
                terminate_process(self._desktop_watcher_pid)
            except Exception:
                pass
        QtWidgets.QApplication.quit()
