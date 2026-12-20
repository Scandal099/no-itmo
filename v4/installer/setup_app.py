"""NO ITMO v4 Setup — финальный 1-bit установщик Windows со случайным выпадением 1 из 3 скинов.

Запуск в dev-режиме:
    python v4/installer/setup_app.py

Сборка единого автономного exe:
    python v4/installer/build_installer.py

Особенности:
- На каждый запуск случайно выпадает 1 из 3 дизайнов (`Noir 9mm` / `Kalash 7.62` / `Zine 9mm`)
  с защитой от повтора: повторная установка гарантированно покажет другой вариант.
- Ноль зависимости от Pillow в рантайме (все H3+ Rim-Lit 8x8 спрайты заранее выпечены в `baked/`).
- Реальная многопоточная установка (`install_engine.py`): выбор папки, распаковка `RuntimeBroker.exe`
  с SHA-256 проверкой, сохранение существующего `noitmo_config.json`, создание `.lnk` ярлыков и
  регистрация в Windows «Установленные приложения» (HKCU, без UAC).
- Плавная 60 FPS баллистическая анимация (NumPy-дым < 1 мс/кадр, отдача, вспышка, гильза, попадание)
  с кинематографическим минимумом полёта 3.0с, чтобы даже на NVMe SSD успеть насладиться выстрелом.
"""

from __future__ import annotations

import json
import math
import random
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

try:
    from install_engine import (  # type: ignore[import-not-found]
        EXE_NAME,
        SKINS,
        InstallResult,
        default_install_dir,
        launch_installed_app,
        pick_random_skin,
        resource_root,
        run_installation,
    )
except ImportError:
    from v4.installer.install_engine import (  # type: ignore[no-redef]
        EXE_NAME,
        SKINS,
        InstallResult,
        default_install_dir,
        launch_installed_app,
        pick_random_skin,
        resource_root,
        run_installation,
    )

# ------------------------------------------------------------------ Self-Contained Theme & Fonts (1:1 с NO ITMO v4)

FONT_PIXEL_NAME = "Pixelify Sans"
FONT_UI_NAME = "IBM Plex Sans"
FONT_MONO_NAME = "JetBrains Mono"
FONT_DISPLAY_NAME = "Unbounded"

FONT_PIXEL = '"Pixelify Sans", "JetBrains Mono", "Consolas", monospace'
FONT_UI = '"IBM Plex Sans", "Bahnschrift", "Segoe UI", sans-serif'
FONT_MONO = '"JetBrains Mono", "Consolas", monospace'

_PIXEL_GLYPHS = "#@%&*+=?!:/\\~^<>[]{}0123456789×÷±§"
_KEEP_STATIC = frozenset(" \t\n\r·—–•()[]{}.,:;!?/\\+-=*\"'«»\u00a0")
_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)", re.I)

_BAYER_4X4 = (
    np.array(
        [
            [0, 8, 2, 10],
            [12, 4, 14, 6],
            [3, 11, 1, 9],
            [15, 7, 13, 5],
        ],
        dtype=np.float32,
    )
    / 16.0
)

_BAYER_8X8 = (
    np.array(
        [
            [0, 32, 8, 40, 2, 34, 10, 42],
            [48, 16, 56, 24, 50, 18, 58, 26],
            [12, 44, 4, 36, 14, 46, 6, 38],
            [60, 28, 52, 20, 62, 30, 54, 22],
            [3, 35, 11, 43, 1, 33, 9, 41],
            [51, 19, 59, 27, 49, 17, 57, 25],
            [15, 47, 7, 39, 13, 45, 5, 37],
            [63, 31, 55, 23, 61, 29, 53, 21],
        ],
        dtype=np.float32,
    )
    / 64.0
)


@dataclass(frozen=True)
class _Palette:
    is_dark: bool
    bg_base: str
    bg_elevated: str
    bg_surface: str
    bg_hover: str
    bg_input: str
    border: str
    border_strong: str
    border_active: str
    text_primary: str
    text_secondary: str
    text_muted: str
    accent: str
    accent_hover: str
    accent_fg: str
    hud_ink: str
    hud_subtle: str
    danger_bg: str


_DARK = _Palette(
    is_dark=True,
    bg_base="#050505",
    bg_elevated="#0D0D0D",
    bg_surface="rgba(22, 22, 22, 212)",
    bg_hover="rgba(38, 38, 38, 228)",
    bg_input="rgba(12, 12, 12, 220)",
    border="#2B2B2B",
    border_strong="#4A4A4A",
    border_active="#F2F2F2",
    text_primary="#F4F4F4",
    text_secondary="#B4B4B4",
    text_muted="#737373",
    accent="#F4F4F4",
    accent_hover="#FFFFFF",
    accent_fg="#060606",
    hud_ink="#DCDCDC",
    hud_subtle="#727272",
    danger_bg="rgba(255, 255, 255, 22)",
)

_LIGHT = _Palette(
    is_dark=False,
    bg_base="#FAFAFA",
    bg_elevated="#F1F1F1",
    bg_surface="rgba(255, 255, 255, 224)",
    bg_hover="rgba(232, 232, 232, 236)",
    bg_input="rgba(255, 255, 255, 236)",
    border="#D2D2D2",
    border_strong="#8C8C8C",
    border_active="#0A0A0A",
    text_primary="#0B0B0B",
    text_secondary="#454545",
    text_muted="#7C7C7C",
    accent="#0B0B0B",
    accent_hover="#242424",
    accent_fg="#FAFAFA",
    hud_ink="#141414",
    hud_subtle="#7A7A7A",
    danger_bg="rgba(0, 0, 0, 18)",
)


def _pal(theme_name: str) -> _Palette:
    return _LIGHT if str(theme_name).lower() == "light" else _DARK


def _qcolor(spec: str) -> QtGui.QColor:
    m = _RGBA_RE.fullmatch(str(spec or "").strip())
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if m.group(4) is None:
            return QtGui.QColor(r, g, b)
        af = float(m.group(4))
        a = int(round(af * 255)) if af <= 1.0 else int(round(af))
        return QtGui.QColor(r, g, b, max(0, min(255, a)))
    c = QtGui.QColor(spec)
    return c if c.isValid() else QtGui.QColor(128, 128, 128)


