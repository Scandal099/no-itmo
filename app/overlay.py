"""Главное окно приложения: оверлей, горячие клавиши, авто-режим, потоковый ответ."""

from __future__ import annotations

import copy
import logging
import queue
import threading
import time
import tkinter as tk
from typing import Any

from PIL import Image

from . import theme
from .anchors import AnchoredAnswers, match_anchors_frame, parse_anchors, strip_anchor_block
from .ai import AIError, stream_answer, warmup_connection
from .capture import (
    PreparedCapture,
    close_thread_mss,
    grab_screen_with_bounds,
    make_signature,
    prepare_capture,
    signature_diff,
)
from .clickthrough import ClickThroughController
from .config import (
    APP_NAME,
    DEFAULT_HOTKEYS,
    api_key_for,
    load_config,
    normalize_config,
    save_config,
)
from .hotkeys import HotkeyThread, build_bindings
from .markdown_view import (
    configure_tags,
    render_error,
    render_markdown,
    render_placeholder,
)
from .prompts import build_followup_prompt, build_solve_prompt
from .settings_dialog import SettingsDialog
from .widgets import FlatButton, make_dark_scrollbar
from .winapi import (
    WDA_EXCLUDEFROMCAPTURE,
    WDA_MONITOR,
    apply_stealth,
    virtual_screen_bounds,
)

log = logging.getLogger(__name__)

MIN_WIDTH = 400
MIN_HEIGHT = 230
ENTRY_PLACEHOLDER = "Спросить ещё…"
DEFAULT_EXPANDED_HEIGHT = 510


