"""Живой 1-bit пиксельный ЧБ-фон NO ITMO v5 (Bayer ordered dithering + анимированная статуя и сфера).

Без плавных линий и размытого дыма — только чёткие квадратные пиксели, Bayer 4x4 дизеринг и чистое ЧБ (R==G==B):
- dark  ("VOID // 1-BIT"):   чистый чёрный, белая 1-bit пиксельная статуя тянет руки к левитирующей сфере,
                             от ладоней вверх плывут квадратные пиксели, по краям — Bayer 4x4 пиксельная сетка;
- light ("INVERT // 1-BIT"): ослепительно белый лист с точной 1-bit чёрной инверсией статуи, сферы и Bayer-дизеринга.
"""

from __future__ import annotations

import math
import random
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from PySide6 import QtCore, QtGui

from .theme import ThemePalette

_ART_PATH = Path(__file__).resolve().parent.parent / "assets" / "art" / "statue_orb.jpg"
_CCTV_PATH = Path(__file__).resolve().parent.parent / "assets" / "art" / "cctv_camera.png"
_CCTV_MINI_PATH = Path(__file__).resolve().parent.parent / "assets" / "art" / "cctv_mini.jpg"

# Классическая матрица упорядоченного дизеринга Bayer 4x4 (0..15)
_BAYER_4X4: tuple[tuple[int, ...], ...] = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)

_SPRITE_CACHE: OrderedDict[tuple, QtGui.QPixmap] = OrderedDict()
_MAX_CACHE = 48
_SOURCE_CACHE: tuple[Image.Image, Image.Image] | None = None
_CCTV_CACHE: Image.Image | None = None
_CCTV_MINI_CACHE: Image.Image | None = None


def _cache_get(key: tuple) -> QtGui.QPixmap | None:
    pm = _SPRITE_CACHE.get(key)
    if pm is not None:
        _SPRITE_CACHE.move_to_end(key)
    return pm


def _cache_put(key: tuple, pm: QtGui.QPixmap) -> QtGui.QPixmap:
    _SPRITE_CACHE[key] = pm
    while len(_SPRITE_CACHE) > _MAX_CACHE:
        _SPRITE_CACHE.popitem(last=False)
    return pm


def _pil_rgba_to_pixmap(img: Image.Image) -> QtGui.QPixmap:
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    data = rgba.tobytes("raw", "RGBA")
    qimg = QtGui.QImage(data, rgba.width, rgba.height, rgba.width * 4, QtGui.QImage.Format.Format_RGBA8888)
    return QtGui.QPixmap.fromImage(qimg.copy())


def _load_source_masks() -> tuple[Image.Image, Image.Image] | None:
    """Загрузить исходник statue_orb.jpg и отделить маску сферы от маски статуи (1 раз)."""
    global _SOURCE_CACHE
    if _SOURCE_CACHE is not None:
        return _SOURCE_CACHE
    if not _ART_PATH.is_file():
        return None
    gray = Image.open(_ART_PATH).convert("L")
    w, h = gray.size
    # Чистый 1-bit срез: сохраняем характерные Bayer-пиксели исходника без размытия
    mask = gray.point(lambda v: 255 if v >= 82 else 0)
    # Сфера: y = 148..252, x = 222..326; статуя: y = 340..1024, x = 64..452
    orb = mask.crop((int(w * 0.385), int(h * 0.144), int(w * 0.566), int(h * 0.248)))
    statue = mask.crop((int(w * 0.111), int(h * 0.332), int(w * 0.785), h))
    _SOURCE_CACHE = (statue, orb)
    return _SOURCE_CACHE


def _load_cctv_source() -> Image.Image | None:
    """Загрузить очищенный исходник основной камеры cctv_camera.png."""
    global _CCTV_CACHE
    if _CCTV_CACHE is not None:
        return _CCTV_CACHE
    if not _CCTV_PATH.is_file():
        return None
    _CCTV_CACHE = Image.open(_CCTV_PATH).convert("L")
    return _CCTV_CACHE


