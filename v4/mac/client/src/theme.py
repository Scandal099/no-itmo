"""Чисто чёрно-белая (ЧБ) дизайн-система NO ITMO v4 с встроенной студийной типографикой.

Две строго ахроматические темы (без синего/голубого оттенка):
- dark  ("VOID // B&W")   — глубокий чёрный, живой монохромный поток частиц и вращающаяся спектрограмма;
- light ("INVERT // B&W") — чистая белая инверсия, живой точечный stipple-инк и негативные чёрные блоки.

Шрифты (встроены в assets/fonts/, SIL OFL, полная кириллица):
- Unbounded      — акцентный геометрический display (логотип, заголовки);
- IBM Plex Sans  — швейцарский технический гротеск (основной UI и ответы);
- JetBrains Mono — телеметрия, таймеры, нумерация ответов, код.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from PySide6 import QtGui

_FONTS_LOADED = False
_ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
_FONTS_DIR = _ASSETS_DIR / "fonts"
_ICONS_DIR = _ASSETS_DIR / "icons"
_RGBA_RE = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)", re.I)


def qcolor(spec: str) -> QtGui.QColor:
    """Безопасно распарсить #RRGGBB и rgba(r, g, b, a) (где a — 0..1 или 0..255) в QColor."""
    m = _RGBA_RE.fullmatch(str(spec or "").strip())
    if m:
        r, g, b = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if m.group(4) is None:
            return QtGui.QColor(r, g, b)
        af = float(m.group(4))
        a = int(round(af * 255)) if af <= 1.0 else int(round(af))
        return QtGui.QColor(r, g, b, max(0, min(255, a)))
    c = QtGui.QColor(spec)
    return c if c.isValid() else QtGui.QColor(128, 128, 128)

FONT_PIXEL_NAME = "Pixelify Sans"
FONT_DISPLAY_NAME = "Pixelify Sans"
FONT_UI_NAME = "IBM Plex Sans"
FONT_MONO_NAME = "JetBrains Mono"

FONT_PIXEL = '"Pixelify Sans", "JetBrains Mono", "Consolas", monospace'
FONT_DISPLAY = '"Pixelify Sans", "Unbounded", "Bahnschrift SemiBold", sans-serif'
FONT_UI = '"IBM Plex Sans", "Bahnschrift", "Segoe UI", sans-serif'
FONT_MONO = '"JetBrains Mono", "Consolas", monospace'


def load_bundled_fonts() -> list[str]:
    """Загрузить встроенные TTF-шрифты (Unbounded, IBM Plex Sans, JetBrains Mono) в Qt один раз."""
    global _FONTS_LOADED
    loaded: list[str] = []
    if _FONTS_LOADED:
        return loaded
    if _FONTS_DIR.is_dir():
        for ttf in sorted(_FONTS_DIR.glob("*.ttf")):
            fid = QtGui.QFontDatabase.addApplicationFont(str(ttf))
            if fid >= 0:
                loaded.extend(QtGui.QFontDatabase.applicationFontFamilies(fid))
    _FONTS_LOADED = True
    return loaded


@dataclass(frozen=True)
class ThemePalette:
    name: str
    label: str
    is_dark: bool

    # Основные поверхности (строго R==G==B)
    bg_base: str
    bg_window_rgba: tuple[int, int, int, int]
    bg_elevated: str
    bg_surface: str
    bg_hover: str
    bg_input: str

    # Границы
    border: str
    border_strong: str
    border_active: str

    # Текст
    text_primary: str
    text_secondary: str
    text_muted: str

    # Главный инверсный акцент (чистый ЧБ)
    accent: str
    accent_hover: str
    accent_fg: str
    accent_bg: str

    # Статусы (строго ЧБ + сдержанная монохромная индикация)
    signal: str
    signal_bg: str
    signal_border: str
    working: str
    # Активный сегмент режима (отличается от главной CTA, чтобы не спорили два белых блока)
    seg_active_bg: str
    seg_active_fg: str
    seg_active_border: str

    danger: str
    danger_bg: str
    danger_border: str
    danger_text: str

    # HTML-рендерер ответов
    ans_card_bg: str
    ans_card_border: str
    ans_card_rail: str
    ans_card_tag_bg: str
    ans_card_tag_fg: str
    ans_card_num: str
    ans_card_text: str
    body_text: str
    body_heading: str
    body_bullet: str
    code_inline_bg: str
    code_inline_fg: str
    code_inline_border: str
    code_block_bg: str
    code_block_border: str
    code_block_fg: str

    # Плавающий бейдж ответа
    badge_bg_rgba: tuple[int, int, int, int]
    badge_border: str
    badge_stripe: str
    badge_num_bg: str
    badge_num_fg: str
    badge_text: str

    # Скроллбар и телеметрия HUD
    scroll_handle: str
    scroll_hover: str
    hud_ink: str
    hud_subtle: str


