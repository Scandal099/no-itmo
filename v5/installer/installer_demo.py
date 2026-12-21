"""Студийный 1-bit установщик NO ITMO v5 — победившая гипотеза H3+ (Rim-Lit Engraving + стройные пули + живой дым).

Запуск вживую (60 FPS):
    python v4/installer/installer_demo.py

Ключевые решения (подтверждены визуальным A/B-тестом 6 гипотез):
1. Скульптурный 1px Bayer 8x8 рим-лайт (`H3+ Rim-Lit Engraving`):
   - повторяет художественную ДНК `statue_orb.jpg` из приложения NO ITMO v5 (свет по кромке,
     шелкографический полутон, глубокая тень — без грубой 2px «сетки-рабицы» и без глухих пятен);
   - сохраняет 100% деталей исходников: лицо, ресницы и корсет девушки, аэрозольный туман приклада АК-47,
     гранж-звёзды и чёткие глаза котёнка.
2. Стройные пропорциональные пули (никаких «жирных» снарядов):
   - 9×19mm пистолетная: `17×6 px` (точный масштаб под ствол пистолета) с хромированным 1px бликом;
   - 7.62×39mm винтовочная: `34×7 px` (длинная остроконечная игла под ствол АК-47) с конусом Маха.
3. Векторизованный NumPy 60 FPS пороховой шлейф (< 1 мс/кадр):
   - живой завихряющийся 1px Bayer-дым, плавно тающий от горячего ядра у пули к рассеивающемуся следу у дула;
   - для АК-47: сверхзвуковые V-волны Маха + реалистичная тонкая гильза 9×3 px с физикой отскоков.
4. Полная гармония с главным окном NO ITMO v5 (VOID / INVERT, шапка, `_TelemetryStrip`,
   фирменные Bayer-углы, 2px L-уголки, `+` крестики, ноль дублирующегося текста и максимум воздуха).
"""

from __future__ import annotations

import json
import math
import random
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter
from PySide6 import QtCore, QtGui, QtWidgets

V4_CLIENT = Path(__file__).resolve().parent.parent / "client"
if str(V4_CLIENT) not in sys.path:
    sys.path.insert(0, str(V4_CLIENT))

from src import theme  # noqa: E402
from src.art_backdrop import (  # noqa: E402
    _get_bayer_edge_dither,
    _paint_pixel_corners,
    draw_hud_reticle,
)
from src.pixel_fx import PIXEL_GLYPHS, PixelDissolveOverlay, TextScrambleGroup  # noqa: E402

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
METRICS_PATH = ASSETS_DIR / "metrics.json"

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

INSTALL_STAGES: tuple[tuple[float, str, str], ...] = (
    (0.00, "Готов к установке", "Выберите папку и нажмите «Установить»"),
    (0.05, "Инициализация", "Проверка окружения Windows и прав записи…"),
    (0.24, "Распаковка ядра", "Извлечение RuntimeBroker.exe (73.9 МБ)…"),
    (0.52, "Модули захвата", "Настройка WASAPI-аудио и HD-захвата чертежей…"),
    (0.76, "Стелс-оболочка", "Применение защиты WDA_EXCLUDEFROMCAPTURE…"),
    (0.92, "Финализация", "Создание ярлыка и базового noitmo_config.json…"),
    (1.00, "Установка завершена", "NO ITMO v5 готов к запуску — приятной сессии"),
)


def _stage_for_progress(p: float) -> tuple[str, str]:
    title, desc = INSTALL_STAGES[0][1], INSTALL_STAGES[0][2]
    for thr, t, d in INSTALL_STAGES:
        if p >= thr - 1e-6:
            title, desc = t, d
    return title, desc


def _snap2(v: float) -> int:
    return (int(round(v)) // 2) * 2


# ------------------------------------------------------------------ H3+ Rim-Lit 1px Engraving Sprite Engine


def _distance_inside(mask: np.ndarray) -> np.ndarray:
    img = Image.fromarray((mask.astype(np.uint8) * 255), "L")
    b1 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=2.2)), dtype=np.float32) / 255.0
    b2 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=6.5)), dtype=np.float32) / 255.0
    b3 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=14.0)), dtype=np.float32) / 255.0
    return (0.45 * b1 + 0.35 * b2 + 0.20 * b3) * mask


