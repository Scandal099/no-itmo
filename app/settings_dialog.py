"""Окно настроек: провайдер, ключ, модель, параметры захвата и промпт."""

from __future__ import annotations

import copy
import math
import os
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk

from . import theme
from .config import (
    APP_NAME,
    DEFAULT_SYSTEM_PROMPT,
    NUMERIC_RANGES,
    PROVIDERS,
    SIGNATURE,
    normalize_config,
)
from .widgets import FlatButton, make_dark_scrollbar
from .winapi import apply_stealth, virtual_screen_bounds

WINDOW_WIDTH = 690

_LABEL_TO_PROVIDER = {meta["label"]: key for key, meta in PROVIDERS.items()}


class SettingsDialog:
    def __init__(
        self,
        parent: tk.Misc,
        cfg: dict,
        on_save: Callable[[dict], None],
        on_close: Callable[[], None] | None = None,
    ):
        self.parent = parent
        self.base_cfg = copy.deepcopy(cfg)
        self.on_save = on_save
        self.on_close = on_close
        self._closed = False
        self._stealth_mode = 0

        self.top = tk.Toplevel(parent)
        self.top.withdraw()
        self.top.title(f"Настройки — {APP_NAME}")
        self.top.overrideredirect(True)
        self.top.configure(bg=theme.BORDER)
        self.top.resizable(False, False)
        self.top.attributes("-topmost", True)
        self.top.protocol("WM_DELETE_WINDOW", self._close)
        self._dialog_x = 0
        self._dialog_y = 0
        self._drag_offset: tuple[int, int] | None = None

        self._build_styles()
        self._build_ui()
        self._place_window()
        self.top.update_idletasks()
        self._stealth_mode = apply_stealth(self.top, exclude=True)
        self.top.deiconify()
        self.top.lift()
        self.top.bind("<Escape>", lambda _e: self._close())
        self.top.bind("<Control-s>", lambda _e: self._on_save())
        self.top.after(30, self._post_show)

    # ------------------------------------------------------------------ styling

    def _build_styles(self) -> None:
        style = ttk.Style(self.top)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Settings.TCombobox",
            fieldbackground=theme.PANEL_2,
            background=theme.PANEL_2,
            foreground=theme.TEXT,
            arrowcolor=theme.MUTED,
            bordercolor=theme.BORDER,
            lightcolor=theme.PANEL_2,
            darkcolor=theme.PANEL_2,
            padding=6,
            relief="flat",
            selectbackground=theme.PANEL_2,
            selectforeground=theme.TEXT,
            insertcolor=theme.TEXT,
            arrowsize=14,
        )
        style.map(
            "Settings.TCombobox",
            fieldbackground=[("readonly", theme.PANEL_2), ("disabled", theme.PANEL)],
            foreground=[("readonly", theme.TEXT)],
            selectbackground=[("readonly", theme.PANEL_2)],
            selectforeground=[("readonly", theme.TEXT)],
            bordercolor=[("focus", theme.ACCENT), ("readonly", theme.BORDER)],
            arrowcolor=[("active", theme.TEXT)],
        )
        self.top.option_add("*TCombobox*Listbox.background", theme.PANEL_2)
        self.top.option_add("*TCombobox*Listbox.foreground", theme.TEXT)
        self.top.option_add("*TCombobox*Listbox.selectBackground", theme.ACCENT_DIM)
        self.top.option_add("*TCombobox*Listbox.selectForeground", theme.TEXT_BRIGHT)
        self.top.option_add("*TCombobox*Listbox.font", theme.font(10))

    # ------------------------------------------------------------------ helpers

    def _label(self, parent, text: str, **kwargs) -> tk.Label:
        opts = dict(bg=theme.BG, fg=theme.MUTED, font=theme.font(9), anchor="w")
        opts.update(kwargs)
        return tk.Label(parent, text=text, **opts)

    def _entry(self, parent, textvariable: tk.StringVar, **kwargs) -> tk.Entry:
        return tk.Entry(
            parent,
            textvariable=textvariable,
            width=8,
            bg=theme.PANEL_2,
            fg=theme.TEXT,
            insertbackground=theme.TEXT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=theme.BORDER,
            highlightcolor=theme.ACCENT,
            disabledbackground=theme.PANEL,
            disabledforeground=theme.MUTED,
            selectbackground="#36435C",
            selectforeground=theme.TEXT_BRIGHT,
            font=theme.font(10),
            **kwargs,
        )

    def _section(self, title: str, right_widget: tk.Widget | None = None) -> tk.Frame:
        row = tk.Frame(self.content, bg=theme.BG)
        row.pack(fill="x", pady=(12, 6))
        bar = tk.Frame(row, bg=theme.ACCENT, width=3, height=13)
        bar.pack(side="left", padx=(0, 7))
        bar.pack_propagate(False)
        tk.Label(
            row, text=title, bg=theme.BG, fg=theme.MUTED, font=theme.font(8, "bold"), anchor="w"
        ).pack(side="left")
        if right_widget is not None:
            right_widget.pack(side="right")
        return row

    # ------------------------------------------------------------------ layout

    def _build_ui(self) -> None:
        cfg = self.base_cfg
        provider = cfg["provider"]
        provider_meta = PROVIDERS[provider]

        self.shell = tk.Frame(self.top, bg=theme.BORDER)
        self.shell.pack(fill="both", expand=True)
        self.window = tk.Frame(self.shell, bg=theme.BG)
        self.window.pack(fill="both", expand=True, padx=1, pady=1)

        # Собственная тёмная строка заголовка (нативная на Windows 10 часто остаётся белой)
        self.titlebar = tk.Frame(self.window, bg=theme.HEADER, height=38, cursor="arrow")
        self.titlebar.pack(fill="x")
        self.titlebar.pack_propagate(False)
        self.titlebar_label = tk.Label(
            self.titlebar,
            text=f"{APP_NAME}  ·  настройки",
            bg=theme.HEADER,
            fg=theme.MUTED,
            font=theme.font(8, "bold"),
            cursor="arrow",
        )
        self.titlebar_label.pack(side="left", padx=(14, 0))
        self.close_btn = FlatButton(
            self.titlebar,
            "✕",
            self._close,
            bg=theme.HEADER,
            hover_bg="#3B2029",
            fg=theme.MUTED,
            hover_fg="#FF8F9A",
            font=theme.font(9, "bold"),
            padx=10,
            pady=5,
        )
        self.close_btn.pack(side="right", padx=(0, 4), pady=5)
        for widget in (self.titlebar, self.titlebar_label):
            widget.bind("<ButtonPress-1>", self._start_drag)
            widget.bind("<B1-Motion>", self._on_drag)
            widget.bind("<ButtonRelease-1>", self._end_drag)
        tk.Frame(self.window, bg=theme.BORDER, height=1).pack(fill="x")

        self.content = tk.Frame(self.window, bg=theme.BG)
        self.content.pack(fill="both", expand=True, padx=22, pady=(14, 14))

        # Заголовок
        head = tk.Frame(self.content, bg=theme.BG)
        head.pack(fill="x")
        tk.Label(
            head, text="Настройки", bg=theme.BG, fg=theme.TEXT_BRIGHT, font=theme.font(16, "bold")
        ).pack(side="left")
        tk.Label(
            head,
            text="параметры подключения и захвата",
            bg=theme.BG,
            fg=theme.MUTED,
            font=theme.font(8),
        ).pack(side="right", pady=(8, 0))

        # --- Нейросеть
        self._section("НЕЙРОСЕТЬ")

        # Строка 1: провайдер + ключ
        row1 = tk.Frame(self.content, bg=theme.BG)
        row1.pack(fill="x", pady=(0, 9))
        row1.columnconfigure(0, weight=2)
        row1.columnconfigure(1, weight=3)

        prov_box = tk.Frame(row1, bg=theme.BG)
        prov_box.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self._label(prov_box, "Провайдер").pack(fill="x", pady=(0, 3))
        self.provider_var = tk.StringVar(value=provider_meta["label"])
        self.provider_combo = ttk.Combobox(
            prov_box,
            textvariable=self.provider_var,
            values=list(_LABEL_TO_PROVIDER.keys()),
            state="readonly",
            style="Settings.TCombobox",
            font=theme.font(10),
            width=10,
        )
        self.provider_combo.pack(fill="x", ipady=2)
        self.provider_combo.bind("<<ComboboxSelected>>", self._on_provider_change)

        key_box = tk.Frame(row1, bg=theme.BG)
        key_box.grid(row=0, column=1, sticky="ew")
        key_head = tk.Frame(key_box, bg=theme.BG)
        key_head.pack(fill="x", pady=(0, 3))
        self._label(key_head, "API-ключ").pack(side="left")
        self.show_key_btn = tk.Label(
            key_head,
            text="показать",
            bg=theme.BG,
            fg=theme.ACCENT_HOVER,
            font=theme.font(9),
            cursor="hand2",
        )
        self.show_key_btn.pack(side="right")
        self.show_key_btn.bind("<Button-1>", self._toggle_key_visibility)
        self.key_var = tk.StringVar(value=cfg["api_key"])
        self.key_entry = self._entry(key_box, self.key_var, show="•")
        self.key_entry.pack(fill="x", ipady=5)
        self.key_entry.bind("<Return>", lambda _e: self._on_save())

        # Строка 2: модель + base url
        row2 = tk.Frame(self.content, bg=theme.BG)
        row2.pack(fill="x", pady=(0, 7))
        row2.columnconfigure(0, weight=2)
        row2.columnconfigure(1, weight=3)

        model_box = tk.Frame(row2, bg=theme.BG)
        model_box.grid(row=0, column=0, sticky="ew", padx=(0, 10))
        self._label(model_box, "Модель").pack(fill="x", pady=(0, 3))
        self.model_var = tk.StringVar(value=cfg["model"])
        self.model_entry = self._entry(model_box, self.model_var)
        self.model_entry.pack(fill="x", ipady=5)
        self.model_entry.bind("<Return>", lambda _e: self._on_save())

        base_box = tk.Frame(row2, bg=theme.BG)
        base_box.grid(row=0, column=1, sticky="ew")
        self._label(base_box, "Base URL").pack(fill="x", pady=(0, 3))
        self.base_var = tk.StringVar(value=cfg["base_url"])
        self.base_entry = self._entry(base_box, self.base_var)
        self.base_entry.pack(fill="x", ipady=5)
        self.base_entry.bind("<Return>", lambda _e: self._on_save())

        self.hint_var = tk.StringVar()
        self.hint_label = tk.Label(
            self.content,
            textvariable=self.hint_var,
            bg=theme.BG,
            fg=theme.MUTED,
            font=theme.font(9),
            justify="left",
            anchor="w",
            wraplength=WINDOW_WIDTH - 48,
        )
        self.hint_label.pack(fill="x", pady=(0, 1))
        self._provider_key = provider
        self._refresh_hint()

        # --- Захват и авто-режим
        self._section("ЗАХВАТ И АВТО-РЕЖИМ")
        row3 = tk.Frame(self.content, bg=theme.BG)
        row3.pack(fill="x", pady=(0, 2))
        for col in range(5):
            row3.columnconfigure(col, weight=1, uniform="metrics")

        self.max_side_var = tk.StringVar(value=str(cfg["image_max_side"]))
        self.quality_var = tk.StringVar(value=str(cfg["jpeg_quality"]))
        self.interval_var = tk.StringVar(value=f"{cfg['auto_interval']:g}")
        self.cooldown_var = tk.StringVar(value=f"{cfg['auto_cooldown']:g}")
        self.diff_var = tk.StringVar(value=f"{cfg['auto_diff_threshold']:g}")

        specs = [
            ("Размер снимка, px", self.max_side_var),
            ("JPEG, %", self.quality_var),
            ("Опрос, с", self.interval_var),
            ("Пауза, с", self.cooldown_var),
            ("Порог кадра", self.diff_var),
        ]
        self._metric_entries: list[tk.Entry] = []
        for col, (label_text, var) in enumerate(specs):
            box = tk.Frame(row3, bg=theme.BG)
            box.grid(row=0, column=col, sticky="ew", padx=(0, 8 if col < len(specs) - 1 else 0))
            self._label(box, label_text, font=theme.font(8)).pack(fill="x", pady=(0, 3))
            entry = self._entry(box, var)
            entry.pack(fill="x", ipady=5)
            entry.bind("<Return>", lambda _e: self._on_save())
            self._metric_entries.append(entry)

        # Строка быстрых переключателей поведения
        toggles = tk.Frame(self.content, bg=theme.BG)
        toggles.pack(fill="x", pady=(8, 0))
        self.anchors_var = tk.BooleanVar(value=bool(cfg.get("anchors_enabled", True)))
        self.active_mon_var = tk.BooleanVar(value=bool(cfg.get("capture_active_monitor", True)))
        self.fast_mode_var = tk.BooleanVar(value=bool(cfg.get("fast_mode", False)))
        check_opts = dict(
            bg=theme.BG,
            fg=theme.TEXT,
            activebackground=theme.BG,
            activeforeground=theme.TEXT_BRIGHT,
            selectcolor=theme.PANEL_2,
            highlightthickness=0,
            bd=0,
            font=theme.font(9),
            cursor="hand2",
        )
        tk.Checkbutton(
            toggles, text="Карточки возле вопросов", variable=self.anchors_var, **check_opts
        ).pack(side="left", padx=(0, 16))
        tk.Checkbutton(
            toggles, text="Только активный монитор", variable=self.active_mon_var, **check_opts
        ).pack(side="left", padx=(0, 16))
        tk.Checkbutton(
            toggles, text="Быстро (без пояснений)", variable=self.fast_mode_var, **check_opts
        ).pack(side="left")

        # --- Промпт
        reset_btn = tk.Label(
            self.content,
            text="сбросить",
            bg=theme.BG,
            fg=theme.ACCENT_HOVER,
            font=theme.font(8),
            cursor="hand2",
        )
        self._section("СИСТЕМНЫЙ ПРОМПТ", right_widget=reset_btn)
        reset_btn.bind("<Button-1>", lambda _e: self._reset_prompt())

        prompt_border = tk.Frame(self.content, bg=theme.BORDER)
        prompt_border.pack(fill="x")
        prompt_inner = tk.Frame(prompt_border, bg=theme.PANEL_2)
        prompt_inner.pack(fill="both", expand=True, padx=1, pady=1)
        self.prompt_text = tk.Text(
            prompt_inner,
            height=6,
            wrap="word",
            bg=theme.PANEL_2,
            fg=theme.TEXT,
            insertbackground=theme.TEXT,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=0,
            pady=0,
            font=theme.font(9),
            selectbackground="#36435C",
            selectforeground=theme.TEXT_BRIGHT,
            undo=True,
            spacing1=1,
            spacing3=2,
        )
        prompt_scroll = make_dark_scrollbar(
            prompt_inner, self.prompt_text.yview, bg=theme.PANEL_2, width=9
        )
        self.prompt_text.configure(yscrollcommand=prompt_scroll.set)
        prompt_scroll.pack(side="right", fill="y", padx=(0, 3), pady=6)
        self.prompt_text.pack(side="left", fill="both", expand=True, padx=(9, 2), pady=7)
        self.prompt_text.insert("1.0", cfg["system_prompt"])

        # --- Ошибка и кнопки
        self.error_var = tk.StringVar(value=" ")
        self.error_label = tk.Label(
            self.content,
            textvariable=self.error_var,
            bg=theme.BG,
            fg=theme.RED,
            font=theme.font(9),
            justify="left",
            anchor="w",
            wraplength=WINDOW_WIDTH - 48,
        )
        self.error_label.pack(fill="x", pady=(7, 3))

        footer = tk.Frame(self.content, bg=theme.BG)
        footer.pack(fill="x", pady=(2, 0))
        tk.Label(
            footer,
            text="config.json рядом с приложением",
            bg=theme.BG,
            fg=theme.MUTED_DIM,
            font=theme.font(8),
        ).pack(side="left")
        tk.Label(
            footer,
            text=SIGNATURE,
            bg=theme.BG,
            fg=theme.ACCENT_HOVER,
            font=theme.font(8, "bold"),
        ).pack(side="left", padx=(10, 0))
        self.save_btn = FlatButton(
            footer,
            "Сохранить",
            self._on_save,
            bg=theme.ACCENT,
            hover_bg=theme.ACCENT_HOVER,
            fg="#FFFFFF",
            hover_fg="#FFFFFF",
            font=theme.font(10, "bold"),
            padx=18,
            pady=8,
        )
        self.save_btn.pack(side="right")
        self.cancel_btn = FlatButton(
            footer,
            "Отмена",
            self._close,
            bg=theme.PANEL_2,
            hover_bg=theme.PANEL_HOVER,
            fg=theme.TEXT,
            font=theme.font(10),
            padx=14,
            pady=8,
        )
        self.cancel_btn.pack(side="right", padx=(0, 8))

    # ------------------------------------------------------------------ window placement / drag

    def _place_window(self) -> None:
        self.top.update_idletasks()
        width = WINDOW_WIDTH
        height = max(420, self.top.winfo_reqheight())
        try:
            cx = self.parent.winfo_rootx() + self.parent.winfo_width() // 2
            cy = self.parent.winfo_rooty() + self.parent.winfo_height() // 2
        except Exception:
            cx, cy = 960, 540
        left, top, right, bottom = virtual_screen_bounds()
        x = int(cx - width / 2)
        y = int(cy - height / 2)
        x = max(left + 8, min(x, right - width - 8))
        y = max(top + 8, min(y, bottom - height - 8))
        self._dialog_x, self._dialog_y = x, y
        self.top.geometry(f"{width}x{height}+{x}+{y}")

    def _start_drag(self, event) -> None:
        self._drag_offset = (event.x_root - self._dialog_x, event.y_root - self._dialog_y)

    def _on_drag(self, event) -> None:
        if self._drag_offset is None:
            return
        dx, dy = self._drag_offset
        self._dialog_x = event.x_root - dx
        self._dialog_y = event.y_root - dy
        self.top.geometry(f"+{self._dialog_x}+{self._dialog_y}")

    def _end_drag(self, _event=None) -> None:
        if self._drag_offset is None:
            return
        self._drag_offset = None
        left, top, right, bottom = virtual_screen_bounds()
        width = self.top.winfo_width()
        self._dialog_x = max(left - width + 120, min(self._dialog_x, right - 120))
        self._dialog_y = max(top, min(self._dialog_y, bottom - 48))
        self.top.geometry(f"+{self._dialog_x}+{self._dialog_y}")

    def _post_show(self) -> None:
        if self._closed:
            return
        try:
            self._stealth_mode = apply_stealth(self.top, exclude=True)
        except Exception:
            pass
        try:
            self.top.grab_set()
        except tk.TclError:
            self.top.after(60, self._retry_grab)
        self.top.lift()
        self.top.focus_force()
        if not self.key_var.get().strip():
            self.key_entry.focus_set()

    def _retry_grab(self) -> None:
        if self._closed:
            return
        try:
            self.top.grab_set()
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ events

    def _toggle_key_visibility(self, _event=None) -> None:
        if self.key_entry.cget("show"):
            self.key_entry.configure(show="")
            self.show_key_btn.configure(text="скрыть")
        else:
            self.key_entry.configure(show="•")
            self.show_key_btn.configure(text="показать")

    def _refresh_hint(self) -> None:
        provider = self._provider_key
        meta = PROVIDERS[provider]
        text = meta["hint"]
        env_name = meta["env"]
        if not self.key_var.get().strip():
            if os.environ.get(env_name):
                text += f" Ключ сейчас берётся из переменной {env_name}."
            else:
                text += f" Вставьте API-ключ или задайте переменную окружения {env_name}."
        self.hint_var.set(text)

    def _on_provider_change(self, _event=None) -> None:
        provider = _LABEL_TO_PROVIDER.get(self.provider_var.get(), "gemini")
        if provider == self._provider_key:
            return
        self._provider_key = provider
        meta = PROVIDERS[provider]
        self.model_var.set(meta["model"])
        self.base_var.set(meta["base_url"])
        # Ключи у сервисов разные: очищаем поле, чтобы старый ключ не ушёл новому провайдеру.
        if self.key_var.get().strip():
            self.key_var.set("")
        self._refresh_hint()

    def _reset_prompt(self) -> None:
        self.prompt_text.delete("1.0", "end")
        self.prompt_text.insert("1.0", DEFAULT_SYSTEM_PROMPT)

    @staticmethod
    def _parse_number(raw: str, name: str, low: float, high: float, integer: bool = False):
        text = raw.strip().replace(",", ".")
        if not text:
            raise ValueError(f"Поле «{name}» не заполнено.")
        try:
            value = float(text)
        except ValueError as exc:
            raise ValueError(f"Поле «{name}»: введите число.") from exc
        if not math.isfinite(value):
            raise ValueError(f"Поле «{name}»: некорректное число.")
        if value < low or value > high:
            low_text = f"{low:g}"
            high_text = f"{high:g}"
            raise ValueError(f"Поле «{name}» должно быть от {low_text} до {high_text}.")
        if integer:
            if abs(value - round(value)) > 1e-9:
                raise ValueError(f"Поле «{name}» должно быть целым числом.")
            return int(round(value))
        return value

    def _set_error(self, text: str) -> None:
        self.error_var.set(text or " ")

    def _collect(self) -> dict:
        self._set_error("")
        provider = self._provider_key
        model = self.model_var.get().strip()
        base_url = self.base_var.get().strip()
        api_key = self.key_var.get().strip()
        prompt = self.prompt_text.get("1.0", "end-1c").strip()

        if not model:
            raise ValueError("Укажите модель.")
        if not base_url:
            raise ValueError("Укажите Base URL.")
        if not (base_url.startswith("http://") or base_url.startswith("https://")):
            raise ValueError("Base URL должен начинаться с http:// или https://")
        if not prompt:
            raise ValueError("Системный промпт не может быть пустым.")

        max_side = self._parse_number(
            self.max_side_var.get(), "Размер снимка, px", *NUMERIC_RANGES["image_max_side"], integer=True
        )
        quality = self._parse_number(
            self.quality_var.get(), "JPEG, %", *NUMERIC_RANGES["jpeg_quality"], integer=True
        )
        interval = self._parse_number(
            self.interval_var.get(), "Опрос, с", *NUMERIC_RANGES["auto_interval"]
        )
        cooldown = self._parse_number(
            self.cooldown_var.get(), "Пауза, с", *NUMERIC_RANGES["auto_cooldown"]
        )
        diff = self._parse_number(
            self.diff_var.get(), "Порог кадра", *NUMERIC_RANGES["auto_diff_threshold"]
        )

        new_cfg = copy.deepcopy(self.base_cfg)
        new_cfg.update(
            {
                "provider": provider,
                "api_key": api_key,
                "model": model,
                "base_url": base_url,
                "system_prompt": prompt,
                "image_max_side": max_side,
                "jpeg_quality": quality,
                "auto_interval": interval,
                "auto_cooldown": cooldown,
                "auto_diff_threshold": diff,
                "anchors_enabled": bool(self.anchors_var.get()),
                "capture_active_monitor": bool(self.active_mon_var.get()),
                "fast_mode": bool(self.fast_mode_var.get()),
            }
        )
        return normalize_config(new_cfg)

    def _on_save(self) -> None:
        try:
            new_cfg = self._collect()
        except ValueError as exc:
            self._set_error(str(exc))
            return
        try:
            self.on_save(new_cfg)
        except Exception as exc:  # ошибка записи файла и т.п.
            self._set_error(f"Не удалось сохранить настройки: {exc}")
            return
        self._close()

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.top.grab_release()
        except tk.TclError:
            pass
        try:
            self.top.destroy()
        except tk.TclError:
            pass
        if self.on_close is not None:
            self.on_close()
