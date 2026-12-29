"""FastAPI сервер NO ITMO v4: прокси SSE к LLM, лицензии, HWID, CryptoBot webhook."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import html
import json
import logging
import os
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qsl, unquote

import aiohttp
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .admin_bot import (
    fire_admin_error,
    mask_secrets,
    notify_admin_error,
    notify_admin_promo_redemption,
    notify_admin_ticket,
    set_active_admin_db,
)
from .db import (
    BYOK_PLAN_ENABLED,
    DEFAULT_REQUIRED_CHANNEL_URL,
    MACOS_DOWNLOAD_ENABLED,
    PLANS,
    Database,
    apply_discount_to_plan,
    get_active_seasonal_sale,
    get_admin_usernames,
    is_member_status_subscribed,
    is_plan_purchasable,
    register_admin_tg_id,
    resolve_download_links,
    resolve_required_channel,
)
from .legal import get_support_config, render_privacy_html, render_tariffs_html, render_terms_html
from .payments import PaymentGateways
from .router import LLMRouter, UpstreamError
from .treasury import TreasuryEngine

WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"

log = logging.getLogger("v4.api")

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass


# ------------------------------------------------------------------ Pydantic схемы


class ActivateRequest(BaseModel):
    license_key: str = Field(..., min_length=4, max_length=64)
    hwid: str = Field(..., min_length=4, max_length=128)
    device_name: str = Field("", max_length=80)


class SolveRequest(BaseModel):
    image_b64: str = Field(..., min_length=16, max_length=10_000_000)
    audio_b64: str | None = Field(None, max_length=12_000_000)
    audio_mime: Literal["audio/wav", "audio/mp3", "audio/mpeg", "audio/ogg", "audio/webm"] = "audio/wav"
    mode: Literal["fast", "balanced", "pro", "ultra"] = "fast"
    subject: Literal["auto", "math", "code", "english", "humanities", "drawing"] = "auto"
    anchors_enabled: bool = True
    with_explanations: bool = True
    followup_question: str | None = Field(None, max_length=1500)
    previous_answer: str | None = Field(None, max_length=12000)


class AdminCreateKeyRequest(BaseModel):
    plan: str = "pro"
    days: int | None = None
    credits: int | None = None
    pro_credits: int | None = None
    ultra_credits: int | None = None
    max_devices: int | None = None
    allow_byok: bool | None = None
    pro_tier: str | None = None
    note: str = ""


class AdminRevokeUnlimitedRequest(BaseModel):
    target: str | None = Field(None, max_length=64)


class WebAppBuyRequest(BaseModel):
    plan: str = Field(..., min_length=2, max_length=32)
    provider: Literal["sbp", "platega", "cryptobot", "stars", "ref_bonus"] = "sbp"


class PublicSbpCheckoutRequest(BaseModel):
    plan: str = Field(..., min_length=2, max_length=32)
    tg_username: str = Field("", max_length=64)


class WebAppCheckInvoiceRequest(BaseModel):
    invoice_id: str = Field(..., min_length=1, max_length=64)


class TgAuthStartRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    hwid: str = Field(..., min_length=4, max_length=128)
    device_name: str = Field("", max_length=80)


class WebAppAuthDecisionRequest(BaseModel):
    request_id: str = Field(..., min_length=4, max_length=64)
    action: Literal["approve", "reject"] = "approve"


class WebAppTicketRequest(BaseModel):
    message: str = Field(..., min_length=3, max_length=3000)


class WebAppPromoRequest(BaseModel):
    code: str = Field(..., min_length=2, max_length=32)


def verify_telegram_init_data(init_data: str, bot_token: str, *, max_age_sec: int = 86400) -> dict[str, Any]:
    """Официальная HMAC-SHA256 проверка Telegram WebApp initData."""
    if not bot_token:
        raise HTTPException(status_code=503, detail="TELEGRAM_BOT_TOKEN не настроен на сервере.")
    if not init_data or not init_data.strip():
        raise HTTPException(status_code=401, detail="Откройте приложение внутри Telegram-бота.")
    pairs = parse_qsl(init_data.strip(), keep_blank_values=True)
    data_map = dict(pairs)
    received_hash = data_map.pop("hash", "")
    if not received_hash:
        raise HTTPException(status_code=401, detail="Отсутствует подпись Telegram initData.")

    check_str = "\n".join(f"{k}={v}" for k, v in sorted(data_map.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    expected_hash = hmac.new(secret_key, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected_hash, received_hash):
        raise HTTPException(status_code=401, detail="Неверная подпись Telegram initData.")

    auth_date = int(data_map.get("auth_date") or 0)
    if max_age_sec > 0 and abs(time.time() - auth_date) > max_age_sec:
        raise HTTPException(status_code=401, detail="Сессия Mini App устарела — переоткройте приложение.")

    try:
        user = json.loads(data_map.get("user") or "{}")
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Некорректные данные пользователя Telegram.") from exc
    if not isinstance(user, dict) or not user.get("id"):
        raise HTTPException(status_code=401, detail="Не удалось определить Telegram ID.")
    return user


# ------------------------------------------------------------------ App factory


def _seed_bootstrap_keys(db: Database) -> None:
    """Поднять предустановленные тестовые ключи из env BOOTSTRAP_KEYS (удобно для HF Spaces).

    Формат: SL-TEST-0001:pro:500,SL-DEMO-0002:starter:100
    """
    raw = os.getenv("BOOTSTRAP_KEYS", "").strip()
    if not raw:
        return
    admin_tg_id = int(os.getenv("ADMIN_TG_ID", "0") or 0)
    first_bound = False
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        parts = entry.split(":")
        key = parts[0].strip().upper()
        plan = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "pro"
        credits = int(parts[2]) if len(parts) > 2 and parts[2].strip().isdigit() else 500
        existing = db.get_license(key)
        if existing is not None:
            # Не перезаписываем allow_byok / plan / credits / expires_at на существующем ключе (уважаем ручной отзыв).
            if admin_tg_id > 0 and not first_bound and existing.get("tg_user_id") is None:
                with db._lock, db._conn:
                    db._conn.execute(
                        "UPDATE licenses SET tg_user_id = ? WHERE license_key = ? AND note = 'bootstrap' AND tg_user_id IS NULL",
                        (admin_tg_id, key),
                    )
                first_bound = True
            elif admin_tg_id > 0 and int(existing.get("tg_user_id") or 0) == admin_tg_id:
                first_bound = True
            continue
        now = time.time()
        bind_uid = admin_tg_id if (admin_tg_id > 0 and not first_bound) else None
        if bind_uid:
            first_bound = True
        allow_byok_init = 1 if plan == "byok" else 0
        pro_tier_init = "argon" if plan == "pro" else "hydrogen"
        with db._lock, db._conn:
            db._conn.execute(
                """
                INSERT OR IGNORE INTO licenses
                (license_key, tg_user_id, plan, credits_left, pro_credits_left, ultra_credits_left,
                 expires_at, max_devices, status, created_at, note, allow_byok, pro_tier)
                VALUES (?, ?, ?, ?, ?, ?, ?, 5, 'active', ?, 'bootstrap', ?, ?)
                """,
                (key, bind_uid, plan, credits, max(50, credits // 3), 50, now + 365 * 86400, now, allow_byok_init, pro_tier_init),
            )
        log.info("Добавлен bootstrap-ключ %s (plan=%s, credits=%d)", key, plan, credits)


def create_app(
    db: Database | None = None,
    router: LLMRouter | None = None,
    gateways: PaymentGateways | None = None,
) -> FastAPI:
    db_inst = db or Database(os.getenv("DB_PATH", "./data/studylens.db"))
    set_active_admin_db(db_inst)
    _seed_bootstrap_keys(db_inst)
    router_inst = router or LLMRouter()
    if getattr(router_inst, "on_error", None) is None:
        router_inst.on_error = lambda cat, title, detail, **kw: fire_admin_error(cat, title, detail, db=db_inst, **kw)
    gw_inst = gateways or PaymentGateways.from_env()
    treasury_inst = TreasuryEngine(db_inst, gw_inst, router_inst)
    admin_secret = os.getenv("ADMIN_SECRET", "").strip()
    cryptobot_token = gw_inst.cryptobot.token
    max_concurrent = max(4, int(os.getenv("MAX_CONCURRENT_SOLVES", "60")))
    solve_sem = asyncio.Semaphore(max_concurrent)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await router_inst.start()
        ch_boot = resolve_required_channel(db_inst)
        log.info(
            "Обязательная подписка на ТГК: active=%s enabled=%s chat_id=%s url=%s",
            ch_boot["active"],
            ch_boot["enabled"],
            ch_boot["chat_id"] or "<НЕ ПРИВЯЗАН>",
            ch_boot["url"],
        )
        bot_task: asyncio.Task[None] | None = None
        admin_bot_task: asyncio.Task[None] | None = None
        if db is None and os.getenv("DISABLE_EMBEDDED_BOT", "").strip() != "1":
            if os.getenv("TELEGRAM_BOT_TOKEN", "").strip():
                from .bot import run_bot

                async def _bot_supervisor() -> None:
                    while True:
                        try:
                            await run_bot(db=db_inst, router=router_inst, handle_signals=False)
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            log.exception("Встроенный пользовательский Telegram-бот упал — перезапуск через 5с.")
                            await notify_admin_error(
                                "Telegram-бот",
                                "Пользовательский бот упал и перезапускается",
                                f"{type(exc).__name__}: {exc}",
                                dedupe_key="embedded_user_bot_crash",
                                cooldown_sec=120.0,
                                db=db_inst,
                            )
                            await asyncio.sleep(5)

                bot_task = asyncio.create_task(_bot_supervisor(), name="embedded-telegram-bot")
                log.info("Встроенный пользовательский Telegram-бот запущен внутри процесса API.")

            if os.getenv("ADMIN_BOT_TOKEN", "").strip():
                from .admin_bot import run_admin_bot

                async def _admin_bot_supervisor() -> None:
                    while True:
                        try:
                            await run_admin_bot(db=db_inst, router=router_inst, handle_signals=False)
                            break
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            log.exception("Встроенный админ-бот упал — перезапуск через 5с.")
                            await asyncio.sleep(5)

                admin_bot_task = asyncio.create_task(_admin_bot_supervisor(), name="embedded-admin-bot")
                log.info("Встроенный админ-бот запущен внутри процесса API.")
        try:
            yield
        finally:
            for t in (bot_task, admin_bot_task):
                if t is not None:
                    t.cancel()
                    try:
                        await t
                    except asyncio.CancelledError:
                        pass
            await router_inst.close()
            if db is None:
                db_inst.close()

    app = FastAPI(
        title="NO ITMO API",
        version="5.0.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.db = db_inst
    app.state.router = router_inst
    app.state.gateways = gw_inst
    app.state.treasury = treasury_inst

    def _extract_client_ip(request: Request) -> str:
        """Безопасно извлечь IP клиента (X-Real-IP или правый hop X-Forwarded-For от доверенного прокси)."""
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip[:64]
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            parts = [p.strip() for p in xff.split(",") if p.strip()]
            if parts:
                return parts[-1][:64]
        return (request.client.host if request.client else "unknown")[:64]

    async def _read_body_limited(request: Request, max_bytes: int) -> bytes:
        """Прочитать тело запроса с жёстким лимитом ДО буферизации в RAM (защита от OOM DoS)."""
        cl_raw = (request.headers.get("content-length") or "").strip()
        if cl_raw.isdigit() and int(cl_raw) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Размер запроса превышает допустимый лимит ({max(1, max_bytes // (1024 * 1024))} МБ).",
            )
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            if not chunk:
                continue
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Размер запроса превышает допустимый лимит ({max(1, max_bytes // (1024 * 1024))} МБ).",
                )
            chunks.append(chunk)
        return b"".join(chunks)

    @app.middleware("http")
    async def _security_headers_middleware(request: Request, call_next):
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        path = request.url.path
        if path == "/app" or path.startswith("/app/"):
            resp.headers.setdefault(
                "Content-Security-Policy",
                "frame-ancestors https://web.telegram.org https://*.telegram.org https://telegram.org https://t.me;",
            )
        elif path in ("/", "/tariffs", "/terms", "/privacy"):
            resp.headers.setdefault("X-Frame-Options", "DENY")
        return resp

    @app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception):
        log.exception("Необработанная ошибка API %s %s", request.method, request.url.path)
        fire_admin_error(
            "API 500",
            f"{request.method} {request.url.path}",
            f"{type(exc).__name__}: {exc}",
            dedupe_key=f"api500:{request.url.path}:{type(exc).__name__}",
            cooldown_sec=180.0,
            db=db_inst,
        )
        return JSONResponse(status_code=500, content={"detail": "Внутренняя ошибка сервера."})

    _ASSET_BUNDLE: dict[str, bytes] = {}
    _bundle_path = WEBAPP_DIR / "assets_bundle.json"
    if _bundle_path.is_file():
        try:
            _raw_b = json.loads(_bundle_path.read_text(encoding="utf-8"))
            for _k, _v in _raw_b.items():
                _ASSET_BUNDLE[str(_k)] = base64.b64decode(_v)
        except Exception:
            pass

    @app.get("/app/assets/{asset_name}", include_in_schema=False)
    async def _serve_webapp_asset(asset_name: str):
        safe_name = Path(asset_name).name
        if safe_name in ("styles.css", "app.js") and (WEBAPP_DIR / safe_name).is_file():
            return FileResponse(str(WEBAPP_DIR / safe_name), headers={"Cache-Control": "no-cache"})
        disk_asset = WEBAPP_DIR / "assets" / safe_name
        if disk_asset.is_file():
            return FileResponse(str(disk_asset), headers={"Cache-Control": "public, max-age=86400"})
        if safe_name in _ASSET_BUNDLE:
            mt = "font/ttf" if safe_name.endswith(".ttf") else "image/png" if safe_name.endswith(".png") else "application/octet-stream"
            return Response(content=_ASSET_BUNDLE[safe_name], media_type=mt, headers={"Cache-Control": "public, max-age=86400"})
        raise HTTPException(status_code=404, detail="Asset not found")

    def require_auth(
        authorization: str | None = Header(default=None),
        x_device_hwid: str | None = Header(default=None),
    ) -> tuple[str, str]:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(status_code=401, detail="Отсутствует лицензионный ключ.")
        key = authorization[7:].strip().upper()
        hwid = (x_device_hwid or "").strip()
        if not key or not hwid:
            raise HTTPException(status_code=401, detail="Не указан ключ или HWID устройства.")
        return key, hwid

    def require_admin(x_admin_secret: str | None = Header(default=None)) -> None:
        if not admin_secret or not x_admin_secret or not hmac.compare_digest(x_admin_secret, admin_secret):
            raise HTTPException(status_code=403, detail="Недостаточно прав.")

    def _public_license(lic: dict[str, Any]) -> dict[str, Any]:
        tg_uid = int(lic.get("tg_user_id") or 0)
        tg_u = db_inst.get_tg_user(tg_uid) if tg_uid > 0 else None
        return {
            "license_key": lic["license_key"],
            "tg_username": str((tg_u or {}).get("username") or ""),
            "tg_first_name": str((tg_u or {}).get("first_name") or ""),
            "plan": lic["plan"],
            "plan_title": PLANS.get(lic["plan"], {}).get("title", lic["plan"]),
            "credits_left": int(lic["credits_left"]),
            "pro_credits_left": int(lic["pro_credits_left"]),
            "ultra_credits_left": int(lic.get("ultra_credits_left", 0)),
            "expires_at": float(lic["expires_at"]),
            "max_devices": int(lic["max_devices"]),
            "devices_used": len(lic.get("devices") or []),
            "status": lic["status"],
            "expired": bool(lic.get("expired", False)),
            "allow_byok": bool(lic.get("allow_byok", False)),
            "pro_tier": str(lic.get("pro_tier") or "hydrogen"),
            "is_lifetime": bool(lic.get("is_lifetime", False)),
        }

    # -------------------------------------------------------------- Public endpoints

    @app.get("/")
    async def root(request: Request):
        accept = (request.headers.get("accept") or "").lower()
        if "text/html" in accept and "application/json" not in accept.split(",")[0]:
            return HTMLResponse(render_tariffs_html(), headers={"Cache-Control": "no-cache"})
        return {
            "ok": True,
            "service": "NO ITMO API",
            "version": "5.0.0",
            "webapp": "/app",
            "tariffs": "/tariffs",
            "terms": "/terms",
            "privacy": "/privacy",
        }

    @app.get("/privacy", include_in_schema=False)
    async def legal_privacy():
        return HTMLResponse(render_privacy_html(), headers={"Cache-Control": "no-cache"})

    @app.get("/terms", include_in_schema=False)
    async def legal_terms():
        return HTMLResponse(render_terms_html(), headers={"Cache-Control": "no-cache"})

    @app.get("/tariffs", include_in_schema=False)
    async def legal_tariffs():
        return HTMLResponse(render_tariffs_html(), headers={"Cache-Control": "no-cache"})

    @app.get("/app", include_in_schema=False)
    async def webapp_index():
        idx = WEBAPP_DIR / "index.html"
        if not idx.is_file():
            raise HTTPException(status_code=404, detail="WebApp не найден.")
        return HTMLResponse(idx.read_text(encoding="utf-8"), headers={"Cache-Control": "no-cache"})

    def require_webapp_user(
        x_telegram_init_data: str | None = Header(default=None, alias="X-Telegram-Init-Data"),
    ) -> dict[str, Any]:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        return verify_telegram_init_data(x_telegram_init_data or "", bot_token)

    _webapp_sub_cache: dict[tuple[str, int], tuple[bool, float]] = {}

    def _sub_required_detail(ch_cfg: dict[str, Any]) -> str:
        url = str(ch_cfg.get("url") or DEFAULT_REQUIRED_CHANNEL_URL).strip()
        title = str(ch_cfg.get("title") or "NO ITMO").strip()
        return (
            f"Для использования NO ITMO требуется подписка на Telegram-канал «{title}»: {url} — "
            "подпишитесь и повторите действие."
        )

    async def _check_webapp_subscription(uid: int, *, force: bool = False) -> tuple[bool, dict[str, Any]]:
        ch = resolve_required_channel(db_inst)
        if not ch["active"]:
            return True, ch
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not bot_token:
            return True, ch
        cache_key = (str(ch["chat_id"]), int(uid))
        now = time.monotonic()
        if not force:
            cached = _webapp_sub_cache.get(cache_key)
            if cached and cached[0] and now < cached[1]:
                return True, ch
        tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.get(
                f"{tg_base}/bot{bot_token}/getChatMember",
                params={"chat_id": str(ch["chat_id"]), "user_id": str(uid)},
                timeout=aiohttp.ClientTimeout(total=6),
            ) as resp:
                res = await resp.json(content_type=None)
        except Exception as exc:  # noqa: BLE001
            log.warning("Mini App ошибка getChatMember для uid=%s: %s", uid, exc)
            return True, ch
        if isinstance(res, dict) and res.get("ok"):
            r_obj = res.get("result") or {}
            subscribed = is_member_status_subscribed(str(r_obj.get("status") or ""), r_obj.get("is_member"))
            if subscribed:
                if len(_webapp_sub_cache) > 5000:
                    for k_old in [k for k, v in _webapp_sub_cache.items() if now >= v[1]]:
                        _webapp_sub_cache.pop(k_old, None)
                _webapp_sub_cache[cache_key] = (True, now + 10.0)
            else:
                _webapp_sub_cache.pop(cache_key, None)
            return subscribed, ch
        desc = str((res or {}).get("description") if isinstance(res, dict) else "").lower()
        if any(k in desc for k in ("user not found", "participant_id_invalid", "user_id_invalid")):
            _webapp_sub_cache.pop(cache_key, None)
            return False, ch
        log.warning("Mini App getChatMember отказ (%s) — мягкий режим.", desc[:160])
        return True, ch

    async def _require_channel_sub_for_uid(uid: int | None, *, force: bool = False) -> None:
        if not uid or int(uid) <= 0:
            return
        is_sub, ch_cfg = await _check_webapp_subscription(int(uid), force=force)
        if not is_sub:
            raise HTTPException(status_code=403, detail=_sub_required_detail(ch_cfg))

    async def _require_channel_sub_for_license(lic: dict[str, Any] | None, *, force: bool = False) -> None:
        if not lic:
            return
        tg_uid = int(lic.get("tg_user_id") or 0)
        if tg_uid > 0:
            await _require_channel_sub_for_uid(tg_uid, force=force)

    async def _send_tg_sub_prompt(uid: int, ch_cfg: dict[str, Any]) -> None:
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not bot_token or uid <= 0:
            return
        tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
        title = html.escape(str(ch_cfg.get("title") or "NO ITMO"))
        ch_url = str(ch_cfg.get("url") or DEFAULT_REQUIRED_CHANNEL_URL).strip()
        tg_payload = {
            "chat_id": int(uid),
            "text": (
                f"🔒 <b>Обязательная подписка на канал {title}</b>\n\n"
                "Для входа и продолжения работы в <b>NO ITMO</b> (включая уже зарегистрированные аккаунты) "
                "подпишитесь на наш Telegram-канал — затем нажмите <b>«✅ Проверить подписку»</b> или повторите вход в приложении."
            ),
            "parse_mode": "HTML",
            "reply_markup": {
                "inline_keyboard": [
                    [{"text": "📢 Подписаться на канал", "url": ch_url}],
                    [{"text": "✅ Проверить подписку", "callback_data": "check_sub"}],
                ]
            },
        }
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.post(
                f"{tg_base}/bot{bot_token}/sendMessage",
                json=tg_payload,
                timeout=aiohttp.ClientTimeout(total=6),
            ) as resp:
                res = await resp.json(content_type=None)
                if isinstance(res, dict) and res.get("ok"):
                    mid = int(((res.get("result") or {}).get("message_id")) or 0)
                    if mid > 0:
                        db_inst.add_bot_message(uid, mid)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось отправить напоминание о подписке uid=%s: %s", uid, exc)

    async def _notify_referral_reward_http(completed: dict[str, Any] | None) -> None:
        if not completed:
            return
        rr = completed.get("referral_reward")
        if not isinstance(rr, dict):
            return
        ref_uid = int(rr.get("referrer_tg_id") or 0)
        r_total = int(rr.get("reward_total") or 0)
        r_fast = int(rr.get("reward_fast") or 0)
        r_pro = int(rr.get("reward_pro") or 0)
        r_ultra = int(rr.get("reward_ultra") or 0)
        plan_title = html.escape(str(rr.get("plan_title") or rr.get("plan") or "тариф"))
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if ref_uid <= 0 or r_total <= 0 or not bot_token:
            return
        parts_r: list[str] = []
        if r_fast > 0:
            parts_r.append(f"+{r_fast} Fast")
        if r_pro > 0:
            parts_r.append(f"+{r_pro} Pro")
        if r_ultra > 0:
            parts_r.append(f"+{r_ultra} Ultra")
        detail_str = " · ".join(parts_r)
        bal_u = f" · Ultra: <b>{int(rr.get('new_ultra_credits_left') or 0)}</b>" if int(rr.get("new_ultra_credits_left") or 0) > 0 else ""
        tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
        msg_html = (
            "🎉 <b>Вам начислено +10% запросов по рефералке!</b>\n\n"
            f"• Друг оплатил: <b>{plan_title}</b>\n"
            f"• Ваша награда: <b>+{r_total} запросов</b> ({detail_str})\n"
            f"• Ваш баланс: Fast <b>{int(rr.get('new_credits_left') or 0)}</b> · Pro <b>{int(rr.get('new_pro_credits_left') or 0)}</b>{bal_u}\n\n"
            "Запросы уже начислены на ваш ключ — можно сразу решать в приложении!"
        )
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.post(
                f"{tg_base}/bot{bot_token}/sendMessage",
                json={"chat_id": ref_uid, "text": msg_html, "parse_mode": "HTML"},
                timeout=aiohttp.ClientTimeout(total=6),
            ) as resp:
                data = await resp.json(content_type=None)
                if isinstance(data, dict) and data.get("ok"):
                    mid = int(((data.get("result") or {}).get("message_id")) or 0)
                    if mid > 0:
                        db_inst.add_bot_message(ref_uid, mid)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось отправить реф-уведомление %s: %s", ref_uid, exc)

    async def _notify_buyer_payment_http(completed: dict[str, Any] | None, *, provider: str = "") -> None:
        if not completed:
            return
        buyer_uid = int(completed.get("tg_user_id") or 0)
        lic = completed.get("license")
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if buyer_uid <= 0 or not isinstance(lic, dict) or not bot_token:
            return
        plan_code = str(completed.get("plan") or lic.get("plan") or "")
        plan_title = html.escape(str(PLANS.get(plan_code, {}).get("title") or plan_code or "тариф"))
        key = html.escape(str(lic.get("license_key") or ""))
        u_left = int(lic.get("ultra_credits_left") or 0)
        ultra_line = f"\n💎 Ultra: <b>{u_left}</b>" if u_left > 0 else ""
        prov_lbl = {"platega": "СБП (Platega)", "cryptobot": "CryptoBot", "crystalpay": "CrystalPay"}.get(provider, provider or "онлайн")
        tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
        msg_html = (
            f"✅ <b>Оплата получена ({html.escape(prov_lbl)})!</b>\n\n"
            f"🔑 <b>Ваш ключ:</b> <code>{key}</code>\n"
            f"📦 Тариф: <b>{plan_title}</b>\n"
            f"⚡ Fast: <b>{int(lic.get('credits_left') or 0)}</b>\n"
            f"🧠 Pro: <b>{int(lic.get('pro_credits_left') or 0)}</b>{ultra_line}\n\n"
            "Доступ уже активен — можно сразу решать в приложении NO ITMO!"
        )
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.post(
                f"{tg_base}/bot{bot_token}/sendMessage",
                json={
                    "chat_id": buyer_uid,
                    "text": msg_html,
                    "parse_mode": "HTML",
                    "reply_markup": {
                        "inline_keyboard": [
                            [{"text": "👤 Личный кабинет", "callback_data": "cabinet_menu"}],
                            [{"text": "📥 Скачать приложение", "callback_data": "download_app"}],
                        ]
                    },
                },
                timeout=aiohttp.ClientTimeout(total=6),
            ) as resp:
                data = await resp.json(content_type=None)
                if isinstance(data, dict) and data.get("ok"):
                    mid = int(((data.get("result") or {}).get("message_id")) or 0)
                    if mid > 0:
                        db_inst.add_bot_message(buyer_uid, mid)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось отправить уведомление об оплате покупателю %s: %s", buyer_uid, exc)

    @app.get("/v1/webapp/bootstrap")
    async def webapp_bootstrap(
        request: Request,
        check_sub: int = 0,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        uname = str(tg_user.get("username") or "").strip()
        fname = str(tg_user.get("first_name") or "").strip()
        db_inst.upsert_tg_user(uid, uname, fname)
        if uname.lstrip("@").lower() in get_admin_usernames():
            register_admin_tg_id(db_inst, uid)
        is_sub, ch_cfg = await _check_webapp_subscription(uid, force=True)
        lic = db_inst.get_user_license(uid) if is_sub else None
        pctx = db_inst.get_user_pricing_context(uid)
        active_disc = pctx["discount"]
        bot_u = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@")
        ref_stats = db_inst.get_referral_stats(uid, bot_username=bot_u)
        public_plans = {
            code: {
                "code": code,
                **spec,
                **apply_discount_to_plan(
                    code,
                    spec,
                    active_disc,
                    ref_welcome_pct=pctx["ref_welcome_pct"],
                    ref_bonus_rub=pctx["ref_bonus_rub"],
                ),
            }
            for code, spec in PLANS.items()
            if is_plan_purchasable(code)
        }
        pub_base = (
            os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
            or str(request.base_url).rstrip("/")
        )
        devices_list = [
            {
                "device_name": str(d.get("device_name") or "ПК"),
                "hwid_short": str(d.get("hwid") or "")[:8],
                "last_seen": float(d.get("last_seen") or 0.0),
            }
            for d in (lic.get("devices") or [])
        ] if lic else []
        return {
            "ok": True,
            "user": {
                "id": uid,
                "username": uname,
                "first_name": fname,
            },
            "has_used_trial": db_inst.has_used_trial(uid),
            "license": _public_license(lic) if (is_sub and lic) else None,
            "devices": devices_list if is_sub else [],
            "pending_logins": db_inst.get_pending_tg_auth_requests(uid) if is_sub else [],
            "byok_hosts": {
                "gemini": f"{pub_base}/byok/gemini",
                "openrouter": f"{pub_base}/byok/openrouter/v1",
                "openai": f"{pub_base}/byok/openai/v1",
                "ping": f"{pub_base}/v1/byok/ping",
            },
            "plans": public_plans,
            "seasonal_sale": get_active_seasonal_sale(),
            "byok_plan_enabled": BYOK_PLAN_ENABLED,
            "macos_download_enabled": MACOS_DOWNLOAD_ENABLED,
            "active_discount": active_disc,
            "referral": ref_stats,
            "api_url": pub_base,
            **{
                "download_url": (dl := resolve_download_links(db_inst))["win_setup"],
                "download_url_win": dl["win_setup"],
                "download_url_win_zip": dl["win_zip"],
                "download_url_mac": dl["mac_arm_dmg"],
                "download_url_mac_arm_dmg": dl["mac_arm_dmg"],
                "download_url_mac_arm_pkg": dl["mac_arm_pkg"],
                "download_url_mac_intel_dmg": dl["mac_intel_dmg"],
                "download_url_mac_intel_pkg": dl["mac_intel_pkg"],
                "download_win_tg_file": bool(dl["win_file_id"]),
                "download_mac_tg_file": bool(dl["mac_file_id"]),
            },
            "bot_username": os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@"),
            "tickets": db_inst.list_user_tickets(uid) if is_sub else [],
            "legal": get_support_config(),
            "platega_enabled": gw_inst.platega.enabled,
            "crystalpay_enabled": False,
            "sbp_available": True,
            "sbp_live": gw_inst.platega.enabled,
            "sbp_provider": "platega" if gw_inst.platega.enabled else "sbp_stub",
            "cryptobot_enabled": gw_inst.cryptobot.enabled,
            "stars_enabled": bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()),
            "sub_required": not is_sub,
            "sub_channel_url": ch_cfg["url"],
            "sub_channel_title": ch_cfg["title"],
        }

    @app.post("/v1/webapp/auth_decision")
    async def webapp_auth_decision(
        req: WebAppAuthDecisionRequest,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        db_inst.upsert_tg_user(uid, str(tg_user.get("username") or ""), str(tg_user.get("first_name") or ""))
        if req.action == "approve":
            is_sub, _ch = await _check_webapp_subscription(uid)
            if not is_sub:
                raise HTTPException(status_code=403, detail="Сначала подпишитесь на Telegram-канал NO ITMO.")
            ok, msg, data = db_inst.approve_tg_auth_request(req.request_id, uid)
            if not ok:
                raise HTTPException(status_code=400, detail=msg)
            lic = data["license"] if data else db_inst.get_user_license(uid)
            return {
                "ok": True,
                "message": msg,
                "license": _public_license(lic) if lic else None,
                "pending_logins": db_inst.get_pending_tg_auth_requests(uid),
            }
        ok, msg = db_inst.reject_tg_auth_request(req.request_id, uid)
        if not ok:
            raise HTTPException(status_code=400, detail=msg)
        return {
            "ok": True,
            "message": msg,
            "pending_logins": db_inst.get_pending_tg_auth_requests(uid),
        }

    @app.post("/v1/webapp/trial")
    async def webapp_trial(tg_user: dict[str, Any] = Depends(require_webapp_user)) -> dict[str, Any]:
        uid = int(tg_user["id"])
        is_sub, _ch = await _check_webapp_subscription(uid)
        if not is_sub:
            raise HTTPException(status_code=403, detail="Сначала подпишитесь на Telegram-канал NO ITMO.")
        ok_t, msg_t, lic = db_inst.claim_trial(uid)
        if not ok_t or not lic:
            code_t = 403 if "заблокирован" in msg_t.lower() else 400
            raise HTTPException(status_code=code_t, detail=msg_t)
        return {"ok": True, "license": _public_license(lic)}

    @app.post("/v1/webapp/reset_hwid")
    async def webapp_reset_hwid(tg_user: dict[str, Any] = Depends(require_webapp_user)) -> dict[str, Any]:
        uid = int(tg_user["id"])
        db_inst.upsert_tg_user(
            uid,
            str(tg_user.get("username") or "").strip(),
            str(tg_user.get("first_name") or "").strip(),
        )
        await _require_channel_sub_for_uid(uid)
        lic = db_inst.get_user_license(uid)
        if not lic:
            raise HTTPException(status_code=404, detail="Активный ключ не найден.")
        ok, text = db_inst.reset_devices(lic["license_key"], cooldown_sec=24 * 3600)
        if not ok:
            raise HTTPException(status_code=429, detail=text)
        return {"ok": True, "message": text}

    @app.get("/v1/webapp/tickets")
    async def webapp_tickets(tg_user: dict[str, Any] = Depends(require_webapp_user)) -> dict[str, Any]:
        uid = int(tg_user["id"])
        db_inst.upsert_tg_user(
            uid,
            str(tg_user.get("username") or "").strip(),
            str(tg_user.get("first_name") or "").strip(),
        )
        await _require_channel_sub_for_uid(uid)
        return {"ok": True, "tickets": db_inst.list_user_tickets(uid)}

    _ticket_rate: dict[int, deque[float]] = {}

    @app.post("/v1/webapp/ticket")
    async def webapp_create_ticket(
        req: WebAppTicketRequest,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        db_inst.upsert_tg_user(
            uid,
            str(tg_user.get("username") or "").strip(),
            str(tg_user.get("first_name") or "").strip(),
        )
        await _require_channel_sub_for_uid(uid)
        now_m = time.monotonic()
        if len(_ticket_rate) > 5000:
            stale_u = [k for k, dq in _ticket_rate.items() if not dq or now_m - dq[-1] > 3600.0]
            for k in stale_u:
                _ticket_rate.pop(k, None)
        dq = _ticket_rate.setdefault(uid, deque())
        while dq and now_m - dq[0] > 3600.0:
            dq.popleft()
        if dq and now_m - dq[-1] < 20.0:
            raise HTTPException(status_code=429, detail="Подождите 20 секунд перед отправкой нового обращения.")
        if len(dq) >= 5:
            raise HTTPException(status_code=429, detail="Лимит обращений (5 в час). Дождитесь ответа по открытым тикетам.")
        dq.append(now_m)

        uname = str(tg_user.get("username") or "").strip()
        fname = str(tg_user.get("first_name") or "").strip()
        db_inst.upsert_tg_user(uid, uname, fname)
        if uname.lstrip("@").lower() in get_admin_usernames():
            register_admin_tg_id(db_inst, uid)
        ticket = db_inst.create_ticket(uid, uname, req.message)

        # Мгновенно отправляем тикет в отдельный админ-бот с кнопками ответа и закрытия (всем создателям)
        await notify_admin_ticket(ticket, lic=db_inst.get_user_license(uid), source="Mini App", db=db_inst)

        return {"ok": True, "ticket": ticket, "tickets": db_inst.list_user_tickets(uid)}

    @app.post("/v1/webapp/promo")
    async def webapp_redeem_promo(
        req: WebAppPromoRequest,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        is_sub, _ch = await _check_webapp_subscription(uid)
        if not is_sub:
            raise HTTPException(status_code=403, detail="Сначала подпишитесь на Telegram-канал NO ITMO.")
        uname = str(tg_user.get("username") or "").strip()
        fname = str(tg_user.get("first_name") or "").strip()
        db_inst.upsert_tg_user(uid, uname, fname)
        if uname.lstrip("@").lower() in get_admin_usernames():
            register_admin_tg_id(db_inst, uid)
        ok, msg, res = db_inst.redeem_promo_code(uid, req.code)
        if not ok or not res:
            raise HTTPException(status_code=400, detail=msg)
        try:
            await notify_admin_promo_redemption(
                tg_user_id=uid,
                result=res,
                source="Mini App",
                username=uname,
                first_name=fname,
                db=db_inst,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось уведомить админа о промокоде (Mini App): %s", exc)
        return {
            "ok": True,
            "kind": res["kind"],
            "code": res["code"],
            "message": msg,
            "license": _public_license(res["license"]) if res.get("license") else None,
            "discount": res.get("discount"),
        }

    @app.post("/v1/webapp/buy")
    async def webapp_buy(
        req: WebAppBuyRequest,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        db_inst.upsert_tg_user(
            uid,
            str(tg_user.get("username") or "").strip(),
            str(tg_user.get("first_name") or "").strip(),
        )
        await _require_channel_sub_for_uid(uid)
        if db_inst.is_user_banned(uid):
            raise HTTPException(status_code=403, detail="Аккаунт заблокирован. Обратитесь в поддержку.")
        code = req.plan
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code):
            raise HTTPException(status_code=404, detail="Тариф временно недоступен.")
        eff = db_inst.price_plan_for_user(uid, code)
        eff_rub = int(eff["price_rub"])
        eff_usdt = float(eff["price_usdt"])
        eff_stars = int(eff["price_stars"])
        ref_used = int(eff["ref_bonus_applied_rub"])
        title_suffix = f" (-{eff['discount_pct']}%)" if eff["discount_pct"] > 0 else ""

        if req.provider == "ref_bonus" or eff.get("free_by_ref_bonus"):
            ok_rb, msg_rb, comp_rb = db_inst.redeem_plan_with_referral_bonus(uid, code)
            if not ok_rb or not comp_rb:
                raise HTTPException(status_code=400, detail=msg_rb)
            return {
                "ok": True,
                "provider": "ref_bonus",
                "paid": True,
                "message": msg_rb,
                "license": _public_license(comp_rb["license"]),
            }

        if req.provider in ("sbp", "platega"):
            if gw_inst.platega.enabled:
                try:
                    inv = await gw_inst.platega.create_invoice(
                        float(eff_rub),
                        f"NO ITMO — {p['title']}{title_suffix}",
                        payload=f"{uid}:{code}",
                        payment_method=2,
                    )
                except Exception as exc:
                    fire_admin_error(
                        "Оплата",
                        f"Ошибка создания счёта Platega ({code})",
                        mask_secrets(str(exc)),
                        dedupe_key="pay_create:platega",
                        cooldown_sec=180.0,
                        db=db_inst,
                    )
                    raise HTTPException(status_code=502, detail="Не удалось создать счёт СБП. Попробуйте позже.") from exc
                inv_id = str(inv["invoice_id"])
                pay_url = str(inv["pay_url"])
                db_inst.create_payment(
                    inv_id,
                    "platega",
                    uid,
                    code,
                    float(eff_rub),
                    "RUB",
                    ref_bonus_used=ref_used,
                    paid_rub_equiv=eff_rub,
                )
                return {
                    "ok": True,
                    "stub": False,
                    "provider": "platega",
                    "invoice_id": inv_id,
                    "pay_url": pay_url,
                    "price_rub": eff_rub,
                    "discount_pct": eff["discount_pct"],
                }
            return {
                "ok": True,
                "stub": True,
                "provider": "sbp",
                "plan": code,
                "title": p["title"],
                "price_rub": eff_rub,
                "discount_pct": eff["discount_pct"],
                "message": (
                    "Оплата через СБП временно недоступна — платёжная система проходит подключение. "
                    "Реальная транзакция не выполняется."
                ),
            }

        if req.provider == "cryptobot":
            if not gw_inst.cryptobot.enabled:
                raise HTTPException(status_code=503, detail="Оплата через @CryptoBot не настроена.")
            try:
                inv = await gw_inst.cryptobot.create_invoice(
                    eff_usdt,
                    f"NO ITMO — {p['title']}{title_suffix}",
                    payload=f"{uid}:{code}",
                )
            except Exception as exc:
                fire_admin_error(
                    "Оплата",
                    f"Ошибка создания счёта CryptoBot ({code})",
                    mask_secrets(str(exc)),
                    dedupe_key="pay_create:cryptobot",
                    cooldown_sec=180.0,
                    db=db_inst,
                )
                raise HTTPException(status_code=502, detail="Не удалось создать счёт @CryptoBot. Попробуйте позже.") from exc
            inv_id = str(inv["invoice_id"])
            pay_url = inv.get("bot_invoice_url") or inv.get("pay_url") or ""
            db_inst.create_payment(
                inv_id,
                "cryptobot",
                uid,
                code,
                eff_usdt,
                "USDT",
                ref_bonus_used=ref_used,
                paid_rub_equiv=eff_rub,
            )
            return {
                "ok": True,
                "provider": "cryptobot",
                "invoice_id": inv_id,
                "pay_url": pay_url,
                "price_usdt": eff_usdt,
                "discount_pct": eff["discount_pct"],
            }

        # Telegram Stars: генерируем нативную ссылку createInvoiceLink для tg.openInvoice()
        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not bot_token:
            raise HTTPException(status_code=503, detail="TELEGRAM_BOT_TOKEN не настроен.")
        stars_amount = eff_stars
        if stars_amount <= 0:
            raise HTTPException(status_code=400, detail="Оплата Stars недоступна для этого тарифа.")
        desc = (
            "Бессрочный доступ «Свой API» + РФ-хост без VPN (до 2 ПК) + гайд бесплатного Google Gemini API"
            if code == "byok"
            else (
                f"+{p['ultra_credits']} Ultra-разборов Gemini 4 Carbon ({p['days']} дн.)"
                if code == "pack_ultra"
                else (
                    f"{p['credits']} Fast + {p['pro_credits']} Pro + {p['ultra_credits']} Ultra ({p['days']} дн.)"
                    if p.get("ultra_credits", 0) > 0
                    else f"{p['credits']} Fast + {p['pro_credits']} Pro решений ({p['days']} дн.)"
                )
            )
        )
        tg_url = f"https://api.telegram.org/bot{bot_token}/createInvoiceLink"
        body = {
            "title": f"NO ITMO — {p['title']}{title_suffix}",
            "description": desc,
            "payload": f"stars:{uid}:{code}:{ref_used}:{eff_rub}",
            "currency": "XTR",
            "prices": [{"label": p["title"], "amount": stars_amount}],
        }
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.post(
                tg_url, json=body, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                res = await resp.json(content_type=None)
        except Exception as exc:
            fire_admin_error(
                "Оплата",
                f"Ошибка Telegram Stars createInvoiceLink ({code})",
                mask_secrets(str(exc)),
                dedupe_key="pay_create:stars",
                cooldown_sec=180.0,
                db=db_inst,
            )
            raise HTTPException(status_code=502, detail="Не удалось создать счёт Telegram Stars. Попробуйте позже.") from exc
        if not res.get("ok") or not res.get("result"):
            desc_s = str(res.get("description") or "Не удалось создать счёт Stars.")
            fire_admin_error(
                "Оплата",
                f"Отказ Telegram Stars ({code})",
                desc_s,
                dedupe_key="pay_create:stars_err",
                cooldown_sec=180.0,
                db=db_inst,
            )
            raise HTTPException(status_code=502, detail=desc_s)
        return {"ok": True, "provider": "stars", "invoice_link": res["result"], "price_stars": stars_amount, "discount_pct": eff["discount_pct"]}

    @app.post("/v1/webapp/check_invoice")
    async def webapp_check_invoice(
        req: WebAppCheckInvoiceRequest,
        tg_user: dict[str, Any] = Depends(require_webapp_user),
    ) -> dict[str, Any]:
        uid = int(tg_user["id"])
        pay_row = db_inst.get_payment(req.invoice_id)
        if not pay_row or int(pay_row.get("tg_user_id") or 0) != uid:
            raise HTTPException(status_code=403, detail="Счёт не найден или принадлежит другому пользователю.")
        if pay_row.get("status") == "paid":
            lic = db_inst.get_user_license(uid)
            return {"ok": True, "paid": True, "license": _public_license(lic) if lic else None}

        prov = str(pay_row["provider"])
        try:
            if prov == "platega":
                if not gw_inst.platega.enabled:
                    raise HTTPException(status_code=503, detail="Platega не настроена.")
                status = await gw_inst.platega.get_invoice_status(req.invoice_id)
            elif prov == "crystalpay":
                if not gw_inst.crystalpay.enabled:
                    raise HTTPException(status_code=503, detail="CrystalPay не настроен.")
                status = await gw_inst.crystalpay.get_invoice_status(req.invoice_id)
            else:
                if not gw_inst.cryptobot.enabled:
                    raise HTTPException(status_code=503, detail="CryptoBot не настроен.")
                status = await gw_inst.cryptobot.get_invoice_status(req.invoice_id)
        except HTTPException:
            raise
        except Exception as exc:
            fire_admin_error(
                "Оплата",
                f"Ошибка проверки счёта ({prov})",
                mask_secrets(str(exc)),
                dedupe_key=f"pay_check:{prov}",
                cooldown_sec=180.0,
                db=db_inst,
            )
            raise HTTPException(status_code=502, detail="Не удалось проверить статус оплаты. Попробуйте позже.") from exc

        if status != "paid":
            return {"ok": True, "paid": False, "status": status}
        completed = db_inst.complete_payment(req.invoice_id, expected_provider=prov)
        if completed is not None:
            await treasury_inst.on_payment_completed(completed, provider=prov)
            await _notify_referral_reward_http(completed)
        lic = completed["license"] if completed else db_inst.get_user_license(uid)
        return {"ok": True, "paid": True, "license": _public_license(lic) if lic else None}

    _sbp_checkout_rate: dict[str, float] = {}

    @app.post("/v1/checkout/sbp")
    async def public_checkout_sbp(req: PublicSbpCheckoutRequest, request: Request) -> dict[str, Any]:
        """Публичный шаг оплаты СБП на витрине сайта (/ и /tariffs): реальная Platega или заглушка до подключения."""
        client_ip = _extract_client_ip(request)
        now_m = time.monotonic()
        if len(_sbp_checkout_rate) > 5000:
            cutoff = now_m - 60.0
            for ip_k in [k for k, ts in _sbp_checkout_rate.items() if ts < cutoff]:
                _sbp_checkout_rate.pop(ip_k, None)
        if now_m - _sbp_checkout_rate.get(client_ip, 0.0) < 1.5:
            raise HTTPException(status_code=429, detail="Слишком частые запросы. Подождите пару секунд.")
        _sbp_checkout_rate[client_ip] = now_m

        code = req.plan.strip()
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code):
            raise HTTPException(status_code=404, detail="Тариф временно недоступен.")
        if gw_inst.platega.enabled:
            uname = req.tg_username.strip().lstrip("@")
            if not uname:
                bot_u = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@")
                raise HTTPException(
                    status_code=400,
                    detail=f"Укажите ваш Telegram @username (предварительно нажмите /start в @{bot_u}), чтобы доступ привязался к вашему аккаунту.",
                )
            u_row = db_inst.find_tg_user(uname)
            if not u_row or int(u_row.get("tg_user_id") or 0) <= 0:
                bot_u = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@")
                raise HTTPException(
                    status_code=400,
                    detail=f"Пользователь @{uname} ещё не запускал @{bot_u}. Сначала нажмите /start в боте и повторите оплату.",
                )
            tg_uid = int(u_row["tg_user_id"])
            if db_inst.is_user_banned(tg_uid):
                raise HTTPException(status_code=403, detail="Аккаунт заблокирован. Обратитесь в поддержку.")
            eff_pub = db_inst.price_plan_for_user(tg_uid, code)
            pub_rub = int(eff_pub["price_rub"])
            pub_tag = f" (-{eff_pub['discount_pct']}%)" if eff_pub["discount_pct"] > 0 else ""
            try:
                inv = await gw_inst.platega.create_invoice(
                    float(pub_rub),
                    f"NO ITMO — {p['title']}{pub_tag}",
                    payload=f"{tg_uid}:{code}",
                    payment_method=2,
                )
            except Exception as exc:
                log.warning("Ошибка Platega checkout/sbp: %s", mask_secrets(str(exc)))
                raise HTTPException(status_code=502, detail="Не удалось создать счёт СБП. Попробуйте позже.") from exc
            inv_id = str(inv["invoice_id"])
            pay_url = str(inv["pay_url"])
            db_inst.create_payment(inv_id, "platega", tg_uid, code, float(pub_rub), "RUB", paid_rub_equiv=pub_rub)
            return {
                "ok": True,
                "stub": False,
                "provider": "platega",
                "invoice_id": inv_id,
                "pay_url": pay_url,
                "plan": code,
                "title": p["title"],
                "price_rub": int(p["price_rub"]),
            }
        return {
            "ok": True,
            "stub": True,
            "provider": "sbp",
            "plan": code,
            "title": p["title"],
            "price_rub": int(p["price_rub"]),
            "message": (
                "Оплата через СБП временно недоступна — платёжная система проходит подключение. "
                "Реальная транзакция не выполняется."
            ),
        }

    @app.get("/v1/health")
    async def health() -> dict[str, Any]:
        return {"ok": True, "version": "5.0.0", "ts": int(time.time())}

    @app.post("/v1/auth/activate")
    async def activate(req: ActivateRequest) -> dict[str, Any]:
        lic_pre = db_inst.get_license(req.license_key)
        if lic_pre is not None:
            await _require_channel_sub_for_license(lic_pre, force=True)
        ok, err, lic = db_inst.activate_device(req.license_key, req.hwid, req.device_name)
        if not ok or lic is None:
            raise HTTPException(status_code=403, detail=err)
        return {"ok": True, "license": _public_license(lic)}

    _tg_auth_rate: dict[str, float] = {}
    _tg_auth_ip_rate: dict[str, deque[float]] = {}
    _tg_auth_push_window: dict[str, deque[float]] = {}

    @app.post("/v1/auth/tg/start")
    async def tg_auth_start(req: TgAuthStartRequest, request: Request) -> dict[str, Any]:
        """Начать беспарольный вход по Telegram @username / ID с подтверждением в @no_itmo_bot."""
        raw_user = req.username.strip().lstrip("@")
        if not raw_user:
            raise HTTPException(status_code=400, detail="Укажите свой Telegram @username или ID.")
        rate_key = raw_user.lower()
        now_m = time.monotonic()
        client_ip = _extract_client_ip(request)
        if len(_tg_auth_ip_rate) > 5000:
            for ip_k in [k for k, dq in _tg_auth_ip_rate.items() if not dq or now_m - dq[-1] > 120.0]:
                _tg_auth_ip_rate.pop(ip_k, None)
        ip_dq = _tg_auth_ip_rate.setdefault(client_ip, deque())
        while ip_dq and now_m - ip_dq[0] > 60.0:
            ip_dq.popleft()
        if len(ip_dq) >= 20:
            raise HTTPException(status_code=429, detail="Слишком много попыток входа. Подождите минуту.")
        ip_dq.append(now_m)

        if len(_tg_auth_rate) > 5000:
            cutoff = now_m - 60.0
            for k_old in [k for k, ts in _tg_auth_rate.items() if ts < cutoff]:
                _tg_auth_rate.pop(k_old, None)
        if now_m - _tg_auth_rate.get(rate_key, 0.0) < 4.0:
            raise HTTPException(status_code=429, detail="Запрос уже отправлен. Проверьте Telegram-бота.")
        _tg_auth_rate[rate_key] = now_m

        if len(_tg_auth_push_window) > 5000:
            for u_k in [k for k, dq in _tg_auth_push_window.items() if not dq or now_m - dq[-1] > 300.0]:
                _tg_auth_push_window.pop(u_k, None)
        push_dq = _tg_auth_push_window.setdefault(rate_key, deque())
        while push_dq and now_m - push_dq[0] > 300.0:
            push_dq.popleft()
        if len(push_dq) >= 6:
            raise HTTPException(status_code=429, detail="Слишком много запросов на вход для этого аккаунта. Подождите пару минут.")
        push_dq.append(now_m)

        clean_dev = "".join(ch for ch in (req.device_name or "Windows PC") if ch.isprintable() and ch not in "\r\n\t").strip()[:60] or "Windows PC"

        user = db_inst.find_tg_user(raw_user)
        if user:
            uid_found = int(user["tg_user_id"])
            is_sub, ch_cfg = await _check_webapp_subscription(uid_found, force=True)
            if not is_sub:
                await _send_tg_sub_prompt(uid_found, ch_cfg)
                raise HTTPException(status_code=403, detail=_sub_required_detail(ch_cfg))
            existing_lic = db_inst.get_user_license(uid_found)
            if existing_lic is not None:
                if existing_lic.get("status") != "active":
                    raise HTTPException(
                        status_code=403,
                        detail="Ключ заблокирован. Обратитесь в поддержку в @no_itmo_bot.",
                    )
                if existing_lic.get("expired"):
                    raise HTTPException(
                        status_code=403,
                        detail="Срок действия подписки истёк. Продлите тариф или введите промокод в @no_itmo_bot (раздел «Шоп»).",
                    )
        auth_req = db_inst.create_tg_auth_request(
            tg_user_id=int(user["tg_user_id"]) if user else None,
            username=raw_user,
            hwid=req.hwid,
            device_name=clean_dev,
            ttl_sec=300,
        )
        bot_username = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@")
        deep_link = f"https://t.me/{bot_username}?start=login_{auth_req['request_id']}"
        delivery = "deeplink"

        bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if user and bot_token:
            uid = int(user["tg_user_id"])
            dev_label = html.escape(clean_dev)
            msg_text = (
                "<b>🔐 Запрос входа в NO ITMO</b>\n\n"
                f"💻 Устройство: <b>{dev_label}</b>\n"
                f"🔢 Код проверки: <code>{auth_req['code']}</code>\n\n"
                "Если это вы — подтвердите вход кнопкой ниже:"
            )
            tg_payload = {
                "chat_id": uid,
                "text": msg_text,
                "parse_mode": "HTML",
                "reply_markup": {
                    "inline_keyboard": [
                        [
                            {"text": "✅ Подтвердить вход", "callback_data": f"auth_ok:{auth_req['request_id']}"},
                            {"text": "❌ Отклонить", "callback_data": f"auth_no:{auth_req['request_id']}"},
                        ]
                    ]
                },
            }
            try:
                await router_inst.start()
                assert router_inst._session is not None
                async with router_inst._session.post(
                    f"https://api.telegram.org/bot{bot_token}/sendMessage",
                    json=tg_payload,
                    timeout=aiohttp.ClientTimeout(total=10),
                ) as resp:
                    res = await resp.json()
                    if res.get("ok"):
                        delivery = "push"
                        mid = int((res.get("result") or {}).get("message_id") or 0)
                        if mid > 0:
                            db_inst.add_bot_message(uid, mid)
            except Exception as exc:
                log.warning("Не удалось отправить push-подтверждение в TG: %s", exc)

        return {
            "ok": True,
            "request_id": auth_req["request_id"],
            "code": auth_req["code"],
            "delivery": delivery,
            "deep_link": deep_link,
            "bot_username": bot_username,
            "expires_in": 300,
        }

    @app.get("/v1/auth/tg/poll")
    async def tg_auth_poll(request_id: str, hwid: str) -> dict[str, Any]:
        req_row = db_inst.get_tg_auth_request(request_id)
        if not req_row or req_row["hwid"] != hwid.strip():
            raise HTTPException(status_code=404, detail="Запрос на вход не найден.")
        status = str(req_row["status"])
        out: dict[str, Any] = {
            "ok": True,
            "status": status,
            "code": req_row["code"],
            "error": str(req_row.get("error_msg") or ""),
        }
        if status == "approved" and req_row.get("license_key"):
            lic = db_inst.get_license(str(req_row["license_key"]))
            if lic:
                out["license"] = _public_license(lic)
            if req_row.get("tg_user_id"):
                u = db_inst.get_tg_user(int(req_row["tg_user_id"]))
                if u:
                    out["tg_user"] = {
                        "id": int(u["tg_user_id"]),
                        "username": str(u.get("username") or ""),
                        "first_name": str(u.get("first_name") or ""),
                    }
        return out

    # -------------------------------------------------------------- BYOK RF-Host Proxy (без VPN в РФ)

    @app.get("/v1/byok/ping")
    async def byok_ping(request: Request) -> dict[str, Any]:
        """Проверка доступности и пинга нашего РФ-хоста до Google Gemini API (без VPN)."""
        pub_base = (
            os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
            or str(request.base_url).rstrip("/")
        )
        t0 = time.monotonic()
        google_ok = False
        try:
            await router_inst.start()
            assert router_inst._session is not None
            async with router_inst._session.get(
                "https://generativelanguage.googleapis.com/$discovery/rest?version=v1beta",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as resp:
                google_ok = resp.status < 500
        except Exception:
            google_ok = False
        rtt_ms = int((time.monotonic() - t0) * 1000)
        return {
            "ok": True,
            "rf_no_vpn": True,
            "google_reachable": google_ok,
            "rtt_ms": rtt_ms,
            "gemini_host": f"{pub_base}/byok/gemini",
            "openrouter_host": f"{pub_base}/byok/openrouter/v1",
            "openai_host": f"{pub_base}/byok/openai/v1",
        }

    async def _require_byok_headers(
        x_license_key: str | None = Header(default=None, alias="X-License-Key"),
        x_device_hwid: str | None = Header(default=None, alias="X-Device-HWID"),
        authorization: str | None = Header(default=None),
    ) -> tuple[str, str]:
        lic_key = (x_license_key or "").strip().upper()
        if not lic_key and authorization and authorization.lower().startswith("bearer "):
            cand = authorization[7:].strip().upper()
            if cand.startswith(("SL-", "NOITMO-")):
                lic_key = cand
        hwid = (x_device_hwid or "").strip()
        if not lic_key or not hwid:
            raise HTTPException(
                status_code=401,
                detail="Для РФ-хоста API требуются заголовки X-License-Key и X-Device-HWID (тариф «Свой API»).",
            )
        ok, err, _lic = db_inst.check_byok_proxy_access(lic_key, hwid)
        if not ok:
            code = 429 if "частые" in err.lower() else 403
            raise HTTPException(status_code=code, detail=err)
        await _require_channel_sub_for_license(_lic)
        return lic_key, hwid

    _MAX_PROXY_REQ_BYTES = 25 * 1024 * 1024
    _MAX_PROXY_RESP_BYTES = 10 * 1024 * 1024

    def _validate_proxy_subpath(subpath: str, raw_url_path: str, allowed_prefixes: tuple[str, ...], err_msg: str) -> str:
        clean = subpath.lstrip("/")
        low_sub = clean.lower()
        low_raw = raw_url_path.lower()
        decoded = unquote(clean)
        bad_tokens = ("..", "?", "#", "\\", "%2e", "%2f", "%5c", "%3f", "%23", "%25")
        if (
            any(tok in low_sub for tok in bad_tokens)
            or any(tok in low_raw for tok in ("%2e", "%5c", "%3f", "%23", "%25", ".."))
            or any(tok in decoded for tok in ("..", "?", "#", "\\"))
            or not any(clean.startswith(p) for p in allowed_prefixes)
        ):
            raise HTTPException(status_code=400, detail=err_msg)
        return clean

    async def _proxy_stream(
        *,
        method: str,
        target_url: str,
        params: list[tuple[str, str]],
        headers: dict[str, str],
        body: bytes,
    ):
        if len(body) > _MAX_PROXY_REQ_BYTES:
            raise HTTPException(status_code=413, detail="Размер запроса превышает допустимый лимит (25 МБ).")
        await router_inst.start()
        assert router_inst._session is not None
        timeout = aiohttp.ClientTimeout(total=None, connect=12, sock_connect=12, sock_read=60)
        try:
            resp = await router_inst._session.request(
                method,
                target_url,
                params=params or None,
                headers=headers,
                data=body if body else None,
                timeout=timeout,
                allow_redirects=False,
            )
        except (TimeoutError, asyncio.TimeoutError) as exc:
            log.warning("Таймаут РФ-хоста: %s", mask_secrets(str(exc)))
            raise HTTPException(status_code=504, detail="Таймаут РФ-хоста при обращении к апстриму.") from exc
        except aiohttp.ClientError as exc:
            log.warning("Сбой соединения РФ-хоста: %s", mask_secrets(str(exc)))
            raise HTTPException(status_code=502, detail="Ошибка соединения РФ-хоста с апстримом.") from exc

        ctype = resp.headers.get("Content-Type", "application/json")
        if resp.status >= 400 or "text/event-stream" not in ctype.lower():
            try:
                raw = await resp.content.read(_MAX_PROXY_RESP_BYTES + 1)
                if len(raw) > _MAX_PROXY_RESP_BYTES:
                    raise HTTPException(status_code=502, detail="Ответ апстрима превышает лимит размера (10 МБ).")
                status = resp.status
            except (TimeoutError, asyncio.TimeoutError) as exc:
                log.warning("Таймаут чтения ответа РФ-хоста: %s", mask_secrets(str(exc)))
                raise HTTPException(status_code=504, detail="Таймаут чтения ответа апстрима.") from exc
            except aiohttp.ClientError as exc:
                log.warning("Сбой чтения ответа РФ-хоста: %s", mask_secrets(str(exc)))
                raise HTTPException(status_code=502, detail="Ошибка чтения ответа апстрима.") from exc
            finally:
                resp.release()
            return Response(content=raw, status_code=status, media_type=ctype.split(";")[0])

        async def _gen():
            try:
                async for chunk in resp.content.iter_any():
                    if chunk:
                        yield chunk
            except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as exc:
                log.warning("BYOK SSE оборван на апстриме: %s", exc)
            finally:
                resp.release()

        return StreamingResponse(
            _gen(),
            status_code=resp.status,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.api_route("/byok/gemini/{subpath:path}", methods=["GET", "POST"])
    async def byok_proxy_gemini(
        subpath: str,
        request: Request,
        _byok: tuple[str, str] = Depends(_require_byok_headers),
    ):
        clean = _validate_proxy_subpath(
            subpath,
            request.url.path,
            ("v1beta/", "v1/"),
            "Допустимы только пути Google Gemini API (v1beta/ или v1/).",
        )
        target = f"https://generativelanguage.googleapis.com/{clean}"
        fwd_headers: dict[str, str] = {
            "Accept": request.headers.get("accept", "text/event-stream"),
            "Accept-Encoding": "identity",
        }
        if request.headers.get("content-type"):
            fwd_headers["Content-Type"] = request.headers["content-type"]
        if request.headers.get("x-goog-api-key"):
            fwd_headers["x-goog-api-key"] = request.headers["x-goog-api-key"]
        body = await _read_body_limited(request, _MAX_PROXY_REQ_BYTES)
        params = list(request.query_params.multi_items())
        return await _proxy_stream(
            method=request.method,
            target_url=target,
            params=params,
            headers=fwd_headers,
            body=body,
        )

    @app.api_route("/byok/{provider}/{subpath:path}", methods=["GET", "POST"])
    async def byok_proxy_openai_compat(
        provider: Literal["openrouter", "openai"],
        subpath: str,
        request: Request,
        _byok: tuple[str, str] = Depends(_require_byok_headers),
    ):
        clean = _validate_proxy_subpath(
            subpath,
            request.url.path,
            ("v1/",),
            "Допустимы только пути v1/...",
        )
        base = "https://openrouter.ai/api" if provider == "openrouter" else "https://api.openai.com"
        target = f"{base}/{clean}"
        user_key = (request.headers.get("x-user-api-key") or "").strip()
        auth_hdr = (request.headers.get("authorization") or "").strip()
        if user_key:
            auth_hdr = f"Bearer {user_key}"
        elif auth_hdr.lower().startswith("bearer "):
            cand_tok = auth_hdr[7:].strip().upper()
            if cand_tok.startswith(("SL-", "NOITMO-")):
                auth_hdr = ""
        if not auth_hdr:
            raise HTTPException(status_code=400, detail="Передайте ваш API-ключ в заголовке X-User-API-Key или Authorization.")
        fwd_headers: dict[str, str] = {
            "Authorization": auth_hdr,
            "Accept": request.headers.get("accept", "text/event-stream"),
            "Accept-Encoding": "identity",
        }
        if request.headers.get("content-type"):
            fwd_headers["Content-Type"] = request.headers["content-type"]
        if provider == "openrouter":
            fwd_headers["HTTP-Referer"] = "https://no-itmo.app"
            fwd_headers["X-Title"] = "NO ITMO BYOK"
        body = await _read_body_limited(request, _MAX_PROXY_REQ_BYTES)
        params = list(request.query_params.multi_items())
        return await _proxy_stream(
            method=request.method,
            target_url=target,
            params=params,
            headers=fwd_headers,
            body=body,
        )

    @app.get("/v1/me")
    async def me(auth: tuple[str, str] = Depends(require_auth)) -> dict[str, Any]:
        key, hwid = auth
        lic_pre = db_inst.get_license(key)
        if lic_pre is not None:
            await _require_channel_sub_for_license(lic_pre, force=True)
        ok, err, lic = db_inst.activate_device(key, hwid)
        if not ok or lic is None:
            raise HTTPException(status_code=403, detail=err)
        return {"ok": True, "license": _public_license(lic)}

    @app.post("/v1/solve")
    async def solve(req: SolveRequest, auth: tuple[str, str] = Depends(require_auth)):
        key, hwid = auth
        eff_mode = "fast" if req.mode == "balanced" else req.mode
        if solve_sem.locked():
            raise HTTPException(status_code=503, detail="Сервер временно перегружен, повторите через 2 секунды.")
        lic_pre = db_inst.get_license(key)
        if lic_pre is not None:
            await _require_channel_sub_for_license(lic_pre)
        ok, err, lic = db_inst.consume_credit(key, hwid, eff_mode)
        if not ok or lic is None:
            low_e = err.lower()
            if "частые" in low_e:
                code = 429
            elif any(w in low_e for w in ("не найден", "заблокирован", "истёк", "лимит устройств")):
                code = 403
            else:
                code = 402
            raise HTTPException(status_code=code, detail=err)

        started = time.monotonic()

        async def event_stream():
            model_used = "unknown"
            got_delta = False
            refunded = False
            producer_task: asyncio.Task[None] | None = None
            try:
                yield ": connected\n\n"
                async with solve_sem:
                    ev_q: asyncio.Queue[tuple[str, Any]] = asyncio.Queue(maxsize=64)

                    async def _produce() -> None:
                        try:
                            async for ev_type, payload in router_inst.stream_solve(
                                image_b64=req.image_b64,
                                audio_b64=(req.audio_b64 or "").strip() or None,
                                audio_mime=req.audio_mime,
                                mode=eff_mode,
                                subject=req.subject,
                                anchors_enabled=req.anchors_enabled,
                                with_explanations=req.with_explanations,
                                followup_question=req.followup_question,
                                previous_answer=req.previous_answer,
                                pro_tier=str(lic.get("pro_tier") or "hydrogen"),
                            ):
                                await ev_q.put((ev_type, payload))
                            await ev_q.put(("__done__", None))
                        except UpstreamError as exc:
                            await ev_q.put(("__upstream_err__", exc))
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001
                            log.exception("Непредвиденная ошибка стриминга")
                            await ev_q.put(("__exc__", exc))

                    producer_task = asyncio.create_task(_produce())
                    while True:
                        try:
                            ev_type, payload = await asyncio.wait_for(ev_q.get(), timeout=8.0)
                        except asyncio.TimeoutError:
                            # SSE keepalive каждые 8с — прокси Amvera и клиент не рвут соединение,
                            # пока модель глубоко анализирует сложный чертёж или ГОСТ-задачу.
                            yield ": keepalive\n\n"
                            continue

                        if ev_type == "meta":
                            model_used = str(payload.get("model", "unknown"))
                            meta_out = {
                                "type": "meta",
                                "model": model_used,
                                "mode": eff_mode,
                                "pro_tier": str(lic.get("pro_tier") or "hydrogen"),
                                "credits_left": int(lic["credits_left"]),
                                "pro_credits_left": int(lic["pro_credits_left"]),
                                "ultra_credits_left": int(lic.get("ultra_credits_left", 0)),
                            }
                            yield f"data: {json.dumps(meta_out, ensure_ascii=False)}\n\n"
                        elif ev_type == "delta":
                            got_delta = True
                            yield f"data: {json.dumps({'type': 'delta', 'text': payload}, ensure_ascii=False)}\n\n"
                        elif ev_type == "__done__":
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            db_inst.log_usage(key, hwid, eff_mode, model_used, elapsed_ms, ok=True)
                            yield f"data: {json.dumps({'type': 'done', 'elapsed_ms': elapsed_ms}, ensure_ascii=False)}\n\n"
                            yield "data: [DONE]\n\n"
                            break
                        elif ev_type == "__upstream_err__":
                            exc = payload
                            if not got_delta and not refunded:
                                refunded = True
                                db_inst.refund_credit(key, eff_mode)
                            elapsed_ms = int((time.monotonic() - started) * 1000)
                            db_inst.log_usage(key, hwid, eff_mode, model_used, elapsed_ms, ok=False)
                            fire_admin_error(
                                "ИИ / OpenRouter",
                                f"Сбой /v1/solve (mode={eff_mode}, HTTP {exc.status_code})",
                                str(exc),
                                dedupe_key=f"solve_upstream:{eff_mode}:{exc.status_code}",
                                cooldown_sec=180.0,
                                db=db_inst,
                            )
                            err_payload = {"type": "error", "message": mask_secrets(str(exc))}
                            yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                            break
                        elif ev_type == "__exc__":
                            exc = payload
                            if not got_delta and not refunded:
                                refunded = True
                                db_inst.refund_credit(key, eff_mode)
                            fire_admin_error(
                                "ИИ / Сервер",
                                f"Непредвиденная ошибка /v1/solve ({eff_mode})",
                                mask_secrets(f"{type(exc).__name__}: {exc}"),
                                dedupe_key=f"solve_exc:{type(exc).__name__}",
                                cooldown_sec=180.0,
                                db=db_inst,
                            )
                            err_payload = {"type": "error", "message": "Внутренняя ошибка сервера при обработке запроса. Кредит возвращён."}
                            yield f"data: {json.dumps(err_payload, ensure_ascii=False)}\n\n"
                            break
            finally:
                if producer_task is not None and not producer_task.done():
                    producer_task.cancel()
                    try:
                        await producer_task
                    except (asyncio.CancelledError, Exception):
                        pass
                # Гарантированный возврат кредита при обрыве клиента (CancelledError / GeneratorExit) до первого delta
                if not got_delta and not refunded:
                    refunded = True
                    db_inst.refund_credit(key, eff_mode)

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    # -------------------------------------------------------------- CryptoBot Webhook

    @app.post("/v1/webhooks/cryptobot")
    async def cryptobot_webhook(
        request: Request,
        crypto_pay_api_signature: str | None = Header(default=None, alias="crypto-pay-api-signature"),
    ) -> dict[str, Any]:
        """Webhook от @CryptoBot (Crypto Pay API) с проверкой HMAC-SHA256 подписи."""
        raw_body = await _read_body_limited(request, 2 * 1024 * 1024)
        if not cryptobot_token:
            raise HTTPException(status_code=503, detail="CRYPTOBOT_TOKEN не задан.")
        secret = hashlib.sha256(cryptobot_token.encode("utf-8")).digest()
        expected = hmac.new(secret, raw_body, hashlib.sha256).hexdigest()
        if not crypto_pay_api_signature or not hmac.compare_digest(expected, crypto_pay_api_signature.strip()):
            raise HTTPException(status_code=403, detail="Неверная подпись webhook.")

        try:
            data = json.loads(raw_body.decode("utf-8"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Некорректный JSON.") from exc

        if data.get("update_type") == "invoice_paid":
            invoice = data.get("payload") or {}
            invoice_id = str(invoice.get("invoice_id") or "")
            inv_st = str(invoice.get("status") or "").lower()
            if invoice_id and inv_st in ("", "paid"):
                completed = db_inst.complete_payment(invoice_id, expected_provider="cryptobot")
                if completed is not None:
                    tr = await treasury_inst.on_payment_completed(completed, provider="cryptobot")
                    await _notify_referral_reward_http(completed)
                    await _notify_buyer_payment_http(completed, provider="cryptobot")
                    log.info(
                        "Оплата CryptoBot %s подтверждена: tg=%s plan=%s key=%s split=%s",
                        invoice_id,
                        completed["tg_user_id"],
                        completed["plan"],
                        completed["license"]["license_key"],
                        tr["split"],
                    )
                    return {
                        "ok": True,
                        "processed": True,
                        "license_key": completed["license"]["license_key"],
                        "split": tr["split"],
                    }
        return {"ok": True, "processed": False}

    # -------------------------------------------------------------- Platega Webhook (СБП / карты РФ -> USDT)

    @app.post("/v1/webhooks/platega")
    async def platega_webhook(
        request: Request,
        x_merchant_id: str | None = Header(default=None, alias="X-MerchantId"),
        x_secret: str | None = Header(default=None, alias="X-Secret"),
    ) -> dict[str, Any]:
        """Webhook от Platega.io (СБП QR / карты РФ без ИП -> USDT)."""
        if not gw_inst.platega.enabled:
            raise HTTPException(status_code=503, detail="PLATEGA_MERCHANT_ID / PLATEGA_SECRET_KEY не заданы.")
        if not gw_inst.platega.verify_webhook_headers(x_merchant_id, x_secret):
            raise HTTPException(status_code=403, detail="Неверные заголовки X-MerchantId / X-Secret.")
        raw_body = await _read_body_limited(request, 2 * 1024 * 1024)
        if not raw_body.strip():
            return {"ok": True, "processed": False}
        try:
            data = json.loads(raw_body.decode("utf-8"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Некорректный JSON.") from exc
        if not isinstance(data, dict):
            return {"ok": True, "processed": False}

        status = str(data.get("status") or "").upper()
        invoice_id = str(data.get("id") or data.get("transactionId") or "")
        if status in ("CONFIRMED", "PAID", "SUCCESS") and invoice_id:
            completed = db_inst.complete_payment(invoice_id, expected_provider="platega")
            if completed is not None:
                tr = await treasury_inst.on_payment_completed(completed, provider="platega")
                await _notify_referral_reward_http(completed)
                await _notify_buyer_payment_http(completed, provider="platega")
                log.info(
                    "Оплата Platega %s подтверждена: tg=%s plan=%s key=%s split=%s",
                    invoice_id,
                    completed["tg_user_id"],
                    completed["plan"],
                    completed["license"]["license_key"],
                    tr["split"],
                )
                return {
                    "ok": True,
                    "processed": True,
                    "license_key": completed["license"]["license_key"],
                    "split": tr["split"],
                }
        return {"ok": True, "processed": False}

    # -------------------------------------------------------------- CrystalPay Webhook (СБП -> автовывод USDT)

    @app.post("/v1/webhooks/crystalpay")
    async def crystalpay_webhook(request: Request) -> dict[str, Any]:
        """Webhook от CrystalPay API v2 с проверкой SHA-1 подписи sha1('{id}:{salt}')."""
        if not gw_inst.crystalpay.enabled or not gw_inst.crystalpay.salt:
            raise HTTPException(status_code=503, detail="CRYSTALPAY_LOGIN / SECRET / SALT не заданы.")
        try:
            data = await request.json()
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Некорректный JSON.") from exc
        if not isinstance(data, dict) or not gw_inst.crystalpay.verify_webhook(data):
            raise HTTPException(status_code=403, detail="Неверная подпись CrystalPay webhook.")

        state = str(data.get("state") or "").lower()
        invoice_id = str(data.get("id") or "")
        if state == "payed" and invoice_id:
            completed = db_inst.complete_payment(invoice_id, expected_provider="crystalpay")
            if completed is not None:
                tr = await treasury_inst.on_payment_completed(completed, provider="crystalpay")
                await _notify_referral_reward_http(completed)
                log.info(
                    "Оплата CrystalPay %s подтверждена: tg=%s plan=%s key=%s split=%s",
                    invoice_id,
                    completed["tg_user_id"],
                    completed["plan"],
                    completed["license"]["license_key"],
                    tr["split"],
                )
                return {
                    "ok": True,
                    "processed": True,
                    "license_key": completed["license"]["license_key"],
                    "split": tr["split"],
                }
        return {"ok": True, "processed": False}

    # -------------------------------------------------------------- Admin API

    @app.post("/v1/admin/keys", dependencies=[Depends(require_admin)])
    async def admin_create_key(req: AdminCreateKeyRequest) -> dict[str, Any]:
        lic = db_inst.create_license(
            req.plan,
            days=req.days,
            credits=req.credits,
            pro_credits=req.pro_credits,
            ultra_credits=req.ultra_credits,
            max_devices=req.max_devices,
            allow_byok=req.allow_byok,
            pro_tier=req.pro_tier,
            note=req.note,
        )
        return {"ok": True, "license": _public_license(lic)}

    @app.get("/v1/admin/licenses", dependencies=[Depends(require_admin)])
    async def admin_list_licenses(limit: int = 200) -> dict[str, Any]:
        return {"ok": True, "licenses": db_inst.list_licenses(limit=limit)}

    @app.post("/v1/admin/licenses/revoke-unlimited", dependencies=[Depends(require_admin)])
    async def admin_revoke_unlimited(req: AdminRevokeUnlimitedRequest | None = None) -> dict[str, Any]:
        target = (req.target or "").strip() if req else ""
        revoked = db_inst.revoke_unlimited_subscriptions(target=target or None)
        return {"ok": True, "revoked_count": len(revoked), "revoked": revoked}

    @app.get("/v1/admin/stats", dependencies=[Depends(require_admin)])
    async def admin_stats() -> dict[str, Any]:
        stats = db_inst.stats_summary()
        credits = await router_inst.fetch_openrouter_credits()
        treasury_snap = await treasury_inst.get_status_snapshot()
        return {
            "ok": True,
            "stats": stats,
            "openrouter_credits": credits,
            "treasury": treasury_snap,
            "required_channel": resolve_required_channel(db_inst),
        }

    @app.get("/v1/admin/treasury", dependencies=[Depends(require_admin)])
    async def admin_treasury() -> dict[str, Any]:
        snap = await treasury_inst.get_status_snapshot()
        return {"ok": True, **snap}

    @app.post("/v1/admin/treasury/split", dependencies=[Depends(require_admin)])
    async def admin_treasury_split() -> dict[str, Any]:
        actions = await treasury_inst.run_pending_splits(force=True)
        snap = await treasury_inst.get_status_snapshot()
        return {"ok": True, "actions": actions, **snap}

    return app


def __getattr__(name: str):
    """Лениво создаём singleton app для `uvicorn server.api:app`, не открывая БД при импорте в тестах."""
    if name == "app":
        global _DEFAULT_APP
        if _DEFAULT_APP is None:
            _DEFAULT_APP = create_app()
        return _DEFAULT_APP
    raise AttributeError(name)


_DEFAULT_APP: FastAPI | None = None