def _load_cctv_mini_source() -> Image.Image | None:
    """Загрузить прошлую силуэтную камеру cctv_mini.jpg для компактной верхней плашки."""
    global _CCTV_MINI_CACHE
    if _CCTV_MINI_CACHE is not None:
        return _CCTV_MINI_CACHE
    if not _CCTV_MINI_PATH.is_file():
        return None
    gray = Image.open(_CCTV_MINI_PATH).convert("L")
    w, h = gray.size
    _CCTV_MINI_CACHE = gray.crop((int(w * 0.012), int(h * 0.020), int(w * 0.968), int(h * 0.945)))
    return _CCTV_MINI_CACHE


def _flood_exterior(px, gw: int, gh: int, white_thresh: int) -> bytearray:
    """Выделить внешний белый фон от границ, оставив внутренние светлые грани корпуса внутри силуэта."""
    ext = bytearray(gw * gh)
    stack: list[tuple[int, int]] = []
    for x in range(gw):
        for y in (0, gh - 1):
            if px[x, y] > white_thresh:
                idx = y * gw + x
                if not ext[idx]:
                    ext[idx] = 1
                    stack.append((x, y))
    for y in range(gh):
        for x in (0, gw - 1):
            if px[x, y] > white_thresh:
                idx = y * gw + x
                if not ext[idx]:
                    ext[idx] = 1
                    stack.append((x, y))
    while stack:
        cx, cy = stack.pop()
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < gw and 0 <= ny < gh:
                idx = ny * gw + nx
                if not ext[idx] and px[nx, ny] > white_thresh:
                    ext[idx] = 1
                    stack.append((nx, ny))
    return ext


def _build_cctv_mini_sprite(
    src_gray: Image.Image,
    target_w: int,
    *,
    is_dark: bool,
    pixel_step: int = 2,
    alpha: int = 175,
) -> QtGui.QPixmap:
    """Самая первая чёткая 1-bit Bayer-пикселизация мини-камеры для верхней 48px плашки."""
    target_w = max(24, int(target_w))
    key = ("cctv_mini_orig", target_w, is_dark, pixel_step, alpha)
    if (cached := _cache_get(key)) is not None:
        return cached

    sw, sh = src_gray.size
    gw = max(14, target_w // max(1, pixel_step))
    gh = max(12, int(round(gw * (sh / max(1, sw)))))
    small = src_gray.resize((gw, gh), Image.Resampling.BOX)
    px = small.load()
    exterior = _flood_exterior(px, gw, gh, 205)

    out_mask = Image.new("L", (gw, gh), 0)
    om = out_mask.load()
    for y in range(gh):
        row = _BAYER_4X4[y & 3]
        ny = y / max(1, gh - 1)
        for x in range(gw):
            if exterior[y * gw + x]:
                continue
            v = px[x, y]
            nx = x / max(1, gw - 1)
            if v < 130:
                shade = 0.72 + (130 - v) / 130.0 * 0.24 - (nx * 0.16 + (1.0 - ny) * 0.08)
            else:
                shade = 0.20 + (255 - v) / 125.0 * 0.22 + (ny * 0.10)
            is_edge = any(
                not (0 <= ex < gw and 0 <= ey < gh) or exterior[ey * gw + ex]
                for ex, ey in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))
            )
            if is_edge:
                shade = max(shade, 0.88)
            thresh = (row[x & 3] + 0.5) / 16.0
            if shade >= thresh:
                om[x, y] = alpha

    final_w, final_h = gw * pixel_step, gh * pixel_step
    crisp_a = out_mask.resize((final_w, final_h), Image.Resampling.NEAREST)
    rgb = 248 if is_dark else 8
    ch = Image.new("L", (final_w, final_h), rgb)
    rgba = Image.merge("RGBA", (ch, ch, ch, crisp_a))
    return _cache_put(key, _pil_rgba_to_pixmap(rgba))


