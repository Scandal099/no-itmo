"""Минимальный рендер Markdown в tk.Text (без внешних зависимостей)."""

from __future__ import annotations

import re
import tkinter as tk

from . import theme

_INLINE_RE = re.compile(r"(\*\*.+?\*\*|__.+?__|`[^`\n]+`)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")
_BULLET_RE = re.compile(r"^(\s*)([-*+•])\s+(.*)$")
_HR_RE = re.compile(r"^\s{0,3}([-*_])(?:\s*\1){2,}\s*$")


def configure_tags(widget: tk.Text) -> None:
    """Настроить теги оформления для текстового виджета."""
    widget.tag_configure("h", font=theme.font(11, "bold"), foreground="#C4B5FD", spacing1=9, spacing3=3)
    widget.tag_configure("bold", font=theme.font(11, "bold"), foreground=theme.TEXT_BRIGHT)
    widget.tag_configure("code", font=theme.mono(10), foreground="#A5F3FC", background="#1B2434")
    widget.tag_configure(
        "codeblock",
        font=theme.mono(10),
        foreground="#CBD5E1",
        background="#131A27",
        lmargin1=10,
        lmargin2=10,
        spacing1=2,
        spacing3=2,
    )
    widget.tag_configure("bullet", foreground=theme.ACCENT_HOVER, font=theme.font(11, "bold"))
    widget.tag_configure("dim", foreground=theme.MUTED)
    widget.tag_configure("error", foreground=theme.RED, font=theme.font(11, "bold"))
    widget.tag_configure("error_body", foreground="#FFB4B4")
    widget.tag_configure(
        "placeholder",
        foreground=theme.MUTED,
        font=theme.font(11),
        justify="center",
        spacing1=64,
        spacing2=5,
    )
    widget.tag_configure("spacer", spacing1=6)


def _insert_inline(widget: tk.Text, text: str, base_tags: tuple[str, ...] = ()) -> None:
    pos = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > pos:
            widget.insert("end", text[pos : match.start()], base_tags)
        token = match.group(0)
        if token.startswith("**") and token.endswith("**") and len(token) > 4:
            widget.insert("end", token[2:-2], base_tags + ("bold",))
        elif token.startswith("__") and token.endswith("__") and len(token) > 4:
            widget.insert("end", token[2:-2], base_tags + ("bold",))
        elif token.startswith("`") and token.endswith("`") and len(token) > 2:
            widget.insert("end", token[1:-1], base_tags + ("code",))
        else:
            widget.insert("end", token, base_tags)
        pos = match.end()
    if pos < len(text):
        widget.insert("end", text[pos:], base_tags)


def render_markdown(
    widget: tk.Text,
    text: str,
    scroll_to_end: bool = True,
    *,
    preserve_scroll: bool = False,
) -> None:
    """Перерисовать текст с базовой Markdown-разметкой, сохраняя позицию прокрутки при необходимости."""
    prev_top = 0.0
    if preserve_scroll:
        try:
            prev_top = float(widget.yview()[0])
        except (tk.TclError, IndexError, ValueError):
            prev_top = 0.0

    widget.configure(state="normal")
    widget.delete("1.0", "end")

    in_code = False
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.rstrip()
        stripped = line.strip()

        if stripped.startswith("```"):
            in_code = not in_code
            continue

        if in_code:
            widget.insert("end", line + "\n", ("codeblock",))
            continue

        if _HR_RE.match(line):
            widget.insert("end", "─" * 28 + "\n", ("dim",))
            continue

        heading = _HEADING_RE.match(line)
        if heading:
            _insert_inline(widget, heading.group(1).strip(), ("h",))
            widget.insert("end", "\n")
            continue

        bullet = _BULLET_RE.match(line)
        if bullet:
            indent = len(bullet.group(1).expandtabs(4))
            marker = "•  " if indent < 2 else "◦  "
            widget.insert("end", marker, ("bullet",))
            _insert_inline(widget, bullet.group(3))
            widget.insert("end", "\n")
            continue

        if stripped.startswith(">"):
            widget.insert("end", "▎ ", ("dim",))
            _insert_inline(widget, stripped.lstrip("> ").strip(), ("dim",))
            widget.insert("end", "\n")
            continue

        _insert_inline(widget, line)
        widget.insert("end", "\n")

    widget.configure(state="disabled")
    if preserve_scroll:
        widget.yview_moveto(prev_top)
    elif scroll_to_end:
        widget.see("end")
    else:
        widget.yview_moveto(0.0)


def render_placeholder(widget: tk.Text, text: str) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("end", text + "\n", ("placeholder",))
    widget.configure(state="disabled")


def render_error(widget: tk.Text, title: str, detail: str = "") -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("end", title + "\n", ("error",))
    if detail:
        widget.insert("end", "\n")
        widget.insert("end", detail + "\n", ("error_body",))
    widget.configure(state="disabled")
    widget.see("1.0")
    widget.yview_moveto(0.0)
