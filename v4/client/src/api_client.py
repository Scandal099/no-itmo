"""Сетевой клиент v4: поддержка прокси-сервера StudyLens (лицензия+HWID) и прямых API (OpenRouter/Gemini/OpenAI/Claude)."""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

import requests

from .config import direct_api_key_for
from .hwid import get_device_name, get_hwid
from .prompts import build_followup_prompt, build_system_prompt, build_user_prompt

REQUEST_TIMEOUT = (12, 90)

_SESSION = requests.Session()
_ADAPTER = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=16)
_SESSION.mount("https://", _ADAPTER)
_SESSION.mount("http://", _ADAPTER)

_CACHE_LOCK = threading.Lock()
_WARMED: dict[str, float] = {}
_BYOK_CACHE: dict[tuple[str, str, str], tuple[bool, float, dict[str, Any] | None]] = {}
_BYOK_TTL_SEC = 900.0


def verify_byok_access(cfg: dict[str, Any], *, force: bool = False) -> dict[str, Any]:
    """Проверить на сервере, что у ключа активирован бессрочный доступ «Свой API» (BYOK)."""
    server_url = str(cfg.get("server_url", "") or "").strip().rstrip("/")
    key = str(cfg.get("license_key", "") or "").strip().upper()
    if not server_url or not key:
        raise APIError(
            "Режим «Свой API-ключ» требует лицензию «Свой API · Навсегда» (2500 ₽). "
            "Активируйте ключ на вкладке «Лицензионный ключ»."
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
        raise APIError(
            "Ваш текущий ключ не включает режим «Свой API». "
            "Откройте доступ навсегда (2500 ₽ + гайд бесплатного Gemini) в Telegram-боте."
        )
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


def activate_license(server_url: str, license_key: str) -> dict[str, Any]:
    """Активировать ключ на сервере и получить инфо о тарифе/остатке запросов."""
    url = server_url.rstrip("/") + "/v1/auth/activate"
    payload = {
        "license_key": license_key.strip().upper(),
        "hwid": get_hwid(),
        "device_name": get_device_name(),
    }
    try:
        resp = _SESSION.post(url, json=payload, timeout=(10, 20))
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
        resp = _SESSION.post(url, json=payload, timeout=(10, 15))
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
        resp = _SESSION.get(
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
        resp = _SESSION.get(url, headers=headers, timeout=timeout)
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
    timeout = (12, 125) if audio_wav else REQUEST_TIMEOUT
    try:
        resp = _SESSION.post(url, headers=headers, data=body, stream=True, timeout=timeout)
    except requests.Timeout as exc:
        raise APIError("Сервер не ответил вовремя. Повторите попытку.") from exc
    except requests.RequestException as exc:
        raise APIError(f"Ошибка подключения к серверу: {exc}") from exc

    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp))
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
                raise APIError(str(ev.get("message") or "Ошибка модели на сервере."))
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
    sys_prompt = build_system_prompt(subject, use_scratchpad=use_scratchpad, has_audio=has_audio)
    user_prompt = (
        build_followup_prompt(followup_question, previous_answer)
        if followup_question
        else build_user_prompt(
            mode=mode,
            anchors_enabled=anchors_enabled,
            with_explanations=with_explanations,
            use_scratchpad=use_scratchpad,
            has_audio=has_audio,
            subject=subject,
        )
    )
    b64 = base64.b64encode(jpeg).decode("ascii")
    audio_b64 = base64.b64encode(audio_wav).decode("ascii") if audio_wav else None
    yield ("meta", {"model": model, "mode": mode, "has_audio": has_audio})

    server_url = str(cfg.get("server_url", "") or "").strip().rstrip("/")
    lic_key = str(cfg.get("license_key", "") or "").strip().upper()
    use_rf_host = bool(cfg.get("use_rf_host", True)) and bool(server_url)
    req_timeout = (12, 125) if has_audio else REQUEST_TIMEOUT

    if provider == "gemini":
        clean_model = model[len("models/") :] if model.startswith("models/") else model
        if use_rf_host:
            url = f"{server_url}/byok/gemini/v1beta/models/{clean_model}:streamGenerateContent"
        else:
            url = f"{base}/models/{clean_model}:streamGenerateContent"
        gen_cfg: dict[str, Any] = {"temperature": 0.1}
        if any(g in clean_model.lower() for g in ("gemini-3", "gemini-4", "gemini-helium", "helium", "argon", "carbon", "neon")):
            lvl = {"fast": "LOW", "pro": "HIGH", "ultra": "MEDIUM"}.get(norm_mode, "LOW")
            gen_cfg["thinkingConfig"] = {"thinkingLevel": lvl}
        elif norm_mode == "fast":
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 512}
        elif norm_mode == "ultra":
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 1536}
        else:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 2048}
        user_parts: list[dict[str, Any]] = [
            {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
        ]
        if audio_b64:
            user_parts.append({"inlineData": {"mimeType": audio_mime or "audio/wav", "data": audio_b64}})
        user_parts.append({"text": user_prompt})
        payload = {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": user_parts,
                }
            ],
            "generationConfig": gen_cfg,
        }
        gem_headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if use_rf_host:
            gem_headers["X-License-Key"] = lic_key
            gem_headers["X-Device-HWID"] = get_hwid()
        resp = _SESSION.post(
            url,
            params={"alt": "sse", "key": key},
            headers=gem_headers,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            stream=True,
            timeout=req_timeout,
        )
        try:
            if resp.status_code >= 400:
                raise APIError(_extract_error(resp))
            got = False
            for raw in _iter_sse(resp, cancel):
                if cancel and cancel.is_set():
                    return
                if raw.strip() == "[DONE]":
                    break
                parsed = json.loads(raw)
                for cand in parsed.get("candidates") or []:
                    for part in (cand.get("content") or {}).get("parts") or []:
                        if part.get("thought"):
                            continue
                        txt = part.get("text")
                        if isinstance(txt, str) and txt:
                            got = True
                            yield ("delta", txt)
            if not got and not (cancel and cancel.is_set()):
                raise APIError("Gemini вернул пустой ответ.")
        finally:
            resp.close()
        return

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
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Accept-Encoding": "identity",
    }
    if via_rf:
        headers["X-License-Key"] = lic_key
        headers["X-Device-HWID"] = get_hwid()
        headers["X-User-API-Key"] = key
    if provider == "openrouter":
        headers["HTTP-Referer"] = "https://no-itmo.app"
        headers["X-Title"] = "NO ITMO"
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
    effort = {"fast": "low", "pro": "high", "ultra": "medium"}.get(norm_mode, "low")
    if provider == "openrouter" and native_reasoning:
        payload["reasoning"] = {"effort": effort, "exclude": True}
    elif native_reasoning:
        payload["reasoning_effort"] = effort

    resp = _SESSION.post(
        url,
        headers=headers,
        data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
        stream=True,
        timeout=req_timeout,
    )
    try:
        if resp.status_code >= 400:
            raise APIError(_extract_error(resp))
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
                raise APIError(str(parsed["error"]))
            for ch in parsed.get("choices") or []:
                delta = (ch.get("delta") or {}).get("content")
                if isinstance(delta, str) and delta:
                    got = True
                    yield ("delta", delta)
        if not got and not (cancel and cancel.is_set()):
            raise APIError("Модель вернула пустой ответ.")
    finally:
        resp.close()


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
        return _stream_server(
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
    return _stream_direct(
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