DARK_PALETTE = ThemePalette(
    name="dark",
    label="Чёрная · VOID",
    is_dark=True,
    bg_base="#050505",
    bg_window_rgba=(5, 5, 5, 246),
    bg_elevated="rgba(12, 12, 12, 220)",
    bg_surface="rgba(18, 18, 18, 224)",
    bg_hover="rgba(34, 34, 34, 236)",
    bg_input="rgba(10, 10, 10, 228)",
    border="#262626",
    border_strong="#404040",
    border_active="#F2F2F2",
    text_primary="#F5F5F5",
    text_secondary="#A6A6A6",
    text_muted="#6B6B6B",
    # Единственная яркая белая фокусная кнопка — остальное тонкий графит и чистые 1px линии
    accent="#F5F5F5",
    accent_hover="#FFFFFF",
    accent_fg="#050505",
    accent_bg="rgba(255, 255, 255, 0.10)",
    signal="#EDEDED",
    signal_bg="rgba(255, 255, 255, 0.08)",
    signal_border="#4A4A4A",
    working="#FFFFFF",
    seg_active_bg="#242424",
    seg_active_fg="#FFFFFF",
    seg_active_border="#DCDCDC",
    # Сдержанный строгий маркер ошибки (без кричащих кислотных оттенков)
    danger="#E5E5E5",
    danger_bg="rgba(255, 255, 255, 0.14)",
    danger_border="#666666",
    danger_text="#D4D4D4",
    # Карточка ответов — дымчатый полупрозрачный обсидиан с резкой белой полосой и инверсной плашкой
    ans_card_bg="#090909",
    ans_card_border="#424242",
    ans_card_rail="#F5F5F5",
    ans_card_tag_bg="#F2F2F2",
    ans_card_tag_fg="#050505",
    ans_card_num="#B8B8B8",
    ans_card_text="#FFFFFF",
    body_text="#D8D8D8",
    body_heading="#FFFFFF",
    body_bullet="#EBEBEB",
    code_inline_bg="#181818",
    code_inline_fg="#F5F5F5",
    code_inline_border="#343434",
    code_block_bg="#0D0D0D",
    code_block_border="#2E2E2E",
    code_block_fg="#E8E8E8",
    # Плавающий бейдж — чистый ЧБ HUD
    badge_bg_rgba=(6, 6, 6, 242),
    badge_border="#4A4A4A",
    badge_stripe="#F5F5F5",
    badge_num_bg="#F5F5F5",
    badge_num_fg="#050505",
    badge_text="#F8F8F8",
    scroll_handle="#333333",
    scroll_hover="#666666",
    hud_ink="#E0E0E0",
    hud_subtle="#5C5C5C",
)


LIGHT_PALETTE = ThemePalette(
    name="light",
    label="Белая инверсия · INVERT",
    is_dark=False,
    # 100% чистый ЧБ (R==G==B), без единого синего/голубого пикселя
    bg_base="#FAFAFA",
    bg_window_rgba=(250, 250, 250, 247),
    bg_elevated="rgba(240, 240, 240, 224)",
    bg_surface="rgba(255, 255, 255, 232)",
    bg_hover="rgba(232, 232, 232, 240)",
    bg_input="rgba(255, 255, 255, 238)",
    border="#CFCFCF",
    border_strong="#141414",
    border_active="#050505",
    text_primary="#080808",
    text_secondary="#454545",
    text_muted="#737373",
    # Чистая инверсия: чёрная кнопка с белым текстом
    accent="#080808",
    accent_hover="#242424",
    accent_fg="#FFFFFF",
    accent_bg="rgba(0, 0, 0, 0.08)",
    signal="#111111",
    signal_bg="rgba(0, 0, 0, 0.07)",
    signal_border="#383838",
    working="#050505",
    seg_active_bg="#E4E4E4",
    seg_active_fg="#050505",
    seg_active_border="#141414",
    danger="#0A0A0A",
    danger_bg="rgba(0, 0, 0, 0.10)",
    danger_border="#222222",
    danger_text="#262626",
    # Главная фишка белой инверсии — карточка «ОТВЕТЫ» в чистом ЧБ негативе!
    ans_card_bg="#0A0A0A",
    ans_card_border="#0A0A0A",
    ans_card_rail="#FFFFFF",
    ans_card_tag_bg="#FFFFFF",
    ans_card_tag_fg="#080808",
    ans_card_num="#A8A8A8",
    ans_card_text="#FFFFFF",
    body_text="#1A1A1A",
    body_heading="#050505",
    body_bullet="#141414",
    code_inline_bg="#EBEBEB",
    code_inline_fg="#080808",
    code_inline_border="#C8C8C8",
    code_block_bg="#F2F2F2",
    code_block_border="#C6C6C6",
    code_block_fg="#111111",
    # Плавающий бейдж — чистый белый лист с резкой чёрной рамкой и инверсным чёрным номером
    badge_bg_rgba=(252, 252, 252, 245),
    badge_border="#0A0A0A",
    badge_stripe="#0A0A0A",
    badge_num_bg="#080808",
    badge_num_fg="#FFFFFF",
    badge_text="#080808",
    scroll_handle="#B5B5B5",
    scroll_hover="#404040",
    hud_ink="#141414",
    hud_subtle="#7A7A7A",
)


