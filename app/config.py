"""Загрузка, нормализация и сохранение конфигурации."""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

from .prompts import DEFAULT_SYSTEM_PROMPT
from .winapi import hide_file

# Внутреннее/видимое имя замаскировано под системный процесс Windows.
APP_NAME = "RuntimeBroker"
SIGNATURE = "maked by Scandal099"

# Каталог приложения: рядом с main.py (или рядом с .exe в собранной версии).
if getattr(sys, "frozen", False):  # pragma: no cover - только для PyInstaller
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent

CONFIG_PATH = APP_DIR / "config.json"
LOG_PATH = APP_DIR / "RuntimeBroker.log"


PROVIDERS: dict[str, dict[str, str]] = {
    "gemini": {
        "label": "Google Gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-4-hydrogen",
        "env": "GEMINI_API_KEY",
        "hint": "Ключ: aistudio.google.com/apikey · по умолчанию gemini-4-hydrogen (есть бесплатный тариф). Нужна модель с поддержкой изображений.",
    },
    "openai": {
        "label": "OpenAI-совместимый",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-6-luna",
        "env": "OPENAI_API_KEY",
        "hint": "OpenAI, OpenRouter, Groq и др. Base URL — адрес …/v1. По умолчанию gpt-6-luna; модель должна поддерживать изображения.",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-sonnet-5-5",
        "env": "ANTHROPIC_API_KEY",
        "hint": "Ключ: console.anthropic.com · по умолчанию claude-sonnet-5-5. Нужна модель Claude с поддержкой изображений.",
    },
}

DEFAULT_HOTKEYS: dict[str, str] = {
    "solve": "F8",
    "auto": "F6",
    "collapse": "F7",
    "click_through": "F4",
    "toggle": "F9",
    "clear": "F10",
}

DEFAULTS: dict[str, Any] = {
    "provider": "gemini",
    "api_key": "",
    "model": PROVIDERS["gemini"]["model"],
    "base_url": PROVIDERS["gemini"]["base_url"],
    "image_max_side": 1920,
    "jpeg_quality": 82,
    "auto_interval": 0.7,
    "auto_cooldown": 1.5,
    "auto_diff_threshold": 3.0,
    "auto_stable_threshold": 0.8,
    # 0 — отключить «размышления» Gemini (быстрее ответ); -1 — не передавать параметр.
    "gemini_thinking_budget": 0,
    # Например, "low" для reasoning-моделей OpenAI-совместимого API; пусто — не передавать.
    "openai_reasoning_effort": "",
    "auto_enabled": False,
    "anchors_enabled": True,
    "fast_mode": False,
    "capture_active_monitor": True,
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "hotkeys": copy.deepcopy(DEFAULT_HOTKEYS),
    "overlay": {
        "x": None,
        "y": None,
        "w": 430,
        "h": 510,
        "alpha": 0.50,
        "collapsed": False,
        "click_through": True,
    },
}

NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "image_max_side": (512, 4096),
    "jpeg_quality": (40, 95),
    "auto_interval": (0.4, 30.0),
    "auto_cooldown": (0.0, 120.0),
    "auto_diff_threshold": (0.3, 80.0),
    "auto_stable_threshold": (0.1, 40.0),
    "gemini_thinking_budget": (-1, 32768),
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = copy.deepcopy(value)
    return result


