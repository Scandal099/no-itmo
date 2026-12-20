"""Клиенты vision-моделей: Google Gemini, OpenAI-совместимый API и Anthropic Claude.

Все клиенты поддерживают потоковый ответ (SSE) без лишней буферизации, прогрев
TLS-соединения, кэширование ограничений моделей и отмену через threading.Event.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

import requests

from .config import PROVIDERS, api_key_for

REQUEST_TIMEOUT = (12, 90)  # (connect, read) — read-таймаут на один сетевой чанк
# С запасом на adaptive thinking у новых моделей Claude (thinking-токены входят в max_tokens).
MAX_TOKENS_ANTHROPIC = 8192

# Одна общая HTTP-сессия на процесс: urllib3 PoolManager потокобезопасен,
# keep-alive переиспользует TCP/TLS-соединение без повторного рукопожатия.
_SESSION = requests.Session()
_ADAPTER = requests.adapters.HTTPAdapter(pool_connections=10, pool_maxsize=16)
_SESSION.mount("https://", _ADAPTER)
_SESSION.mount("http://", _ADAPTER)

_CACHE_LOCK = threading.Lock()
_NO_THINKING_CONFIG: set[tuple[str, str]] = set()
_NO_OPENAI_TEMP: set[tuple[str, str]] = set()
_NO_OPENAI_REASONING: set[tuple[str, str]] = set()
_WARMED_ORIGINS: dict[str, float] = {}
_WARMUP_TTL = 25.0


class AIError(Exception):
    """Понятная пользователю ошибка обращения к нейросети."""


def warmup_connection(cfg: dict[str, Any]) -> None:
    """Асинхронно прогреть DNS + TCP/TLS-соединение к API до первого запроса F8."""
    base_url = str(cfg.get("base_url", "") or "").strip()
    if not base_url:
        return
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    if not parsed.scheme or not parsed.netloc or host in ("localhost", "127.0.0.1", "::1"):
        return
    origin = f"{parsed.scheme}://{parsed.netloc}/"
    now = time.monotonic()
    with _CACHE_LOCK:
        last = _WARMED_ORIGINS.get(origin, 0.0)
        if now - last < _WARMUP_TTL:
            return
        _WARMED_ORIGINS[origin] = now

    def _probe() -> None:
        try:
            resp = _SESSION.head(origin, timeout=(5, 5), allow_redirects=False)
            resp.close()
        except Exception:
            pass

    threading.Thread(target=_probe, name="api-warmup", daemon=True).start()


def _sanitize(text: str, key: str) -> str:
    if key and len(key) >= 6:
        text = text.replace(key, "***")
    return text


def _error_from_payload(payload: Any) -> str:
    if isinstance(payload, dict):
        err = payload.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("detail") or err.get("code")
            if msg:
                return str(msg)
        elif isinstance(err, str) and err:
            return err
        for key in ("message", "detail", "msg"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, list) and value:
                first = value[0]
                if isinstance(first, dict) and first.get("msg"):
                    return str(first["msg"])
                return str(first)
    if isinstance(payload, list) and payload:
        return _error_from_payload(payload[0])
    return ""


def _http_error_message(resp: requests.Response, key: str) -> str:
    detail = ""
    try:
        payload = resp.json()
        detail = _error_from_payload(payload)
    except ValueError:
        detail = resp.text.strip()[:600]
    detail = _sanitize(detail, key) or resp.reason or "нет подробностей"
    hints = {
        400: "Некорректный запрос",
        401: "Неверный API-ключ",
        403: "Доступ запрещён (проверьте ключ и права)",
        404: "Модель или адрес API не найдены",
        413: "Слишком большой запрос (уменьшите размер снимка)",
        429: "Слишком много запросов или закончилась квота",
        500: "Ошибка на стороне сервиса",
        502: "Плохой шлюз",
        503: "Сервис перегружен",
        504: "Сервис не ответил вовремя",
    }
    prefix = hints.get(resp.status_code, "Ошибка API")
    return f"{prefix} (HTTP {resp.status_code}): {detail}"


def _post(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    key: str,
    params: dict[str, str] | None = None,
) -> requests.Response:
    # Accept-Encoding: identity не даёт прокси буферизовать SSE-токены внутри gzip-блоков.
    req_headers = {"Content-Type": "application/json", "Accept-Encoding": "identity", **headers}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    try:
        return _SESSION.post(
            url,
            headers=req_headers,
            data=body,
            params=params,
            stream=True,
            timeout=REQUEST_TIMEOUT,
        )
    except requests.Timeout as exc:
        raise AIError("Сервис не ответил вовремя. Проверьте интернет и повторите попытку.") from exc
    except requests.RequestException as exc:
        raise AIError(f"Не удалось подключиться к API: {_sanitize(str(exc), key)}") from exc


def _iter_raw_chunks(resp: requests.Response) -> Iterator[bytes]:
    """Читать пришедшие байты сокета сразу (без ожидания 512 Б и без блокировки до EOF)."""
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


def _iter_sse(resp: requests.Response, cancel_event: threading.Event | None) -> Iterator[str]:
    """Выдавать SSE-события мгновенно по приходу пакетов (без задержек буферизации)."""
    data_lines: list[str] = []
    buf = bytearray()
    for chunk in _iter_raw_chunks(resp):
        if cancel_event is not None and cancel_event.is_set():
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
            if cancel_event is not None and cancel_event.is_set():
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
    if buf:
        line = bytes(buf).decode("utf-8", errors="replace").rstrip("\r")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
    if data_lines:
        yield "\n".join(data_lines)


def _parse_json_event(data: str, key: str) -> dict[str, Any]:
    try:
        payload = json.loads(data)
    except ValueError as exc:
        raise AIError(f"Некорректный ответ сервера (не JSON): {_sanitize(data[:160], key)}") from exc
    if not isinstance(payload, dict):
        raise AIError("Некорректный формат ответа сервера.")
    return payload


def _is_sse_response(resp: requests.Response) -> bool:
    ctype = (resp.headers.get("Content-Type") or "").lower()
    return "text/event-stream" in ctype


def _extract_text(value: Any) -> str:
    """Достать текст из content, который бывает строкой или списком частей."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts: list[str] = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


