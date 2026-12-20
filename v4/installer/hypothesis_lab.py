"""Визуальная лаборатория гипотез (Раунд 2): тест Светлой темы + стройных пуль (32x7 / 16x6) + 4 полные баллистические сцены.

Позволяет глазами сравнить не только отдельные спрайты, но и реальную композицию
«Стрелок + стройная пуля + след + вспышка + типографика» в масштабе окна установщика.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
OUT_DIR = Path(__file__).resolve().parent / "lab_out"
OUT_DIR.mkdir(parents=True, exist_ok=True)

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


def _load(name: str) -> Image.Image:
    return Image.open(ASSETS_DIR / f"{name}.png").convert("RGBA")


def _resize_keep(im: Image.Image, *, w: int | None = None, h: int | None = None) -> Image.Image:
    sw, sh = im.size
    if w and h:
        tw, th = w, h
    elif w:
        tw, th = w, max(4, int(round(w * sh / max(1, sw))))
    else:
        th = h or sh
        tw = max(4, int(round(th * sw / max(1, sh))))
    return im.resize((tw, th), Image.Resampling.LANCZOS)


def _atkinson_1bit(gray01: np.ndarray) -> np.ndarray:
    h, w = gray01.shape
    buf = gray01.astype(np.float32).copy()
    out = np.zeros((h, w), dtype=np.uint8)
    for y in range(h):
        for x in range(w):
            old = buf[y, x]
            new = 1.0 if old >= 0.5 else 0.0
            out[y, x] = 255 if new > 0.5 else 0
            err = (old - new) * 0.125
            if x + 1 < w:
                buf[y, x + 1] += err
            if x + 2 < w:
                buf[y, x + 2] += err
            if y + 1 < h:
                if x > 0:
                    buf[y + 1, x - 1] += err
                buf[y + 1, x] += err
                if x + 1 < w:
                    buf[y + 1, x + 1] += err
            if y + 2 < h:
                buf[y + 2, x] += err
    return out


def _distance_inside(mask: np.ndarray) -> np.ndarray:
    img = Image.fromarray((mask.astype(np.uint8) * 255), "L")
    b1 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=2.2)), dtype=np.float32) / 255.0
    b2 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=6.5)), dtype=np.float32) / 255.0
    b3 = np.asarray(img.filter(ImageFilter.GaussianBlur(radius=14.0)), dtype=np.float32) / 255.0
    return (0.45 * b1 + 0.35 * b2 + 0.20 * b3) * mask


def _rim_field(mask: np.ndarray, light_dx: float = -0.55, light_dy: float = -0.85) -> np.ndarray:
    sy = max(1, int(round(abs(light_dy) * 3.5)))
    sx = max(1, int(round(abs(light_dx) * 3.5)))
    m_f = mask.astype(np.float32)
    shifted = np.zeros_like(m_f)
    shifted[sy:, sx:] = m_f[:-sy, :-sx]
    rim_raw = np.clip(m_f - shifted, 0.0, 1.0)
    rim_soft = np.asarray(
        Image.fromarray((rim_raw * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(radius=2.8)),
        dtype=np.float32,
    ) / 255.0
    depth = _distance_inside(mask)
    return np.clip(rim_soft * 1.45 + (1.0 - depth) * 0.58 + 0.16, 0.0, 1.0) * m_f


def render_sprite(im: Image.Image, name: str, mode: str, *, is_dark: bool = True) -> Image.Image:
    w, h = im.size
    arr = np.asarray(im, dtype=np.float32)
    shade = arr[..., 0] / 255.0
    alp = arr[..., 3] / 255.0
    ink = 246 if is_dark else 10
    bg = 5 if is_dark else 249
    is_bullet = name.startswith("bullet_")

    if is_bullet:
        # Ультра-стройные бритвенные металлические пули (1px точность — никакого «жирного» вида!)
        mask = alp > 0.22
        b = _BAYER_4X4[np.arange(h)[:, None] & 3, np.arange(w)[None, :] & 3] + 0.5 / 16.0
        # Хромированный блик вдоль верхней трети корпуса + чёткий контур
        ny = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        spec = np.exp(-((ny - 0.30) / 0.22) ** 2) * 0.45
        val = np.clip(shade * 0.72 + spec, 0.0, 1.0)
        if mode in ("H3_RIMLIT", "H3_HYBRID"):
            lit = val >= (b * 0.38 + 0.28)
        else:
            lit = val >= 0.42
        # Всегда сохраняем чёткий верхний/нижний микро-контур острия
        up = np.pad(mask[:-1, :], ((1, 0), (0, 0)), constant_values=False)
        dn = np.pad(mask[1:, :], ((0, 1), (0, 0)), constant_values=False)
        rt = np.pad(mask[:, 1:], ((0, 0), (0, 1)), constant_values=False)
        edge = mask & (~(up & dn & rt))
        lit = lit | edge
        out = np.zeros((h, w, 4), dtype=np.uint8)
        v = np.where(lit, ink, bg).astype(np.uint8)
        out[..., :3] = v[..., None]
        out[..., 3] = np.where(mask, 255, 0)
        return Image.fromarray(out, "RGBA")

    if mode == "H1_STIPPLE":
        eff = alp * shade
        ny = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        nx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        is_flat = float(np.mean((eff > 0.2) & (eff < 0.85))) < 0.07
        lit_map = (np.clip(0.92 - 0.28 * ny - 0.12 * nx, 0.42, 0.96) * eff) if is_flat else np.clip(eff * 1.04, 0.0, 0.96)
        bits = _atkinson_1bit(lit_map)
        out = np.zeros((h, w, 4), dtype=np.uint8)
        out[..., :3] = ink
        out[..., 3] = np.where((eff > 0.08) & (bits > 127), 240, 0)
        return Image.fromarray(out, "RGBA")

    if mode == "H3_RIMLIT":
        b = _BAYER_4X4[np.arange(h)[:, None] & 3, np.arange(w)[None, :] & 3] + 0.5 / 16.0
        eff = alp * shade
        is_flat = float(np.mean((eff > 0.2) & (eff < 0.85))) < 0.07
        if is_flat:
            rim = _rim_field(eff > 0.22)
            val = np.clip(rim * 0.96, 0.0, 1.0)
        else:
            rim = _rim_field(eff > 0.16)
            val = np.clip(eff * 0.72 + rim * 0.44, 0.0, 1.0) * (eff > 0.08)
        on = val >= (b * 0.80 + 0.08)
        out = np.zeros((h, w, 4), dtype=np.uint8)
        out[..., :3] = ink
        out[..., 3] = np.where(on, 244, 0)
        return Image.fromarray(out, "RGBA")

    if mode == "H3_HYBRID":
        # Скульптурный рим-лайт (H3) на 1px Bayer 8x8 — ещё более гладкий градиент как гравюра/статуя!
        b = _BAYER_8X8[np.arange(h)[:, None] & 7, np.arange(w)[None, :] & 7] + 0.5 / 64.0
        eff = alp * shade
        is_flat = float(np.mean((eff > 0.2) & (eff < 0.85))) < 0.07
        if is_flat:
            rim = _rim_field(eff > 0.22)
            val = np.clip(rim * 0.98, 0.0, 1.0)
        else:
            rim = _rim_field(eff > 0.16)
            val = np.clip(eff * 0.78 + rim * 0.36, 0.0, 1.0) * (eff > 0.08)
        on = val >= (b * 0.82 + 0.07)
        out = np.zeros((h, w, 4), dtype=np.uint8)
        out[..., :3] = ink
        out[..., 3] = np.where(on, 245, 0)
        return Image.fromarray(out, "RGBA")

    # H2_INK_HYB
    b = _BAYER_4X4[np.arange(h)[:, None] & 3, np.arange(w)[None, :] & 3] + 0.5 / 16.0
    eff = alp * shade
    ny = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    fade = np.where(ny > 0.84, 1.0 - (ny - 0.84) / 0.16 * 0.55, 1.0)
    on = (eff * fade) >= (b * 0.68 + 0.12)
    out = np.zeros((h, w, 4), dtype=np.uint8)
    out[..., :3] = ink
    out[..., 3] = np.where(on, 242, 0)
    return Image.fromarray(out, "RGBA")


def draw_organic_vapor_trail(
    canvas: Image.Image,
    x0: int,
    x1: int,
    cy: int,
    *,
    is_dark: bool,
    heavy: bool = False,
    style: str = "plume",
) -> None:
    """Рендер реалистичного 1-bit шлейфа за пулей (дымовой шлейф / сверхзвуковые волны / кинетические штрихи)."""
    span = max(8, x1 - x0)
    h_max = 18 if heavy else 12
    w_img, h_img = canvas.size
    arr = np.asarray(canvas, dtype=np.uint8).copy()
    ink = 246 if is_dark else 10
    rng = np.random.default_rng(42)

    for x in range(max(0, x0), min(w_img, x1)):
        frac = (x - x0) / float(span)  # 0 у дула -> 1 у хвоста пули
        # У дула дым уже слегка рассеялся (шире и прозрачнее), у самой пули — узкий, плотный, горячий!
        wave = math.sin(x * 0.055) * (2.6 * (1.0 - frac)) + math.cos(x * 0.13) * (1.1 * (1.0 - frac))
        radius = (2.2 if heavy else 1.4) + (1.0 - frac) ** 1.15 * (h_max - 2.0)

        for dy in range(-int(radius) - 3, int(radius) + 4):
            y = cy + dy
            if not (0 <= y < h_img):
                continue
            d_core = abs(dy - wave)
            # Горячее ядро (1px для 9mm, 2px для 7.62) — яркое у пули, тает ближе к дулу
            core_r = 1.05 if heavy else 0.55
            if abs(dy) <= core_r and frac > 0.18:
                if frac > 0.50 or ((x + y) & 1) == 0:
                    arr[y, x] = (ink, ink, ink)
                    continue

            if style == "plume":
                # Органический завихряющийся пороховой дым (1px Bayer + тонкий стохастический шум)
                norm = d_core / max(1.0, radius)
                if norm > 1.0:
                    continue
                swirl = 0.5 + 0.5 * math.sin(x * 0.09 + dy * 0.35)
                dens = ((1.0 - norm) ** 1.45) * (0.18 + 0.54 * frac) * (0.65 + 0.35 * swirl)
                b = _BAYER_4X4[y & 3, x & 3] + 0.04
                if dens > b and rng.random() < 0.85:
                    # Плавное альфа-смешивание на тонком шлейфе для глубины
                    alpha = min(0.88, 0.28 + 0.60 * frac * (1.0 - norm))
                    old = arr[y, x, 0]
                    nv = int(old * (1.0 - alpha) + ink * alpha)
                    arr[y, x] = (nv, nv, nv)
            elif style == "mach":
                # Сверхзвуковой след 7.62: тугая турбулентная струя + периодические косые V-кольца давления!
                norm = d_core / max(1.0, radius * 0.82)
                if norm <= 1.0:
                    dens = ((1.0 - norm) ** 1.3) * (0.20 + 0.58 * frac)
                    if dens > _BAYER_8X8[y & 7, x & 7] + 0.03:
                        alpha = min(0.92, 0.30 + 0.62 * frac * (1.0 - norm))
                        nv = int(arr[y, x, 0] * (1.0 - alpha) + ink * alpha)
                        arr[y, x] = (nv, nv, nv)
                # V-волны Маха прямо за остриём пули
                dist_from_bullet = x1 - x
                if 0 <= dist_from_bullet < 46:
                    for ring_off in (0, 14):
                        d_r = dist_from_bullet - ring_off
                        if 0 <= d_r < 32:
                            target_dy = int(round(3.0 + d_r * 0.48))
                            if abs(abs(dy) - target_dy) == 0 and ((x + y) & 1) == 0:
                                alpha = max(0.15, (1.0 - d_r / 32.0) * (0.72 if ring_off == 0 else 0.40))
                                nv = int(arr[y, x, 0] * (1.0 - alpha) + ink * alpha)
                                arr[y, x] = (nv, nv, nv)
            else:
                # Тонкие скоростные штрихи (Zine / Manga speed-lines)
                if abs(dy) in (4, 8) and ((x // 8) + abs(dy)) % 3 == 0 and frac > 0.15:
                    alpha = 0.25 + 0.55 * frac
                    nv = int(arr[y, x, 0] * (1.0 - alpha) + ink * alpha)
                    arr[y, x] = (nv, nv, nv)

    canvas.paste(Image.fromarray(arr, "RGB"))


def build_light_and_scenes() -> None:
    # 1. Тест стройных пуль и светлой темы (H1 / H2 / H3 / H3_HYBRID)
    modes = [
        ("H1_STIPPLE", "H1: 1px Atkinson Stipple"),
        ("H2_INK_HYB", "H2: Editorial Ink + Bayer"),
        ("H3_RIMLIT", "H3: Rim-Lit 4x4 (Statue DNA)"),
        ("H3_HYBRID", "H3+: Rim-Lit 8x8 Engraving"),
    ]
    specs = [
        ("woman_recline", dict(w=195)),
        ("woman_kneel", dict(h=172)),
        ("ak_stencil", dict(w=230)),
        ("bullet_rifle", dict(w=32, h=7)),   # СТРОЙНАЯ 7.62 (32x7 — пропорциональна стволу АК!)
        ("bullet_pistol", dict(w=16, h=6)),  # СТРОЙНАЯ 9mm (16x6 — пропорциональна пистолету!)
        ("kitten", dict(h=76)),
    ]
    src_resized = [(n, _resize_keep(_load(n), **kw)) for n, kw in specs]
    col_ws = [215, 155, 250, 86, 70, 96]
    row_h = 192
    label_w = 215
    sheet = Image.new("RGB", (label_w + sum(col_ws) + 20, 38 + len(modes) * row_h), (249, 249, 249))
    draw = ImageDraw.Draw(sheet)
    cx = label_w
    for (n, im), cw in zip(src_resized, col_ws):
        draw.text((cx + 6, 10), f"{n} ({im.width}x{im.height})", fill=(60, 60, 60))
        cx += cw
    for r_idx, (m_code, m_lbl) in enumerate(modes):
        y0 = 38 + r_idx * row_h
        draw.line([(0, y0), (sheet.width, y0)], fill=(215, 215, 215), width=1)
        draw.text((12, y0 + 14), m_lbl, fill=(10, 10, 10))
        cx = label_w
        for (n, im), cw in zip(src_resized, col_ws):
            sp = render_sprite(im, n, m_code, is_dark=False)
            px = cx + (cw - sp.width) // 2
            py = y0 + (row_h - sp.height) // 2
            sheet.paste(sp, (px, py), sp)
            if n.startswith("bullet_"):
                mag = sp.resize((sp.width * 3, sp.height * 3), Image.Resampling.NEAREST)
                sheet.paste(mag, (cx + (cw - mag.width) // 2, py + sp.height + 24), mag)
            cx += cw
    p_light = OUT_DIR / "hypotheses_sprites_light.png"
    sheet.save(p_light)

    # 2. 4 реальных сцены (680x210 каждая) в одном сравнительном листе — видим стрелка + стройную пулю + след вместе!
    scenes_spec = [
        ("S1: H3 Rim-Lit + Noir 9mm (16x6) + Plume Smoke (DARK)", "H3_HYBRID", "noir", True, "plume"),
        ("S2: H3 Rim-Lit + Kalash 7.62 (32x7) + Mach Cone (DARK)", "H3_HYBRID", "kalash", True, "mach"),
        ("S3: H2 Editorial Ink + Noir 9mm (16x6) + Plume (DARK)", "H2_INK_HYB", "noir", True, "plume"),
        ("S4: H3 Rim-Lit + Kalash 7.62 (32x7) + Mach Cone (LIGHT)", "H3_HYBRID", "kalash", False, "mach"),
    ]
    sw, sh = 700, 224
    board = Image.new("RGB", (sw, sh * len(scenes_spec)), (14, 14, 14))
    for idx, (title, mode, var, is_dark, t_style) in enumerate(scenes_spec):
        bg_c = (5, 5, 5) if is_dark else (249, 249, 249)
        ink_c = (244, 244, 244) if is_dark else (12, 12, 12)
        dim_c = (70, 70, 70) if is_dark else (180, 180, 180)
        sc = Image.new("RGB", (sw, sh), bg_c)
        d = ImageDraw.Draw(sc)
        d.text((16, 10), title, fill=dim_c)

        if var == "noir":
            sh_src = _resize_keep(_load("woman_recline"), w=206)
            sp = render_sprite(sh_src, "woman_recline", mode, is_dark=is_dark)
            sx, sy = 20, sh - sp.height - 20
            mx = int(sx + sp.width * 0.84)
            my = int(sy + sp.height * 0.193)
            b_src = _resize_keep(_load("bullet_pistol"), w=16, h=6)
            b_sp = render_sprite(b_src, "bullet_pistol", mode, is_dark=is_dark)
            tx0, tx1 = mx + 6, sw - 46
            bx = int(tx0 + (tx1 - tx0) * 0.58)
            # Непройденная тонкая пунктирная траектория
            for x in range(bx + 12, tx1, 6):
                d.rectangle([x, my, x + 1, my], fill=dim_c)
            draw_organic_vapor_trail(sc, tx0, bx - b_sp.width // 2 + 2, my, is_dark=is_dark, heavy=False, style=t_style)
            sc.paste(sp, (sx, sy), sp)
            sc.paste(b_sp, (bx - b_sp.width // 2, my - b_sp.height // 2), b_sp)
        else:
            sh_src = _resize_keep(_load("ak_stencil"), w=246)
            sp = render_sprite(sh_src, "ak_stencil", mode, is_dark=is_dark)
            sx = 18
            my = int(sh * 0.50)
            sy = int(my - sp.height * 0.248)
            mx = int(sx + sp.width * 0.992)
            b_src = _resize_keep(_load("bullet_rifle"), w=32, h=7)
            b_sp = render_sprite(b_src, "bullet_rifle", mode, is_dark=is_dark)
            tx0, tx1 = mx + 6, sw - 34
            bx = int(tx0 + (tx1 - tx0) * 0.62)
            for x in range(bx + 18, tx1, 6):
                d.rectangle([x, my, x + 1, my], fill=dim_c)
            draw_organic_vapor_trail(sc, tx0, bx - b_sp.width // 2 + 2, my, is_dark=is_dark, heavy=True, style=t_style)
            sc.paste(sp, (sx, sy), sp)
            sc.paste(b_sp, (bx - b_sp.width // 2, my - b_sp.height // 2), b_sp)

        d.line([(0, sh - 1), (sw, sh - 1)], fill=(60, 60, 60))
        board.paste(sc, (0, idx * sh))

    p_scenes = OUT_DIR / "hypotheses_scenes_ab.png"
    board.save(p_scenes)
    print("SAVED:", p_light, p_scenes)


if __name__ == "__main__":
    build_light_and_scenes()
