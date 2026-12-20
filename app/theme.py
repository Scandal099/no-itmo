"""Цвета и шрифты интерфейса."""

BG = "#0E1117"
HEADER = "#111621"
PANEL = "#161C28"
PANEL_2 = "#1C2433"
PANEL_HOVER = "#252F42"
BORDER = "#293347"
ACCENT = "#7C6CFF"
ACCENT_HOVER = "#9186FF"
ACCENT_DIM = "#4B3FD6"
TEXT = "#E8ECF4"
TEXT_BRIGHT = "#F8FAFC"
MUTED = "#8A94A8"
MUTED_DIM = "#5F6B80"
GREEN = "#3DD68C"
YELLOW = "#F5C451"
RED = "#FF6B6B"
CYAN = "#67E8F9"

FONT = "Segoe UI"
MONO = "Consolas"


def font(size: int = 11, weight: str = "normal"):
    return (FONT, size, weight)


def mono(size: int = 10, weight: str = "normal"):
    return (MONO, size, weight)
