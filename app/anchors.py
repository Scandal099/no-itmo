"""Краткие ответы, привязанные к вопросам на экране.

Модель возвращает координаты вопросов на снимке (в тысячных долях), а приложение
показывает рядом с каждым вопросом отдельную карточку с ответом. Карточки являются
отдельными Tk-окнами и исключаются из захвата экрана.

Трекер использует многополосные шаблоны (шапка вопроса + средняя/нижняя части):
- наведение мыши, выбор варианта ответа или ввод текста не сбивают карточку;
- частичное перекрытие верха вопроса шапкой браузера при прокрутке не прячет карточку;
- небольшой горизонтальный сдвиг (появление скроллбара) компенсируется автоматически;
- возврат на ранее решённый вопрос (даже после прыжка/смены вкладки) снова показывает карточку;
- антимерцание (гистерезис) защищает от пропаданий на отдельных кадрах перерисовки.
"""

from __future__ import annotations

import json
import math
import re
import tkinter as tk
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageChops, ImageStat

from . import theme
from .capture import get_monitors
from .winapi import (
    WS_EX_NOACTIVATE,
    WS_EX_TRANSPARENT,
    apply_stealth,
    get_toplevel_hwnd,
    set_exstyle_flag,
)

ANCHORS_START = "<<<ANCHORS>>>"
ANCHORS_END = "<<<END_ANCHORS>>>"

# Ширина уменьшенного кадра для грубого поиска и оценки прокрутки.
SEARCH_WIDTH = 320
COARSE_MAX_SCORE = 34.0
# Пороги сравнения суб-патчей (доля изменившихся пикселей относительно «чернил»).
FINE_THRESHOLD = 0.14
PATCH_THRESHOLD = 0.14
PARTIAL_SINGLE_THRESHOLD = 0.08
PIXEL_DIFF_THRESHOLD = 28
CARD_MAX_WIDTH = 300
# Через сколько промахов скрытой карточки повторять полный поиск по экрану.
HIDDEN_SEARCH_EVERY = 3
# Сколько кадров подряд допускаем промах при незначительном изменении экрана,
# прежде чем спрятать видимую карточку (защита от мерцания при наведении/тултипах).
HIDE_GRACE_MISSES = 2
# Максимальный горизонтальный сдвиг (скроллбар/небольшое смещение окна).
MAX_HORIZONTAL_SHIFT = 24
HORIZONTAL_OFFSETS = (0, -8, 8, -16, 16, -4, 4, -12, 12, -20, 20)

_INK_MASK_LUT = [255 if value > PIXEL_DIFF_THRESHOLD else 0 for value in range(256)]

_MARKER_RE = re.compile(r"<<<\s*ANCHORS\s*>>>(.*?)(?:<<<\s*END_ANCHORS\s*>>>|\Z)", re.S | re.I)
_QUESTION_LINE_RE = re.compile(r"^(?:\*\*)?\s*(\d+)[.)]?\s*(.+?)\s*(?:\*\*)?\s*$")


@dataclass(frozen=True)
class AnchorSpec:
    """Один ответ и нормализованный прямоугольник вопроса (0..1000)."""

    number: str
    answer: str
    x: int
    y: int
    w: int
    h: int


@dataclass(frozen=True)
class AnchorPatch:
    """Горизонтальная полоса внутри вопроса (шапка, середина или низ) для устойчивого трекинга."""

    fine: Image.Image
    rel_x: int  # смещение X относительно левого края кадра (абсолютный X в исходном кадре)
    rel_y: int  # смещение Y относительно верхнего края прямоугольника вопроса
    width: int
    height: int
    ink_count: int
    small: Image.Image
    x_small: int
    is_stem: bool = False


@dataclass
class AnchorTemplate:
    """Шаблон вопроса: уменьшенный фрагмент, полноразмерный кроп и набор устойчивых полос."""

    gray: Image.Image
    scale: float
    x_small: int
    # Полный фрагмент (сохранён для совместимости и дополнительной проверки).
    fine: Image.Image
    fine_x: int
    fine_rel_y: int
    fine_width: int
    fine_height: int
    fine_ink_count: int = 1
    patches: tuple[AnchorPatch, ...] = ()
    # Кэшированный горизонтальный сдвиг, если страница немного сместилась (напр. появился скроллбар).
    last_dx: int = 0


def strip_anchor_block(text: str) -> str:
    """Убрать служебный блок с координатами из текста для отображения."""
    if not text:
        return ""
    match = _MARKER_RE.search(text)
    if match is None:
        return text.rstrip()
    cleaned = text[: match.start()] + text[match.end() :]
    return cleaned.rstrip()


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
    # Сначала пытаемся декодировать массив целиком, если перед ним был лишний текст.
    for index, char in enumerate(block):
        if char not in "[{":
            continue
        try:
            value, _end = decoder.raw_decode(block[index:])
            if isinstance(value, list):
                return value
            if isinstance(value, dict):
                # Если пришёл объект-обёртка {"items": [...]}, возвращаем его;
                # если одиночный элемент незакрытого массива — соберём все объекты ниже.
                for wrapper_key in ("items", "anchors", "questions", "boxes", "data"):
                    if isinstance(value.get(wrapper_key), list):
                        return value
                break
        except ValueError:
            continue

    # Инкрементальный разбор во время стриминга: достаём каждый уже закрытый {...}
    # из ещё не дописанного JSON-массива, чтобы карточки появлялись по одной мгновенно!
    objects: list[dict[str, Any]] = []
    pos = 0
    length = len(block)
    while pos < length:
        brace = block.find("{", pos)
        if brace < 0:
            break
        try:
            obj, end = decoder.raw_decode(block, brace)
        except ValueError:
            # Последний объект ещё не дописан потоком.
            break
        if isinstance(obj, dict):
            objects.append(obj)
        pos = max(brace + 1, end)
    return objects if objects else None


def _extract_quick_answers(text: str) -> dict[str, str]:
    """Запасной разбор блока «Ответы», если модель не продублировала текст в JSON."""
    answers: dict[str, str] = {}
    in_answers = False
    for line in text.splitlines():
        stripped = line.strip()
        lowered = stripped.lower()
        if ("ответы" in lowered or "answers" in lowered) and (
            stripped.startswith("#") or stripped.startswith("**") or ":" in stripped
        ):
            in_answers = True
            continue
        if not in_answers:
            continue
        if not stripped:
            break
        if "пояснен" in lowered or "explanation" in lowered:
            break
        match = _QUESTION_LINE_RE.match(stripped)
        if match:
            number = match.group(1)
            answer = match.group(2).strip().strip("*").strip()
            if answer:
                answers[number] = answer[:200]
    return answers


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _raw_box(item: dict[str, Any]) -> tuple[float, float, float, float] | None:
    """Достать прямоугольник из объекта в одном из поддерживаемых форматов."""
    # Нативный формат Gemini: box_2d = [ymin, xmin, ymax, xmax]
    box_2d = item.get("box_2d")
    if isinstance(box_2d, (list, tuple)) and len(box_2d) >= 4:
        values = [_as_float(v) for v in box_2d[:4]]
        if not any(v is None for v in values):
            ymin, xmin, ymax, xmax = values  # type: ignore[misc]
            return float(xmin), float(ymin), float(xmax - xmin), float(ymax - ymin)

    raw = item.get("bbox", item.get("box"))
    if isinstance(raw, (list, tuple)) and len(raw) >= 4:
        values = [_as_float(v) for v in raw[:4]]
        if any(v is None for v in values):
            return None
        x, y, w, h = values  # type: ignore[misc]
        return float(x), float(y), float(w), float(h)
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
    if w is None or h is None:
        return None
    return float(x), float(y), float(w), float(h)


