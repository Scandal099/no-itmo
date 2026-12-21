"""Предварительная выпечка (pre-bake) всех H3+ Rim-Lit 8x8 Engraving спрайтов и иконки установщика.

Запуск:
    python v4/installer/bake_sprites.py

Создаёт `v4/installer/baked/` с готовыми RGBA PNG для обеих тем (dark / light) + `metrics.json`,
а также мультиразмерную Windows-иконку `v4/installer/assets/no_itmo_setup.ico`.
Благодаря этому финальный `NO_ITMO_v5_Setup.exe` запускается мгновенно и НЕ тянет Pillow/ImageFilter в рантайм!
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

INSTALLER_DIR = Path(__file__).resolve().parent
ASSETS_DIR = INSTALLER_DIR / "assets"
BAKED_DIR = INSTALLER_DIR / "baked"
METRICS_PATH = ASSETS_DIR / "metrics.json"
AVATAR_PATH = INSTALLER_DIR.parent / "assets" / "avatars" / "avatar_bot.png"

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
    rim_soft = (
        np.asarray(
            Image.fromarray((rim_raw * 255).astype(np.uint8), "L").filter(ImageFilter.GaussianBlur(radius=2.8)),
            dtype=np.float32,
        )
        / 255.0
    )
    depth = _distance_inside(mask)
    return np.clip(rim_soft * 1.48 + (1.0 - depth) * 0.56 + 0.15, 0.0, 1.0) * m_f


def _bake_one(
    src: Image.Image,
    name: str,
    *,
    target_w: int | None = None,
    target_h: int | None = None,
    is_dark: bool,
    alpha: int,
    rim_lit: bool,
) -> Image.Image:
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

    im = src.resize((tw, th), Image.Resampling.LANCZOS)
    arr = np.asarray(im, dtype=np.float32)
    shade = arr[..., 0] / 255.0
    alp = arr[..., 3] / 255.0
    ink = 246 if is_dark else 10
    bg = 5 if is_dark else 249
    out = np.zeros((th, tw, 4), dtype=np.uint8)

    if name in ("bullet_rifle", "bullet_pistol"):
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
        mask = alp > 0.22
        lit = shade >= 0.47
        v = np.where(lit, ink, bg).astype(np.uint8)
        out[..., :3] = v[..., None]
        out[..., 3] = np.where(mask, int(alpha), 0).astype(np.uint8)
    else:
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

    return Image.fromarray(out, "RGBA")


def bake_all() -> None:
    BAKED_DIR.mkdir(parents=True, exist_ok=True)
    metrics = json.loads(METRICS_PATH.read_text(encoding="utf-8"))

    # Точные размеры под фиксированное окно установщика 740x474 (высота сцены ~302px)
    specs: list[tuple[str, str, dict]] = [
        ("woman_recline", "woman_recline", dict(target_w=224, alpha=245, rim_lit=True)),
        ("ak_stencil", "ak_stencil", dict(target_w=256, alpha=248, rim_lit=True)),
        ("woman_kneel", "woman_kneel", dict(target_h=252, alpha=246, rim_lit=True)),
        ("bullet_rifle", "bullet_rifle", dict(target_w=34, target_h=7, alpha=255, rim_lit=False)),
        ("bullet_pistol", "bullet_pistol", dict(target_w=17, target_h=6, alpha=255, rim_lit=False)),
        ("stars_noir", "stars_strip", dict(target_h=288, alpha=145, rim_lit=False)),
        ("stars_zine", "stars_strip", dict(target_h=288, alpha=200, rim_lit=False)),
        ("ak_scribble", "ak_scribble", dict(target_w=248, alpha=38, rim_lit=False)),
        ("parental_stamp", "parental_stamp", dict(target_w=120, alpha=235, rim_lit=False)),
        ("kitten", "kitten", dict(target_h=78, alpha=236, rim_lit=False)),
        ("hamster", "hamster", dict(target_h=68, alpha=232, rim_lit=False)),
    ]

    baked_metrics: dict[str, dict] = {}
    for out_key, src_name, kw in specs:
        src = Image.open(ASSETS_DIR / f"{src_name}.png").convert("RGBA")
        for th_name, is_dark in (("dark", True), ("light", False)):
            im = _bake_one(src, src_name, is_dark=is_dark, **kw)
            im.save(BAKED_DIR / f"{out_key}_{th_name}.png", optimize=True)
            if is_dark:
                meta = dict(metrics.get(src_name, {}))
                meta["baked_w"] = im.width
                meta["baked_h"] = im.height
                baked_metrics[out_key] = meta

    (BAKED_DIR / "metrics.json").write_text(json.dumps(baked_metrics, indent=2), encoding="utf-8")

    # Мультиразмерная Windows .ico иконка установщика из 1-bit камеры NO ITMO
    if AVATAR_PATH.is_file():
        ico_src = Image.open(AVATAR_PATH).convert("RGBA")
        ico_path = ASSETS_DIR / "no_itmo_setup.ico"
        ico_src.save(
            ico_path,
            format="ICO",
            sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
        )
        print("ICO:", ico_path)

    total_kb = sum(p.stat().st_size for p in BAKED_DIR.glob("*.png")) / 1024.0
    print(f"BAKED {len(specs) * 2} sprites into {BAKED_DIR} ({total_kb:.1f} KB total)")


if __name__ == "__main__":
    bake_all()
