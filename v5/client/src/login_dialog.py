"""Стартовое 1-bit окно входа NO ITMO v5 (показывается только при первом запуске до входа на ПК)."""

from __future__ import annotations

import copy
import html
import threading
import webbrowser
from typing import Any

from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .api_client import APIError, activate_license, poll_tg_login, start_tg_login
from .art_backdrop import BackdropAnimator
from .config import APP_BRAND, APP_VERSION, STEALTH_TITLE, normalize_config, save_config
from .pixel_fx import PIXEL_GLYPHS, UI_GLYPHS, PixelDissolveOverlay, TextScrambleGroup
from .winapi import apply_capture_stealth


def _open_safe_https_url(url: str) -> None:
    s = str(url or "").strip()
    if s.startswith("https://"):
        webbrowser.open(s)


class _LoginWorker(QtCore.QObject):
    finished = QtCore.Signal(bool, str, object)

    def __init__(self, fn, *args):
        super().__init__()
        self._fn = fn
        self._args = args

    @QtCore.Slot()
    def run(self) -> None:
        try:
            res = self._fn(*self._args)
            self.finished.emit(True, "OK", res)
        except APIError as exc:
            self.finished.emit(False, str(exc), None)
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, f"Ошибка соединения: {exc}", None)


class LoginDialog(QtWidgets.QDialog):
    """Компактное 1-bit окно входа (Telegram @username или лицензионный ключ).

    После успешного входа сразу сохраняет сессию в постоянный конфиг ПК (%LOCALAPPDATA%/NO_ITMO),
    чтобы больше не просить логин при повторных запусках.
    """

    def __init__(self, cfg: dict[str, Any], *, save_on_success: bool = True, notice: str = "", parent=None):
        super().__init__(parent)
        self._cfg = normalize_config(copy.deepcopy(cfg))
        self._save_on_success = save_on_success
        self._initial_notice = str(notice or "").strip()
        self._theme_name = self._cfg["ui"].get("theme", "dark")
        self._drag_offset: QtCore.QPoint | None = None
        self._bg_anim = BackdropAnimator(count=28, seed=4096)
        self._scrambler = TextScrambleGroup(self)
        self._dissolve = PixelDissolveOverlay(self)

        self._tg_req_id = ""
        self._tg_deep_link = ""
        self._tg_poll_busy = False
        self._tg_poll_errors = 0
        self._tg_poll_timer = QtCore.QTimer(self)
        self._tg_poll_timer.setInterval(1600)
        self._tg_poll_timer.timeout.connect(self._poll_tg)

        self.result_config: dict[str, Any] = copy.deepcopy(self._cfg)
        self.result_license: dict[str, Any] | None = None
        self._active_worker: _LoginWorker | None = None

        self.setWindowTitle(STEALTH_TITLE)
        self.setWindowFlags(
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(496, 468)

        self._anim_timer = QtCore.QTimer(self)
        self._anim_timer.setInterval(48)
        self._anim_timer.timeout.connect(self._tick_anim)

        self._build_ui()
        self._apply_theme(self._theme_name)
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        scr = QtGui.QGuiApplication.primaryScreen()
        if scr is not None:
            geo = scr.availableGeometry()
            self.move(
                geo.left() + (geo.width() - self.width()) // 2,
                geo.top() + (geo.height() - self.height()) // 2,
            )

    def _build_ui(self) -> None:
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 14)
        outer.setSpacing(10)

        # Заголовок
        hdr = QtWidgets.QHBoxLayout()
        hdr.setSpacing(8)
        self.title_lbl = QtWidgets.QLabel()
        self.title_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.title_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred)
        hdr.addWidget(self.title_lbl, 1)

        self.theme_btn = QtWidgets.QPushButton("Ч/Б")
        self.theme_btn.setProperty("variant", "ghost")
        self.theme_btn.setFixedSize(36, 26)
        self.theme_btn.setToolTip("Переключить Чёрную / Белую тему")
        self.theme_btn.clicked.connect(self._toggle_theme)
        hdr.addWidget(self.theme_btn)

        self.close_btn = QtWidgets.QPushButton("✕")
        self.close_btn.setProperty("variant", "danger_ghost")
        self.close_btn.setFixedSize(28, 26)
        self.close_btn.setToolTip("Выйти")
        self.close_btn.clicked.connect(self.reject)
        hdr.addWidget(self.close_btn)
        outer.addLayout(hdr)

        self.sub_lbl = QtWidgets.QLabel(
            "Войдите один раз — доступ сохранится на этом ПК автоматически."
        )
        self.sub_lbl.setWordWrap(True)
        outer.addWidget(self.sub_lbl)

        # Переключатель способа входа
        mode_row = QtWidgets.QHBoxLayout()
        mode_row.setSpacing(8)
        self.btn_mode_tg = QtWidgets.QPushButton("ЧЕРЕЗ TELEGRAM")
        self.btn_mode_tg.setFixedHeight(32)
        self.btn_mode_tg.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_tg.clicked.connect(lambda: self._switch_mode(0))

        self.btn_mode_key = QtWidgets.QPushButton("ПО КЛЮЧУ ЛИЦЕНЗИИ")
        self.btn_mode_key.setFixedHeight(32)
        self.btn_mode_key.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.btn_mode_key.clicked.connect(lambda: self._switch_mode(1))

        mode_row.addWidget(self.btn_mode_tg, 1)
        mode_row.addWidget(self.btn_mode_key, 1)
        outer.addLayout(mode_row)

        # Стек: 0 = Telegram, 1 = Ключ лицензии
        self.stack = QtWidgets.QStackedWidget()

        # Страница 0: Telegram @username
        p_tg = QtWidgets.QWidget()
        l_tg = QtWidgets.QVBoxLayout(p_tg)
        l_tg.setContentsMargins(0, 6, 0, 0)
        l_tg.setSpacing(9)

        self.tg_hint = QtWidgets.QLabel("Ваш Telegram @username:")
        l_tg.addWidget(self.tg_hint)

        self.tg_input = QtWidgets.QLineEdit(str(self._cfg.get("tg_username") or ""))
        self.tg_input.setPlaceholderText("@username")
        self.tg_input.returnPressed.connect(self._start_tg)
        l_tg.addWidget(self.tg_input)

        tg_btns = QtWidgets.QHBoxLayout()
        tg_btns.setSpacing(8)
        self.tg_login_btn = QtWidgets.QPushButton("ВОЙТИ ЧЕРЕЗ TELEGRAM →")
        self.tg_login_btn.setProperty("variant", "primary")
        self.tg_login_btn.setMinimumHeight(36)
        self.tg_login_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.tg_login_btn.clicked.connect(self._start_tg)
        self.tg_cancel_btn = QtWidgets.QPushButton("Отмена")
        self.tg_cancel_btn.setMinimumHeight(36)
        self.tg_cancel_btn.setVisible(False)
        self.tg_cancel_btn.clicked.connect(self._cancel_tg)
        tg_btns.addWidget(self.tg_login_btn, 1)
        tg_btns.addWidget(self.tg_cancel_btn)
        l_tg.addLayout(tg_btns)

        self.tg_status_lbl = QtWidgets.QLabel("")
        self.tg_status_lbl.setTextFormat(QtCore.Qt.TextFormat.RichText)
        self.tg_status_lbl.setWordWrap(True)
        self.tg_status_lbl.setSizePolicy(QtWidgets.QSizePolicy.Policy.Expanding, QtWidgets.QSizePolicy.Policy.Minimum)
        self.tg_status_lbl.setVisible(False)
        l_tg.addWidget(self.tg_status_lbl)

        self.tg_open_bot_btn = QtWidgets.QPushButton("Открыть @no_itmo_bot для подтверждения →")
        self.tg_open_bot_btn.setMinimumHeight(32)
        self.tg_open_bot_btn.setVisible(False)
        self.tg_open_bot_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.tg_open_bot_btn.clicked.connect(
            lambda: _open_safe_https_url(self._tg_deep_link or self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot"))
        )
        l_tg.addWidget(self.tg_open_bot_btn)
        l_tg.addStretch()
        self.stack.addWidget(p_tg)

        # Страница 1: Лицензионный ключ
        p_key = QtWidgets.QWidget()
        l_key = QtWidgets.QVBoxLayout(p_key)
        l_key.setContentsMargins(0, 6, 0, 0)
        l_key.setSpacing(9)

        self.key_hint = QtWidgets.QLabel("Лицензионный ключ из @no_itmo_bot:")
        l_key.addWidget(self.key_hint)

        self.key_input = QtWidgets.QLineEdit(str(self._cfg.get("license_key") or ""))
        self.key_input.setPlaceholderText("SL-XXXX-XXXX-XXXX")
        self.key_input.returnPressed.connect(self._activate_key)
        l_key.addWidget(self.key_input)

        self.key_login_btn = QtWidgets.QPushButton("АКТИВИРОВАТЬ КЛЮЧ →")
        self.key_login_btn.setProperty("variant", "primary")
        self.key_login_btn.setMinimumHeight(36)
        self.key_login_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.key_login_btn.clicked.connect(self._activate_key)
        l_key.addWidget(self.key_login_btn)
        l_key.addStretch()
        self.stack.addWidget(p_key)

        outer.addWidget(self.stack, 1)

        self.error_lbl = QtWidgets.QLabel(self._initial_notice)
        self.error_lbl.setWordWrap(True)
        outer.addWidget(self.error_lbl)

        # Низ: ссылка на бота + подпись
        foot = QtWidgets.QHBoxLayout()
        foot.setSpacing(8)
        self.credit_lbl = QtWidgets.QLabel("maked by scandal099")
        self.bot_btn = QtWidgets.QPushButton("Получить доступ в @no_itmo_bot →")
        self.bot_btn.setProperty("variant", "ghost")
        self.bot_btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
        self.bot_btn.clicked.connect(
            lambda: _open_safe_https_url(self._cfg.get("telegram_bot_url", "https://t.me/no_itmo_bot"))
        )
        foot.addWidget(self.credit_lbl)
        foot.addStretch()
        foot.addWidget(self.bot_btn)
        outer.addLayout(foot)

        self._switch_mode(0)

    def _set_title(self, brand: str, meta: str) -> None:
        p = theme.get_palette(self._theme_name)
        self.title_lbl.setText(
            f"{html.escape(brand)} <span style='font-family:{theme.FONT_MONO}; font-size:10.5px; "
            f"font-weight:500; color:{p.text_muted};'>{html.escape(meta)}</span>"
        )

    def _apply_theme(self, theme_name: str) -> None:
        self._theme_name = "light" if theme_name == "light" else "dark"
        self._cfg["ui"]["theme"] = self._theme_name
        p = theme.get_palette(self._theme_name)
        self.setStyleSheet(theme.build_global_qss(self._theme_name))
        tag = "VOID // ВХОД" if p.is_dark else "INVERT // ВХОД"
        self.title_lbl.setStyleSheet(
            f"font-family:{theme.FONT_PIXEL}; font-size:16px; font-weight:700; color:{p.text_primary};"
        )
        self._set_title(APP_BRAND, f"v{APP_VERSION} · {tag}")
        self.sub_lbl.setStyleSheet(f"color:{p.text_secondary}; font-size:12px;")
        self.tg_hint.setStyleSheet(f"color:{p.text_secondary}; font-size:12px;")
        self.key_hint.setStyleSheet(f"color:{p.text_secondary}; font-size:12px;")
        self.error_lbl.setStyleSheet(f"color:{p.danger_text}; font-size:12px; font-weight:600;")
        self.credit_lbl.setStyleSheet(
            f"font-family:{theme.FONT_MONO}; font-size:10.5px; color:{p.text_muted};"
        )
        self.tg_status_lbl.setStyleSheet(
            f"background:{p.ans_card_bg}; color:{p.ans_card_text}; border:1px solid {p.ans_card_border}; "
            f"border-left:3px solid {p.ans_card_rail}; padding:9px 11px; font-size:12px; line-height:1.45;"
        )
        self._style_mode_tabs()
        self.update()

    def _style_mode_tabs(self) -> None:
        p = theme.get_palette(self._theme_name)
        idx = self.stack.currentIndex()
        for i, btn in enumerate((self.btn_mode_tg, self.btn_mode_key)):
            active = i == idx
            if active:
                btn.setStyleSheet(
                    f"background:{p.accent}; color:{p.accent_fg}; border:1px solid {p.accent}; "
                    f"font-family:{theme.FONT_MONO}; font-size:11px; font-weight:700;"
                )
            else:
                btn.setStyleSheet(
                    f"background:{p.bg_surface}; color:{p.text_secondary}; border:1px solid {p.border}; "
                    f"font-family:{theme.FONT_MONO}; font-size:11px; font-weight:600;"
                )

    def _switch_mode(self, idx: int) -> None:
        if idx != 0 and self._tg_req_id:
            self._cancel_tg()
        self.stack.setCurrentIndex(idx)
        self.error_lbl.setText("")
        self._style_mode_tabs()
        if idx == 0:
            self.tg_input.setFocus()
        else:
            self.key_input.setFocus()

    def _toggle_theme(self) -> None:
        was_dark = self._theme_name == "dark"
        nxt = "light" if was_dark else "dark"
        self._apply_theme(nxt)
        self._dissolve.play(mode="swap", duration=0.52, cell_size=6, theme_name=nxt, swap_from_dark=was_dark)

    # ------------------------------------------------------------------ Auth flows

    def _start_tg(self) -> None:
        uname = self.tg_input.text().strip().lstrip("@")
        if not uname:
            self.error_lbl.setText("Введите ваш Telegram @username.")
            return
        self._cancel_tg()
        self.error_lbl.setText("")
        self.tg_login_btn.setEnabled(False)
        self.tg_login_btn.setText("Отправка…")
        srv = str(self._cfg.get("server_url") or "").strip().rstrip("/")
        w = _LoginWorker(start_tg_login, srv, uname)
        w.finished.connect(self._on_tg_started)
        self._active_worker = w
        threading.Thread(target=w.run, name="v4-login-tg-start", daemon=True).start()

    def _on_tg_started(self, ok: bool, msg: str, res: Any) -> None:
        self.tg_login_btn.setEnabled(True)
        self.tg_login_btn.setText("ВОЙТИ ЧЕРЕЗ TELEGRAM →")
        if not ok or not isinstance(res, dict):
            self.error_lbl.setText(msg)
            return
        self._tg_req_id = str(res.get("request_id") or "")
        self._tg_deep_link = str(res.get("deep_link") or "")
        code = str(res.get("code") or "----")
        bot_u = str(res.get("bot_username") or "no_itmo_bot")
        delivery = str(res.get("delivery") or "deep_link")
        if delivery == "push":
            self.tg_status_lbl.setText(
                f"<b>Запрос отправлен в @{html.escape(bot_u)}!</b> Код: <b>{html.escape(code)}</b>.<br>"
                "Нажмите <b>«Подтвердить вход»</b> в боте — приложение откроется само."
            )
        else:
            self.tg_status_lbl.setText(
                f"Код проверки: <b>{html.escape(code)}</b>.<br>"
                f"Нажмите <b>«Открыть @{html.escape(bot_u)}»</b> ниже → Старт → «Подтвердить вход»."
            )
            if self._tg_deep_link and self._tg_deep_link.startswith("https://t.me/"):
                _open_safe_https_url(self._tg_deep_link)
        self.tg_status_lbl.setVisible(True)
        self.tg_open_bot_btn.setVisible(True)
        self.tg_cancel_btn.setVisible(True)
        self._tg_poll_timer.start()

    def _cancel_tg(self) -> None:
        self._tg_poll_timer.stop()
        self._tg_req_id = ""
        self._tg_poll_busy = False
        self._tg_poll_errors = 0
        self.tg_status_lbl.setVisible(False)
        self.tg_open_bot_btn.setVisible(False)
        self.tg_cancel_btn.setVisible(False)

    def _poll_tg(self) -> None:
        if not self._tg_req_id or self._tg_poll_busy:
            return
        self._tg_poll_busy = True
        srv = str(self._cfg.get("server_url") or "").strip().rstrip("/")
        w = _LoginWorker(poll_tg_login, srv, self._tg_req_id)
        w.finished.connect(self._on_tg_polled)
        self._active_worker = w
        threading.Thread(target=w.run, name="v4-login-tg-poll", daemon=True).start()

    def _on_tg_polled(self, ok: bool, msg: str, res: Any) -> None:
        self._tg_poll_busy = False
        if not self._tg_req_id:
            return
        if not ok or not isinstance(res, dict):
            self._tg_poll_errors += 1
            if self._tg_poll_errors >= 3:
                self.error_lbl.setText(msg or "Нет связи с сервером — проверьте интернет.")
            return
        self._tg_poll_errors = 0
        self.error_lbl.setText("")
        status = str(res.get("status") or "pending")
        if status == "pending":
            return
        self._cancel_tg()
        if status == "approved" and isinstance(res.get("license"), dict):
            lic = res["license"]
            tg_u = (
                (res.get("tg_user") or {}).get("username")
                or lic.get("tg_username")
                or self.tg_input.text().strip().lstrip("@")
            )
            self._finish_login(lic, tg_username=str(tg_u or ""))
        else:
            self.error_lbl.setText(str(res.get("error") or "Вход отклонён или время ожидания истекло."))

    def _activate_key(self) -> None:
        key = self.key_input.text().strip().upper()
        if not key:
            self.error_lbl.setText("Введите лицензионный ключ.")
            return
        self.error_lbl.setText("")
        self.key_login_btn.setEnabled(False)
        self.key_login_btn.setText("Проверка ключа…")
        srv = str(self._cfg.get("server_url") or "").strip().rstrip("/")
        w = _LoginWorker(activate_license, srv, key)
        w.finished.connect(self._on_key_activated)
        self._active_worker = w
        threading.Thread(target=w.run, name="v4-login-key", daemon=True).start()

    def _on_key_activated(self, ok: bool, msg: str, lic: Any) -> None:
        self.key_login_btn.setEnabled(True)
        self.key_login_btn.setText("АКТИВИРОВАТЬ КЛЮЧ →")
        if ok and isinstance(lic, dict):
            tg_u = str(lic.get("tg_username") or self._cfg.get("tg_username") or "").strip().lstrip("@")
            self._finish_login(lic, tg_username=tg_u)
        else:
            self.error_lbl.setText(msg)

    def _finish_login(self, lic: dict[str, Any], *, tg_username: str = "") -> None:
        self._cfg["connection_mode"] = "server"
        self._cfg["license_key"] = str(lic.get("license_key") or "").strip().upper()
        final_u = str(tg_username or lic.get("tg_username") or "").strip().lstrip("@")
        if final_u:
            self._cfg["tg_username"] = final_u
        self._cfg["ui"]["theme"] = self._theme_name
        self.result_config = normalize_config(self._cfg)
        self.result_license = lic
        if self._save_on_success:
            save_config(self.result_config)
        self.accept()

    # ------------------------------------------------------------------ Paint / FX / Drag

    def _tick_anim(self) -> None:
        if self.isVisible():
            self._bg_anim.step(0.048, working=bool(self._tg_req_id))
            self.update()

    def finish_entrance_animation(self) -> None:
        self._dissolve.finish()
        self._scrambler.finish_all()

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, False)
        pal = theme.get_palette(self._theme_name)
        self._bg_anim.paint(
            p,
            self.width(),
            self.height(),
            theme_name=self._theme_name,
            kind="dialog",
            radius=2.0,
            working=bool(self._tg_req_id),
        )
        p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
        p.setPen(QtGui.QPen(QtGui.QColor(pal.border_strong), 1.0))
        p.drawRect(self.rect().adjusted(1, 1, -1, -1))

    def showEvent(self, e: QtGui.QShowEvent) -> None:
        super().showEvent(e)
        apply_capture_stealth(self, bool(self._cfg["ui"].get("exclude_from_capture", True)))
        if not self._anim_timer.isActive():
            self._anim_timer.start()
        self._dissolve.play(mode="materialize", duration=0.68, cell_size=6, theme_name=self._theme_name)
        tag = "VOID // ВХОД" if self._theme_name == "dark" else "INVERT // ВХОД"
        meta = f"v{APP_VERSION} · {tag}"
        cur = [APP_BRAND, meta]
        self._scrambler.start("b", APP_BRAND, lambda s: (cur.__setitem__(0, s), self._set_title(cur[0], cur[1])), glyph_pool=PIXEL_GLYPHS, duration=0.95, delay=0.08, wave=0.40)
        self._scrambler.start("m", meta, lambda s: (cur.__setitem__(1, s), self._set_title(cur[0], cur[1])), glyph_pool=UI_GLYPHS, duration=1.05, delay=0.14, wave=0.45)

    def hideEvent(self, e: QtGui.QHideEvent) -> None:
        self._anim_timer.stop()
        self._tg_poll_timer.stop()
        self.finish_entrance_animation()
        super().hideEvent(e)

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == QtCore.Qt.MouseButton.LeftButton and e.position().y() <= 46:
            self._drag_offset = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._drag_offset is not None and (e.buttons() & QtCore.Qt.MouseButton.LeftButton):
            self.move(e.globalPosition().toPoint() - self._drag_offset)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(e)