# --------------------------------------------------------------------------- Gemini


def _gemini_generate_config(cfg: dict[str, Any], *, allow_thinking: bool = True) -> dict[str, Any]:
    config: dict[str, Any] = {"temperature": 0.1}
    if allow_thinking:
        budget = cfg.get("gemini_thinking_budget")
        try:
            budget_value = int(budget)
        except (TypeError, ValueError):
            budget_value = -1
        if budget_value >= 0:
            # Отключение/ограничение «размышлений» заметно ускоряет первый токен.
            config["thinkingConfig"] = {"thinkingBudget": budget_value}
    return config


def _stream_gemini(
    cfg: dict[str, Any], jpeg: bytes, prompt: str, key: str, cancel_event: threading.Event | None
) -> Iterator[str]:
    base = cfg["base_url"].rstrip("/")
    model = cfg["model"].strip()
    if model.startswith("models/"):
        model = model[len("models/") :]
    cache_key = (base, model)
    with _CACHE_LOCK:
        allow_thinking = cache_key not in _NO_THINKING_CONFIG

    url = f"{base}/models/{model}:streamGenerateContent"
    params = {"alt": "sse", "key": key}
    payload = {
        "systemInstruction": {"parts": [{"text": cfg["system_prompt"]}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
                    {"text": prompt},
                ],
            }
        ],
        "generationConfig": _gemini_generate_config(cfg, allow_thinking=allow_thinking),
    }
    resp = _post(url, {"Accept": "text/event-stream"}, payload, key, params=params)
    if resp.status_code == 400 and "thinkingConfig" in payload.get("generationConfig", {}):
        # Не все модели/прокси принимают thinkingConfig. Если ошибка явно про него —
        # запоминаем это для пары (base, model) и повторяем запрос без параметра.
        try:
            detail = resp.text.lower()
        except Exception:
            detail = ""
        if any(word in detail for word in ("think", "thinkingconfig", "thinkingbudget", "thinking budget")):
            resp.close()
            with _CACHE_LOCK:
                _NO_THINKING_CONFIG.add(cache_key)
            payload["generationConfig"].pop("thinkingConfig", None)
            resp = _post(url, {"Accept": "text/event-stream"}, payload, key, params=params)

    try:
        if resp.status_code >= 400:
            raise AIError(_http_error_message(resp, key))

        got_text = False
        finish_reason = ""
        block_reason = ""

        def consume_event(raw: str) -> Iterator[str]:
            nonlocal got_text, finish_reason, block_reason
            parsed = _parse_json_event(raw, key)
            if "error" in parsed:
                raise AIError(f"Gemini: {_sanitize(_error_from_payload(parsed), key)}")
            feedback = parsed.get("promptFeedback") or {}
            if feedback.get("blockReason"):
                block_reason = str(feedback["blockReason"])
            for candidate in parsed.get("candidates") or []:
                if candidate.get("finishReason"):
                    finish_reason = str(candidate["finishReason"])
                content = candidate.get("content") or {}
                for part in content.get("parts") or []:
                    if part.get("thought"):
                        continue
                    text = part.get("text")
                    if isinstance(text, str) and text:
                        got_text = True
                        yield text

        if _is_sse_response(resp):
            for raw in _iter_sse(resp, cancel_event):
                if cancel_event is not None and cancel_event.is_set():
                    return
                if raw.strip() == "[DONE]":
                    break
                yield from consume_event(raw)
        else:
            # Прокси или сервер проигнорировал stream и вернул один JSON.
            try:
                parsed = resp.json()
            except ValueError as exc:
                raise AIError("Gemini вернул ответ в неизвестном формате.") from exc
            if isinstance(parsed, dict) and "error" in parsed:
                raise AIError(f"Gemini: {_sanitize(_error_from_payload(parsed), key)}")
            items = parsed if isinstance(parsed, list) else [parsed]
            for item in items:
                if isinstance(item, dict):
                    yield from consume_event(json.dumps(item, ensure_ascii=False))

        if cancel_event is not None and cancel_event.is_set():
            return
        if not got_text:
            reason = block_reason or finish_reason or "нет текста в ответе"
            raise AIError(
                f"Gemini вернул пустой ответ ({_sanitize(reason, key)}). "
                "Проверьте, что модель поддерживает изображения, или повторите попытку."
            )
    finally:
        resp.close()


