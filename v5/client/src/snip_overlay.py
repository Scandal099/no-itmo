"""Интерактивное выделение области экрана мышкой (Alt+S) с поддержкой тем Void и Белая инверсия."""

from __future__ import annotations

import ctypes
import sys

from PySide6 import QtCore, QtGui, QtWidgets

from . import theme
from .config import STEALTH_TITLE
from .winapi import (
    WS_EX_NOACTIVATE,
    apply_capture_stealth,
    logical_to_physical_rect,
    physical_to_logical_rect,
    set_exstyle_flag,
    virtual_screen_bounds,
)


class SnipOverlay(QtWidgets.QWidget):
    """Полупрозрачный оверлей на весь экран: обведите задачу мышкой -> сигнал region_selected(l, t, r, b)."""

    region_selected = QtCore.Signal(int, int, int, int)
    cancelled = QtCore.Signal()

    def __init__(self, theme_name: str = "dark", *, exclude_from_capture: bool = True):
        super().__init__(
            None,
            QtCore.Qt.WindowType.FramelessWindowHint
            | QtCore.Qt.WindowType.WindowStaysOnTopHint
            | QtCore.Qt.WindowType.Tool
            | QtCore.Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowTitle(STEALTH_TITLE)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self._origin: QtCore.QPoint | None = None
        self._current: QtCore.QPoint | None = None
        self._bounds = physical_to_logical_rect(virtual_screen_bounds())
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        self._exclude_from_capture = bool(exclude_from_capture)

    def set_theme(self, theme_name: str) -> None:
        self._theme_name = "light" if str(theme_name).lower() == "light" else "dark"
        if self.isVisible():
            self.update()

    def set_exclude_capture(self, exclude: bool) -> None:
        self._exclude_from_capture = bool(exclude)
        if self.isVisible():
            apply_capture_stealth(self, self._exclude_from_capture)

    def showEvent(self, event: QtGui.QShowEvent) -> None:
        super().showEvent(event)
        apply_capture_stealth(self, self._exclude_from_capture)
        if sys.platform == "win32":
            hwnd = int(self.winId())
            if hwnd:
                set_exstyle_flag(hwnd, WS_EX_NOACTIVATE, True)

    def start(self) -> None:
        self._bounds = physical_to_logical_rect(virtual_screen_bounds())
        l, t, r, b = self._bounds
        self._origin = None
        self._current = None
        self.setGeometry(l, t, r - l, b - t)
        self.show()
        self.raise_()

    def nativeEvent(self, eventType, message):
        if sys.platform == "win32":
            try:
                if eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = ctypes.wintypes.MSG.from_address(int(message))
                    if msg.message in (0x0200, 0x0201, 0x0202, 0x0204, 0x0205):
                        x = ctypes.c_short(msg.lParam & 0xFFFF).value
                        y = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                        pt = QtCore.QPoint(x, y)
                        if msg.message == 0x0201:
                            self._origin = pt
                            self._current = pt
                            self.update()
                        elif msg.message == 0x0200:
                            if self._origin is not None:
                                self._current = pt
                                self.update()
                        elif msg.message == 0x0202:
                            if self._origin is not None:
                                rect = QtCore.QRect(self._origin, pt).normalized()
                                self._origin = None
                                self._current = None
                                self.hide()
                                if rect.width() >= 24 and rect.height() >= 24:
                                    l, t, _r, _b = self._bounds
                                    pl, ptp, pr, pb = logical_to_physical_rect(
                                        (
                                            l + rect.left(),
                                            t + rect.top(),
                                            l + rect.right(),
                                            t + rect.bottom(),
                                        )
                                    )
                                    self.region_selected.emit(pl, ptp, pr, pb)
                                else:
                                    self.cancelled.emit()
                        elif msg.message == 0x0204:
                            self.hide()
                            self.cancelled.emit()
                        return True, 0
            except Exception:
                pass
        return super().nativeEvent(eventType, message)

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        if event.key() == QtCore.Qt.Key.Key_Escape:
            self.hide()
            self.cancelled.emit()

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            self._current = self._origin
            self.update()
        elif event.button() == QtCore.Qt.MouseButton.RightButton:
            self.hide()
            self.cancelled.emit()

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        if self._origin is not None:
            self._current = event.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        if event.button() != QtCore.Qt.MouseButton.LeftButton or self._origin is None:
            return
        end = event.position().toPoint()
        rect = QtCore.QRect(self._origin, end).normalized()
        self.hide()
        if rect.width() >= 24 and rect.height() >= 24:
            l, t, _r, _b = self._bounds
            pl, pt, pr, pb = logical_to_physical_rect(
                (l + rect.left(), t + rect.top(), l + rect.right(), t + rect.bottom())
            )
            self.region_selected.emit(pl, pt, pr, pb)
        else:
            self.cancelled.emit()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
        pal = theme.get_palette(self._theme_name)

        # Строго ЧБ завеса под активную тему (тёмный Void или светлый Invert)
        veil = QtGui.QColor(4, 4, 4, 134) if pal.is_dark else QtGui.QColor(244, 244, 244, 122)
        p.fillRect(self.rect(), veil)

        # Подсказка сверху по центру
        hint = "ВЫДЕЛИТЕ ОБЛАСТЬ С ЗАДАНИЕМ  ·  ESC — ОТМЕНА"
        p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 10, QtGui.QFont.Weight.Bold))
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(hint) + 32
        th = 32
        hx = (self.width() - tw) // 2
        hy = 28
        p.setBrush(QtGui.QColor(*pal.bg_window_rgba))
        p.setPen(QtGui.QPen(QtGui.QColor(pal.border_strong), 1.0))
        p.drawRect(QtCore.QRect(hx, hy, tw, th))
        p.setPen(QtGui.QColor(pal.text_primary))
        p.drawText(QtCore.QRect(hx, hy, tw, th), QtCore.Qt.AlignmentFlag.AlignCenter, hint)

        if self._origin is not None and self._current is not None:
            sel = QtCore.QRect(self._origin, self._current).normalized()
            p.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_Clear)
            p.fillRect(sel, QtCore.Qt.GlobalColor.transparent)
            p.setCompositionMode(QtGui.QPainter.CompositionMode.CompositionMode_SourceOver)
            p.setPen(QtGui.QPen(QtGui.QColor(pal.accent), 2.0))
            p.setBrush(QtCore.Qt.BrushStyle.NoBrush)
            p.drawRect(sel)

            dims = f"{sel.width()} × {sel.height()} px"
            p.setFont(QtGui.QFont(theme.FONT_PIXEL_NAME, 10, QtGui.QFont.Weight.Bold))
            dw = p.fontMetrics().horizontalAdvance(dims) + 16
            dh = 22
            dx = sel.left()
            dy = sel.top() - dh - 6 if sel.top() > dh + 10 else sel.bottom() + 6
            p.setBrush(QtGui.QColor(pal.accent))
            p.setPen(QtCore.Qt.PenStyle.NoPen)
            p.drawRect(QtCore.QRect(dx, dy, dw, dh))
            p.setPen(QtGui.QColor(pal.accent_fg))
            p.drawText(QtCore.QRect(dx, dy, dw, dh), QtCore.Qt.AlignmentFlag.AlignCenter, dims)
