"""Извлечение и 1-bit подготовка спрайтов для концептов установщика NO ITMO v4."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

UPLOAD_DIR = Path(r"C:\Users\Doklo\.gemini\antigravity\brain\3ced19a0-4a73-401c-81b3-0456ab620bd5\.user_uploaded")
OUT_DIR = Path(r"c:\Work\study\itmofucker2\v4\installer\assets")
OUT_DIR.mkdir(parents=True, exist_ok=True)


def _trim_ink_bbox(gray: Image.Image, thresh: int = 235, pad: int = 2) -> tuple[int, int, int, int]:
    arr = np.asarray(gray, dtype=np.uint8)
    ys, xs = np.where(arr < thresh)
    if xs.size == 0:
        return 0, 0, gray.width, gray.height
    x0 = max(0, int(xs.min()) - pad)
    y0 = max(0, int(ys.min()) - pad)
    x1 = min(gray.width, int(xs.max()) + 1 + pad)
    y1 = min(gray.height, int(ys.max()) + 1 + pad)
    return x0, y0, x1, y1


def _white_bg_to_alpha_mask(
    gray: Image.Image,
    *,
    bg_thresh: int = 225,
    preserve_interior: bool = False,
) -> Image.Image:
    """Конвертировать ч/б картинку на белом фоне в L+A маску (где тёмные пиксели = чернила)."""
    arr = np.asarray(gray.convert("L"), dtype=np.uint8)
    h, w = arr.shape
    if not preserve_interior:
        # Мягкий альфа-канал по темноте: чисто белый -> 0, чисто чёрный -> 255
        ink = np.clip((bg_thresh - arr.astype(np.float32)) / max(1.0, float(bg_thresh - 25)) * 255.0, 0, 255).astype(np.uint8)
        # Убираем едва заметный JPG-шум на фоне
        ink[arr >= bg_thresh] = 0
        out = np.zeros((h, w, 4), dtype=np.uint8)
        out[..., 0] = 255
        out[..., 1] = 255
        out[..., 2] = 255
        out[..., 3] = ink
        return Image.fromarray(out, "RGBA")

    # Flood-fill внешнего белого фона — внутренние белые блики (как на металле пули или корсете) сохраняем!
    ext = np.zeros((h, w), dtype=bool)
    stack: list[tuple[int, int]] = []
    for x in range(w):
        for y in (0, h - 1):
            if arr[y, x] >= bg_thresh and not ext[y, x]:
                ext[y, x] = True
                stack.append((x, y))
    for y in range(h):
        for x in (0, w - 1):
            if arr[y, x] >= bg_thresh and not ext[y, x]:
                ext[y, x] = True
                stack.append((x, y))
    while stack:
        cx, cy = stack.pop()
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < w and 0 <= ny < h and not ext[ny, nx] and arr[ny, nx] >= bg_thresh:
                ext[ny, nx] = True
                stack.append((nx, ny))

    # Храним исходную яркость в RGB (инвертированную: 255 = чернила, 60 = внутренний блик) и чёткую альфу
    out = np.zeros((h, w, 4), dtype=np.uint8)
    inside = ~ext
    # Инвертируем: тёмный контур -> яркий (255), внутренний блик -> приглушённый (55) для 1-bit дизеринга
    shade = np.clip(255 - arr.astype(np.int32), 45, 255).astype(np.uint8)
    out[..., 0] = shade
    out[..., 1] = shade
    out[..., 2] = shade
    out[..., 3] = np.where(inside, 255, 0).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def _find_rightmost_muzzle(rgba: Image.Image, *, y_min_frac: float = 0.0, y_max_frac: float = 0.65) -> tuple[float, float]:
    """Найти точные нормализованные координаты (0..1) дульного среза (самая правая точка в верхней зоне)."""
    arr = np.asarray(rgba, dtype=np.uint8)
    alpha = arr[..., 3]
    h, w = alpha.shape
    y0 = int(h * y_min_frac)
    y1 = max(y0 + 1, int(h * y_max_frac))
    sub = alpha[y0:y1, :]
    ys, xs = np.where(sub > 80)
    if xs.size == 0:
        return 1.0, 0.3
    max_x = int(xs.max())
    tip_ys = ys[xs >= max_x - max(2, int(w * 0.015))]
    muzzle_y = float(tip_ys.mean()) + y0
    return round(max_x / max(1, w - 1), 4), round(muzzle_y / max(1, h - 1), 4)


def main() -> None:
    metrics: dict[str, dict] = {}

    # 1. Девушка полулёжа с пистолетом вправо (Bond / Sin City)
    im_rec = Image.open(UPLOAD_DIR / "media_1797705362547_c18f8cde.jpg").convert("L")
    bb = _trim_ink_bbox(im_rec, thresh=215, pad=4)
    im_rec_c = im_rec.crop(bb)
    sp_rec = _white_bg_to_alpha_mask(im_rec_c, bg_thresh=215, preserve_interior=False)
    sp_rec.save(OUT_DIR / "woman_recline.png")
    mx, my = _find_rightmost_muzzle(sp_rec, y_min_frac=0.05, y_max_frac=0.45)
    metrics["woman_recline"] = {"w": sp_rec.width, "h": sp_rec.height, "muzzle_x": mx, "muzzle_y": my}

    # 2. Девушка на коленях с пистолетом (отзеркаливаем вправо + убираем шум по верхним углам)
    im_kn = Image.open(UPLOAD_DIR / "media_1797705362508_1ee19148.jpg").convert("L")
    # Обрезаем 4% сверху/по бокам от чёрного шума рамки скана
    w0, h0 = im_kn.size
    im_kn = im_kn.crop((0, int(h0 * 0.045), int(w0 * 0.96), h0))
    im_kn = ImageOps.mirror(im_kn)
    bb = _trim_ink_bbox(im_kn, thresh=200, pad=4)
    im_kn_c = im_kn.crop(bb)
    sp_kn = _white_bg_to_alpha_mask(im_kn_c, bg_thresh=210, preserve_interior=False)
    sp_kn.save(OUT_DIR / "woman_kneel.png")
    mx, my = _find_rightmost_muzzle(sp_kn, y_min_frac=0.10, y_max_frac=0.35)
    metrics["woman_kneel"] = {"w": sp_kn.width, "h": sp_kn.height, "muzzle_x": mx, "muzzle_y": my}

    # 3. Трафаретный АК-47 вправо (Калаш)
    im_ak = Image.open(UPLOAD_DIR / "media_1797705362517_98d7d406.jpg").convert("L")
    bb = _trim_ink_bbox(im_ak, thresh=218, pad=4)
    im_ak_c = im_ak.crop(bb)
    sp_ak = _white_bg_to_alpha_mask(im_ak_c, bg_thresh=222, preserve_interior=False)
    sp_ak.save(OUT_DIR / "ak_stencil.png")
    mx, my = _find_rightmost_muzzle(sp_ak, y_min_frac=0.15, y_max_frac=0.50)
    metrics["ak_stencil"] = {
        "w": sp_ak.width,
        "h": sp_ak.height,
        "muzzle_x": mx,
        "muzzle_y": my,
        "breech_x": 0.48,
        "breech_y": 0.24,
    }

    # 4. Scribble AK-47 + штамп Parental Advisory
    im_scr = Image.open(UPLOAD_DIR / "media_1797705362523_3b3e184a.jpg").convert("L")
    sw, sh = im_scr.size
    # Верхний scribble АК-47 (отзеркалим вправо)
    top_ak = ImageOps.mirror(im_scr.crop((0, 0, sw, int(sh * 0.48))))
    top_ak = top_ak.crop(_trim_ink_bbox(top_ak, thresh=215, pad=3))
    _white_bg_to_alpha_mask(top_ak, bg_thresh=220).save(OUT_DIR / "ak_scribble.png")
    # Правый нижний штамп Parental Advisory (чуть ниже, чтобы не цеплять ствол M4 сверху)
    pa = im_scr.crop((int(sw * 0.62), int(sh * 0.72), sw, sh))
    pa = pa.crop(_trim_ink_bbox(pa, thresh=215, pad=3))
    _white_bg_to_alpha_mask(pa, bg_thresh=220, preserve_interior=True).save(OUT_DIR / "parental_stamp.png")

    # 5. Большая винтовочная пуля 7.62 (чистый вытянутый заострённый снаряд без гильзы + полный патрон для рефа)
    im_rb = Image.open(UPLOAD_DIR / "media_1797705362514_b5f26d1e.jpg").convert("L")
    bb = _trim_ink_bbox(im_rb, thresh=225, pad=3)
    im_rb_c = im_rb.crop(bb)
    sp_rb_full = _white_bg_to_alpha_mask(im_rb_c, bg_thresh=228, preserve_interior=True)
    sp_rb_full.save(OUT_DIR / "bullet_rifle_full.png")
    # Ровный срез строго по основанию самой заострённой пули 7.62 (справа от дульца гильзы)
    rw, rh = im_rb_c.size
    im_rb_proj = im_rb_c.crop((int(rw * 0.675), 0, rw, rh))
    im_rb_proj = im_rb_proj.crop(_trim_ink_bbox(im_rb_proj, thresh=225, pad=2))
    sp_rb_proj = _white_bg_to_alpha_mask(im_rb_proj, bg_thresh=228, preserve_interior=True)
    sp_rb_proj.save(OUT_DIR / "bullet_rifle.png")
    metrics["bullet_rifle"] = {"w": sp_rb_proj.width, "h": sp_rb_proj.height}
    metrics["bullet_rifle_full"] = {"w": sp_rb_full.width, "h": sp_rb_full.height}

    # 6. Компактная пистолетная пуля 9mm (изолируем строго ВЕРХНИЙ патрон через flood-fill компоненту)
    im_pb = Image.open(UPLOAD_DIR / "media_1797705447971_4cb9318e.jpg").convert("L")
    arr_all = np.asarray(im_pb, dtype=np.uint8)
    ph_all, pw_all = arr_all.shape
    ink_bin = arr_all < 200
    # Находим связную компоненту верхнего патрона (стартуем из его верхней-правой зоны)
    visited = np.zeros_like(ink_bin, dtype=bool)
    comp = np.zeros_like(ink_bin, dtype=bool)
    # Ищем верхнюю тёмную точку в области x: 25%..68%, y: 8%..42%
    sub_ys, sub_xs = np.where(ink_bin[int(ph_all * 0.08) : int(ph_all * 0.42), int(pw_all * 0.25) : int(pw_all * 0.68)])
    if sub_xs.size > 0:
        sy0 = int(sub_ys[0]) + int(ph_all * 0.08)
        sx0 = int(sub_xs[0]) + int(pw_all * 0.25)
        st = [(sx0, sy0)]
        visited[sy0, sx0] = True
        while st:
            cx, cy = st.pop()
            comp[cy, cx] = True
            for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1), (cx - 1, cy - 1), (cx + 1, cy + 1), (cx + 1, cy - 1), (cx - 1, cy + 1)):
                if 0 <= nx < pw_all and 0 <= ny < ph_all and not visited[ny, nx]:
                    # Захватываем весь корпус верхнего патрона включая светлые внутренние блики внутри контура (y < 0.54*h)
                    if ink_bin[ny, nx]:
                        visited[ny, nx] = True
                        st.append((nx, ny))
    # Создаём чистый холст ТОЛЬКО с верхним патроном (всё остальное — чистый белый фон!)
    # Также сохраняем внутренние белые блики внутри bounding hull верхнего патрона:
    # для этого строим маску внешнего фона только по comp!
    ext_c = np.zeros_like(comp, dtype=bool)
    st2 = [(0, 0), (pw_all - 1, 0), (0, ph_all - 1), (pw_all - 1, ph_all - 1)]
    for x, y in st2:
        ext_c[y, x] = True
    while st2:
        cx, cy = st2.pop()
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < pw_all and 0 <= ny < ph_all and not ext_c[ny, nx] and not comp[ny, nx]:
                ext_c[ny, nx] = True
                st2.append((nx, ny))
    inside_top = ~ext_c
    clean_top_arr = np.where(inside_top, arr_all, 255).astype(np.uint8)
    clean_top = Image.fromarray(clean_top_arr, "L")
    clean_top = clean_top.crop(_trim_ink_bbox(clean_top, thresh=220, pad=6))

    # Точный угол главной оси изолированного верхнего патрона через PCA
    arr_pb = np.asarray(clean_top, dtype=np.uint8)
    ys, xs = np.where(arr_pb < 220)
    cx, cy = xs.mean(), ys.mean()
    cov = np.cov(xs - cx, ys - cy)
    eigvals, eigvecs = np.linalg.eigh(cov)
    vx, vy = eigvecs[:, np.argmax(eigvals)]
    if vx < 0:
        vx, vy = -vx, -vy
    angle_deg = math.degrees(math.atan2(vy, vx))
    rot_pb = clean_top.rotate(angle_deg, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)
    rot_pb = rot_pb.crop(_trim_ink_bbox(rot_pb, thresh=215, pad=3))
    sp_pb_full = _white_bg_to_alpha_mask(rot_pb, bg_thresh=218, preserve_interior=True)
    sp_pb_full.save(OUT_DIR / "bullet_pistol_full.png")
    # Чистая закруглённая 9mm пуля (правые 46% — ровное основание + тупой пистолетный носик)
    pbw, pbh = rot_pb.size
    rot_pb_head = rot_pb.crop((int(pbw * 0.54), 0, pbw, pbh))
    rot_pb_head = rot_pb_head.crop(_trim_ink_bbox(rot_pb_head, thresh=215, pad=2))
    sp_pb_head = _white_bg_to_alpha_mask(rot_pb_head, bg_thresh=218, preserve_interior=True)
    sp_pb_head.save(OUT_DIR / "bullet_pistol.png")
    metrics["bullet_pistol"] = {"w": sp_pb_head.width, "h": sp_pb_head.height, "angle_deg": round(angle_deg, 2)}

    # 7. Звёздная лента, котёнок, хомяк, McLovin
    for fname, out_name, bg_t in (
        ("media_1797705362478_7cb82366.jpg", "stars_strip.png", 210),
        ("media_1797705362531_35a6091e.jpg", "kitten.png", 215),
        ("media_1797705362496_55215652.jpg", "hamster.png", 215),
        ("media_1797705362551_c152d731.jpg", "mclovin.png", 220),
    ):
        im = Image.open(UPLOAD_DIR / fname).convert("L")
        im = im.crop(_trim_ink_bbox(im, thresh=bg_t, pad=3))
        _white_bg_to_alpha_mask(im, bg_thresh=bg_t, preserve_interior=False).save(OUT_DIR / out_name)

    (OUT_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    # Контакт-лист для мгновенного визуального контроля спрайтов и точек дула
    sheet = Image.new("RGB", (920, 420), (12, 12, 12))
    sd = ImageDraw.Draw(sheet)
    slots = [
        ("woman_recline.png", (16, 20, 260, 185), "woman_recline"),
        ("woman_kneel.png", (290, 20, 470, 210), "woman_kneel"),
        ("ak_stencil.png", (500, 30, 890, 180), "ak_stencil"),
        ("bullet_rifle.png", (20, 240, 210, 320), None),
        ("bullet_rifle_full.png", (230, 240, 460, 320), None),
        ("bullet_pistol.png", (490, 240, 620, 320), None),
        ("parental_stamp.png", (650, 225, 810, 340), None),
        ("kitten.png", (825, 225, 905, 355), None),
    ]
    for fn, (x0, y0, x1, y1), mkey in slots:
        sp = Image.open(OUT_DIR / fn).convert("RGBA")
        bw, bh = x1 - x0, y1 - y0
        scale = min(bw / max(1, sp.width), bh / max(1, sp.height))
        nw, nh = max(4, int(sp.width * scale)), max(4, int(sp.height * scale))
        sp_r = sp.resize((nw, nh), Image.Resampling.LANCZOS)
        sheet.paste(sp_r, (x0, y0), sp_r)
        sd.rectangle((x0, y0, x0 + nw, y0 + nh), outline=(55, 55, 55))
        if mkey and mkey in metrics:
            mx = x0 + int(metrics[mkey]["muzzle_x"] * nw)
            my = y0 + int(metrics[mkey]["muzzle_y"] * nh)
            sd.ellipse((mx - 4, my - 4, mx + 4, my + 4), fill=(255, 50, 50))
            sd.line((mx, my, x1 + 15, my), fill=(255, 50, 50), width=1)
    sheet.save(OUT_DIR / "_contact_sheet.png")
    print("OK", json.dumps(metrics, indent=2))


if __name__ == "__main__":
    main()