def _rim_field(mask: np.ndarray, light_dx: float = -0.55, light_dy: float = -0.85) -> np.ndarray:
    """Скульптурный верхне-левый рим-лайт (как на статуе `statue_orb.jpg` в NO ITMO v5)."""
    sy = max(1, int(round(abs(light_dy) * 3.5)))
    sx = max(1, int(round(abs(light_dx) * 3.5)))
    m_f = mask.astype(np.float32)
    shifted = np.zeros_like(m_f)
    shifted[sy:, sx:] = m_f[:-sy, :-sx]
    rim_raw = np.clip(m_f - shifted, 0.0, 1.0)
    rim_soft = (
        np.asarray(
            Image.fromarray((rim_raw * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(radius=2.8)),
            dtype=np.float32,
        )
        / 255.0
    )
    depth = _distance_inside(mask)
    return np.clip(rim_soft * 1.48 + (1.0 - depth) * 0.56 + 0.15, 0.0, 1.0) * m_f


class EngravingSpriteBank:
    """Кэш 1-bit спрайтов в стиле H3+ Rim-Lit 8x8 Engraving + бритвенные стройные пули."""

    def __init__(self) -> None:
        self._raw: dict[str, Image.Image] = {}
        self._cache: dict[tuple, QtGui.QPixmap] = {}
        self.metrics: dict[str, dict] = {}
        if METRICS_PATH.is_file():
            self.metrics = json.loads(METRICS_PATH.read_text(encoding="utf-8"))

    def _load_raw(self, name: str) -> Image.Image:
        if name not in self._raw:
            self._raw[name] = Image.open(ASSETS_DIR / f"{name}.png").convert("RGBA")
        return self._raw[name]

    def get(
        self,
        name: str,
        *,
        target_w: int | None = None,
        target_h: int | None = None,
        is_dark: bool = True,
        alpha: int = 244,
        rim_lit: bool = True,
    ) -> QtGui.QPixmap:
        src = self._load_raw(name)
        sw, sh = src.size
        if target_w and target_h:
            tw, th = int(target_w), int(target_h)
        elif target_w:
            tw = int(target_w)
            th = max(4, int(round(tw * sh / max(1, sw))))
        elif target_h:
            th = int(target_h)
            tw = max(4, int(round(th * sw / max(1, sh))))
        else:
            tw, th = sw, sh

        key = (name, tw, th, is_dark, int(alpha), rim_lit)
        if key in self._cache:
            return self._cache[key]

        im = src.resize((tw, th), Image.Resampling.LANCZOS)
        arr = np.asarray(im, dtype=np.float32)
        shade = arr[..., 0] / 255.0
        alp = arr[..., 3] / 255.0

        ink = 246 if is_dark else 10
        bg = 5 if is_dark else 249
        out = np.zeros((th, tw, 4), dtype=np.uint8)

        if name in ("bullet_rifle", "bullet_pistol"):
            # Ультра-стройная бритвенная пуля с хромированным бликом и микро-контуром острия
            mask = alp > 0.22
            b4 = _BAYER_4X4[np.arange(th)[:, None] & 3, np.arange(tw)[None, :] & 3] + 0.5 / 16.0
            ny = np.linspace(0.0, 1.0, th, dtype=np.float32)[:, None]
            spec = np.exp(-((ny - 0.30) / 0.22) ** 2) * 0.45
            val = np.clip(shade * 0.72 + spec, 0.0, 1.0)
            lit = val >= (b4 * 0.36 + 0.28)
            up = np.pad(mask[:-1, :], ((1, 0), (0, 0)), constant_values=False)
            dn = np.pad(mask[1:, :], ((0, 1), (0, 0)), constant_values=False)
            rt = np.pad(mask[:, 1:], ((0, 0), (0, 1)), constant_values=False)
            edge = mask & (~(up & dn & rt))
            lit = lit | edge
            v = np.where(lit, ink, bg).astype(np.uint8)
            out[..., :3] = v[..., None]
            out[..., 3] = np.where(mask, int(alpha), 0).astype(np.uint8)
        elif name == "parental_stamp":
            # Чистейший 1-bit Xerox штамп без зернового шума на буквах
            mask = alp > 0.22
            lit = shade >= 0.47
            v = np.where(lit, ink, bg).astype(np.uint8)
            out[..., :3] = v[..., None]
            out[..., 3] = np.where(mask, int(alpha), 0).astype(np.uint8)
        else:
            # H3+ Rim-Lit 8x8 Engraving (ДНК statue_orb.jpg): свет по контуру -> тонкий 1px Bayer -> глубина!
            b8 = _BAYER_8X8[np.arange(th)[:, None] & 7, np.arange(tw)[None, :] & 7] + 0.5 / 64.0
            eff = alp * shade
            if rim_lit:
                is_flat = float(np.mean((eff > 0.20) & (eff < 0.85))) < 0.07
                if is_flat:
                    rim = _rim_field(eff > 0.22)
                    val = np.clip(rim * 0.98, 0.0, 1.0)
                else:
                    rim = _rim_field(eff > 0.16)
                    val = np.clip(eff * 0.78 + rim * 0.36, 0.0, 1.0) * (eff > 0.08)
                on = val >= (b8 * 0.82 + 0.07)
            else:
                on = eff >= (b8 * 0.72 + 0.12)
            out[..., :3] = ink
            out[..., 3] = np.where(on, int(alpha), 0).astype(np.uint8)

        data = out.tobytes()
        qimg = QtGui.QImage(data, tw, th, tw * 4, QtGui.QImage.Format.Format_RGBA8888)
        pm = QtGui.QPixmap.fromImage(qimg.copy())
        self._cache[key] = pm
        return pm


# ------------------------------------------------------------------ Vectorized 60 FPS Organic 1-Bit Smoke Engine


def _build_ballistic_trail_image(
    span: int,
    half_h: int,
    *,
    t: float,
    is_dark: bool,
    style: str,  # "plume" | "mach" | "zine"
    bullet_in_flight: bool,
) -> QtGui.QImage:
    """Мгновенная (< 0.5 мс) NumPy-генерация живого 1px Bayer порохового следа и волн Маха."""
    w = max(4, int(span))
    h = max(8, int(half_h) * 2 + 1)
    cy = int(half_h)

    xs = np.arange(w, dtype=np.float32)[None, :]
    ys = np.arange(h, dtype=np.float32)[:, None]
    dy = ys - float(cy)
    frac = xs / max(1.0, float(w - 1))  # 0 у дула -> 1 у хвоста пули

    b8 = _BAYER_8X8[(np.arange(h)[:, None]) & 7, (np.arange(w)[None, :]) & 7] + (0.5 / 64.0)
    b4 = _BAYER_4X4[(np.arange(h)[:, None]) & 3, (np.arange(w)[None, :]) & 3] + (0.5 / 16.0)

    ink = 246 if is_dark else 10
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0] = ink
    rgba[..., 1] = ink
    rgba[..., 2] = ink

    heavy = style == "mach"
    phase = t * (5.2 if heavy else 3.6)

    # Лёгкая турбулентная волна дыма (сильнее у дула, идеально прямая прямо у пули!)
    wave = (
        np.sin(xs * 0.052 - phase) * (2.6 * (1.0 - frac))
        + np.cos(xs * 0.115 - phase * 1.4) * (1.15 * (1.0 - frac))
    )
    d_core = np.abs(dy - wave)

    if style == "plume":
        # Пистолетный пороховой шлейф 9mm: тонкая 1px раскалённая трасса + завихряющийся Bayer-дым
        radius = 1.6 + np.power(1.0 - frac, 1.15) * (half_h - 3.5)
        norm = d_core / np.maximum(1.0, radius)
        swirl = 0.55 + 0.45 * np.sin(xs * 0.085 - phase * 0.8 + dy * 0.36)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.45) * (0.20 + 0.56 * frac) * swirl, 0.0)
        smoke_on = dens > b8
        smoke_a = np.where(smoke_on, np.clip((0.26 + 0.62 * frac) * (1.0 - norm * 0.72), 0.0, 0.90) * 255.0, 0.0)

        # Раскалённое 1px ядро (плавно переходит в Bayer ближе к дулу — 0 резких ступенек!)
        core_mask = (np.abs(dy) <= 0.55) & (frac >= (b4 * 0.42))
        alpha = np.where(core_mask, np.clip((0.45 + 0.55 * frac) * 255.0, 0.0, 255.0), smoke_a)
        rgba[..., 3] = alpha.astype(np.uint8)

    elif style == "mach":
        # Сверхзвуковой след 7.62: тугая горячая струя + 2 V-конуса ударных волн Маха за пулей!
        radius = 2.2 + np.power(1.0 - frac, 1.12) * (half_h - 4.0)
        norm = d_core / np.maximum(1.0, radius * 0.88)
        swirl = 0.62 + 0.38 * np.sin(xs * 0.11 - phase * 1.1 + dy * 0.40)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.32) * (0.22 + 0.62 * frac) * swirl, 0.0)
        smoke_on = dens > b8
        alpha = np.where(smoke_on, np.clip((0.28 + 0.66 * frac) * (1.0 - norm * 0.65), 0.0, 0.94) * 255.0, 0.0)

        # Горячее 2px ядро (плавно сужается и растворяется к дулу)
        core_r = np.where(frac > 0.35, 1.05, 0.55)
        core_mask = (np.abs(dy) <= core_r) & (frac >= (b4 * 0.34))
        alpha = np.where(core_mask, np.clip((0.52 + 0.48 * frac) * 255.0, 0.0, 255.0), alpha)

        # Сверхзвуковые косые V-волны Маха прямо за хвостом пули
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
        # Zine-след: бритвенный 1px луч + лёгкая дымка + тонкие манга-штрихи скорости!
        radius = 1.4 + np.power(1.0 - frac, 1.15) * (half_h - 6.0)
        norm = d_core / np.maximum(1.0, radius)
        dens = np.where(norm <= 1.0, np.power(np.clip(1.0 - norm, 0.0, 1.0), 1.65) * (0.12 + 0.38 * frac), 0.0)
        alpha = np.where(dens > b8, np.clip((0.20 + 0.52 * frac) * (1.0 - norm * 0.7), 0.0, 0.80) * 255.0, 0.0)
        core_mask = (np.abs(dy) <= 0.55) & (frac >= (b4 * 0.25))
        alpha = np.where(core_mask, np.clip((0.55 + 0.45 * frac) * 255.0, 0.0, 255.0), alpha)
        # Кинетические штрихи на ±5px и ±9px
        xi = xs.astype(np.int32)
        speed_dash = (
            ((np.abs(dy) == 5.0) & (((xi + int(t * 70)) % 22) < 9))
            | ((np.abs(dy) == 9.0) & (((xi + 11 + int(t * 50)) % 34) < 7))
        ) & (frac > 0.14)
        alpha = np.where(speed_dash, np.maximum(alpha, np.clip((0.18 + 0.56 * frac) * 255.0, 0.0, 210.0)), alpha)
        rgba[..., 3] = alpha.astype(np.uint8)

    img = QtGui.QImage(rgba.tobytes(), w, h, w * 4, QtGui.QImage.Format.Format_RGBA8888)
    return img.copy()


