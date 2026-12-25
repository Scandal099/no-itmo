"""Конфигурация NO ITMO v5: поддержка серверного режима (ключ лицензии) и прямого API."""

from __future__ import annotations

import copy
import json
import os
import sys
from pathlib import Path
from typing import Any

APP_BRAND = "NO ITMO"
STEALTH_TITLE = "RuntimeBroker"
APP_VERSION = "5.0.0"

from .winapi import hide_file  # noqa: E402

if getattr(sys, "frozen", False):  # pragma: no cover
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent

CONFIG_PATH = APP_DIR / "noitmo_config.json"
LOG_PATH = APP_DIR / "noitmo.log"


def _persistent_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / "NO_ITMO"
    return Path.home() / ".no_itmo"


PERSISTENT_CONFIG_DIR = _persistent_dir()
PERSISTENT_CONFIG_PATH = PERSISTENT_CONFIG_DIR / "noitmo_config.json"

DIRECT_PROVIDERS: dict[str, dict[str, str]] = {
    "gemini": {
        "label": "Google Gemini (бесплатный ключ AI Studio)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model_fast": "gemini-helium",
        "model_balanced": "gemini-helium",
        "model_pro": "gemini-helium",
        "model_ultra": "gemini-4-carbon",
        "env": "GEMINI_API_KEY",
    },
    "openrouter": {
        "label": "OpenRouter (Gemini Helium / Carbon / Qwen)",
        "base_url": "https://openrouter.ai/api/v1",
        "model_fast": "google/gemini-helium",
        "model_balanced": "google/gemini-helium",
        "model_pro": "google/gemini-helium",
        "model_ultra": "google/gemini-4-carbon",
        "env": "OPENROUTER_API_KEY",
    },
    "openai": {
        "label": "OpenAI-совместимый (Qwen / GPT / свой)",
        "base_url": "https://api.openai.com/v1",
        "model_fast": "gpt-5-mini",
        "model_balanced": "gpt-5-mini",
        "model_pro": "gpt-5-mini",
        "model_ultra": "gpt-5",
        "env": "OPENAI_API_KEY",
    },
    "anthropic": {
        "label": "Anthropic Claude",
        "base_url": "https://api.anthropic.com/v1",
        "model_fast": "claude-haiku-4-5",
        "model_balanced": "claude-haiku-4-5",
        "model_pro": "claude-sonnet-4-5",
        "model_ultra": "claude-sonnet-4-5",
        "env": "ANTHROPIC_API_KEY",
    },
}

GEMINI_FREE_API_URL = "https://aistudio.google.com/apikey"

GEMINI_FREE_GUIDE_HTML = (
    "<b>РФ-хост API без VPN + бесплатный Google Gemini API (0 ₽ за запросы):</b><br><br>"
    "С лицензией <b>«Свой API · Навсегда»</b> вы получаете наш <b>РФ-хост API</b> — "
    "запросы с вашего ключа идут через наш узел, поэтому <b>VPN во время работы больше не нужен!</b><br><br>"
    "<b>1.</b> <b>Один раз на 30 сек</b> включите VPN с поддерживаемой локацией и перейдите на <b>aistudio.google.com/apikey</b>:<br>"
    "• <b>Подходят:</b> США, Канада, Сингапур, Казахстан, Турция.<br>"
    "• <b>НЕ подходят:</b> Евросоюз (ЕС/ЕЭЗ), Великобритания, Швейцария (Google ограничивает там Free Tier), а также РФ, Беларусь, Китай, Гонконг и др. неподдерживаемые страны.<br>"
    "• <b>Регион и возраст Google-аккаунта:</b> нужен поддерживаемый регион (не РФ и не ЕС) и возраст 18+. Если на старом аккаунте ключ не создаётся — зарегистрируйте новый Google-аккаунт под VPN США/Казахстана.<br>"
    "<b>2.</b> Нажмите <b>Create API key</b> → скопируйте ключ и <b>выключите VPN навсегда</b>.<br>"
    "<b>3.</b> В настройках NO ITMO оставьте галочку <b>«Через наш РФ-хост NO ITMO (без VPN)»</b>, нажмите <b>«Пресет: Gemini»</b> и вставьте ключ.<br><br>"
    "<b>3 режима работы (настраиваются автоматически):</b><br>"
    "• <b>Fast:</b> <code>gemini-helium</code> (thinking=MEDIUM, HD-vision) — <b>бесплатно на Free Tier Google (0 ₽)</b>, быстрый и точный.<br>"
    "• <b>Pro:</b> <code>gemini-helium</code> (thinking=HIGH, HD-vision) — <b>бесплатно на Free Tier Google (0 ₽)</b>, глубокое мышление для сложного кода, матана и ГОСТов.<br>"
    "• <b>Ultra:</b> <code>gemini-4-carbon</code> — старший флагман Google (<b>только с платным ключом</b> Google Cloud Billing или OpenRouter — не входит в Free Tier).<br><br>"
    "<b>Совет:</b> ваш ключ нигде не сохраняется на сервере — РФ-хост просто прокидывает трафик без блокировок. "
    "При исчерпании дневного лимита <code>gemini-helium</code> клиент мгновенно переходит на полноценные <code>gemini-3.8-flash</code> / <code>gemini-3-flash-preview</code> (отдельные лимиты). "
    "Вставьте 2–3 бесплатных ключа Gemini через запятую — NO ITMO будет чередовать их без минутных пауз (RPM)."
)