class OverlayApp:
    def __init__(self, cfg: dict[str, Any] | None = None):
        self.cfg = normalize_config(cfg if cfg is not None else load_config())
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title(APP_NAME)
        self.root.overrideredirect(True)
        self.root.configure(bg=theme.BORDER)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", float(self.cfg["overlay"]["alpha"]))

        # --- состояние
        self.queue: queue.Queue[tuple] = queue.Queue()
        self._closing = False
        self._settings_dialog: SettingsDialog | None = None
        self._hotkey_thread: HotkeyThread | None = None
        self._hotkey_errors: list[tuple[str, str, str]] = []

        self._gen = 0
        self._cancel_event: threading.Event | None = None
        self._busy = False
        self._solve_started_at = 0.0
        self._current_mode: str | None = None
        self._answer_text = ""
        self._has_chunk = False
        self._render_dirty = False
        self._last_rendered_text = ""
        self._last_render_at = 0.0
        self._stream_anchors_merged = False
        self._stream_anchor_brace_count = 0
        self._stream_anchor_sigs: set[tuple] = set()
        self._last_error: tuple[str, str] | None = None
        self._last_answer = ""
        self._history: list[str] = []
        self._history_index = -1
        self._last_image_bytes: bytes | None = None
        self._last_image_dims: tuple[int, int] | None = None
        self._last_raw_capture: Image.Image | None = None
        self._last_capture_bounds: tuple[int, int, int, int] | None = None
        self._last_solved_sig: Image.Image | None = None

        self._auto_enabled = bool(self.cfg.get("auto_enabled", False))
        self._fast_mode = bool(self.cfg.get("fast_mode", False))
        self._auto_probe_running = False
        self._final_save = False
        self._pending_sig: Image.Image | None = None
        self._pending_image: Image.Image | None = None
        self._pending_bounds: tuple[int, int, int, int] | None = None
        self._cooldown_until = 0.0
        self._tick_count = 0

        self._status_state = "idle"
        self._status_text = ""
        self._dots = 0
        self._anim_id: str | None = None
        self._idle_after_id: str | None = None
        self._save_after_id: str | None = None
        self._auto_after_id: str | None = None
        self._anchor_after_id: str | None = None
        self._anchor_probe_running = False
        self._anchor_delay_ms = 90
        self._anchor_req_queue: queue.Queue[tuple | None] = queue.Queue(maxsize=1)
        self._anchor_worker_thread: threading.Thread | None = None
        self._click_timer_id: str | None = None

        self._visible = True
        self._collapsed = bool(self.cfg["overlay"].get("collapsed", False))
        self._click_through = bool(self.cfg["overlay"].get("click_through", True))
        self._expanded_h = max(MIN_HEIGHT, int(self.cfg["overlay"].get("h", DEFAULT_EXPANDED_HEIGHT)))
        self._w = max(MIN_WIDTH, int(self.cfg["overlay"].get("w", 430)))
        self._h = self._expanded_h
        self._x = 0
        self._y = 0
        self._drag_offset: tuple[int, int] | None = None
        self._resize_start: tuple[int, int, int, int] | None = None
        self._placeholder_active = True
        self._stealth_mode = 0
        self.compact_h = 66

        self._build_ui()
        self._anchors = AnchoredAnswers(self.root, self.cfg)
        self._init_geometry()
        self._apply_layout(initial=True)
        self._click_ctrl = ClickThroughController(self.root)
        self._click_ctrl.set_enabled(self._click_through)
        self._click_ctrl.install()
        self._update_auto_button()
        self._update_fast_button()
        self._update_click_button()
        self._update_history_buttons()
        self._update_hotkey_labels()
        self._show_idle_status()
        self._refresh_answer_view()
        self._update_click_zone()

        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.bind("<Map>", self._on_map, add="+")
        self.root.bind("<Configure>", self._on_zone_event, add="+")
        self.root.bind("<Escape>", self._on_escape, add="+")
        self.root.bind_all("<MouseWheel>", self._on_mousewheel, add="+")
        self.root.bind("<Destroy>", self._on_destroy, add="+")

    # ================================================================== UI

    def _build_ui(self) -> None:
        self.outer = tk.Frame(self.root, bg=theme.BORDER)
        self.outer.pack(fill="both", expand=True)
        self.inner = tk.Frame(self.outer, bg=theme.BG)
        self.inner.pack(fill="both", expand=True, padx=1, pady=1)

        # ---------- Шапка
        self.header = tk.Frame(self.inner, bg=theme.HEADER, height=38)
        self.header.pack(fill="x")
        self.header.pack_propagate(False)

        self.brand = tk.Frame(self.header, bg=theme.HEADER, cursor="arrow")
        self.brand.pack(side="left", padx=(12, 0))
        self.brand_mark = tk.Canvas(
            self.brand, width=15, height=15, bg=theme.HEADER, highlightthickness=0, cursor="arrow"
        )
        self.brand_mark.create_oval(1, 1, 14, 14, fill=theme.ACCENT, outline="")
        self.brand_mark.create_oval(5, 5, 10, 10, fill=theme.HEADER, outline="")
        self.brand_mark.pack(side="left", pady=1)
        self.brand_title = tk.Label(
            self.brand,
            text=APP_NAME,
            bg=theme.HEADER,
            fg=theme.TEXT_BRIGHT,
            font=theme.font(10, "bold"),
            cursor="arrow",
        )
        self.brand_title.pack(side="left", padx=(7, 0))
        self.brand_hint = tk.Label(
            self.brand,
            text="Windows",
            bg=theme.HEADER,
            fg=theme.MUTED_DIM,
            font=theme.font(8),
            cursor="arrow",
        )
        self.brand_hint.pack(side="left", padx=(8, 0), pady=(2, 0))

        controls = tk.Frame(self.header, bg=theme.HEADER)
        controls.pack(side="right", padx=(0, 5))

        self.fast_btn = FlatButton(
            controls,
            "⚡",
            self.toggle_fast_mode,
            bg=theme.PANEL,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.YELLOW,
            font=theme.font(9, "bold"),
            padx=6,
            pady=4,
        )
        self.fast_btn.pack(side="left", padx=(0, 3), pady=7)
        self.auto_btn = FlatButton(
            controls,
            "АВТО",
            self.toggle_auto,
            bg=theme.PANEL,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            font=theme.font(8, "bold"),
            padx=7,
            pady=5,
        )
        self.auto_btn.pack(side="left", padx=(0, 3), pady=7)
        self.click_btn = FlatButton(
            controls,
            "F4",
            self.toggle_click_through,
            bg=theme.PANEL,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.TEXT,
            font=theme.font(8, "bold"),
            padx=6,
            pady=5,
        )
        self.click_btn.pack(side="left", padx=(0, 3), pady=7)
        self.hide_btn = FlatButton(
            controls,
            "F9",
            self.hide_fully,
            bg=theme.PANEL,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.TEXT,
            font=theme.font(8, "bold"),
            padx=6,
            pady=5,
        )
        self.hide_btn.pack(side="left", padx=(0, 3), pady=7)
        self.collapse_btn = FlatButton(
            controls,
            "—",
            self.toggle_collapse,
            bg=theme.HEADER,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.TEXT,
            font=theme.font(10, "bold"),
            padx=7,
            pady=5,
        )
        self.collapse_btn.pack(side="left", padx=1, pady=7)
        self.settings_btn = FlatButton(
            controls,
            "⚙",
            self.open_settings,
            bg=theme.HEADER,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.TEXT,
            font=theme.font(12),
            padx=7,
            pady=3,
        )
        self.settings_btn.pack(side="left", padx=1, pady=7)
        self.close_btn = FlatButton(
            controls,
            "✕",
            self.quit,
            bg=theme.HEADER,
            hover_bg="#3B2029",
            fg=theme.MUTED,
            hover_fg="#FF8F9A",
            font=theme.font(10, "bold"),
            padx=8,
            pady=5,
        )
        self.close_btn.pack(side="left", padx=(1, 0), pady=7)

        for widget in (self.header, self.brand, self.brand_mark, self.brand_title, self.brand_hint):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)

        tk.Frame(self.inner, bg=theme.BORDER, height=1).pack(fill="x")

        # ---------- Строка статуса
        self.status_row = tk.Frame(self.inner, bg=theme.BG)
        self.status_row.pack(fill="x", padx=12, pady=(7, 5))
        self.status_dot = tk.Canvas(
            self.status_row, width=9, height=9, bg=theme.BG, highlightthickness=0
        )
        self._status_dot_id = self.status_dot.create_oval(1, 1, 8, 8, fill=theme.GREEN, outline="")
        self.status_dot.pack(side="left", padx=(0, 7))
        self.status_label = tk.Label(
            self.status_row,
            text="",
            bg=theme.BG,
            fg=theme.MUTED,
            font=theme.font(9),
            anchor="w",
        )
        self.status_label.pack(side="left")

        status_actions = tk.Frame(self.status_row, bg=theme.BG)
        status_actions.pack(side="right")

        self.model_label = tk.Label(
            status_actions,
            text="",
            bg=theme.BG,
            fg=theme.MUTED_DIM,
            font=theme.font(8),
            anchor="e",
        )
        self.model_label.pack(side="left", padx=(0, 6))

        self.prev_btn = FlatButton(
            status_actions,
            "‹",
            self._history_prev,
            bg=theme.BG,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED_DIM,
            hover_fg=theme.TEXT,
            font=theme.font(10, "bold"),
            padx=4,
            pady=0,
        )
        self.prev_btn.pack(side="left")
        self.next_btn = FlatButton(
            status_actions,
            "›",
            self._history_next,
            bg=theme.BG,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED_DIM,
            hover_fg=theme.TEXT,
            font=theme.font(10, "bold"),
            padx=4,
            pady=0,
        )
        self.next_btn.pack(side="left", padx=(0, 2))
        self.copy_btn = FlatButton(
            status_actions,
            "⧉",
            self.copy_answer,
            bg=theme.BG,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.MUTED,
            hover_fg=theme.TEXT_BRIGHT,
            font=theme.font(9),
            padx=5,
            pady=0,
        )
        self.copy_btn.pack(side="left", padx=(0, 1))
        self.clear_btn = FlatButton(
            status_actions,
            "⌫",
            self.clear_answer,
            bg=theme.BG,
            hover_bg="#3B2029",
            fg=theme.MUTED_DIM,
            hover_fg="#FF8F9A",
            font=theme.font(9),
            padx=4,
            pady=0,
        )
        self.clear_btn.pack(side="left")

        # ---------- Нижняя панель (создаём, но пакуем в _apply_layout)
        self.bottom = tk.Frame(self.inner, bg=theme.BG)
        tk.Frame(self.bottom, bg=theme.BORDER, height=1).pack(fill="x", padx=10)
        self.bottom_row = tk.Frame(self.bottom, bg=theme.BG)
        self.bottom_row.pack(fill="x", padx=(10, 15), pady=(8, 10))

        self.solve_btn = FlatButton(
            self.bottom_row,
            "Решить",
            self.solve_now,
            bg=theme.ACCENT,
            hover_bg=theme.ACCENT_HOVER,
            fg="#FFFFFF",
            hover_fg="#FFFFFF",
            font=theme.font(9, "bold"),
            padx=11,
            pady=7,
        )
        self.solve_btn.pack(side="left")

        self.entry_border = tk.Frame(self.bottom_row, bg=theme.BORDER)
        self.entry_border.pack(side="left", fill="x", expand=True, padx=(8, 6))
        self.entry_var = tk.StringVar(value=ENTRY_PLACEHOLDER)
        self.followup_entry = tk.Entry(
            self.entry_border,
            textvariable=self.entry_var,
            bg=theme.PANEL_2,
            fg=theme.MUTED_DIM,
            insertbackground=theme.TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=theme.font(9),
            selectbackground="#36435C",
            selectforeground=theme.TEXT_BRIGHT,
        )
        self.followup_entry.pack(fill="x", ipady=5, ipadx=4, padx=1, pady=1)
        self.followup_entry.bind("<FocusIn>", self._entry_focus_in)
        self.followup_entry.bind("<FocusOut>", self._entry_focus_out)
        self.followup_entry.bind("<Return>", self._submit_followup)

        self.send_btn = FlatButton(
            self.bottom_row,
            "→",
            self._submit_followup,
            bg=theme.PANEL_2,
            hover_bg=theme.ACCENT,
            fg=theme.TEXT,
            hover_fg="#FFFFFF",
            font=theme.font(12, "bold"),
            padx=10,
            pady=4,
        )
        self.send_btn.pack(side="left")

        # ---------- Область ответа
        self.body = tk.Frame(self.inner, bg=theme.BG)
        self.answer = tk.Text(
            self.body,
            wrap="word",
            width=1,
            height=1,
            bg=theme.BG,
            fg=theme.TEXT,
            font=theme.font(11),
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=9,
            pady=2,
            selectbackground="#36435C",
            selectforeground=theme.TEXT_BRIGHT,
            cursor="arrow",
            spacing1=1,
            spacing2=2,
            spacing3=3,
            takefocus=0,
        )
        configure_tags(self.answer)
        self.answer_scroll = make_dark_scrollbar(self.body, self.answer.yview, bg=theme.BG)
        self.answer.configure(yscrollcommand=self.answer_scroll.set)
        self.answer_scroll.pack(side="right", fill="y", padx=(0, 2), pady=(3, 4))
        self.answer.pack(side="left", fill="both", expand=True, padx=(4, 0), pady=(0, 2))
        self.answer.configure(state="disabled")
        self.answer.bind("<Button-1>", lambda _e: self.root.focus_set())
        self.answer.bind("<Configure>", self._on_zone_event, add="+")
        self.body.bind("<Configure>", self._on_zone_event, add="+")

        # ---------- Ручка изменения размера
        self.grip = tk.Canvas(
            self.outer, width=13, height=13, bg=theme.BG, highlightthickness=0, cursor="arrow"
        )
        for offset in (4, 7, 10):
            self.grip.create_line(13, offset, offset, 13, fill=theme.MUTED_DIM, width=1)
        self.grip.bind("<ButtonPress-1>", self._start_resize)
        self.grip.bind("<B1-Motion>", self._on_resize)
        self.grip.bind("<ButtonRelease-1>", self._end_resize)

    # ================================================================== geometry

    def _init_geometry(self) -> None:
        # Компактная высота: шапка + разделитель + статус + отступы + рамка.
        self.root.update_idletasks()
        header_h = self.header.winfo_reqheight()
        status_h = self.status_row.winfo_reqheight()
        self.compact_h = max(58, header_h + 1 + status_h + 12 + 2)

        left, top, right, bottom = virtual_screen_bounds()
        primary_right = self.root.winfo_screenwidth()

        if self.cfg["overlay"].get("x") is not None and self.cfg["overlay"].get("y") is not None:
            self._x = int(self.cfg["overlay"]["x"])
            self._y = int(self.cfg["overlay"]["y"])
        else:
            self._x = primary_right - self._w - 24
            self._y = 96

        # Не даём окну полностью уехать за пределы виртуального экрана.
        self._x = max(left - self._w + 120, min(self._x, right - 120))
        self._y = max(top, min(self._y, bottom - 64))
        self._h = self.compact_h if self._collapsed else self._expanded_h

    def _apply_layout(self, initial: bool = False) -> None:
        """Показать/скрыть тело и нижнюю панель в соответствии с self._collapsed."""
        if self._collapsed:
            self.body.pack_forget()
            self.bottom.pack_forget()
            self.grip.place_forget()
            self._h = self.compact_h
            self.collapse_btn.configure(text="▢")
        else:
            self.bottom.pack(side="bottom", fill="x")
            self.body.pack(fill="both", expand=True)
            self.grip.place(relx=1.0, rely=1.0, anchor="se", x=-1, y=-1)
            self._h = self._expanded_h
            self.collapse_btn.configure(text="—")
        self.root.geometry(f"{self._w}x{self._h}+{self._x}+{self._y}")
        self.cfg["overlay"]["collapsed"] = self._collapsed
        controller = getattr(self, "_click_ctrl", None)
        if controller is not None:
            controller.refresh()
        self._update_click_zone()
        self._update_avoid_rect()
        self._update_brand_hint()
        try:
            self.root.after_idle(self._update_click_zone)
        except tk.TclError:
            pass
        if not initial:
            self._schedule_save()

    # ---------- click-through (клики сквозь текст ответа)

    def _update_brand_hint(self) -> None:
        try:
            w = self.root.winfo_width()
            if w <= 1:
                w = self._w
            if w < 490:
                if self.brand_hint.winfo_ismapped():
                    self.brand_hint.pack_forget()
            else:
                if not self.brand_hint.winfo_ismapped():
                    self.brand_hint.pack(side="left", padx=(8, 0), pady=(2, 0))
        except tk.TclError:
            pass

    def _update_avoid_rect(self) -> None:
        anchors = getattr(self, "_anchors", None)
        if anchors is None:
            return
        if not self._visible or self._collapsed:
            anchors.set_avoid_rect(None)
            return
        try:
            x = self.root.winfo_rootx()
            y = self.root.winfo_rooty()
            w = self.root.winfo_width()
            h = self.root.winfo_height()
            if w > 10 and h > 10:
                anchors.set_avoid_rect((x, y, x + w, y + h))
            else:
                anchors.set_avoid_rect(None)
        except tk.TclError:
            anchors.set_avoid_rect(None)

    def _on_zone_event(self, _event=None) -> None:
        self._update_click_zone()
        self._update_avoid_rect()
        self._update_brand_hint()

    def _update_click_zone(self) -> None:
        """Обновить экранный прямоугольник текста, сквозь который проходят клики."""
        controller = getattr(self, "_click_ctrl", None)
        if controller is None:
            return
        if not self._click_through or self._collapsed or not self._visible:
            controller.clear_zone()
            self._stop_click_timer()
            return
        try:
            x = self.answer.winfo_rootx()
            y = self.answer.winfo_rooty()
            w = self.answer.winfo_width()
            h = self.answer.winfo_height()
        except tk.TclError:
            controller.clear_zone()
            return
        if w > 1 and h > 1:
            controller.set_zone((x, y, x + w, y + h))
            self._ensure_click_timer()
        else:
            controller.clear_zone()

    def _ensure_click_timer(self) -> None:
        if self._closing or self._click_timer_id is not None:
            return
        if not (self._click_through and self._visible and not self._collapsed):
            return
        try:
            self._click_timer_id = self.root.after(15, self._tick_click_pointer)
        except tk.TclError:
            self._click_timer_id = None

    def _stop_click_timer(self) -> None:
        if self._click_timer_id is not None:
            try:
                self.root.after_cancel(self._click_timer_id)
            except tk.TclError:
                pass
            self._click_timer_id = None

    def toggle_click_through(self) -> None:
        if self._closing:
            return
        self._click_through = not self._click_through
        self.cfg["overlay"]["click_through"] = self._click_through
        self._click_ctrl.set_enabled(self._click_through)
        self._update_click_button()
        self._update_click_zone()
        self._schedule_save()
        if not self._busy and self._settings_dialog is None:
            text = "Клики сквозь текст: вкл" if self._click_through else "Клики сквозь текст: выкл"
            self._set_status(text, "done", auto_idle=True, idle_delay=2200)

    def _tick_click_pointer(self) -> None:
        """Каждые ~15 мс проверяем курсор: над текстом — пропускаем клики, вне — ловим."""
        self._click_timer_id = None
        if self._closing:
            return
        if not (self._click_through and self._visible and not self._collapsed):
            return
        try:
            self._click_ctrl.update_pointer()
        except Exception:
            pass
        if not self._closing:
            self._ensure_click_timer()

    def _remember_geometry(self) -> None:
        try:
            self._w = self.root.winfo_width()
            current_h = self.root.winfo_height()
            if not self._collapsed:
                self._h = current_h
                self._expanded_h = max(MIN_HEIGHT, current_h)
            self._x = self.root.winfo_x()
            self._y = self.root.winfo_y()
        except tk.TclError:
            pass
        self.cfg["overlay"].update(
            {
                "x": self._x,
                "y": self._y,
                "w": self._w,
                "h": self._expanded_h,
                "collapsed": self._collapsed,
            }
        )
        self._schedule_save()

    # ---------- перетаскивание

    def _start_drag(self, event) -> None:
        self._drag_offset = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag(self, event) -> None:
        if self._drag_offset is None:
            return
        dx, dy = self._drag_offset
        self._x = event.x_root - dx
        self._y = event.y_root - dy
        self.root.geometry(f"+{self._x}+{self._y}")
        self._update_click_zone()

    def _end_drag(self, _event=None) -> None:
        if self._drag_offset is None:
            return
        self._drag_offset = None
        # Мягко ограничиваем, чтобы окно не потерялось.
        left, top, right, bottom = virtual_screen_bounds()
        self._x = max(left - self._w + 120, min(self._x, right - 120))
        self._y = max(top, min(self._y, bottom - 64))
        self.root.geometry(f"+{self._x}+{self._y}")
        self._update_click_zone()
        self._remember_geometry()

    # ---------- изменение размера

    def _start_resize(self, event) -> None:
        if self._collapsed:
            return
        self._resize_start = (
            self.root.winfo_width(),
            self.root.winfo_height(),
            event.x_root,
            event.y_root,
        )

    def _on_resize(self, event) -> None:
        if self._resize_start is None or self._collapsed:
            return
        w0, h0, x0, y0 = self._resize_start
        _, _, right, bottom_bounds = virtual_screen_bounds()
        max_w = max(MIN_WIDTH, right - self.root.winfo_x() - 4)
        max_h = max(MIN_HEIGHT, bottom_bounds - self.root.winfo_y() - 4)
        width = max(MIN_WIDTH, min(max_w, w0 + event.x_root - x0))
        height = max(MIN_HEIGHT, min(max_h, h0 + event.y_root - y0))
        self._w = width
        self._h = height
        self._expanded_h = height
        self.root.geometry(f"{width}x{height}+{self._x}+{self._y}")
        self._update_click_zone()

    def _end_resize(self, _event=None) -> None:
        if self._resize_start is None:
            return
        self._resize_start = None
        self._update_click_zone()
        self._remember_geometry()

    # ---------- колесо мыши / прозрачность

    def _on_mousewheel(self, event):
        try:
            if event.widget.winfo_toplevel() is not self.root:
                return None
        except (AttributeError, tk.TclError):
            return None
        if event.state & 0x0004:  # Ctrl зажат
            self._change_opacity(0.04 if event.delta > 0 else -0.04)
            return "break"
        if self._collapsed:
            return None
        steps = int(-event.delta / 120)
        if steps == 0:
            steps = -1 if event.delta > 0 else 1
        self.answer.yview_scroll(steps, "units")
        return "break"

    def _change_opacity(self, delta: float) -> None:
        alpha = round(max(0.25, min(1.0, float(self.cfg["overlay"]["alpha"]) + delta)), 2)
        self.cfg["overlay"]["alpha"] = alpha
        self.root.attributes("-alpha", alpha)
        self._schedule_save()

    # ================================================================== статус

    def _idle_status_text(self) -> str:
        if not self._has_key():
            return "Укажите API-ключ в настройках  ⚙"
        solve_hk = self.cfg["hotkeys"].get("solve", "F8")
        if self._auto_enabled:
            return f"Авто: слежу за экраном  ·  {solve_hk} — решить"
        return f"Готов  ·  {solve_hk} — решить"

    def _show_idle_status(self) -> None:
        if not self._has_key():
            self._set_status(self._idle_status_text(), "error")
        else:
            self._set_status(self._idle_status_text(), "idle")

    def _set_status(self, text: str, state: str = "idle", auto_idle: bool = False, idle_delay: int = 3200) -> None:
        self._cancel_idle_timer()
        self._status_text = text
        self._status_state = state
        self._dots = 0
        self._render_status()
        if state == "working":
            self._ensure_animation()
        if auto_idle:
            self._idle_after_id = self.root.after(idle_delay, self._restore_idle)

    def _render_status(self) -> None:
        palette = {
            "idle": (theme.GREEN, theme.MUTED),
            "working": (theme.YELLOW, theme.YELLOW),
            "done": (theme.GREEN, theme.GREEN),
            "error": (theme.RED, theme.RED),
        }
        dot_color, text_color = palette.get(self._status_state, (theme.GREEN, theme.MUTED))
        text = self._status_text
        if self._status_state == "working":
            elapsed = max(0.0, time.monotonic() - self._solve_started_at) if self._solve_started_at > 0 else 0.0
            if elapsed >= 0.4:
                text = f"{text}{'.' * self._dots}  {elapsed:.1f}с"
            else:
                text += "." * self._dots
        try:
            self.status_dot.itemconfigure(self._status_dot_id, fill=dot_color)
            self.status_label.configure(text=text, fg=text_color)
        except tk.TclError:
            pass

    def _ensure_animation(self) -> None:
        if self._anim_id is None and not self._closing:
            self._anim_id = self.root.after(250, self._tick_animation)

    def _tick_animation(self) -> None:
        self._anim_id = None
        if self._closing:
            return
        if self._status_state == "working" and self._busy:
            self._dots = (self._dots + 1) % 4
            self._render_status()
            self._ensure_animation()

    def _cancel_idle_timer(self) -> None:
        if self._idle_after_id is not None:
            try:
                self.root.after_cancel(self._idle_after_id)
            except tk.TclError:
                pass
            self._idle_after_id = None

    def _restore_idle(self) -> None:
        self._idle_after_id = None
        if self._closing or self._busy:
            return
        if self._settings_dialog is not None:
            return
        self._show_idle_status()

    def _update_auto_button(self) -> None:
        if self._auto_enabled:
            self.auto_btn.set_palette(
                bg="#1D3A31", hover_bg="#274C41", fg=theme.GREEN, hover_fg="#7FF0BE"
            )
        else:
            self.auto_btn.set_palette(
                bg=theme.PANEL, hover_bg=theme.PANEL_HOVER, fg=theme.MUTED, hover_fg=theme.TEXT
            )

    def _update_fast_button(self) -> None:
        if self._fast_mode:
            self.fast_btn.set_palette(
                bg="#362C17", hover_bg="#473A1F", fg=theme.YELLOW, hover_fg="#FFE08A"
            )
        else:
            self.fast_btn.set_palette(
                bg=theme.PANEL, hover_bg=theme.PANEL_HOVER, fg=theme.MUTED, hover_fg=theme.YELLOW
            )

    def _update_click_button(self) -> None:
        if self._click_through:
            self.click_btn.set_palette(
                bg="#1F2442", hover_bg="#2B315A", fg=theme.ACCENT_HOVER, hover_fg="#C4B5FD"
            )
        else:
            self.click_btn.set_palette(
                bg=theme.PANEL, hover_bg=theme.PANEL_HOVER, fg=theme.MUTED, hover_fg=theme.TEXT
            )

    def toggle_fast_mode(self) -> None:
        if self._closing:
            return
        self._fast_mode = not self._fast_mode
        self.cfg["fast_mode"] = self._fast_mode
        self._update_fast_button()
        self._schedule_save()
        if not self._busy and self._settings_dialog is None:
            text = "Быстрый режим: вкл (только ответы)" if self._fast_mode else "Быстрый режим: выкл (с пояснениями)"
            self._set_status(text, "done", auto_idle=True, idle_delay=2200)

    def copy_answer(self) -> None:
        if self._closing:
            return
        text = strip_anchor_block(self._answer_text or self._last_answer).strip()
        if not text:
            if not self._busy and self._settings_dialog is None:
                self._set_status("Нечего копировать", "idle", auto_idle=True, idle_delay=1600)
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
            if not self._busy and self._settings_dialog is None:
                self._set_status("Ответ скопирован", "done", auto_idle=True, idle_delay=1800)
        except tk.TclError:
            pass

    def _push_history(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        if self._history and self._history[-1] == clean:
            self._history_index = len(self._history) - 1
            self._update_history_buttons()
            return
        self._history.append(clean)
        if len(self._history) > 15:
            self._history = self._history[-15:]
        self._history_index = len(self._history) - 1
        self._update_history_buttons()

    def _history_prev(self) -> None:
        if self._closing or self._busy or self._history_index <= 0:
            return
        self._history_index -= 1
        self._show_history_entry()

    def _history_next(self) -> None:
        if self._closing or self._busy or self._history_index < 0 or self._history_index >= len(self._history) - 1:
            return
        self._history_index += 1
        self._show_history_entry()

    def _show_history_entry(self) -> None:
        if not (0 <= self._history_index < len(self._history)):
            return
        text = self._history[self._history_index]
        self._answer_text = text
        self._last_error = None
        self._last_rendered_text = ""
        self._update_history_buttons()
        if not self._collapsed:
            render_markdown(self.answer, text, scroll_to_end=False)
            self._last_rendered_text = text
        if self._settings_dialog is None:
            self._set_status(
                f"История {self._history_index + 1}/{len(self._history)}",
                "idle",
                auto_idle=True,
                idle_delay=2000,
            )

    def _update_history_buttons(self) -> None:
        has_prev = self._history_index > 0
        has_next = 0 <= self._history_index < len(self._history) - 1
        self.prev_btn.set_palette(fg=theme.TEXT if has_prev else theme.MUTED_DIM)
        self.next_btn.set_palette(fg=theme.TEXT if has_next else theme.MUTED_DIM)

    def _on_escape(self, _event=None) -> None:
        if self._busy and self._settings_dialog is None:
            self._cancel_active()
            self._gen += 1
            self._busy = False
            self._current_mode = None
            self._set_status("Отменено", "idle", auto_idle=True, idle_delay=1800)

    def _update_hotkey_labels(self) -> None:
        solve_hk = self.cfg["hotkeys"].get("solve", "F8")
        if len(solve_hk) <= 4:
            self.solve_btn.configure(text=f"Решить  {solve_hk.upper()}")
        else:
            self.solve_btn.configure(text="Решить")
        toggle_hk = self.cfg["hotkeys"].get("toggle", "F9")
        self.hide_btn.configure(text=toggle_hk.upper() if len(toggle_hk) <= 4 else "◌")
        click_hk = self.cfg["hotkeys"].get("click_through", "F4")
        self.click_btn.configure(text=click_hk.upper() if len(click_hk) <= 4 else "F4")
        self._update_model_label()

    def _update_model_label(self) -> None:
        model = self.cfg.get("model", "")
        short = model if len(model) <= 18 else model[:16] + "…"
        self.model_label.configure(text=short)

    def _placeholder_text(self) -> str:
        solve_hk = self.cfg["hotkeys"].get("solve", "F8")
        return (
            f"Нажмите {solve_hk} или «Решить» —\n"
            "ответ по заданию появится здесь.\n"
            "Окно не отображается в захвате экрана."
        )

    def _refresh_answer_view(self) -> None:
        if self._collapsed:
            return
        if self._answer_text:
            clean = strip_anchor_block(self._answer_text)
            render_markdown(self.answer, clean, scroll_to_end=False)
            self._last_rendered_text = clean
        elif self._busy:
            render_placeholder(self.answer, "Анализирую задание…")
            self._last_rendered_text = ""
        elif self._last_error is not None:
            render_error(self.answer, self._last_error[0], self._last_error[1])
            self._last_rendered_text = ""
        else:
            render_placeholder(self.answer, self._placeholder_text())
            self._last_rendered_text = ""

    # ================================================================== окно

    def _on_map(self, event) -> None:
        if event.widget is self.root and not self._closing:
            self.root.after(25, self._apply_stealth)

    def _apply_stealth(self) -> None:
        if self._closing:
            return
        mode = apply_stealth(self.root, exclude=True)
        self._stealth_mode = mode
        self._update_click_zone()

    def _show_window(self) -> None:
        if self._visible:
            return
        self._visible = True
        self._anchors.set_visible(True)
        try:
            self.root.deiconify()
            self.root.update_idletasks()
            self._apply_stealth()
            self._click_ctrl.refresh()
            self._update_click_zone()
            self._update_avoid_rect()
            self.root.after(50, self._apply_stealth)
        except tk.TclError:
            pass

    def _hide_window(self) -> None:
        if not self._visible:
            return
        self._visible = False
        self._anchors.set_visible(False)
        self._update_click_zone()
        self._update_avoid_rect()
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def toggle_visible(self) -> None:
        if self._visible:
            self._hide_window()
        else:
            self._show_window()
            self._refresh_answer_view()

    def hide_fully(self) -> None:
        """Полностью скрыть окно (как F9): не видно даже на своём экране."""
        if self._closing:
            return
        self._hide_window()

    def toggle_collapse(self) -> None:
        if self._closing:
            return
        if not self._collapsed:
            current_h = self.root.winfo_height()
            self._expanded_h = max(MIN_HEIGHT, current_h)
            self._collapsed = True
        else:
            self._collapsed = False
        self._apply_layout()
        if self._collapsed:
            # Скрытое поле ввода не должно перехватывать клавиатуру.
            try:
                self.root.focus_set()
            except tk.TclError:
                pass
        else:
            self._refresh_answer_view()

    # ================================================================== настройки

    def _on_settings_saved(self, new_cfg: dict[str, Any]) -> None:
        old_hotkeys = copy.deepcopy(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))
        new_cfg = normalize_config(new_cfg)
        new_cfg["auto_enabled"] = self._auto_enabled
        new_cfg["overlay"] = copy.deepcopy(self.cfg["overlay"])
        save_config(new_cfg)  # ошибка записи всплывёт в диалоге
        self.cfg = new_cfg
        self._fast_mode = bool(self.cfg.get("fast_mode", False))
        try:
            self.root.attributes("-alpha", float(self.cfg["overlay"]["alpha"]))
        except tk.TclError:
            pass
        self._update_auto_button()
        self._update_fast_button()
        self._update_click_button()
        self._update_hotkey_labels()
        self._anchors.enabled = bool(self.cfg.get("anchors_enabled", True))
        if not self._anchors.enabled:
            self._anchors.clear()
        elif self._visible and self._settings_dialog is None:
            self._anchors.set_visible(True)
        self._pending_sig = None
        self._pending_image = None
        self._pending_bounds = None
        self._cooldown_until = 0.0
        if new_cfg.get("hotkeys") != old_hotkeys:
            if self._hotkey_thread is not None:
                self._hotkey_thread.stop()
                self._hotkey_thread = None
            self._start_hotkeys()
        if self._has_key():
            warmup_connection(self.cfg)
        if not self._busy:
            self._last_error = None
            self._show_idle_status()
            self._refresh_answer_view()
        log.info("Настройки сохранены: provider=%s model=%s", self.cfg["provider"], self.cfg["model"])

    def _on_settings_closed(self) -> None:
        self._settings_dialog = None
        if self._closing:
            return
        self._anchors.set_visible(self._visible)
        self._apply_stealth()
        if not self._busy:
            self._show_idle_status()
            self._refresh_answer_view()

    def open_settings(self) -> None:
        if self._closing:
            return
        if self._settings_dialog is not None:
            try:
                self._settings_dialog.top.lift()
                self._settings_dialog.top.focus_force()
            except tk.TclError:
                pass
            return
        self._show_window()
        self.cfg["auto_enabled"] = self._auto_enabled
        self.cfg["fast_mode"] = self._fast_mode
        try:
            self._settings_dialog = SettingsDialog(
                self.root,
                self.cfg,
                on_save=self._on_settings_saved,
                on_close=self._on_settings_closed,
            )
        except Exception as exc:  # pragma: no cover
            log.exception("Не удалось открыть настройки")
            self._settings_dialog = None
            self._set_status(f"Ошибка настроек: {exc}", "error", auto_idle=True, idle_delay=5000)
        if self._settings_dialog is not None:
            self._anchors.set_visible(False)

    # ================================================================== решение

    def _has_key(self) -> bool:
        return bool(api_key_for(self.cfg))

    def _require_key(self) -> None:
        self._set_status("Укажите API-ключ в настройках  ⚙", "error")
        self.open_settings()

    def _cancel_active(self) -> None:
        if self._cancel_event is not None:
            self._cancel_event.set()
            self._cancel_event = None

    def _launch(
        self,
        *,
        mode: str,
        image: Image.Image | None = None,
        image_bounds: tuple[int, int, int, int] | None = None,
        pre_sig: Image.Image | None = None,
        image_bytes: bytes | None = None,
        image_dims: tuple[int, int] | None = None,
        followup_question: str | None = None,
        previous_answer: str | None = None,
        initial_status: str = "Анализирую экран",
    ) -> None:
        if self._closing:
            return
        self._cancel_active()
        self._gen += 1
        gen = self._gen
        cancel = threading.Event()
        self._cancel_event = cancel
        self._busy = True
        self._solve_started_at = time.monotonic()
        self._current_mode = mode
        self._answer_text = ""
        self._has_chunk = False
        self._render_dirty = False
        self._last_rendered_text = ""
        self._last_render_at = 0.0
        self._stream_anchors_merged = False
        self._stream_anchor_brace_count = 0
        self._stream_anchor_sigs = set()
        self._last_error = None
        if mode != "followup":
            self._last_raw_capture = None
            self._last_capture_bounds = None
        self._set_status(initial_status, "working")
        if not self._collapsed:
            render_placeholder(self.answer, "Анализирую задание…")
        cfg_snapshot = copy.deepcopy(self.cfg)
        worker = threading.Thread(
            target=self._solve_worker,
            kwargs={
                "gen": gen,
                "cfg": cfg_snapshot,
                "mode": mode,
                "cancel": cancel,
                "image": image,
                "image_bounds": image_bounds,
                "pre_sig": pre_sig,
                "image_bytes": image_bytes,
                "image_dims": image_dims,
                "followup_question": followup_question,
                "previous_answer": previous_answer,
                "started_at": self._solve_started_at,
            },
            name=f"solver-{gen}",
            daemon=True,
        )
        worker.start()

    def _solve_worker(
        self,
        *,
        gen: int,
        cfg: dict[str, Any],
        mode: str,
        cancel: threading.Event,
        image: Image.Image | None,
        image_bounds: tuple[int, int, int, int] | None,
        pre_sig: Image.Image | None,
        image_bytes: bytes | None,
        image_dims: tuple[int, int] | None,
        followup_question: str | None,
        previous_answer: str | None,
        started_at: float,
    ) -> None:
        try:
            fast_mode = bool(cfg.get("fast_mode", False))
            if image_bytes is not None:
                jpeg = image_bytes
                dims = image_dims or (0, 0)
                sig = pre_sig
                raw_image = None
                bounds = None
            else:
                if image is None:
                    active_only = bool(cfg.get("capture_active_monitor", True))
                    image, bounds = grab_screen_with_bounds(active_only=active_only)
                else:
                    bounds = image_bounds if image_bounds is not None else virtual_screen_bounds()
                if cancel.is_set():
                    return
                raw_image = image
                max_side = int(cfg["image_max_side"])
                quality = int(cfg["jpeg_quality"])
                if fast_mode:
                    max_side = min(max_side, 1366)
                    quality = min(quality, 76)
                prepared: PreparedCapture = prepare_capture(
                    image, max_side, quality, fast=fast_mode
                )
                if cancel.is_set():
                    return
                jpeg = prepared.jpeg
                dims = (prepared.width, prepared.height)
                sig = pre_sig if pre_sig is not None else prepared.signature

            if mode == "followup":
                prompt = build_followup_prompt(followup_question or "", previous_answer)
            else:
                prompt = build_solve_prompt(
                    anchors_enabled=bool(cfg.get("anchors_enabled", True)),
                    fast_mode=fast_mode,
                )

            if cancel.is_set() or self._closing:
                return
            self.queue.put(("start", gen, mode, sig, dims, jpeg, raw_image, bounds))

            for chunk in stream_answer(cfg, jpeg, prompt, cancel):
                if cancel.is_set() or self._closing:
                    return
                self.queue.put(("chunk", gen, chunk))

            if cancel.is_set() or self._closing:
                return
            elapsed = max(0.0, time.monotonic() - started_at)
            self.queue.put(("done", gen, mode, elapsed))
        except AIError as exc:
            if not cancel.is_set() and not self._closing:
                self.queue.put(("error", gen, mode, str(exc)))
        except Exception as exc:  # noqa: BLE001
            log.exception("Непредвиденная ошибка при решении")
            if not cancel.is_set() and not self._closing:
                self.queue.put(("error", gen, mode, f"Непредвиденная ошибка: {exc}"))
        finally:
            close_thread_mss()

    def solve_now(self) -> None:
        if self._closing:
            return
        if not self._has_key():
            self._require_key()
            return
        if not self._visible:
            self._show_window()
        if self._settings_dialog is not None:
            return
        # Поднять окно поверх полноэкранного браузера, не забирая фокус.
        self._apply_stealth()
        self._launch(mode="solve", initial_status="Снимаю экран")

    # ---------- уточняющий вопрос

    def _entry_focus_in(self, _event=None) -> None:
        if self._placeholder_active:
            self._placeholder_active = False
            self.entry_var.set("")
            self.followup_entry.configure(fg=theme.TEXT)

    def _entry_focus_out(self, _event=None) -> None:
        if not self.entry_var.get().strip():
            self._placeholder_active = True
            self.entry_var.set(ENTRY_PLACEHOLDER)
            self.followup_entry.configure(fg=theme.MUTED_DIM)

    def _reset_entry(self) -> None:
        self._placeholder_active = True
        self.entry_var.set(ENTRY_PLACEHOLDER)
        self.followup_entry.configure(fg=theme.MUTED_DIM)
        try:
            self.root.focus_set()
        except tk.TclError:
            pass

    def _submit_followup(self, _event=None):
        if self._closing or self._settings_dialog is not None:
            return "break"
        if self._placeholder_active:
            return "break"
        text = self.entry_var.get().strip()
        if not text:
            return "break"
        if not self._has_key():
            # Не очищаем поле, чтобы пользователь не потерял вопрос.
            self._require_key()
            return "break"
        self._reset_entry()
        self._start_followup(text)
        return "break"

    def _start_followup(self, question: str) -> None:
        has_previous_image = self._last_image_bytes is not None
        self._launch(
            mode="followup",
            image_bytes=self._last_image_bytes if has_previous_image else None,
            image_dims=self._last_image_dims if has_previous_image else None,
            followup_question=question,
            previous_answer=self._last_answer or None,
            initial_status="Уточняю у нейросети",
        )

    # ---------- очистка

    def clear_answer(self) -> None:
        if self._closing:
            return
        self._cancel_active()
        self._gen += 1
        self._busy = False
        self._current_mode = None
        self._answer_text = ""
        self._has_chunk = False
        self._render_dirty = False
        self._last_rendered_text = ""
        self._stream_anchors_merged = False
        self._stream_anchor_brace_count = 0
        self._stream_anchor_sigs = set()
        self._last_error = None
        self._last_answer = ""
        self._last_image_bytes = None
        self._last_image_dims = None
        self._last_raw_capture = None
        self._last_capture_bounds = None
        self._pending_sig = None
        self._pending_image = None
        self._pending_bounds = None
        self._anchors.clear()
        if self._settings_dialog is None:
            self._show_idle_status()
        self._refresh_answer_view()

    # ================================================================== авто-режим

    def toggle_auto(self) -> None:
        if self._closing:
            return
        self._auto_enabled = not self._auto_enabled
        self.cfg["auto_enabled"] = self._auto_enabled
        self._pending_sig = None
        self._pending_image = None
        self._cooldown_until = 0.0
        self._update_auto_button()
        if not self._busy and self._settings_dialog is None:
            self._show_idle_status()
        self._schedule_save()
        if self._auto_enabled and not self._has_key():
            self._require_key()

    def _auto_interval_ms(self) -> int:
        return max(400, int(float(self.cfg.get("auto_interval", 1.2)) * 1000))

    def _auto_tick(self) -> None:
        self._auto_after_id = None
        if self._closing:
            return
        self._tick_count += 1
        if self._tick_count % 12 == 0 and self._visible and self._settings_dialog is None:
            self._apply_stealth()
        self._update_click_zone()
        now = time.monotonic()
        if (
            self._auto_enabled
            and self._has_key()
            and not self._busy
            and not self._auto_probe_running
            and self._settings_dialog is None
            and now >= self._cooldown_until
        ):
            self._auto_probe_running = True
            threading.Thread(target=self._auto_probe_worker, name="auto-probe", daemon=True).start()
        try:
            self._auto_after_id = self.root.after(self._auto_interval_ms(), self._auto_tick)
        except tk.TclError:
            self._auto_after_id = None

    def _auto_probe_worker(self) -> None:
        try:
            active_only = bool(self.cfg.get("capture_active_monitor", True))
            image, bounds = grab_screen_with_bounds(active_only=active_only)
            sig = make_signature(image)
            if self._closing:
                return
            self.queue.put(("auto_probe", sig, image, bounds, None))
        except Exception as exc:  # noqa: BLE001
            if not self._closing:
                self.queue.put(("auto_probe", None, None, None, str(exc)))
        finally:
            close_thread_mss()

    def _evaluate_auto_probe(
        self, sig: Image.Image, image: Image.Image, bounds: tuple[int, int, int, int] | None
    ) -> None:
        if not self._auto_enabled or self._busy or self._closing or self._settings_dialog is not None:
            return
        if not self._has_key():
            return
        cfg = self.cfg
        if self._last_solved_sig is None:
            self._trigger_auto_solve(image, sig, bounds)
            return
        diff = signature_diff(sig, self._last_solved_sig)
        if diff < float(cfg["auto_diff_threshold"]):
            self._pending_sig = None
            self._pending_image = None
            self._pending_bounds = None
            return
        if self._pending_sig is not None:
            stable_diff = signature_diff(sig, self._pending_sig)
            if stable_diff <= float(cfg["auto_stable_threshold"]):
                self._pending_sig = None
                self._pending_image = None
                self._pending_bounds = None
                self._trigger_auto_solve(image, sig, bounds)
                return
        self._pending_sig = sig
        self._pending_image = image
        self._pending_bounds = bounds

    def _trigger_auto_solve(
        self, image: Image.Image, sig: Image.Image, bounds: tuple[int, int, int, int] | None = None
    ) -> None:
        if self._busy or self._closing:
            return
        self._launch(
            mode="auto",
            image=image,
            image_bounds=bounds,
            pre_sig=sig,
            initial_status="Анализирую экран",
        )

    # ================================================================== ответы возле вопросов

    def _try_merge_stream_anchors(self) -> None:
        """Показывать карточки по одной, как только в потоке закрылся очередной объект JSON."""
        if self._current_mode == "followup" or not self._anchors.enabled:
            return
        upper = self._answer_text.upper()
        start_pos = upper.find("<<<ANCHORS>>>")
        if start_pos < 0:
            return
        tail = self._answer_text[start_pos:]
        brace_count = tail.count("}")
        if brace_count == 0 or brace_count == self._stream_anchor_brace_count:
            return
        self._stream_anchor_brace_count = brace_count
        _clean, anchors = parse_anchors(self._answer_text, image_dims=self._last_image_dims)
        if not anchors:
            return
        fresh = [
            spec
            for spec in anchors
            if (spec.number, spec.answer, spec.x, spec.y, spec.w, spec.h) not in self._stream_anchor_sigs
        ]
        if not fresh:
            return
        for spec in fresh:
            self._stream_anchor_sigs.add((spec.number, spec.answer, spec.x, spec.y, spec.w, spec.h))
        self._anchors.merge_anchors(
            fresh,
            self._last_raw_capture,
            self._last_capture_bounds,
            preserve_probe_gray=self._stream_anchors_merged,
        )
        self._stream_anchors_merged = True
        self._request_anchor_probe()

    def _start_anchor_worker(self) -> None:
        if self._anchor_worker_thread is not None and self._anchor_worker_thread.is_alive():
            return
        self._anchor_worker_thread = threading.Thread(
            target=self._anchor_worker_loop, name="anchor-tracker", daemon=True
        )
        self._anchor_worker_thread.start()

    def _stop_anchor_worker(self) -> None:
        try:
            while True:
                self._anchor_req_queue.get_nowait()
        except queue.Empty:
            pass
        try:
            self._anchor_req_queue.put_nowait(None)
        except queue.Full:
            pass

    def _anchor_worker_loop(self) -> None:
        """Постоянный фоновый поток трекера с переиспользуемым mss.MSS() (без пересоздания потоков и DC)."""
        try:
            while not self._closing:
                task = self._anchor_req_queue.get()
                if task is None or self._closing:
                    break
                generation, snapshot, previous_gray, probe_bounds = task
                try:
                    frame, _bounds = grab_screen_with_bounds(bounds=probe_bounds)
                    results, gray, shift = match_anchors_frame(snapshot, frame, previous_gray)
                    if not self._closing:
                        self.queue.put(("anchor_probe", generation, results, gray, shift))
                except Exception as exc:  # noqa: BLE001
                    if not self._closing:
                        self.queue.put(("anchor_probe", generation, None, None, 0))
                        log.debug("Не удалось обновить позиции ответов: %s", exc)
        finally:
            close_thread_mss()

    def _request_anchor_probe(self) -> None:
        if (
            self._closing
            or self._anchor_probe_running
            or not self._anchors.has_items
            or not self._anchors.visible
            or not self._visible
            or self._settings_dialog is not None
        ):
            return
        generation, snapshot, previous_gray = self._anchors.match_snapshot()
        if not snapshot:
            return
        self._start_anchor_worker()
        self._anchor_probe_running = True
        try:
            self._anchor_req_queue.put_nowait(
                (generation, snapshot, previous_gray, self._anchors.probe_bounds)
            )
        except queue.Full:
            self._anchor_probe_running = False

    def _anchor_tick(self) -> None:
        self._anchor_after_id = None
        if self._closing:
            return
        self._anchors.reapply_stealth()
        self._request_anchor_probe()
        if not self._anchors.has_items or not self._visible:
            delay = 220
        elif self._anchors.visible_count == 0:
            delay = 160
        else:
            delay = self._anchor_delay_ms
        try:
            self._anchor_after_id = self.root.after(delay, self._anchor_tick)
        except tk.TclError:
            self._anchor_after_id = None

    # ================================================================== очередь событий

    def _pump_queue(self) -> None:
        if self._closing:
            return
        try:
            while True:
                try:
                    event = self.queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    self._handle_event(event)
                except Exception:  # noqa: BLE001 — очередь не должна останавливаться из-за одного события
                    log.exception("Ошибка обработки события %r", event[:2])
            if self._render_dirty and not self._closing:
                now = time.monotonic()
                if now - self._last_render_at >= 0.045:
                    self._render_dirty = False
                    if not self._collapsed:
                        display = strip_anchor_block(self._answer_text) or " "
                        if display != self._last_rendered_text:
                            try:
                                render_markdown(
                                    self.answer,
                                    display,
                                    scroll_to_end=False,
                                    preserve_scroll=bool(self._last_rendered_text),
                                )
                                self._last_rendered_text = display
                                self._last_render_at = now
                            except tk.TclError:
                                pass
        finally:
            if not self._closing:
                interval = 16 if (self._busy or self._render_dirty) else 25
                try:
                    self.root.after(interval, self._pump_queue)
                except tk.TclError:
                    pass

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]

        if kind == "hotkey":
            self._on_hotkey_action(event[1])
            return

        if kind == "auto_probe":
            _, sig, image, bounds, error = event
            self._auto_probe_running = False
            if error:
                log.warning("Авто-опрос не удался: %s", error)
                return
            if sig is not None and image is not None:
                self._evaluate_auto_probe(sig, image, bounds)
            return

        if kind == "anchor_probe":
            _, generation, results, gray, shift = event
            self._anchor_probe_running = False
            if results is not None:
                self._anchors.apply_matches(generation, results, gray)
                # Адаптивная частота: при прокрутке 50 мс (~20 FPS), в покое 90 мс.
                self._anchor_delay_ms = 50 if shift != 0 else 90
            return

        if kind == "start":
            _, gen, mode, sig, dims, jpeg, raw_image, bounds = event
            if gen != self._gen:
                return
            self._has_chunk = False
            self._answer_text = ""
            self._render_dirty = False
            self._last_rendered_text = ""
            self._last_render_at = 0.0
            self._stream_anchors_merged = False
            self._stream_anchor_brace_count = 0
            self._stream_anchor_sigs = set()
            self._last_image_bytes = jpeg
            self._last_image_dims = dims if dims else self._last_image_dims
            self._last_raw_capture = raw_image
            self._last_capture_bounds = bounds
            if mode != "followup" and sig is not None:
                self._last_solved_sig = sig
                self._pending_sig = None
                self._pending_image = None
                self._pending_bounds = None
            status = "Уточняю у нейросети" if mode == "followup" else "Анализирую экран"
            self._set_status(status, "working")
            if not self._collapsed:
                render_placeholder(self.answer, "Анализирую задание…")
            return

        if kind == "chunk":
            _, gen, text = event
            if gen != self._gen:
                return
            if not self._has_chunk:
                self._has_chunk = True
                self._answer_text = ""
            self._answer_text += text
            self._render_dirty = True
            self._try_merge_stream_anchors()
            return

        if kind == "done":
            _, gen, mode, elapsed = event
            if gen != self._gen:
                return
            self._busy = False
            self._current_mode = None
            self._cancel_event = None
            raw_text = self._answer_text
            anchors: list = []
            if mode != "followup":
                final_text, anchors = parse_anchors(raw_text, image_dims=self._last_image_dims)
            else:
                final_text = strip_anchor_block(raw_text).strip()
            if not final_text:
                self._answer_text = ""
                self._render_dirty = False
                self._last_rendered_text = ""
                self._last_raw_capture = None
                self._last_capture_bounds = None
                self._last_error = (
                    "Пустой ответ",
                    "Модель не вернула текст. Попробуйте ещё раз или смените модель в настройках.",
                )
                if not self._collapsed:
                    render_error(self.answer, *self._last_error)
                self._set_status("Пустой ответ", "error", auto_idle=True, idle_delay=4000)
                self._cooldown_until = time.monotonic() + max(2.0, float(self.cfg["auto_cooldown"]))
                return
            self._last_error = None
            self._answer_text = final_text
            self._last_answer = final_text
            self._render_dirty = False
            self._push_history(final_text)
            if not self._collapsed:
                render_markdown(
                    self.answer,
                    self._answer_text,
                    scroll_to_end=False,
                    preserve_scroll=bool(self._last_rendered_text),
                )
                self._last_rendered_text = self._answer_text
            if mode != "followup":
                if anchors:
                    remaining = [
                        spec
                        for spec in anchors
                        if (spec.number, spec.answer, spec.x, spec.y, spec.w, spec.h)
                        not in self._stream_anchor_sigs
                    ]
                    if remaining or not self._stream_anchors_merged:
                        self._anchors.merge_anchors(
                            remaining if remaining else anchors,
                            self._last_raw_capture,
                            self._last_capture_bounds,
                            preserve_probe_gray=self._stream_anchors_merged,
                        )
                    self._request_anchor_probe()
                self._last_raw_capture = None
                self._last_capture_bounds = None
            self._cooldown_until = time.monotonic() + float(self.cfg["auto_cooldown"])
            time_part = f" · {elapsed:.1f}с" if elapsed >= 0.05 else ""
            cards_part = f" · {len(anchors)} карт." if (mode != "followup" and anchors and self._anchors.enabled) else ""
            done_text = f"Готово{time_part}{cards_part}"
            if self._collapsed:
                done_text = f"Готово{time_part}  ·  {self.cfg['hotkeys'].get('collapse', 'F7')} — открыть"
            self._set_status(done_text, "done", auto_idle=True, idle_delay=4200)
            log.info("Ответ получен (режим=%s, %.2fс, символов=%d, карточек=%d)", mode, elapsed, len(final_text), len(anchors))
            return

        if kind == "error":
            _, gen, mode, message = event
            if gen != self._gen:
                return
            self._busy = False
            self._current_mode = None
            self._cancel_event = None
            self._answer_text = ""
            self._has_chunk = False
            self._render_dirty = False
            self._last_raw_capture = None
            self._last_capture_bounds = None
            self._last_error = ("Не удалось получить ответ", message)
            if not self._collapsed:
                render_error(self.answer, *self._last_error)
            self._cooldown_until = time.monotonic() + max(2.0, float(self.cfg["auto_cooldown"]))
            self._set_status("Ошибка", "error", auto_idle=True, idle_delay=6000)
            log.warning("Ошибка решения (режим=%s): %s", mode, message)
            return

    # ================================================================== горячие клавиши

    def _on_hotkey_from_thread(self, action: str) -> None:
        self.queue.put(("hotkey", action))

    def _on_hotkey_action(self, action: str) -> None:
        if self._closing or self._settings_dialog is not None:
            return
        if action == "solve":
            self.solve_now()
        elif action == "auto":
            self.toggle_auto()
        elif action == "collapse":
            self.toggle_collapse()
        elif action == "click_through":
            self.toggle_click_through()
        elif action == "toggle":
            self.toggle_visible()
        elif action == "clear":
            self.clear_answer()

    def _start_hotkeys(self) -> None:
        bindings, parse_errors = build_bindings(self.cfg.get("hotkeys", DEFAULT_HOTKEYS))
        self._hotkey_errors = list(parse_errors)
        if bindings:
            self._hotkey_thread = HotkeyThread(bindings, self._on_hotkey_from_thread)
            self._hotkey_thread.start()
            self._hotkey_thread.ready.wait(2.0)
            self._hotkey_errors.extend(self._hotkey_thread.errors)
        for action, combo, reason in self._hotkey_errors:
            log.warning("Горячая клавиша %s (%s) не работает: %s", action, combo, reason)
        if self._hotkey_errors:
            failed = ", ".join(combo for _a, combo, _r in self._hotkey_errors)
            self.root.after(
                400,
                lambda: self._set_status(
                    f"Клавиша {failed} занята — используйте кнопки", "error", auto_idle=True, idle_delay=5000
                )
                if not self._busy and self._settings_dialog is None
                else None,
            )

    # ================================================================== сохранение / запуск

    def _schedule_save(self) -> None:
        if self._closing:
            return
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except tk.TclError:
                pass
        self._save_after_id = self.root.after(450, self._save_now)

    def _save_now(self) -> None:
        self._save_after_id = None
        if self._closing and not self._final_save:
            return
        self.cfg["auto_enabled"] = self._auto_enabled
        self.cfg["fast_mode"] = self._fast_mode
        self.cfg["overlay"].update(
            {
                "x": self._x,
                "y": self._y,
                "w": self._w,
                "h": self._expanded_h,
                "collapsed": self._collapsed,
            }
        )
        try:
            save_config(self.cfg)
        except Exception:
            log.exception("Не удалось сохранить config.json")

    def _on_destroy(self, event) -> None:
        if event.widget is self.root:
            self._closing = True

    def quit(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._cancel_active()
        if self._auto_after_id is not None:
            try:
                self.root.after_cancel(self._auto_after_id)
            except tk.TclError:
                pass
            self._auto_after_id = None
        if self._anchor_after_id is not None:
            try:
                self.root.after_cancel(self._anchor_after_id)
            except tk.TclError:
                pass
            self._anchor_after_id = None
        if self._click_timer_id is not None:
            try:
                self.root.after_cancel(self._click_timer_id)
            except tk.TclError:
                pass
            self._click_timer_id = None
        if self._save_after_id is not None:
            try:
                self.root.after_cancel(self._save_after_id)
            except tk.TclError:
                pass
            self._save_after_id = None
        self._final_save = True
        self._save_now()
        self._final_save = False
        self._stop_anchor_worker()
        self._anchors.clear()
        if self._hotkey_thread is not None:
            self._hotkey_thread.stop()
        try:
            self.root.destroy()
        except tk.TclError:
            pass

    def run(self) -> None:
        # Применяем невидимость до первого показа, чтобы окно не мелькало в захвате.
        self.root.update_idletasks()
        self._apply_stealth()
        self._visible = True
        self.root.deiconify()
        self.root.update_idletasks()
        self._apply_stealth()
        self._click_ctrl.refresh()
        self._update_click_zone()
        self._update_avoid_rect()
        self._update_brand_hint()
        self._ensure_click_timer()
        self._start_hotkeys()
        if self._has_key():
            warmup_connection(self.cfg)
        self.root.after(16, self._pump_queue)
        self.root.after(self._auto_interval_ms(), self._auto_tick)
        self.root.after(120, self._anchor_tick)
        self.root.after(120, self._apply_stealth)
        if not self._has_key():
            self.root.after(450, self._first_run_settings)
        log.info(
            "Запуск: provider=%s model=%s stealth=%s excluded=%s",
            self.cfg["provider"],
            self.cfg["model"],
            hex(self._stealth_mode),
            self._stealth_mode == WDA_EXCLUDEFROMCAPTURE,
        )
        if self._stealth_mode == WDA_MONITOR:
            log.warning("WDA_EXCLUDEFROMCAPTURE недоступен — используется WDA_MONITOR (чёрный прямоугольник в захвате)")
        self.root.mainloop()

    def _first_run_settings(self) -> None:
        if self._closing or self._settings_dialog is not None:
            return
        if not self._has_key():
            self._set_status("Укажите API-ключ в настройках  ⚙", "error")
            self.open_settings()