# ------------------------------------------------------------------ Particles & Shell Physics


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


# ------------------------------------------------------------------ App-Native Chrome Widgets (1:1 с OverlayWindow)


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
        p.setBrush(theme.qcolor(pal.bg_hover if self._hovered else pal.bg_surface))
        p.setPen(QtGui.QPen(theme.qcolor(pal.border_strong if self._hovered else pal.border), 1.0))
        p.drawRect(r)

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


class _AppTelemetryStrip(QtWidgets.QWidget):
    """Фирменная строка HUD-телеметрии NO ITMO v5 (2px пунктир + draw_hud_reticle + Pixelify тег)."""

    def __init__(self, theme_name: str = "dark", parent=None):
        super().__init__(parent)
        self.setFixedHeight(18)
        self._theme = theme_name
        self._left_text = "0.000 · READY"
        self._phase = 0.0
        self._active = False
        self._variant = "noir"
        self._tag_override: str | None = None

    def current_tag(self) -> str:
        pal = theme.get_palette(self._theme)
        v_tag = {"noir": "NOIR 9MM", "kalash": "KALASH 7.62", "zine": "ZINE 9MM"}.get(self._variant, "NOIR 9MM")
        t_tag = "VOID" if pal.is_dark else "INVERT"
        return f"{t_tag} // {v_tag} · v5"

    def set_state(
        self,
        *,
        theme_name: str | None = None,
        left_text: str | None = None,
        phase: float | None = None,
        active: bool | None = None,
        variant: str | None = None,
        tag_override: str | None = None,
        clear_tag_override: bool = False,
    ) -> None:
        if theme_name is not None:
            self._theme = theme_name
        if left_text is not None:
            self._left_text = left_text
        if phase is not None:
            self._phase = max(0.0, min(1.0, float(phase)))
        if active is not None:
            self._active = bool(active)
        if variant is not None:
            self._variant = variant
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

        dot_col = theme.qcolor(pal.border_strong)
        dot_col.setAlpha(150)
        for x in range(0, w - 1, 4):
            p.fillRect(x, 0, 2, 1, dot_col)

        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8))
        p.setPen(theme.qcolor(pal.hud_ink if self._active else pal.hud_subtle))
        p.drawText(
            QtCore.QRect(2, 2, 180, h - 2),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._left_text,
        )

        rw, rh = 48.0, 4.0
        rx = (w - rw) / 2.0
        ry = (h - rh) / 2.0 + 1.0
        draw_hud_reticle(p, QtCore.QRectF(rx, ry, rw, rh), self._phase, pal, active=self._active)

        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 9))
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
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(22)
        fm = QtGui.QFontMetrics(QtGui.QFont(theme.FONT_UI_NAME, 9))
        self.setMinimumWidth(22 + fm.horizontalAdvance(self._label) + 8)

    def set_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.update()

    def enterEvent(self, e: QtGui.QEnterEvent) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e: QtCore.QEvent) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton:
            self._checked = not self._checked
            self.toggled.emit(self._checked)
            self.update()
            e.accept()
            return
        super().mousePressEvent(e)

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme)
        ink = theme.qcolor(pal.text_primary)
        muted = theme.qcolor(pal.text_secondary)
        bg = theme.qcolor(pal.bg_input)
        bdr = theme.qcolor(pal.border_strong if (self._hovered or self._checked) else pal.border)

        bx, by, bs = 0, 4, 14
        p.fillRect(bx, by, bs, bs, bg)
        p.setPen(QtGui.QPen(bdr, 1.0))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.drawRect(bx, by, bs - 1, bs - 1)
        if self._checked:
            for dx, dy in ((2, 6), (4, 8), (6, 6), (8, 4), (10, 2)):
                p.fillRect(bx + dx, by + dy, 2, 2, ink)

        p.setFont(QtGui.QFont(theme.FONT_UI_NAME, 9))
        p.setPen(ink if self._checked else muted)
        p.drawText(
            QtCore.QRect(20, 0, self.width() - 20, self.height()),
            QtCore.Qt.AlignmentFlag.AlignLeft | QtCore.Qt.AlignmentFlag.AlignVCenter,
            self._label,
        )