DEFAULT_HOTKEYS: dict[str, str] = {
    "solve": "F8",
    "snip": "Alt+S",
    "listen": "Alt+A",
    "auto": "F6",
    "collapse": "F7",
    "click_through": "F4",
    "toggle": "F9",
    "teleport": "Alt+C",
    "clear": "F10",
    "quit": "Ctrl+Shift+Q",
}

DEFAULTS: dict[str, Any] = {
    # "server" — коммерческий режим (клиент шлёт на ваш VPS/HF Space по лицензионному ключу);
    # "direct" — прямой режим (свой API-ключ для локальных тестов).
    "connection_mode": "server",
    "server_url": "https://no-itmo-scandal099.waw0.amvera.dev",
    "license_key": "",
    "tg_username": "",
    "telegram_bot_url": "https://t.me/no_itmo_bot",
    # Прямой режим (Direct API — открывается лицензией «Свой API навсегда» + РФ-хост без VPN)
    "direct_provider": "gemini",
    "direct_api_key": "",
    "byok_verified": False,
    "use_rf_host": True,
    "direct_base_url": DIRECT_PROVIDERS["gemini"]["base_url"],
    "direct_model_fast": DIRECT_PROVIDERS["gemini"]["model_fast"],
    "direct_model_balanced": DIRECT_PROVIDERS["gemini"]["model_balanced"],
    "direct_model_pro": DIRECT_PROVIDERS["gemini"]["model_pro"],
    "direct_model_ultra": DIRECT_PROVIDERS["gemini"]["model_ultra"],
    # Параметры решения и захвата
    "solve_mode": "fast",  # "fast" (Helium LOW) | "pro" (Helium HIGH) | "ultra" (Gemini 4 Carbon)
    "subject": "auto",         # "auto" | "drawing" | "math" | "code" | "english" | "humanities"
    "audio_source": "system",  # "system" (ПК loopback) | "mic" (микрофон) | "both" (ПК + микрофон)
    "capture_scope": "active_window",  # "active_window" | "active_monitor" | "all_monitors"
    "image_max_side": 1920,
    "jpeg_quality": 90,
    "anchors_enabled": False,
    "with_explanations": True,
    "auto_enabled": False,
    "auto_mode": "on_change",  # "on_change" (умный при смене задания) | "timer" (строго каждые N сек)
    "auto_interval": 1.2,
    "auto_cooldown": 3.0,
    "auto_diff_threshold": 3.2,
    "auto_stable_threshold": 0.8,
    "hotkeys": copy.deepcopy(DEFAULT_HOTKEYS),
    "ui": {
        "x": None,
        "y": None,
        "w": 708,
        "h": 556,
        "opacity": 0.95,
        "collapsed": True,
        "click_through": False,
        "exclude_from_capture": True,
        "tray_icon": False,
        "theme": "dark",  # "dark" (Void / Spectrogram) | "light" (Invert / Stipple)
    },
}


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if k in out and isinstance(out[k], dict) and isinstance(v, dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def normalize_config(raw: dict[str, Any] | None) -> dict[str, Any]:
    cfg = _deep_merge(DEFAULTS, raw if isinstance(raw, dict) else {})
    if cfg.get("connection_mode") not in ("server", "direct"):
        cfg["connection_mode"] = "server"
    if cfg.get("direct_provider") not in DIRECT_PROVIDERS:
        cfg["direct_provider"] = "openrouter"
    if cfg.get("solve_mode") == "balanced":
        cfg["solve_mode"] = "fast"
    elif cfg.get("solve_mode") not in ("fast", "pro", "ultra"):
        cfg["solve_mode"] = "fast"
    if cfg.get("subject") not in ("auto", "drawing", "math", "code", "english", "humanities"):
        cfg["subject"] = "auto"
    if cfg.get("audio_source") not in ("system", "mic", "both"):
        cfg["audio_source"] = "system"
    if cfg.get("capture_scope") not in ("active_window", "active_monitor", "all_monitors"):
        cfg["capture_scope"] = "active_window"

    raw_srv = str(cfg.get("server_url", "") or "").strip().rstrip("/")
    if not raw_srv or any(
        bad in raw_srv.lower()
        for bad in ("api.noitmo.app", "api.studylens.app", "no-itmo-scandal099.waw0.amvera.tech")
    ):
        raw_srv = DEFAULTS["server_url"]
    cfg["server_url"] = raw_srv
    cfg["license_key"] = str(cfg.get("license_key", "") or "").strip().upper()
    cfg["tg_username"] = str(cfg.get("tg_username", "") or "").strip().lstrip("@")
    cfg["direct_api_key"] = str(cfg.get("direct_api_key", "") or "").strip()
    cfg["byok_verified"] = bool(cfg.get("byok_verified", False))
    cfg["use_rf_host"] = bool(cfg.get("use_rf_host", True))
    prov = DIRECT_PROVIDERS[cfg["direct_provider"]]
    cfg["direct_base_url"] = str(cfg.get("direct_base_url", "") or "").strip() or prov["base_url"]
    for mk in ("fast", "balanced", "pro", "ultra"):
        key = f"direct_model_{mk}"
        raw_m = str(cfg.get(key, "") or "").strip()
        # Автомиграция устаревших имён Hydrogen / битого claude-sonnet-5-5 -> актуальные модели
        if raw_m.lower() in ("gemini-hydrogen", "google/gemini-hydrogen", "claude-sonnet-5-5"):
            raw_m = prov[f"model_{mk}"]
        cfg[key] = raw_m or prov[f"model_{mk}"]

    cfg["image_max_side"] = int(max(640, min(2560, int(cfg.get("image_max_side", 1920)))))
    cfg["jpeg_quality"] = int(max(50, min(95, int(cfg.get("jpeg_quality", 90)))))
    cfg["anchors_enabled"] = bool(cfg.get("anchors_enabled", False))
    # Однократная миграция для v5: плавающие ответы по умолчанию выключены,
    # но пользователь может включить их в настройках (маркер сохраняет выбор).
    if not cfg.get("_anchors_off_default_v5"):
        cfg["anchors_enabled"] = False
        cfg["_anchors_off_default_v5"] = True
    cfg["with_explanations"] = bool(cfg.get("with_explanations", True))
    cfg["auto_enabled"] = bool(cfg.get("auto_enabled", False))
    cfg["auto_mode"] = "timer" if str(cfg.get("auto_mode", "on_change")).strip().lower() == "timer" else "on_change"
    cfg["auto_interval"] = round(max(0.5, min(30.0, float(cfg.get("auto_interval", 1.2)))), 1)
    cfg["auto_cooldown"] = round(max(1.0, min(60.0, float(cfg.get("auto_cooldown", 3.0)))), 1)
    cfg["auto_diff_threshold"] = round(max(0.5, min(15.0, float(cfg.get("auto_diff_threshold", 3.2)))), 1)
    cfg["auto_stable_threshold"] = round(max(0.2, min(5.0, float(cfg.get("auto_stable_threshold", 0.8)))), 1)

    ui = cfg.get("ui") if isinstance(cfg.get("ui"), dict) else {}
    u = copy.deepcopy(DEFAULTS["ui"])
    for k in ("x", "y"):
        val = ui.get(k)
        u[k] = int(val) if isinstance(val, (int, float)) else None
    u["w"] = int(max(704, min(1400, int(ui.get("w", u["w"])))))
    u["h"] = int(max(300, min(1200, int(ui.get("h", u["h"])))))
    u["opacity"] = round(max(0.35, min(1.0, float(ui.get("opacity", u["opacity"])))), 2)
    u["collapsed"] = bool(ui.get("collapsed", True))
    u["click_through"] = bool(ui.get("click_through", False))
    u["exclude_from_capture"] = bool(ui.get("exclude_from_capture", True))
    u["tray_icon"] = bool(ui.get("tray_icon", False))
    th = str(ui.get("theme", u["theme"]) or "dark").strip().lower()
    u["theme"] = "light" if th == "light" else "dark"
    cfg["ui"] = u

    hk = copy.deepcopy(DEFAULT_HOTKEYS)
    if isinstance(cfg.get("hotkeys"), dict):
        for act in DEFAULT_HOTKEYS:
            val = cfg["hotkeys"].get(act)
            if isinstance(val, str) and val.strip():
                hk[act] = val.strip()
    cfg["hotkeys"] = hk
    return cfg


def _read_json_safe(target: Path) -> dict[str, Any] | None:
    if not target.exists():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        hide_file(target)
        return raw if isinstance(raw, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(target: Path, normalized: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)
    hide_file(target)


def load_config(path: Path | None = None) -> dict[str, Any]:
    if path is not None:
        cfg = normalize_config(_read_json_safe(path))
        # Режим невидимости на захвате экрана ВСЕГДА включается по умолчанию при каждом запуске.
        cfg["ui"]["exclude_from_capture"] = True
        return cfg

    # Постоянный конфиг на ПК (%LOCALAPPDATA%\NO_ITMO\noitmo_config.json) — единственный источник истины
    # после первого запуска: так выход из аккаунта не воскрешает старый локальный файл,
    # а вход один раз на ПК сохраняется при обновлении/переносе .exe.
    pers = _read_json_safe(PERSISTENT_CONFIG_PATH)
    if pers is not None:
        cfg = normalize_config(pers)
        cfg["ui"]["exclude_from_capture"] = True
        return cfg

    local = _read_json_safe(CONFIG_PATH)
    if local is not None:
        cfg = normalize_config(local)
        cfg["ui"]["exclude_from_capture"] = True
        if cfg.get("license_key"):
            try:
                _write_json_atomic(PERSISTENT_CONFIG_PATH, cfg)
            except OSError:
                pass
        return cfg
    cfg = normalize_config(None)
    cfg["ui"]["exclude_from_capture"] = True
    return cfg


def save_config(cfg: dict[str, Any], path: Path | None = None) -> None:
    normalized = normalize_config(cfg)
    # Никогда не сохраняем выключенный режим невидимости на диск: после перезапуска он всегда ВКЛ!
    normalized["ui"]["exclude_from_capture"] = True
    if path is not None:
        _write_json_atomic(path, normalized)
        return
    # Всегда сохраняем в постоянную папку пользователя на ПК + зеркалим рядом с exe (если папка доступна на запись)
    try:
        _write_json_atomic(PERSISTENT_CONFIG_PATH, normalized)
    except OSError:
        pass
    try:
        _write_json_atomic(CONFIG_PATH, normalized)
    except OSError:
        pass


def clear_saved_login(cfg: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    """Сбросить сохранённый вход на ПК (при нажатии «Выйти»)."""
    out = copy.deepcopy(cfg)
    out["license_key"] = ""
    out["tg_username"] = ""
    out["direct_api_key"] = ""
    out["byok_verified"] = False
    out["auto_enabled"] = False
    out["connection_mode"] = "server"
    save_config(out, path=path)
    return normalize_config(out)


def direct_api_key_for(cfg: dict[str, Any]) -> str:
    key = str(cfg.get("direct_api_key", "") or "").strip()
    if key:
        return key
    prov = DIRECT_PROVIDERS.get(cfg.get("direct_provider", "openrouter"), {})
    env_name = prov.get("env", "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def is_configured(cfg: dict[str, Any]) -> bool:
    if cfg.get("connection_mode") == "server":
        return bool(cfg.get("license_key")) and bool(cfg.get("server_url"))
    # Прямой режим (BYOK) также требует активный лицензионный ключ с правом allow_byok.
    return bool(direct_api_key_for(cfg)) and bool(cfg.get("license_key")) and bool(cfg.get("server_url"))


def history_path() -> Path:
    """Путь к скрытому файлу истории ответов рядом с постоянным конфигом."""
    return PERSISTENT_CONFIG_PATH.parent / "noitmo_history.json"


def load_history(path: Path | None = None, *, limit: int = 30) -> list[dict[str, str]]:
    """Загрузить сохранённую историю ответов (безопасно, без падений на битом файле)."""
    target = path or history_path()
    try:
        if not target.exists():
            return []
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        out: list[dict[str, str]] = []
        for it in raw[-limit:]:
            if not isinstance(it, dict):
                continue
            txt = str(it.get("text") or "").strip()
            if not txt:
                continue
            out.append(
                {
                    "text": txt,
                    "time": str(it.get("time") or "--:--:--")[:16],
                    "mode": str(it.get("mode") or "FAST")[:16],
                    "preview": str(it.get("preview") or txt.splitlines()[0][:45])[:80],
                }
            )
        return out[-limit:]
    except Exception:
        return []


def save_history(items: list[dict[str, str]], path: Path | None = None, *, limit: int = 30) -> None:
    """Атомарно сохранить историю ответов в скрытый JSON-файл."""
    target = path or history_path()
    payload = [
        {
            "text": str(it.get("text") or ""),
            "time": str(it.get("time") or ""),
            "mode": str(it.get("mode") or "FAST"),
            "preview": str(it.get("preview") or ""),
        }
        for it in items[-limit:]
        if isinstance(it, dict) and str(it.get("text") or "").strip()
    ]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, target)
    hide_file(target)