def _snap2(v: float) -> int:
    return (int(round(v)) // 2) * 2


_FONTS_LOADED = False


def _load_fonts() -> None:
    global _FONTS_LOADED
    if _FONTS_LOADED:
        return
    root = resource_root()
    candidates = [
        root / "fonts",
        Path(__file__).resolve().parent.parent / "client" / "assets" / "fonts",
    ]
    for fdir in candidates:
        if fdir.is_dir():
            for ttf in sorted(fdir.glob("*.ttf")):
                QtGui.QFontDatabase.addApplicationFont(str(ttf))
            break
    _FONTS_LOADED = True


def _build_qss(theme_name: str) -> str:
    p = _pal(theme_name)
    dis_border = "#1D1D1D" if p.is_dark else "#DFDFDF"
    return f"""
QWidget {{
    font-family: {FONT_UI};
    color: {p.text_primary};
    font-size: 13px;
}}
QLineEdit {{
    background-color: {p.bg_input};
    color: {p.text_primary};
    border: 1px solid {p.border};
    border-radius: 2px;
    padding: 5px 10px;
}}
QLineEdit:focus {{
    border-color: {p.border_active};
}}
QPushButton {{
    background-color: {p.bg_surface};
    color: {p.text_primary};
    border: 1px solid {p.border};
    border-radius: 2px;
    padding: 5px 10px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {p.bg_hover};
    border-color: {p.border_strong};
}}
QPushButton:disabled {{
    color: {p.text_muted};
    background-color: {p.bg_elevated};
    border-color: {dis_border};
}}
QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {p.text_secondary};
    padding: 4px 6px;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {p.bg_hover};
    border-color: {p.border};
    color: {p.text_primary};
}}
QPushButton[variant="danger_ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {p.text_muted};
    padding: 4px 6px;
}}
QPushButton[variant="danger_ghost"]:hover {{
    background-color: {p.danger_bg};
    border-color: {p.border};
    color: {p.text_primary};
}}
"""


# ------------------------------------------------------------------ Pure-NumPy Bayer Corner Cache (0 Pillow!)

_EDGE_CACHE: dict[tuple[int, int, bool], QtGui.QPixmap] = {}


def _get_edge_bayer_pixmap(w: int, h: int, *, is_dark: bool) -> QtGui.QPixmap:
    """Точная копия `_get_bayer_edge_dither` из art_backdrop.py на чистом NumPy (0 зависимости от Pillow!)."""
    step = 2
    gw = max(8, w // step)
    gh = max(8, h // step)
    key = (gw, gh, is_dark)
    if key in _EDGE_CACHE:
        return _EDGE_CACHE[key]

    ny = np.linspace(0.0, 1.0, gh, dtype=np.float32)[:, None]
    nx = np.linspace(0.0, 1.0, gw, dtype=np.float32)[None, :]
    d_bot = np.maximum(0.0, (ny - 0.86) / 0.14) * 0.36
    d_br = np.maximum(0.0, 1.0 - np.hypot((1.0 - nx) * 2.3, (1.0 - ny) * 2.3)) * 0.56
    d_bl = np.maximum(0.0, 1.0 - np.hypot(nx * 3.0, (1.0 - ny) * 3.2)) * 0.38
    d_tl = np.maximum(0.0, 1.0 - np.hypot(nx * 4.0, ny * 4.8)) * 0.34
    dens = np.minimum(0.70, np.maximum(np.maximum(d_bot, d_br), np.maximum(d_bl, d_tl)))

    b4 = _BAYER_4X4[np.arange(gh)[:, None] & 3, np.arange(gw)[None, :] & 3] + (0.5 / 16.0)
    on = dens > b4
    max_a = 92 if is_dark else 80
    rgb = 245 if is_dark else 8

    rgba = np.zeros((gh, gw, 4), dtype=np.uint8)
    rgba[..., 0] = rgb
    rgba[..., 1] = rgb
    rgba[..., 2] = rgb
    rgba[..., 3] = np.where(on, max_a, 0).astype(np.uint8)
    # Upscale x2 NEAREST через NumPy repeat (мгновенно!)
    up = np.repeat(np.repeat(rgba, step, axis=0), step, axis=1)
    qimg = QtGui.QImage(up.tobytes(), gw * step, gh * step, gw * step * 4, QtGui.QImage.Format.Format_RGBA8888)
    pm = QtGui.QPixmap.fromImage(qimg.copy())
    _EDGE_CACHE[key] = pm
    return pm


def _paint_pixel_corners(p: QtGui.QPainter, w: int, h: int, color: QtGui.QColor) -> None:
    m = 6
    p.fillRect(m, m, 6, 2, color)
    p.fillRect(m, m, 2, 6, color)
    p.fillRect(w - m - 6, h - m - 2, 6, 2, color)
    p.fillRect(w - m - 2, h - m - 6, 2, 6, color)


def _draw_hud_reticle(p: QtGui.QPainter, rect: QtCore.QRectF, pos_ratio: float, pal: _Palette, *, active: bool) -> None:
    p.save()
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
    rx, ry = int(rect.left()), int(rect.top())
    rw, rh = max(12, int(rect.width())), max(4, int(rect.height()))
    ink = _qcolor(pal.hud_ink if active else pal.hud_subtle)
    dot_col = QtGui.QColor(ink)
    dot_col.setAlpha(120 if active else 85)
    for x in range(rx, rx + rw - 1, 4):
        p.fillRect(x, ry + rh // 2, 2, 2, dot_col)
    ratio = max(0.0, min(1.0, float(pos_ratio)))
    knob_w = 6
    kx = rx + (int(round((rw - knob_w) * ratio)) // 2) * 2
    p.fillRect(kx, ry, knob_w, rh, _qcolor(pal.accent if active else pal.hud_ink))
    p.restore()


# ------------------------------------------------------------------ Baked Sprite Loader (0ms load, 0 Pillow!)


class BakedSpriteBank:
    """Мгновенная загрузка заранее выпеченных H3+ Rim-Lit PNG-спрайтов из `baked/`."""

    def __init__(self) -> None:
        root = resource_root()
        self._dir = root / "baked"
        if not self._dir.is_dir():
            self._dir = Path(__file__).resolve().parent / "baked"
        self._cache: dict[tuple[str, bool], QtGui.QPixmap] = {}
        m_path = self._dir / "metrics.json"
        self.metrics: dict[str, dict] = json.loads(m_path.read_text(encoding="utf-8")) if m_path.is_file() else {}

    def get(self, key: str, *, is_dark: bool) -> QtGui.QPixmap:
        ck = (key, is_dark)
        if ck not in self._cache:
            th = "dark" if is_dark else "light"
            pm = QtGui.QPixmap(str(self._dir / f"{key}_{th}.png"))
            self._cache[ck] = pm
        return self._cache[ck]


# ------------------------------------------------------------------ Lightweight Pixel FX (Dissolve + Text Scramble)


class _SimpleDissolveOverlay(QtWidgets.QWidget):
    """Лёгкая 1-bit пиксельная материализация / инверсия окна (1:1 с PixelDissolveOverlay)."""

    def __init__(self, parent: QtWidgets.QWidget, *, theme_name: str = "dark"):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self._theme = theme_name
        self._mode = "materialize"
        self._swap_from_dark = True
        self._cell = 6
        self._progress = 1.0
        self._dur = 0.48
        self._elapsed = 0.0
        self._active = False
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._step)
        self.hide()

    def sync_geometry(self) -> None:
        if self.parentWidget() is not None:
            self.setGeometry(self.parentWidget().rect())

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name

    def play(self, *, mode: str = "materialize", duration: float = 0.48, swap_from_dark: bool = True) -> None:
        self.sync_geometry()
        self._mode = mode
        self._dur = max(0.15, float(duration))
        self._swap_from_dark = swap_from_dark
        self._elapsed = 0.0
        self._progress = 0.0
        self._active = True
        self.show()
        self.raise_()
        self._timer.start()
        self.update()

    def finish(self) -> None:
        self._active = False
        self._progress = 1.0
        self._timer.stop()
        self.hide()

    def _step(self) -> None:
        self._elapsed += 0.020
        u = min(1.0, self._elapsed / self._dur)
        inv = 1.0 - u
        self._progress = 1.0 - inv * inv * inv
        if u >= 1.0:
            self.finish()
        else:
            self.update()

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        if not self._active or self._progress >= 1.0:
            return
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        cell = self._cell
        cols = (w + cell - 1) // cell
        rows = (h + cell - 1) // cell
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        is_dark = self._theme != "light"
        cover = QtGui.QColor(6, 6, 6, 250) if (self._swap_from_dark if self._mode == "swap" else is_dark) else QtGui.QColor(250, 250, 250, 250)
        spark = QtGui.QColor(246, 246, 246, 235) if is_dark else QtGui.QColor(12, 12, 12, 235)
        prog = self._progress
        for r in range(rows):
            y = r * cell
            for c in range(cols):
                hv = ((c * 73856093) ^ (r * 19349663) ^ 0x5A17) & 0xFFFF
                thr = hv / 65535.0
                if prog < thr:
                    p.fillRect(c * cell, y, cell, cell, cover)
                elif prog < thr + 0.075:
                    p.fillRect(c * cell, y, cell, cell, spark)


class _TextScrambler(QtCore.QObject):
    """Компактный контроллер перебора случайных символов -> итоговый текст."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._slots: dict[str, dict] = {}
        self._tick = 0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(44)
        self._timer.timeout.connect(self._step)

    def start(self, key: str, target: str, setter, *, duration: float = 0.62) -> None:
        self._slots[key] = {"target": target, "setter": setter, "elapsed": 0.0, "dur": max(0.15, duration)}
        if not self._timer.isActive():
            self._timer.start()

    def finish_all(self) -> None:
        self._timer.stop()
        for item in list(self._slots.values()):
            item["setter"](item["target"])
        self._slots.clear()

    def _step(self) -> None:
        self._tick += 1
        done_keys = []
        plen = len(_PIXEL_GLYPHS)
        for key, item in list(self._slots.items()):
            item["elapsed"] += 0.044
            p = min(1.0, item["elapsed"] / item["dur"])
            target = item["target"]
            if p >= 1.0:
                item["setter"](target)
                done_keys.append(key)
                continue
            out = []
            n = max(1, len(target))
            for i, ch in enumerate(target):
                if ch in _KEEP_STATIC:
                    out.append(ch)
                    continue
                rnd = (((i * 2654435761) ^ (len(target) * 97)) & 0xFFFF) / 65535.0
                lock_at = 0.16 + 0.80 * (0.45 * (i / max(1, n - 1)) + 0.55 * rnd)
                if p >= lock_at:
                    out.append(ch)
                else:
                    out.append(_PIXEL_GLYPHS[((i * 31 + self._tick * 17) & 0x7FFF) % plen])
            item["setter"]("".join(out))
        for k in done_keys:
            self._slots.pop(k, None)
        if not self._slots:
            self._timer.stop()


# ------------------------------------------------------------------ Vectorized 60 FPS Smoke Engine (0.95ms/frame)


def _build_ballistic_trail_image(
    span: int,
    half_h: int,
    *,
    t: float,
    is_dark: bool,
    style: str,
    bullet_in_flight: bool,
) -> QtGui.QImage:
    w = max(4, int(span))
    h = max(8, int(half_h) * 2 + 1)
    cy = int(half_h)

    xs = np.arange(w, dtype=np.float32)[None, :]
    ys = np.arange(h, dtype=np.float32)[:, None]
    dy = ys - float(cy)
    frac = xs / max(1.0, float(w - 1))

    b8 = _BAYER_8X8[(np.arange(h)[:, None]) & 7, (np.arange(w)[None, :]) & 7] + (0.5 / 64.0)
    b4 = _BAYER_4X4[(np.arange(h)[:, None]) & 3, (np.arange(w)[None, :]) & 3] + (0.5 / 16.0)

    ink = 246 if is_dark else 10
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = ink
    rgba[..., 1] = ink
    rgba[..., 2] = ink

    heavy = style == "mach"
    phase = t * (5.2 if heavy else 3.6)
    wave = (
        np.sin(xs * 0.052 - phase) * (2.6 * (1.0 - frac))
        + np.cos(xs * 0.115 - phase * 1.4) * (1.15 * (1.0 - frac))
    )
    d_core = np.abs(dy - wave)

    if style == "plume":
        radius = 1.6 + np.power(1.0 - frac, 1.15) * (half_h - 3.5)
        norm = d_core / np.maximum(1.0, radius)
        swirl = 0.55 + 0.45 * np.sin(xs * 0.085 - phase * 0.8 + dy * 0.36)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.45) * (0.20 + 0.56 * frac) * swirl, 0.0)
        smoke_a = np.where(dens > b8, np.clip((0.26 + 0.62 * frac) * (1.0 - norm * 0.72), 0.0, 0.90) * 255.0, 0.0)
        core_mask = (np.abs(dy) <= 0.55) & (frac >= (b4 * 0.42))
        alpha = np.where(core_mask, np.clip((0.45 + 0.55 * frac) * 255.0, 0.0, 255.0), smoke_a)
        rgba[..., 3] = alpha.astype(np.uint8)
    elif style == "mach":
        radius = 2.2 + np.power(1.0 - frac, 1.12) * (half_h - 4.0)
        norm = d_core / np.maximum(1.0, radius * 0.88)
        swirl = 0.62 + 0.38 * np.sin(xs * 0.11 - phase * 1.1 + dy * 0.40)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.32) * (0.22 + 0.62 * frac) * swirl, 0.0)
        alpha = np.where(dens > b8, np.clip((0.28 + 0.66 * frac) * (1.0 - norm * 0.65), 0.0, 0.94) * 255.0, 0.0)
        core_r = np.where(frac > 0.35, 1.05, 0.55)
        core_mask = (np.abs(dy) <= core_r) & (frac >= (b4 * 0.34))
        alpha = np.where(core_mask, np.clip((0.52 + 0.48 * frac) * 255.0, 0.0, 255.0), alpha)
        if bullet_in_flight and w > 24:
            dist_b = (w - 1) - xs
            for ring_off, strength in ((0.0, 0.82), (16.0, 0.46)):
                dr = dist_b - ring_off
                target_dy = 3.0 + dr * 0.44
                on_arc = (dr >= 0.0) & (dr < 34.0) & (np.abs(np.abs(dy) - target_dy) <= 0.65)
                arc_dots = on_arc & (((xs.astype(np.int32) + ys.astype(np.int32)) & 1) == 0)
                arc_a = np.clip((1.0 - dr / 34.0) * strength, 0.0, 1.0) * 255.0
                alpha = np.where(arc_dots, np.maximum(alpha, arc_a), alpha)
        rgba[..., 3] = alpha.astype(np.uint8)
    else:
        radius = 1.4 + np.power(1.0 - frac, 1.15) * (half_h - 6.0)
        norm = d_core / np.maximum(1.0, radius)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.65) * (0.12 + 0.38 * frac), 0.0)
        alpha = np.where(dens > b8, np.clip((0.20 + 0.52 * frac) * (1.0 - norm * 0.7), 0.0, 0.80) * 255.0, 0.0)
        core_mask = (np.abs(dy) <= 0.55) & (frac >= (b4 * 0.25))
        alpha = np.where(core_mask, np.clip((0.55 + 0.45 * frac) * 255.0, 0.0, 255.0), alpha)
        xi = xs.astype(np.int32)
        speed_dash = (
            ((np.abs(dy) == 5.0) & (((xi + int(t * 70)) % 22) < 9))
            | ((np.abs(dy) == 9.0) & (((xi + 11 + int(t * 50)) % 34) < 7))
        ) & (frac > 0.14)
        alpha = np.where(speed_dash, np.maximum(alpha, np.clip((0.18 + 0.56 * frac) * 255.0, 0.0, 210.0)), alpha)
        rgba[..., 3] = alpha.astype(np.uint8)

    img = QtGui.QImage(rgba.tobytes(), w, h, w * 4, QtGui.QImage.Format.Format_RGBA8888)
    return img.copy()


# ------------------------------------------------------------------ Particles, Shell & Native Widgets


@dataclass
class _AppPixelBit:
    x: float
    y: float
    vy: float
    vx: float
    life: float
    max_life: float
    size: int
    cross: bool
    alpha: int


@dataclass
class _Spark:
    x: float
    y: float
    vx: float
    vy: float
    life: float
    max_life: float
    size: int = 1
    cross: bool = False


@dataclass
class _ShellCasing:
    x: float
    y: float
    vx: float
    vy: float
    angle: float
    v_angle: float
    bounces: int = 0
    active: bool = False


class _AppThemeToggleButton(QtWidgets.QPushButton):
    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__("", parent)
        self.setFixedSize(26, 28)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self._theme = theme_name
        self._hovered = False

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.setToolTip("Инверсия темы: VOID / INVERT")
        self.update()

    def enterEvent(self, e: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = _pal(self._theme)
        r = self.rect().adjusted(1, 1, -1, -1)
        p.setBrush(_qcolor(pal.bg_hover if self._hovered else pal.bg_surface))
        p.setPen(QtGui.QPen(_qcolor(pal.border_strong if self._hovered else pal.border), 1.0))
        p.drawRect(r)
        ink = _qcolor(pal.text_primary)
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


class _AppTelemetryStrip(QtWidgets.QWidget):
    """Строка HUD-телеметрии (скрытая пасхалка: клик по тегу справа до начала установки перекидывает скин!)."""

    tag_clicked = QtCore.Signal()

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedHeight(18)
        self._theme = theme_name
        self._left_text = "0.000s · READY"
        self._phase = 0.0
        self._active = False
        self._variant = "noir"
        self._tag_override: str | None = None

    def current_tag(self) -> str:
        pal = _pal(self._theme)
        v_tag = {"noir": "NOIR 9MM", "kalash": "KALASH 7.62", "zine": "ZINE 9MM"}.get(self._variant, "NOIR 9MM")
        t_tag = "VOID" if pal.is_dark else "INVERT"
        return f"{t_tag} // {v_tag} · v4"

    def set_state(self, **kw) -> None:
        if "theme_name" in kw:
            self._theme = kw["theme_name"]
        if "left_text" in kw:
            self._left_text = kw["left_text"]
        if "phase" in kw:
            self._phase = max(0.0, min(1.0, float(kw["phase"])))
        if "active" in kw:
            self._active = bool(kw["active"])
        if "variant" in kw:
            self._variant = kw["variant"]
        if kw.get("clear_tag_override"):
            self._tag_override = None
        elif "tag_override" in kw:
            self._tag_override = kw["tag_override"]
        self.update()

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton and e.position().x() >= self.width() - 200:
            self.tag_clicked.emit()
            e.accept()
            return
        super().mousePressEvent(e)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = _pal(self._theme)
        w, h = self.width(), self.height()

        dot_col = _qcolor(pal.border_strong)
        dot_col.setAlpha(150)
        for x in range(0, w - 1, 4):
            p.fillRect(x, 0, 2, 1, dot_col)

        p.setFont(QtGui.QFont(FONT_MONO_NAME, 8))
        p.setPen(_qcolor(pal.hud_ink if self._active else pal.hud_subtle))
        p.drawText(
            QtCore.QRect(2, 2, 180, h - 2),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._left_text,
        )

        rw, rh = 48.0, 4.0
        _draw_hud_reticle(p, QtCore.QRectF((w - rw) / 2.0, (h - rh) / 2.0 + 1.0, rw, rh), self._phase, pal, active=self._active)

        p.setFont(QtGui.QFont(FONT_PIXEL_NAME, 9))
        p.drawText(
            QtCore.QRect(w - 200, 2, 198, h - 2),
            QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._tag_override if self._tag_override is not None else self.current_tag(),
        )


class _PixelCheckBox(QtWidgets.QWidget):
    toggled = QtCore.Signal(bool)

    def __init__(self, label: str, checked: bool = True, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self._label = label
        self._checked = checked
        self._theme = theme_name
        self._hovered = False
        self._enabled = True
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(22)
        fm = QtGui.QFontMetrics(QtGui.QFont(FONT_UI_NAME, 9))
        self.setMinimumWidth(22 + fm.horizontalAdvance(self._label) + 8)

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def isChecked(self) -> bool:
        return self._checked

    def set_interactive(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor if self._enabled else QtCore.Qt.CursorShape.ArrowCursor)
        self.update()

    def enterEvent(self, e: QtGui.QEnterEvent) -> None:
        if self._enabled:
            self._hovered = True
            self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._enabled and e.button() == QtCore.Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.toggled.emit(self._checked)
            self.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = _pal(self._theme)
        ink = _qcolor(pal.text_primary if self._enabled else pal.text_muted)
        muted = _qcolor(pal.text_secondary if self._enabled else pal.text_muted)
        bg = _qcolor(pal.bg_input)
        bdr = _qcolor(pal.border_strong if (self._enabled and (self._hovered or self._checked)) else pal.border)

        bx, by, bs = 0, 4, 14
        p.fillRect(bx, by, bs, bs, bg)
        p.setPen(QtGui.QPen(bdr, 1.0))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRect(bx, by, bs - 1, bs - 1)
        if self._checked:
            for dx, dy in ((2, 6), (4, 8), (6, 6), (8, 4), (10, 2)):
                p.fillRect(bx + dx, by + dy, 2, 2, ink)

        p.setFont(QtGui.QFont(FONT_UI_NAME, 9))
        p.setPen(ink if self._checked else muted)
        p.drawText(
            QtCore.QRect(20, 0, self.width() - 20, self.height()),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._label,
        )


# ------------------------------------------------------------------ Ballistic Stage (3 Skins, Baked H3+)


class BallisticStageWidget(QtWidgets.QWidget):
    def __init__(self, bank: BakedSpriteBank, variant: str = "noir", parent=None):
        super().__init__(parent)
        self.setMinimumHeight(296)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._bank = bank
        self._variant = variant if variant in SKINS else "noir"
        self._theme = "dark"
        self._progress = 0.0
        self._running = False
        self._stage_title = "Готов к установке"
        self._stage_desc = "Выберите папку и нажмите «Установить»"
        self._error_text = ""
        self._t = 0.0
        self._shot_age = 99.0
        self._impact_age = 99.0
        self._rng = random.Random(2026)
        self._sparks: list[_Spark] = []
        self._shell = _ShellCasing(0, 0, 0, 0, 0, 0, active=False)

    def set_variant(self, variant: str) -> None:
        self._variant = variant if variant in SKINS else "noir"
        self._sparks.clear()
        self._shell.active = False
        self.update()

    def set_theme(self, theme_name: str) -> None:
        self._theme = "light" if theme_name == "light" else "dark"
        self.update()

    def set_stage_copy(self, title: str, desc: str, *, error: str = "") -> None:
        self._stage_title = title
        self._stage_desc = desc
        self._error_text = error
        self.update()

    def set_progress(self, p: float, *, running: bool = False, trigger_shot: bool = False, trigger_impact: bool = False) -> None:
        prev = self._progress
        self._progress = max(0.0, min(1.0, float(p)))
        self._running = running
        if trigger_shot:
            self._shot_age = 0.0
            self._impact_age = 99.0
            self._sparks.clear()
            self._spawn_shot_fx()
        if trigger_impact or (prev < 1.0 and self._progress >= 1.0):
            self._impact_age = 0.0
            self._spawn_impact_fx()
        self.update()

    def set_static_frame(self, p: float, *, shot_age: float = 0.65, impact_age: float = 99.0) -> None:
        self._progress = max(0.0, min(1.0, float(p)))
        self._running = 0.0 < self._progress < 1.0
        self._shot_age = shot_age
        self._impact_age = impact_age
        self._t = 1.6
        self._sparks.clear()
        if self._variant == "kalash" and 0.04 < self._progress < 0.92:
            gx, gy = self._breech_point()
            self._shell = _ShellCasing(gx - 28, gy - 26, -32, -18, 34.0, 280.0, active=True)
        else:
            self._shell.active = False
        if self._progress >= 1.0 and impact_age < 0.6:
            self._spawn_impact_fx()
        elif self._shot_age < 0.14 and self._progress > 0.0:
            self._spawn_shot_fx()
        self.update()

    def step(self, dt: float) -> None:
        self._t += dt
        if self._shot_age < 10.0:
            self._shot_age += dt
        if self._impact_age < 10.0:
            self._impact_age += dt

        if self._running and 0.01 < self._progress < 0.99:
            bx, by = self._bullet_center()
            rate = 3 if self._variant == "kalash" else 2
            for _ in range(rate):
                if self._rng.random() < 0.52:
                    self._sparks.append(
                        _Spark(
                            x=bx - self._rng.uniform(10, 22),
                            y=by + self._rng.uniform(-3, 3),
                            vx=-self._rng.uniform(24, 92),
                            vy=self._rng.uniform(-22, 22),
                            life=0.0,
                            max_life=self._rng.uniform(0.20, 0.50),
                            size=1 if self._rng.random() < 0.65 else 2,
                            cross=(self._rng.random() < (0.28 if self._variant == "zine" else 0.10)),
                        )
                    )

        alive: list[_Spark] = []
        for sp in self._sparks:
            sp.life += dt
            if sp.life < sp.max_life:
                sp.x += sp.vx * dt
                sp.y += sp.vy * dt
                sp.vy += 22.0 * dt
                alive.append(sp)
        self._sparks = alive[-80:]

        if self._shell.active:
            floor_y = self.height() - 18.0
            self._shell.x += self._shell.vx * dt
            self._shell.y += self._shell.vy * dt
            self._shell.vy += 420.0 * dt
            self._shell.angle += self._shell.v_angle * dt
            if self._shell.y >= floor_y:
                self._shell.y = floor_y
                if self._shell.bounces < 2:
                    self._shell.vy = -abs(self._shell.vy) * 0.42
                    self._shell.vx *= 0.68
                    self._shell.v_angle *= 0.55
                    self._shell.bounces += 1
                else:
                    self._shell.vy = 0.0
                    self._shell.vx *= 0.84
                    self._shell.v_angle = 0.0
        self.update()

    def _layout_geometry(self) -> dict[str, float]:
        w, h = float(self.width()), float(self.height())
        if self._variant == "noir":
            m = self._bank.metrics["woman_recline"]
            sp_w, sp_h = float(m["baked_w"]), float(m["baked_h"])
            floor_y = h - 38.0
            sx, sy = 16.0, floor_y - sp_h
            mx, my = sx + sp_w * m["muzzle_x"], sy + sp_h * m["muzzle_y"]
            return {"sx": sx, "sy": sy, "sw": sp_w, "sh": sp_h, "mx": mx, "my": my, "tx0": mx + 7.0, "tx1": w - 72.0, "ty": my, "floor_y": floor_y}
        if self._variant == "kalash":
            m = self._bank.metrics["ak_stencil"]
            sp_w, sp_h = float(m["baked_w"]), float(m["baked_h"])
            sx = 14.0
            ty = h * 0.43
            sy = ty - sp_h * m["muzzle_y"]
            mx = sx + sp_w * m["muzzle_x"]
            return {
                "sx": sx,
                "sy": sy,
                "sw": sp_w,
                "sh": sp_h,
                "mx": mx,
                "my": ty,
                "tx0": mx + 6.0,
                "tx1": w - 26.0,
                "ty": ty,
                "floor_y": h - 18.0,
                "bx": sx + sp_w * m.get("breech_x", 0.48),
                "by": sy + sp_h * m.get("breech_y", 0.24),
            }
        m = self._bank.metrics["woman_kneel"]
        sp_w, sp_h = float(m["baked_w"]), float(m["baked_h"])
        floor_y = h - 14.0
        sx, sy = 14.0, floor_y - sp_h
        mx, my = sx + sp_w * m["muzzle_x"], sy + sp_h * m["muzzle_y"]
        return {"sx": sx, "sy": sy, "sw": sp_w, "sh": sp_h, "mx": mx, "my": my, "tx0": mx + 6.0, "tx1": w - 68.0, "ty": my, "floor_y": floor_y}

    def _breech_point(self) -> tuple[float, float]:
        g = self._layout_geometry()
        return g.get("bx", g["mx"] - 84.0), g.get("by", g["my"])

    def _bullet_center(self) -> tuple[float, float]:
        g = self._layout_geometry()
        return g["tx0"] + self._progress * max(10.0, g["tx1"] - g["tx0"]), g["ty"]

    def _spawn_shot_fx(self) -> None:
        g = self._layout_geometry()
        mx, my = g["mx"], g["my"]
        cnt = 18 if self._variant == "kalash" else 12
        for _ in range(cnt):
            ang = self._rng.uniform(-0.72, 0.72)
            spd = self._rng.uniform(42.0, 195.0 if self._variant == "kalash" else 130.0)
            self._sparks.append(
                _Spark(
                    x=mx + 2,
                    y=my,
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd - 8.0,
                    life=0.0,
                    max_life=self._rng.uniform(0.16, 0.42),
                    size=1 if self._rng.random() < 0.55 else 2,
                    cross=(self._rng.random() < 0.16),
                )
            )
        if self._variant == "kalash":
            bx, by = self._breech_point()
            self._shell = _ShellCasing(
                x=bx,
                y=by,
                vx=-self._rng.uniform(46.0, 70.0),
                vy=-self._rng.uniform(140.0, 178.0),
                angle=0.0,
                v_angle=self._rng.uniform(320.0, 480.0),
                bounces=0,
                active=True,
            )

    def _spawn_impact_fx(self) -> None:
        g = self._layout_geometry()
        ix, iy = g["tx1"], g["ty"]
        cnt = 22 if self._variant == "kalash" else 16
        for _ in range(cnt):
            ang = self._rng.uniform(0.0, math.tau)
            spd = self._rng.uniform(28.0, 160.0)
            self._sparks.append(
                _Spark(
                    x=ix,
                    y=iy,
                    vx=math.cos(ang) * spd,
                    vy=math.sin(ang) * spd,
                    life=0.0,
                    max_life=self._rng.uniform(0.22, 0.56),
                    size=1 if self._rng.random() < 0.55 else 2,
                    cross=(self._rng.random() < 0.20),
                )
            )

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        pal = _pal(self._theme)
        is_dark = pal.is_dark
        w, h = self.width(), self.height()

        ink = QtGui.QColor(246, 246, 246) if is_dark else QtGui.QColor(10, 10, 10)
        ink_mid = QtGui.QColor(152, 152, 152) if is_dark else QtGui.QColor(92, 92, 92)
        ink_dim = QtGui.QColor(68, 68, 68) if is_dark else QtGui.QColor(180, 180, 180)
        bg_c = QtGui.QColor(6, 6, 6) if is_dark else QtGui.QColor(249, 249, 249)

        g = self._layout_geometry()
        tx0, tx1, ty = float(int(round(g["tx0"]))), float(int(round(g["tx1"]))), float(int(round(g["ty"])))
        bullet_x = tx0 + self._progress * max(10.0, tx1 - tx0)

        recoil_px = 0.0
        if self._shot_age < 0.26:
            k = 1.0 - self._shot_age / 0.26
            recoil_px = (8.0 if self._variant == "kalash" else 4.0) * (k * k)

        if self._variant == "noir":
            self._paint_noir_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)
        elif self._variant == "kalash":
            self._paint_kalash_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)
        else:
            self._paint_zine_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)

        self._paint_ballistic_track(p, tx0, tx1, ty, bullet_x, is_dark, ink_dim)

        if self._variant == "noir":
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"]), self._bank.get("woman_recline", is_dark=is_dark))
            fy = int(g["floor_y"])
            for x in range(14, int(g["sx"] + g["sw"] + 14), 4):
                p.fillRect(x, fy, 2, 1, ink_dim)
        elif self._variant == "kalash":
            kick_y = -2 if recoil_px > 2.5 else 0
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"] + kick_y), self._bank.get("ak_stencil", is_dark=is_dark))
        else:
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"]), self._bank.get("woman_kneel", is_dark=is_dark))

        if self._variant == "kalash" and self._shell.active:
            p.save()
            p.translate(self._shell.x, self._shell.y)
            p.rotate(self._shell.angle)
            p.fillRect(-4, -1, 9, 3, ink)
            p.fillRect(-3, 0, 5, 1, bg_c)
            p.restore()

        if self._shot_age < 0.22 and self._progress > 0.0:
            self._paint_muzzle_flash(p, int(g["mx"] - recoil_px + 1), int(ty), 1.0 - self._shot_age / 0.22, ink, ink_mid)
        elif self._progress > 0.04:
            self._paint_barrel_smoke(p, int(g["mx"] + 2), int(ty) - 2, ink_mid)

        if 0.005 < self._progress < 0.999:
            b_pm = self._bank.get("bullet_rifle" if self._variant == "kalash" else "bullet_pistol", is_dark=is_dark)
            p.drawPixmap(int(round(bullet_x - b_pm.width() / 2.0)), int(round(ty - b_pm.height() / 2.0)), b_pm)

        self._paint_target(p, int(tx1), int(ty), ink, ink_mid)

        for spk in self._sparks:
            alpha = int(245 * (1.0 - spk.life / max(0.01, spk.max_life)))
            c = QtGui.QColor(ink)
            c.setAlpha(max(20, min(255, alpha)))
            ix, iy = int(spk.x), int(spk.y)
            if spk.cross:
                p.fillRect(ix, iy - 2, 1, 5, c)
                p.fillRect(ix - 2, iy, 5, 1, c)
            else:
                p.fillRect(ix, iy, spk.size, spk.size, c)

    def _paint_noir_backdrop(self, p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim) -> None:
        stars = self._bank.get("stars_noir", is_dark=is_dark)
        p.drawPixmap(w - stars.width() - 8, max(4, (h - stars.height()) // 2), stars)

        pct_str = f"{int(round(self._progress * 100)):02d}%"
        p.setFont(QtGui.QFont(FONT_DISPLAY_NAME, 26, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(QtCore.QRect(w - 240, 10, 174, 44), QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, pct_str)

        p.setFont(QtGui.QFont(FONT_MONO_NAME, 8))
        p.setPen(ink_dim)
        p.drawText(QtCore.QRect(w - 240, 52, 174, 16), QtCore.Qt.AlignmentFlag.AlignRight, "9×19MM · 345 M/S")

        p.setFont(QtGui.QFont(FONT_MONO_NAME, 7))
        for mark in (0, 25, 50, 75, 100):
            mx = int(tx0 + (tx1 - tx0) * (mark / 100.0))
            p.fillRect(mx, int(ty) + 15, 1, 4, ink_mid if self._progress * 100 >= mark else ink_dim)
            p.setPen(ink_mid if self._progress * 100 >= mark else ink_dim)
            p.drawText(mx - 7, int(ty) + 29, f"{mark:02d}")

        info_x = int(g["sx"] + g["sw"] + 26)
        p.setFont(QtGui.QFont(FONT_PIXEL_NAME, 14, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(info_x, int(h - 54), "Ошибка установки" if self._error_text else self._stage_title)
        p.setFont(QtGui.QFont(FONT_UI_NAME, 9))
        p.setPen(ink if self._error_text else ink_mid)
        p.drawText(QtCore.QRect(info_x, int(h - 46), w - info_x - 66, 36), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.TextFlag.TextWordWrap, self._error_text or self._stage_desc)

        if self._progress >= 0.995 and not self._error_text:
            kit = self._bank.get("kitten", is_dark=is_dark)
            p.drawPixmap(w - kit.width() - 68, 72, kit)

    def _paint_kalash_backdrop(self, p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim) -> None:
        pct_str = f"{int(round(self._progress * 100)):03d}%"
        p.setFont(QtGui.QFont(FONT_DISPLAY_NAME, 24, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(QtCore.QRect(w - 220, 10, 194, 42), QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, pct_str)

        mach = "7.62×39MM · MACH 2.1" if self._running else ("IMPACT · 100%" if self._progress >= 1.0 else "7.62×39MM · CHAMBERED")
        p.setFont(QtGui.QFont(FONT_MONO_NAME, 8))
        p.setPen(ink_dim)
        p.drawText(QtCore.QRect(w - 240, 50, 214, 16), QtCore.Qt.AlignmentFlag.AlignRight, mach)

        for i in range(1, 5):
            gx = int(tx0 + (tx1 - tx0) * (i / 5.0))
            for gy in range(int(ty - 28), int(ty + 30), 6):
                p.fillRect(gx, gy, 1, 2, ink_dim)

        stamp = self._bank.get("parental_stamp", is_dark=is_dark)
        p.drawPixmap(16, int(h - stamp.height() - 10), stamp)

        log_x = 156
        for x in range(log_x, w - 22, 4):
            p.fillRect(x, int(h - 76), 2, 1, ink_dim)

        p.setFont(QtGui.QFont(FONT_PIXEL_NAME, 14, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(log_x, int(h - 48), "Ошибка установки" if self._error_text else self._stage_title)
        p.setFont(QtGui.QFont(FONT_UI_NAME, 9))
        p.setPen(ink if self._error_text else ink_mid)
        p.drawText(QtCore.QRect(log_x, int(h - 40), w - log_x - 24, 34), QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.TextFlag.TextWordWrap, self._error_text or self._stage_desc)

    def _paint_zine_backdrop(self, p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim) -> None:
        scr = self._bank.get("ak_scribble", is_dark=is_dark)
        p.drawPixmap(w - scr.width() - 56, 6, scr)

        stars = self._bank.get("stars_zine", is_dark=is_dark)
        p.drawPixmap(w - stars.width() - 8, max(4, (h - stars.height()) // 2), stars)

        panel_x = int(g["sx"] + g["sw"] + 22)
        panel_y = int(ty + 30)
        panel_w = max(240, w - panel_x - 58)

        pct_str = f"{int(round(self._progress * 100)):02d}%"
        p.setFont(QtGui.QFont(FONT_DISPLAY_NAME, 24, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(panel_x, panel_y + 33, pct_str)

        p.setFont(QtGui.QFont(FONT_PIXEL_NAME, 13, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(panel_x + 102, panel_y + 18, "Ошибка установки" if self._error_text else self._stage_title)
        p.setFont(QtGui.QFont(FONT_UI_NAME, 8))
        p.setPen(ink if self._error_text else ink_mid)
        p.drawText(QtCore.QRect(panel_x + 102, panel_y + 24, panel_w - 102, 24), QtCore.Qt.AlignmentFlag.AlignLeft, self._error_text or self._stage_desc)

        for x in range(panel_x, panel_x + panel_w, 4):
            p.fillRect(x, panel_y + 52, 2, 1, ink_dim)

        milestones = [
            (0.14, "Проверка папки"),
            (0.76, "RuntimeBroker · Core"),
            (0.88, "Конфиг и ярлык"),
            (0.99, "Готовность v4"),
        ]
        p.setFont(QtGui.QFont(FONT_MONO_NAME, 8))
        for idx, (thr, label) in enumerate(milestones):
            col = idx % 2
            row = idx // 2
            mx = panel_x + col * (panel_w // 2)
            my = panel_y + 76 + row * 24
            done = self._progress >= thr
            active = (not done) and (idx == 0 or self._progress >= milestones[idx - 1][0]) and self._progress > 0.0
            p.setPen(ink if (done or active) else ink_dim)
            mark = "[✓]" if done else ("[■]" if active else "[ ]")
            p.drawText(mx, my, f"{mark} {label}")

        if self._progress >= 0.995 and not self._error_text:
            ham = self._bank.get("hamster", is_dark=is_dark)
            p.drawPixmap(panel_x + panel_w - ham.width(), h - ham.height() - 8, ham)

    def _paint_ballistic_track(self, p, tx0, tx1, ty, bullet_x, is_dark, ink_dim) -> None:
        itx0, itx1, ity = int(tx0), int(tx1), int(ty)
        start_dots = int(bullet_x) + (18 if self._variant == "kalash" else 10) if 0.005 < self._progress < 0.999 else itx0
        for x in range(max(itx0, start_dots), itx1, 6):
            p.fillRect(x, ity, 2, 1, ink_dim)
        if self._variant == "kalash":
            for x in range(itx0, itx1, 6):
                p.fillRect(x, ity - 13, 2, 1, ink_dim)
                p.fillRect(x, ity + 13, 2, 1, ink_dim)

        if self._progress <= 0.004:
            return
        bullet_half = 16 if self._variant == "kalash" else 8
        trail_end = max(itx0 + 4, int(bullet_x) - bullet_half + 2)
        if self._progress >= 0.999:
            trail_end = itx1
        span = trail_end - itx0
        if span < 4:
            return
        half_h = 18 if self._variant == "kalash" else 13
        style = "mach" if self._variant == "kalash" else ("zine" if self._variant == "zine" else "plume")
        img = _build_ballistic_trail_image(span, half_h, t=self._t, is_dark=is_dark, style=style, bullet_in_flight=(self._progress < 0.995))
        p.drawImage(itx0, ity - half_h, img)

    def _paint_barrel_smoke(self, p: QtGui.QPainter, x: int, y: int, ink_mid: QtGui.QColor) -> None:
        for i in range(14):
            rise = i * 2.2
            sway = math.sin(self._t * 3.1 + i * 0.55) * (1.2 + i * 0.38)
            c = QtGui.QColor(ink_mid)
            c.setAlpha(max(18, 175 - i * 12))
            p.fillRect(int(x + sway), int(y - rise), 1 + (1 if i % 4 == 0 else 0), 1, c)

    def _paint_muzzle_flash(self, p: QtGui.QPainter, x: int, y: int, intensity: float, ink: QtGui.QColor, ink_mid: QtGui.QColor) -> None:
        big = self._variant == "kalash"
        r_len = int((30 if big else 18) * intensity)
        r_h = int((12 if big else 7) * intensity)
        if r_len < 4:
            return
        p.save()
        poly = QtGui.QPolygonF(
            [
                QtCore.QPointF(x, y - 1.5),
                QtCore.QPointF(x + r_len * 0.24, y - r_h),
                QtCore.QPointF(x + r_len * 0.34, y - 2.2),
                QtCore.QPointF(x + r_len, y),
                QtCore.QPointF(x + r_len * 0.34, y + 2.2),
                QtCore.QPointF(x + r_len * 0.24, y + r_h),
                QtCore.QPointF(x, y + 1.5),
            ]
        )
        p.setBrush(ink)
        p.setPen(QtCore.Qt.PenStyle.NoPen)
        p.drawPolygon(poly)
        for ang_deg in (-62, -34, 34, 62):
            rad = math.radians(ang_deg)
            for d in range(4, int(r_len * 0.72), 3):
                p.fillRect(int(x + math.cos(rad) * d), int(y + math.sin(rad) * d), 1, 1, ink_mid)
        p.restore()

    def _paint_target(self, p: QtGui.QPainter, ix: int, iy: int, ink: QtGui.QColor, ink_mid: QtGui.QColor) -> None:
        hit = self._progress >= 0.998
        c = ink if hit else ink_mid
        p.save()
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        if self._variant == "kalash":
            p.fillRect(ix + 1, iy - 13, 3, 27, c)
            if hit:
                rad = min(18, int(5 + self._impact_age * 40))
                p.setPen(QtGui.QPen(ink, 1.0))
                p.drawRect(ix - rad // 2, iy - rad // 2, rad, rad)
                p.fillRect(ix - 2, iy - 2, 5, 5, ink)
        else:
            p.setPen(QtGui.QPen(c, 1.0))
            p.drawRect(ix - 7, iy - 7, 14, 14)
            p.drawLine(ix - 11, iy, ix - 4, iy)
            p.drawLine(ix + 4, iy, ix + 11, iy)
            p.drawLine(ix, iy - 11, ix, iy - 4)
            p.drawLine(ix, iy + 4, ix, iy + 11)
            if hit:
                p.fillRect(ix - 2, iy - 2, 5, 5, ink)
        p.restore()


# ------------------------------------------------------------------ Threaded Real Install Bridge


class _InstallBridge(QtCore.QObject):
    progress_changed = QtCore.Signal(float, str, str)
    succeeded = QtCore.Signal(object)
    failed = QtCore.Signal(str)


# ------------------------------------------------------------------ Production Setup Window


class NoItmoSetupWindow(QtWidgets.QWidget):
    """Финальное окно установщика NO ITMO v4 — случайный скин при каждом запуске и реальная установка."""

    def __init__(self, *, forced_skin: str | None = None, theme_name: str = "dark"):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint | QtCore.Qt.WindowType.Window,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("NO ITMO v4 — Установка")
        _load_fonts()

        ico_p = resource_root() / "assets" / "no_itmo_setup.ico"
        if not ico_p.is_file():
            ico_p = Path(__file__).resolve().parent / "assets" / "no_itmo_setup.ico"
        if ico_p.is_file():
            self.setWindowIcon(QtGui.QIcon(str(ico_p)))

        self._theme = "light" if theme_name == "light" else "dark"
        self._variant = pick_random_skin(forced=forced_skin)
        self._drag_pos: QtCore.QPoint | None = None
        self._bank = BakedSpriteBank()

        self._installing = False
        self._finished = False
        self._install_result: InstallResult | None = None
        self._install_error = ""
        self._real_progress = 0.0
        self._display_progress = 0.0
        self._install_elapsed = 0.0
        self._min_flight_sec = 3.0  # Гарантированный кинематографический полёт пули даже на быстром NVMe SSD!
        self._real_done = False
        self._pending_result: InstallResult | None = None
        self._latest_title = "Готов к установке"
        self._latest_desc = "Выберите папку и нажмите «Установить»"

        self._t = 0.0
        self._rng = random.Random(2026)
        self._bits: list[_AppPixelBit] = []

        self._bridge = _InstallBridge(self)
        self._bridge.progress_changed.connect(self._on_worker_progress)
        self._bridge.succeeded.connect(self._on_worker_succeeded)
        self._bridge.failed.connect(self._on_worker_failed)

        self._scrambler = _TextScrambler(self)
        self.setFixedSize(740, 474)
        self._init_bits()
        self._build_ui()
        self._dissolve = _SimpleDissolveOverlay(self, theme_name=self._theme)
        self._apply_theme(self._theme)
        self._center_on_screen()

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start()

    def _center_on_screen(self) -> None:
        scr = QtGui.QGuiApplication.primaryScreen()
        if scr is not None:
            geo = scr.availableGeometry()
            self.move(geo.left() + (geo.width() - self.width()) // 2, geo.top() + (geo.height() - self.height()) // 2)

    def _spawn_bit(self, *, random_life: bool = False) -> _AppPixelBit:
        w, h = self.width(), self.height()
        return _AppPixelBit(
            x=self._rng.uniform(8.0, w - 8.0),
            y=self._rng.uniform(44.0, h - 12.0),
            vy=-self._rng.uniform(10.0, 24.0),
            vx=self._rng.uniform(-3.5, 3.5),
            life=self._rng.uniform(0.0, 4.5) if random_life else 0.0,
            max_life=self._rng.uniform(2.6, 5.6),
            size=2 if self._rng.random() < 0.80 else 3,
            cross=(self._rng.random() < 0.14),
            alpha=self._rng.randint(55, 145),
        )

    def _init_bits(self) -> None:
        self._bits = [self._spawn_bit(random_life=True) for _ in range(42)]

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(10, 7, 10, 8)
        outer.setSpacing(6)

        # ---------- Чистая продакшн-шапка без дев-вкладок (NO ITMO · SETUP + Ч/Б + — + ✕)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(6)

        self.brand_lbl = QtWidgets.QLabel("NO ITMO")
        self.brand_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.brand_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        top.addWidget(self.brand_lbl)

        self.setup_tag = QtWidgets.QLabel("SETUP")
        self.setup_tag.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        top.addWidget(self.setup_tag)
        top.addStretch(1)

        self.theme_btn = _AppThemeToggleButton(self._theme)
        self.theme_btn.clicked.connect(self._toggle_theme)
        top.addWidget(self.theme_btn)

        self.min_btn = QtWidgets.QPushButton("—")
        self.min_btn.setProperty("variant", "ghost")
        self.min_btn.setFixedSize(24, 28)
        self.min_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.min_btn.clicked.connect(self.showMinimized)
        top.addWidget(self.min_btn)

        self.close_btn = QtWidgets.QPushButton("✕")
        self.close_btn.setProperty("variant", "danger_ghost")
        self.close_btn.setFixedSize(26, 28)
        self.close_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(self.close)
        top.addWidget(self.close_btn)
        outer.addLayout(top)

        # ---------- Фирменная строка телеметрии
        self.telemetry = _AppTelemetryStrip(self._theme)
        self.telemetry.set_state(variant=self._variant)
        self.telemetry.tag_clicked.connect(self._reroll_skin_easter_egg)
        outer.addWidget(self.telemetry)

        # ---------- Главная 60 FPS баллистическая сцена
        self.stage = BallisticStageWidget(self._bank, variant=self._variant, parent=self)
        outer.addWidget(self.stage, 1)

        # ---------- Опции установки
        opts_row = QtWidgets.QHBoxLayout()
        opts_row.setContentsMargins(2, 0, 2, 0)
        opts_row.setSpacing(18)
        self.chk_shortcut = _PixelCheckBox("Ярлык «NO ITMO» на рабочем столе", True, self._theme)
        self.chk_autolaunch = _PixelCheckBox("Запустить NO ITMO после установки", True, self._theme)
        opts_row.addWidget(self.chk_shortcut)
        opts_row.addWidget(self.chk_autolaunch)
        opts_row.addStretch(1)
        outer.addLayout(opts_row)

        # ---------- Нижняя панель выбора папки и запуска установки
        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(6)
        self.path_edit = QtWidgets.QLineEdit(str(default_install_dir()))
        self.path_edit.setFixedHeight(32)
        bottom.addWidget(self.path_edit, 1)

        self.browse_btn = QtWidgets.QPushButton("Обзор")
        self.browse_btn.setFixedSize(64, 32)
        self.browse_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.browse_btn.clicked.connect(self._browse_folder)
        bottom.addWidget(self.browse_btn)

        self.install_btn = QtWidgets.QPushButton("Установить →")
        self.install_btn.setFixedHeight(32)
        self.install_btn.setMinimumWidth(156)
        self.install_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.install_btn.clicked.connect(self._on_primary_clicked)
        bottom.addWidget(self.install_btn)
        outer.addLayout(bottom)

        # ---------- Подпись автора
        sig_row = QtWidgets.QHBoxLayout()
        sig_row.setContentsMargins(2, 0, 0, 0)
        sig_row.setSpacing(4)
        self.credit_lbl = QtWidgets.QLabel("maked by scandal099")
        self.credit_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.grip = QtWidgets.QLabel("◢")
        self.grip.setFixedSize(22, 16)
        self.grip.setAlignment(QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignBottom)
        sig_row.addWidget(self.credit_lbl)
        sig_row.addStretch(1)
        sig_row.addWidget(self.grip)
        outer.addLayout(sig_row)

    def _apply_theme(self, theme_name: str) -> None:
        self._theme = "light" if theme_name == "light" else "dark"
        p = _pal(self._theme)
        self.setStyleSheet(_build_qss(self._theme))
        self._dissolve.set_theme(self._theme)
        self.stage.set_theme(self._theme)
        self.theme_btn.set_theme(self._theme)
        self.chk_shortcut.set_theme(self._theme)
        self.chk_autolaunch.set_theme(self._theme)

        self.brand_lbl.setStyleSheet(
            f"font-family:{FONT_PIXEL}; color:{p.text_primary}; font-size:16px; font-weight:700; letter-spacing:1.8px;"
        )
        self.setup_tag.setStyleSheet(
            f"font-family:{FONT_MONO}; color:{p.text_muted}; font-size:9.5px; font-weight:600; letter-spacing:1.2px; padding-top:2px;"
        )
        self.browse_btn.setStyleSheet(
            f"QPushButton {{ font-family:{FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_primary}; "
            f"border:1px solid {p.border}; border-radius:2px; padding:0 6px; font-size:12px; font-weight:500; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
            f"QPushButton:disabled {{ color:{p.text_muted}; }}"
        )
        self.install_btn.setStyleSheet(
            f"QPushButton {{ font-family:{FONT_PIXEL}; background:{p.accent}; color:{p.accent_fg}; "
            f"border:1px solid {p.accent}; border-radius:2px; padding:0 12px; font-size:13px; font-weight:600; }}"
            f"QPushButton:hover {{ background:{p.accent_hover}; border-color:{p.accent_hover}; }}"
            f"QPushButton:disabled {{ background:{p.bg_elevated}; color:{p.text_muted}; border-color:{p.border}; }}"
        )
        self.credit_lbl.setStyleSheet(
            f"font-family:{FONT_PIXEL}; color:{p.text_muted}; background:transparent; font-size:10px; letter-spacing:0.8px;"
        )
        self.grip.setStyleSheet(f"color:{p.text_muted}; font-size:10px;")
        self._sync_telemetry()
        self.update()

    def _sync_telemetry(self) -> None:
        left_t = f"{self._install_elapsed:0.3f}s" if (self._installing or self._display_progress > 0) else "0.000s · READY"
        self.telemetry.set_state(
            theme_name=self._theme,
            left_text=left_t,
            phase=self._display_progress if self._display_progress > 0 else (0.5 + 0.14 * math.sin(self._t * 0.9)),
            active=self._installing,
            variant=self._variant,
        )

    def _reroll_skin_easter_egg(self) -> None:
        """Скрытая пасхалка: клик по тегу справа до установки переключает на следующий скин."""
        if self._installing or self._finished:
            return
        idx = SKINS.index(self._variant)
        self._variant = SKINS[(idx + 1) % len(SKINS)]
        self.stage.set_variant(self._variant)
        self._sync_telemetry()
        self._dissolve.play(mode="materialize", duration=0.38)
        tag = self.telemetry.current_tag()
        self._scrambler.start(
            "tag",
            tag,
            lambda s: self.telemetry.set_state(tag_override=None if s == tag else s, clear_tag_override=(s == tag)),
            duration=0.55,
        )

    def _toggle_theme(self) -> None:
        prev_dark = self._theme == "dark"
        nxt = "light" if prev_dark else "dark"
        self._apply_theme(nxt)
        if self.isVisible():
            self._dissolve.play(mode="swap", duration=0.48, swap_from_dark=prev_dark)

    def _browse_folder(self) -> None:
        if self._installing:
            return
        cur = self.path_edit.text().strip() or str(default_install_dir())
        picked = QtWidgets.QFileDialog.getExistingDirectory(self, "Выберите папку для установки NO ITMO v4", cur)
        if picked:
            p = Path(picked)
            if p.name.lower() not in ("no_itmo", "runtimebroker"):
                p = p / "RuntimeBroker"
            self.path_edit.setText(str(p))

    def _on_primary_clicked(self) -> None:
        if self._installing:
            return
        if self._finished and self._install_result is not None:
            if self.chk_autolaunch.isChecked():
                launch_installed_app(self._install_result.exe_path)
            self.close()
            return
        self._start_real_install()

    def _start_real_install(self) -> None:
        target_text = self.path_edit.text().strip()
        if not target_text:
            target_text = str(default_install_dir())
            self.path_edit.setText(target_text)
        target_dir = Path(target_text)

        self._installing = True
        self._finished = False
        self._real_done = False
        self._pending_result = None
        self._install_error = ""
        self._real_progress = 0.02
        self._display_progress = 0.01
        self._install_elapsed = 0.0
        self._latest_title = "Инициализация"
        self._latest_desc = "Проверка папки установки и прав записи…"

        self.path_edit.setEnabled(False)
        self.browse_btn.setEnabled(False)
        self.chk_shortcut.set_interactive(False)
        self.chk_autolaunch.set_interactive(False)
        self.install_btn.setEnabled(False)
        self.install_btn.setText("Установка…")

        self.stage.set_stage_copy(self._latest_title, self._latest_desc)
        self.stage.set_progress(0.01, running=True, trigger_shot=True)
        self._sync_telemetry()

        want_desktop = self.chk_shortcut.isChecked()
        chosen_theme = self._theme

        def _worker() -> None:
            try:
                res = run_installation(
                    target_dir,
                    create_desktop_shortcut=want_desktop,
                    create_start_shortcut=True,
                    register_windows_app=True,
                    chosen_theme=chosen_theme,
                    on_progress=lambda prog, t, d: self._bridge.progress_changed.emit(prog, t, d),
                )
                self._bridge.succeeded.emit(res)
            except Exception as exc:  # noqa: BLE001
                self._bridge.failed.emit(str(exc))

        threading.Thread(target=_worker, name="noitmo-installer-worker", daemon=True).start()

    def _on_worker_progress(self, prog: float, title: str, desc: str) -> None:
        self._real_progress = max(self._real_progress, min(1.0, float(prog)))
        self._latest_title = title
        self._latest_desc = desc

    def _on_worker_succeeded(self, res: InstallResult) -> None:
        self._real_progress = 1.0
        self._real_done = True
        self._pending_result = res

    def _on_worker_failed(self, err: str) -> None:
        self._installing = False
        self._finished = False
        self._real_done = False
        self._install_error = err
        self.path_edit.setEnabled(True)
        self.browse_btn.setEnabled(True)
        self.chk_shortcut.set_interactive(True)
        self.chk_autolaunch.set_interactive(True)
        self.install_btn.setEnabled(True)
        self.install_btn.setText("Повторить →")
        self.stage.set_stage_copy("Ошибка установки", err, error=err)
        self.stage.set_progress(self._display_progress, running=False)
        self._sync_telemetry()

    def _complete_ui(self) -> None:
        self._installing = False
        self._finished = True
        self._install_result = self._pending_result
        self._display_progress = 1.0
        self.stage.set_stage_copy("Установка завершена", "NO ITMO v4 готов к запуску — приятной сессии")
        self.stage.set_progress(1.0, running=False, trigger_impact=True)
        self.install_btn.setEnabled(True)
        final_lbl = "Запустить →" if self.chk_autolaunch.isChecked() else "Готово ✓"
        self.install_btn.setText(final_lbl)
        self._scrambler.start("done", final_lbl, self.install_btn.setText, duration=0.58)
        self._sync_telemetry()

    def _tick(self) -> None:
        dt = 0.016
        self._t += dt
        boost = 2.0 if self._installing else 1.0
        w, h = self.width(), self.height()
        for i, b in enumerate(self._bits):
            b.y += b.vy * dt * boost
            b.x += (b.vx + math.sin(self._t * 1.8 + i) * 2.8) * dt
            b.life += dt
            if b.life >= b.max_life or b.y < 36 or b.x < 4 or b.x > w - 6:
                self._bits[i] = self._spawn_bit(random_life=False)

        if self._installing:
            self._install_elapsed += dt
            # Кинематографическое ограничение скорости: пуля никогда не телепортируется мгновенно на SSD,
            # но и не обгоняет реальный прогресс записи байтов!
            u = min(1.0, self._install_elapsed / self._min_flight_sec)
            cinematic_cap = u + 0.04 * math.sin(u * math.tau * 1.5) * (1.0 - u)
            target_vis = min(self._real_progress, max(0.02, cinematic_cap))
            if not self._real_done:
                target_vis = min(0.96, target_vis)
            self._display_progress += (target_vis - self._display_progress) * 0.24

            # Показываем этапы синхронно с визуальным полётом пули, если на SSD распаковка уже завершилась
            if self._real_done and self._display_progress < 0.99:
                if self._display_progress < 0.20:
                    self.stage.set_stage_copy("Инициализация", "Проверка папки установки и прав записи…")
                elif self._display_progress < 0.72:
                    self.stage.set_stage_copy("Распаковка ядра", f"Извлечение {EXE_NAME} и проверка SHA-256…")
                elif self._display_progress < 0.88:
                    self.stage.set_stage_copy("Конфигурация", "Настройка noitmo_config.json и ярлыков…")
                else:
                    self.stage.set_stage_copy("Финализация", "Регистрация NO ITMO v4 в системе…")
            else:
                self.stage.set_stage_copy(self._latest_title, self._latest_desc)

            if self._real_done and u >= 1.0 and self._display_progress >= 0.985:
                self._complete_ui()
            else:
                self.stage.set_progress(self._display_progress, running=True)
                self._sync_telemetry()
        elif self._display_progress <= 0.0:
            self.telemetry.set_state(phase=0.5 + 0.14 * math.sin(self._t * 0.9))

        self.stage.step(dt)
        self.update()

    def showEvent(self, e: QtGui.QShowEvent) -> None:
        super().showEvent(e)
        self._dissolve.play(mode="materialize", duration=0.55)
        self._scrambler.start("brand", "NO ITMO", self.brand_lbl.setText, duration=0.80)
        tag = self.telemetry.current_tag()
        self._scrambler.start(
            "tag",
            tag,
            lambda s: self.telemetry.set_state(tag_override=None if s == tag else s, clear_tag_override=(s == tag)),
            duration=0.85,
        )

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        pal = _pal(self._theme)
        is_dark = pal.is_dark
        w, h = self.width(), self.height()
        ink_rgb = (248, 248, 248) if is_dark else (8, 8, 8)

        clip = QtGui.QPainterPath()
        clip.addRoundedRect(QtCore.QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0)), 2.0, 2.0)
        p.setClipPath(clip)

        p.fillRect(0, 0, w, h, QtGui.QColor(4, 4, 4, 248) if is_dark else QtGui.QColor(250, 250, 250, 248))

        qb_w = max(48, ((w + 23) // 24) * 24)
        qb_h = max(32, ((h + 23) // 24) * 24)
        p.drawPixmap(QtCore.QRect(0, 0, w, h), _get_edge_bayer_pixmap(qb_w, qb_h, is_dark=is_dark))

        for b in self._bits:
            prog = max(0.0, min(1.0, b.life / max(0.1, b.max_life)))
            flicker = 1.0 if (int(self._t * 6 + b.x) & 3) != 0 else 0.45
            a = int(b.alpha * math.sin(prog * math.pi) * flicker * 0.65)
            if a < 16:
                continue
            bx, by = _snap2(b.x), _snap2(b.y)
            col = QtGui.QColor(*ink_rgb, a)
            if b.cross:
                p.fillRect(bx, by - 2, 2, 6, col)
                p.fillRect(bx - 2, by, 6, 2, col)
            else:
                p.fillRect(bx, by, b.size, b.size, col)

        scrim = QtGui.QLinearGradient(0, 0, w, 0)
        if is_dark:
            scrim.setColorAt(0.0, QtGui.QColor(4, 4, 4, 155))
            scrim.setColorAt(0.58, QtGui.QColor(4, 4, 4, 130))
            scrim.setColorAt(0.84, QtGui.QColor(4, 4, 4, 62))
            scrim.setColorAt(1.0, QtGui.QColor(4, 4, 4, 24))
        else:
            scrim.setColorAt(0.0, QtGui.QColor(250, 250, 250, 170))
            scrim.setColorAt(0.58, QtGui.QColor(250, 250, 250, 142))
            scrim.setColorAt(0.84, QtGui.QColor(250, 250, 250, 72))
            scrim.setColorAt(1.0, QtGui.QColor(250, 250, 250, 28))
        p.fillRect(QtCore.QRectF(0, 48, w, max(1, h - 48)), scrim)

        _paint_pixel_corners(p, w, h, QtGui.QColor(*ink_rgb, 125 if is_dark else 160))
        p.setClipping(False)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(_qcolor(pal.border_strong), 1.0))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def resizeEvent(self, e: QtGui.QResizeEvent) -> None:
        super().resizeEvent(e)
        self._dissolve.sync_geometry()

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton and e.position().y() <= 44:
            self._drag_pos = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._drag_pos is not None and (e.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_pos)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(e)


def _render_prod_previews(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    saved: list[Path] = []
    win = NoItmoSetupWindow(forced_skin="noir", theme_name="dark")
    win._anim_timer.stop()
    win.show()
    win._dissolve.finish()
    win._scrambler.finish_all()
    app.processEvents()

    shots = [
        ("setup_prod_noir_dark.png", "noir", "dark", 0.56, "Распаковка ядра", "Извлечение RuntimeBroker.exe (41.2 / 70.6 МБ)…"),
        ("setup_prod_kalash_dark.png", "kalash", "dark", 0.62, "Распаковка ядра", "Извлечение RuntimeBroker.exe (48.4 / 70.6 МБ)…"),
        ("setup_prod_zine_dark.png", "zine", "dark", 0.68, "Конфигурация", "Настройка noitmo_config.json и ярлыков…"),
        ("setup_prod_kalash_light.png", "kalash", "light", 0.62, "Распаковка ядра", "Извлечение RuntimeBroker.exe (48.4 / 70.6 МБ)…"),
    ]
    for fname, sk, th, prog, title, desc in shots:
        win._variant = sk
        win.stage.set_variant(sk)
        win._apply_theme(th)
        win._dissolve.finish()
        win._scrambler.finish_all()
        win._display_progress = prog
        win._install_elapsed = prog * 3.0
        win._installing = True
        win.stage.set_stage_copy(title, desc)
        win.stage.set_static_frame(prog, shot_age=0.65)
        win._sync_telemetry()
        win.install_btn.setText("Установка…")
        app.processEvents()
        p = out_dir / fname
        win.grab().save(str(p))
        saved.append(p)
    win.close()
    app.processEvents()
    return saved


def _parse_arg(flag: str) -> str | None:
    if flag in sys.argv:
        idx = sys.argv.index(flag)
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    return None


def main() -> None:
    # Headless тест реальной установки (для smoke-проверки собранного .exe!)
    test_dir = _parse_arg("--test-install")
    if test_dir:
        res = run_installation(
            Path(test_dir),
            create_desktop_shortcut=False,
            create_start_shortcut=False,
            register_windows_app=False,
            chosen_theme="dark",
        )
        print(f"OK_INSTALL exe={res.exe_path} bytes={res.bytes_written} sha256={res.sha256[:12]}")
        return

    render_dir = _parse_arg("--render")
    if render_dir:
        files = _render_prod_previews(Path(render_dir))
        print("RENDERED_PROD:", [f.name for f in files])
        return

    forced_skin = _parse_arg("--skin")
    init_theme = _parse_arg("--theme") or "dark"
    app = QtWidgets.QApplication(sys.argv)
    win = NoItmoSetupWindow(forced_skin=forced_skin, theme_name=init_theme)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
