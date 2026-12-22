"""QComboBox со списком-дочерним виджетом внутри окна (без top-level popup).

Стандартный QComboBox открывает QAbstractItemView отдельным popup-окном и
делает mouse grab. В SEB это даёт foreground/capture-start события, поэтому
здесь список рисуется как обычный дочерний виджет текущего окна: без новых
top-level окон, без захвата мыши и без активации окна.
"""

from __future__ import annotations

from PySide6 import QtCore, QtGui, QtWidgets

from . import theme


class StealthComboBox(QtWidgets.QComboBox):
    """Drop-in QComboBox, но showPopup() показывает список внутри окна."""

    _active: "StealthComboBox | None" = None

    def __init__(self, parent: QtWidgets.QWidget | None = None):
        super().__init__(parent)
        self._menu: QtWidgets.QFrame | None = None
        self._menu_theme = "dark"
        self._filter_installed = False

    def set_menu_theme(self, theme_name: str) -> None:
        self._menu_theme = "light" if str(theme_name).lower() == "light" else "dark"
        if self._menu is not None:
            self._style_menu(self._menu)

    # ------------------------------------------------------------------ popup
    def showPopup(self) -> None:
        if self._menu is not None and self._menu.isVisible():
            self.hidePopup()
            return
        prev = StealthComboBox._active
        if prev is not None and prev is not self:
            try:
                prev.hidePopup()
            except Exception:
                pass
        self._build_menu()

    def hidePopup(self) -> None:
        menu = self._menu
        self._menu = None
        if menu is not None:
            try:
                menu.hide()
                menu.deleteLater()
            except Exception:
                pass
        if StealthComboBox._active is self:
            StealthComboBox._active = None
        self._remove_filter()
        try:
            super().hidePopup()
        except Exception:
            pass

    def _build_menu(self) -> None:
        win = self.window()
        if win is None:
            return
        if self._menu is not None:
            try:
                self._menu.hide()
                self._menu.deleteLater()
            except Exception:
                pass
        frame = QtWidgets.QFrame(win)
        frame.setObjectName("stealthComboMenu")
        lay = QtWidgets.QVBoxLayout(frame)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._style_menu(frame)
        p = theme.get_palette(self._menu_theme)
        for i in range(self.count()):
            btn = QtWidgets.QPushButton(self.itemText(i), frame)
            btn.setFixedHeight(26)
            btn.setCursor(QtCore.Qt.CursorShape.PointingHandCursor)
            if i == self.currentIndex():
                btn.setStyleSheet(
                    f"QPushButton {{ font-family:{theme.FONT_UI}; font-size:12px; text-align:left; "
                    f"padding:0 8px; background:{p.accent}; color:{p.accent_fg}; "
                    f"border:1px solid {p.accent}; border-radius:1px; }}"
                )
            btn.clicked.connect(lambda _c=False, idx=i: self._pick(idx))
            lay.addWidget(btn)
        frame.adjustSize()
        width = max(self.width(), min(320, max(180, frame.sizeHint().width())))
        width = min(width, max(120, win.width() - 12))
        frame.setFixedWidth(width)
        frame.adjustSize()
        tl = self.mapTo(win, QtCore.QPoint(0, self.height() + 3))
        x = max(6, min(tl.x(), win.width() - width - 6))
        y = tl.y()
        if y + frame.height() > win.height() - 6:
            y = max(6, tl.y() - frame.height() - self.height() - 6)
        frame.move(x, y)
        frame.raise_()
        frame.show()
        self._menu = frame
        StealthComboBox._active = self
        self._install_filter()

    def _pick(self, index: int) -> None:
        if 0 <= index < self.count():
            self.setCurrentIndex(index)
        self.hidePopup()

    def _style_menu(self, frame: QtWidgets.QFrame) -> None:
        p = theme.get_palette(self._menu_theme)
        frame.setStyleSheet(
            f"QFrame#stealthComboMenu {{ background:{p.bg_base}; border:1px solid {p.border_strong}; border-radius:2px; }}"
            f"QPushButton {{ font-family:{theme.FONT_UI}; font-size:12px; text-align:left; padding:0 8px; "
            f"background:{p.bg_surface}; color:{p.text_primary}; border:1px solid {p.border}; border-radius:1px; }}"
            f"QPushButton:hover {{ background:{p.accent}; color:{p.accent_fg}; border-color:{p.accent}; }}"
        )

    # ------------------------------------------------------------------ outside click / escape
    def _install_filter(self) -> None:
        if self._filter_installed:
            return
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._filter_installed = True

    def _remove_filter(self) -> None:
        if not self._filter_installed:
            return
        app = QtWidgets.QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._filter_installed = False

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        etype = event.type()
        if etype == QtCore.QEvent.Type.MouseButtonPress and isinstance(obj, QtWidgets.QWidget):
            menu = self._menu
            if menu is not None and menu.isVisible():
                if not (
                    obj is self
                    or self.isAncestorOf(obj)
                    or obj is menu
                    or menu.isAncestorOf(obj)
                ):
                    self.hidePopup()
        elif etype == QtCore.QEvent.Type.KeyPress and isinstance(event, QtGui.QKeyEvent):
            if event.key() == QtCore.Qt.Key.Key_Escape and self._menu is not None:
                self.hidePopup()
                return True
        return False

    def hideEvent(self, event: QtGui.QHideEvent) -> None:
        self.hidePopup()
        super().hideEvent(event)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        self.hidePopup()
        super().closeEvent(event)