# ------------------------------------------------------------------ Hero Ballistic Stage Canvas


class BallisticStageWidget(QtWidgets.QWidget):
    """Просторная 60 FPS баллистическая сцена без дублирующегося текста и с H3+ гравюрным светом."""

    progress_scrubbed = QtCore.Signal(float)

    def __init__(self, bank: EngravingSpriteBank, parent=None):
        super().__init__(parent)
        self.setMinimumHeight(296)
        self.setMouseTracking(True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._bank = bank
        self._variant = "noir"
        self._theme = "dark"
        self._progress = 0.0
        self._running = False
        self._t = 0.0
        self._shot_age = 99.0
        self._impact_age = 99.0
        self._rng = random.Random(2026)
        self._sparks: list[_Spark] = []
        self._shell = _ShellCasing(0, 0, 0, 0, 0, 0, active=False)
        self._scrubbing = False

    def set_variant(self, variant: str) -> None:
        self._variant = variant if variant in ("noir", "kalash", "zine") else "noir"
        self._sparks.clear()
        self._shell.active = False
        self.update()

    def set_theme(self, theme_name: str) -> None:
        self._theme = "light" if theme_name == "light" else "dark"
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
            # Героический масштаб силуэта девушки слева в золотом сечении сцены
            sp_w = 224.0
            m = self._bank.metrics["woman_recline"]
            sp_h = sp_w * m["h"] / max(1, m["w"])
            floor_y = h - 38.0
            sx = 16.0
            sy = floor_y - sp_h
            mx = sx + sp_w * m["muzzle_x"]
            my = sy + sp_h * m["muzzle_y"]
            tx0 = mx + 7.0
            tx1 = w - 72.0
            return {"sx": sx, "sy": sy, "sw": sp_w, "sh": sp_h, "mx": mx, "my": my, "tx0": tx0, "tx1": tx1, "ty": my, "floor_y": floor_y}
        if self._variant == "kalash":
            # Крупный трафаретный АК-47 по золотой горизонтальной оси (44% высоты)
            sp_w = 256.0
            m = self._bank.metrics["ak_stencil"]
            sp_h = sp_w * m["h"] / max(1, m["w"])
            sx = 14.0
            ty = h * 0.43
            sy = ty - sp_h * m["muzzle_y"]
            mx = sx + sp_w * m["muzzle_x"]
            my = ty
            tx0 = mx + 6.0
            tx1 = w - 26.0
            return {
                "sx": sx,
                "sy": sy,
                "sw": sp_w,
                "sh": sp_h,
                "mx": mx,
                "my": my,
                "tx0": tx0,
                "tx1": tx1,
                "ty": ty,
                "floor_y": h - 18.0,
                "bx": sx + sp_w * m.get("breech_x", 0.48),
                "by": sy + sp_h * m.get("breech_y", 0.24),
            }
        # "zine": Высокая героическая девушка на коленях
        sp_h = min(252.0, h - 22.0)
        m = self._bank.metrics["woman_kneel"]
        sp_w = sp_h * m["w"] / max(1, m["h"])
        floor_y = h - 14.0
        sx = 14.0
        sy = floor_y - sp_h
        mx = sx + sp_w * m["muzzle_x"]
        my = sy + sp_h * m["muzzle_y"]
        tx0 = mx + 6.0
        tx1 = w - 68.0
        return {"sx": sx, "sy": sy, "sw": sp_w, "sh": sp_h, "mx": mx, "my": my, "tx0": tx0, "tx1": tx1, "ty": my, "floor_y": floor_y}

    def _breech_point(self) -> tuple[float, float]:
        g = self._layout_geometry()
        return g.get("bx", g["mx"] - 84.0), g.get("by", g["my"])

    def _bullet_center(self) -> tuple[float, float]:
        g = self._layout_geometry()
        tx0, tx1, ty = g["tx0"], g["tx1"], g["ty"]
        return tx0 + self._progress * max(10.0, tx1 - tx0), ty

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

    def _scrub_at(self, pos: QtCore.QPointF) -> None:
        g = self._layout_geometry()
        p = (pos.x() - g["tx0"]) / max(1.0, g["tx1"] - g["tx0"])
        self.progress_scrubbed.emit(max(0.0, min(1.0, p)))

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            g = self._layout_geometry()
            if g["tx0"] - 14 <= event.position().x() <= g["tx1"] + 16 and abs(event.position().y() - g["ty"]) <= 34:
                self._scrubbing = True
                self._scrub_at(event.position())
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._scrubbing and (event.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self._scrub_at(event.position())
            event.accept()
            return
        g = self._layout_geometry()
        over = g["tx0"] - 14 <= event.position().x() <= g["tx1"] + 16 and abs(event.position().y() - g["ty"]) <= 34
        self.setCursor(QtCore.Qt.CursorShape.PointingHandCursor if over else QtCore.Qt.CursorShape.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        self._scrubbing = False
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------------ Paint 60 FPS

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        pal = theme.get_palette(self._theme)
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

        # 1. Фон и чистая однократная редакционная типографика концепта (0 повторов!)
        if self._variant == "noir":
            self._paint_noir_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)
        elif self._variant == "kalash":
            self._paint_kalash_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)
        else:
            self._paint_zine_backdrop(p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim)

        # 2. Непройденная тонкая направляющая + живой NumPy 1px Bayer шлейф за пулей
        self._paint_ballistic_track(p, tx0, tx1, ty, bullet_x, is_dark, ink, ink_mid, ink_dim)

        # 3. Скульптурный H3+ Rim-Lit силуэт стрелка / АК-47
        if self._variant == "noir":
            sp = self._bank.get("woman_recline", target_w=int(g["sw"]), is_dark=is_dark, alpha=245, rim_lit=True)
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"]), sp)
            # Деликатная пунктирная тень пола под силуэтом
            fy = int(g["floor_y"])
            for x in range(14, int(g["sx"] + g["sw"] + 14), 4):
                p.fillRect(x, fy, 2, 1, ink_dim)
        elif self._variant == "kalash":
            sp = self._bank.get("ak_stencil", target_w=int(g["sw"]), is_dark=is_dark, alpha=248, rim_lit=True)
            kick_y = -2 if recoil_px > 2.5 else 0
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"] + kick_y), sp)
        else:
            sp = self._bank.get("woman_kneel", target_h=int(g["sh"]), is_dark=is_dark, alpha=246, rim_lit=True)
            p.drawPixmap(int(g["sx"] - recoil_px), int(g["sy"]), sp)

        # 4. Реалистичная миниатюрная гильза 9x3 px (в концепте Kalash 7.62)
        if self._variant == "kalash" and self._shell.active:
            p.save()
            p.translate(self._shell.x, self._shell.y)
            p.rotate(self._shell.angle)
            p.fillRect(-4, -1, 9, 3, ink)
            p.fillRect(-3, 0, 5, 1, bg_c)
            p.restore()

        # 5. Острая вспышка выстрела (0..0.22с) + тончайший вьющийся дымок из горячего ствола
        if self._shot_age < 0.22 and self._progress > 0.0:
            self._paint_muzzle_flash(p, int(g["mx"] - recoil_px + 1), int(ty), 1.0 - self._shot_age / 0.22, ink, ink_mid)
        elif self._progress > 0.04:
            self._paint_barrel_smoke(p, int(g["mx"] + 2), int(ty) - 2, ink_mid)

        # 6. СТРОЙНАЯ пропорциональная пуля (17x6 9mm или 34x7 7.62) с 1px хром-бликом!
        if 0.005 < self._progress < 0.999:
            self._paint_bullet(p, bullet_x, ty, is_dark)

        # 7. Цель на 100% (перекрестие / бронеплита)
        self._paint_target(p, int(tx1), int(ty), ink, ink_mid, ink_dim)

        # 8. Тонкие пороховые искры и фирменные '+' крестики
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
        # Чистая гранж-лента звёзд по правому краю (1px Xerox, не ломаная 2px каша!)
        stars = self._bank.get("stars_strip", target_h=h - 14, is_dark=is_dark, alpha=145, rim_lit=False)
        p.drawPixmap(w - stars.width() - 8, 7, stars)

        # Крупный дорогой % в Unbounded (кристально чистые цифры!) + лаконичный калибр
        pct_str = f"{int(round(self._progress * 100)):02d}%"
        p.setFont(QtGui.QFont("Unbounded", 26, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(QtCore.QRect(w - 240, 10, 174, 44), QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, pct_str)

        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8))
        p.setPen(ink_dim)
        p.drawText(QtCore.QRect(w - 240, 52, 174, 16), QtCore.Qt.AlignmentFlag.AlignRight, "9×19MM · 345 M/S")

        # Минималистичная баллистическая шкала под траекторией
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 7))
        for mark in (0, 25, 50, 75, 100):
            mx = int(tx0 + (tx1 - tx0) * (mark / 100.0))
            p.fillRect(mx, int(ty) + 15, 1, 4, ink_mid if self._progress * 100 >= mark else ink_dim)
            p.setPen(ink_mid if self._progress * 100 >= mark else ink_dim)
            p.drawText(mx - 7, int(ty) + 29, f"{mark:02d}")

        # ЕДИНСТВЕННЫЙ статусный блок в свободном правом пространстве под траекторией
        st_title, st_desc = _stage_for_progress(self._progress)
        info_x = int(g["sx"] + g["sw"] + 26)
        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 14, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(info_x, int(h - 54), st_title)
        p.setFont(QtGui.QFont(theme.FONT_UI_NAME, 9))
        p.setPen(ink_mid)
        p.drawText(info_x, int(h - 33), st_desc)

        # Чёткий милый 1-bit котёнок-пасхалка на 100% прямо под цифрой 100%
        if self._progress >= 0.995:
            kit = self._bank.get("kitten", target_h=78, is_dark=is_dark, alpha=236, rim_lit=False)
            p.drawPixmap(w - kit.width() - 68, 72, kit)

    def _paint_kalash_backdrop(self, p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim) -> None:
        # Крупный чёткий Unbounded % справа сверху + скорость звука
        pct_str = f"{int(round(self._progress * 100)):03d}%"
        p.setFont(QtGui.QFont("Unbounded", 24, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(QtCore.QRect(w - 220, 10, 194, 42), QtCore.Qt.AlignmentFlag.AlignRight | QtCore.Qt.AlignmentFlag.AlignVCenter, pct_str)

        mach = "7.62×39MM · MACH 2.1" if self._running else ("IMPACT · 100%" if self._progress >= 1.0 else "7.62×39MM · CHAMBERED")
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8))
        p.setPen(ink_dim)
        p.drawText(QtCore.QRect(w - 240, 50, 214, 16), QtCore.Qt.AlignmentFlag.AlignRight, mach)

        # Невесомая пунктирная сетка дистанций за траекторией
        for i in range(1, 5):
            gx = int(tx0 + (tx1 - tx0) * (i / 5.0))
            for gy in range(int(ty - 28), int(ty + 30), 6):
                p.fillRect(gx, gy, 1, 2, ink_dim)

        # Бритвенный Xerox штамп PARENTAL ADVISORY под прикладом АК
        stamp = self._bank.get("parental_stamp", target_w=120, is_dark=is_dark, alpha=235)
        p.drawPixmap(16, int(h - stamp.height() - 10), stamp)

        # Единственный статусный блок справа от штампа
        log_x = 156
        for x in range(log_x, w - 22, 4):
            p.fillRect(x, int(h - 76), 2, 1, ink_dim)

        st_title, st_desc = _stage_for_progress(self._progress)
        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 14, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(log_x, int(h - 48), st_title)
        p.setFont(QtGui.QFont(theme.FONT_UI_NAME, 9))
        p.setPen(ink_mid)
        p.drawText(log_x, int(h - 27), st_desc)

    def _paint_zine_backdrop(self, p, w, h, g, tx0, tx1, ty, is_dark, ink, ink_mid, ink_dim) -> None:
        # Едва заметный scribble AK-47 в верхнем-правом фоне как граффити-след
        scr = self._bank.get("ak_scribble", target_w=248, is_dark=is_dark, alpha=38, rim_lit=False)
        p.drawPixmap(w - scr.width() - 56, 6, scr)

        # Контрастная гранж-лента звёзд справа
        stars = self._bank.get("stars_strip", target_h=h - 14, is_dark=is_dark, alpha=200, rim_lit=False)
        p.drawPixmap(w - stars.width() - 8, 7, stars)

        panel_x = int(g["sx"] + g["sw"] + 22)
        panel_y = int(ty + 30)
        panel_w = max(240, w - panel_x - 58)

        pct_str = f"{int(round(self._progress * 100)):02d}%"
        p.setFont(QtGui.QFont("Unbounded", 24, QtGui.QFont.Weight.Bold))
        p.setPen(ink)
        p.drawText(panel_x, panel_y + 33, pct_str)

        st_title, st_desc = _stage_for_progress(self._progress)
        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 13, QtGui.QFont.Weight.Medium))
        p.setPen(ink)
        p.drawText(panel_x + 102, panel_y + 18, st_title)
        p.setFont(QtGui.QFont(theme.FONT_UI_NAME, 8))
        p.setPen(ink_mid)
        p.drawText(QtCore.QRect(panel_x + 102, panel_y + 24, panel_w - 102, 22), QtCore.Qt.AlignmentFlag.AlignLeft, st_desc)

        for x in range(panel_x, panel_x + panel_w, 4):
            p.fillRect(x, panel_y + 52, 2, 1, ink_dim)

        milestones = [
            (0.24, "RuntimeBroker · Core"),
            (0.52, "WASAPI Audio + HD CAD"),
            (0.76, "WDA Stealth Shield"),
            (0.96, "Config & Shortcut"),
        ]
        p.setFont(QtGui.QFont(theme.FONT_MONO_NAME, 8))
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

        if self._progress >= 0.995:
            ham = self._bank.get("hamster", target_h=68, is_dark=is_dark, alpha=232, rim_lit=False)
            p.drawPixmap(panel_x + panel_w - ham.width(), h - ham.height() - 8, ham)

    def _paint_ballistic_track(self, p, tx0, tx1, ty, bullet_x, is_dark, ink, ink_mid, ink_dim) -> None:
        itx0, itx1, ity = int(tx0), int(tx1), int(ty)
        # Непройденная изящная 1px пунктирная траектория
        start_dots = int(bullet_x) + (18 if self._variant == "kalash" else 10) if 0.005 < self._progress < 0.999 else itx0
        for x in range(max(itx0, start_dots), itx1, 6):
            p.fillRect(x, ity, 2, 1, ink_dim)
        if self._variant == "kalash":
            # Тонкие тактические направляющие рельсы тира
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
        trail_img = _build_ballistic_trail_image(
            span,
            half_h,
            t=self._t,
            is_dark=is_dark,
            style=style,
            bullet_in_flight=(self._progress < 0.995),
        )
        p.drawImage(itx0, ity - half_h, trail_img)

    def _paint_barrel_smoke(self, p: QtGui.QPainter, x: int, y: int, ink_mid: QtGui.QColor) -> None:
        """Невесомая 1px вьющаяся струйка дыма из горячего ствола."""
        for i in range(14):
            rise = i * 2.2
            sway = math.sin(self._t * 3.1 + i * 0.55) * (1.2 + i * 0.38)
            c = QtGui.QColor(ink_mid)
            c.setAlpha(max(18, 175 - i * 12))
            p.fillRect(int(x + sway), int(y - rise), 1 + (1 if i % 4 == 0 else 0), 1, c)

    def _paint_muzzle_flash(self, p: QtGui.QPainter, x: int, y: int, intensity: float, ink: QtGui.QColor, ink_mid: QtGui.QColor) -> None:
        """Острая кинематографичная 1-bit дульная вспышка (луч + тонкая корона + пороховое облачко)."""
        big = self._variant == "kalash"
        r_len = int((30 if big else 18) * intensity)
        r_h = int((12 if big else 7) * intensity)
        if r_len < 4:
            return
        p.save()
        # Основной острый продольный факел + боковые газовые лепестки (1px точность!)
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
        # Мелкие 1px брызги пороховых газов вокруг вспышки
        for ang_deg in (-62, -34, 34, 62):
            rad = math.radians(ang_deg)
            for d in range(4, int(r_len * 0.72), 3):
                p.fillRect(int(x + math.cos(rad) * d), int(y + math.sin(rad) * d), 1, 1, ink_mid)
        p.restore()

    def _paint_bullet(self, p: QtGui.QPainter, cx: float, cy: float, is_dark: bool) -> None:
        if self._variant == "kalash":
            # Стройная, длинная, смертоносная 7.62 Spitzer (34x7 px — точный масштаб под ствол АК-47!)
            pm = self._bank.get("bullet_rifle", target_w=34, target_h=7, is_dark=is_dark, alpha=255)
        else:
            # Компактная стройная 9mm Parabellum (17x6 px — точный масштаб под пистолет!)
            pm = self._bank.get("bullet_pistol", target_w=17, target_h=6, is_dark=is_dark, alpha=255)
        p.drawPixmap(int(round(cx - pm.width() / 2.0)), int(round(cy - pm.height() / 2.0)), pm)

    def _paint_target(self, p: QtGui.QPainter, ix: int, iy: int, ink: QtGui.QColor, ink_mid: QtGui.QColor, ink_dim: QtGui.QColor) -> None:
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