# --------------------------------------------------------------------------- OpenAI-compatible


def _openai_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _openai_delta_text(choice: dict[str, Any]) -> str:
    delta = choice.get("delta") or {}
    text = _extract_text(delta.get("content"))
    if not text:
        message = choice.get("message") or {}
        text = _extract_text(message.get("content"))
    if not text and isinstance(choice.get("text"), str):
        text = choice["text"]
    return text


def _stream_openai(
    cfg: dict[str, Any], jpeg: bytes, prompt: str, key: str, cancel_event: threading.Event | None
) -> Iterator[str]:
    url = _openai_url(cfg["base_url"])
    model = cfg["model"].strip()
    cache_key = (url, model)
    with _CACHE_LOCK:
        allow_temp = cache_key not in _NO_OPENAI_TEMP
        allow_reasoning = cache_key not in _NO_OPENAI_REASONING

    headers = {
        "Authorization": f"Bearer {key}",
        "Accept": "text/event-stream",
    }
    data_url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode("ascii")
    payload: dict[str, Any] = {
        "model": model,
        "stream": True,
        "messages": [
            {"role": "system", "content": cfg["system_prompt"]},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ],
    }
    effort = str(cfg.get("openai_reasoning_effort", "") or "").strip()
    if effort and allow_reasoning:
        payload["reasoning_effort"] = effort
    elif allow_temp:
        payload["temperature"] = 0.1

    resp = _post(url, headers, payload, key)
    if resp.status_code == 400 and ("temperature" in payload or "reasoning_effort" in payload):
        try:
            detail = resp.text.lower()
        except Exception:
            detail = ""
        retried = False
        if "temperature" in payload and "temperature" in detail:
            payload.pop("temperature", None)
            with _CACHE_LOCK:
                _NO_OPENAI_TEMP.add(cache_key)
            retried = True
        if "reasoning_effort" in payload and "reasoning" in detail:
            payload.pop("reasoning_effort", None)
            with _CACHE_LOCK:
                _NO_OPENAI_REASONING.add(cache_key)
            retried = True
        if retried:
            resp.close()
            resp = _post(url, headers, payload, key)

    try:
        if resp.status_code >= 400:
            raise AIError(_http_error_message(resp, key))

        got_text = False
        finish_reason = ""

        def consume_event(raw: str) -> Iterator[str]:
            nonlocal got_text, finish_reason
            if raw.strip() == "[DONE]":
                return
            parsed = _parse_json_event(raw, key)
            if parsed.get("error"):
                raise AIError(f"API: {_sanitize(_error_from_payload(parsed), key)}")
            for choice in parsed.get("choices") or []:
                if not isinstance(choice, dict):
                    continue
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
                text = _openai_delta_text(choice)
                if text:
                    got_text = True
                    yield text

        if _is_sse_response(resp):
            for raw in _iter_sse(resp, cancel_event):
                if cancel_event is not None and cancel_event.is_set():
                    return
                if raw.strip() == "[DONE]":
                    break
                yield from consume_event(raw)
        else:
            try:
                parsed = resp.json()
            except ValueError as exc:
                raise AIError("API вернул ответ в неизвестном формате.") from exc
            if isinstance(parsed, dict) and parsed.get("error"):
                raise AIError(f"API: {_sanitize(_error_from_payload(parsed), key)}")
            for choice in (parsed.get("choices") or []) if isinstance(parsed, dict) else []:
                if not isinstance(choice, dict):
                    continue
                if choice.get("finish_reason"):
                    finish_reason = str(choice["finish_reason"])
                text = _openai_delta_text(choice)
                if text:
                    got_text = True
                    yield text

        if cancel_event is not None and cancel_event.is_set():
            return
        if not got_text:
            suffix = f"finish_reason={_sanitize(finish_reason, key)}" if finish_reason else "пустой ответ"
            raise AIError(
                f"Модель не вернула текст ({suffix}). Проверьте, что модель поддерживает изображения "
                "и что API-адрес совместим с OpenAI."
            )
    finally:
        resp.close()


