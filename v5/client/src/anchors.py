"""Многополосный трекер вопросов и современные скруглённые PySide6-бейджи ответов возле заданий."""

from __future__ import annotations

import ctypes
import json
import math
import re
import sys
from dataclasses import dataclass
from typing import Any

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None  # type: ignore[assignment]

from PIL import Image, ImageChops, ImageStat
from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .art_backdrop import draw_hud_reticle
from .capture import get_monitors
from .markdown_render import split_option_and_text, strip_service_blocks
from .pixel_fx import MONO_GLYPHS, UI_GLYPHS, PixelDissolveOverlay, TextScrambleGroup
from .winapi import (
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    bring_to_top,
    physical_to_logical_rect,
    set_exstyle_flag,
    set_window_capture_exclusion,
)

SEARCH_WIDTH = 320
COARSE_MAX_SCORE = 34.0
FINE_THRESHOLD = 0.24
PATCH_THRESHOLD = 0.24
PARTIAL_SINGLE_THRESHOLD = 0.14
PIXEL_DIFF_THRESHOLD = 28
HIDDEN_SEARCH_EVERY = 2
HIDE_GRACE_MISSES = 3
HORIZONTAL_OFFSETS = (0, -8, 8, -16, 16, -4, 4, -12, 12, -20, 20)

_INK_MASK_LUT = [255 if v > PIXEL_DIFF_THRESHOLD else 0 for v in range(256)]
_MARKER_RE = re.compile(r"<<<\s*ANCHORS\s*>>>(.*?)(?:<<<\s*END_ANCHORS\s*>>>|\Z)", re.S | re.I)
_QUESTION_LINE_RE = re.compile(r"^(?:\*\*)?\s*(\d+)[.)]?\s*(.+?)\s*(?:\*\*)?\s*$")


@dataclass(frozen=True)
class AnchorSpec:
    number: str
    answer: str
    x: int
    y: int
    w: int
    h: int
    kind: str = "answer"  # "answer" (бейдж рядом) | "marker" (1-bit рамка-прицел прямо поверх объекта на чертеже/фото)
    option: str = ""  # номер/буква правильного варианта ответа ("2", "Б", "1, 3"), показывается на бейдже вместо номера задания


@dataclass(frozen=True)
class AnchorPatch:
    fine: Image.Image
    rel_x: int
    rel_y: int
    width: int
    height: int
    ink_count: int
    small: Image.Image
    x_small: int
    is_stem: bool = False


@dataclass
class AnchorTemplate:
    gray: Image.Image
    scale: float
    x_small: int
    fine: Image.Image
    fine_x: int
    fine_rel_y: int
    fine_width: int
    fine_height: int
    fine_ink_count: int = 1
    patches: tuple[AnchorPatch, ...] = ()
    last_dx: int = 0
    orig_h: int = 0
    ambiguous: bool = False


# ------------------------------------------------------------------ Parsing


def _decode_json_block(block: str) -> Any:
    block = block.strip()
    block = re.sub(r"^\s*```(?:json)?\s*", "", block, flags=re.I)
    block = re.sub(r"\s*```\s*$", "", block)
    if not block:
        return None
    try:
        return json.loads(block)
    except ValueError:
        pass
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(block):
        if ch not in "[{":
            continue
        try:
            val, _ = decoder.raw_decode(block[idx:])
            if isinstance(val, list):
                return val
            if isinstance(val, dict):
                for wk in ("items", "anchors", "questions", "boxes", "data"):
                    if isinstance(val.get(wk), list):
                        return val
                break
        except ValueError:
            continue
    objs: list[dict[str, Any]] = []
    pos = 0
    while pos < len(block):
        brace = block.find("{", pos)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(block, brace)
        except ValueError:
            # Не прерываемся на одном битом объекте — восстанавливаем остальные валидные якоря
            pos = brace + 1
            continue
        if isinstance(obj, dict):
            objs.append(obj)
        pos = max(brace + 1, end)
    return objs if objs else None


