"""Сетевой клиент v4: поддержка прокси-сервера StudyLens (лицензия+HWID) и прямых API (OpenRouter/Gemini/OpenAI/Claude)."""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

import requests

from .config import direct_api_key_for
from .hwid import get_device_name, get_hwid
from .prompts import (
    build_followup_prompt,
    build_followup_system_prompt,
    build_system_prompt,
    build_user_prompt,
)

REQUEST_TIMEOUT = (12, 135)

_SESSION = requests.Session()
_ADAPTER = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=16)
_SESSION.mount("https://", _ADAPTER)
_SESSION.mount("http://", _ADAPTER)

_CACHE_LOCK = threading.Lock()
_WARMED: dict[str, float] = {}
_BYOK_CACHE: dict[tuple[str, str, str], tuple[bool, float, dict[str, Any] | None]] = {}
_BYOK_TTL_SEC = 900.0
_DIRECT_KEY_RR = 0
# Кулдауны исчерпанных (key_id, model) при 429 RPD и per-key RPM, чтобы не жечь квоту 5× ретраями
_MODEL_KEY_COOLDOWN: dict[tuple[str, str], float] = {}
_KEY_RPM_COOLDOWN: dict[str, float] = {}


def _is_rpm_error(low_err: str) -> bool:
    return any(
        k in low_err
        for k in (
            "per minute",
            "request limit per minute",
            "requests per minute",
            "rate limit",
            "rpm",
        )
    )


def _is_quota_error(status_code: int, low_err: str) -> bool:
    return status_code == 429 or any(
        k in low_err
        for k in (
            "quota exceeded",
            "exceeded your current quota",
            "resource_exhausted",
            "resource exhausted",
            "rate limit",
        )
    )


def _is_high_demand_error(status_code: int, low_err: str) -> bool:
    return status_code in (500, 502, 503, 504) or any(
        k in low_err for k in ("high demand", "overloaded", "temporarily", "unavailable")
    )


def _key_tag(k: str) -> str:
    return k[-10:] if len(k) > 10 else k


def _in_model_cooldown(key: str, model: str) -> bool:
    with _CACHE_LOCK:
        return time.monotonic() < _MODEL_KEY_COOLDOWN.get((_key_tag(key), model), 0.0)


def _mark_model_cooldown(key: str, model: str, seconds: float) -> None:
    with _CACHE_LOCK:
        _MODEL_KEY_COOLDOWN[(_key_tag(key), model)] = time.monotonic() + float(seconds)


def _in_rpm_cooldown(key: str) -> bool:
    with _CACHE_LOCK:
        return time.monotonic() < _KEY_RPM_COOLDOWN.get(_key_tag(key), 0.0)


def _mark_rpm_cooldown(key: str, seconds: float = 22.0) -> None:
    with _CACHE_LOCK:
        _KEY_RPM_COOLDOWN[_key_tag(key)] = time.monotonic() + float(seconds)


def clear_quota_cooldowns() -> None:
    with _CACHE_LOCK:
        _MODEL_KEY_COOLDOWN.clear()
        _KEY_RPM_COOLDOWN.clear()


def _localize_upstream_error(err_txt: str, status_code: int = 0) -> str:
    low = (err_txt or "").lower()
    if _is_rpm_error(low):
        return (
            "Превышен лимит запросов в минуту у ключа Google Gemini (RPM для региона). "
            "Подождите 15–20 секунд и нажмите F8 — или вставьте 2–3 бесплатных ключа через запятую в Настройках."
        )
    if _is_quota_error(status_code, low):
        return (
            "Исчерпан бесплатный дневной лимит (RPD) этого ключа Google AI Studio. "
            "Добавьте 2-й бесплатный ключ через запятую в Настройках или переключитесь на Сервер NO ITMO."
        )
    if "more credits" in low or "fewer max_tokens" in low or "can only afford" in low:
        return "Временное ограничение лимита токенов на сервере. Повторите запрос или выделите область чертежа через Alt+S."
    if "context length" in low or "request entity too large" in low or status_code == 413:
        return "Изображение получилось слишком тяжёлым. Выделите нужную часть чертежа через Alt+S и повторите."
    if "high demand" in low or "overloaded" in low or status_code == 503:
        return (
            "Сервер Google Gemini временно перегружен (high demand). "
            "Нажмите F8 через пару секунд — или добавьте 2-й ключ через запятую в Настройках."
        )
    return err_txt or f"Ошибка модели (HTTP {status_code})."