# --------------------------------------------------------------------------- Anthropic


def _anthropic_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/messages"):
        return base
    return f"{base}/messages"


def _anthropic_text_from_message(payload: dict[str, Any]) -> str:
    parts: list[str] = []
    for block in payload.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
    return "".join(parts)


def _stream_anthropic(
    cfg: dict[str, Any], jpeg: bytes, prompt: str, key: str, cancel_event: threading.Event | None
) -> Iterator[str]:
    url = _anthropic_url(cfg["base_url"])
    headers = {
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
        "Accept": "text/event-stream",
    }
    payload = {
        "model": cfg["model"].strip(),
        "max_tokens": MAX_TOKENS_ANTHROPIC,
        "stream": True,
        "system": cfg["system_prompt"],
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": base64.b64encode(jpeg).decode("ascii"),
                        },
                    },
                    {"type": "text", "text": prompt},
                ],
            }
        ],
    }
    resp = _post(url, headers, payload, key)
    try:
        if resp.status_code >= 400:
            raise AIError(_http_error_message(resp, key))

        got_text = False
        stop_reason = ""

        def consume_event(raw: str) -> Iterator[str]:
            nonlocal got_text, stop_reason
            parsed = _parse_json_event(raw, key)
            etype = parsed.get("type")
            if etype == "error" or ("error" in parsed and etype is None):
                raise AIError(f"Claude: {_sanitize(_error_from_payload(parsed), key)}")
            if etype == "content_block_start":
                block = parsed.get("content_block") or {}
                if block.get("type") == "text" and isinstance(block.get("text"), str) and block["text"]:
                    got_text = True
                    yield block["text"]
            elif etype == "content_block_delta":
                delta = parsed.get("delta") or {}
                if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str) and delta["text"]:
                    got_text = True
                    yield delta["text"]
            elif etype == "message_delta":
                delta = parsed.get("delta") or {}
                if delta.get("stop_reason"):
                    stop_reason = str(delta["stop_reason"])

        if _is_sse_response(resp):
            for raw in _iter_sse(resp, cancel_event):
                if cancel_event is not None and cancel_event.is_set():
                    return
                if raw.strip() == "[DONE]":
                    break
                yield from consume_event(raw)
        else:
            try:
                parsed = resp.json()
            except ValueError as exc:
                raise AIError("Claude вернул ответ в неизвестном формате.") from exc
            if isinstance(parsed, dict) and parsed.get("type") == "error":
                raise AIError(f"Claude: {_sanitize(_error_from_payload(parsed), key)}")
            text = _anthropic_text_from_message(parsed) if isinstance(parsed, dict) else ""
            if text:
                got_text = True
                yield text
            if isinstance(parsed, dict) and parsed.get("stop_reason"):
                stop_reason = str(parsed["stop_reason"])

        if cancel_event is not None and cancel_event.is_set():
            return
        if not got_text:
            suffix = f"stop_reason={_sanitize(stop_reason, key)}" if stop_reason else "пустой ответ"
            raise AIError(
                f"Claude не вернул текст ({suffix}). Проверьте название модели и баланс аккаунта."
            )
    finally:
        resp.close()


# --------------------------------------------------------------------------- Public API


def stream_answer(
    cfg: dict[str, Any],
    jpeg: bytes,
    prompt: str,
    cancel_event: threading.Event | None = None,
) -> Iterator[str]:
    """Вернуть генератор текстовых чанков ответа выбранного провайдера."""
    provider = cfg.get("provider", "gemini")
    if provider not in PROVIDERS:
        raise AIError(f"Неизвестный провайдер: {provider}")
    key = api_key_for(cfg)
    if not key:
        env_name = PROVIDERS[provider]["env"]
        raise AIError(
            f"Не задан API-ключ для «{PROVIDERS[provider]['label']}». "
            f"Откройте настройки (⚙) и вставьте ключ (или задайте переменную {env_name})."
        )
    if not str(cfg.get("model", "")).strip():
        raise AIError("Не задана модель. Откройте настройки (⚙).")
    if not str(cfg.get("base_url", "")).strip():
        raise AIError("Не задан Base URL. Откройте настройки (⚙).")

    if provider == "gemini":
        return _stream_gemini(cfg, jpeg, prompt, key, cancel_event)
    if provider == "openai":
        return _stream_openai(cfg, jpeg, prompt, key, cancel_event)
    if provider == "anthropic":
        return _stream_anthropic(cfg, jpeg, prompt, key, cancel_event)
    raise AIError(f"Провайдер «{provider}» пока не поддерживается.")  # pragma: no cover
