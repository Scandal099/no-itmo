"""Небольшие переиспользуемые виджеты в стиле приложения."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

from . import theme


class FlatButton(tk.Label):
    """Плоская кнопка на Label с hover-эффектом и программным управлением цветами."""

    def __init__(
        self,
        parent,
        text: str,
        command: Callable[[], None] | None = None,
        *,
        bg: str = theme.PANEL,
        hover_bg: str = theme.PANEL_HOVER,
        fg: str = theme.TEXT,
        hover_fg: str | None = None,
        font=None,
        padx: int = 12,
        pady: int = 6,
        cursor: str = "hand2",
        **kwargs,
    ):
        super().__init__(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            font=font or theme.font(10),
            padx=padx,
            pady=pady,
            cursor=cursor,
            bd=0,
            highlightthickness=0,
            **kwargs,
        )
        self._command = command
        self._normal_bg = bg
        self._hover_bg = hover_bg
        self._normal_fg = fg
        self._hover_fg = hover_fg if hover_fg is not None else fg
        self._enabled = True
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)

    def set_command(self, command: Callable[[], None] | None) -> None:
        self._command = command

    def set_palette(self, *, bg: str | None = None, hover_bg: str | None = None, fg: str | None = None,
                    hover_fg: str | None = None) -> None:
        if bg is not None:
            self._normal_bg = bg
        if hover_bg is not None:
            self._hover_bg = hover_bg
        if fg is not None:
            self._normal_fg = fg
        if hover_fg is not None:
            self._hover_fg = hover_fg
        self.configure(bg=self._normal_bg, fg=self._normal_fg)

    def _on_enter(self, _event=None) -> None:
        if self._enabled:
            self.configure(bg=self._hover_bg, fg=self._hover_fg)

    def _on_leave(self, _event=None) -> None:
        self.configure(bg=self._normal_bg, fg=self._normal_fg)

    def _on_click(self, _event=None) -> None:
        if self._enabled and self._command is not None:
            self._command()


class ThinScrollbar(tk.Canvas):
    """Тонкий кастомный скроллбар: одинаково выглядит на любой версии Windows."""

    def __init__(
        self,
        parent,
        command,
        *,
        bg: str = theme.BG,
        thumb: str = "#3E4B64",
        thumb_hover: str = theme.MUTED,
        width: int = 9,
        **kwargs,
    ):
        super().__init__(
            parent,
            width=width,
            height=1,
            bg=bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
            **kwargs,
        )
        self._command = command
        self._thumb_color = thumb
        self._thumb_hover = thumb_hover
        self._first = 0.0
        self._last = 1.0
        self._drag_offset: float | None = None
        self._hover = False
        self.bind("<Configure>", lambda _e: self._redraw())
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)

    # yscrollcommand-совместимый интерфейс
    def set(self, first, last) -> None:
        try:
            self._first = max(0.0, min(1.0, float(first)))
            self._last = max(0.0, min(1.0, float(last)))
        except (TypeError, ValueError):
            return
        self._redraw()

    def _metrics(self) -> tuple[float, float, float, float]:
        height = max(1, self.winfo_height())
        pad = 3.0
        track = max(1.0, height - 2 * pad)
        span = self._last - self._first
        thumb_len = min(track, max(24.0, track * span))
        max_top = max(0.0, track - thumb_len)
        fraction = self._first / (1.0 - span) if span < 0.999 else 0.0
        fraction = max(0.0, min(1.0, fraction))
        top = pad + max_top * fraction
        return pad, track, thumb_len, top

    def _redraw(self) -> None:
        self.delete("all")
        if self._last - self._first >= 0.995:
            return
        pad, track, thumb_len, top = self._metrics()
        width = max(1, self.winfo_width())
        color = self._thumb_hover if (self._hover or self._drag_offset is not None) else self._thumb_color
        self.create_line(
            width / 2,
            top + 2,
            width / 2,
            top + thumb_len - 2,
            fill=color,
            width=4,
            capstyle="round",
        )

    def _on_enter(self, _event=None) -> None:
        self._hover = True
        self._redraw()

    def _on_leave(self, _event=None) -> None:
        self._hover = False
        self._redraw()

    def _on_press(self, event) -> None:
        if self._last - self._first >= 0.995:
            return
        pad, track, thumb_len, top = self._metrics()
        max_top = max(1.0, track - thumb_len)
        if top <= event.y <= top + thumb_len:
            self._drag_offset = event.y - top
        else:
            target = max(0.0, min(1.0, (event.y - pad - thumb_len / 2) / max_top))
            self._drag_offset = thumb_len / 2
            self._command("moveto", target)
        self._redraw()

    def _on_drag(self, event) -> None:
        if self._drag_offset is None or self._last - self._first >= 0.995:
            return
        pad, track, thumb_len, _top = self._metrics()
        max_top = max(1.0, track - thumb_len)
        target = max(0.0, min(1.0, (event.y - self._drag_offset - pad) / max_top))
        self._command("moveto", target)

    def _on_release(self, _event=None) -> None:
        self._drag_offset = None
        self._redraw()


def make_dark_scrollbar(parent, command, *, bg: str = theme.BG, **kwargs) -> ThinScrollbar:
    """Скроллбар для тёмной темы (тонкий Canvas, не зависит от нативной темы Windows)."""
    return ThinScrollbar(parent, command, bg=bg, **kwargs)