def parse_anchors(
    text: str, image_dims: tuple[int, int] | None = None
) -> tuple[str, list[AnchorSpec]]:
    """Вернуть (чистый текст ответа, список AnchorSpec).

    Служебный блок вырезается из текста всегда, даже если JSON в нём битый или
    ещё не дописан в потоке. Поддерживает форматы 0..1000, 0..100 (%), 0..1
    и абсолютные пиксели (если переданы image_dims).
    """
    if not text:
        return "", []
    match = _MARKER_RE.search(text)
    if match is None:
        return text.rstrip(), []

    clean_text = strip_anchor_block(text)
    data = _decode_json_block(match.group(1))
    items: list[Any]
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = []
        for key in ("items", "anchors", "questions", "boxes", "data"):
            candidate = data.get(key)
            if isinstance(candidate, list):
                items = candidate
                break
    else:
        items = []

    quick_answers = _extract_quick_answers(clean_text)
    raw_specs: list[tuple[str, str, tuple[float, float, float, float]]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        number = item.get("n", item.get("number", item.get("id", item.get("question", ""))))
        number = str(number).strip()
        answer = item.get("answer", item.get("a", item.get("text", item.get("value", ""))))
        answer = str(answer).strip()
        if not answer and number in quick_answers:
            answer = quick_answers[number]
        if not answer:
            continue
        box = _raw_box(item)
        if box is None:
            continue
        raw_specs.append((number, answer, box))

    if not raw_specs:
        return clean_text, []

    max_x = max(x + w for _n, _a, (x, _y, w, _h) in raw_specs)
    max_y = max(y + h for _n, _a, (_x, y, _w, h) in raw_specs)
    max_value = max(max_x, max_y)

    scale_x = 1.0
    scale_y = 1.0
    if 0 < max_value <= 1.0:
        scale_x = scale_y = 1000.0
    elif 0 < max_value <= 100.0:
        scale_x = scale_y = 10.0
    elif max_value > 1005.0 and image_dims is not None and image_dims[0] > 0 and image_dims[1] > 0:
        # Модель выдала координаты в пикселях отправленного изображения.
        scale_x = 1000.0 / float(image_dims[0])
        scale_y = 1000.0 / float(image_dims[1])

    anchors: list[AnchorSpec] = []
    for number, answer, (x, y, w, h) in raw_specs:
        x0 = max(0.0, min(1000.0, x * scale_x))
        y0 = max(0.0, min(1000.0, y * scale_y))
        x1 = max(0.0, min(1000.0, (x + w) * scale_x))
        y1 = max(0.0, min(1000.0, (y + h) * scale_y))
        if x1 <= x0 or y1 <= y0:
            continue
        anchors.append(
            AnchorSpec(
                number=number,
                answer=answer[:200],
                x=int(round(x0)),
                y=int(round(y0)),
                w=int(round(x1 - x0)),
                h=int(round(y1 - y0)),
            )
        )
    return clean_text, anchors


def box_to_frame_px(box: AnchorSpec, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
    """Перевести нормализованный прямоугольник (0..1000) в пиксели кадра."""
    x1 = int(round(box.x / 1000.0 * frame_width))
    y1 = int(round(box.y / 1000.0 * frame_height))
    x2 = int(round((box.x + box.w) / 1000.0 * frame_width))
    y2 = int(round((box.y + box.h) / 1000.0 * frame_height))
    x1 = max(0, min(frame_width - 1, x1))
    y1 = max(0, min(frame_height - 1, y1))
    x2 = max(x1 + 1, min(frame_width, x2))
    y2 = max(y1 + 1, min(frame_height, y2))
    return x1, y1, x2, y2


def frame_box_to_screen(
    frame_box: tuple[int, int, int, int], bounds: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    left, top, _right, _bottom = bounds
    return frame_box[0] + left, frame_box[1] + top, frame_box[2] + left, frame_box[3] + top


def _trim_crop_to_ink(crop: Image.Image) -> tuple[Image.Image, int, int, int]:
    """Обрезать серый фрагмент до «чернил» и вернуть (кроп, dx, dy, ink_count)."""
    histogram = crop.histogram()
    background = max(range(256), key=lambda value: histogram[value])
    diff_from_bg = ImageChops.difference(crop, Image.new("L", crop.size, background))
    ink_box = diff_from_bg.point(_INK_MASK_LUT).getbbox()
    dx = 0
    dy = 0
    if ink_box is not None:
        pad = 2
        bx1 = max(0, ink_box[0] - pad)
        by1 = max(0, ink_box[1] - pad)
        bx2 = min(crop.width, ink_box[2] + pad)
        by2 = min(crop.height, ink_box[3] + pad)
        if bx2 - bx1 >= 4 and by2 - by1 >= 3:
            crop = crop.crop((bx1, by1, bx2, by2))
            dx = bx1
            dy = by1
            histogram = crop.histogram()
            background = max(range(256), key=lambda value: histogram[value])
    ink_count = sum(
        count
        for value, count in enumerate(histogram)
        if abs(value - background) > PIXEL_DIFF_THRESHOLD
    )
    return crop, dx, dy, max(1, ink_count)


def _make_patch(
    crop: Image.Image,
    base_x: int,
    base_rel_y: int,
    slice_top: int,
    slice_bottom: int,
    scale: float,
    *,
    is_stem: bool = False,
) -> AnchorPatch | None:
    if slice_bottom - slice_top < 8:
        return None
    sub = crop.crop((0, slice_top, crop.width, slice_bottom))
    trimmed, dx, dy, ink_count = _trim_crop_to_ink(sub)
    if trimmed.width < 6 or trimmed.height < 5 or ink_count < 20:
        return None
    tw = max(2, int(round(trimmed.width * scale)))
    th = max(2, int(round(trimmed.height * scale)))
    small = trimmed.resize((tw, th), Image.Resampling.BOX)
    abs_x = base_x + dx
    rel_y = base_rel_y + slice_top + dy
    return AnchorPatch(
        fine=trimmed,
        rel_x=abs_x,
        rel_y=rel_y,
        width=trimmed.width,
        height=trimmed.height,
        ink_count=ink_count,
        small=small,
        x_small=int(round(abs_x * scale)),
        is_stem=is_stem,
    )


def build_template(
    raw_image: Image.Image,
    frame_box: tuple[int, int, int, int],
    scale: float,
) -> tuple[AnchorTemplate | None, int]:
    """Вырезать многополосный шаблон вопроса из исходного кадра.

    Возвращает (шаблон, offset_y), где offset_y — смещение верхнего края шаблона
    относительно верхнего края прямоугольника вопроса в пикселях кадра.
    """
    x1, y1, x2, y2 = frame_box
    width = x2 - x1
    height = y2 - y1
    if width < 8 or height < 8:
        return None, 0
    margin_x = min(max(2, int(width * 0.03)), max(0, width // 4))
    margin_y = min(max(2, int(height * 0.03)), max(0, height // 4))
    cx1 = x1 + margin_x
    cy1 = y1 + margin_y
    cx2 = x2 - margin_x
    cy2 = y2 - margin_y
    if cx2 - cx1 < 4 or cy2 - cy1 < 4:
        cx1, cy1, cx2, cy2 = x1, y1, x2, y2

    crop = raw_image.crop((cx1, cy1, cx2, cy2)).convert("L")
    crop, dx, dy, ink_count = _trim_crop_to_ink(crop)
    cx1 += dx
    cy1 += dy
    cx2 = cx1 + crop.width
    cy2 = cy1 + crop.height

    tw = max(1, int(round(crop.width * scale)))
    th = max(1, int(round(crop.height * scale)))
    if tw < 4 or th < 3:
        return None, 0
    small = crop.resize((tw, th), Image.Resampling.BOX)

    rel_y = cy1 - y1
    ch = crop.height
    patches: list[AnchorPatch] = []
    if ch >= 64:
        # 1) Шапка/формулировка вопроса (верхние ~38%): не меняется при выборе вариантов.
        stem_h = max(24, min(110, int(round(ch * 0.38))))
        p_top = _make_patch(crop, cx1, rel_y, 0, stem_h, scale, is_stem=True)
        if p_top is not None:
            patches.append(p_top)
        # 2) Средняя полоса: спасает, если верх вопроса ушёл под шапку браузера.
        mid_top = max(stem_h - 6, int(round(ch * 0.34)))
        mid_bot = min(ch, max(mid_top + 24, int(round(ch * 0.72))))
        p_mid = _make_patch(crop, cx1, rel_y, mid_top, mid_bot, scale, is_stem=False)
        if p_mid is not None:
            patches.append(p_mid)
        # 3) Нижняя полоса для высоких вопросов: держит карточку при глубокой прокрутке.
        if ch >= 115:
            bot_top = max(mid_bot - 8, int(round(ch * 0.64)))
            p_bot = _make_patch(crop, cx1, rel_y, bot_top, ch, scale, is_stem=False)
            if p_bot is not None:
                patches.append(p_bot)

    if not patches:
        patches.append(
            AnchorPatch(
                fine=crop,
                rel_x=cx1,
                rel_y=rel_y,
                width=crop.width,
                height=crop.height,
                ink_count=ink_count,
                small=small,
                x_small=int(round(cx1 * scale)),
                is_stem=True,
            )
        )

    template = AnchorTemplate(
        gray=small,
        scale=scale,
        x_small=int(round(cx1 * scale)),
        fine=crop,
        fine_x=cx1,
        fine_rel_y=rel_y,
        fine_width=cx2 - cx1,
        fine_height=cy2 - cy1,
        fine_ink_count=ink_count,
        patches=tuple(patches),
    )
    return template, rel_y


def prepare_search_frame(frame: Image.Image) -> tuple[Image.Image, float]:
    """Уменьшить текущий кадр до серой картинки фиксированной ширины."""
    scale = SEARCH_WIDTH / max(1, frame.width)
    sw = max(1, int(round(frame.width * scale)))
    sh = max(1, int(round(frame.height * scale)))
    gray = frame if frame.mode == "L" else frame.convert("L")
    small = gray.resize((sw, sh), Image.Resampling.BOX)
    return small, scale


def _prepare_frame_pair(frame: Image.Image) -> tuple[Image.Image, Image.Image, float]:
    """Вернуть (полный серый кадр, уменьшенный серый кадр, scale) за одну конвертацию."""
    scale = SEARCH_WIDTH / max(1, frame.width)
    sw = max(1, int(round(frame.width * scale)))
    sh = max(1, int(round(frame.height * scale)))
    gray_full = frame if frame.mode == "L" else frame.convert("L")
    gray_small = gray_full.resize((sw, sh), Image.Resampling.BOX)
    return gray_full, gray_small, scale


def _coarse_candidates_for_patch(
    gray_small: Image.Image,
    tpl_small: Image.Image,
    x_small: int,
    rel_y: int,
    scale: float,
    limit: int = 6,
) -> list[tuple[float, int]]:
    """Быстрый грубый поиск по вертикали (шаг 2 + уточнение ±1) -> [(score, box_y)]."""
    sw, sh = gray_small.size
    tw, th = tpl_small.size
    if x_small < 0 or x_small + tw > sw or th > sh or tw <= 0 or th <= 0:
        return []
    max_y = sh - th
    if max_y < 0:
        return []

    # Шаг 2 ускоряет перебор в 2 раза; потом уточняем ±1 вокруг лучших пиков.
    coarse_step = 2 if max_y >= 8 else 1
    scored: list[tuple[float, int]] = []
    for y in range(0, max_y + 1, coarse_step):
        crop = gray_small.crop((x_small, y, x_small + tw, y + th))
        score = float(ImageStat.Stat(ImageChops.difference(crop, tpl_small)).mean[0])
        scored.append((score, y))
    if not scored:
        return []
    scored.sort(key=lambda pair: pair[0])
    if scored[0][0] > COARSE_MAX_SCORE + 8.0:
        return []

    # Уточняем ±1 около лучших позиций.
    refined: dict[int, float] = {}
    for _score, y in scored[: max(limit * 3, 12)]:
        for yy in range(max(0, y - 1), min(max_y, y + 1) + 1):
            if yy in refined:
                continue
            crop = gray_small.crop((x_small, yy, x_small + tw, yy + th))
            refined[yy] = float(ImageStat.Stat(ImageChops.difference(crop, tpl_small)).mean[0])
    ranked = sorted((s, y) for y, s in refined.items())
    if not ranked or ranked[0][0] > COARSE_MAX_SCORE:
        return []

    picked: list[tuple[float, int]] = []
    min_sep = max(1, th // 2)
    best_s = ranked[0][0]
    for score, y_small in ranked:
        if score > max(COARSE_MAX_SCORE, best_s + 12.0):
            break
        if any(abs(y_small - prev_y) < min_sep for _ps, prev_y in picked):
            continue
        box_y = int(round(y_small / scale)) - rel_y
        picked.append((score, box_y))
        if len(picked) >= limit:
            break
    return picked


def _patch_fine_score(
    frame_gray: Image.Image, patch: AnchorPatch, box_y: int, dx: int = 0
) -> float | None:
    """Доля изменившихся пикселей патча относительно числа его «чернил»."""
    px = patch.rel_x + dx
    py = box_y + patch.rel_y
    pw = patch.width
    ph = patch.height
    if px < 0 or py < 0 or px + pw > frame_gray.width or py + ph > frame_gray.height:
        return None
    crop = frame_gray.crop((px, py, px + pw, py + ph))
    if crop.mode != "L":
        crop = crop.convert("L")
    if crop.size != patch.fine.size:
        crop = crop.resize(patch.fine.size, Image.Resampling.BOX)
    diff = ImageChops.difference(crop, patch.fine)
    changed = sum(diff.histogram()[PIXEL_DIFF_THRESHOLD:])
    return changed / max(patch.ink_count, 220)


def _fine_score(
    frame: Image.Image,
    template: AnchorTemplate,
    box_y: int,
    *,
    dx: int = 0,
    allow_partial: bool = True,
) -> float | None:
    """Устойчивая оценка совпадения вопроса на позиции (box_y, dx).

    - Если совпала верхняя полоса (текст вопроса), наведение/выбор ответа ниже не мешает.
    - Если верх вопроса ушёл под шапку браузера, совпадение средней/нижней полосы держит карточку.
    - При разных вопросах с одинаковыми вариантами ответа совпадение шапки всегда побеждает.
    """
    frame_gray = frame if frame.mode == "L" else frame.convert("L")
    patches = template.patches
    if not patches:
        x = template.fine_x + dx
        y = box_y + template.fine_rel_y
        w = template.fine_width
        h = template.fine_height
        if x < 0 or y < 0 or x + w > frame_gray.width or y + h > frame_gray.height:
            return None
        crop = frame_gray.crop((x, y, x + w, y + h))
        if crop.size != template.fine.size:
            crop = crop.resize(template.fine.size, Image.Resampling.BOX)
        diff = ImageChops.difference(crop, template.fine)
        changed = sum(diff.histogram()[PIXEL_DIFF_THRESHOLD:])
        return changed / max(template.fine_ink_count, 400)

    visible: list[tuple[AnchorPatch, float]] = []
    for patch in patches:
        score = _patch_fine_score(frame_gray, patch, box_y, dx=dx)
        if score is not None:
            visible.append((patch, score))
    if not visible:
        return None

    good = [(p, s) for p, s in visible if s <= PATCH_THRESHOLD]
    if not good:
        return min(s for _p, s in visible)

    stem_scores = [s for p, s in visible if p.is_stem]
    stem_matched = bool(stem_scores and stem_scores[0] <= PATCH_THRESHOLD)
    best_good = min(s for _p, s in good)

    # Если совпала шапка (текст вопроса), это максимально надёжное совпадение.
    if stem_matched:
        stem_score = stem_scores[0]
        if len(good) >= 2:
            # Вес шапки доминирует, чтобы одинаковые варианты ответа у соседних вопросов не размывали отличие.
            other_best = min(s for p, s in good if not p.is_stem)
            return 0.90 * stem_score + 0.10 * other_best
        return stem_score + 0.01

    # Шапка перекрыта (например, ушла под верхнюю панель браузера): допускаем
    # совпадение по средней/нижней полосам только если allow_partial=True.
    if allow_partial and (len(good) >= 2 or best_good <= PARTIAL_SINGLE_THRESHOLD):
        return best_good + 0.05
    return best_good + 0.25


def _refine_around_y(
    frame_gray: Image.Image,
    template: AnchorTemplate,
    center_y: int,
    radius: int,
    *,
    dx: int = 0,
    allow_partial: bool = True,
) -> tuple[int | None, float]:
    """Двухступенчатое уточнение Y без мёртвых зон (шаг 2 -> шаг 1 вокруг лучшего)."""
    best_y: int | None = None
    best_score = float("inf")
    if radius <= 3:
        for delta in range(-radius, radius + 1):
            y = center_y + delta
            score = _fine_score(frame_gray, template, y, dx=dx, allow_partial=allow_partial)
            if score is not None and score < best_score:
                best_score = score
                best_y = y
        return best_y, best_score

    # Проход с шагом 2 покрывает весь радиус (даже на 4K/двух мониторах),
    # затем уточняем ±1 вокруг лучшей точки.
    for delta in range(-radius, radius + 1, 2):
        y = center_y + delta
        score = _fine_score(frame_gray, template, y, dx=dx, allow_partial=allow_partial)
        if score is not None and score < best_score:
            best_score = score
            best_y = y
    if best_y is not None:
        for delta in (-1, 1):
            y = best_y + delta
            score = _fine_score(frame_gray, template, y, dx=dx, allow_partial=allow_partial)
            if score is not None and score < best_score:
                best_score = score
                best_y = y
    return best_y, best_score


def _try_horizontal_match(
    frame_gray: Image.Image,
    template: AnchorTemplate,
    center_y: int,
    y_radius: int,
    *,
    allow_partial: bool = True,
) -> tuple[int | None, int, float]:
    """Попробовать текущий dx, а при промахе — небольшие горизонтальные сдвиги."""
    first_dx = template.last_dx
    best_y, best_score = _refine_around_y(
        frame_gray, template, center_y, y_radius, dx=first_dx, allow_partial=allow_partial
    )
    if best_y is not None and best_score <= FINE_THRESHOLD:
        return best_y, first_dx, best_score

    best_dx = first_dx
    for dx in HORIZONTAL_OFFSETS:
        if dx == first_dx:
            continue
        y, score = _refine_around_y(
            frame_gray, template, center_y, min(y_radius, 3), dx=dx, allow_partial=allow_partial
        )
        if y is not None and score < best_score:
            best_score = score
            best_y = y
            best_dx = dx
            if best_score <= FINE_THRESHOLD * 0.6:
                break
    return best_y, best_dx, best_score


def find_template_box_y(
    frame: Image.Image,
    gray_small: Image.Image,
    template: AnchorTemplate,
    limit: int = 6,
) -> int | None:
    """Найти верхнюю границу прямоугольника вопроса на текущем кадре (без мёртвых зон)."""
    frame_gray = frame if frame.mode == "L" else frame.convert("L")
    # Радиус перекрывает полный шаг квантования 1/scale на любом разрешении (1080p/1440p/4K/2 монитора).
    y_radius = max(4, int(math.ceil(1.0 / max(template.scale, 1e-4))) + 1)

    candidate_ys: list[int] = []
    # Сначала ищем по самой надёжной полосе (шапка вопроса), затем — по средней (если шапка перекрыта).
    search_sources: list[tuple[Image.Image, int, int]] = []
    if template.patches:
        for patch in template.patches[:2]:
            search_sources.append((patch.small, patch.x_small, patch.rel_y))
    else:
        search_sources.append((template.gray, template.x_small, template.fine_rel_y))

    dx_small = int(round(template.last_dx * template.scale))
    for small_tpl, x_sm, rel_y in search_sources:
        for _score, box_y in _coarse_candidates_for_patch(
            gray_small, small_tpl, x_sm + dx_small, rel_y, template.scale, limit=limit
        ):
            if not any(abs(box_y - prev) < 12 for prev in candidate_ys):
                candidate_ys.append(box_y)

    if not candidate_ys and template.last_dx != 0:
        for small_tpl, x_sm, rel_y in search_sources[:1]:
            for _score, box_y in _coarse_candidates_for_patch(
                gray_small, small_tpl, x_sm, rel_y, template.scale, limit=limit
            ):
                if not any(abs(box_y - prev) < 12 for prev in candidate_ys):
                    candidate_ys.append(box_y)

    if not candidate_ys:
        return None

    best_y: int | None = None
    best_dx = template.last_dx
    best_score = float("inf")
    top_clip_limit = int(frame_gray.height * 0.22)
    for coarse_y in candidate_ys:
        # Частичное совпадение (без шапки) разрешаем в полном поиске только в верхней
        # зоне (под шапкой браузера), чтобы карточка не прыгала на другой вопрос с теми же вариантами.
        allow_part = coarse_y < top_clip_limit
        y, score = _refine_around_y(
            frame_gray, template, coarse_y, y_radius, dx=template.last_dx, allow_partial=allow_part
        )
        if y is not None and score < best_score:
            best_score = score
            best_y = y
            best_dx = template.last_dx
            if best_score <= 0.002:
                break

    # Если при текущем dx не нашлось — пробуем горизонтальные сдвиги (например, появился скроллбар).
    if best_y is None or best_score > FINE_THRESHOLD:
        for coarse_y in candidate_ys[:4]:
            allow_part = coarse_y < top_clip_limit
            y, dx, score = _try_horizontal_match(
                frame_gray, template, coarse_y, y_radius, allow_partial=allow_part
            )
            if y is not None and score < best_score:
                best_score = score
                best_y = y
                best_dx = dx
                if best_score <= 0.005:
                    break

    if best_y is None or best_score > FINE_THRESHOLD:
        return None
    template.last_dx = best_dx
    return best_y


def _estimate_vertical_shift_candidates(
    previous_gray: Image.Image,
    current_gray: Image.Image,
    x_range: tuple[int, int] | None = None,
    limit: int = 4,
) -> list[tuple[int, float]]:
    """Вернуть несколько лучших кандидатов вертикального сдвига [(dy_small, score_2d), ...]."""
    if previous_gray.size != current_gray.size:
        return []
    width, height = previous_gray.size
    if width <= 0 or height <= 0:
        return []

    band_top = int(height * 0.14)
    band_bottom = max(band_top + 8, int(height * 0.92))
    if x_range is not None:
        bx1 = max(0, min(width - 8, x_range[0]))
        bx2 = max(bx1 + 8, min(width, x_range[1]))
    else:
        bx1, bx2 = 0, width

    previous_band = previous_gray.crop((bx1, band_top, bx2, band_bottom))
    current_band = current_gray.crop((bx1, band_top, bx2, band_bottom))
    bw, band_height = previous_band.size
    max_dy = max(1, int(band_height * 0.8))
    min_overlap = max(8, band_height // 8)

    cols = min(8, max(2, bw))
    prev_sig = previous_band.resize((cols, band_height), Image.Resampling.BOX).tobytes()
    curr_sig = current_band.resize((cols, band_height), Image.Resampling.BOX).tobytes()

    coarse_candidates: list[tuple[float, int]] = []
    for dy in range(-max_dy, max_dy + 1):
        y1 = max(0, -dy)
        y2 = min(band_height, band_height - dy)
        overlap = y2 - y1
        if overlap < min_overlap:
            continue
        p_start = y1 * cols
        c_start = (y1 + dy) * cols
        span = overlap * cols
        p_slice = prev_sig[p_start : p_start + span]
        c_slice = curr_sig[c_start : c_start + span]
        diff_sum = sum(abs(a - b) for a, b in zip(p_slice, c_slice))
        coarse_candidates.append((diff_sum / span, dy))

    if not coarse_candidates:
        return []
    coarse_candidates.sort(key=lambda pair: pair[0])

    # Берём непересекающиеся локальные минимумы (чтобы в топ попали И реальный сдвиг, И возможные периодические).
    peaks: list[int] = [0]
    for _s, dy in coarse_candidates:
        if all(abs(dy - p) >= 3 for p in peaks):
            peaks.append(dy)
            if len(peaks) >= max(limit * 2, 10):
                break

    to_check: set[int] = set()
    for p in peaks:
        for d in (p - 1, p, p + 1):
            if -max_dy <= d <= max_dy:
                to_check.add(d)

    def score_at(dy: int) -> float | None:
        y1 = max(0, -dy)
        y2 = min(band_height, band_height - dy)
        if y2 - y1 < min_overlap:
            return None
        first = previous_band.crop((0, y1, bw, y2))
        second = current_band.crop((0, y1 + dy, bw, y2 + dy))
        return float(ImageStat.Stat(ImageChops.difference(first, second)).mean[0])

    scored_2d: list[tuple[float, int]] = []
    for dy in to_check:
        score = score_at(dy)
        if score is not None:
            scored_2d.append((score, dy))
    scored_2d.sort(key=lambda pair: (pair[0] + abs(pair[1]) * 0.04, abs(pair[1])))

    picked: list[tuple[int, float]] = []
    for score, dy in scored_2d:
        if score > 24.0:
            break
        if all(abs(dy - prev_dy) >= 3 for prev_dy, _ps in picked):
            picked.append((dy, score))
            if len(picked) >= limit:
                break
    return picked


def estimate_vertical_shift(
    previous_gray: Image.Image,
    current_gray: Image.Image,
    x_range: tuple[int, int] | None = None,
) -> tuple[int, bool]:
    """Быстро оценить вертикальный сдвиг прокрутки между двумя уменьшенными кадрами.

    Возвращает (сдвиг в пикселях уменьшенного кадра, уверенность). Сдвиг
    положительный, если содержимое страницы поехало вниз (прокрутка вверх).
    """
    candidates = _estimate_vertical_shift_candidates(previous_gray, current_gray, x_range=x_range, limit=4)
    if not candidates:
        return 0, False
    best_dy, best_score = candidates[0]
    zero_scores = [s for dy, s in candidates if dy == 0]
    zero_score = zero_scores[0] if zero_scores else float("inf")
    confident = best_score <= 22.0 and (best_dy == 0 or best_score + 0.4 < zero_score)
    if not confident:
        return 0, False
    return best_dy, True


def match_anchors_frame(
    snapshot: list[tuple[int, AnchorTemplate, int, int, bool, int]],
    frame: Image.Image,
    previous_gray: Image.Image | None = None,
) -> tuple[list[tuple[int, int | None, bool, int]], Image.Image, int]:
    """Найти вопросы на кадре с учётом прокрутки, наведений, кликов и частичного перекрытия.

    snapshot: (индекс, шаблон, текущий y прямоугольника, высота, был_виден, промахов).
    Возвращает (результаты, серый уменьшенный кадр, сдвиг в пикселях кадра).
    Каждый результат — (индекс, новый y прямоугольника или None, виден ли вопрос, промахов).
    """
    if not snapshot:
        gray_small, _scale = prepare_search_frame(frame)
        return [], gray_small, 0

    frame_gray, gray_small, scale = _prepare_frame_pair(frame)
    frame_height = frame_gray.height

    # Область по X, в которой реально находятся отслеживаемые вопросы (игнорируем сайдбары/другие окна).
    x_min = max(0, min(tpl.x_small for _i, tpl, _y, _h, _v, _m in snapshot) - 8)
    x_max = min(
        gray_small.width,
        max(tpl.x_small + tpl.gray.width for _i, tpl, _y, _h, _v, _m in snapshot) + 8,
    )
    x_range = (x_min, x_max) if x_max - x_min >= 12 else None

    frame_diff = float("inf")
    if previous_gray is not None and previous_gray.size == gray_small.size:
        if x_range is not None:
            band_top = int(gray_small.height * 0.08)
            band_bot = max(band_top + 4, int(gray_small.height * 0.94))
            crop_box = (x_range[0], band_top, x_range[1], band_bot)
            diff_img = ImageChops.difference(previous_gray.crop(crop_box), gray_small.crop(crop_box))
        else:
            diff_img = ImageChops.difference(previous_gray, gray_small)
        if diff_img.getbbox() is None:
            # Колонка вопросов не изменилась ни на пиксель (часы/таймер в стороне не мешают!).
            unchanged = [
                (index, box_y, bool(was_visible), miss_count)
                for index, _template, box_y, _height, was_visible, miss_count in snapshot
            ]
            return unchanged, gray_small, 0
        frame_diff = float(ImageStat.Stat(diff_img).mean[0])

    # Быстрый путь #1: проверяем видимые карточки прямо на их текущем месте (±1 px).
    # Если экран не прокручивался (пользователь читает или навёл курсор), пропускаем
    # оценку прокрутки и тяжёлый поиск — < 2 мс на кадр!
    in_place_results: dict[int, tuple[int, float]] = {}
    visible_items = [item for item in snapshot if item[4]]
    if visible_items and frame_diff < 12.0:
        all_stayed = True
        for index, template, box_y, _box_height, _was_visible, _miss_count in visible_items:
            best_y, best_score = _refine_around_y(
                frame_gray, template, box_y, radius=1, dx=template.last_dx, allow_partial=True
            )
            if best_y is not None and best_score <= FINE_THRESHOLD:
                in_place_results[index] = (best_y, best_score)
            else:
                all_stayed = False
                break
        if all_stayed and len(in_place_results) == len(snapshot):
            fast_out = [
                (index, in_place_results[index][0], True, 0)
                for index, _t, _y, _h, _v, _m in snapshot
            ]
            return fast_out, gray_small, 0

    dy_small = 0
    shift_known = False
    dy_frame = 0
    shift_radius = max(3, int(math.ceil(1.0 / max(scale, 1e-4))))
    if previous_gray is not None and previous_gray.size == gray_small.size:
        shift_candidates = _estimate_vertical_shift_candidates(
            previous_gray, gray_small, x_range=x_range, limit=4
        )
        if shift_candidates:
            # Проверяем топ-кандидаты сдвига на полноразмерной видимой карточке:
            # точное совпадение шапки вопроса мгновенно находит сдвиг с точностью 1 px
            # и исключает ложные «периодические» прыжки на соседний вопрос!
            probe_item = visible_items[len(visible_items) // 2] if visible_items else None
            locked_dy_frame: int | None = None
            if probe_item is not None and scale > 0:
                _pi, p_tpl, p_box_y, p_box_h, _pv, _pm = probe_item
                best_cand_score = float("inf")
                for cand_dy_small, _cand_s in shift_candidates:
                    cand_dy_px = int(round(cand_dy_small / scale))
                    pred_y = p_box_y + cand_dy_px
                    if pred_y >= frame_height or pred_y + p_box_h <= 0:
                        continue
                    y_match, sc = _refine_around_y(
                        frame_gray,
                        p_tpl,
                        pred_y,
                        radius=shift_radius,
                        dx=p_tpl.last_dx,
                        allow_partial=pred_y < int(frame_height * 0.22),
                    )
                    if y_match is not None and sc < best_cand_score - 1e-4:
                        best_cand_score = sc
                        locked_dy_frame = y_match - p_box_y
                        dy_small = cand_dy_small
                        if sc <= 0.005:
                            break
            if locked_dy_frame is not None and best_cand_score <= FINE_THRESHOLD:
                dy_frame = locked_dy_frame
                shift_known = True
                # Сдвиг уже откалиброван в полных пикселях (точность ±1 px)!
                shift_radius = 2
            else:
                best_dy_s, best_s = shift_candidates[0]
                zero_s = next((s for d, s in shift_candidates if d == 0), float("inf"))
                if best_s <= 22.0 and (best_dy_s == 0 or best_s + 0.4 < zero_s):
                    dy_small = best_dy_s
                    dy_frame = int(round(dy_small / scale)) if scale > 0 else 0
                    shift_known = True
    page_changed_hard = frame_diff > 18.0

    results: list[tuple[int, int | None, bool, int]] = []
    for index, template, box_y, box_height, was_visible, miss_count in snapshot:
        if index in in_place_results and dy_small == 0:
            results.append((index, in_place_results[index][0], True, 0))
            continue

        predicted = box_y + (dy_frame if shift_known else 0)
        on_screen = predicted < frame_height and predicted + box_height > 0

        best_y: int | None = None
        best_score = float("inf")
        if on_screen:
            radius = shift_radius if shift_known else 2
            allow_part = predicted < int(frame_height * 0.22) or abs(dy_frame) <= 120
            best_y, best_score = _refine_around_y(
                frame_gray, template, predicted, radius=radius, dx=template.last_dx, allow_partial=allow_part
            )
            # Если совпадение уверенное (< 0.04) или это частичное перекрытие у верхнего края — принимаем сразу.
            if best_y is not None and (
                best_score <= 0.04 or (best_score <= FINE_THRESHOLD and (best_y < int(frame_height * 0.22) or dy_small == 0))
            ):
                results.append((index, best_y, True, 0))
                continue

            # Проверяем небольшой горизонтальный сдвиг прямо около predicted (скроллбар/окно).
            h_y, h_dx, h_score = _try_horizontal_match(
                frame_gray, template, predicted, y_radius=min(radius, 3), allow_partial=allow_part
            )
            if h_y is not None and h_score <= 0.04:
                template.last_dx = h_dx
                results.append((index, h_y, True, 0))
                continue
            if h_score < best_score:
                best_score = h_score
                best_y = h_y

        # Полный поиск по экрану: работает И для скрытых карточек с predicted вне экрана
        # (исправляет безвозвратное пропадание после прыжка/смены вкладки!).
        predicted_in_view = shift_known and on_screen
        screen_moved = previous_gray is None or frame_diff > 0.35 or miss_count == 0
        should_search = screen_moved and (
            was_visible
            or miss_count < 2
            or predicted_in_view
            or miss_count % HIDDEN_SEARCH_EVERY == 0
        )
        found = find_template_box_y(frame_gray, gray_small, template, limit=6) if should_search else None
        if found is not None:
            results.append((index, found, True, 0))
            continue
        if best_y is not None and best_score <= FINE_THRESHOLD:
            results.append((index, best_y, True, 0))
            continue

        # Антимерцание (гистерезис): если карточка была видна, страница не сменилась резко,
        # и вопрос ещё в пределах экрана — держим карточку пару кадров на месте.
        new_misses = miss_count + 1
        clearly_gone = (
            not on_screen
            or page_changed_hard
            or best_score > 0.55
            or new_misses > HIDE_GRACE_MISSES
        )
        if was_visible and not clearly_gone:
            results.append((index, predicted, True, new_misses))
        else:
            results.append((index, predicted if shift_known else box_y, False, new_misses))

    return results, gray_small, dy_frame


def match_anchors(
    snapshot: list[tuple[int, AnchorTemplate, int]],
    frame: Image.Image,
) -> list[tuple[int, int | None]]:
    """Упрощённая обёртка для тестов: только поиск по шаблону без истории кадров."""
    simple_snapshot = [(index, template, 0, 1, True, 0) for index, template, _offset in snapshot]
    results, _gray, _shift = match_anchors_frame(simple_snapshot, frame, None)
    return [(index, y if visible else None) for index, y, visible, _miss in results]


def _pick_monitor_bounds(
    box: tuple[int, int, int, int],
    fallback_bounds: tuple[int, int, int, int],
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int, int, int]:
    """Выбрать границы конкретного монитора, на котором находится вопрос."""
    if not monitors or len(monitors) <= 1:
        return fallback_bounds
    cx = (box[0] + box[2]) // 2
    cy = (box[1] + box[3]) // 2
    for mon in monitors:
        if mon[0] <= cx < mon[2] and mon[1] <= cy < mon[3]:
            return mon
    return fallback_bounds


def _rects_overlap(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int = 4
) -> bool:
    return not (
        a[2] + pad <= b[0]
        or b[2] + pad <= a[0]
        or a[3] + pad <= b[1]
        or b[3] + pad <= a[1]
    )


def place_card(
    box: tuple[int, int, int, int],
    card_size: tuple[int, int],
    bounds: tuple[int, int, int, int],
    *,
    occupied: list[tuple[int, int, int, int]] | None = None,
    monitors: list[tuple[int, int, int, int]] | None = None,
) -> tuple[int, int]:
    """Выбрать позицию карточки рядом с вопросом, не выходя за монитор и не перекрывая другие карточки."""
    active_bounds = _pick_monitor_bounds(box, bounds, monitors)
    left, top, right, bottom = active_bounds
    bx1, by1, bx2, by2 = box
    cw, ch = card_size
    gap = 10

    # Если верх вопроса частично ушёл за верхнюю границу экрана — плавно сдвигаем
    # карточку вдоль видимой части вопроса, чтобы она оставалась на виду.
    anchor_y = by1
    if by1 < top + 6 and by2 > top + ch + 10:
        anchor_y = min(by2 - ch, top + 6)

    candidates = [
        (bx2 + gap, anchor_y),            # справа от вопроса
        (bx1 - gap - cw, anchor_y),       # слева
        (bx1, by1 - ch - gap),            # над вопросом
        (bx1, by2 + gap),                 # под вопросом
        (right - cw - 6, anchor_y),       # у правого края монитора
        (left + 6, anchor_y),             # у левого края монитора
        (bx2 - cw - 4, anchor_y + 4),     # внутри, у правого верхнего угла
    ]

    def fits(x: int, y: int) -> bool:
        return left + 2 <= x and x + cw <= right - 2 and top + 2 <= y and y + ch <= bottom - 2

    def free(x: int, y: int) -> bool:
        if not occupied:
            return True
        rect = (x, y, x + cw, y + ch)
        return not any(_rects_overlap(rect, other) for other in occupied)

    # 1) Идеально: влезает в монитор и ни с чем не перекрывается.
    for x, y in candidates:
        ix, iy = int(x), int(y)
        if fits(ix, iy) and free(ix, iy):
            return ix, iy

    # 2) Пробуем аккуратно сдвинуть вниз от лучших боковых позиций, чтобы карточки не налезали друг на друга.
    if occupied:
        for base_x, base_y in candidates[:2] + candidates[4:6]:
            ix = max(left + 2, min(int(base_x), right - cw - 2))
            for step in range(1, 5):
                iy = int(base_y) + step * (ch + 6)
                if fits(ix, iy) and free(ix, iy):
                    return ix, iy
                iy_up = int(base_y) - step * (ch + 6)
                if fits(ix, iy_up) and free(ix, iy_up):
                    return ix, iy_up

    # 3) Запасной вариант: первая позиция, которая влезает в монитор.
    for x, y in candidates:
        ix, iy = int(x), int(y)
        if fits(ix, iy):
            return ix, iy

    x = max(left + 2, min(int(candidates[-1][0]), right - cw - 2))
    y = max(top + 2, min(int(candidates[-1][1]), bottom - ch - 2))
    return x, y


def _normalize_number(value: str) -> str:
    digits = re.sub(r"\D+", "", str(value))
    return str(int(digits)) if digits else str(value).strip().lower()


def _intersection_over_union(
    first: tuple[int, int, int, int], second: tuple[int, int, int, int]
) -> float:
    x1 = max(first[0], second[0])
    y1 = max(first[1], second[1])
    x2 = min(first[2], second[2])
    y2 = min(first[3], second[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    intersection = (x2 - x1) * (y2 - y1)
    area_first = max(1, (first[2] - first[0]) * (first[3] - first[1]))
    area_second = max(1, (second[2] - second[0]) * (second[3] - second[1]))
    return intersection / float(area_first + area_second - intersection)


@dataclass
class _Card:
    spec: AnchorSpec
    template: AnchorTemplate | None
    template_offset: int
    bounds: tuple[int, int, int, int]
    box_frame: tuple[int, int, int, int]
    window: tk.Toplevel | None = None
    num_label: tk.Label | None = None
    label: tk.Label | None = None
    size: tuple[int, int] = (0, 0)
    hidden: bool = True
    position: tuple[int, int] | None = None
    matched_visible: bool = True
    miss_count: int = 0
    needs_resync: bool = False


class AnchoredAnswers:
    """Главно-поточный менеджер карточек-ответов (без фоновых потоков)."""

    def __init__(self, root: tk.Misc, cfg: dict[str, Any]):
        self.root = root
        self.cfg = cfg
        self.enabled = bool(cfg.get("anchors_enabled", True))
        self.visible = True
        self.items: list[_Card] = []
        self._generation = 0
        self._stealth_tick = 0
        self._last_probe_gray: Image.Image | None = None
        self._probe_bounds: tuple[int, int, int, int] | None = None
        self._avoid_rect: tuple[int, int, int, int] | None = None

    @property
    def has_items(self) -> bool:
        return bool(self.items)

    @property
    def visible_count(self) -> int:
        return sum(1 for item in self.items if not item.hidden)

    @property
    def probe_bounds(self) -> tuple[int, int, int, int] | None:
        return self._probe_bounds

    def set_avoid_rect(self, rect: tuple[int, int, int, int] | None) -> None:
        """Прямоугольник главного оверлея (чтобы карточки старались не залезать под него)."""
        self._avoid_rect = rect

    def set_anchors(
        self,
        specs: list[AnchorSpec],
        raw_image: Image.Image | None,
        bounds: tuple[int, int, int, int] | None,
    ) -> None:
        self.clear()
        self.merge_anchors(specs, raw_image, bounds)

    def merge_anchors(
        self,
        specs: list[AnchorSpec],
        raw_image: Image.Image | None,
        bounds: tuple[int, int, int, int] | None,
        *,
        preserve_probe_gray: bool = False,
    ) -> int:
        """Добавить новые ответы и обновить уже сохранённые, не удаляя старые.

        Возвращает количество добавленных или обновлённых карточек.
        """
        if not self.enabled or not specs or raw_image is None or bounds is None:
            return 0
        # Если область захвата изменилась (напр. переключились на другой монитор),
        # сбрасываем предыдущую базу прокрутки, чтобы не смешивать координаты.
        if self._probe_bounds is not None and self._probe_bounds != bounds:
            self._last_probe_gray = None
        self._probe_bounds = bounds

        had_items = bool(self.items)
        self._generation += 1
        frame_w, frame_h = raw_image.size
        scale = SEARCH_WIDTH / max(1, frame_w)
        raw_gray_full, raw_gray, _scale = _prepare_frame_pair(raw_image)

        changed_count = 0
        new_cards: list[_Card] = []
        for spec in specs:
            frame_box = box_to_frame_px(spec, frame_w, frame_h)
            existing = self._find_existing(spec, frame_box, raw_gray_full, raw_gray, bounds)
            if existing is not None:
                if existing.spec.answer != spec.answer or existing.spec.number != spec.number:
                    self._update_item_spec(existing, spec)
                    changed_count += 1
                continue
            template, offset = build_template(raw_gray_full, frame_box, scale)
            item = _Card(
                spec=spec,
                template=template,
                template_offset=offset,
                bounds=bounds,
                box_frame=frame_box,
                needs_resync=preserve_probe_gray or had_items,
            )
            self.items.append(item)
            self._create_card(item)
            new_cards.append(item)
            changed_count += 1

        if new_cards:
            self._relayout_visible_cards()

        # Не перезаписываем более свежий _last_probe_gray старым кадром T=0, если уже
        # идёт отслеживание (это исключает двойной сдвиг карточек при прокрутке во время ответа!).
        if not preserve_probe_gray and not had_items:
            self._last_probe_gray = raw_gray
        elif self._last_probe_gray is None:
            self._last_probe_gray = raw_gray
        return changed_count

    def _find_existing(
        self,
        spec: AnchorSpec,
        frame_box: tuple[int, int, int, int],
        raw_gray_full: Image.Image,
        raw_gray: Image.Image | None,
        bounds: tuple[int, int, int, int],
    ) -> _Card | None:
        number = _normalize_number(spec.number)
        same_number = [
            item
            for item in self.items
            if item.bounds == bounds
            and item.template is not None
            and _normalize_number(item.spec.number) == number
        ]
        for item in same_number:
            assert item.template is not None
            for delta in range(-4, 5):
                score = _fine_score(raw_gray_full, item.template, frame_box[1] + delta)
                if score is not None and score <= FINE_THRESHOLD:
                    return item
            if raw_gray is None:
                raw_gray, _scale = prepare_search_frame(raw_gray_full)
            found = find_template_box_y(raw_gray_full, raw_gray, item.template, limit=6)
            if found is not None:
                height = frame_box[3] - frame_box[1]
                if abs(found - frame_box[1]) <= max(45, height // 2):
                    return item

        overlapping = sorted(
            (
                (_intersection_over_union(item.box_frame, frame_box), item)
                for item in self.items
                if item.bounds == bounds
            ),
            key=lambda pair: pair[0],
            reverse=True,
        )
        for overlap, item in overlapping:
            if overlap <= 0.3:
                break
            if item.template is None:
                return item
            for delta in range(-4, 5):
                score = _fine_score(raw_gray_full, item.template, frame_box[1] + delta)
                if score is not None and score <= FINE_THRESHOLD:
                    return item
        return None

    def _card_text(self, spec: AnchorSpec) -> str:
        return f"{spec.number}. {spec.answer}" if spec.number else spec.answer

    def _update_item_spec(self, item: _Card, spec: AnchorSpec) -> None:
        item.spec = spec
        try:
            if item.num_label is not None:
                if spec.number:
                    item.num_label.configure(text=f"{spec.number}.")
                    if not item.num_label.winfo_ismapped():
                        item.num_label.pack(side="left", padx=(8, 4), pady=5)
                else:
                    item.num_label.pack_forget()
            if item.label is not None:
                item.label.configure(text=spec.answer if item.num_label is not None else self._card_text(spec))
            if item.window is not None:
                item.window.update_idletasks()
                item.size = (
                    max(1, item.window.winfo_reqwidth()),
                    max(1, item.window.winfo_reqheight()),
                )
                if not item.hidden:
                    self._relayout_visible_cards()
        except tk.TclError:
            pass

    def clear(self) -> None:
        for item in self.items:
            if item.window is not None:
                try:
                    item.window.destroy()
                except tk.TclError:
                    pass
        self.items.clear()
        self._last_probe_gray = None
        self._probe_bounds = None
        self._generation += 1

    def set_visible(self, visible: bool) -> None:
        self.visible = bool(visible)
        if not self.visible:
            for item in self.items:
                self._hide_card(item)
        else:
            self._relayout_visible_cards()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        if not self.enabled:
            self.clear()

    def match_snapshot(self):
        snapshot: list[tuple[int, AnchorTemplate, int, int, bool, int]] = []
        target_bounds = self._probe_bounds
        for index, item in enumerate(self.items):
            if item.template is not None and (target_bounds is None or item.bounds == target_bounds):
                snapshot.append(
                    (
                        index,
                        item.template,
                        item.box_frame[1],
                        item.box_frame[3] - item.box_frame[1],
                        item.matched_visible,
                        0 if item.needs_resync else item.miss_count,
                    )
                )
        return self._generation, snapshot, self._last_probe_gray

    def apply_matches(
        self,
        generation: int,
        results: list[tuple[int, int | None, bool, int]],
        current_gray: Image.Image | None,
    ) -> None:
        if generation != self._generation:
            return
        self._last_probe_gray = current_gray
        by_index = {index: (y, visible, miss_count) for index, y, visible, miss_count in results}
        for index, item in enumerate(self.items):
            if index not in by_index:
                continue
            new_y, visible, miss_count = by_index[index]
            item.needs_resync = False
            item.matched_visible = bool(visible and new_y is not None)
            item.miss_count = miss_count
            if new_y is not None:
                x1, _old_y1, x2, _old_y2 = item.box_frame
                height = item.box_frame[3] - item.box_frame[1]
                item.box_frame = (x1, int(new_y), x2, int(new_y) + height)
            if not item.matched_visible or not self.visible:
                self._hide_card(item)
        if self.visible and self.enabled:
            self._relayout_visible_cards()

    def _relayout_visible_cards(self) -> None:
        """Разложить все видимые карточки сверху вниз без взаимных перекрытий."""
        if not self.visible or not self.enabled:
            for item in self.items:
                self._hide_card(item)
            return
        monitors = get_monitors()
        occupied: list[tuple[int, int, int, int]] = []
        if self._avoid_rect is not None:
            occupied.append(self._avoid_rect)

        visible_items = [item for item in self.items if item.matched_visible]
        visible_items.sort(key=lambda item: (item.box_frame[1], item.box_frame[0]))
        for item in visible_items:
            dx = item.template.last_dx if item.template is not None else 0
            bx1, by1, bx2, by2 = item.box_frame
            shifted_frame = (bx1 + dx, by1, bx2 + dx, by2)
            screen_box = frame_box_to_screen(shifted_frame, item.bounds)
            x, y = place_card(screen_box, item.size, item.bounds, occupied=occupied, monitors=monitors)
            occupied.append((x, y, x + item.size[0], y + item.size[1]))
            self._show_card_at(item, x, y)

    def reapply_stealth(self) -> None:
        """Периодически подтверждать невидимость и topmost-порядок карточек."""
        self._stealth_tick += 1
        if self._stealth_tick % 20 != 0:
            return
        for item in self.items:
            if item.window is not None and not item.hidden:
                self._apply_card_stealth(item.window)

    def _create_card(self, item: _Card) -> None:
        top = tk.Toplevel(self.root)
        top.withdraw()
        top.title("RuntimeBroker")
        top.overrideredirect(True)
        top.attributes("-topmost", True)
        top.configure(bg="#3A4766")
        try:
            top.attributes("-alpha", 0.94)
        except tk.TclError:
            pass

        inner = tk.Frame(top, bg="#121722")
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        stripe = tk.Frame(inner, bg=theme.GREEN, width=3)
        stripe.pack(side="left", fill="y")

        num_label = tk.Label(
            inner,
            text=f"{item.spec.number}." if item.spec.number else "",
            bg="#121722",
            fg=theme.GREEN,
            font=theme.font(10, "bold"),
            anchor="nw",
        )
        if item.spec.number:
            num_label.pack(side="left", padx=(8, 4), pady=5)

        label = tk.Label(
            inner,
            text=item.spec.answer,
            bg="#121722",
            fg=theme.TEXT_BRIGHT,
            font=theme.font(10, "bold"),
            justify="left",
            anchor="w",
            wraplength=CARD_MAX_WIDTH,
            padx=0,
            pady=0,
        )
        label.pack(side="left", padx=(0 if item.spec.number else 9, 10), pady=5)

        top.update_idletasks()
        item.window = top
        item.num_label = num_label
        item.label = label
        item.size = (max(1, top.winfo_reqwidth()), max(1, top.winfo_reqheight()))

    def _apply_card_stealth(self, window: tk.Toplevel) -> None:
        try:
            apply_stealth(window, exclude=True)
            hwnd = get_toplevel_hwnd(window)
            if hwnd:
                set_exstyle_flag(hwnd, WS_EX_TRANSPARENT, True)
                set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)
        except Exception:
            pass

    def _show_card(self, item: _Card) -> None:
        if not self.visible or not self.enabled:
            self._hide_card(item)
            return
        dx = item.template.last_dx if item.template is not None else 0
        bx1, by1, bx2, by2 = item.box_frame
        screen_box = frame_box_to_screen((bx1 + dx, by1, bx2 + dx, by2), item.bounds)
        x, y = place_card(screen_box, item.size, item.bounds, monitors=get_monitors())
        self._show_card_at(item, x, y)

    def _show_card_at(self, item: _Card, x: int, y: int) -> None:
        window = item.window
        if window is None:
            return
        if not self.visible or not self.enabled:
            self._hide_card(item)
            return
        try:
            if item.hidden:
                window.geometry(f"+{x}+{y}")
                self._apply_card_stealth(window)
                window.deiconify()
                window.update_idletasks()
                self._apply_card_stealth(window)
                item.hidden = False
                item.position = (x, y)
            elif item.position != (x, y):
                window.geometry(f"+{x}+{y}")
                item.position = (x, y)
        except tk.TclError:
            pass

    def _hide_card(self, item: _Card) -> None:
        if item.window is None or item.hidden:
            return
        try:
            item.window.withdraw()
        except tk.TclError:
            pass
        item.hidden = True
        item.position = None