def _build_cctv_1bit_sprite(
    src_gray: Image.Image,
    target_w: int,
    *,
    is_dark: bool,
    pixel_step: int = 2,
    alpha: int = 225,
) -> QtGui.QPixmap:
    """Строго 1-bit Bayer 4x4 пикселизация камеры (как статуя внизу — 0 серого, 0 сплошных пятен):
    - светлая боковая грань и фон остаются чистым фоном (чёрным в dark / белым в light);
    - плотные зоны (козырёк, объектив, шарнир, пластина) разбавлены чистой 1-bit шахматкой Bayer.
    """
    target_w = max(24, int(target_w))
    key = ("cctv_pure_1bit_v4", target_w, is_dark, pixel_step, alpha)
    if (cached := _cache_get(key)) is not None:
        return cached

    sw, sh = src_gray.size
    gw = max(14, target_w // max(1, pixel_step))
    gh = max(12, int(round(gw * (sh / max(1, sw)))))
    small = src_gray.resize((gw, gh), Image.Resampling.BOX)
    px = small.load()

    out_mask = Image.new("L", (gw, gh), 0)
    om = out_mask.load()
    for y in range(gh):
        row = _BAYER_4X4[y & 3]
        for x in range(gw):
            d = (255 - px[x, y]) / 255.0  # 0 = белый фон и светлая боковая грань, 1 = плотная тень
            if d < 0.14:
                continue
            b = (row[x & 3] + 0.5) / 16.0
            # Ограничиваем потолок плотности до ~0.72, чтобы козырёк, шарнир и пластина
            # всегда оставались разбавленными чёткой 1-bit Bayer-шахматкой без глухих пятен!
            density = min(0.72, d * 0.88)
            if density >= b:
                om[x, y] = alpha

    final_w, final_h = gw * pixel_step, gh * pixel_step
    crisp_a = out_mask.resize((final_w, final_h), Image.Resampling.NEAREST)
    rgb = 248 if is_dark else 8
    ch = Image.new("L", (final_w, final_h), rgb)
    rgba = Image.merge("RGBA", (ch, ch, ch, crisp_a))
    return _cache_put(key, _pil_rgba_to_pixmap(rgba))


def _build_1bit_sprite(
    mask: Image.Image,
    target_h: int,
    *,
    is_dark: bool,
    pixel_step: int = 2,
    alpha: int = 215,
    cache_tag: str,
) -> QtGui.QPixmap:
    """Масштабировать 1-bit маску через NEAREST на кратную пиксельную сетку (pixel_step px) — строго ЧБ."""
    target_h = max(16, int(target_h))
    key = (cache_tag, target_h, is_dark, pixel_step, alpha)
    if (cached := _cache_get(key)) is not None:
        return cached

    mw, mh = mask.size
    # Сначала сжимаем в грубую пиксельную матрицу, затем масштабируем NEAREST -> идеальные квадратные пиксели!
    gh = max(12, target_h // max(1, pixel_step))
    gw = max(12, int(round(gh * (mw / max(1, mh)))))
    # BOX сохраняет плотность дизеринга без пропажи тонких рук, затем возвращаем чистый 1-bit Bayer-порог
    coarse = mask.resize((gw, gh), Image.Resampling.BOX)
    # Применяем Bayer 4x4 порог к полутонам после BOX — картинка остаётся 100% 1-bit пиксельной!
    px = coarse.load()
    out_mask = Image.new("L", (gw, gh), 0)
    om = out_mask.load()
    for y in range(gh):
        row = _BAYER_4X4[y & 3]
        for x in range(gw):
            v = px[x, y]
            # Порог Bayer 4x4: сохраняет и яркие контуры пальцев, и шахматный дизеринг
            thresh = (row[x & 3] + 0.5) * 14.5 + 14.0
            if v >= thresh:
                om[x, y] = alpha

    final_w, final_h = gw * pixel_step, gh * pixel_step
    crisp_alpha = out_mask.resize((final_w, final_h), Image.Resampling.NEAREST)
    rgb = 248 if is_dark else 8
    ch = Image.new("L", (final_w, final_h), rgb)
    rgba = Image.merge("RGBA", (ch, ch, ch, crisp_alpha))
    return _cache_put(key, _pil_rgba_to_pixmap(rgba))


def _get_bayer_edge_dither(w: int, h: int, *, is_dark: bool, kind: str, pixel_step: int = 2) -> QtGui.QPixmap:
    """Пиксельный Bayer 4x4 дизеринг-орнамент по краям окна (в духе референса #1 — ноль плавных линий)."""
    w, h = max(32, int(w)), max(24, int(h))
    key = ("bayer_edge", w, h, is_dark, kind, pixel_step)
    if (cached := _cache_get(key)) is not None:
        return cached

    gw = max(8, w // pixel_step)
    gh = max(8, h // pixel_step)
    a_img = Image.new("L", (gw, gh), 0)
    ap = a_img.load()
    max_a = 92 if is_dark else 80
    if kind == "dialog":
        max_a = 62 if is_dark else 58

    for y in range(gh):
        ny = y / max(1, gh - 1)
        row = _BAYER_4X4[y & 3]
        for x in range(gw):
            nx = x / max(1, gw - 1)
            # Bayer-градиент только в углах и тонкой полосой по самому краю — центр идеально чистый!
            if kind == "pill":
                d_left = max(0.0, 1.0 - nx / 0.13) * 0.45
                d_right = 0.0
                dens = d_left
            else:
                d_bot = max(0.0, (ny - 0.86) / 0.14) * 0.36
                d_br = max(0.0, 1.0 - math.hypot((1.0 - nx) * 2.3, (1.0 - ny) * 2.3)) * 0.56
                d_bl = max(0.0, 1.0 - math.hypot(nx * 3.0, (1.0 - ny) * 3.2)) * 0.38
                d_tl = max(0.0, 1.0 - math.hypot(nx * 4.0, ny * 4.8)) * 0.34
                dens = min(0.70, max(d_bot, d_br, d_bl, d_tl))
            if dens > (row[x & 3] + 0.5) / 16.0:
                ap[x, y] = max_a

    crisp_a = a_img.resize((w, h), Image.Resampling.NEAREST)
    rgb = 245 if is_dark else 8
    ch = Image.new("L", (w, h), rgb)
    rgba = Image.merge("RGBA", (ch, ch, ch, crisp_a))
    return _cache_put(key, _pil_rgba_to_pixmap(rgba))


# ------------------------------------------------------------------ Live 1-Bit Pixel Particles & Orb Animation


@dataclass
class _PixelBit:
    x: float
    y: float
    vy: float
    vx: float
    life: float
    max_life: float
    size: int      # 2 или 3 px (строго квадратные пиксели)
    cross: bool    # редкий 1-bit пиксельный крестик '+'
    alpha: int


class BackdropAnimator:
    """Живая 1-bit пиксельная анимация: левитирующая сфера + поднимающиеся от рук пиксели + Bayer-мерцание."""

    def __init__(self, *, count: int = 58, seed: int = 1984):
        self._rng = random.Random(seed)
        self._count = count
        self.t = 0.0
        self._w = 604
        self._h = 556
        self._bits: list[_PixelBit] = []
        self._init_bits()

    def _spawn(self, *, random_life: bool = False) -> _PixelBit:
        w, h = max(60, self._w), max(40, self._h)
        if h > 100:
            # 72% пикселей поднимаются от рук статуи (справа) вверх к сфере, 28% — по периметру
            if self._rng.random() < 0.72:
                x = self._rng.uniform(w * 0.56, w * 0.94)
                y = self._rng.uniform(h * 0.42, h * 0.98)
            else:
                x = self._rng.uniform(8.0, w - 8.0)
                y = self._rng.uniform(h * 0.74, h * 0.99)
        else:
            x = self._rng.uniform(8.0, w - 8.0)
            y = self._rng.uniform(6.0, h - 4.0)
        ml = self._rng.uniform(2.4, 5.8)
        life = self._rng.uniform(0.0, ml) if random_life else 0.0
        return _PixelBit(
            x=x,
            y=y,
            vy=-self._rng.uniform(12.0, 32.0),
            vx=self._rng.uniform(-4.5, 4.5),
            life=life,
            max_life=ml,
            size=2 if self._rng.random() < 0.78 else 3,
            cross=(self._rng.random() < 0.14),
            alpha=self._rng.randint(75, 200),
        )

    def _init_bits(self) -> None:
        self._bits = [self._spawn(random_life=True) for _ in range(self._count)]

    def resize(self, w: int, h: int) -> None:
        if abs(w - self._w) > 64 or abs(h - self._h) > 64:
            self._w, self._h = max(60, w), max(40, h)
            self._init_bits()

    def step(self, dt: float, *, working: bool = False) -> None:
        dt = max(0.008, min(0.10, float(dt)))
        boost = 2.4 if working else 1.0
        self.t += dt * boost
        w, h = max(60, self._w), max(40, self._h)
        for i, b in enumerate(self._bits):
            b.y += b.vy * dt * boost
            b.x += (b.vx + math.sin(self.t * 1.8 + i) * 3.0) * dt
            b.life += dt
            if b.life >= b.max_life or b.y < 4 or b.x < 2 or b.x > w - 4:
                self._bits[i] = self._spawn(random_life=False)

    def paint(
        self,
        p: QtGui.QPainter,
        w: int,
        h: int,
        *,
        theme_name: str,
        kind: str = "panel",
        radius: float = 2.0,
        working: bool = False,
        pill_cam_gap: tuple[int, int] | None = None,
    ) -> None:
        """Отрисовать 1-bit пиксельный ЧБ-кадр: статуя + левитирующая сфера + Bayer-углы + живые пиксели."""
        self.resize(w, h)
        is_dark = str(theme_name).lower() != "light"
        t = self.t

        p.save()
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)
        clip = QtGui.QPainterPath()
        clip.addRoundedRect(QtCore.QRectF(1.0, 1.0, max(1.0, w - 2.0), max(1.0, h - 2.0)), radius, radius)
        p.setClipPath(clip)

        # 1. Глубокая чистая ЧБ основа (#040404 / #FAFAFA)
        p.fillRect(0, 0, w, h, QtGui.QColor(4, 4, 4, 248) if is_dark else QtGui.QColor(250, 250, 250, 248))

        # 2. Bayer 4x4 пиксельная сетка по углам и нижней кромке (квантуем размер кратно 24px -> 0 лагов при ресайзе!)
        qb_w = max(48, ((w + 23) // 24) * 24)
        qb_h = max(32, ((h + 23) // 24) * 24)
        bayer_pm = _get_bayer_edge_dither(qb_w, qb_h, is_dark=is_dark, kind=kind, pixel_step=2)
        p.drawPixmap(QtCore.QRect(0, 0, w, h), bayer_pm)

        # 3. Главные художественные 1-bit объекты:
        #    (а) Статуя с тянущимися руками + левитирующая сфера снизу-справа
        #    (б) Камера наблюдения на правой стенке сверху, смотрящая вниз-влево (точно в той же Bayer 1-bit пикселизации!)
        masks = _load_source_masks()
        cctv_src = _load_cctv_source()
        ink_rgb = (248, 248, 248) if is_dark else (8, 8, 8)
        if masks is not None:
            statue_mask, orb_mask = masks
            if kind in ("panel", "dialog"):
                # Квантуем высоту спрайта кратно 16px, чтобы ресайз окна не пересобирал пиксельную матрицу на каждый 1px
                statue_h = max(128, (int(h * (0.50 if kind == "panel" else 0.54)) // 16) * 16)
                orb_h = max(36, (int(statue_h * 0.21) // 8) * 8)
                st_alpha = 205 if is_dark else 165
                if kind == "dialog":
                    st_alpha = 128 if is_dark else 104

                st_pm = _build_1bit_sprite(
                    statue_mask, statue_h, is_dark=is_dark, pixel_step=2, alpha=st_alpha, cache_tag="statue"
                )
                orb_pm = _build_1bit_sprite(
                    orb_mask, orb_h, is_dark=is_dark, pixel_step=2, alpha=min(245, st_alpha + 40), cache_tag="orb"
                )

                # Статуя стоит в правом нижнем секторе (cx ≈ 81%), руки тянутся прямо к сфере в свободной зоне
                cx = int(w * (0.81 if kind == "panel" else 0.78))
                st_x = ((cx - st_pm.width() // 2) // 2) * 2
                st_bob = int(round(math.sin(t * 0.85) * 1.0)) * 2
                st_y = ((h - st_pm.height() + 4 + st_bob) // 2) * 2
                p.drawPixmap(st_x, st_y, st_pm)

                # Левитирующая сфера прямо над тянущимися руками (в открытом окне между камерой и статуей!)
                orb_amp = 4.5 if working else 2.5
                orb_speed = 2.6 if working else 1.35
                orb_dy = int(round(math.sin(t * orb_speed) * orb_amp)) * 2
                orb_x = ((cx - orb_pm.width() // 2 + 2) // 2) * 2
                orb_y = ((st_y - orb_pm.height() - int(statue_h * 0.065) + orb_dy) // 2) * 2
                orb_y = max(196 if kind == "panel" else 130, orb_y)
                p.drawPixmap(orb_x, orb_y, orb_pm)

                # Живое 1-bit пиксельное кольцо-импульс вокруг сферы
                ocx = orb_x + orb_pm.width() // 2
                ocy = orb_y + orb_pm.height() // 2
                ring_base = orb_pm.width() * 0.62
                pulse_r = ring_base + (math.sin(t * (3.2 if working else 1.6)) * 4.5 + (4.0 if working else 0.0))
                dots = 18 if working else 14
                for d_i in range(dots):
                    ang = (d_i / dots) * math.tau + t * (1.2 if working else 0.35)
                    if ((d_i + int(t * 5)) % 3) == 0 and not working:
                        continue
                    px = (int(ocx + math.cos(ang) * pulse_r) // 2) * 2
                    py = (int(ocy + math.sin(ang) * pulse_r) // 2) * 2
                    pa = 190 if working else 125
                    p.fillRect(px, py, 2, 2, QtGui.QColor(*ink_rgb, pa))
            else:
                # В компактной верхней капсуле (48px) сферу не лепим вплотную к тексту — в свободном просвете живёт 1-bit камера
                pass

        # (б) 1-bit Bayer камера наблюдения:
        #     - в большом окне и настройках — новая детализированная камера (с контрастным серым центром и разбавленным Bayer)
        #     - в свёрнутой 48px плашке — прошлая чёткая силуэтная мини-камера
        if kind in ("panel", "dialog"):
            if cctv_src is not None:
                cam_w = max(72, (int(w * (0.175 if kind == "panel" else 0.165)) // 12) * 12)
                cam_alpha = (232 if is_dark else 210) if kind == "panel" else (175 if is_dark else 155)
                cam_pm = _build_cctv_1bit_sprite(cctv_src, cam_w, is_dark=is_dark, pixel_step=2, alpha=cam_alpha)
                cam_x = ((w - cam_pm.width() - 6) // 2) * 2
                cam_y = ((104 if kind == "panel" else 52) // 2) * 2
                p.drawPixmap(cam_x, cam_y, cam_pm)

                # Мигающий 1-bit REC пиксель прямо в объективе камеры (ускоряется при решении)
                blink_hz = 6.0 if working else 1.8
                if int(t * blink_hz) % 2 == 0:
                    lx = ((cam_x + int(cam_pm.width() * 0.24)) // 2) * 2
                    ly = ((cam_y + int(cam_pm.height() * 0.42)) // 2) * 2
                    led_col = QtGui.QColor(6, 6, 6, 245) if is_dark else QtGui.QColor(252, 252, 252, 245)
                    p.fillRect(lx, ly, 4, 4, led_col)

                # При активном решении — пиксельный конус сканирования из объектива вниз-влево
                if working:
                    lx0 = cam_x + int(cam_pm.width() * 0.18)
                    ly0 = cam_y + int(cam_pm.height() * 0.44)
                    for step_i in range(1, 14):
                        dist = step_i * 10
                        spread = step_i * 4
                        for k in (-1, 0, 1):
                            if ((step_i + k + int(t * 9)) % 2) != 0:
                                continue
                            sx = ((lx0 - dist + k * spread // 2) // 2) * 2
                            sy = ((ly0 + int(dist * 0.55) + k * spread) // 2) * 2
                            p.fillRect(sx, sy, 2, 2, QtGui.QColor(*ink_rgb, max(30, 165 - step_i * 10)))
        else:
            mini_src = _load_cctv_mini_source()
            if mini_src is not None:
                if pill_cam_gap is not None:
                    gap_l, gap_r = int(pill_cam_gap[0]), int(pill_cam_gap[1])
                    gap_w = gap_r - gap_l
                else:
                    gap_l, gap_r = int(w * 0.145), int(w * 0.225)
                    gap_w = gap_r - gap_l
                if gap_w >= 24:
                    cam_w = min(32, max(22, ((gap_w - 8) // 2) * 2))
                    cam_pm = _build_cctv_mini_sprite(
                        mini_src, cam_w, is_dark=is_dark, pixel_step=2, alpha=(190 if is_dark else 170)
                    )
                    cx_p = ((gap_l + max(0, (gap_w - cam_pm.width()) // 2)) // 2) * 2
                    # Гарантируем, что камера никогда не залезет правее gap_r - 2 (под кнопку Fast)
                    cx_p = min(cx_p, ((gap_r - cam_pm.width() - 2) // 2) * 2)
                    cx_p = max(cx_p, ((gap_l + 2) // 2) * 2)
                    cy_p = ((h - cam_pm.height()) // 2 // 2) * 2
                    p.drawPixmap(cx_p, cy_p, cam_pm)
                    if int(t * (6.0 if working else 1.8)) % 2 == 0:
                        p.fillRect(cx_p + 4, cy_p + int(cam_pm.height() * 0.56), 2, 2, QtGui.QColor(*ink_rgb, 235))

        # 4. Живые поднимающиеся 1-bit квадратные пиксели (от рук к сфере + по краям)
        for b in self._bits:
            prog = max(0.0, min(1.0, b.life / max(0.1, b.max_life)))
            # Дискретное пиксельное мерцание (1-bit flicker)
            flicker = 1.0 if (int(t * 6 + b.x) & 3) != 0 else 0.45
            fade = math.sin(prog * math.pi) * flicker
            a = int(b.alpha * fade * (0.85 if kind != "dialog" else 0.55))
            if a < 18:
                continue
            bx = (int(b.x) // 2) * 2
            by = (int(b.y) // 2) * 2
            col = QtGui.QColor(*ink_rgb, a)
            if b.cross:
                # 1-bit пиксельный крестик '+' (6x6 на 2px сетке)
                p.fillRect(bx, by - 2, 2, 6, col)
                p.fillRect(bx - 2, by, 6, 2, col)
            else:
                p.fillRect(bx, by, b.size, b.size, col)

        # 5. Деликатная маска читаемости только в левой/центральной колонке текста (правый арт со статуей и сферой сияет чётко!)
        if kind == "panel":
            scrim = QtGui.QLinearGradient(0, 0, w, 0)
            if is_dark:
                scrim.setColorAt(0.0, QtGui.QColor(4, 4, 4, 155))
                scrim.setColorAt(0.54, QtGui.QColor(4, 4, 4, 132))
                scrim.setColorAt(0.78, QtGui.QColor(4, 4, 4, 58))
                scrim.setColorAt(1.0, QtGui.QColor(4, 4, 4, 18))
            else:
                scrim.setColorAt(0.0, QtGui.QColor(250, 250, 250, 175))
                scrim.setColorAt(0.54, QtGui.QColor(250, 250, 250, 152))
                scrim.setColorAt(0.78, QtGui.QColor(250, 250, 250, 72))
                scrim.setColorAt(1.0, QtGui.QColor(250, 250, 250, 22))
            p.fillRect(QtCore.QRectF(0, 48, w, max(1, h - 48)), scrim)
        elif kind == "dialog":
            overlay = QtGui.QColor(4, 4, 4, 72) if is_dark else QtGui.QColor(250, 250, 250, 96)
            p.fillRect(QtCore.QRectF(0, 0, w, h), overlay)

        # 6. Чёткие пиксельные уголки 2x2 по углам окна (вместо тонких линий)
        _paint_pixel_corners(p, w, h, QtGui.QColor(*ink_rgb, 125 if is_dark else 160))
        p.restore()


def _paint_pixel_corners(p: QtGui.QPainter, w: int, h: int, color: QtGui.QColor) -> None:
    """1-bit пиксельные L-маркеры по углам (2px шаг)."""
    if w < 60 or h < 30:
        return
    m = 6
    # Верхний левый + нижний правый 2px пиксельные уголки
    p.fillRect(m, m, 6, 2, color)
    p.fillRect(m, m, 2, 6, color)
    p.fillRect(w - m - 6, h - m - 2, 6, 2, color)
    p.fillRect(w - m - 2, h - m - 6, 2, 6, color)


def draw_hud_reticle(
    p: QtGui.QPainter,
    rect: QtCore.QRectF,
    pos_ratio: float,
    palette: ThemePalette,
    *,
    active: bool = False,
) -> None:
    """Пиксельный 1-bit индикатор [ · ■ · ] из квадратных блоков (шаг 2px)."""
    p.save()
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
    rx, ry = int(rect.left()), int(rect.top())
    rw, rh = max(12, int(rect.width())), max(4, int(rect.height()))
    ink = QtGui.QColor(palette.hud_ink if active else palette.hud_subtle)
    # Пиксельная пунктирная шкала вместо сплошной линии
    dot_col = QtGui.QColor(ink)
    dot_col.setAlpha(120 if active else 85)
    for x in range(rx, rx + rw - 1, 4):
        p.fillRect(x, ry + rh // 2, 2, 2, dot_col)

    # Движущийся квадратный пиксельный бегунок
    ratio = max(0.0, min(1.0, float(pos_ratio)))
    knob_w = 6
    kx = rx + (int(round((rw - knob_w) * ratio)) // 2) * 2
    knob_col = QtGui.QColor(palette.accent if active else palette.hud_ink)
    p.fillRect(kx, ry, knob_w, rh, knob_col)
    p.restore()


def draw_brand_mark(p: QtGui.QPainter, rect: QtCore.QRectF, palette: ThemePalette, *, working: bool = False) -> None:
    """1-bit пиксельный значок затмения / сферы (8x8 матрица пикселей — прямая отсылка к реф #2)."""
    p.save()
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
    x0, y0 = int(rect.left()), int(rect.top())
    sz = max(16, int(min(rect.width(), rect.height())))
    cell = max(2, sz // 8)
    # 8x8 1-bit пиксельная матрица парящей сферы с полумесяцем-бликом (как орб на картинке #2)
    grid = (
        "00111100",
        "01111110",
        "11100111",
        "11000011",
        "10000001",
        "10000001",
        "01000010",
        "00101000",
    )
    bg = QtGui.QColor(palette.accent)
    fg = QtGui.QColor(palette.accent_fg)
    p.fillRect(x0, y0, cell * 8, cell * 8, bg)
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            if ch == "1":
                if working and ((r + c) & 1) == 0:
                    continue
                p.fillRect(x0 + c * cell, y0 + r * cell, cell, cell, fg)
    p.restore()