THEMES: dict[str, ThemePalette] = {
    "dark": DARK_PALETTE,
    "light": LIGHT_PALETTE,
}


def get_palette(theme_name: str | None = "dark") -> ThemePalette:
    return THEMES.get(str(theme_name or "dark").lower(), DARK_PALETTE)


def build_global_qss(theme_name: str | None = "dark") -> str:
    p = get_palette(theme_name)
    sel_bg = "#303030" if p.is_dark else "#D8D8D8"
    sel_fg = "#FFFFFF" if p.is_dark else "#050505"
    dis_border = "#1D1D1D" if p.is_dark else "#DFDFDF"
    tab_bg = "rgba(10, 10, 10, 212)" if p.is_dark else "rgba(255, 255, 255, 218)"
    combo_popup = "#111111" if p.is_dark else "#FFFFFF"
    icon_mode = "dark" if p.is_dark else "light"
    up_icon = (_ICONS_DIR / f"spin_up_{icon_mode}.png").as_posix()
    down_icon = (_ICONS_DIR / f"spin_down_{icon_mode}.png").as_posix()
    return f"""
QWidget {{
    font-family: {FONT_UI};
    color: {p.text_primary};
    font-size: 13px;
}}

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
    background-color: {p.bg_input};
    color: {p.text_primary};
    border: 1px solid {p.border};
    border-radius: 2px;
    padding: 6px 10px;
    selection-background-color: {sel_bg};
    selection-color: {sel_fg};
}}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: {p.border_active};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {{
    background-color: {p.bg_elevated};
    color: {p.text_muted};
    border-color: {dis_border};
}}
QSpinBox::up-button, QDoubleSpinBox::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    background-color: {p.bg_surface};
    border-top: 1px solid {p.border};
    border-right: 1px solid {p.border};
    border-left: 1px solid {p.border};
    border-bottom: 1px solid {p.border};
    width: 20px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    background-color: {p.bg_surface};
    border-right: 1px solid {p.border};
    border-bottom: 1px solid {p.border};
    border-left: 1px solid {p.border};
    width: 20px;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {{
    background-color: {p.bg_hover};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {{
    image: url("{up_icon}");
    width: 7px;
    height: 4px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {{
    image: url("{down_icon}");
    width: 7px;
    height: 4px;
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
}}
QComboBox::down-arrow {{
    image: url("{down_icon}");
    width: 7px;
    height: 4px;
}}
QComboBox QAbstractItemView {{
    background-color: {combo_popup};
    color: {p.text_primary};
    border: 1px solid {p.border_strong};
    selection-background-color: {p.bg_hover};
    selection-color: {p.text_primary};
    outline: 0;
}}

QPushButton {{
    background-color: {p.bg_surface};
    color: {p.text_primary};
    border: 1px solid {p.border};
    border-radius: 2px;
    padding: 6px 12px;
    font-weight: 500;
}}
QPushButton:hover {{
    background-color: {p.bg_hover};
    border-color: {p.border_strong};
}}
QPushButton:pressed {{
    background-color: {p.bg_elevated};
}}
QPushButton:disabled {{
    color: {p.text_muted};
    background-color: {p.bg_elevated};
    border-color: {dis_border};
}}

QPushButton[variant="primary"] {{
    background-color: {p.accent};
    color: {p.accent_fg};
    border: 1px solid {p.accent};
    font-family: {FONT_PIXEL};
    font-weight: 600;
}}
QPushButton[variant="primary"]:hover {{
    background-color: {p.accent_hover};
    border-color: {p.accent_hover};
    color: {p.accent_fg};
}}

QPushButton[variant="ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {p.text_secondary};
    padding: 4px 7px;
    border-radius: 2px;
}}
QPushButton[variant="ghost"]:hover {{
    background-color: {p.bg_hover};
    border-color: {p.border};
    color: {p.text_primary};
}}
QPushButton[variant="ghost"]:disabled {{
    background-color: transparent;
    border-color: transparent;
    color: {p.text_muted};
}}

QPushButton[variant="danger_ghost"] {{
    background-color: transparent;
    border: 1px solid transparent;
    color: {p.text_muted};
    padding: 4px 7px;
    border-radius: 2px;
}}
QPushButton[variant="danger_ghost"]:hover {{
    background-color: {p.danger_bg};
    border-color: {p.border};
    color: {p.text_primary};
}}

QPushButton[variant="chip"] {{
    background-color: {p.bg_surface};
    color: {p.text_secondary};
    border: 1px solid {p.border};
    border-radius: 2px;
    padding: 4px 10px;
    font-family: {FONT_MONO};
    font-size: 10.5px;
    font-weight: 500;
}}
QPushButton[variant="chip"]:hover {{
    background-color: {p.accent};
    color: {p.accent_fg};
    border-color: {p.accent};
}}

QRadioButton {{
    spacing: 7px;
    color: {p.text_primary};
}}
QRadioButton::indicator {{
    width: 12px;
    height: 12px;
    border-radius: 1px;
    border: 1px solid {p.border_strong};
    background-color: {p.bg_input};
}}
QRadioButton::indicator:checked {{
    width: 8px;
    height: 8px;
    border-radius: 1px;
    background-color: {p.accent};
    border: 3px solid {p.bg_base};
}}

QCheckBox {{
    spacing: 8px;
    color: {p.text_primary};
}}
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border-radius: 1px;
    border: 1px solid {p.border_strong};
    background-color: {p.bg_input};
}}
QCheckBox::indicator:checked {{
    background-color: {p.accent};
    border-color: {p.accent};
}}

QSlider::groove:horizontal {{
    height: 2px;
    background: {p.border_strong};
    border-radius: 0px;
}}
QSlider::handle:horizontal {{
    width: 10px;
    height: 12px;
    margin: -5px 0;
    border-radius: 1px;
    background: {p.accent};
    border: none;
}}

QTabWidget::pane {{
    border: 1px solid {p.border};
    border-radius: 2px;
    background-color: {tab_bg};
    top: -1px;
}}
QTabBar::tab {{
    background-color: transparent;
    color: {p.text_secondary};
    padding: 7px 14px;
    margin-right: 4px;
    border-top-left-radius: 2px;
    border-top-right-radius: 2px;
    font-family: {FONT_PIXEL};
    font-size: 12px;
    font-weight: 500;
}}
QTabBar::tab:selected {{
    background-color: {tab_bg};
    color: {p.text_primary};
    border: 1px solid {p.border};
    border-bottom: 1px solid {tab_bg};
    font-weight: 600;
}}
QTabBar::tab:hover:!selected {{
    color: {p.text_primary};
    background-color: {p.bg_hover};
}}

QScrollBar:vertical {{
    background: transparent;
    width: 5px;
    margin: 4px 1px 4px 1px;
}}
QScrollBar::handle:vertical {{
    background: {p.scroll_handle};
    min-height: 28px;
    border-radius: 0px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p.scroll_hover};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: none;
    height: 0px;
}}
"""


GLOBAL_QSS = build_global_qss("dark")
BG_BASE = DARK_PALETTE.bg_base
BG_ELEVATED = DARK_PALETTE.bg_elevated
BG_SURFACE = DARK_PALETTE.bg_surface
BG_HOVER = DARK_PALETTE.bg_hover
BORDER = DARK_PALETTE.border
BORDER_STRONG = DARK_PALETTE.border_strong
TEXT_PRIMARY = DARK_PALETTE.text_primary
TEXT_SECONDARY = DARK_PALETTE.text_secondary
TEXT_MUTED = DARK_PALETTE.text_muted
ACCENT = DARK_PALETTE.accent
ACCENT_HOVER = DARK_PALETTE.accent_hover
ACCENT_BG = DARK_PALETTE.accent_bg
EMERALD = DARK_PALETTE.signal
EMERALD_BG = DARK_PALETTE.signal_bg
AMBER = DARK_PALETTE.working
AMBER_BG = DARK_PALETTE.signal_bg
VIOLET = DARK_PALETTE.text_primary
VIOLET_BG = DARK_PALETTE.accent_bg
RED = DARK_PALETTE.danger
RED_BG = DARK_PALETTE.danger_bg