def _split_api_keys(raw: str) -> list[str]:
    """Поддержка одного или нескольких API-ключей через запятую/точку с запятой/перенос строки."""
    parts = [p.strip() for p in re.split(r"[,;\s]+", str(raw or "").strip()) if p.strip()]
    seen: list[str] = []
    for p in parts:
        if p not in seen:
            seen.append(p)
    return seen


def _rotated_keys(raw: str) -> list[str]:
    global _DIRECT_KEY_RR
    keys = _split_api_keys(raw)
    if len(keys) <= 1:
        return keys
    with _CACHE_LOCK:
        start = _DIRECT_KEY_RR % len(keys)
        _DIRECT_KEY_RR += 1
    return keys[start:] + keys[:start]


def _sleep_cancelable(sec: float, cancel: threading.Event | None) -> bool:
    """Подождать sec секунд; вернуть True, если пользователь отменил запрос."""
    if sec <= 0:
        return bool(cancel and cancel.is_set())
    if cancel is not None:
        return bool(cancel.wait(sec))
    time.sleep(sec)
    return False


def verify_byok_access(cfg: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Проверить на сервере, что у ключа активирован бессрочный доступ «Свой API» (BYOK)."""
    server_url = str(cfg.get("server_url", "") or "").strip().rstrip("/")
    key = str(cfg.get("license_key", "") or "").strip().upper()
    if not server_url or not key:
        raise APIError(
            "Режим «Свой API-ключ» недоступен. Переключитесь на «Лицензионный ключ (Сервер)» в настройках (⚙)."
        )
    hwid = get_hwid()
    cache_key = (server_url, key, hwid)
    now = time.monotonic()
    if not force:
        with _CACHE_LOCK:
            cached = _BYOK_CACHE.get(cache_key)
            if cached and cached[0] and (now - cached[1]) < _BYOK_TTL_SEC and cached[2]:
                return cached[2]
    lic = activate_license(server_url, key)
    allowed = bool(lic.get("allow_byok", False))
    with _CACHE_LOCK:
        _BYOK_CACHE[cache_key] = (allowed, now, lic if allowed else None)
    if not allowed:
        err = APIError(
            "Ваш текущий ключ не включает режим «Свой API». Переключитесь на серверный режим в настройках (⚙)."
        )
        err.license_info = lic  # type: ignore[attr-defined]
        raise err
    return lic


def clear_byok_cache() -> None:
    with _CACHE_LOCK:
        _BYOK_CACHE.clear()


class APIError(Exception):
    """Понятная пользователю ошибка сети, лицензии или модели."""

    def __init__(self, message: str, *, status_code: int = 0):
        super().__init__(message)
        self.status_code = int(status_code or 0)


def warmup_connection(cfg: dict[str, Any]) -> None:
    """Асинхронно прогреть TCP/TLS-соединение к серверу или прямому API."""
    use_srv = cfg.get("connection_mode") == "server" or bool(cfg.get("use_rf_host", True))
    url = cfg.get("server_url", "") if use_srv else cfg.get("direct_base_url", "")
    parsed = urlparse(str(url).strip())
    host = (parsed.hostname or "").lower()
    if not parsed.scheme or not parsed.netloc or host in ("localhost", "127.0.0.1", "::1"):
        return
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    now = time.monotonic()
    with _CACHE_LOCK:
        if now - _WARMED.get(origin, 0.0) < 25.0:
            return
        _WARMED[origin] = now

    def _run() -> None:
        try:
            r = _SESSION.head(origin, timeout=(5, 5), allow_redirects=False)
            r.close()
        except Exception:
            pass

    threading.Thread(target=_run, name="v4-warmup", daemon=True).start()


def _iter_raw_chunks(resp: requests.Response) -> Iterator[bytes]:
    raw = resp.raw
    if getattr(raw, "chunked", False):
        yield from resp.iter_content(chunk_size=None, decode_unicode=False)
        return
    if not resp.headers.get("Content-Encoding") and hasattr(raw, "read1"):
        while True:
            chunk = raw.read1(4096)
            if not chunk:
                break
            yield chunk
        return
    yield from resp.iter_content(chunk_size=1, decode_unicode=False)


def _iter_sse(resp: requests.Response, cancel: threading.Event | None) -> Iterator[str]:
    data_lines: list[str] = []
    buf = bytearray()
    for chunk in _iter_raw_chunks(resp):
        if cancel is not None and cancel.is_set():
            return
        if not chunk:
            continue
        buf.extend(chunk)
        while True:
            nl = buf.find(b"\n")
            if nl < 0:
                break
            raw_line = bytes(buf[:nl])
            del buf[: nl + 1]
            if cancel is not None and cancel.is_set():
                return
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
            if line == "":
                if data_lines:
                    yield "\n".join(data_lines)
                    data_lines.clear()
                continue
            if line.startswith(":"):
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        yield "\n".join(data_lines)


def _extract_error(resp: requests.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            if isinstance(data.get("detail"), str):
                return data["detail"]
            err = data.get("error")
            if isinstance(err, dict) and err.get("message"):
                return str(err["message"])
            if isinstance(err, str):
                return err
    except ValueError:
        pass
    return resp.text.strip()[:300] or f"HTTP {resp.status_code}"


# ------------------------------------------------------------------ Server mode


def _amvera_fallback_url(url: str) -> str | None:
    """Зеркальный домен Amvera (.amvera.dev <-> .amvera.tech) на случай блокировки/сбоя DNS."""
    if ".amvera.dev" in url:
        return url.replace(".amvera.dev", ".amvera.tech", 1)
    if ".amvera.tech" in url:
        return url.replace(".amvera.tech", ".amvera.dev", 1)
    return None


def _request_with_fallback(method: str, url: str, **kwargs: Any) -> requests.Response:
    """Выполнить HTTP-запрос с однократным DNS/сетевым фолбэком между .amvera.dev и .amvera.tech."""
    try:
        return _SESSION.request(method, url, **kwargs)
    except requests.ConnectionError:
        alt = _amvera_fallback_url(url)
        if not alt:
            raise
        return _SESSION.request(method, alt, **kwargs)


def activate_license(server_url: str, license_key: str) -> dict[str, Any]:
    """Активировать ключ на сервере и получить инфо о тарифе/остатке запросов."""
    url = server_url.rstrip("/") + "/v1/auth/activate"
    payload = {
        "license_key": license_key.strip().upper(),
        "hwid": get_hwid(),
        "device_name": get_device_name(),
    }
    try:
        resp = _request_with_fallback("POST", url, json=payload, timeout=(10, 20))
    except requests.RequestException as exc:
        raise APIError(f"Не удалось подключиться к серверу: {exc}") from exc
    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp), status_code=resp.status_code)
        data = resp.json()
        return data.get("license") or data
    finally:
        resp.close()


def start_tg_login(server_url: str, username: str) -> dict[str, Any]:
    """Запросить вход по Telegram @username с подтверждением в @no_itmo_bot."""
    url = server_url.rstrip("/") + "/v1/auth/tg/start"
    payload = {
        "username": username.strip(),
        "hwid": get_hwid(),
        "device_name": get_device_name(),
    }
    try:
        resp = _request_with_fallback("POST", url, json=payload, timeout=(10, 15))
    except requests.RequestException as exc:
        raise APIError(f"Не удалось подключиться к серверу: {exc}") from exc
    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp))
        return resp.json()
    finally:
        resp.close()


def poll_tg_login(server_url: str, request_id: str) -> dict[str, Any]:
    """Проверить статус подтверждения входа через Telegram."""
    url = server_url.rstrip("/") + "/v1/auth/tg/poll"
    try:
        resp = _request_with_fallback(
            "GET",
            url,
            params={"request_id": request_id, "hwid": get_hwid()},
            timeout=(8, 12),
        )
    except requests.RequestException as exc:
        raise APIError(f"Нет связи с сервером: {exc}") from exc
    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp))
        return resp.json()
    finally:
        resp.close()


def fetch_profile(server_url: str, license_key: str, *, timeout: tuple[int, int] = (8, 12)) -> dict[str, Any]:
    url = server_url.rstrip("/") + "/v1/me"
    headers = {
        "Authorization": f"Bearer {license_key.strip().upper()}",
        "X-Device-HWID": get_hwid(),
    }
    try:
        resp = _request_with_fallback("GET", url, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        raise APIError(f"Нет связи с сервером: {exc}") from exc
    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp), status_code=resp.status_code)
        return resp.json().get("license") or {}
    finally:
        resp.close()


def _stream_server(
    cfg: dict[str, Any],
    jpeg: bytes,
    *,
    mode: str,
    subject: str,
    anchors_enabled: bool,
    with_explanations: bool,
    followup_question: str | None,
    previous_answer: str | None,
    audio_wav: bytes | None = None,
    audio_mime: str = "audio/wav",
    cancel: threading.Event | None,
) -> Iterator[tuple[str, Any]]:
    server_url = str(cfg.get("server_url", "")).rstrip("/")
    key = str(cfg.get("license_key", "")).strip().upper()
    if not key:
        raise APIError("Введите лицензионный ключ из Telegram-бота в настройках аккаунта.")
    url = f"{server_url}/v1/solve"
    headers = {
        "Authorization": f"Bearer {key}",
        "X-Device-HWID": get_hwid(),
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Accept-Encoding": "identity",
    }
    payload: dict[str, Any] = {
        "image_b64": base64.b64encode(jpeg).decode("ascii"),
        "mode": mode,
        "subject": subject,
        "anchors_enabled": anchors_enabled,
        "with_explanations": with_explanations,
        "followup_question": followup_question,
        "previous_answer": previous_answer,
    }
    if audio_wav:
        payload["audio_b64"] = base64.b64encode(audio_wav).decode("ascii")
        payload["audio_mime"] = audio_mime or "audio/wav"
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    timeout = (12, 150) if (audio_wav or subject == "drawing" or mode in ("pro", "ultra")) else REQUEST_TIMEOUT
    try:
        resp = _request_with_fallback("POST", url, headers=headers, data=body, stream=True, timeout=timeout)
    except requests.Timeout as exc:
        raise APIError("Сервер не ответил вовремя. Повторите попытку.") from exc
    except requests.RequestException as exc:
        raise APIError(f"Ошибка подключения к серверу: {exc}") from exc

    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp), status_code=resp.status_code)
        got_text = False
        for raw in _iter_sse(resp, cancel):
            if cancel is not None and cancel.is_set():
                return
            if raw.strip() == "[DONE]":
                break
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            ev_type = ev.get("type")
            if ev_type == "meta":
                yield ("meta", ev)
            elif ev_type == "delta":
                text = ev.get("text")
                if isinstance(text, str) and text:
                    got_text = True
                    yield ("delta", text)
            elif ev_type == "error":
                raw_msg = str(ev.get("message") or "Ошибка модели на сервере.")
                raise APIError(_localize_upstream_error(raw_msg))
        if cancel is not None and cancel.is_set():
            return
        if not got_text:
            raise APIError("Сервер завершил поток без текста ответа.")
    finally:
        resp.close()


# ------------------------------------------------------------------ Direct mode


def _stream_direct(
    cfg: dict[str, Any],
    jpeg: bytes,
    *,
    mode: str,
    subject: str,
    anchors_enabled: bool,
    with_explanations: bool,
    followup_question: str | None,
    previous_answer: str | None,
    audio_wav: bytes | None = None,
    audio_mime: str = "audio/wav",
    cancel: threading.Event | None,
) -> Iterator[tuple[str, Any]]:
    verify_byok_access(cfg)
    provider = cfg.get("direct_provider", "gemini")
    key = direct_api_key_for(cfg)
    if not key:
        raise APIError("Не задан API-ключ для прямого режима. Откройте настройки (⚙).")
    norm_mode = "fast" if mode == "balanced" else mode
    model = str(cfg.get(f"direct_model_{norm_mode}", "") or cfg.get("direct_model_fast", "")).strip()
    base = str(cfg.get("direct_base_url", "")).rstrip("/")

    has_audio = bool(audio_wav)
    # Для моделей с нативным reasoning (Gemini Helium / 3.x / 4.x) не дублируем scratchpad.
    native_reasoning = any(
        tag in model.lower()
        for tag in ("gemini-4", "gemini-3", "gemini-helium", "helium", "argon", "carbon", "deepseek-v4", "gpt-5")
    )
    use_scratchpad = (not native_reasoning) and (not followup_question) and (norm_mode != "fast")
    if followup_question:
        sys_prompt = build_followup_system_prompt(subject, has_audio=has_audio)
        user_prompt = build_followup_prompt(followup_question, previous_answer)
    else:
        sys_prompt = build_system_prompt(subject, use_scratchpad=use_scratchpad, has_audio=has_audio)
        user_prompt = build_user_prompt(
            mode=mode,
            anchors_enabled=anchors_enabled,
            with_explanations=with_explanations,
            use_scratchpad=use_scratchpad,
            has_audio=has_audio,
            subject=subject,
        )
    b64 = base64.b64encode(jpeg).decode("ascii")
    audio_b64 = base64.b64encode(audio_wav).decode("ascii") if audio_wav else None
    yield ("meta", {"model": model, "mode": mode, "has_audio": has_audio, "unlimited": True})

    server_url = str(cfg.get("server_url", "") or "").strip().rstrip("/")
    lic_key = str(cfg.get("license_key", "") or "").strip().upper()
    use_rf_host = bool(cfg.get("use_rf_host", True)) and bool(server_url)
    req_timeout = (12, 125) if has_audio else REQUEST_TIMEOUT

    if provider == "gemini":
        clean_primary = model[len("models/") :] if model.startswith("models/") else model
        # Только полноценные умные Flash/4 модели впереди (у них РАЗНЫЕ дневные квоты RPD в Google AI Studio);
        # Lite идёт строго последним резервом и только с thinkingLevel=HIGH, чтобы не терять точность!
        fallback_map: dict[str, list[str]] = {
            "fast": ["gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "pro": ["gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "ultra": ["gemini-4-carbon", "gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
        }
        candidates: list[str] = []
        for m_cand in [clean_primary, *fallback_map.get(norm_mode, fallback_map["fast"])]:
            cm = m_cand[len("models/") :] if m_cand.startswith("models/") else m_cand
            if cm and cm not in candidates:
                candidates.append(cm)

        api_keys = _rotated_keys(key)
        if not api_keys:
            raise APIError("Не задан API-ключ Google Gemini. Откройте настройки (⚙).")

        user_parts: list[dict[str, Any]] = [
            {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
        ]
        if audio_b64:
            user_parts.append({"inlineData": {"mimeType": audio_mime or "audio/wav", "data": audio_b64}})
        user_parts.append({"text": user_prompt})
        gem_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if use_rf_host:
            gem_headers["X-License-Key"] = lic_key
            gem_headers["X-Device-HWID"] = get_hwid()

        last_err = ""
        last_code = 0
        rpm_waited = False
        # Сортируем кандидатов: сначала те, где есть хотя бы один ключ НЕ в кулдауне RPD (0 потерянных секунд!)
        ready_cands = [m for m in candidates if any(not _in_model_cooldown(k, m) for k in api_keys)]
        cooled_cands = [m for m in candidates if m not in ready_cands]
        ordered_candidates = ready_cands + cooled_cands

        # 503 high demand -> мягкий retry до 3 раз (не жжёт квоту);
        # 429 quota/RPD -> МГНОВЕННО (0 повторных ударов!) помечаем (key, model) в кулдаун и переходим дальше;
        # 429 RPM -> ротация на другой ключ или 1 мягкая пауза 4с, НЕ бомбим 9 запросов в минуту!
        demand_delays = (0.8, 1.8)
        for idx_c, cand_model in enumerate(ordered_candidates):
            if cancel and cancel.is_set():
                return
            if use_rf_host:
                url = f"{server_url}/byok/gemini/v1beta/models/{cand_model}:streamGenerateContent"
            else:
                url = f"{base}/models/{cand_model}:streamGenerateContent"
            gen_cfg: dict[str, Any] = {"temperature": 0.1}
            cm_low = cand_model.lower()
            if any(
                g in cm_low
                for g in ("gemini-3", "gemini-4", "gemini-helium", "helium", "argon", "carbon", "neon")
            ):
                # HD-vision обязателен для мелких индексов, формул, чертежей и OpenEdu-таблиц!
                gen_cfg["mediaResolution"] = "MEDIA_RESOLUTION_HIGH"
                # Fast = MEDIUM (высокая точность без 2/10), Pro = HIGH, Lite = ВСЕГДА HIGH!
                if "lite" in cm_low:
                    lvl = "HIGH"
                else:
                    lvl = {"fast": "MEDIUM", "pro": "HIGH", "ultra": "MEDIUM"}.get(norm_mode, "MEDIUM")
                gen_cfg["thinkingConfig"] = {"thinkingLevel": lvl}
            elif norm_mode == "fast":
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 1024}
            else:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 2048}

            payload = {
                "systemInstruction": {"parts": [{"text": sys_prompt}]},
                "contents": [{"role": "user", "parts": user_parts}],
                "generationConfig": gen_cfg,
            }
            payload_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

            # Ключи, готовые для этой модели (не в RPD-кулдауне и не в RPM-кулдауне)
            fresh_keys = [k for k in api_keys if not _in_model_cooldown(k, cand_model) and not _in_rpm_cooldown(k)]
            if not fresh_keys:
                fresh_keys = [k for k in api_keys if not _in_model_cooldown(k, cand_model)]
            if not fresh_keys and idx_c < len(ready_cands):
                continue
            key_queue = fresh_keys if fresh_keys else list(api_keys[:1])

            stop_all_rpm = False
            for k_idx, cur_key in enumerate(key_queue):
                if cancel and cancel.is_set():
                    return
                max_demand_tries = 3 if cand_model == clean_primary else 2
                for d_try in range(max_demand_tries):
                    if cancel and cancel.is_set():
                        return
                    try:
                        resp = _SESSION.post(
                            url,
                            params={"alt": "sse", "key": cur_key},
                            headers=gem_headers,
                            data=payload_bytes,
                            stream=True,
                            timeout=req_timeout,
                        )
                    except requests.RequestException as exc:
                        last_err = f"Сбой сети ({cand_model}): {exc}"
                        if (d_try + 1) < max_demand_tries:
                            if _sleep_cancelable(demand_delays[min(d_try, len(demand_delays) - 1)], cancel):
                                return
                            continue
                        break

                    got = False
                    action = "done"  # "done" | "retry_demand" | "next_key" | "next_model" | "rpm_stop"
                    try:
                        if resp.status_code >= 400:
                            err_txt = _extract_error(resp)
                            last_err, last_code = err_txt, resp.status_code
                            low_err = err_txt.lower()
                            if _is_rpm_error(low_err):
                                _mark_rpm_cooldown(cur_key, 22.0)
                                if (k_idx + 1) < len(key_queue):
                                    action = "next_key"
                                elif not rpm_waited:
                                    rpm_waited = True
                                    if _sleep_cancelable(4.0, cancel):
                                        return
                                    action = "retry_demand"
                                else:
                                    action = "rpm_stop"
                            elif _is_quota_error(resp.status_code, low_err):
                                # Дневной/модельный лимит исчерпан — сразу в кулдаун на 5 мин, БЕЗ 5× ретраев!
                                _mark_model_cooldown(cur_key, cand_model, 300.0)
                                action = "next_key" if (k_idx + 1) < len(key_queue) else "next_model"
                            elif resp.status_code == 404:
                                _mark_model_cooldown(cur_key, cand_model, 600.0)
                                action = "next_model"
                            elif _is_high_demand_error(resp.status_code, low_err):
                                if (d_try + 1) < max_demand_tries:
                                    action = "retry_demand"
                                elif (k_idx + 1) < len(key_queue):
                                    action = "next_key"
                                else:
                                    action = "next_model"
                            elif resp.status_code in (401, 403) and (k_idx + 1) < len(key_queue):
                                action = "next_key"
                            else:
                                raise APIError(_localize_upstream_error(err_txt, resp.status_code), status_code=resp.status_code)
                        else:
                            if cand_model != clean_primary:
                                yield (
                                    "meta",
                                    {
                                        "model": cand_model,
                                        "mode": mode,
                                        "has_audio": has_audio,
                                        "unlimited": True,
                                        "fallback_from": clean_primary,
                                    },
                                )
                            for raw in _iter_sse(resp, cancel):
                                if cancel and cancel.is_set():
                                    return
                                if raw.strip() == "[DONE]":
                                    break
                                try:
                                    parsed = json.loads(raw)
                                except ValueError:
                                    continue
                                if isinstance(parsed, dict) and parsed.get("error"):
                                    err_obj = parsed["error"]
                                    err_m = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
                                    last_err = err_m
                                    low_m = err_m.lower()
                                    if not got:
                                        if _is_rpm_error(low_m):
                                            _mark_rpm_cooldown(cur_key, 22.0)
                                            action = "next_key" if (k_idx + 1) < len(key_queue) else "rpm_stop"
                                            break
                                        if _is_quota_error(429 if "quota" in low_m else 0, low_m):
                                            _mark_model_cooldown(cur_key, cand_model, 300.0)
                                            action = "next_key" if (k_idx + 1) < len(key_queue) else "next_model"
                                            break
                                        if (d_try + 1) < max_demand_tries:
                                            action = "retry_demand"
                                            break
                                        action = "next_model"
                                        break
                                    raise APIError(_localize_upstream_error(err_m))
                                for cand in parsed.get("candidates") or []:
                                    for part in (cand.get("content") or {}).get("parts") or []:
                                        if part.get("thought"):
                                            continue
                                        txt = part.get("text")
                                        if isinstance(txt, str) and txt:
                                            got = True
                                            yield ("delta", txt)
                            if got or (cancel and cancel.is_set()):
                                return
                            if action == "done":
                                last_err = f"Модель {cand_model} вернула пустой ответ."
                                action = "retry_demand" if (d_try + 1) < max_demand_tries else "next_model"
                    finally:
                        resp.close()

                    if action == "retry_demand":
                        delay = demand_delays[min(d_try, len(demand_delays) - 1)]
                        if _sleep_cancelable(delay, cancel):
                            return
                        continue
                    if action == "next_key":
                        if use_rf_host and _sleep_cancelable(0.2, cancel):
                            return
                        break
                    if action == "rpm_stop":
                        stop_all_rpm = True
                        break
                    if action == "next_model":
                        break
                if stop_all_rpm or action == "next_model":
                    break
            if stop_all_rpm:
                break

        raise APIError(_localize_upstream_error(last_err, last_code), status_code=last_code)

    if provider == "anthropic":
        api_keys = _rotated_keys(key)
        if not api_keys:
            raise APIError("Не задан API-ключ Anthropic Claude. Откройте настройки (⚙).")
        ant_url = base if base.endswith("/messages") else f"{base}/messages"
        ant_content: list[dict[str, Any]] = [
            {
                "type": "image",
                "source": {"type": "base64", "media_type": "image/jpeg", "data": b64},
            },
            {"type": "text", "text": user_prompt},
        ]
        ant_payload: dict[str, Any] = {
            "model": model,
            "max_tokens": 4096,
            "temperature": 0.1,
            "stream": True,
            "system": sys_prompt,
            "messages": [{"role": "user", "content": ant_content}],
        }
        ant_body = json.dumps(ant_payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        last_err = ""
        last_code = 0
        for idx_k, cur_key in enumerate(api_keys):
            if cancel and cancel.is_set():
                return
            ant_headers = {
                "x-api-key": cur_key,
                "anthropic-version": "2023-06-01",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            }
            try:
                resp = _SESSION.post(ant_url, headers=ant_headers, data=ant_body, stream=True, timeout=req_timeout)
            except requests.RequestException as exc:
                last_err = f"Сбой сети Anthropic ({model}): {exc}"
                if idx_k + 1 < len(api_keys):
                    continue
                raise APIError(last_err) from exc
            try:
                if resp.status_code >= 400:
                    err_txt = _extract_error(resp)
                    last_err, last_code = err_txt, resp.status_code
                    if resp.status_code in (429, 500, 502, 503, 529) and idx_k + 1 < len(api_keys):
                        continue
                    raise APIError(err_txt, status_code=resp.status_code)
                got = False
                for raw in _iter_sse(resp, cancel):
                    if cancel and cancel.is_set():
                        return
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    ev_t = parsed.get("type")
                    if ev_t == "content_block_delta":
                        delta = parsed.get("delta") or {}
                        if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                            got = True
                            yield ("delta", delta["text"])
                    elif ev_t == "error":
                        e_obj = parsed.get("error") or {}
                        raise APIError(str(e_obj.get("message") if isinstance(e_obj, dict) else e_obj))
                if got or (cancel and cancel.is_set()):
                    return
                last_err = "Anthropic Claude вернул пустой ответ."
            finally:
                resp.close()
        raise APIError(last_err or "Не удалось получить ответ от Anthropic Claude.", status_code=last_code)

    # OpenRouter / OpenAI-compatible
    via_rf = False
    if use_rf_host and (provider == "openrouter" or "openrouter.ai" in base.lower()):
        url = f"{server_url}/byok/openrouter/v1/chat/completions"
        via_rf = True
    elif use_rf_host and (provider == "openai" and "api.openai.com" in base.lower()):
        url = f"{server_url}/byok/openai/v1/chat/completions"
        via_rf = True
    else:
        url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
    api_keys = _rotated_keys(key)
    if not api_keys:
        raise APIError("Не задан API-ключ для прямого режима. Откройте настройки (⚙).")

    user_content: list[dict[str, Any]] = [
        {"type": "text", "text": user_prompt},
        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
    ]
    if audio_b64:
        fmt = "mp3" if ("mp3" in audio_mime or "mpeg" in audio_mime) else "wav"
        user_content.append({"type": "input_audio", "input_audio": {"data": audio_b64, "format": fmt}})
    payload = {
        "model": model,
        "stream": True,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    effort = {"fast": "medium", "pro": "high", "ultra": "medium"}.get(norm_mode, "medium")
    if provider == "openrouter" and native_reasoning:
        payload["reasoning"] = {"effort": effort, "exclude": True}
    elif native_reasoning:
        payload["reasoning_effort"] = effort
    body_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    retry_delays = (0.6, 1.3, 2.2)
    max_attempts = max(4, len(api_keys) + 1)
    last_err = ""
    last_code = 0
    for attempt in range(max_attempts):
        if cancel and cancel.is_set():
            return
        cur_key = api_keys[attempt % len(api_keys)]
        has_next_key = (attempt + 1) < len(api_keys)
        has_next_attempt = (attempt + 1) < max_attempts
        headers = {
            "Authorization": f"Bearer {cur_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if via_rf:
            headers["X-License-Key"] = lic_key
            headers["X-Device-HWID"] = get_hwid()
            headers["X-User-API-Key"] = cur_key
        if provider == "openrouter":
            headers["HTTP-Referer"] = "https://no-itmo.app"
            headers["X-Title"] = "NO ITMO"
        try:
            resp = _SESSION.post(
                url,
                headers=headers,
                data=body_bytes,
                stream=True,
                timeout=req_timeout,
            )
        except requests.RequestException as exc:
            last_err = f"Сбой сети ({model}): {exc}"
            if has_next_attempt:
                delay = (0.2 if via_rf else 0.0) if has_next_key else retry_delays[min(attempt, len(retry_delays) - 1)]
                if _sleep_cancelable(delay, cancel):
                    return
                continue
            raise APIError(last_err) from exc

        should_retry = False
        try:
            if resp.status_code >= 400:
                err_txt = _extract_error(resp)
                last_err, last_code = err_txt, resp.status_code
                low_err = err_txt.lower()
                is_transient = (
                    resp.status_code in (429, 500, 502, 503, 504)
                    or "high demand" in low_err
                    or "overloaded" in low_err
                    or "temporarily" in low_err
                    or "unavailable" in low_err
                )
                if is_transient and has_next_attempt:
                    should_retry = True
                else:
                    raise APIError(err_txt, status_code=resp.status_code)
            else:
                got = False
                for raw in _iter_sse(resp, cancel):
                    if cancel and cancel.is_set():
                        return
                    if raw.strip() == "[DONE]":
                        break
                    try:
                        parsed = json.loads(raw)
                    except ValueError:
                        continue
                    if parsed.get("error"):
                        err_obj = parsed["error"]
                        err_m = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj)
                        last_err = err_m
                        if not got and has_next_attempt:
                            should_retry = True
                            break
                        raise APIError(err_m)
                    for ch in parsed.get("choices") or []:
                        delta = (ch.get("delta") or {}).get("content")
                        if isinstance(delta, str) and delta:
                            got = True
                            yield ("delta", delta)
                if got or (cancel and cancel.is_set()):
                    return
                if not should_retry:
                    last_err = "Модель вернула пустой ответ."
                    if has_next_attempt:
                        should_retry = True
                    else:
                        raise APIError(last_err)
        finally:
            resp.close()

        if should_retry:
            delay = (0.2 if via_rf else 0.0) if has_next_key else retry_delays[min(attempt, len(retry_delays) - 1)]
            if _sleep_cancelable(delay, cancel):
                return
            continue
    raise APIError(last_err or "Не удалось получить ответ от модели.", status_code=last_code)


def stream_solve(
    cfg: dict[str, Any],
    jpeg: bytes,
    *,
    mode: str = "fast",
    subject: str = "auto",
    anchors_enabled: bool = True,
    with_explanations: bool = True,
    followup_question: str | None = None,
    previous_answer: str | None = None,
    audio_wav: bytes | None = None,
    audio_mime: str = "audio/wav",
    cancel: threading.Event | None = None,
) -> Iterator[tuple[str, Any]]:
    """Единый потоковый интерфейс: ('meta', {...}) и ('delta', text)."""
    if cfg.get("connection_mode", "server") == "server":
        yield from _stream_server(
            cfg,
            jpeg,
            mode=mode,
            subject=subject,
            anchors_enabled=anchors_enabled,
            with_explanations=with_explanations,
            followup_question=followup_question,
            previous_answer=previous_answer,
            audio_wav=audio_wav,
            audio_mime=audio_mime,
            cancel=cancel,
        )
        return
    try:
        yield from _stream_direct(
            cfg,
            jpeg,
            mode=mode,
            subject=subject,
            anchors_enabled=anchors_enabled,
            with_explanations=with_explanations,
            followup_question=followup_question,
            previous_answer=previous_answer,
            audio_wav=audio_wav,
            audio_mime=audio_mime,
            cancel=cancel,
        )
    except APIError as exc:
        lic = getattr(exc, "license_info", None)
        # Если доступ «Свой API» был отозван, но на ключе есть активные серверные решения —
        # автоматически и бесшовно переключаем клиента на серверный режим вместо ошибки!
        if isinstance(lic, dict) and not bool(lic.get("allow_byok", False)) and not bool(lic.get("expired", False)):
            has_srv = (
                int(lic.get("credits_left", 0) or 0) > 0
                or int(lic.get("pro_credits_left", 0) or 0) > 0
                or int(lic.get("ultra_credits_left", 0) or 0) > 0
            )
            if has_srv:
                cfg["connection_mode"] = "server"
                cfg["byok_verified"] = False
                yield ("meta", {"fallback_to_server": True, "license": lic})
                yield from _stream_server(
                    cfg,
                    jpeg,
                    mode=mode,
                    subject=subject,
                    anchors_enabled=anchors_enabled,
                    with_explanations=with_explanations,
                    followup_question=followup_question,
                    previous_answer=previous_answer,
                    audio_wav=audio_wav,
                    audio_mime=audio_mime,
                    cancel=cancel,
                )
                return
        raise
