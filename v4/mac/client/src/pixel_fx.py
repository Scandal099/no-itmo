"""1-bit пиксельные анимации появления и случайного перебора символов (NO ITMO // 1-BIT).

Два синхронизированных эффекта в строго монохромной ЧБ-эстетике (R == G == B):
1. `PixelDissolveOverlay` — материализация окна / карточки из случайных квадратных пикселей:
   - режим `"materialize"`: нераскрытые ячейки полностью прозрачны (`CompositionMode_Clear`),
     пиксели появляются в случайном порядке по всей площади с короткими 1-bit вспышками на границе;
   - режим `"swap"`: бесшовная смена темы (предыдущий фон растворяется в новый случайными пикселями).
2. `scramble_text` / `TextScrambler` — перебор случайных знаков (`#@%&*+=?!:/~^<>[]01…`)
   на месте каждой буквы с органичной полуслучайной фиксацией в итоговый символ.
"""

from __future__ import annotations

import hashlib
import random
import re
import time
from typing import Callable

from PySide6 import QtCore, QtGui, QtWidgets

# Проверенные нативные наборы символов без fallback-шрифтов (0 tofu / 0 скачков высоты):
# - PixelifySans-Var & IBMPlexSans-Var нативно поддерживают весь ASCII + ×÷±§
# - JetBrainsMono-Var дополнительно поддерживает блочные символы ▓▒░
PIXEL_GLYPHS = "#@%&*+=?!:/\\~^<>[]{}0123456789×÷±§"
UI_GLYPHS = "#@%&*+=?!:/\\~^<>[]{}0123456789×÷±"
MONO_GLYPHS = "▓▒░#@%&*+=?!:/\\<>[]0123456789"

_KEEP_STATIC = frozenset(" \t\n\r·—–•()[]{}.,:;!?/\\+-=*\"'«»\u00a0")
_HTML_TAG_RE = re.compile(r"(<[^>]+>|&[a-zA-Z0-9#]+;)")


def ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