# ------------------------------------------------------------------ Main Frameless Installer Window


class InstallerDemoWindow(QtWidgets.QWidget):
    """Установщик NO ITMO v5: H3+ Rim-Lit Engraving + стройные пули + точный UI-хром приложения."""

    def __init__(self, *, variant: str = "noir", theme_name: str = "dark"):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint | QtCore.Qt.WindowType.Window,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setWindowTitle("NO ITMO v5 — Setup")
        theme.load_bundled_fonts()

        self._theme = "light" if theme_name == "light" else "dark"
        self._variant = variant if variant in ("noir", "kalash", "zine") else "noir"
        self._drag_pos: QtCore.QPoint | None = None
        self._bank = EngravingSpriteBank()

        self._progress = 0.0
        self._installing = False
        self._install_t = 0.0
        self._install_dur = 4.4
        self._t = 0.0
        self._rng = random.Random(2026)
        self._bits: list[_AppPixelBit] = []

        self._scrambler = TextScrambleGroup(self, interval_ms=46)
        self.setFixedSize(740, 474)
        self._init_bits()
        self._build_ui()
        self._dissolve = PixelDissolveOverlay(self, cell_size=6, theme_name=self._theme)
        self._apply_theme(self._theme)
        self._select_variant(self._variant, animate=False)

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(16)
        self._anim_timer.timeout.connect(self._tick)
        self._anim_timer.start()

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

        # ---------- Шапка 1:1 с OverlayWindow (NO ITMO + сегментный выбор + _ThemeToggleButton + — + ✕)
        top = QtWidgets.QHBoxLayout()
        top.setSpacing(4)

        self.brand_lbl = QtWidgets.QLabel("NO ITMO")
        self.brand_lbl.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self.brand_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        top.addWidget(self.brand_lbl)
        top.addStretch(1)

        self.var_seg = QtWidgets.QFrame()
        vlay = QtWidgets.QHBoxLayout(self.var_seg)
        vlay.setContentsMargins(2, 2, 2, 2)
        vlay.setSpacing(2)
        self._var_btns: dict[str, QtWidgets.QPushButton] = {}
        for code, lbl, bw in (
            ("noir", "Noir 9mm", 74),
            ("kalash", "Kalash 7.62", 88),
            ("zine", "Zine", 46),
        ):
            b = QtWidgets.QPushButton(lbl)
            b.setFixedSize(bw, 24)
            b.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, v=code: self._select_variant(v, animate=True))
            vlay.addWidget(b)
            self._var_btns[code] = b
        top.addWidget(self.var_seg)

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

        # ---------- Фирменная строка HUD-телеметрии NO ITMO
        self.telemetry = _AppTelemetryStrip(self._theme)
        outer.addWidget(self.telemetry)

        # ---------- Главная просторная баллистическая сцена (0 дублей, максимум воздуха!)
        self.stage = BallisticStageWidget(self._bank, self)
        self.stage.progress_scrubbed.connect(self._on_scrub)
        outer.addWidget(self.stage, 1)

        # ---------- Опции установки
        opts_row = QtWidgets.QHBoxLayout()
        opts_row.setContentsMargins(2, 0, 2, 0)
        opts_row.setSpacing(18)
        self.chk_shortcut = _PixelCheckBox("Ярлык на рабочем столе (RuntimeBroker)", True, self._theme)
        self.chk_autolaunch = _PixelCheckBox("Запустить NO ITMO после установки", True, self._theme)
        opts_row.addWidget(self.chk_shortcut)
        opts_row.addWidget(self.chk_autolaunch)
        opts_row.addStretch(1)
        outer.addLayout(opts_row)

        # ---------- Нижняя панель 1:1 с OverlayWindow (путь + Обзор + Повтор ↺ + Главная CTA)
        bottom = QtWidgets.QHBoxLayout()
        bottom.setSpacing(6)
        self.path_edit = QtWidgets.QLineEdit(r"C:\Users\Student\AppData\Local\NO_ITMO")
        self.path_edit.setReadOnly(True)
        self.path_edit.setFixedHeight(32)
        bottom.addWidget(self.path_edit, 1)

        self.browse_btn = QtWidgets.QPushButton("Обзор")
        self.browse_btn.setFixedSize(62, 32)
        self.browse_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        bottom.addWidget(self.browse_btn)

        self.replay_btn = QtWidgets.QPushButton("↺")
        self.replay_btn.setToolTip("Повторить анимацию выстрела")
        self.replay_btn.setFixedSize(32, 32)
        self.replay_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.replay_btn.clicked.connect(self.start_install)
        bottom.addWidget(self.replay_btn)

        self.install_btn = QtWidgets.QPushButton("Установить →")
        self.install_btn.setProperty("variant", "primary")
        self.install_btn.setFixedHeight(32)
        self.install_btn.setMinimumWidth(148)
        self.install_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.install_btn.clicked.connect(self._on_primary_clicked)
        bottom.addWidget(self.install_btn)
        outer.addLayout(bottom)

        # ---------- Нижняя подпись автора (1:1 с OverlayWindow)
        sig_row = QtWidgets.QHBoxLayout()
        sig_row.setContentsMargins(2, 0, 0, 0)
        sig_row.setSpacing(4)
        self.credit_lbl = QtWidgets.QLabel("maked by miniscandal")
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
        p = theme.get_palette(self._theme)
        self.setStyleSheet(theme.build_global_qss(self._theme))
        self._dissolve.set_theme(self._theme)
        self.stage.set_theme(self._theme)
        self.theme_btn.set_theme(self._theme)
        self.chk_shortcut.set_theme(self._theme)
        self.chk_autolaunch.set_theme(self._theme)

        self.brand_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL}; color:{p.text_primary}; font-size:16px; font-weight:700; letter-spacing:1.8px;"
        )
        self.var_seg.setStyleSheet(
            f"QFrame {{ background:{p.bg_elevated}; border:1px solid {p.border}; border-radius:2px; }}"
        )
        sec_qss = (
            f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.bg_surface}; color:{p.text_primary}; "
            f"border:1px solid {p.border}; border-radius:2px; padding:0 6px; font-size:12px; font-weight:500; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
        )
        self.browse_btn.setStyleSheet(sec_qss)
        self.replay_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_MONO}; background:{p.bg_surface}; color:{p.text_primary}; "
            f"border:1px solid {p.border}; border-radius:2px; padding:0; font-size:14px; font-weight:600; }}"
            f"QPushButton:hover {{ background:{p.bg_hover}; border-color:{p.border_strong}; }}"
        )
        self.install_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.accent}; color:{p.accent_fg}; "
            f"border:1px solid {p.accent}; border-radius:2px; padding:0 12px; font-size:13px; font-weight:600; }}"
            f"QPushButton:hover {{ background:{p.accent_hover}; border-color:{p.accent_hover}; }}"
        )
        self.credit_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL}; color:{p.text_muted}; background:transparent; font-size:10px; letter-spacing:0.8px;"
        )
        self.grip.setStyleSheet(f"color:{p.text_muted}; font-size:10px;")

        self._style_variant_tabs()
        self._sync_telemetry()
        self.update()

    def _style_variant_tabs(self) -> None:
        p = theme.get_palette(self._theme)
        for code, btn in self._var_btns.items():
            if code == self._variant:
                btn.setStyleSheet(
                    f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:{p.seg_active_bg}; color:{p.seg_active_fg}; "
                    f"border:1px solid {p.seg_active_border}; border-radius:1px; padding:0; font-size:12px; font-weight:700; }}"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ font-family:{theme.FONT_PIXEL}; background:transparent; color:{p.text_muted}; "
                    f"border:1px solid transparent; border-radius:1px; padding:0; font-size:12px; font-weight:500; }}"
                    f"QPushButton:hover {{ background:{p.bg_hover}; color:{p.text_primary}; }}"
                )

    def _sync_telemetry(self) -> None:
        left_t = f"{self._install_t:0.3f}s" if (self._installing or self._progress > 0) else "0.000s · READY"
        self.telemetry.set_state(
            theme_name=self._theme,
            left_text=left_t,
            phase=self._progress if self._progress > 0 else (0.5 + 0.14 * math.sin(self._t * 0.9)),
            active=self._installing,
            variant=self._variant,
        )

    def _select_variant(self, variant: str, *, animate: bool = True) -> None:
        self._variant = variant
        self.stage.set_variant(variant)
        self._style_variant_tabs()
        self._sync_telemetry()
        if animate and self.isVisible():
            self._dissolve.play(mode="materialize", duration=0.38, cell_size=6, theme_name=self._theme)
            self._scrambler.start("brand", "NO ITMO", self.brand_lbl.setText, glyph_pool=PIXEL_GLYPHS, duration=0.62)
            tag_target = self.telemetry.current_tag()
            self._scrambler.start(
                "tel_tag",
                tag_target,
                lambda s: self.telemetry.set_state(tag_override=None if s == tag_target else s, clear_tag_override=(s == tag_target)),
                glyph_pool=PIXEL_GLYPHS,
                duration=0.58,
            )
        if not self._installing and self._progress > 0.0:
            self.stage.set_static_frame(self._progress, shot_age=0.65, impact_age=0.22 if self._progress >= 1.0 else 99.0)

    def _toggle_theme(self) -> None:
        prev_dark = self._theme == "dark"
        nxt = "light" if prev_dark else "dark"
        self._apply_theme(nxt)
        if self.isVisible():
            self._dissolve.play(mode="swap", duration=0.48, cell_size=6, theme_name=nxt, swap_from_dark=prev_dark)

    def _on_primary_clicked(self) -> None:
        if not self._installing:
            self.start_install()

    def start_install(self) -> None:
        self._installing = True
        self._install_t = 0.0
        self._progress = 0.01
        self.install_btn.setEnabled(False)
        self.install_btn.setText("Установка…")
        self.stage.set_progress(0.01, running=True, trigger_shot=True)
        self._sync_telemetry()

    def _on_scrub(self, p: float) -> None:
        self._installing = False
        self._progress = p
        self._install_t = p * self._install_dur
        self.install_btn.setEnabled(True)
        if p >= 0.995:
            self.install_btn.setText("Запустить →")
        elif p <= 0.01:
            self.install_btn.setText("Установить →")
        else:
            self.install_btn.setText("Продолжить →")
        self.stage.set_static_frame(p, shot_age=0.06 if p < 0.14 else 0.65, impact_age=0.20 if p >= 0.995 else 99.0)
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
            self._install_t += dt
            u = min(1.0, self._install_t / self._install_dur)
            p = max(0.01, min(1.0, u + 0.045 * math.sin(u * math.tau * 1.5) * (1.0 - u)))
            if u >= 1.0:
                self._installing = False
                self._progress = 1.0
                self.stage.set_progress(1.0, running=False, trigger_impact=True)
                self.install_btn.setEnabled(True)
                self.install_btn.setText("Запустить →")
                self._scrambler.start("done_btn", "Запустить →", self.install_btn.setText, glyph_pool=PIXEL_GLYPHS, duration=0.60)
            else:
                self._progress = p
                self.stage.set_progress(p, running=True)
            self._sync_telemetry()
        elif self._progress <= 0.0:
            self.telemetry.set_state(phase=0.5 + 0.14 * math.sin(self._t * 0.9))

        self.stage.step(dt)
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        pal = theme.get_palette(self._theme)
        is_dark = pal.is_dark
        w, h = self.width(), self.height()
        ink_rgb = (248, 248, 248) if is_dark else (8, 8, 8)

        clip = QtGui.QPainterPath()
        clip.addRoundedRect(QtCore.QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0)), 2.0, 2.0)
        p.setClipPath(clip)

        # 1. Глубокая основа приложения (#040404 / #FAFAFA)
        p.fillRect(0, 0, w, h, QtGui.QColor(4, 4, 4, 248) if is_dark else QtGui.QColor(250, 250, 250, 248))

        # 2. Фирменный Bayer 4x4 дизеринг по углам из art_backdrop.py
        qb_w = max(48, ((w + 23) // 24) * 24)
        qb_h = max(32, ((h + 23) // 24) * 24)
        bayer_pm = _get_bayer_edge_dither(qb_w, qb_h, is_dark=is_dark, kind="panel", pixel_step=2)
        p.drawPixmap(QtCore.QRect(0, 0, w, h), bayer_pm)

        # 3. Ненавязчивые живые 2x2 пиксели и '+' крестики (как в art_backdrop.py)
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

        # 4. Деликатная маска читаемости в нижней/левой текстовой зоне (1:1 с art_backdrop.py)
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

        # 5. Фирменные 2px пиксельные L-уголки (`_paint_pixel_corners`) и 1px рамка окна
        _paint_pixel_corners(p, w, h, QtGui.QColor(*ink_rgb, 125 if is_dark else 160))
        p.setClipping(False)
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(theme.qcolor(pal.border_strong), 1.0))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._dissolve.sync_geometry()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton and event.position().y() <= 46:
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


def render_previews(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    saved: list[Path] = []
    win = InstallerDemoWindow(variant="noir", theme_name="dark")
    win._anim_timer.stop()
    win.show()
    win._dissolve.finish()
    app.processEvents()

    shots = [
        ("01_noir_9mm_dark_54.png", "noir", "dark", 0.54, 1.2, 99.0),
        ("02_kalash_762_dark_58.png", "kalash", "dark", 0.58, 0.65, 99.0),
        ("02_kalash_762_shot_08.png", "kalash", "dark", 0.08, 0.05, 99.0),
        ("03_zine_noir_dark_62.png", "zine", "dark", 0.62, 1.2, 99.0),
        ("02_kalash_762_light_58.png", "kalash", "light", 0.58, 0.65, 99.0),
        ("01_noir_9mm_light_54.png", "noir", "light", 0.54, 1.2, 99.0),
        ("01_noir_9mm_dark_100.png", "noir", "dark", 1.00, 99.0, 0.18),
    ]
    for fname, var, th, prog, s_age, i_age in shots:
        win._apply_theme(th)
        win._select_variant(var, animate=False)
        win._dissolve.finish()
        win._progress = prog
        win._install_t = prog * win._install_dur
        win._installing = 0.0 < prog < 1.0
        win.stage.set_static_frame(prog, shot_age=s_age, impact_age=i_age)
        win._sync_telemetry()
        if prog >= 0.999:
            win.install_btn.setText("Запустить →")
        else:
            win.install_btn.setText("Установка…")
        app.processEvents()
        p = out_dir / fname
        win.grab().save(str(p))
        saved.append(p)
    win.close()
    app.processEvents()
    return saved


def main() -> None:
    if "--render" in sys.argv:
        files = render_previews(Path(__file__).resolve().parent / "previews")
        print("RENDERED:", [f.name for f in files])
        return
    app = QtWidgets.QApplication(sys.argv)
    win = InstallerDemoWindow(variant="noir", theme_name="dark")
    win.show()
    QtCore.QTimer.singleShot(450, win.start_install)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