def _as_float(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _raw_box(item: dict[str, Any]) -> tuple[float, float, float, float] | None:
    b2d = item.get("box_2d")
    if isinstance(b2d, (list, tuple)) and len(b2d) >= 4:
        vals = [_as_float(v) for v in b2d[:4]]
        if not any(v is None for v in vals):
            y1, x1, y2, x2 = vals  # type: ignore[misc]
            return float(x1), float(y1), float(x2 - x1), float(y2 - y1)
    raw = item.get("bbox", item.get("box"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 4:
        vals = [_as_float(v) for v in raw[:4]]
        if any(v is None for v in vals):
            return None
        return float(vals[0]), float(vals[1]), float(vals[2]), float(vals[3])  # type: ignore[arg-type]
    if isinstance(raw, dict):
        item = raw
    x = _as_float(item.get("x", item.get("left", item.get("x1"))))
    y = _as_float(item.get("y", item.get("top", item.get("y1"))))
    w = _as_float(item.get("w", item.get("width")))
    h = _as_float(item.get("h", item.get("height")))
    x2 = _as_float(item.get("x2", item.get("right")))
    y2 = _as_float(item.get("y2", item.get("bottom")))
    if x is None or y is None:
        return None
    if w is None and x2 is not None:
        w = x2 - x
    if h is None and y2 is not None:
        h = y2 - y
    if w is None or h is None or w <= 0 or h <= 0:
        return None
    return float(x), float(y), float(w), float(h)


def _extract_quick_answers(clean_text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    in_ans = False
    for ln in clean_text.splitlines():
        s = ln.strip()
        lo = s.lower()
        if ("ответы" in lo or "answers" in lo) and (s.startswith("#") or s.startswith("**") or ":" in s):
            in_ans = True
            continue
        if not in_ans:
            continue
        if not s or "пояснен" in lo or "explanation" in lo:
            break
        m = _QUESTION_LINE_RE.match(s)
        if m:
            ans = m.group(2).strip().strip("*").strip()
            if ans:
                out[m.group(1)] = ans[:200]
    return out


def parse_anchors(text: str, image_dims: tuple[int, int] | None = None) -> tuple[str, list[AnchorSpec]]:
    if not text:
        return "", []
    clean_text = strip_service_blocks(text)
    matches = list(_MARKER_RE.finditer(text))
    if not matches:
        return clean_text, []
    items: list[Any] = []
    for m in matches:
        data = _decode_json_block(m.group(1))
        if isinstance(data, list):
            items.extend(data)
        elif isinstance(data, dict):
            found_nested = False
            for k in ("items", "anchors", "questions", "boxes", "data"):
                if isinstance(data.get(k), list):
                    items.extend(data[k])
                    found_nested = True
                    break
            if not found_nested:
                items.append(data)

    quick = _extract_quick_answers(clean_text)
    raw_specs: list[tuple[str, str, str, tuple[float, float, float, float], str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        num = str(item.get("n", item.get("number", item.get("id", "")))).strip()
        ans = str(item.get("answer", item.get("a", item.get("label", item.get("text", ""))))).strip()
        opt_explicitly_set = any(k in item for k in ("opt", "option", "answer_num"))
        raw_opt = str(item.get("opt", item.get("option", item.get("answer_num", ""))) or "").strip()
        if not ans and num in quick:
            ans = quick[num]
        if not ans and not raw_opt:
            continue
        box = _raw_box(item)
        if box is not None:
            raw_kind = str(item.get("kind", item.get("type", "")) or "").strip().lower()
            is_marker = raw_kind in ("marker", "target", "spot", "box", "bbox", "pin", "region", "point") or bool(
                item.get("marker") or item.get("spot")
            )
            kind = "marker" if is_marker else "answer"
            opt = raw_opt
            clean_ans = ans
            if kind == "answer":
                # Нормализуем номер/букву варианта ответа и убираем дубль префикса из текста бейджа
                parsed_opt, parsed_rest = split_option_and_text(ans)
                if opt:
                    # Чистим "2)" / "Ответ 2)" если модель передала и opt, и префикс в answer
                    opt_norm, _ = split_option_and_text(f"Ответ {opt}")
                    opt = opt_norm or opt.strip(").: ").upper()
                    if parsed_opt and parsed_rest:
                        clean_ans = parsed_rest
                    elif parsed_opt and not parsed_rest:
                        clean_ans = ""
                elif parsed_opt:
                    opt = parsed_opt
                    clean_ans = parsed_rest
                elif not opt_explicitly_set and num in quick:
                    q_opt, q_rest = split_option_and_text(quick[num])
                    if q_opt:
                        opt = q_opt
                        if not clean_ans:
                            clean_ans = q_rest
            raw_specs.append((num, clean_ans, opt, box, kind))
    if not raw_specs:
        return clean_text, []

    max_v = max(max(x + w, y + h) for _n, _a, _o, (x, y, w, h), _k in raw_specs)
    sx = sy = 1.0
    if 0 < max_v <= 1.0:
        sx = sy = 1000.0
    elif max_v > 1005.0 and image_dims and image_dims[0] > 0 and image_dims[1] > 0:
        sx = 1000.0 / float(image_dims[0])
        sy = 1000.0 / float(image_dims[1])

    anchors: list[AnchorSpec] = []
    for num, ans, opt, (x, y, w, h), kind in raw_specs:
        x0 = max(0.0, min(1000.0, x * sx))
        y0 = max(0.0, min(1000.0, y * sy))
        x1 = max(0.0, min(1000.0, (x + w) * sx))
        y1 = max(0.0, min(1000.0, (y + h) * sy))
        if x1 > x0 and y1 > y0:
            anchors.append(
                AnchorSpec(
                    num,
                    ans[:200],
                    int(round(x0)),
                    int(round(y0)),
                    int(round(x1 - x0)),
                    int(round(y1 - y0)),
                    kind=kind,
                    option=opt[:16],
                )
            )
    return clean_text, anchors


# ------------------------------------------------------------------ Multi-patch CV tracker


def box_to_frame_px(box: AnchorSpec, fw: int, fh: int) -> tuple[int, int, int, int]:
    x1 = max(0, min(fw - 1, int(round(box.x / 1000.0 * fw))))
    y1 = max(0, min(fh - 1, int(round(box.y / 1000.0 * fh))))
    x2 = max(x1 + 1, min(fw, int(round((box.x + box.w) / 1000.0 * fw))))
    y2 = max(y1 + 1, min(fh, int(round((box.y + box.h) / 1000.0 * fh))))
    return x1, y1, x2, y2


def _trim_ink(crop: Image.Image) -> tuple[Image.Image, int, int, int]:
    hist = crop.histogram()
    bg = max(range(256), key=lambda v: hist[v])
    diff = ImageChops.difference(crop, Image.new("L", crop.size, bg))
    ink_box = diff.point(_INK_MASK_LUT).getbbox()
    dx = dy = 0
    if ink_box is not None:
        bx1, by1 = max(0, ink_box[0] - 2), max(0, ink_box[1] - 2)
        bx2, by2 = min(crop.width, ink_box[2] + 2), min(crop.height, ink_box[3] + 2)
        if bx2 - bx1 >= 4 and by2 - by1 >= 3:
            crop = crop.crop((bx1, by1, bx2, by2))
            dx, dy = bx1, by1
            hist = crop.histogram()
            bg = max(range(256), key=lambda v: hist[v])
    ink = sum(c for v, c in enumerate(hist) if abs(v - bg) > PIXEL_DIFF_THRESHOLD)
    return crop, dx, dy, max(1, ink)


def _make_patch(crop: Image.Image, bx: int, bry: int, s0: int, s1: int, scale: float, *, stem: bool) -> AnchorPatch | None:
    if s1 - s0 < 8:
        return None
    sub = crop.crop((0, s0, crop.width, s1))
    tr, dx, dy, ink = _trim_ink(sub)
    if tr.width < 6 or tr.height < 5 or ink < 20:
        return None
    tw, th = max(2, int(round(tr.width * scale))), max(2, int(round(tr.height * scale)))
    return AnchorPatch(
        fine=tr,
        rel_x=bx + dx,
        rel_y=bry + s0 + dy,
        width=tr.width,
        height=tr.height,
        ink_count=ink,
        small=tr.resize((tw, th), Image.Resampling.BOX),
        x_small=int(round((bx + dx) * scale)),
        is_stem=stem,
    )


def build_template(raw_image: Image.Image, frame_box: tuple[int, int, int, int], scale: float) -> AnchorTemplate | None:
    x1, y1, x2, y2 = frame_box
    w, h = x2 - x1, y2 - y1
    if w < 8 or h < 6:
        return None
    fw, fh = raw_image.size
    # Для узких однострочных боксов вопроса добавляем вертикальный контекст, чтобы шаблон
    # гарантированно не отбрасывался при даунскейле (th < 3) и не путался с похожими строками.
    if h < 56:
        # Сверху отступ минимальный, чтобы не захватывать нижний вариант ответа предыдущего вопроса (Q1);
        # у нижнего края экрана (fh) не раздуваем шаблон ниже кадра, чтобы 70%-видимый 1-строчный вопрос трекался!
        pad_top = min(6, max(2, (48 - h) // 6))
        avail_bot = max(0, fh - y2)
        pad_bot = min(avail_bot, min(44, max(20, 58 - h)))
        pad_x = min(20, max(0, (140 - w) // 2))
        cx1 = max(0, x1 - pad_x)
        cy1 = max(0, y1 - pad_top)
        cx2 = min(fw, x2 + pad_x)
        cy2 = min(fh, y2 + pad_bot)
    else:
        mx, my = min(max(2, int(w * 0.03)), w // 4), min(max(2, int(h * 0.03)), h // 4)
        cx1, cy1, cx2, cy2 = x1 + mx, y1 + my, x2 - mx, y2 - my
        if cx2 - cx1 < 4 or cy2 - cy1 < 4:
            cx1, cy1, cx2, cy2 = x1, y1, x2, y2

    crop = raw_image.crop((cx1, cy1, cx2, cy2)).convert("L")
    crop, dx, dy, ink = _trim_ink(crop)
    cx1 += dx
    cy1 += dy

    # Если после обрезки полей осталась слишком тонкая 1-строчная полоска (12-22px на 1080p/4K),
    # возвращаем чуть контекста вокруг текста, чтобы грубый трекер видел её устойчиво.
    min_ctx_h = max(32, int(math.ceil(4.0 / max(scale, 1e-4))))
    if crop.height < min_ctx_h or ink < 24:
        cy_mid = cy1 + crop.height // 2
        ny1 = max(0, min(cy1 - 8, cy_mid - min_ctx_h // 2))
        ny2 = min(fh, max(cy1 + crop.height + 16, ny1 + min_ctx_h))
        ny1 = max(0, ny2 - max(min_ctx_h, ny2 - ny1))
        nx1 = max(0, min(cx1, x1) - 6)
        nx2 = min(fw, max(cx1 + crop.width, x2) + 6)
        if nx2 - nx1 >= 8 and ny2 - ny1 >= 8:
            ctx_crop = raw_image.crop((nx1, ny1, nx2, ny2)).convert("L")
            hist = ctx_crop.histogram()
            bg = max(range(256), key=lambda v: hist[v])
            ctx_ink = sum(c for v, c in enumerate(hist) if abs(v - bg) > PIXEL_DIFF_THRESHOLD)
            if ctx_ink >= 16:
                crop = ctx_crop
                cx1, cy1, ink = nx1, ny1, max(1, ctx_ink)

    # Широкий резервный контекст: если модель чуть промахнулась по Y на белое поле,
    # захватываем ближайший текст вокруг бокса, чтобы карточка всё равно умела плавать при скролле.
    if ink < 16:
        wx1 = max(0, x1 - 48)
        wy1 = max(0, y1 - 48)
        wx2 = min(fw, x2 + 48)
        wy2 = min(fh, y2 + 72)
        if wx2 - wx1 >= 12 and wy2 - wy1 >= 12:
            wcrop = raw_image.crop((wx1, wy1, wx2, wy2)).convert("L")
            wcrop, wdx, wdy, wink = _trim_ink(wcrop)
            if wink >= 16:
                crop, cx1, cy1, ink = wcrop, wx1 + wdx, wy1 + wdy, wink

    tw, th = max(1, int(round(crop.width * scale))), max(1, int(round(crop.height * scale)))
    if tw < 3 or th < 2 or ink < 16:
        return None
    small = crop.resize((tw, th), Image.Resampling.BOX)
    rel_y = cy1 - y1
    ch = crop.height
    patches: list[AnchorPatch] = []
    if ch >= 58:
        stem_h = max(24, min(110, int(round(ch * 0.40))))
        if p := _make_patch(crop, cx1, rel_y, 0, stem_h, scale, stem=True):
            patches.append(p)
        m0 = max(stem_h - 6, int(round(ch * 0.34)))
        m1 = min(ch, max(m0 + 24, int(round(ch * 0.74))))
        if p := _make_patch(crop, cx1, rel_y, m0, m1, scale, stem=False):
            patches.append(p)
        if ch >= 115:
            b0 = max(m1 - 8, int(round(ch * 0.64)))
            if p := _make_patch(crop, cx1, rel_y, b0, ch, scale, stem=False):
                patches.append(p)
    if not patches:
        patches.append(
            AnchorPatch(crop, cx1, rel_y, crop.width, crop.height, ink, small, int(round(cx1 * scale)), is_stem=True)
        )
    return AnchorTemplate(
        gray=small,
        scale=scale,
        x_small=int(round(cx1 * scale)),
        fine=crop,
        fine_x=cx1,
        fine_rel_y=rel_y,
        fine_width=crop.width,
        fine_height=crop.height,
        fine_ink_count=ink,
        patches=tuple(patches),
        orig_h=h,
    )


def _is_template_ambiguous_on_frame(
    gray_full: Image.Image,
    gray_small: Image.Image,
    tpl: AnchorTemplate,
    true_y: int,
) -> bool:
    """Проверить, не совпадает ли шаблон с ДРУГИМ местом на том же скриншоте (повторяющийся заголовок/рамка)."""
    stem = next((p for p in tpl.patches if p.is_stem), tpl.patches[0] if tpl.patches else None)
    if stem is None:
        return False
    min_dist = max(28, int(max(tpl.orig_h, tpl.fine_height) * 0.55))
    cands = _coarse_candidates(gray_small, stem.small, stem.x_small, stem.rel_y, tpl.scale, limit=6)
    y_rad = max(3, int(math.ceil(1.0 / max(tpl.scale, 1e-4))))
    for cy in cands:
        if abs(cy - true_y) < min_dist:
            continue
        ry, rs = _refine_y(gray_full, tpl, cy, y_rad, dx=0, allow_partial=False, require_body=True)
        if ry is not None and abs(ry - true_y) >= min_dist and rs <= 0.22:
            return True
    return False


def _build_unique_template(
    gray_full: Image.Image,
    gray_small: Image.Image,
    frame_box: tuple[int, int, int, int],
    scale: float,
) -> AnchorTemplate | None:
    """Построить шаблон и при совпадении с другим вопросом на том же кадре расширить контекст на уникальный текст."""
    tpl = build_template(gray_full, frame_box, scale)
    if tpl is None:
        return None
    x1, y1, x2, y2 = frame_box
    if not _is_template_ambiguous_on_frame(gray_full, gray_small, tpl, y1):
        return tpl
    fw, fh = gray_full.size
    # Если модель выделила типовой заголовок («Задание», «Выберите ответ»), захватываем уникальные строки ниже/вокруг
    for extra_bot, extra_top in ((64, 0), (110, 0), (72, 32)):
        ey1 = max(0, y1 - extra_top)
        ey2 = min(fh, y2 + extra_bot)
        if ey2 - ey1 <= (y2 - y1) + 12:
            continue
        cand_tpl = build_template(gray_full, (x1, ey1, x2, ey2), scale)
        if cand_tpl is None:
            continue
        # Пересчитываем смещения относительно исходного y1, чтобы бейдж остался точно у вопроса
        dy_shift = ey1 - y1
        if dy_shift != 0:
            cand_tpl = AnchorTemplate(
                gray=cand_tpl.gray,
                scale=cand_tpl.scale,
                x_small=cand_tpl.x_small,
                fine=cand_tpl.fine,
                fine_x=cand_tpl.fine_x,
                fine_rel_y=cand_tpl.fine_rel_y + dy_shift,
                fine_width=cand_tpl.fine_width,
                fine_height=cand_tpl.fine_height,
                fine_ink_count=cand_tpl.fine_ink_count,
                patches=tuple(
                    AnchorPatch(
                        fine=p.fine,
                        rel_x=p.rel_x,
                        rel_y=p.rel_y + dy_shift,
                        width=p.width,
                        height=p.height,
                        ink_count=p.ink_count,
                        small=p.small,
                        x_small=p.x_small,
                        is_stem=p.is_stem,
                    )
                    for p in cand_tpl.patches
                ),
                orig_h=y2 - y1,
            )
        else:
            cand_tpl.orig_h = y2 - y1
        if not _is_template_ambiguous_on_frame(gray_full, gray_small, cand_tpl, y1):
            return cand_tpl
    tpl.ambiguous = True
    return tpl


def _prepare_pair(frame: Image.Image) -> tuple[Image.Image, Image.Image, float]:
    scale = SEARCH_WIDTH / max(1, frame.width)
    gray = frame if frame.mode == "L" else frame.convert("L")
    small = gray.resize((max(1, int(round(frame.width * scale))), max(1, int(round(frame.height * scale)))), Image.Resampling.BOX)
    return gray, small, scale


def _patch_similarity(crop: Image.Image, p_fine: Image.Image, ink_denom: int) -> float:
    """Комбинированная метрика (пиксельный diff по чернилам + ZNCC-корреляция): отличает похожие рамки/заголовки."""
    if _np is not None:
        a = _np.asarray(crop, dtype=_np.float32)
        b = _np.asarray(p_fine, dtype=_np.float32)
        diff_abs = _np.abs(a - b)
        changed = int(_np.count_nonzero(diff_abs > PIXEL_DIFF_THRESHOLD))
        diff_ratio = changed / float(max(ink_denom, 40))
        am = a - float(a.mean())
        bm = b - float(b.mean())
        denom = math.sqrt(float((am * am).sum()) * float((bm * bm).sum()))
        if denom > 1e-3:
            zncc = float((am * bm).sum()) / denom
        else:
            zncc = 1.0 if diff_ratio <= 0.02 else 0.0
        # Если структура пикселей коррелирует слабо (< 0.72), штрафуем даже при совпадении серых рамок/фона
        if zncc < 0.72:
            return diff_ratio + (0.72 - zncc) * 0.90
        return diff_ratio
    diff = ImageChops.difference(crop, p_fine)
    changed = sum(diff.histogram()[PIXEL_DIFF_THRESHOLD:])
    return changed / float(max(ink_denom, 40))


def _fine_score(
    gray: Image.Image,
    tpl: AnchorTemplate,
    box_y: int,
    *,
    dx: int = 0,
    allow_partial: bool = True,
    require_body: bool = False,
) -> float | None:
    visible: list[tuple[AnchorPatch, float]] = []
    ref_h = tpl.orig_h if tpl.orig_h > 0 else tpl.fine_height
    for p in tpl.patches:
        px, py = p.rel_x + dx, box_y + p.rel_y
        if px < 0 or px + p.width > gray.width:
            continue
        # Допускаем частичный выход патча за верх/низ экрана (в т.ч. 1-строчный вопрос у нижнего края на 70% видимости)
        vy1 = max(0, py)
        vy2 = min(gray.height, py + p.height)
        ov_h = vy2 - vy1
        eff_req_h = max(8, int(min(p.height, max(16, ref_h)) * 0.55)) if p.is_stem else max(8, int(p.height * 0.60))
        if ov_h < eff_req_h:
            continue
        if vy1 == py and vy2 == py + p.height:
            crop = gray.crop((px, py, px + p.width, py + p.height))
            p_fine = p.fine
            ink_denom = max(p.ink_count, 40)
        else:
            sy1 = vy1 - py
            sy2 = sy1 + ov_h
            crop = gray.crop((px, vy1, px + p.width, vy2))
            p_fine = p.fine.crop((0, sy1, p.width, sy2))
            hist = p_fine.histogram()
            bg = max(range(256), key=lambda v: hist[v])
            vis_ink = sum(c for v, c in enumerate(hist) if abs(v - bg) > PIXEL_DIFF_THRESHOLD)
            if vis_ink < 14:
                continue
            ink_denom = max(vis_ink, 40)
        visible.append((p, _patch_similarity(crop, p_fine, ink_denom)))
    if not visible:
        return None
    good = [(p, s) for p, s in visible if s <= PATCH_THRESHOLD]
    if not good:
        return min(s for _, s in visible)
    stems = [s for p, s in visible if p.is_stem]
    others = [s for p, s in visible if not p.is_stem]
    if stems:
        if stems[0] <= PATCH_THRESHOLD:
            if others:
                best_other = min(others)
                # При поиске/перемещении (require_body=True) не даём типовому верхнему заголовку («Задание 1»)
                # перетащить карточку на другое задание, если нижний текст вопроса полностью не совпал!
                if require_body and best_other > 0.38:
                    return 0.50 * stems[0] + 0.50 * best_other
                # Даже на месте: если тело вопроса сменилось тотально (>0.85 — открылась другая страница), не держим старую карточку
                if best_other > 0.85:
                    return 0.55 * stems[0] + 0.45 * best_other
                if best_other <= PATCH_THRESHOLD:
                    return (0.68 * stems[0] + 0.32 * best_other) if require_body else (0.85 * stems[0] + 0.15 * best_other)
                return (0.65 * stems[0] + 0.35 * best_other) if require_body else (stems[0] + 0.03)
            return stems[0] + 0.01
        # Текст самого вопроса (stem) целиком в кадре, но не совпал — не даём нижнему патчу
        # перетянуть карточку на похожий вариант ответа!
        return stems[0] + 0.25
    best_g = min(s for _, s in good)
    if allow_partial and not require_body and (len(good) >= 2 or best_g <= PARTIAL_SINGLE_THRESHOLD):
        return best_g + 0.05
    return best_g + 0.25


def _refine_y(
    gray: Image.Image,
    tpl: AnchorTemplate,
    cy: int,
    rad: int,
    *,
    dx: int = 0,
    allow_partial: bool = True,
    require_body: bool = False,
) -> tuple[int | None, float]:
    best_y, best_s = None, float("inf")
    step = 2 if rad > 3 else 1
    for d in range(-rad, rad + 1, step):
        sc = _fine_score(gray, tpl, cy + d, dx=dx, allow_partial=allow_partial, require_body=require_body)
        if sc is not None and sc < best_s:
            best_s, best_y = sc, cy + d
    if step == 2 and best_y is not None:
        for d in (-1, 1):
            sc = _fine_score(gray, tpl, best_y + d, dx=dx, allow_partial=allow_partial, require_body=require_body)
            if sc is not None and sc < best_s:
                best_s, best_y = sc, best_y + d
    return best_y, best_s


def _coarse_candidates(gray_small: Image.Image, tpl_s: Image.Image, xs: int, rel_y: int, scale: float, limit: int = 8) -> list[int]:
    sw, sh = gray_small.size
    tw, th = tpl_s.size
    if xs < 0 or xs + tw > sw or th > sh or tw <= 0 or th <= 0:
        return []
    max_y = sh - th
    if _np is not None:
        strip = _np.asarray(gray_small.crop((xs, 0, xs + tw, sh)), dtype=_np.int16)
        tpl_arr = _np.asarray(tpl_s, dtype=_np.int16)
        # Векторизованный точный перебор КАЖДОЙ строки y (step=1): на белом фоне шаг=2 пропускал
        # тонкие 1-строчные вопросы на нечётных y, т.к. пустые белые области имели меньший diff.
        wins = _np.lib.stride_tricks.sliding_window_view(strip, th, axis=0)  # (max_y+1, tw, th)
        scores = _np.abs(wins - tpl_arr.T[None, :, :]).mean(axis=(1, 2))
        order = _np.argsort(scores)
        ranked = [(float(scores[int(y)]), int(y)) for y in order[:48]]
    else:
        scored = [
            (float(ImageStat.Stat(ImageChops.difference(gray_small.crop((xs, y, xs + tw, y + th)), tpl_s)).mean[0]), y)
            for y in range(0, max_y + 1)
        ]
        if not scored:
            return []
        scored.sort(key=lambda p: p[0])
        ranked = scored[:48]
    if not ranked or ranked[0][0] > COARSE_MAX_SCORE:
        return []
    out: list[int] = []
    min_sep = max(1, th // 2)
    picked_y: list[int] = []
    for s, ys in ranked:
        if s > max(COARSE_MAX_SCORE, ranked[0][0] + 12.0):
            break
        if any(abs(ys - py) < min_sep for py in picked_y):
            continue
        picked_y.append(ys)
        out.append(int(round(ys / scale)) - rel_y)
        if len(out) >= limit:
            break
    return out


def _find_template_y_scored(
    gray: Image.Image,
    gray_small: Image.Image,
    tpl: AnchorTemplate,
    *,
    hint_y: int | None = None,
    max_jump: int | None = None,
    require_body: bool = True,
    exclude_ys: list[tuple[int, int]] | None = None,
) -> tuple[int | None, float]:
    y_rad = max(4, int(math.ceil(1.0 / max(tpl.scale, 1e-4))) + 1)
    dxs = int(round(tpl.last_dx * tpl.scale))
    cands: list[int] = []
    # Ищем по уникальному патчу самого вопроса (stem), чтобы карточка не перепрыгивала на похожие варианты
    search_patches = [p for p in tpl.patches if p.is_stem] or list(tpl.patches[:1])
    for p in search_patches:
        for by in _coarse_candidates(gray_small, p.small, p.x_small + dxs, p.rel_y, tpl.scale):
            if max_jump is not None and hint_y is not None and abs(by - hint_y) > max_jump:
                continue
            if all(abs(by - old) >= 12 for old in cands):
                cands.append(by)
    if not cands:
        return None, float("inf")

    def _is_excluded(cand_y: int) -> bool:
        if not exclude_ys:
            return False
        return any(abs(cand_y - ey) < emargin for ey, emargin in exclude_ys)

    top_lim = int(gray.height * 0.22)
    distinct_sep = max(28, int(max(tpl.orig_h, tpl.fine_height) * 0.50))
    refined: list[tuple[float, int, int]] = []
    for cy in cands:
        y, s = _refine_y(gray, tpl, cy, y_rad, dx=tpl.last_dx, allow_partial=cy < top_lim, require_body=require_body)
        if y is not None:
            refined.append((s, y, tpl.last_dx))
    refined.sort(key=lambda t: t[0])
    best_s, best_y, best_dx = (refined[0] if refined else (float("inf"), None, tpl.last_dx))
    if best_y is None or best_s > FINE_THRESHOLD:
        for cy in cands[:4]:
            for dx in HORIZONTAL_OFFSETS:
                if dx == tpl.last_dx:
                    continue
                y, s = _refine_y(gray, tpl, cy, min(y_rad, 3), dx=dx, allow_partial=cy < top_lim, require_body=require_body)
                if y is not None:
                    refined.append((s, y, dx))
        refined.sort(key=lambda t: t[0])

    # Выбираем лучший неисключённый кандидат и одновременно находим 2-й по силе ДРУГОЙ пик (Lowe peak-uniqueness)
    picked: tuple[float, int, int] | None = None
    second_s = float("inf")
    second_y: int | None = None
    for s, y, dx in refined:
        if picked is None:
            if _is_excluded(y):
                continue
            picked = (s, y, dx)
        elif abs(y - picked[1]) >= distinct_sep:
            second_s, second_y = s, y
            break
    if picked is None:
        return None, float("inf")
    best_s, best_y, best_dx = picked

    is_far = hint_y is None or abs(best_y - hint_y) > 48
    if tpl.ambiguous:
        eff_thr = 0.16 if is_far else 0.19
    else:
        eff_thr = 0.19 if is_far else FINE_THRESHOLD
    if best_s > eff_thr:
        return None, best_s

    # Защита от неоднозначных похожих вопросов: если на экране есть 2-й почти такой же пик,
    # НЕ прыгаем наугад на чужое задание!
    if (is_far or tpl.ambiguous) and second_y is not None and second_s <= 0.26 and (second_s - best_s) < 0.055:
        close_to_hint = (
            hint_y is not None
            and abs(best_y - hint_y) <= 45
            and abs(second_y - hint_y) >= 120
        )
        if not close_to_hint:
            return None, best_s

    tpl.last_dx = best_dx
    return best_y, best_s


def find_template_y(
    gray: Image.Image,
    gray_small: Image.Image,
    tpl: AnchorTemplate,
    *,
    hint_y: int | None = None,
    max_jump: int | None = None,
    require_body: bool = True,
) -> int | None:
    y, _s = _find_template_y_scored(
        gray,
        gray_small,
        tpl,
        hint_y=hint_y,
        max_jump=max_jump,
        require_body=require_body,
    )
    return y


def _shift_candidates(prev_g: Image.Image, curr_g: Image.Image, x_range: tuple[int, int] | None) -> list[tuple[int, float]]:
    if prev_g.size != curr_g.size:
        return []
    w, h = prev_g.size
    bt, bb = int(h * 0.14), max(int(h * 0.14) + 8, int(h * 0.92))
    bx1, bx2 = (max(0, min(w - 8, x_range[0])), max(8, min(w, x_range[1]))) if x_range else (0, w)
    pb, cb = prev_g.crop((bx1, bt, bx2, bb)), curr_g.crop((bx1, bt, bx2, bb))
    bw, bh = pb.size
    max_dy, min_ov = max(1, int(bh * 0.8)), max(8, bh // 8)
    cols = min(8, max(2, bw))
    ps = pb.resize((cols, bh), Image.Resampling.BOX).tobytes()
    cs = cb.resize((cols, bh), Image.Resampling.BOX).tobytes()
    coarse: list[tuple[float, int]] = []
    for dy in range(-max_dy, max_dy + 1):
        y1, y2 = max(0, -dy), min(bh, bh - dy)
        ov = y2 - y1
        if ov < min_ov:
            continue
        span = ov * cols
        p0, c0 = y1 * cols, (y1 + dy) * cols
        diff = sum(abs(a - b) for a, b in zip(ps[p0 : p0 + span], cs[c0 : c0 + span]))
        coarse.append((diff / span, dy))
    coarse.sort(key=lambda pair: pair[0])
    peaks = [0]
    for _, dy in coarse:
        if all(abs(dy - p) >= 3 for p in peaks):
            peaks.append(dy)
            if len(peaks) >= 9:
                break
    check: set[int] = set()
    for p in peaks:
        for d in (p - 1, p, p + 1):
            if -max_dy <= d <= max_dy:
                check.add(d)
    scored: list[tuple[float, int]] = []
    for dy in check:
        y1, y2 = max(0, -dy), min(bh, bh - dy)
        if y2 - y1 >= min_ov:
            sc = float(ImageStat.Stat(ImageChops.difference(pb.crop((0, y1, bw, y2)), cb.crop((0, y1 + dy, bw, y2 + dy)))).mean[0])
            scored.append((sc, dy))
    scored.sort(key=lambda pair: (pair[0] + abs(pair[1]) * 0.004, abs(pair[1])))
    out: list[tuple[int, float]] = []
    for sc, dy in scored:
        if sc > 24.0:
            break
        if all(abs(dy - pdy) >= 3 for pdy, _ in out):
            out.append((dy, sc))
            if len(out) >= 6:
                break
    return out


def match_anchors_frame(
    snapshot: list[tuple[Any, ...]],
    frame: Image.Image,
    previous_gray: Image.Image | None = None,
) -> tuple[list[tuple[int, int | None, bool, int]], Image.Image, int]:
    gray, gray_small, scale = _prepare_pair(frame)
    if not snapshot:
        return [], gray_small, 0
    fh = gray.height
    # Поддерживаем и 6-кортежи (совместимость со старыми тестами), и 7/8-кортежи (с orig_y и is_marker)
    norm_snap: list[tuple[int, AnchorTemplate, int, int, bool, int, int | None, bool]] = []
    for item in snapshot:
        idx, tpl, by, bh, was_vis, misses = item[0], item[1], int(item[2]), int(item[3]), bool(item[4]), int(item[5])
        orig_y = int(item[6]) if len(item) >= 7 and item[6] is not None else None
        is_marker = bool(item[7]) if len(item) >= 8 else False
        norm_snap.append((idx, tpl, by, bh, was_vis, misses, orig_y, is_marker))

    xmin = max(0, min(t.x_small for _, t, *_ in norm_snap) - 8)
    xmax = min(gray_small.width, max(t.x_small + t.gray.width for _, t, *_ in norm_snap) + 8)
    xr = (xmin, xmax) if xmax - xmin >= 12 else None

    frame_diff = float("inf")
    if previous_gray is not None and previous_gray.size == gray_small.size:
        cbox = (xr[0], int(gray_small.height * 0.08), xr[1], int(gray_small.height * 0.94)) if xr else None
        dimg = ImageChops.difference(previous_gray.crop(cbox), gray_small.crop(cbox)) if cbox else ImageChops.difference(previous_gray, gray_small)
        if dimg.getbbox() is None:
            # Карточки в grace-состоянии (vis=True и misses>0) НЕ замораживаем навсегда на статичном кадре!
            if all((v and m == 0) or (not v and m >= 3) for _i, _t, _by, _h, v, m, _oy, _mk in norm_snap):
                return [(i, by, bool(v), m) for i, _t, by, _h, v, m, _oy, _mk in norm_snap], gray_small, 0
            frame_diff = 0.0
        else:
            frame_diff = float(ImageStat.Stat(dimg).mean[0])

    visible_items = [it for it in norm_snap if it[4]]
    in_place: dict[int, tuple[int, float]] = {}
    if visible_items and frame_diff < 12.0:
        for i, tpl, by, _h, _v, _m, _oy, _mk in visible_items:
            y, s = _refine_y(gray, tpl, by, 1, dx=tpl.last_dx, allow_partial=True, require_body=False)
            if y is not None and s <= FINE_THRESHOLD:
                in_place[i] = (y, s)
        if len(in_place) == len(norm_snap):
            return [(i, in_place[i][0], True, 0) for i, *_ in norm_snap], gray_small, 0

    dy_small = 0
    dy_frame = 0
    shift_known = False
    shift_locked = False
    shift_rad = max(3, int(math.ceil(1.0 / max(scale, 1e-4))))
    if previous_gray is not None and previous_gray.size == gray_small.size:
        cands = _shift_candidates(previous_gray, gray_small, xr)
        if cands:
            probes: list[tuple[int, AnchorTemplate, int, int, bool, int, int | None, bool]] = []
            if visible_items:
                mid = len(visible_items) // 2
                for p_idx in (mid, len(visible_items) - 1, 0):
                    cand_p = visible_items[p_idx]
                    if cand_p not in probes:
                        probes.append(cand_p)
            locked = None
            best_cs = float("inf")
            if probes and scale > 0:
                for cdys, _ in cands:
                    for _pi, ptpl, pby, pbh, _pv, _pm, _poy, _pmk in probes:
                        pred = pby + int(round(cdys / scale))
                        if pred >= fh or pred + pbh <= 0:
                            continue
                        ym, sc = _refine_y(
                            gray,
                            ptpl,
                            pred,
                            shift_rad,
                            dx=ptpl.last_dx,
                            allow_partial=pred < int(fh * 0.22),
                            require_body=(cdys != 0),
                        )
                        if ym is not None and sc < best_cs - 1e-4:
                            best_cs, locked, dy_small = sc, ym - pby, cdys
                            if sc <= 0.005:
                                break
                    if best_cs <= 0.005:
                        break
            if locked is not None and best_cs <= FINE_THRESHOLD:
                dy_frame, shift_known, shift_locked, shift_rad = locked, True, True, 3
            else:
                bdys, bs = cands[0]
                zs = next((s for d, s in cands if d == 0), float("inf"))
                if bs <= 22.0 and (bdys == 0 or bs < zs * 0.85 or bs + 0.18 < zs):
                    dy_small, dy_frame, shift_known = bdys, int(round(bdys / scale)), True

    hard_change = frame_diff > 18.0
    same_page_alive = (not hard_change) and (bool(in_place) or shift_locked)

    # ---------- ПРОХОД 1: точные локальные совпадения (in_place + pred±shift_rad) ----------
    # Храним (y, vis, misses, score, via_in_place)
    resolved: dict[int, tuple[int | None, bool, int, float, bool]] = {}
    local_best: dict[int, tuple[int | None, float, int, bool]] = {}
    for idx, tpl, by, bh, was_vis, misses, orig_y, _is_mk in norm_snap:
        if idx in in_place:
            iy, isc = in_place[idx]
            resolved[idx] = (iy, True, 0, isc, True)
            continue
        pred = by + (dy_frame if shift_known else 0)
        on_screen = pred < fh and pred + bh > 0
        best_y, best_s = None, float("inf")
        if on_screen:
            rad = shift_rad if shift_known else 2
            allow_p = pred < int(fh * 0.22) or abs(dy_frame) <= 120
            req_b = bool(dy_frame != 0 or not was_vis)
            best_y, best_s = _refine_y(gray, tpl, pred, rad, dx=tpl.last_dx, allow_partial=allow_p, require_body=req_b)
            if best_y is not None and (best_s <= 0.04 or (best_s <= FINE_THRESHOLD and (best_y < int(fh * 0.22) or dy_small == 0))):
                same_page_alive = same_page_alive or (not hard_change)
                resolved[idx] = (best_y, True, 0, best_s, False)
                continue
            for dx in HORIZONTAL_OFFSETS:
                if dx == tpl.last_dx:
                    continue
                hy, hs = _refine_y(gray, tpl, pred, min(rad, 3), dx=dx, allow_partial=allow_p, require_body=req_b)
                if hy is not None and hs <= 0.04:
                    tpl.last_dx = dx
                    best_y, best_s = hy, hs
                    break
                if hy is not None and hs < best_s:
                    best_y, best_s = hy, hs
            if best_y is not None and best_s <= 0.04:
                same_page_alive = same_page_alive or (not hard_change)
                resolved[idx] = (best_y, True, 0, best_s, False)
                continue
        local_best[idx] = (best_y, best_s, pred, on_screen)

    # Вычисляем общий сдвиг страницы (page_offset = live_y - orig_y) по уже уверенно найденным карточкам
    page_offsets: list[int] = []
    for idx, _tpl, _by, _bh, _wv, _m, orig_y, is_mk in norm_snap:
        if orig_y is None or is_mk or idx not in resolved:
            continue
        ry, rvis, _rm, rsc, _rip = resolved[idx]
        if rvis and ry is not None and rsc <= 0.18:
            page_offsets.append(ry - orig_y)
    page_offset: int | None = None
    if page_offsets:
        page_offsets.sort()
        page_offset = page_offsets[len(page_offsets) // 2]

    # ---------- ПРОХОД 2: геометрически ограниченный поиск для остальных карточек ----------
    snap_by_idx = {it[0]: it for it in norm_snap}
    for idx, tpl, by, bh, was_vis, misses, orig_y, is_mk in norm_snap:
        if idx in resolved:
            continue
        best_y, best_s, pred, on_screen = local_best[idx]

        # Если соседние карточки уже дали точный сдвиг страницы — вычисляем ожидаемую позицию этой карточки
        expected_y: int | None = (orig_y + page_offset) if (orig_y is not None and page_offset is not None and not is_mk) else None
        if expected_y is not None:
            exp_on_screen = expected_y < fh + 32 and expected_y + bh > -32
            if not exp_on_screen:
                # Карточка геометрически за пределами экрана — категорически НЕ ищем её по чужим вопросам!
                resolved[idx] = (expected_y, False, misses + 1, float("inf"), False)
                continue
            hint_y: int | None = expected_y
            jump_cap: int | None = 160 if tpl.ambiguous else 240
        elif shift_locked and dy_frame != 0:
            if not on_screen:
                # При зафиксированном скролле (включая плавный <= 40px/кадр) ушедший за край вопрос НЕ ищем по всему экрану!
                resolved[idx] = (pred, False, misses + 1, float("inf"), False)
                continue
            hint_y = pred
            jump_cap = max(110, abs(dy_frame) + 70)
        elif not hard_change and dy_frame == 0 and frame_diff < 8.0:
            # Страница не скроллилась (пользователь кликнул по ответу или открыл меню)
            if not was_vis and not on_screen:
                resolved[idx] = (by, False, misses + 1, float("inf"), False)
                continue
            hint_y = by
            jump_cap = 150 if was_vis else 140
        else:
            hint_y = pred if (was_vis or shift_known) else None
            jump_cap = 180 if (shift_locked and not on_screen) else None

        moved = (
            previous_gray is None
            or frame_diff > (0.08 if not was_vis else 0.25)
            or misses < 3
            or expected_y is not None
        )
        should_search = moved and (
            was_vis
            or frame_diff >= 0.6
            or misses < 3
            or (shift_known and on_screen)
            or (expected_y is not None)
            or misses % HIDDEN_SEARCH_EVERY == 0
        )

        # Запрещаем садиться в координаты, уже занятые другой уверенной карточкой (если исходно они не пересекались)
        exclude_ys: list[tuple[int, int]] = []
        if not is_mk:
            for oidx, (oy_live, ovis, _om, osc, _oip) in resolved.items():
                if not ovis or oy_live is None or osc > 0.22:
                    continue
                o_item = snap_by_idx[oidx]
                if o_item[7]:
                    continue
                o_orig = o_item[6]
                if orig_y is not None and o_orig is not None:
                    gap = abs(orig_y - o_orig)
                    if gap < 24:
                        continue
                    margin = min(32, max(16, int(gap * 0.45)))
                else:
                    margin = 24
                exclude_ys.append((oy_live, margin))

        found: int | None = None
        found_s = float("inf")
        if should_search:
            found, found_s = _find_template_y_scored(
                gray,
                gray_small,
                tpl,
                hint_y=hint_y,
                max_jump=jump_cap,
                require_body=True,
                exclude_ys=exclude_ys,
            )
        if found is not None:
            same_page_alive = same_page_alive or (not hard_change)
            if not shift_locked and was_vis and abs(found - by) >= 6 and found_s <= 0.08:
                dy_frame = found - by
                shift_known = True
                shift_locked = True
                shift_rad = 3
            resolved[idx] = (found, True, 0, found_s, False)
            continue
        if best_y is not None and best_s <= FINE_THRESHOLD:
            same_page_alive = same_page_alive or (not hard_change)
            resolved[idx] = (best_y, True, 0, best_s, False)
            continue

        nm = misses + 1
        still_same_page = (not hard_change) and on_screen and dy_frame == 0 and frame_diff < 6.5 and best_s <= 0.45
        grace_limit = (HIDE_GRACE_MISSES + 4) if (same_page_alive and dy_frame == 0 and on_screen) else HIDE_GRACE_MISSES
        gone = (
            (not on_screen)
            or (hard_change and best_s > 0.50)
            or (not still_same_page and nm > grace_limit)
        )
        if was_vis and not gone:
            resolved[idx] = (pred, True, 0 if still_same_page else nm, best_s, False)
        else:
            fallback_y = expected_y if expected_y is not None else (pred if shift_known else by)
            resolved[idx] = (fallback_y, False, nm, float("inf"), False)

    # ---------- ПРОХОД 3: жёсткая взаимная исключительность и сохранение порядка Q1 < Q2 ----------
    # Две разные карточки ответов не могут прилипнуть к одному вопросу или поменяться местами по Y!
    answer_ids = [
        idx
        for idx, _tpl, _by, _bh, _wv, _m, orig_y, is_mk in norm_snap
        if not is_mk and orig_y is not None and idx in resolved and resolved[idx][1] and resolved[idx][0] is not None
    ]

    def _card_rank(cidx: int) -> tuple[int, float, int]:
        ry, _rv, rm, rsc, rip = resolved[cidx]
        oy = snap_by_idx[cidx][6]
        off_err = abs((int(ry) - int(oy)) - page_offset) if (page_offset is not None and ry is not None and oy is not None) else 0
        # Лучше: in_place (0 < 1), меньше misses, меньше score, ближе к page_offset
        return (0 if rip else 1, rm * 10.0 + rsc, off_err)

    ejected: set[int] = set()
    for a_i in range(len(answer_ids)):
        ia = answer_ids[a_i]
        if ia in ejected:
            continue
        for b_i in range(a_i + 1, len(answer_ids)):
            ib = answer_ids[b_i]
            if ib in ejected:
                continue
            oa = int(snap_by_idx[ia][6])
            ob = int(snap_by_idx[ib][6])
            ya = int(resolved[ia][0])  # type: ignore[arg-type]
            yb = int(resolved[ib][0])  # type: ignore[arg-type]
            orig_gap = abs(oa - ob)
            if orig_gap < 24:
                continue
            min_sep = min(28, max(14, int(orig_gap * 0.45)))
            collided = abs(ya - yb) < min_sep
            crossed = (oa + 24 < ob and ya > yb - 10) or (ob + 24 < oa and yb > ya - 10)
            if collided or crossed:
                loser = ib if _card_rank(ia) <= _card_rank(ib) else ia
                ejected.add(loser)
                l_orig = int(snap_by_idx[loser][6])
                l_by = snap_by_idx[loser][2]
                l_m = snap_by_idx[loser][5]
                l_exp = (l_orig + page_offset) if page_offset is not None else l_by
                resolved[loser] = (l_exp, False, l_m + 1, float("inf"), False)
                if loser == ia:
                    break

    results: list[tuple[int, int | None, bool, int]] = []
    for idx, *_ in norm_snap:
        ry, rvis, rm, _rsc, _rip = resolved[idx]
        results.append((idx, ry, rvis, rm))
    return results, gray_small, dy_frame


# ------------------------------------------------------------------ Card Placement


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int = 5) -> bool:
    return not (a[2] + pad <= b[0] or b[2] + pad <= a[0] or a[3] + pad <= b[1] or b[3] + pad <= a[1])


def place_card(
    box: tuple[int, int, int, int],
    card_size: tuple[int, int],
    bounds: tuple[int, int, int, int],
    *,
    occupied: list[tuple[int, int, int, int]] | None = None,
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int]:
    active = bounds
    if monitors and len(monitors) > 1:
        cx, cy = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
        for mon in monitors:
            if mon[0] <= cx < mon[2] and mon[1] <= cy < mon[3]:
                active = mon
                break
    left, top, right, bottom = active
    bx1, by1, bx2, by2 = box
    cw, ch = card_size
    gap = 10
    anchor_y = min(by2 - ch, top + 8) if (by1 < top + 8 and by2 > top + ch + 12) else by1
    candidates = [
        (bx2 + gap, anchor_y),
        (bx1 - gap - cw, anchor_y),
        (bx1, by1 - ch - gap),
        (bx1, by2 + gap),
        (right - cw - 8, anchor_y),
        (left + 8, anchor_y),
        (bx2 - cw - 6, anchor_y + 4),
    ]

    def fits(x: int, y: int) -> bool:
        return left + 4 <= x and x + cw <= right - 4 and top + 4 <= y and y + ch <= bottom - 4

    def free(x: int, y: int) -> bool:
        return not occupied or not any(_rects_overlap((x, y, x + cw, y + ch), o) for o in occupied)

    for x, y in candidates:
        ix, iy = int(x), int(y)
        if fits(ix, iy) and free(ix, iy):
            return ix, iy
    if occupied:
        for base_x, base_y in candidates[:2] + candidates[4:6]:
            ix = max(left + 4, min(int(base_x), right - cw - 4))
            for step in range(1, 5):
                for iy in (int(base_y) + step * (ch + 6), int(base_y) - step * (ch + 6)):
                    if fits(ix, iy) and free(ix, iy):
                        return ix, iy
    for x, y in candidates:
        ix, iy = int(x), int(y)
        if fits(ix, iy):
            return ix, iy
    return max(left + 4, min(int(candidates[-1][0]), right - cw - 4)), max(top + 4, min(int(candidates[-1][1]), bottom - ch - 4))


# ------------------------------------------------------------------ Modern PySide6 Floating Badge


class AnswerBadgeWidget(QtWidgets.QWidget):
    """1-bit ЧБ HUD-бейдж с ответом возле задания и кнопкой ✕ (не перехватывает фокус у окна теста)."""

    closed = QtCore.Signal()

    def __init__(self, spec: AnchorSpec, *, exclude_from_capture: bool = True, theme_name: str = "dark"):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._exclude = exclude_from_capture
        self._theme_name = theme_name

        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(10, 6, 8, 6)
        layout.setSpacing(7)

        self._accent = QtWidgets.QFrame(self)
        self._accent.setFixedSize(3, 18)
        layout.addWidget(self._accent)

        self._num = QtWidgets.QLabel(self)
        self._num.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self._num.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        layout.addWidget(self._num)

        self._text = QtWidgets.QLabel(self)
        self._text.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        layout.addWidget(self._text)

        self._close_btn = QtWidgets.QPushButton("✕", self)
        self._close_btn.setFixedSize(20, 20)
        self._close_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._close_btn.setToolTip("Убрать ответ (ПКМ по карточке тоже закрывает)")
        self._close_btn.clicked.connect(self.closed.emit)
        layout.addWidget(self._close_btn, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        self._target_num = ""
        self._target_answer = ""
        self._played_intro = False
        self._scrambler = TextScrambleGroup(self, interval_ms=46)
        self._dissolve = PixelDissolveOverlay(self, cell_size=4, theme_name=theme_name)

        self.set_theme(theme_name)
        self.set_spec(spec)

    def set_theme(self, theme_name: str) -> None:
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self._dissolve.set_theme(self._theme_name)
        p = theme.get_palette(self._theme_name)
        self._accent.setStyleSheet(f"background:{p.badge_stripe};border-radius:0px;")
        self._num.setStyleSheet(
            f"font-family:{theme.FONT_MONO};color:{p.badge_num_fg};background:{p.badge_num_bg};"
            f"border-radius:1px;padding:2px 6px;font-weight:700;font-size:11px;"
        )
        self._text.setStyleSheet(
            f"font-family:{theme.FONT_UI};color:{p.badge_text};font-weight:600;font-size:13px;"
        )
        self._close_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_MONO}; color:{p.text_secondary}; background:{p.bg_surface}; "
            f"border:1px solid {p.border}; border-radius:1px; padding:0; font-size:11px; font-weight:700; }}"
            f"QPushButton:hover {{ color:{p.accent_fg}; background:{p.accent}; border-color:{p.accent}; }}"
        )
        self.update()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.RightButton:
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def set_spec(self, spec: AnchorSpec) -> None:
        self._scrambler.finish_all()
        # В контрастном чипе слева показываем именно НОМЕР/БУКВУ ОТВЕТА (а не номер задания!), чтобы не путать на тесте
        opt = (spec.option or "").strip()
        ans = (spec.answer or "").strip()
        if not opt and ans:
            p_opt, p_rest = split_option_and_text(ans)
            if p_opt:
                opt, ans = p_opt, p_rest
        self._target_num = opt
        self._target_answer = ans
        if self._target_num:
            self._num.setText(self._target_num)
            self._num.show()
        else:
            self._num.hide()
        if self._target_answer:
            fm = QtGui.QFontMetrics(QtGui.QFont(theme.FONT_UI_NAME, 10, QtGui.QFont.Weight.DemiBold))
            need_wrap = fm.horizontalAdvance(self._target_answer) > 270
            self._text.setWordWrap(need_wrap)
            self._text.setMaximumWidth(280 if need_wrap else 1000)
            self._text.setText(self._target_answer)
            self._text.show()
        else:
            self._text.setText("")
            self._text.hide()
        # Фиксируем минимальный размер по финальному тексту, чтобы карточка не дёргалась во время перебора знаков
        self.setMinimumSize(0, 0)
        self.adjustSize()
        self.setMinimumSize(self.sizeHint())
        self._dissolve.sync_geometry()
        if self.isVisible():
            self.play_entrance_animation()

    def play_entrance_animation(self) -> None:
        # Такт 1: плавная материализация случайными пикселями (0.50с) -> Такт 2: чёткий дощёлк букв (1.05с)
        self._dissolve.play(mode="materialize", duration=0.50, cell_size=4, theme_name=self._theme_name)
        if self._target_num:
            self._scrambler.start(
                "num",
                self._target_num,
                self._num.setText,
                glyph_pool=MONO_GLYPHS,
                duration=0.76,
                delay=0.08,
                wave=0.35,
            )
        if self._target_answer:
            self._scrambler.start(
                "ans",
                self._target_answer,
                self._text.setText,
                glyph_pool=UI_GLYPHS,
                duration=1.05,
                delay=0.12,
                wave=0.45,
            )

    def set_entrance_progress(self, progress: float, *, tick: int = 4) -> None:
        self._dissolve.set_progress(min(1.0, float(progress) * 1.45), tick=tick)
        self._scrambler.set_progress(progress, tick=tick)

    def finish_entrance_animation(self) -> None:
        self._dissolve.finish()
        self._scrambler.finish_all()

    def set_exclude_capture(self, exclude: bool) -> None:
        self._exclude = exclude
        self._apply_win32()

    def _apply_win32(self) -> None:
        hwnd = int(self.winId())
        if hwnd:
            set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, False)
            set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
            set_window_capture_exclusion(hwnd, self._exclude)
            bring_to_top(hwnd)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._apply_win32()
        if not self._played_intro:
            self._played_intro = True
            self.play_entrance_animation()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.finish_entrance_animation()
        super().hideEvent(event)

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32":
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message in (0x0201, 0x0202, 0x0203, 0x0204, 0x0205):
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                        pt = QtCore.QPoint(x, y)
                        if msg.message in (0x0204, 0x0205):
                            if msg.message == 0x0204:
                                self.closed.emit()
                            return True, 0
                        br = self._close_btn.rect().translated(
                            self._close_btn.mapTo(self, QtCore.QPoint(0, 0))
                        )
                        if br.contains(pt):
                            if msg.message == 0x0201:
                                self._close_btn.setDown(True)
                            elif msg.message == 0x0202:
                                self._close_btn.setDown(False)
                                self._close_btn.click()
                        return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        super().resizeEvent(event)
        self._dissolve.sync_geometry()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme_name)
        rect = self.rect().adjusted(1, 1, -1, -1)
        p.fillRect(rect, QtGui.QColor(*pal.badge_bg_rgba))

        # 1-bit Bayer шахматный пиксельный акцент у правого края бейджа (2px блоки)
        dot_col = QtGui.QColor(245, 245, 245, 72) if pal.is_dark else QtGui.QColor(8, 8, 8, 82)
        for col_i in range(4):
            x = rect.right() - 4 - col_i * 4
            for row_i in range(rect.top() + 4, rect.bottom() - 3, 4):
                if ((col_i + row_i // 4) & 1) == 0 and (col_i < 2 or row_i > rect.center().y()):
                    p.fillRect(x, row_i, 2, 2, dot_col)

        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal.badge_border), 1.0))
        p.drawRect(rect)


class TargetMarkerWidget(QtWidgets.QWidget):
    """1-bit ЧБ рамка-прицел прямо поверх найденного элемента на чертеже/схеме/фото (центр клик-сквозной)."""

    closed = QtCore.Signal()

    TAG_H = 26
    TAG_GAP = 3
    PAD = 5

    def __init__(self, spec: AnchorSpec, *, exclude_from_capture: bool = True, theme_name: str = "dark"):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self._exclude = exclude_from_capture
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"

        self._box_rect = QtCore.QRect(self.PAD, self.PAD + self.TAG_H + self.TAG_GAP, 80, 60)
        self._tag_rect = QtCore.QRect(self.PAD, self.PAD, 140, self.TAG_H)

        self._tag_bar = QtWidgets.QWidget(self)
        tlay = QtWidgets.QHBoxLayout(self._tag_bar)
        tlay.setContentsMargins(6, 3, 4, 3)
        tlay.setSpacing(6)

        self._accent = QtWidgets.QFrame(self._tag_bar)
        self._accent.setFixedSize(3, 16)
        tlay.addWidget(self._accent)

        self._num = QtWidgets.QLabel(self._tag_bar)
        self._num.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        self._num.setSizePolicy(QtWidgets.QSizePolicy.Policy.Fixed, QtWidgets.QSizePolicy.Policy.Fixed)
        tlay.addWidget(self._num)

        self._text = QtWidgets.QLabel(self._tag_bar)
        self._text.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        tlay.addWidget(self._text, 1)

        self._close_btn = QtWidgets.QPushButton("✕", self._tag_bar)
        self._close_btn.setFixedSize(18, 18)
        self._close_btn.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)
        self._close_btn.setToolTip("Убрать маркер (ПКМ тоже закрывает)")
        self._close_btn.clicked.connect(self.closed.emit)
        tlay.addWidget(self._close_btn, 0, QtCore.Qt.AlignmentFlag.AlignVCenter)

        self._target_num = ""
        self._target_answer = ""
        self._played_intro = False
        self._scrambler = TextScrambleGroup(self, interval_ms=44)

        self.set_theme(self._theme_name)
        self.set_spec(spec)
        self.configure_box(80, 60, tag_above=True)

    def set_theme(self, theme_name: str) -> None:
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        p = theme.get_palette(self._theme_name)
        self._accent.setStyleSheet(f"background:{p.badge_stripe};border-radius:0px;")
        self._num.setStyleSheet(
            f"font-family:{theme.FONT_MONO};color:{p.badge_num_fg};background:{p.badge_num_bg};"
            f"border-radius:1px;padding:1px 5px;font-weight:700;font-size:10px;"
        )
        self._text.setStyleSheet(
            f"font-family:{theme.FONT_UI};color:{p.badge_text};font-weight:700;font-size:12px;"
        )
        self._close_btn.setStyleSheet(
            f"QPushButton {{ font-family:{theme.FONT_MONO}; color:{p.text_secondary}; background:{p.bg_surface}; "
            f"border:1px solid {p.border}; border-radius:1px; padding:0; font-size:10px; font-weight:700; }}"
            f"QPushButton:hover {{ color:{p.accent_fg}; background:{p.accent}; border-color:{p.accent}; }}"
        )
        self.update()

    def _compute_tag_width(self) -> int:
        fm_txt = QtGui.QFontMetrics(QtGui.QFont(theme.FONT_UI_NAME, 9, QtGui.QFont.Weight.Bold))
        txt_w = fm_txt.horizontalAdvance(self._target_answer or "Цель")
        num_w = 28 if self._target_num else 0
        return max(96, min(296, 6 + 3 + 6 + num_w + txt_w + 6 + 18 + 10))

    def set_spec(self, spec: AnchorSpec) -> None:
        self._scrambler.finish_all()
        self._target_num = (spec.number.zfill(2) if spec.number.isdigit() else spec.number) if spec.number else ""
        self._target_answer = spec.answer
        if self._target_num:
            self._num.setText(self._target_num)
            self._num.show()
        else:
            self._num.hide()
        self._text.setText(spec.answer)
        if self.isVisible():
            self.play_entrance_animation()

    def configure_box(self, bw: int, bh: int, *, tag_above: bool = True, box_left_offset: int = 0) -> None:
        bw = max(40, int(bw))
        bh = max(40, int(bh))
        tag_w = self._compute_tag_width()
        total_w = max(bw + box_left_offset, tag_w) + self.PAD * 2
        total_h = self.TAG_H + self.TAG_GAP + bh + self.PAD * 2
        bx = self.PAD + max(0, int(box_left_offset))
        tx = max(self.PAD, min(bx, total_w - self.PAD - tag_w))
        if tag_above:
            self._tag_rect = QtCore.QRect(tx, self.PAD, tag_w, self.TAG_H)
            self._box_rect = QtCore.QRect(bx, self.PAD + self.TAG_H + self.TAG_GAP, bw, bh)
        else:
            self._box_rect = QtCore.QRect(bx, self.PAD, bw, bh)
            self._tag_rect = QtCore.QRect(tx, self.PAD + bh + self.TAG_GAP, tag_w, self.TAG_H)

        self.resize(total_w, total_h)
        self._tag_bar.setGeometry(self._tag_rect)
        self._apply_hollow_mask()
        self.update()

    def position_for_box(
        self,
        sbox: tuple[int, int, int, int],
        bounds: tuple[int, int, int, int],
    ) -> tuple[int, int, tuple[int, int, int, int]]:
        """Рассчитать геометрию виджета-прицела точно поверх sbox и вернуть (win_x, win_y, tag_screen_rect)."""
        bl, bt, br, bb = bounds
        sx1, sy1, sx2, sy2 = sbox
        raw_w = max(1, sx2 - sx1)
        raw_h = max(1, sy2 - sy1)
        bw = max(40, min(raw_w, max(40, br - bl - 16)))
        bh = max(40, min(raw_h, max(40, bb - bt - self.TAG_H - self.TAG_GAP - 16)))
        cx = (sx1 + sx2) // 2
        cy = (sy1 + sy2) // 2
        tx1 = max(bl + 4, min(cx - bw // 2, br - bw - 4))
        ty1 = max(bt + 4, min(cy - bh // 2, bb - bh - 4))

        tag_above = (ty1 - self.TAG_H - self.TAG_GAP - self.PAD) >= bt + 2
        tag_w = self._compute_tag_width()
        min_total_w = max(bw, tag_w) + self.PAD * 2
        win_x = max(bl + 2, min(tx1 - self.PAD, br - min_total_w - 2))
        box_left_off = max(0, (tx1 - self.PAD) - win_x)

        self.configure_box(bw, bh, tag_above=tag_above, box_left_offset=box_left_off)
        if tag_above:
            win_y = max(bt + 2, ty1 - self.TAG_H - self.TAG_GAP - self.PAD)
        else:
            win_y = max(bt + 2, min(ty1 - self.PAD, bb - self.height() - 2))

        tr = self._tag_rect
        tag_screen = (win_x + tr.left(), win_y + tr.top(), win_x + tr.right() + 1, win_y + tr.bottom() + 1)
        return int(win_x), int(win_y), tag_screen

    def _apply_hollow_mask(self) -> None:
        """Оставляем кликабельным только ярлык и тонкую рамку прицела; центр чертежа на 100% клик-сквозной."""
        tag_reg = QtGui.QRegion(self._tag_rect.adjusted(-1, -1, 1, 1))
        outer = QtGui.QRegion(self._box_rect.adjusted(-3, -3, 3, 3))
        inner = QtGui.QRegion(self._box_rect.adjusted(5, 5, -5, -5))
        ring = outer.subtracted(inner) if (self._box_rect.width() > 14 and self._box_rect.height() > 14) else outer
        self.setMask(tag_reg.united(ring))

    def play_entrance_animation(self) -> None:
        if self._target_num:
            self._scrambler.start(
                "num",
                self._target_num,
                self._num.setText,
                glyph_pool=MONO_GLYPHS,
                duration=0.60,
                delay=0.04,
                wave=0.35,
            )
        if self._target_answer:
            self._scrambler.start(
                "ans",
                self._target_answer,
                self._text.setText,
                glyph_pool=UI_GLYPHS,
                duration=0.82,
                delay=0.06,
                wave=0.45,
            )

    def finish_entrance_animation(self) -> None:
        self._scrambler.finish_all()

    def set_exclude_capture(self, exclude: bool) -> None:
        self._exclude = exclude
        self._apply_win32()

    def _apply_win32(self) -> None:
        hwnd = int(self.winId())
        if hwnd:
            set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, False)
            set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
            set_window_capture_exclusion(hwnd, self._exclude)
            bring_to_top(hwnd)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        self._apply_win32()
        if not self._played_intro:
            self._played_intro = True
            self.play_entrance_animation()

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.finish_entrance_animation()
        super().hideEvent(event)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.RightButton:
            self.closed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32":
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message in (0x0201, 0x0202, 0x0203, 0x0204, 0x0205):
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                        pt = QtCore.QPoint(x, y)
                        if msg.message in (0x0204, 0x0205):
                            if msg.message == 0x0204:
                                self.closed.emit()
                            return True, 0
                        br = self._close_btn.rect().translated(
                            self._close_btn.mapTo(self, QtCore.QPoint(0, 0))
                        )
                        if br.contains(pt):
                            if msg.message == 0x0201:
                                self._close_btn.setDown(True)
                            elif msg.message == 0x0202:
                                self._close_btn.setDown(False)
                                self._close_btn.click()
                        return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme_name)

        # 1. Верхняя/нижняя 1-bit HUD-плашка с подписью цели
        tr = self._tag_rect
        p.fillRect(tr, QtGui.QColor(*pal.badge_bg_rgba))
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal.badge_border), 1.0))
        p.drawRect(tr.adjusted(0, 0, -1, -1))

        # 2. Двухконтрастная 1-bit рамка-прицел поверх объекта (чётко видна и на белом чертеже, и на чёрном CAD)
        br = self._box_rect
        main_ink = QtGui.QColor("#FFFFFF") if pal.is_dark else QtGui.QColor("#080808")
        halo_ink = QtGui.QColor("#050505") if pal.is_dark else QtGui.QColor("#FAFAFA")

        # Контрастная подложка по периметру
        p.setPen(QtGui.QPen(halo_ink, 1.0))
        p.drawRect(br.adjusted(-1, -1, 0, 0))
        p.drawRect(br.adjusted(1, 1, -2, -2))

        # Пиксельный пунктир по периметру (4px шаг)
        for x in range(br.left(), br.right() + 1, 6):
            seg = min(3, br.right() - x + 1)
            p.fillRect(x, br.top(), seg, 1, main_ink)
            p.fillRect(x, br.bottom(), seg, 1, main_ink)
        for y in range(br.top(), br.bottom() + 1, 6):
            seg = min(3, br.bottom() - y + 1)
            p.fillRect(br.left(), y, 1, seg, main_ink)
            p.fillRect(br.right(), y, 1, seg, main_ink)

        # Усиленные 2px уголки-прицелы (L-brackets) с контрастным контуром
        clen = min(15, max(8, min(br.width(), br.height()) // 3))
        x1, y1, x2, y2 = br.left(), br.top(), br.right(), br.bottom()
        corners = [
            # Верх-лево
            (x1 - 1, y1 - 1, clen + 1, 2),
            (x1 - 1, y1 - 1, 2, clen + 1),
            # Верх-право
            (x2 - clen + 1, y1 - 1, clen + 1, 2),
            (x2, y1 - 1, 2, clen + 1),
            # Низ-лево
            (x1 - 1, y2, clen + 1, 2),
            (x1 - 1, y2 - clen + 1, 2, clen + 1),
            # Низ-право
            (x2 - clen + 1, y2, clen + 1, 2),
            (x2, y2 - clen + 1, 2, clen + 1),
        ]
        for rx, ry, rw, rh in corners:
            p.fillRect(rx - 1, ry - 1, rw + 2, rh + 2, halo_ink)
        for rx, ry, rw, rh in corners:
            p.fillRect(rx, ry, rw, rh, main_ink)

        # Засечки перекрестия по серединам сторон
        mx = (x1 + x2) // 2
        my = (y1 + y2) // 2
        for rx, ry, rw, rh in (
            (mx - 1, y1 - 3, 2, 5),
            (mx - 1, y2 - 1, 2, 5),
            (x1 - 3, my - 1, 5, 2),
            (x2 - 1, my - 1, 5, 2),
        ):
            p.fillRect(rx - 1, ry - 1, rw + 2, rh + 2, halo_ink)
            p.fillRect(rx, ry, rw, rh, main_ink)


@dataclass
class _Card:
    spec: AnchorSpec
    template: AnchorTemplate | None
    bounds: tuple[int, int, int, int]
    box_frame: tuple[int, int, int, int]
    widget: AnswerBadgeWidget | TargetMarkerWidget
    orig_y: int = 0
    matched_visible: bool = True
    miss_count: int = 0
    needs_resync: bool = False
    position: tuple[int, int] | None = None


class AnchoredAnswersManager:
    """Менеджер плавающих Qt-бейджей ответов возле вопросов."""

    def __init__(self, *, enabled: bool = True, exclude_from_capture: bool = True, theme_name: str = "dark"):
        self.enabled = enabled
        self.visible = True
        self.exclude_from_capture = exclude_from_capture
        self.theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self.items: list[_Card] = []
        self._dismissed_sigs: set[tuple[str, str]] = set()
        self._generation = 0
        self._last_probe_gray: Image.Image | None = None
        self._probe_bounds: tuple[int, int, int, int] | None = None
        self._avoid_rect: tuple[int, int, int, int] | None = None

    @property
    def has_items(self) -> bool:
        return bool(self.items)

    @property
    def visible_count(self) -> int:
        return sum(1 for c in self.items if c.widget.isVisible())

    @property
    def probe_bounds(self) -> tuple[int, int, int, int] | None:
        return self._probe_bounds

    def set_avoid_rect(self, rect: tuple[int, int, int, int] | None) -> None:
        self._avoid_rect = rect

    def set_exclude_from_capture(self, exclude: bool) -> None:
        self.exclude_from_capture = exclude
        for c in self.items:
            c.widget.set_exclude_capture(exclude)

    def set_theme(self, theme_name: str) -> None:
        self.theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        for c in self.items:
            c.widget.set_theme(self.theme_name)

    def clear(self) -> None:
        for c in self.items:
            c.widget.hide()
            c.widget.deleteLater()
        self.items.clear()
        self._dismissed_sigs.clear()
        self._last_probe_gray = None
        self._probe_bounds = None
        self._generation += 1

    def dismiss_badge(self, widget: AnswerBadgeWidget | TargetMarkerWidget) -> bool:
        """Закрыть конкретную плавающую карточку или маркер по клику на её ✕."""
        for idx, c in enumerate(self.items):
            if c.widget is widget:
                self._dismissed_sigs.add((c.spec.number, c.spec.answer))
                c.widget.hide()
                c.widget.deleteLater()
                del self.items[idx]
                self._generation += 1
                self._relayout()
                return True
        return False

    def set_visible(self, visible: bool) -> None:
        self.visible = bool(visible)
        if not self.visible:
            for c in self.items:
                c.widget.hide()
                c.position = None
        else:
            self._relayout()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self.clear()

    def merge_anchors(
        self,
        specs: list[AnchorSpec],
        raw_image: Image.Image | None,
        bounds: tuple[int, int, int, int] | None,
        *,
        preserve_probe_gray: bool = False,
    ) -> int:
        if not self.enabled or not specs or raw_image is None or bounds is None:
            return 0
        if self._probe_bounds is not None and self._probe_bounds != bounds:
            self._last_probe_gray = None
        self._probe_bounds = bounds
        had_items = bool(self.items)
        self._generation += 1
        fw, fh = raw_image.size
        scale = SEARCH_WIDTH / max(1, fw)
        gray_full, gray_small, _ = _prepare_pair(raw_image)

        if not preserve_probe_gray and not had_items:
            self._dismissed_sigs.clear()
        added = 0
        for spec in specs:
            if preserve_probe_gray and (spec.number, spec.answer) in self._dismissed_sigs:
                continue
            fbox = box_to_frame_px(spec, fw, fh)
            existing = self._find_existing(spec, fbox, gray_full, bounds)
            if existing is not None:
                if (
                    existing.spec.answer != spec.answer
                    or existing.spec.option != spec.option
                    or existing.spec.number != spec.number
                ):
                    existing.spec = spec
                    existing.widget.set_spec(spec)
                    added += 1
                continue
            tpl = _build_unique_template(gray_full, gray_small, fbox, scale)
            if spec.kind == "marker":
                badge: AnswerBadgeWidget | TargetMarkerWidget = TargetMarkerWidget(
                    spec, exclude_from_capture=self.exclude_from_capture, theme_name=self.theme_name
                )
            else:
                badge = AnswerBadgeWidget(
                    spec, exclude_from_capture=self.exclude_from_capture, theme_name=self.theme_name
                )
            badge.closed.connect(lambda b=badge: self.dismiss_badge(b))
            self.items.append(
                _Card(
                    spec=spec,
                    template=tpl,
                    bounds=bounds,
                    box_frame=fbox,
                    widget=badge,
                    orig_y=fbox[1],
                    needs_resync=preserve_probe_gray or had_items,
                )
            )
            added += 1

        if added:
            self._relayout()
        if (not preserve_probe_gray and not had_items) or self._last_probe_gray is None:
            self._last_probe_gray = gray_small
        return added

    def _find_existing(
        self,
        spec: AnchorSpec,
        fbox: tuple[int, int, int, int],
        gray_full: Image.Image,
        bounds: tuple[int, int, int, int],
    ) -> _Card | None:
        num = re.sub(r"\D+", "", spec.number) or spec.number.strip().lower()
        for item in self.items:
            if item.bounds != bounds or item.template is None or item.spec.kind != spec.kind:
                continue
            inum = re.sub(r"\D+", "", item.spec.number) or item.spec.number.strip().lower()
            if inum == num:
                y, sc = _refine_y(gray_full, item.template, fbox[1], 4)
                if y is not None and sc <= FINE_THRESHOLD:
                    return item
        return None

    def match_snapshot(self):
        snap = []
        for idx, c in enumerate(self.items):
            if c.template is not None and (self._probe_bounds is None or c.bounds == self._probe_bounds):
                snap.append(
                    (
                        idx,
                        c.template,
                        c.box_frame[1],
                        c.box_frame[3] - c.box_frame[1],
                        c.matched_visible,
                        0 if c.needs_resync else c.miss_count,
                        c.orig_y,
                        c.spec.kind == "marker",
                    )
                )
        return self._generation, snap, self._last_probe_gray

    def apply_matches(self, generation: int, results: list[tuple[int, int | None, bool, int]], gray: Image.Image | None) -> None:
        if generation != self._generation:
            return
        self._last_probe_gray = gray
        by_i = {i: (y, vis, m) for i, y, vis, m in results}
        for i, c in enumerate(self.items):
            if i not in by_i:
                continue
            ny, vis, misses = by_i[i]
            c.needs_resync = False
            c.matched_visible = bool(vis and ny is not None)
            c.miss_count = misses
            if ny is not None:
                h = c.box_frame[3] - c.box_frame[1]
                c.box_frame = (c.box_frame[0], int(ny), c.box_frame[2], int(ny) + h)
            if not c.matched_visible or not self.visible:
                c.widget.hide()
                c.position = None
        if self.visible and self.enabled:
            self._relayout()

    def _relayout(self) -> None:
        if not self.visible or not self.enabled:
            return
        # Переводим физические координаты (mss/Win32) в логические DIP-координаты Qt (High-DPI 125–200% Windows)
        mons = [physical_to_logical_rect(m) for m in get_monitors()]
        occupied: list[tuple[int, int, int, int]] = []
        if self._avoid_rect is not None:
            occupied.append(self._avoid_rect)
        vis_cards = sorted(
            (c for c in self.items if c.matched_visible),
            key=lambda c: (0 if c.spec.kind == "marker" else 1, c.box_frame[1], c.box_frame[0]),
        )
        for c in vis_cards:
            dx = c.template.last_dx if c.template else 0
            bx1, by1, bx2, by2 = c.box_frame
            l, t, _r, _b = c.bounds
            sbox_phys = (bx1 + dx + l, by1 + t, bx2 + dx + l, by2 + t)
            sbox = physical_to_logical_rect(sbox_phys)
            bounds_log = physical_to_logical_rect(c.bounds)
            if isinstance(c.widget, TargetMarkerWidget):
                x, y, tag_screen = c.widget.position_for_box(sbox, bounds_log)
                occupied.append(tag_screen)
            else:
                sh = c.widget.sizeHint()
                cw, ch = max(1, c.widget.width(), sh.width()), max(1, c.widget.height(), sh.height())
                x, y = place_card(sbox, (cw, ch), bounds_log, occupied=occupied, monitors=mons)
                occupied.append((x, y, x + cw, y + ch))
            if not c.widget.isVisible():
                c.widget.move(x, y)
                c.widget.show()
                c.position = (x, y)
            elif c.position != (x, y):
                c.widget.move(x, y)
                c.position = (x, y)
