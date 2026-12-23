"""Высоконагруженный async-роутер vision-моделей с авто-фолбэком и SSE-стримингом."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import aiohttp

from .prompts import (
    build_followup_prompt,
    build_followup_system_prompt,
    build_system_prompt,
    build_user_prompt,
)

log = logging.getLogger("v4.router")


class UpstreamError(Exception):
    """Ошибка обращения к апстрим LLM-провайдеру."""

    def __init__(self, message: str, status_code: int = 502, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


@dataclass(frozen=True)
class ModelRoute:
    model: str
    reasoning_effort: str  # "", "low", "medium", "high"
    use_scratchpad: bool = False


class LLMRouter:
    """Общий пул TCP/TLS-соединений к OpenRouter / OpenAI-совместимым апстримам."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        gemini_api_key: str | None = None,
        site_url: str | None = None,
        app_name: str | None = None,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("OPENROUTER_API_KEY", "")).strip()
        raw_single = (
            gemini_api_key if gemini_api_key is not None else os.getenv("GEMINI_API_KEY", "")
        ).strip()
        raw_pool = (
            gemini_api_key
            if gemini_api_key is not None
            else (os.getenv("GEMINI_API_KEYS", "") or os.getenv("GEMINI_API_KEY", ""))
        )
        parsed_pool = [
            k.strip() for k in re.split(r"[,;\s]+", str(raw_pool or "").strip()) if k.strip()
        ]
        # Если в GEMINI_API_KEY передано несколько ключей через пробел/точку с запятой/запятую — разбиваем чисто.
        single_parts = [k.strip() for k in re.split(r"[,;\s]+", raw_single) if k.strip()]
        seen_keys: set[str] = set()
        self.gemini_api_keys: list[str] = []
        for cand in (*single_parts, *parsed_pool):
            if cand and cand not in seen_keys:
                seen_keys.add(cand)
                self.gemini_api_keys.append(cand)
        self.gemini_api_key = self.gemini_api_keys[0] if self.gemini_api_keys else ""
        self._gemini_key_rr = 0
        self.base_url = (
            (base_url if base_url is not None else os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"))
            .strip()
            .rstrip("/")
        )
        self.site_url = (site_url or os.getenv("OPENROUTER_SITE_URL", "https://studylens.app")).strip()
        self.app_name = (app_name or os.getenv("OPENROUTER_APP_NAME", "StudyLens AI")).strip()

        self.models: dict[str, list[ModelRoute]] = {
            # Fast: Gemini Helium (thinking=MEDIUM) — быстрый (4–7с) и точный на сложных тестах/ГОСТах/расчётах
            "fast": [
                ModelRoute(
                    os.getenv("MODEL_FAST", "google/gemini-helium").strip(),
                    reasoning_effort="medium",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    os.getenv("MODEL_FAST_FALLBACK", "google/gemini-3.8-flash").strip(),
                    reasoning_effort="medium",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    os.getenv("MODEL_FAST_FALLBACK_2", "google/gemini-3.5-flash-lite").strip(),
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
            ],
            # Pro: Gemini Helium (thinking=HIGH) — глубокое мышление для сложных задач, кода и ГОСТов
            "pro": [
                ModelRoute(
                    os.getenv("MODEL_PRO", "google/gemini-helium").strip(),
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    os.getenv("MODEL_PRO_FALLBACK", "google/gemini-3.8-flash").strip(),
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    "google/gemini-3.5-flash-lite",
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
            ],
            # Ultra: флагман Google Gemini 4 Carbon — максимум точности для матана, алгоритмов и ГОСТов
            "ultra": [
                ModelRoute(
                    os.getenv("MODEL_ULTRA", os.getenv("MODEL_PRO_ULTRA", "google/gemini-4-carbon")).strip(),
                    reasoning_effort="medium",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    os.getenv("MODEL_PRO", "google/gemini-helium").strip(),
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
                ModelRoute(
                    os.getenv("MODEL_PRO_FALLBACK", "google/gemini-3.8-flash").strip(),
                    reasoning_effort="high",
                    use_scratchpad=False,
                ),
            ],
        }
        self.models["balanced"] = self.models["fast"]
        self.models["pro_argon"] = self.models["ultra"]
        self.max_tokens_by_mode: dict[str, int] = {
            "fast": max(1024, int(os.getenv("MODEL_MAX_TOKENS_FAST", "6144") or 6144)),
            "balanced": max(1024, int(os.getenv("MODEL_MAX_TOKENS_FAST", "6144") or 6144)),
            "pro": max(1024, int(os.getenv("MODEL_MAX_TOKENS_PRO", "10240") or 10240)),
            "ultra": max(1024, int(os.getenv("MODEL_MAX_TOKENS_ULTRA", "12288") or 12288)),
            "pro_argon": max(1024, int(os.getenv("MODEL_MAX_TOKENS_ULTRA", "12288") or 12288)),
        }
        self.prefer_gemini_direct = os.getenv("PREFER_GEMINI_DIRECT", "0").strip() == "1"
        self.free_vision_fallback = os.getenv("OPENROUTER_FREE_VISION_FALLBACK", "google/gemma-4-31b-it:free").strip()
        self.gemini_direct_fallbacks = [
            m.strip()
            for m in os.getenv(
                "GEMINI_DIRECT_FALLBACKS",
                "gemini-helium,gemini-3.8-flash,gemini-3-flash-preview,gemini-4-hydrogen,gemini-3.5-flash-lite",
            ).split(",")
            if m.strip()
        ]
        # Прямой канал Google AI Studio: сначала только полноценные Flash/4 модели (с отдельными RPD-квотами),
        # а Lite — только последний резерв и строго с thinking=HIGH!
        self.gemini_direct_by_mode: dict[str, list[str]] = {
            "fast": ["gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "balanced": ["gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "pro": ["gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "ultra": ["gemini-4-carbon", "gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
            "pro_argon": ["gemini-4-carbon", "gemini-helium", "gemini-3.8-flash", "gemini-3-flash-preview", "gemini-4-hydrogen", "gemini-3.5-flash-lite"],
        }
        self._openrouter_no_credits_until: float = 0.0
        self._direct_slow_until: dict[str, float] = {}
        self._session: aiohttp.ClientSession | None = None
        self.on_error: Any = None

    def _emit_error(self, category: str, title: str, detail: str, *, dedupe_key: str | None = None, cooldown_sec: float = 300.0) -> None:
        cb = self.on_error
        if callable(cb):
            try:
                cb(category, title, detail, dedupe_key=dedupe_key, cooldown_sec=cooldown_sec)
            except Exception:
                pass

    async def start(self) -> None:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(limit=200, limit_per_host=150, keepalive_timeout=60, ttl_dns_cache=300)
            timeout = aiohttp.ClientTimeout(total=None, connect=12, sock_connect=12, sock_read=95)
            self._session = aiohttp.ClientSession(connector=connector, timeout=timeout)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def routes_for(self, mode: str, *, has_audio: bool = False) -> list[ModelRoute]:
        routes = list(self.models.get(mode) or self.models["fast"])
        if self.api_key and self.free_vision_fallback and all(r.model != self.free_vision_fallback for r in routes):
            routes.append(ModelRoute(self.free_vision_fallback, reasoning_effort="", use_scratchpad=True))
        routes = [r for r in routes if r.model]
        if has_audio:
            audio_ok = [
                r
                for r in routes
                if any(tag in r.model.lower() for tag in ("gemini", "gpt-4o", "gpt-5"))
            ]
            if audio_ok:
                return audio_ok
        return routes

    @staticmethod
    def _audio_format_from_mime(mime: str) -> str:
        m = (mime or "audio/wav").strip().lower()
        if "mpeg" in m or "mp3" in m:
            return "mp3"
        if "ogg" in m:
            return "ogg"
        if "webm" in m:
            return "webm"
        return "wav"

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if self.site_url:
            headers["HTTP-Referer"] = self.site_url
        if self.app_name:
            headers["X-Title"] = self.app_name
        return headers

    def _chat_url(self) -> str:
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    async def _stream_gemini_direct_model(
        self,
        model_name: str,
        reasoning_effort: str,
        image_b64: str,
        system_prompt: str,
        user_prompt: str,
        *,
        audio_b64: str | None = None,
        audio_mime: str = "audio/wav",
        api_key_override: str | None = None,
    ) -> AsyncIterator[str]:
        """Прямой вызов Google AI Studio для конкретной модели Gemini (поддержка фото + аудио)."""
        await self.start()
        assert self._session is not None
        model = model_name.split("/", 1)[-1]
        if model.startswith("models/"):
            model = model[len("models/") :]
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent"
        use_key = (api_key_override or "").strip() or (self.gemini_api_keys[0] if self.gemini_api_keys else self.gemini_api_key)
        params = {"alt": "sse"}
        gen_cfg: dict[str, Any] = {"temperature": 0.1, "maxOutputTokens": 8192}
        ml = model.lower()
        if any(g in ml for g in ("gemini-3", "gemini-4", "gemini-helium", "gemini-hydrogen", "helium", "argon", "carbon", "neon")):
            # Высокое разрешение vision критично для мелких индексов, формул, чертежей и кода.
            gen_cfg["mediaResolution"] = "MEDIA_RESOLUTION_HIGH"
            # На Lite всегда форсируем HIGH thinking, иначе модель угадывает поверхностно.
            if "lite" in ml:
                lvl = "HIGH"
            else:
                lvl = {"low": "MEDIUM", "medium": "MEDIUM", "high": "HIGH"}.get(reasoning_effort, "MEDIUM")
            gen_cfg["thinkingConfig"] = {"thinkingLevel": lvl}
        elif reasoning_effort == "low":
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 1024}
        elif reasoning_effort in ("medium", "high"):
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 2048}
        user_parts: list[dict[str, Any]] = [
            {"inlineData": {"mimeType": "image/jpeg", "data": image_b64}},
        ]
        if audio_b64:
            user_parts.append({"inlineData": {"mimeType": audio_mime or "audio/wav", "data": audio_b64}})
        user_parts.append({"text": user_prompt})
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": user_parts,
                }
            ],
            "generationConfig": gen_cfg,
        }
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Accept-Encoding": "identity",
        }
        if use_key:
            headers["x-goog-api-key"] = use_key
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        base_read = 110 if reasoning_effort in ("medium", "high") else 60
        req_timeout = aiohttp.ClientTimeout(
            total=None,
            connect=12,
            sock_connect=12,
            sock_read=max(base_read, 120) if audio_b64 else base_read,
        )
        try:
            async with self._session.post(url, params=params, headers=headers, data=body, timeout=req_timeout) as resp:
                if resp.status >= 400:
                    raw_err = (await resp.text())[:500]
                    log.warning("Direct Gemini %s HTTP %d: %s", model, resp.status, raw_err[:240])
                    retryable = resp.status in (400, 401, 403, 404, 408, 429, 500, 502, 503, 504)
                    raise UpstreamError(f"Gemini {model} HTTP {resp.status}: {raw_err}", resp.status, retryable)
                got_any = False
                buf = bytearray()
                data_lines: list[str] = []

                def _extract_gemini_texts(raw_lines: list[str]) -> tuple[bool, list[str]]:
                    joined = "\n".join(raw_lines).strip()
                    if not joined:
                        return False, []
                    if joined == "[DONE]":
                        return True, []
                    try:
                        parsed = json.loads(joined)
                    except ValueError:
                        return False, []
                    out_texts: list[str] = []
                    for cand in (parsed.get("candidates") or []) if isinstance(parsed, dict) else []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("thought"):
                                continue
                            t = part.get("text")
                            if isinstance(t, str) and t:
                                out_texts.append(t)
                    return False, out_texts

                async for chunk in resp.content.iter_any():
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    while True:
                        nl = buf.find(b"\n")
                        if nl < 0:
                            break
                        line = bytes(buf[:nl]).decode("utf-8", errors="replace").rstrip("\r")
                        del buf[: nl + 1]
                        if line == "":
                            if data_lines:
                                is_done, texts = _extract_gemini_texts(data_lines)
                                data_lines.clear()
                                if is_done:
                                    return
                                for text in texts:
                                    got_any = True
                                    yield text
                            continue
                        if line.startswith("data:"):
                            data_lines.append(line[5:].lstrip(" "))
                # Дочитываем хвост SSE, если поток закрылся без финальной пустой строки
                if buf:
                    tail_line = bytes(buf).decode("utf-8", errors="replace").rstrip("\r")
                    if tail_line.startswith("data:"):
                        data_lines.append(tail_line[5:].lstrip(" "))
                if data_lines:
                    _is_done, texts = _extract_gemini_texts(data_lines)
                    data_lines.clear()
                    for text in texts:
                        got_any = True
                        yield text
                if not got_any:
                    raise UpstreamError("Gemini вернул пустой поток.", 502, retryable=True)
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as exc:
            # Никогда не баним gemini-helium на 10 минут из-за единичного таймаута/сетевого сбоя.
            raise UpstreamError(f"Сетевая ошибка/таймаут Gemini {model}: {exc}", 502, retryable=True) from exc

    async def _stream_gemini_direct(
        self,
        route: ModelRoute,
        image_b64: str,
        system_prompt: str,
        user_prompt: str,
        *,
        mode: str = "balanced",
        audio_b64: str | None = None,
        audio_mime: str = "audio/wav",
    ) -> AsyncIterator[str]:
        """Прямой вызов Google AI Studio с быстрой маршрутизацией под режим и автоперебором при 404/429/таймауте."""
        now = time.monotonic()
        ordered = list(self.gemini_direct_by_mode.get(mode) or self.gemini_direct_fallbacks)
        primary = route.model.split("/", 1)[-1]
        if "gemini" in primary.lower() and "gemini-4" not in primary.lower() and primary not in ordered:
            ordered.insert(0, primary)
        candidates = [m for m in ordered if now >= self._direct_slow_until.get(m, 0.0)]
        if not candidates:
            candidates = ordered
        last_exc: UpstreamError | None = None
        keys = list(self.gemini_api_keys) or ([self.gemini_api_key] if self.gemini_api_key else [])
        if len(keys) > 1:
            s_idx = self._gemini_key_rr % len(keys)
            self._gemini_key_rr += 1
            keys = keys[s_idx:] + keys[:s_idx]
        retry_delays = (0.6, 1.2, 2.0)
        for idx, model_name in enumerate(candidates):
            is_primary = idx == 0
            max_attempts = max(4, len(keys) + 1) if is_primary else max(1, len(keys))
            for att in range(max_attempts):
                got = False
                cur_key = keys[att % len(keys)] if keys else self.gemini_api_key
                try:
                    async for chunk in self._stream_gemini_direct_model(
                        model_name,
                        route.reasoning_effort,
                        image_b64,
                        system_prompt,
                        user_prompt,
                        audio_b64=audio_b64,
                        audio_mime=audio_mime,
                        api_key_override=cur_key,
                    ):
                        got = True
                        yield chunk
                    return
                except UpstreamError as exc:
                    last_exc = exc
                    is_transient = exc.status_code in (429, 500, 502, 503, 504)
                    if exc.status_code == 404:
                        self._direct_slow_until[model_name] = time.monotonic() + 600
                    log.warning(
                        "Direct Gemini %s (попытка %d/%d) не ответила (HTTP %d); next_model=%s",
                        model_name,
                        att + 1,
                        max_attempts,
                        exc.status_code,
                        idx + 1 < len(candidates),
                    )
                    if got or not exc.retryable:
                        raise
                    # При 401/403 на одном ключе из пула мгновенно пробуем следующий ключ
                    if exc.status_code in (401, 403):
                        if len(keys) > 1 and (att + 1) < len(keys):
                            continue
                        break
                    if is_transient and (att + 1) < max_attempts:
                        delay = 0.0 if (att + 1) < len(keys) else retry_delays[min(att, len(retry_delays) - 1)]
                        if delay > 0:
                            await asyncio.sleep(delay)
                        continue
                    break
        raise last_exc or UpstreamError("Direct Gemini недоступен.", 503, retryable=True)

    async def _stream_once(
        self,
        route: ModelRoute,
        image_b64: str,
        system_prompt: str,
        user_prompt: str,
        *,
        mode: str = "balanced",
        audio_b64: str | None = None,
        audio_mime: str = "audio/wav",
    ) -> AsyncIterator[str]:
        is_free_route = route.model.endswith(":free")
        or_exhausted = time.monotonic() < self._openrouter_no_credits_until
        can_use_gemini_direct = bool(self.gemini_api_keys or self.gemini_api_key) and "gemini" in route.model.lower()

        if can_use_gemini_direct and (not self.api_key or self.prefer_gemini_direct or (or_exhausted and not is_free_route)):
            async for chunk in self._stream_gemini_direct(
                route,
                image_b64,
                system_prompt,
                user_prompt,
                mode=mode,
                audio_b64=audio_b64,
                audio_mime=audio_mime,
            ):
                yield chunk
            return
        if not self.api_key:
            if self.gemini_api_key:
                async for chunk in self._stream_gemini_direct(
                    route,
                    image_b64,
                    system_prompt,
                    user_prompt,
                    mode=mode,
                    audio_b64=audio_b64,
                    audio_mime=audio_mime,
                ):
                    yield chunk
                return
            raise UpstreamError(
                "На сервере не настроен OPENROUTER_API_KEY (или GEMINI_API_KEY).",
                status_code=503,
                retryable=False,
            )
        await self.start()
        assert self._session is not None

        data_url = f"data:image/jpeg;base64,{image_b64}"
        user_content: list[dict[str, Any]] = [
            {"type": "text", "text": user_prompt},
            {"type": "image_url", "image_url": {"url": data_url}},
        ]
        if audio_b64:
            user_content.append(
                {
                    "type": "input_audio",
                    "input_audio": {
                        "data": audio_b64,
                        "format": self._audio_format_from_mime(audio_mime),
                    },
                }
            )
        cur_max_tokens = max(1024, int(self.max_tokens_by_mode.get(mode, 6144)))
        cur_effort = route.reasoning_effort
        shrunk_tokens = False
        lowered_reasoning = False

        # Для Helium/primary на OpenRouter делаем до 3 попыток с коротким backoff при 429/500/502/503/504,
        # плюс умное авто-восстановление при 402 (max_tokens) и пустом ответе после долгого reasoning на чертежах.
        or_retry_delays = (0.6, 1.4)
        or_max_attempts = 4 if "helium" in route.model.lower() else 3
        for or_att in range(or_max_attempts):
            payload: dict[str, Any] = {
                "model": route.model,
                "stream": True,
                "temperature": 0.1,
                "max_tokens": cur_max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
            }
            if cur_effort:
                # OpenRouter унифицированный формат + совместимость со стандартным reasoning_effort.
                if "openrouter.ai" in self.base_url:
                    payload["reasoning"] = {"effort": cur_effort, "exclude": True}
                else:
                    payload["reasoning_effort"] = cur_effort

            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            read_sec = 120 if (audio_b64 or cur_effort == "high" or mode in ("pro", "ultra", "pro_argon")) else 95
            req_timeout = aiohttp.ClientTimeout(total=None, connect=12, sock_connect=12, sock_read=read_sec)

            got_any = False
            try:
                async with self._session.post(
                    self._chat_url(), headers=self._headers(), data=body, timeout=req_timeout
                ) as resp:
                    if resp.status >= 400:
                        raw_err = (await resp.text())[:500]
                        low_err = raw_err.lower()
                        if resp.status == 402 and not is_free_route:
                            m_aff = re.search(r"can only afford\s+(\d+)", raw_err, re.IGNORECASE)
                            if not shrunk_tokens and (or_att + 1) < or_max_attempts:
                                aff = int(m_aff.group(1)) if m_aff else 0
                                if aff >= 1024:
                                    new_tok = max(1024, min(aff - 128, cur_max_tokens - 512))
                                elif not m_aff and ("max_tokens" in low_err or "more credits" in low_err):
                                    new_tok = max(1536, cur_max_tokens // 2)
                                else:
                                    new_tok = 0
                                if 1024 <= new_tok < cur_max_tokens:
                                    log.warning(
                                        "OpenRouter %s HTTP 402 (max_tokens=%d -> %d) — повторяю с уменьшенным лимитом токенов.",
                                        route.model,
                                        cur_max_tokens,
                                        new_tok,
                                    )
                                    cur_max_tokens = new_tok
                                    if cur_max_tokens <= 2560 and cur_effort == "high":
                                        cur_effort = "low"
                                    shrunk_tokens = True
                                    continue
                            self._openrouter_no_credits_until = time.monotonic() + 1800
                            self._emit_error(
                                "OpenRouter",
                                f"Нет баланса / HTTP 402 ({route.model})",
                                raw_err[:400],
                                dedupe_key="openrouter_http_402",
                                cooldown_sec=600.0,
                            )
                            if self.gemini_api_keys or self.gemini_api_key:
                                log.warning("OpenRouter HTTP 402 (нет баланса) — переключаюсь на прямой GEMINI_API_KEY.")
                                async for chunk in self._stream_gemini_direct(
                                    route,
                                    image_b64,
                                    system_prompt,
                                    user_prompt,
                                    mode=mode,
                                    audio_b64=audio_b64,
                                    audio_mime=audio_mime,
                                ):
                                    yield chunk
                                return
                        if (
                            resp.status == 400
                            and not shrunk_tokens
                            and (or_att + 1) < or_max_attempts
                            and cur_max_tokens > 2048
                            and any(k in low_err for k in ("max_tokens", "context length", "token limit", "maximum context"))
                        ):
                            cur_max_tokens = max(2048, cur_max_tokens // 2)
                            shrunk_tokens = True
                            log.warning("OpenRouter %s HTTP 400 по токенам — повторяю с max_tokens=%d.", route.model, cur_max_tokens)
                            continue
                        is_transient = resp.status in (429, 500, 502, 503, 504)
                        if is_transient and (or_att + 1) < or_max_attempts:
                            log.warning(
                                "OpenRouter %s HTTP %d (попытка %d/%d) — повторяю на Helium.",
                                route.model,
                                resp.status,
                                or_att + 1,
                                or_max_attempts,
                            )
                            await asyncio.sleep(or_retry_delays[min(or_att, len(or_retry_delays) - 1)])
                            continue
                        # Если OpenRouter на gemini-helium словил 429/502/503/504 — пробуем ту же модель Helium
                        # напрямую через Google AI Studio (если задан GEMINI_API_KEY), не слетая на слабую модель!
                        if resp.status in (429, 500, 502, 503, 504) and can_use_gemini_direct:
                            log.warning(
                                "OpenRouter %s HTTP %d — переключаюсь на прямой Google AI Studio (Helium).",
                                route.model,
                                resp.status,
                            )
                            self._emit_error(
                                "OpenRouter",
                                f"Аварийный откат на Gemini Direct ({route.model} · HTTP {resp.status})",
                                raw_err[:400],
                                dedupe_key=f"openrouter_fallback:{resp.status}",
                                cooldown_sec=300.0,
                            )
                            async for chunk in self._stream_gemini_direct(
                                route,
                                image_b64,
                                system_prompt,
                                user_prompt,
                                mode=mode,
                                audio_b64=audio_b64,
                                audio_mime=audio_mime,
                            ):
                                yield chunk
                            return
                        retryable = resp.status in (402, 404, 408, 429, 500, 502, 503, 504)
                        raise UpstreamError(
                            f"Апстрим {route.model} вернул HTTP {resp.status}: {raw_err}",
                            status_code=resp.status,
                            retryable=retryable,
                        )

                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if "text/event-stream" not in ctype:
                        data = await resp.json(content_type=None)
                        if isinstance(data, dict) and data.get("error"):
                            raise UpstreamError(str(data["error"]), status_code=502, retryable=True)
                        text = ""
                        for ch in (data.get("choices") or []) if isinstance(data, dict) else []:
                            msg = (ch.get("message") or {}).get("content")
                            if isinstance(msg, str) and msg:
                                text += msg
                        if not text:
                            if cur_effort and not lowered_reasoning and (or_att + 1) < or_max_attempts:
                                cur_effort = "low" if cur_effort in ("high", "medium") else ""
                                lowered_reasoning = True
                                continue
                            raise UpstreamError("Пустой ответ от модели.", status_code=502, retryable=True)
                        yield text
                        return

                    buf = bytearray()
                    data_lines: list[str] = []
                    stream_finished_empty = False

                    def _extract_or_texts(raw_lines: list[str]) -> tuple[bool, list[str]]:
                        joined = "\n".join(raw_lines).strip()
                        if not joined:
                            return False, []
                        if joined == "[DONE]":
                            return True, []
                        try:
                            parsed = json.loads(joined)
                        except ValueError:
                            return False, []
                        if isinstance(parsed, dict) and parsed.get("error"):
                            raise UpstreamError(str(parsed["error"]), 502, retryable=not got_any)
                        out_texts: list[str] = []
                        for choice in (parsed.get("choices") or []) if isinstance(parsed, dict) else []:
                            delta = choice.get("delta") or {}
                            c_txt = delta.get("content")
                            if isinstance(c_txt, str) and c_txt:
                                out_texts.append(c_txt)
                        return False, out_texts

                    async for chunk in resp.content.iter_any():
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        while True:
                            nl = buf.find(b"\n")
                            if nl < 0:
                                break
                            raw_line = bytes(buf[:nl])
                            del buf[: nl + 1]
                            line = raw_line.decode("utf-8", errors="replace").rstrip("\r")
                            if line == "":
                                if data_lines:
                                    is_done, texts = _extract_or_texts(data_lines)
                                    data_lines.clear()
                                    if is_done:
                                        if not got_any:
                                            stream_finished_empty = True
                                            break
                                        return
                                    for content in texts:
                                        got_any = True
                                        yield content
                                continue
                            if line.startswith(":"):
                                continue
                            if line.startswith("data:"):
                                data_lines.append(line[5:].lstrip(" "))
                        if stream_finished_empty:
                            break
                    # Дочитываем хвост SSE, если поток закрылся без пустой строки
                    if not stream_finished_empty and buf:
                        tail_line = bytes(buf).decode("utf-8", errors="replace").rstrip("\r")
                        if tail_line.startswith("data:"):
                            data_lines.append(tail_line[5:].lstrip(" "))
                    if not stream_finished_empty and data_lines:
                        _is_done, texts = _extract_or_texts(data_lines)
                        data_lines.clear()
                        for content in texts:
                            got_any = True
                            yield content
                    if not got_any:
                        # Если reasoning потратил весь бюджет токенов и не выдал видимый ответ —
                        # повторяем сразу с облегчённым reasoning, чтобы не ронять чертёж/сложную задачу.
                        if cur_effort and not lowered_reasoning and (or_att + 1) < or_max_attempts:
                            log.warning(
                                "OpenRouter %s вернул пустой ответ (effort=%s, max_tokens=%d) — повторяю с облегчённым reasoning.",
                                route.model,
                                cur_effort,
                                cur_max_tokens,
                            )
                            cur_effort = "low" if cur_effort in ("high", "medium") else ""
                            if not shrunk_tokens:
                                cur_max_tokens = min(16384, cur_max_tokens + 2048)
                            lowered_reasoning = True
                            continue
                        raise UpstreamError("Пустой поток от модели.", status_code=502, retryable=True)
                    return
            except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as exc:
                if not got_any and (or_att + 1) < or_max_attempts:
                    await asyncio.sleep(or_retry_delays[min(or_att, len(or_retry_delays) - 1)])
                    continue
                if not got_any and can_use_gemini_direct:
                    async for chunk in self._stream_gemini_direct(
                        route,
                        image_b64,
                        system_prompt,
                        user_prompt,
                        mode=mode,
                        audio_b64=audio_b64,
                        audio_mime=audio_mime,
                    ):
                        yield chunk
                    return
                raise UpstreamError(f"Сетевая ошибка апстрима: {exc}", status_code=502, retryable=True) from exc

    async def stream_solve(
        self,
        *,
        image_b64: str,
        audio_b64: str | None = None,
        audio_mime: str = "audio/wav",
        mode: str = "fast",
        subject: str = "auto",
        anchors_enabled: bool = True,
        with_explanations: bool = True,
        followup_question: str | None = None,
        previous_answer: str | None = None,
        pro_tier: str = "hydrogen",
    ) -> AsyncIterator[tuple[str, Any]]:
        """Стримить ('meta', {...}) и ('delta', '...') с автопереключением на fallback при сбое."""
        has_audio = bool(audio_b64)
        norm_mode = "fast" if mode == "balanced" else mode
        route_key = "ultra" if norm_mode == "ultra" else norm_mode
        routes = self.routes_for(route_key, has_audio=has_audio)
        last_error: UpstreamError | None = None
        for idx, route in enumerate(routes):
            if followup_question:
                sys_prompt = build_followup_system_prompt(subject, has_audio=has_audio)
                user_prompt = build_followup_prompt(followup_question, previous_answer)
            else:
                sys_prompt = build_system_prompt(
                    subject,
                    use_scratchpad=route.use_scratchpad,
                    has_audio=has_audio,
                )
                user_prompt = build_user_prompt(
                    mode=mode,
                    anchors_enabled=anchors_enabled,
                    with_explanations=with_explanations,
                    use_scratchpad=route.use_scratchpad,
                    has_audio=has_audio,
                    subject=subject,
                )
            yielded_text = False
            try:
                async for text in self._stream_once(
                    route,
                    image_b64,
                    sys_prompt,
                    user_prompt,
                    mode=route_key,
                    audio_b64=audio_b64,
                    audio_mime=audio_mime,
                ):
                    if not yielded_text:
                        yielded_text = True
                        yield (
                            "meta",
                            {
                                "model": route.model,
                                "mode": mode,
                                "pro_tier": pro_tier,
                                "fallback": idx > 0,
                                "has_audio": has_audio,
                            },
                        )
                    yield ("delta", text)
                return
            except UpstreamError as exc:
                last_error = exc
                log.warning("Модель %s не ответила (%s); fallback=%s", route.model, exc, idx + 1 < len(routes))
                if yielded_text or not exc.retryable:
                    raise
        raise last_error or UpstreamError("Все модели временно недоступны.", status_code=503)

    async def fetch_openrouter_credits(self) -> dict[str, Any] | None:
        """Узнать остаток баланса и реальный расход OpenRouter (для финансов и алертов админу в Telegram)."""
        if not self.api_key or "openrouter.ai" not in self.base_url:
            return None
        await self.start()
        assert self._session is not None
        base = self.base_url.rstrip("/")
        req_timeout = aiohttp.ClientTimeout(total=10, connect=6, sock_connect=6, sock_read=8)
        credits_key = (
            os.getenv("OPENROUTER_PROVISIONING_KEY", "").strip()
            or os.getenv("OPENROUTER_MGMT_KEY", "").strip()
            or self.api_key
        )
        try:
            async with self._session.get(
                f"{base}/credits",
                headers={"Authorization": f"Bearer {credits_key}"},
                timeout=req_timeout,
            ) as resp:
                if resp.status == 200:
                    data = (await resp.json(content_type=None)).get("data") or {}
                    total = float(data.get("total_credits", 0.0))
                    used = float(data.get("total_usage", 0.0))
                    return {
                        "total": round(total, 4),
                        "used": round(used, 4),
                        "remaining": round(max(0.0, total - used), 4),
                        "source": "credits",
                    }
        except Exception:
            pass

        # Фолбэк на /key (работает для любых обычных ключей OpenRouter, если /credits недоступен)
        try:
            async with self._session.get(
                f"{base}/key",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=req_timeout,
            ) as resp:
                if resp.status != 200:
                    return None
                data = (await resp.json(content_type=None)).get("data") or {}
                if not isinstance(data, dict):
                    return None
                used = float(data.get("usage", 0.0) or 0.0)
                usage_daily = float(data.get("usage_daily", 0.0) or 0.0)
                eff = data.get("effective_budget") if isinstance(data.get("effective_budget"), dict) else {}
                rem_raw = data.get("limit_remaining")
                if rem_raw is None and eff.get("remaining_usd") is not None:
                    rem_raw = eff.get("remaining_usd")
                lim_raw = data.get("limit")
                if lim_raw is None and eff.get("limit_usd") is not None:
                    lim_raw = eff.get("limit_usd")
                remaining = round(max(0.0, float(rem_raw)), 4) if rem_raw is not None else None
                total = (
                    round(float(lim_raw), 4)
                    if lim_raw is not None
                    else (round(used + remaining, 4) if remaining is not None else None)
                )
                return {
                    "total": total,
                    "used": round(used, 4),
                    "remaining": remaining,
                    "usage_daily": round(usage_daily, 4),
                    "source": "key" if remaining is not None else "key_usage_only",
                }
        except Exception:
            return None