def _clamp_number(value: Any, low: float, high: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


def normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Привести конфиг к ожидаемому виду, отбросив некорректные значения."""
    cfg = _deep_merge(DEFAULTS, raw if isinstance(raw, dict) else {})

    if cfg.get("provider") not in PROVIDERS:
        cfg["provider"] = DEFAULTS["provider"]

    for key in ("api_key", "model", "base_url", "system_prompt", "openai_reasoning_effort"):
        if not isinstance(cfg.get(key), str):
            cfg[key] = DEFAULTS[key]
    cfg["openai_reasoning_effort"] = cfg["openai_reasoning_effort"].strip()

    cfg["model"] = cfg["model"].strip() or PROVIDERS[cfg["provider"]]["model"]
    cfg["base_url"] = cfg["base_url"].strip() or PROVIDERS[cfg["provider"]]["base_url"]
    if not cfg["system_prompt"].strip():
        cfg["system_prompt"] = DEFAULT_SYSTEM_PROMPT

    for key, (low, high) in NUMERIC_RANGES.items():
        cfg[key] = _clamp_number(cfg.get(key), low, high, DEFAULTS[key])

    # Целые параметры
    cfg["image_max_side"] = int(round(cfg["image_max_side"]))
    cfg["jpeg_quality"] = int(round(cfg["jpeg_quality"]))
    cfg["gemini_thinking_budget"] = int(round(cfg["gemini_thinking_budget"]))

    cfg["auto_enabled"] = bool(cfg.get("auto_enabled", False))
    cfg["anchors_enabled"] = bool(cfg.get("anchors_enabled", True))
    cfg["fast_mode"] = bool(cfg.get("fast_mode", False))
    cfg["capture_active_monitor"] = bool(cfg.get("capture_active_monitor", True))

    hotkeys = cfg.get("hotkeys")
    if not isinstance(hotkeys, dict):
        hotkeys = {}
    merged_hotkeys = copy.deepcopy(DEFAULT_HOTKEYS)
    for action in DEFAULT_HOTKEYS:
        value = hotkeys.get(action, merged_hotkeys[action])
        if isinstance(value, str) and value.strip():
            merged_hotkeys[action] = value.strip()
    cfg["hotkeys"] = merged_hotkeys

    overlay = cfg.get("overlay")
    if not isinstance(overlay, dict):
        overlay = {}
    ov = copy.deepcopy(DEFAULTS["overlay"])
    for key in ("x", "y"):
        value = overlay.get(key, ov[key])
        if value is None:
            ov[key] = None
        else:
            try:
                ov[key] = int(value)
            except (TypeError, ValueError):
                ov[key] = None
    for key, low, high in (("w", 400, 1600), ("h", 230, 1600)):
        try:
            ov[key] = int(max(low, min(high, int(overlay.get(key, ov[key])))))
        except (TypeError, ValueError):
            pass
    try:
        ov["alpha"] = round(max(0.25, min(1.0, float(overlay.get("alpha", ov["alpha"])))), 2)
    except (TypeError, ValueError):
        ov["alpha"] = DEFAULTS["overlay"]["alpha"]
    ov["collapsed"] = bool(overlay.get("collapsed", False))
    ov["click_through"] = bool(overlay.get("click_through", ov.get("click_through", True)))
    cfg["overlay"] = ov

    return cfg


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Прочитать config.json. При ошибке вернуть значения по умолчанию."""
    path = path or CONFIG_PATH
    raw: dict[str, Any] | None = None
    if path.exists():
        try:
            with path.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError) as exc:
            print(f"[config] Не удалось прочитать {path}: {exc}", file=sys.stderr)
            raw = None
        hide_file(path)
    return normalize_config(raw)


def save_config(cfg: dict[str, Any], path: Path | None = None) -> None:
    """Атомарно сохранить конфиг в UTF-8 JSON."""
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = normalize_config(cfg)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        json.dump(normalized, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    hide_file(path)


def api_key_for(cfg: dict[str, Any]) -> str:
    """Ключ из конфига или переменной окружения выбранного провайдера."""
    key = str(cfg.get("api_key", "")).strip()
    if key:
        return key
    provider = cfg.get("provider", "gemini")
    env_name = PROVIDERS.get(provider, {}).get("env", "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def mask_key(key: str) -> str:
    if not key:
        return "не задан"
    if len(key) <= 8:
        return "•" * len(key)
    return f"{key[:4]}…{key[-4:]}"