def ease_in_out_quad(t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    return 2.0 * t * t if t < 0.5 else 1.0 - ((-2.0 * t + 2.0) ** 2) / 2.0


def _stable_hash(seed: int, index: int, salt: int = 0) -> int:
    # Быстрый детерминированный xorshift/splitmix-хеш без аллокаций
    x = (seed * 0x9E3779B97F4A7C15 + index * 0xBF58476D1CE4E5B9 + salt * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    x ^= x >> 30
    x = (x * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
    x ^= x >> 27
    x = (x * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
    return x ^ (x >> 31)


def scramble_text(
    target: str,
    progress: float,
    tick: int,
    *,
    seed: int = 1337,
    glyph_pool: str = UI_GLYPHS,
    wave: float = 0.45,
    reveal_sparse: bool = False,
) -> str:
    """Сформировать кадр анимации текста: случайные знаки -> итоговая буква.

    - progress in [0.0, 1.0]: при 1.0 всегда возвращается точная строка `target`.
    - wave in [0.0, 1.0]: доля направленной волны слева направо (остальное — случайный порядок букв).
    - reveal_sparse=True: в самом начале (progress < порога появления) часть букв ещё пуста/в точке `·`.
    """
    if not target or progress >= 1.0:
        return target
    p = max(0.0, float(progress))
    pool = glyph_pool or UI_GLYPHS
    plen = len(pool)
    n = max(1, len(target))
    out: list[str] = []

    for i, ch in enumerate(target):
        if ch in _KEEP_STATIC:
            out.append(ch)
            continue

        # Каждая буква получает свой момент фиксации: смесь мягкой волны + случайного разброса
        rnd = (_stable_hash(seed, i, 17) & 0xFFFF) / 65535.0
        pos_ratio = i / max(1, n - 1) if n > 1 else 0.0
        # Порог окончательной фиксации буквы в диапазоне [0.18 .. 0.98]
        lock_at = 0.18 + 0.80 * (wave * pos_ratio + (1.0 - wave) * rnd)

        if p >= lock_at:
            out.append(ch)
            continue

        if reveal_sparse:
            appear_at = lock_at * 0.28
            if p < appear_at:
                out.append("·" if (rnd > 0.65 and p > appear_at * 0.4) else " ")
                continue

        # Активный перебор случайных знаков (каждый тик буква перещёлкивается на новый символ)
        glyph_idx = _stable_hash(seed, i, tick * 31 + 7) % plen
        out.append(pool[glyph_idx])

    return "".join(out)


def scramble_trailing_text(
    text: str,
    tick: int,
    *,
    tail_chars: int = 6,
    glyph_pool: str = UI_GLYPHS,
) -> str:
    """Подсветить живым перебором знаков последние `tail_chars` символов стримящегося текста.

    Игнорирует незавершённые маркеры markdown/кода, чтобы HTML-разметка не ломалась.
    """
    if not text or tail_chars <= 0:
        return text
    # Не трогаем, если в хвосте открыт кодовый блок ``` или служебный маркер <<<
    if text.count("```") % 2 == 1 or "<<<" in text[-28:]:
        return text
    chars = list(text)
    pool = glyph_pool or UI_GLYPHS
    plen = len(pool)
    touched = 0
    idx = len(chars) - 1
    while idx >= 0 and touched < tail_chars:
        ch = chars[idx]
        if ch in _KEEP_STATIC or ch in "`*#_<>":
            idx -= 1
            continue
        # Чем ближе к самому концу строки, тем выше шанс перебора символа
        if touched < 2 or (_stable_hash(len(text), idx, tick) % 3) != 0:
            chars[idx] = pool[_stable_hash(7919, idx, tick * 19 + len(text)) % plen]
        touched += 1
        idx -= 1
    return "".join(chars)


def scramble_answer_lines(
    raw_text: str,
    progress: float,
    tick: int,
    *,
    seed: int = 4099,
    glyph_pool: str = UI_GLYPHS,
) -> str:
    """Перебрать знаками текст в блоке ответов (сохраняя markdown-структуру и код-блоки)."""
    if not raw_text or progress >= 1.0:
        return raw_text
    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines: list[str] = []
    in_code = False
    for li, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            out_lines.append(line)
            continue
        if in_code or not stripped:
            out_lines.append(line)
            continue
        # Сохраняем префикс заголовка/нумерации/инлайн-маркеров, перебирая только видимый текст
        if stripped.startswith("**") and stripped.endswith("**") and len(stripped) <= 24:
            # Заголовки «**Ответы:**» / «**Пояснения:**» не трогаем, чтобы split_sections работал идеально
            out_lines.append(line)
            continue
        # Разбиваем на токены, сохраняя ** и `...` неповреждёнными
        tokens = re.split(r"(\*\*|`[^`\n]+`)", line)
        rebuilt: list[str] = []
        for ti, tok in enumerate(tokens):
            if not tok or tok == "**":
                rebuilt.append(tok)
            elif tok.startswith("`") and tok.endswith("`") and len(tok) > 2:
                inner = scramble_text(
                    tok[1:-1],
                    progress,
                    tick,
                    seed=seed + li * 97 + ti * 13,
                    glyph_pool=MONO_GLYPHS,
                    wave=0.5,
                )
                rebuilt.append(f"`{inner}`")
            else:
                rebuilt.append(
                    scramble_text(
                        tok,
                        progress,
                        tick,
                        seed=seed + li * 97 + ti * 13,
                        glyph_pool=glyph_pool,
                        wave=0.52,
                    )
                )
        out_lines.append("".join(rebuilt))
    return "\n".join(out_lines)


def _text_seed(text: str, salt: int = 0) -> int:
    digest = hashlib.blake2b(text.encode("utf-8", errors="ignore"), digest_size=4).digest()
    return int.from_bytes(digest, "little") ^ (salt * 2654435761)


class TextScrambleItem:
    """Один анимируемый текстовый слот (QLabel или callback-рендер)."""

    __slots__ = (
        "target",
        "setter",
        "glyph_pool",
        "duration",
        "delay",
        "wave",
        "reveal_sparse",
        "seed",
        "started_at",
        "done",
    )

    def __init__(
        self,
        target: str,
        setter: Callable[[str], None],
        *,
        glyph_pool: str = UI_GLYPHS,
        duration: float = 0.45,
        delay: float = 0.0,
        wave: float = 0.45,
        reveal_sparse: bool = False,
        seed: int | None = None,
    ):
        self.target = target
        self.setter = setter
        self.glyph_pool = glyph_pool
        self.duration = max(0.08, float(duration))
        self.delay = max(0.0, float(delay))
        self.wave = wave
        self.reveal_sparse = reveal_sparse
        self.seed = seed if seed is not None else _text_seed(target, int(time.monotonic() * 1000) & 0xFFFF)
        self.started_at = time.monotonic()
        self.done = False


class TextScrambleGroup(QtCore.QObject):
    """Единый 30 FPS контроллер перебора символов для набора виджетов/полей (0% CPU в простое)."""

    def __init__(self, parent: QtCore.QObject | None = None, *, interval_ms: int = 48):
        super().__init__(parent)
        self._items: dict[str, TextScrambleItem] = {}
        self._tick = 0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(max(20, int(interval_ms)))
        self._timer.timeout.connect(self._on_tick)

    @property
    def active(self) -> bool:
        return bool(self._items)

    def start(
        self,
        key: str,
        target: str,
        setter: Callable[[str], None],
        *,
        glyph_pool: str = UI_GLYPHS,
        duration: float = 0.44,
        delay: float = 0.0,
        wave: float = 0.45,
        reveal_sparse: bool = False,
        seed: int | None = None,
    ) -> None:
        item = TextScrambleItem(
            target,
            setter,
            glyph_pool=glyph_pool,
            duration=duration,
            delay=delay,
            wave=wave,
            reveal_sparse=reveal_sparse,
            seed=seed,
        )
        self._items[key] = item
        self._apply_item(item, progress=0.0)
        if not self._timer.isActive():
            self._timer.start()

    def cancel(self, key: str, *, apply_final: bool = False) -> None:
        item = self._items.pop(key, None)
        if item is not None and apply_final:
            item.setter(item.target)
        if not self._items and self._timer.isActive():
            self._timer.stop()

    def set_progress(self, progress: float, *, tick: int | None = None) -> None:
        """Детерминированно выставить прогресс [0..1] всем активным слотам (удобно для тестов/скриншотов)."""
        p = max(0.0, min(1.0, float(progress)))
        if tick is not None:
            self._tick = int(tick)
        else:
            self._tick += 1
        if p >= 1.0:
            self.finish_all()
            return
        for item in list(self._items.values()):
            self._apply_item(item, progress=p)

    def finish_all(self) -> None:
        items = list(self._items.values())
        self._items.clear()
        self._timer.stop()
        for item in items:
            item.done = True
            item.setter(item.target)

    def _apply_item(self, item: TextScrambleItem, progress: float) -> None:
        if progress >= 1.0:
            item.done = True
            item.setter(item.target)
            return
        txt = scramble_text(
            item.target,
            progress,
            self._tick,
            seed=item.seed,
            glyph_pool=item.glyph_pool,
            wave=item.wave,
            reveal_sparse=item.reveal_sparse,
        )
        item.setter(txt)

    def _on_tick(self) -> None:
        if not self._items:
            self._timer.stop()
            return
        self._tick += 1
        now = time.monotonic()
        finished: list[str] = []
        for key, item in list(self._items.items()):
            elapsed = now - item.started_at - item.delay
            if elapsed <= 0.0:
                self._apply_item(item, progress=0.0)
                continue
            p = min(1.0, elapsed / item.duration)
            self._apply_item(item, progress=ease_out_cubic(p))
            if p >= 1.0:
                finished.append(key)
        for key in finished:
            self._items.pop(key, None)
        if not self._items:
            self._timer.stop()


class PixelDissolveOverlay(QtWidgets.QWidget):
    """Верхний неблокирующий слой 1-bit пиксельной материализации (случайный порядок ячеек).

    Работает поверх любого `WA_TranslucentBackground`-окна (главного окна, диалога настроек,
    плавающих карточек ответов):
    - В режиме `"materialize"` нераскрытые случайные пиксельные блоки стираются через
      `CompositionMode_Clear` (становятся 100% прозрачными к рабочему столу), а на границе
      появления вспыхивают чёткие 1-bit ЧБ-пиксели и Bayer-искры.
    - В режиме `"swap"` (смена темы Чёрная ↔ Белая) нераскрытые блоки держат цвет прошлой темы
      и в случайном порядке перещёлкиваются в новую тему без просвечивания рабочего стола.
    - После завершения (`progress >= 1.0`) автоматически скрывается и потребляет 0% CPU.
    """

    finished = QtCore.Signal()

    def __init__(
        self,
        parent: QtWidgets.QWidget,
        *,
        cell_size: int = 8,
        theme_name: str = "dark",
    ):
        super().__init__(parent)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.NoFocus)

        self._cell_size = max(3, int(cell_size))
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self._mode = "materialize"  # "materialize" | "swap"
        self._swap_from_dark = True
        self._progress = 1.0
        self._duration = 0.54
        self._started_at = 0.0
        self._tick = 0
        self._seed = 1
        self._grid_key: tuple[int, int, int, int] | None = None
        self._order: list[int] = []
        self._cols = 0
        self._rows = 0

        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(24)  # ~42 FPS для хрусткого 1-bit пиксельного появления
        self._timer.timeout.connect(self._on_tick)
        self.hide()

    @property
    def is_running(self) -> bool:
        return self._progress < 1.0 and self.isVisible()

    @property
    def progress(self) -> float:
        return self._progress

    def set_theme(self, theme_name: str) -> None:
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"

    def set_cell_size(self, cell_size: int) -> None:
        cell_size = max(3, int(cell_size))
        if cell_size != self._cell_size:
            self._cell_size = cell_size
            self._grid_key = None

    def sync_geometry(self) -> None:
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(0, 0, parent.width(), parent.height())

    def _ensure_grid(self, w: int, h: int) -> None:
        cs = self._cell_size
        cols = max(1, (w + cs - 1) // cs)
        rows = max(1, (h + cs - 1) // cs)
        key = (cols, rows, cs, self._seed)
        if self._grid_key == key:
            return
        self._grid_key = key
        self._cols = cols
        self._rows = rows
        order = list(range(cols * rows))
        rng = random.Random(self._seed)
        rng.shuffle(order)
        self._order = order

    def play(
        self,
        *,
        mode: str = "materialize",
        duration: float = 0.54,
        cell_size: int | None = None,
        theme_name: str | None = None,
        swap_from_dark: bool | None = None,
        seed: int | None = None,
    ) -> None:
        if cell_size is not None:
            self._cell_size = max(3, int(cell_size))
        if theme_name is not None:
            self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self._mode = "swap" if mode == "swap" else "materialize"
        if swap_from_dark is not None:
            self._swap_from_dark = bool(swap_from_dark)
        self._duration = max(0.14, float(duration))
        self._seed = seed if seed is not None else random.randint(1000, 9_999_999)
        self._grid_key = None
        self._tick = 0
        self._progress = 0.0
        self._started_at = time.monotonic()

        self.sync_geometry()
        self.raise_()
        self.show()
        self.update()
        if not self._timer.isActive():
            self._timer.start()

    def set_progress(self, progress: float, *, tick: int | None = None) -> None:
        """Задать точный прогресс [0..1] (для покадрового предпросмотра и визуальных тестов)."""
        p = max(0.0, min(1.0, float(progress)))
        self._progress = p
        if tick is not None:
            self._tick = int(tick)
        else:
            self._tick += 1
        if p >= 1.0:
            self.finish()
            return
        self._timer.stop()
        self.sync_geometry()
        self.raise_()
        self.show()
        self.update()

    def finish(self) -> None:
        self._progress = 1.0
        self._timer.stop()
        if self.isVisible():
            self.hide()
            parent = self.parentWidget()
            if parent is not None:
                parent.update()
        self.finished.emit()

    def _on_tick(self) -> None:
        self._tick += 1
        raw = (time.monotonic() - self._started_at) / self._duration
        if raw >= 1.0:
            self.finish()
            return
        self._progress = ease_out_cubic(raw)
        self.sync_geometry()
        self.raise_()
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        if self._progress >= 1.0:
            return
        w, h = self.width(), self.height()
        if w <= 2 or h <= 2:
            return

        self._ensure_grid(w, h)
        cs = self._cell_size
        cols, rows = self._cols, self._rows
        total = cols * rows
        order = self._order
        prog = self._progress
        is_dark = self._theme_name != "light"

        cut = max(0, min(total, int(round(prog * total))))
        target_rect = QtCore.QRect(0, 0, cols * cs, rows * cs)

        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        p.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform, False)

        # Шаг 1: сверхбыстрая 1-bit пиксельная маска (1 вызов C++ drawImage с NEAREST!)
        if self._mode == "materialize":
            # DestinationIn: alpha=255 оставляет пиксель видимым, alpha=0 делает ячейку прозрачной к рабочему столу
            buf = bytearray(total * 4)
            for idx in order[:cut]:
                buf[idx * 4 + 3] = 255
            raw_buf = bytes(buf)
            mask_img = QtGui.QImage(raw_buf, cols, rows, cols * 4, QtGui.QImage.Format.Format_RGBA8888)
            p.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_DestinationIn)
            p.drawImage(target_rect, mask_img)
            p.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_SourceOver)
        else:
            # Смена темы: ещё не раскрытые случайные блоки держат фон прошлой темы
            c_rgb = 4 if self._swap_from_dark else 250
            buf = bytearray(total * 4)
            for idx in order[cut:]:
                off = idx * 4
                buf[off] = c_rgb
                buf[off + 1] = c_rgb
                buf[off + 2] = c_rgb
                buf[off + 3] = 252
            raw_buf = bytes(buf)
            cover_img = QtGui.QImage(raw_buf, cols, rows, cols * 4, QtGui.QImage.Format.Format_RGBA8888)
            p.drawImage(target_rect, cover_img)

        # Шаг 2: деликатные 1-bit 2x2 пиксельные искры только на самой границе появления (~3.5%, без шума!)
        spark_bright = QtGui.QColor(250, 250, 250, 235) if is_dark else QtGui.QColor(8, 8, 8, 235)
        spark_soft = QtGui.QColor(220, 220, 220, 145) if is_dark else QtGui.QColor(30, 30, 30, 145)

        spark_span = max(4, int(total * 0.045))
        spark_start = max(0, cut - spark_span)
        fresh_edge = max(spark_start, cut - max(2, int(spark_span * 0.35)))
        dot = 2

        for rank in range(spark_start, cut):
            idx = order[rank]
            x = (idx % cols) * cs
            y = (idx // cols) * cs
            hval = _stable_hash(self._seed, idx, self._tick) & 0xF
            if rank >= fresh_edge:
                if hval < 5:
                    # Чёткий 2x2 пиксель-вспышка в углу свежепоявившейся ячейки
                    ox = (hval & 1) * max(0, cs - dot)
                    oy = ((hval >> 1) & 1) * max(0, cs - dot)
                    p.fillRect(x + ox, y + oy, dot, dot, spark_bright)
                elif hval < 8:
                    # Тонкий 1-bit микро-квадрат в центре ячейки
                    p.fillRect(x + (cs - dot) // 2, y + (cs - dot) // 2, dot, dot, spark_bright)
            elif hval < 4:
                p.fillRect(x + (cs - dot) // 2, y + (cs - dot) // 2, dot, dot, spark_soft)

        if self._mode == "materialize" and cut < total:
            pre_end = min(total, cut + max(4, int(total * 0.025)))
            for rank in range(cut, pre_end):
                idx = order[rank]
                if (_stable_hash(self._seed, idx, self._tick + 11) & 7) == 0:
                    x = (idx % cols) * cs
                    y = (idx // cols) * cs
                    p.fillRect(x + (cs - dot) // 2, y + (cs - dot) // 2, dot, dot, spark_soft)

        p.end()
