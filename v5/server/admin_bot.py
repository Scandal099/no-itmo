"""Отдельный Telegram-бот владельца NO ITMO (@no_itmo_admin_bot): уведомления, тикеты, промокоды, статистика, казначейство."""

from __future__ import annotations

import asyncio
import datetime as dt
import html
import io
import json
import logging
import os
import re
import time
from typing import Any

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from .db import (
    PLANS,
    Database,
    get_admin_tg_ids,
    get_admin_usernames,
    get_mod_tg_ids,
    get_staff_role,
    is_admin_user,
    is_member_status_subscribed,
    register_admin_tg_id,
    resolve_download_links,
    resolve_required_channel,
    revoke_staff_tg_id,
)
from .payments import PaymentGateways
from .router import LLMRouter
from .treasury import TreasuryEngine

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

log = logging.getLogger("v4.admin_bot")

_ACTIVE_ADMIN_DB: Database | None = None


def set_active_admin_db(db: Database | None) -> None:
    global _ACTIVE_ADMIN_DB
    _ACTIVE_ADMIN_DB = db


def get_admin_bot_token() -> str:
    """Токен админ-бота для всех уведомлений владельцу (с fallback на основной бот, только если ADMIN_BOT_TOKEN не задан)."""
    return (os.getenv("ADMIN_BOT_TOKEN", "").strip() or os.getenv("TELEGRAM_BOT_TOKEN", "").strip())


def _fmt_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def _format_tg_actor(tg_user_id: int, username: str = "", first_name: str = "") -> str:
    """Отформатировать @username (имя + ID) пользователя Telegram для админ-отчётов."""
    uid = int(tg_user_id or 0)
    uname = str(username or "").strip().lstrip("@")
    fname = str(first_name or "").strip()
    if uname:
        name_part = f"{html.escape(fname)} · " if fname else ""
        return f"<b>@{html.escape(uname)}</b> ({name_part}<code>{uid}</code>)" if uid > 0 else f"<b>@{html.escape(uname)}</b>"
    if fname and uid > 0:
        return f"<b>{html.escape(fname)}</b> (<code>{uid}</code>)"
    if uid > 0:
        return f"<code>ID {uid}</code>"
    return "<i>неизвестно</i>"


def _format_tg_actor_short(tg_user_id: int, username: str = "", first_name: str = "") -> str:
    """Компактное отображение пользователя в списках (/promos, /sales)."""
    uid = int(tg_user_id or 0)
    uname = str(username or "").strip().lstrip("@")
    fname = str(first_name or "").strip()
    if uname:
        return f"<b>@{html.escape(uname)}</b>"
    if fname:
        return f"<b>{html.escape(fname)}</b> (<code>{uid}</code>)" if uid > 0 else f"<b>{html.escape(fname)}</b>"
    return f"<code>ID {uid}</code>" if uid > 0 else "<i>веб</i>"


async def notify_admin_promo_redemption(
    *,
    tg_user_id: int,
    result: dict[str, Any],
    source: str = "Бот",
    username: str = "",
    first_name: str = "",
    db: Database | None = None,
) -> bool:
    """Отправить уведомление в админ-бот о каждой активации промокода с @username пользователя."""
    use_db = db or _ACTIVE_ADMIN_DB
    uid = int(tg_user_id or 0)
    uname = str(username or "").strip().lstrip("@")
    fname = str(first_name or "").strip()
    if use_db is not None and uid > 0 and not uname:
        u_row = use_db.get_tg_user(uid)
        if u_row:
            uname = str(u_row.get("username") or "").strip().lstrip("@")
            if not fname:
                fname = str(u_row.get("first_name") or "").strip()

    code = str(result.get("code") or "").strip().upper()
    kind = str(result.get("kind") or "")
    uses_cnt = int(result.get("uses_count") or 0)
    max_u = int(result.get("max_uses") or 0)
    lim_s = "∞" if max_u <= 0 else str(max_u)

    lines = [
        f"🎟 <b>Активация промокода</b> ({html.escape(source)})",
        f"• Кто: {_format_tg_actor(uid, uname, fname)}",
        f"• Код: <code>{html.escape(code)}</code>",
    ]
    if kind == "free_plan":
        plan_code = str(result.get("plan") or "")
        plan_title = (PLANS.get(plan_code) or {}).get("title") or plan_code
        lines.append(f"• Награда: <b>Бесплатно · {html.escape(plan_title)}</b>")
        lic = result.get("license")
        if isinstance(lic, dict) and lic.get("license_key"):
            lines.append(f"• Ключ: <code>{html.escape(str(lic['license_key']))}</code>")
    else:
        pct = int(result.get("discount_pct") or 0)
        p_code = str(result.get("plan_code") or "")
        scope = (PLANS.get(p_code) or {}).get("title") if p_code in PLANS else "любой тариф"
        lines.append(f"• Награда: <b>Скидка -{pct}%</b> ({html.escape(str(scope))})")
    if uses_cnt > 0:
        lines.append(f"• Использований: <b>{uses_cnt} / {lim_s}</b>")
    return await notify_admin_text("\n".join(lines), db=use_db)


_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(https?://[^\s/]+/bot)\d+:[A-Za-z0-9_-]{20,}", re.I), r"\1<REDACTED>"),
    (re.compile(r"\bbot\d+:[A-Za-z0-9_-]{20,}\b"), "bot<REDACTED>"),
    (re.compile(r"([?&](?:key|api_key|token)=)[^&\s'\"]+", re.I), r"\1<REDACTED>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"), "AIza<REDACTED>"),
    (re.compile(r"\bsk-or-v1-[0-9A-Za-z_-]{16,}\b"), "sk-or-v1-<REDACTED>"),
)


def mask_secrets(text: str) -> str:
    """Скрыть возможные токены/API-ключи перед логированием или отправкой в алерты/ответы."""
    s = str(text or "")
    for rx, repl in _SECRET_PATTERNS:
        s = rx.sub(repl, s)
    return s


async def notify_admin_text(
    text: str,
    *,
    db: Database | None = None,
    reply_markup: dict[str, Any] | None = None,
) -> bool:
    """Отправить служебное HTML-уведомление всем создателям в админ-бот."""
    token = get_admin_bot_token()
    admin_ids = get_admin_tg_ids(db or _ACTIVE_ADMIN_DB)
    if not token or not admin_ids or not text:
        return False
    tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
    any_ok = False
    try:
        async with aiohttp.ClientSession() as sess:
            for admin_tg in admin_ids:
                body: dict[str, Any] = {
                    "chat_id": admin_tg,
                    "parse_mode": "HTML",
                    "text": text[:4000],
                    "disable_web_page_preview": True,
                }
                if reply_markup is not None:
                    body["reply_markup"] = reply_markup
                try:
                    async with sess.post(f"{tg_base}/bot{token}/sendMessage", json=body, timeout=12) as resp:
                        res = await resp.json(content_type=None)
                        if isinstance(res, dict) and res.get("ok"):
                            any_ok = True
                        else:
                            log.warning(
                                "Уведомление админу %s не доставлено: %s",
                                admin_tg,
                                (res or {}).get("description") if isinstance(res, dict) else resp.status,
                            )
                except Exception as exc:  # noqa: BLE001
                    log.warning("Не удалось отправить уведомление админу %s: %s", admin_tg, mask_secrets(str(exc)))
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось отправить уведомление в админ-бот: %s", mask_secrets(str(exc)))
    return any_ok


_ERROR_ALERT_LAST: dict[str, float] = {}
_ERROR_ALERT_SUPPRESSED: dict[str, int] = {}


async def notify_admin_error(
    category: str,
    title: str,
    detail: str,
    *,
    dedupe_key: str | None = None,
    cooldown_sec: float = 300.0,
    db: Database | None = None,
) -> bool:
    """Отправить уведомление об ошибке сервера/ИИ/оплаты/бота всем создателям с антиспамом."""
    key = (dedupe_key or f"{category}:{title}").strip().lower()[:140]
    now = time.monotonic()
    last = _ERROR_ALERT_LAST.get(key, 0.0)
    if last > 0 and cooldown_sec > 0 and (now - last) < float(cooldown_sec):
        _ERROR_ALERT_SUPPRESSED[key] = _ERROR_ALERT_SUPPRESSED.get(key, 0) + 1
        return False
    suppressed = _ERROR_ALERT_SUPPRESSED.pop(key, 0)
    _ERROR_ALERT_LAST[key] = now
    if len(_ERROR_ALERT_LAST) > 500:
        cutoff = now - 3600.0
        for k_old in [k for k, ts in _ERROR_ALERT_LAST.items() if ts < cutoff]:
            _ERROR_ALERT_LAST.pop(k_old, None)
            _ERROR_ALERT_SUPPRESSED.pop(k_old, None)
    sup_line = f"\n<i>(подавлено повторов за паузу: {suppressed})</i>" if suppressed > 0 else ""
    msg = (
        f"🚨 <b>Ошибка · {html.escape(str(category)[:80])}</b>\n"
        f"• <b>{html.escape(mask_secrets(str(title))[:200])}</b>\n"
        f"• Детали: <code>{html.escape(mask_secrets(str(detail or ''))[:900])}</code>"
        f"{sup_line}"
    )
    return await notify_admin_text(msg, db=db)


def fire_admin_error(
    category: str,
    title: str,
    detail: str,
    *,
    dedupe_key: str | None = None,
    cooldown_sec: float = 300.0,
    db: Database | None = None,
) -> None:
    """Неблокирующий запуск notify_admin_error в текущем event loop (не тормозит ответы пользователям)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _runner() -> None:
        try:
            await notify_admin_error(
                category,
                title,
                detail,
                dedupe_key=dedupe_key,
                cooldown_sec=cooldown_sec,
                db=db,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Ошибка фоновой отправки алерта админу: %s", exc)

    loop.create_task(_runner())


async def _probe_user_bot_channel_access(chat_id: str, probe_user_id: int) -> tuple[bool, str]:
    """Проверить через токен пользовательского бота (@no_itmo_bot), видит ли он участников канала."""
    user_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not user_token:
        return False, "Не задан TELEGRAM_BOT_TOKEN"
    tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
    target: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                f"{tg_base}/bot{user_token}/getChatMember",
                params={"chat_id": str(target), "user_id": str(probe_user_id)},
                timeout=10,
            ) as resp:
                res = await resp.json(content_type=None)
                if isinstance(res, dict) and res.get("ok"):
                    st = str(((res.get("result") or {}).get("status")) or "")
                    return True, st
                desc = str((res or {}).get("description") if isinstance(res, dict) else f"HTTP {resp.status}")
                return False, desc
    except Exception as exc:  # noqa: BLE001
        return False, mask_secrets(str(exc))


async def probe_user_bot_is_channel_admin(chat_id: str) -> tuple[bool, str]:
    """Проверить, является ли сам @no_itmo_bot администратором указанного канала."""
    user_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not user_token or ":" not in user_token:
        return False, "Не задан TELEGRAM_BOT_TOKEN"
    bot_uid_str = user_token.split(":", 1)[0].strip()
    if not bot_uid_str.isdigit():
        return False, "Некорректный TELEGRAM_BOT_TOKEN"
    ok, info = await _probe_user_bot_channel_access(str(chat_id), int(bot_uid_str))
    if not ok:
        return False, info
    st = str(info or "").strip().lower()
    return st in ("administrator", "creator"), st


async def fetch_channel_meta_via_user_bot(chat_id: str) -> dict[str, Any]:
    """Получить название, canonical ID и актуальную ссылку (username / invite_link) канала через @no_itmo_bot."""
    user_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not user_token:
        return {"ok": False, "chat_id": str(chat_id), "title": "", "url": "", "error": "Не задан TELEGRAM_BOT_TOKEN"}
    tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
    target: int | str = int(chat_id) if str(chat_id).lstrip("-").isdigit() else str(chat_id)
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                f"{tg_base}/bot{user_token}/getChat",
                params={"chat_id": str(target)},
                timeout=10,
            ) as resp:
                res = await resp.json(content_type=None)
            if not isinstance(res, dict) or not res.get("ok"):
                desc = str((res or {}).get("description") if isinstance(res, dict) else f"HTTP {resp.status}")
                return {"ok": False, "chat_id": str(chat_id), "title": "", "url": "", "error": desc}
            chat = res.get("result") or {}
            canon_id = str(chat.get("id") or chat_id)
            title = str(chat.get("title") or "").strip()[:120]
            username = str(chat.get("username") or "").strip().lstrip("@")
            inv_link = str(chat.get("invite_link") or "").strip()
            url = f"https://t.me/{username}" if username else inv_link
            if not url:
                # Пробуем получить или создать пригласительную ссылку, если у бота есть право "Приглашать по ссылке"
                for ep, body in (
                    ("exportChatInviteLink", {"chat_id": canon_id}),
                    ("createChatInviteLink", {"chat_id": canon_id, "name": "NO ITMO Bot"}),
                ):
                    try:
                        async with sess.post(f"{tg_base}/bot{user_token}/{ep}", json=body, timeout=8) as r2:
                            d2 = await r2.json(content_type=None)
                        if isinstance(d2, dict) and d2.get("ok"):
                            val = d2.get("result")
                            cand = val if isinstance(val, str) else (val.get("invite_link") if isinstance(val, dict) else "")
                            if isinstance(cand, str) and cand.startswith("https://t.me/"):
                                url = cand.strip()
                                break
                    except Exception:
                        continue
            return {
                "ok": True,
                "chat_id": canon_id,
                "title": title,
                "url": url,
                "username": username,
                "error": "",
            }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "chat_id": str(chat_id), "title": "", "url": "", "error": mask_secrets(str(exc))}


async def sync_required_channel_binding(
    db: Database,
    chat_id: str,
    *,
    title: str = "",
    explicit_url: str = "",
) -> dict[str, Any]:
    """Привязать новый обязательный канал и автоматически синхронизировать его название и пригласительную ссылку."""
    prev = resolve_required_channel(db)
    meta = await fetch_channel_meta_via_user_bot(str(chat_id))
    canon_id = str(meta.get("chat_id") or chat_id).strip()
    changed_channel = bool(prev.get("chat_id") and prev["chat_id"] != canon_id)
    final_title = (str(title or "").strip() or str(meta.get("title") or "").strip() or prev.get("title") or "NO ITMO")[:120]

    db.set_setting("req_channel_id", canon_id)
    db.set_setting("req_channel_title", final_title)
    db.set_setting("req_channel_enabled", "1")
    db.set_setting("pending_req_channel", "")

    url_synced = False
    clean_exp = str(explicit_url or "").strip()
    if clean_exp:
        if not clean_exp.startswith(("http://", "https://")):
            clean_exp = f"https://{clean_exp}"
        db.set_setting("req_channel_url", clean_exp)
        url_synced = True
    elif meta.get("url") and str(meta["url"]).startswith("https://t.me/"):
        db.set_setting("req_channel_url", str(meta["url"]).strip())
        url_synced = True
    elif str(chat_id).strip().startswith("@"):
        uname = str(chat_id).strip().lstrip("@")
        if uname:
            db.set_setting("req_channel_url", f"https://t.me/{uname}")
            url_synced = True

    ch_now = resolve_required_channel(db)
    return {
        "channel": ch_now,
        "meta_ok": bool(meta.get("ok")),
        "url_synced": url_synced,
        "changed_channel": changed_channel,
        "needs_manual_url": bool(changed_channel and not url_synced),
        "error": str(meta.get("error") or ""),
    }


def _extract_forwarded_channel(msg: Message) -> tuple[int, str] | None:
    """Извлечь (chat_id, title) канала из пересланного сообщения (aiogram 3.x)."""
    origin = getattr(msg, "forward_origin", None)
    if origin is not None and getattr(origin, "type", "") == "channel":
        ch = getattr(origin, "chat", None)
        if ch is not None and getattr(ch, "id", None):
            return int(ch.id), str(getattr(ch, "title", "") or "NO ITMO")
    fchat = getattr(msg, "forward_from_chat", None)
    if fchat is not None and str(getattr(fchat, "type", "")) == "channel" and getattr(fchat, "id", None):
        return int(fchat.id), str(getattr(fchat, "title", "") or "NO ITMO")
    return None


async def notify_admin_ticket(
    ticket: dict[str, Any],
    *,
    lic: dict[str, Any] | None = None,
    source: str = "Бот",
    photo_bytes: bytes | None = None,
    photo_filename: str = "screenshot.jpg",
    db: Database | None = None,
) -> bool:
    """Отправить уведомление о новом тикете поддержки всем создателям в админ-бот с кнопками ответа и закрытия."""
    token = get_admin_bot_token()
    admin_ids = get_admin_tg_ids(db or _ACTIVE_ADMIN_DB)
    if not token or not admin_ids:
        return False

    tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
    uid = int(ticket.get("tg_user_id") or 0)
    uname = str(ticket.get("username") or "").strip().lstrip("@")
    u_label = f"@{html.escape(uname)}" if uname else f"ID {uid}"
    lic_str = f"{lic['license_key']} ({lic['plan']})" if lic else "нет ключа"
    code = str(ticket.get("code") or "")
    text = (
        f"🎫 <b>Новый тикет #{html.escape(code)}</b> ({html.escape(source)})\n"
        f"• От: <b>{u_label}</b> (<code>{uid}</code>)\n"
        f"• Ключ: <code>{html.escape(lic_str)}</code>\n\n"
        f"💬 {html.escape(str(ticket.get('message') or ''))}"
    )
    reply_markup = {
        "inline_keyboard": [
            [
                {"text": f"💬 Ответить #{code}", "callback_data": f"adm_t_reply:{code}"},
                {"text": "✅ Закрыть", "callback_data": f"adm_t_close:{code}"},
            ]
        ]
    }
    any_ok = False
    try:
        async with aiohttp.ClientSession() as sess:
            for admin_tg in admin_ids:
                try:
                    if photo_bytes:
                        form = aiohttp.FormData()
                        form.add_field("chat_id", str(admin_tg))
                        form.add_field("caption", text[:1024])
                        form.add_field("parse_mode", "HTML")
                        form.add_field("reply_markup", json.dumps(reply_markup, ensure_ascii=False))
                        form.add_field("photo", photo_bytes, filename=photo_filename, content_type="image/jpeg")
                        async with sess.post(f"{tg_base}/bot{token}/sendPhoto", data=form, timeout=15) as resp:
                            res = await resp.json(content_type=None)
                            if isinstance(res, dict) and res.get("ok"):
                                any_ok = True
                            else:
                                log.warning(
                                    "Тикет #%s (фото) не доставлен админу %s: %s",
                                    code,
                                    admin_tg,
                                    (res or {}).get("description") if isinstance(res, dict) else resp.status,
                                )
                    else:
                        body = {
                            "chat_id": admin_tg,
                            "parse_mode": "HTML",
                            "text": text,
                            "reply_markup": reply_markup,
                        }
                        async with sess.post(f"{tg_base}/bot{token}/sendMessage", json=body, timeout=12) as resp:
                            res = await resp.json(content_type=None)
                            if isinstance(res, dict) and res.get("ok"):
                                any_ok = True
                            else:
                                log.warning(
                                    "Тикет #%s не доставлен админу %s: %s",
                                    code,
                                    admin_tg,
                                    (res or {}).get("description") if isinstance(res, dict) else resp.status,
                                )
                except Exception as exc:  # noqa: BLE001
                    log.warning("Не удалось доставить тикет #%s админу %s: %s", code, admin_tg, exc)
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось доставить тикет #%s в админ-бот: %s", code, exc)
    return any_ok


async def deliver_ticket_reply_to_user(tg_user_id: int, ticket_code: str, reply_text: str) -> tuple[bool, str]:
    """Доставить ответ поддержки пользователю через основной пользовательский бот (@no_itmo_bot)."""
    user_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not user_token:
        return False, "Не задан TELEGRAM_BOT_TOKEN пользовательского бота."
    body = {
        "chat_id": int(tg_user_id),
        "parse_mode": "HTML",
        "text": f"💬 <b>Ответ поддержки по тикету #{html.escape(ticket_code)}:</b>\n\n{html.escape(reply_text)}",
        "reply_markup": {
            "inline_keyboard": [
                [{"text": "📝 Новое обращение", "callback_data": "ticket:new"}],
                [{"text": "← Главное меню", "callback_data": "back_main"}],
            ]
        },
    }
    try:
        async with aiohttp.ClientSession() as sess:
            async with sess.post(f"https://api.telegram.org/bot{user_token}/sendMessage", json=body, timeout=12) as resp:
                res = await resp.json(content_type=None)
                if isinstance(res, dict) and res.get("ok"):
                    return True, "OK"
                return False, str((res or {}).get("description") if isinstance(res, dict) else f"HTTP {resp.status}")
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _admin_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm:stats"),
                InlineKeyboardButton(text="💵 Финансы / Баланс", callback_data="adm:treasury"),
            ],
            [
                InlineKeyboardButton(text="🎫 Тикеты", callback_data="adm:tickets"),
                InlineKeyboardButton(text="🎟 Промокоды", callback_data="adm:promos"),
            ],
            [
                InlineKeyboardButton(text="🔑 Ключи / Бан", callback_data="adm:keys_help"),
                InlineKeyboardButton(text="📥 Сборки (Win/Mac)", callback_data="adm:dl_help"),
            ],
            [
                InlineKeyboardButton(text="📢 Канал (обязат. подписка)", callback_data="adm:channel"),
            ],
        ]
    )


def _mod_menu_kb() -> InlineKeyboardMarkup:
    """Ограниченное меню помощника: только безопасные функции (стата, финансы на просмотр, промокоды, тикеты, покупки)."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📊 Статистика", callback_data="adm:stats"),
                InlineKeyboardButton(text="💵 Финансы / Баланс", callback_data="adm:treasury"),
            ],
            [
                InlineKeyboardButton(text="🎟 Промокоды", callback_data="adm:promos"),
                InlineKeyboardButton(text="🧾 Покупки", callback_data="adm:sales"),
            ],
            [
                InlineKeyboardButton(text="🎫 Тикеты", callback_data="adm:tickets"),
            ],
        ]
    )


def _treasury_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить баланс", callback_data="adm:treasury"),
                InlineKeyboardButton(text="🧾 Покупки", callback_data="adm:sales"),
            ],
            [InlineKeyboardButton(text="⚡ Запустить авто-сплит сейчас", callback_data="admin_split_now")],
            [InlineKeyboardButton(text="💳 Пополнить OpenRouter", url="https://openrouter.ai/settings/credits")],
            [InlineKeyboardButton(text="← Меню", callback_data="adm:menu")],
        ]
    )


def _mod_treasury_kb() -> InlineKeyboardMarkup:
    """Меню финансов для помощника: только просмотр, без вывода/сплита."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🔄 Обновить баланс", callback_data="adm:treasury"),
                InlineKeyboardButton(text="🧾 Покупки", callback_data="adm:sales"),
            ],
            [InlineKeyboardButton(text="← Меню", callback_data="adm:menu")],
        ]
    )


def _mod_home_html() -> str:
    return (
        "🛠 <b>NO ITMO ADMIN · Панель помощника</b>\n\n"
        "Доступны безопасные функции (статистика, промокоды, покупки, ответы на тикеты):\n\n"
        "<b>Команды:</b>\n"
        "• <code>/stats</code> — статистика, заработок ($), баланс и прибыль\n"
        "• <code>/balance</code> · <code>/finance</code> · <code>/treasury</code> — финансы (только просмотр)\n"
        "• <code>/sales</code> — последние покупки\n"
        "• <code>/tickets</code> · <code>/reply T-XXXX текст</code> — ответы на тикеты\n"
        "• <code>/promo_free КОД ТАРИФ [ЛИМИТ]</code> — бесплатный промокод\n"
        "• <code>/promo_sale КОД % [ЛИМИТ] [ТАРИФ]</code> — скидочный промокод %\n"
        "• <code>/promos</code> · <code>/promo_log [КОД]</code> · <code>/promo_del КОД</code> — промокоды и история\n\n"
        "<i>⚠️ Вывод денег, авто-сплит, генерация ключей, баны, сборки и настройки канала доступны только владельцу.</i>"
    )


def _promos_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📋 Кто активировал", callback_data="adm:promo_log"),
                InlineKeyboardButton(text="🧾 Покупки", callback_data="adm:sales"),
            ],
            [InlineKeyboardButton(text="← Меню", callback_data="adm:menu")],
        ]
    )


def _admin_home_html() -> str:
    return (
        "🛠 <b>NO ITMO ADMIN · Панель владельца</b>\n\n"
        "Сюда приходят все уведомления: новые тикеты поддержки, покупки (с @username), активации промокодов (с @username), ошибки, сплит казначейства и алерты баланса OpenRouter.\n\n"
        "<b>Быстрые команды:</b>\n"
        "• <code>/stats</code> — статистика, заработок ($), баланс и прибыль\n"
        "• <code>/balance</code> · <code>/finance</code> · <code>/treasury</code> — финансы, OpenRouter и казначейство\n"
        "• <code>/sales</code> — последние покупки (кто купил, тариф, сумма)\n"
        "• <code>/tickets</code> · <code>/reply T-XXXX текст</code> — поддержка\n"
        "• <code>/promo_free КОД ТАРИФ [ЛИМИТ]</code> — бесплатная подписка\n"
        "• <code>/promo_sale КОД % [ЛИМИТ] [ТАРИФ]</code> — скидка %\n"
        "• <code>/promos</code> · <code>/promo_log [КОД]</code> · <code>/promo_del КОД</code> — промокоды и кто активировал\n"
        "• <code>/channel</code> · <code>/set_channel</code> — обязательная подписка на ТГК\n"
        "• <code>/split_now</code> — ручной авто-сплит казначейства\n"
        "• <code>/genkey [тариф] [дни] [кредиты]</code> · <code>/ban КЛЮЧ</code>\n"
        "• <code>/revoke_byok [all|@user|КЛЮЧ]</code> — отобрать безлимит (BYOK)\n"
        "• <code>/set_win</code> · <code>/set_mac</code> — файлы/ссылки на скачивание"
    )


def _format_admin_license_card(lic: dict[str, Any]) -> str:
    exp_str = "Навсегда ♾" if lic.get("is_lifetime") else _fmt_date(float(lic["expires_at"]))
    ultra_left = int(lic.get("ultra_credits_left", 0))
    ultra_line = f"\n🔥 Ultra: <b>{ultra_left}</b>" if ultra_left > 0 else ""
    byok_line = "\n🌐 Свой API + РФ-хост: <b>Да ✓</b>" if lic.get("allow_byok") else ""
    return (
        f"🔑 <b>Ключ:</b> <code>{lic['license_key']}</code>\n"
        f"📦 Тариф: <b>{PLANS.get(lic['plan'], {}).get('title', lic['plan'])}</b>\n"
        f"⚡ Fast: <b>{lic['credits_left']}</b> · 🧠 Pro: <b>{lic['pro_credits_left']}</b>{ultra_line}\n"
        f"⏳ До: <b>{exp_str}</b>{byok_line}"
    )


async def run_admin_bot(
    db: Database | None = None,
    router: LLMRouter | None = None,
    *,
    handle_signals: bool = True,
) -> None:
    token = os.getenv("ADMIN_BOT_TOKEN", "").strip()
    if not token:
        log.info("ADMIN_BOT_TOKEN не задан — админ-бот не запускается.")
        return

    owns_db = db is None
    owns_router = router is None
    db = db or Database(os.getenv("DB_PATH", "./data/studylens.db"))
    set_active_admin_db(db)
    router = router or LLMRouter()
    gateways = PaymentGateways.from_env()
    treasury = TreasuryEngine(db, gateways, router)
    low_balance_usd = float(os.getenv("OPENROUTER_LOW_BALANCE_USD", "5.0") or 5.0)
    admin_replying_ticket: dict[int, str] = {}

    bot = Bot(token=token)
    dp = Dispatcher()

    def _role(user_or_uid: Any) -> str | None:
        if user_or_uid is None:
            return None
        if isinstance(user_or_uid, int):
            return get_staff_role(db, user_or_uid)
        uid = int(getattr(user_or_uid, "id", 0) or 0)
        uname = str(getattr(user_or_uid, "username", "") or "")
        fname = str(getattr(user_or_uid, "first_name", "") or "")
        if uid > 0 and uname:
            db.upsert_tg_user(uid, uname, fname)
        return get_staff_role(db, uid, uname)

    def _is_owner(user_or_uid: Any) -> bool:
        return _role(user_or_uid) == "owner"

    def _is_staff(user_or_uid: Any) -> bool:
        return _role(user_or_uid) in ("owner", "mod")

    def _menu_kb_for(user_or_uid: Any) -> InlineKeyboardMarkup:
        return _admin_menu_kb() if _is_owner(user_or_uid) else _mod_menu_kb()

    def _treasury_kb_for(user_or_uid: Any) -> InlineKeyboardMarkup:
        return _treasury_kb() if _is_owner(user_or_uid) else _mod_treasury_kb()

    def _home_html_for(user_or_uid: Any) -> str:
        return _admin_home_html() if _is_owner(user_or_uid) else _mod_home_html()

    async def _require_owner_msg(msg: Message) -> bool:
        """Вернуть True если владелец; если помощник — вежливо запретить; посторонним — молчать."""
        if not msg.from_user:
            return False
        r = _role(msg.from_user)
        if r == "owner":
            return True
        if r == "mod":
            await msg.answer("⛔ Эта команда доступна только владельцу.", parse_mode="HTML")
        return False

    async def _stats_text() -> str:
        snap = await treasury.get_status_snapshot()
        s = snap["stats"]
        open_t = len(db.list_open_tickets(limit=50))
        finance_html = treasury.format_finance_block_html(snap)
        return (
            f"📊 <b>Статистика NO ITMO v5</b>\n"
            f"• Ключей всего / активных: <b>{s['total_keys']} / {s['active_keys']}</b>\n"
            f"• Запросов за 24ч: <b>{s['requests_24h']}</b> (средн. {s['avg_ms_24h']} мс)\n"
            f"• Открытых тикетов: <b>{open_t}</b>\n\n"
            f"{finance_html}"
        )

    def _promos_text() -> str:
        items = db.list_promo_codes(active_only=True)
        recent = db.list_promo_redemptions(limit=10)
        lines: list[str] = []
        if not items:
            lines.append("🎟 <b>Активных промокодов нет.</b>")
            lines.append(
                "\nСоздать бесплатную подписку:\n<code>/promo_free ITMO100 starter 50</code>\n"
                "Создать скидку (%):\n<code>/promo_sale SALE30 30 100</code>"
            )
        else:
            lines.append("🎟 <b>Активные промокоды:</b>\n")
            for it in items:
                lim = "∞" if it["max_uses"] == 0 else str(it["max_uses"])
                if it["kind"] == "free_plan":
                    what = f"🎁 бесплатно <b>{it['plan_code']}</b>"
                else:
                    sc = it["plan_code"] or "все"
                    what = f"🏷 <b>-{it['discount_pct']}%</b> ({sc})"
                lines.append(f"• <code>{it['code']}</code> — {what} · исп: {it['uses_count']}/{lim}")
        if recent:
            lines.append("\n📋 <b>Последние активации:</b>")
            for r in recent:
                who = _format_tg_actor_short(int(r.get("tg_user_id") or 0), r.get("username", ""), r.get("first_name", ""))
                when = _fmt_date(float(r.get("applied_at") or 0.0))
                lines.append(f"• {who} — <code>{html.escape(str(r['code']))}</code> · {when}")
        lines.append("\nСоздать: <code>/promo_free</code> · <code>/promo_sale</code>")
        lines.append("История: <code>/promo_log [КОД]</code> · Отключить: <code>/promo_del КОД</code>")
        return "\n".join(lines)

    def _promo_log_text(code: str | None = None) -> str:
        clean = (code or "").strip().upper()
        rows = db.list_promo_redemptions(code=clean or None, limit=25)
        title = f"📋 <b>Активации промокода <code>{html.escape(clean)}</code></b>" if clean else "📋 <b>Последние активации промокодов</b>"
        if not rows:
            return f"{title}\n\nПока никто не активировал."
        lines = [title + "\n"]
        for r in rows:
            who = _format_tg_actor(int(r.get("tg_user_id") or 0), r.get("username", ""), r.get("first_name", ""))
            when = _fmt_date(float(r.get("applied_at") or 0.0))
            if r.get("kind") == "free_plan":
                what = f"🎁 {r.get('plan_code') or ''}"
            elif int(r.get("discount_pct") or 0) > 0:
                st_tag = " (применена)" if r.get("status") == "used" else ""
                what = f"🏷 -{int(r['discount_pct'])}%{st_tag}"
            else:
                what = str(r.get("status") or "")
            lines.append(f"• {who} — <code>{html.escape(str(r['code']))}</code> ({what}) · {when}")
        return "\n".join(lines)

    def _recent_sales_text() -> str:
        rows = db.list_recent_payments(limit=15)
        if not rows:
            return "🧾 <b>Последние покупки</b>\n\nОплаченных покупок пока нет."
        lines = ["🧾 <b>Последние покупки (кто купил)</b>\n"]
        for r in rows:
            who = _format_tg_actor(int(r.get("tg_user_id") or 0), r.get("username", ""), r.get("first_name", ""))
            plan_code = str(r.get("plan") or "")
            plan_title = (PLANS.get(plan_code) or {}).get("title") or plan_code
            amt = float(r.get("amount") or 0.0)
            cur = str(r.get("currency") or "").upper()
            usd_v = float(r.get("usd_amount") or 0.0)
            when = _fmt_date(float(r.get("paid_at") or r.get("created_at") or 0.0))
            prov = html.escape(str(r.get("provider") or ""))
            lines.append(
                f"• {who}\n"
                f"  └ <b>{html.escape(plan_title)}</b> · {amt:g} {html.escape(cur)} (~<b>${usd_v:.2f}</b>) · {prov} · {when}"
            )
        return "\n".join(lines)

    async def _send_open_tickets(chat_id: int, actor: Any = None) -> None:
        items = db.list_open_tickets(limit=15)
        if not items:
            await bot.send_message(chat_id, "✅ Открытых тикетов нет.", reply_markup=_menu_kb_for(actor or chat_id))
            return
        for t in items:
            u_label = f"@{html.escape(t['username'])}" if t.get("username") else f"ID {t['tg_user_id']}"
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=f"💬 Ответить #{t['code']}", callback_data=f"adm_t_reply:{t['code']}"),
                        InlineKeyboardButton(text="✅ Закрыть", callback_data=f"adm_t_close:{t['code']}"),
                    ]
                ]
            )
            await bot.send_message(
                chat_id,
                f"🎫 <b>Тикет #{t['code']}</b> · {_fmt_date(t['created_at'])}\n"
                f"• От: <b>{u_label}</b> (<code>{t['tg_user_id']}</code>)\n\n"
                f"💬 {html.escape(t['message'])}",
                parse_mode="HTML",
                reply_markup=kb,
            )

    @dp.message(Command("start", "menu", "help"))
    async def cmd_start(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            await msg.answer("⛔ Доступ только для администрации NO ITMO.")
            return
        admin_replying_ticket.pop(msg.from_user.id, None)
        await msg.answer(_home_html_for(msg.from_user), parse_mode="HTML", reply_markup=_menu_kb_for(msg.from_user))

    @dp.callback_query(F.data == "adm:menu")
    async def cb_adm_menu(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        admin_replying_ticket.pop(cb.from_user.id, None)
        await cb.message.answer(_home_html_for(cb.from_user), parse_mode="HTML", reply_markup=_menu_kb_for(cb.from_user))
        await cb.answer()

    @dp.callback_query(F.data == "adm:stats")
    async def cb_adm_stats(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        await cb.message.answer(await _stats_text(), parse_mode="HTML", reply_markup=_menu_kb_for(cb.from_user))
        await cb.answer()

    @dp.callback_query(F.data == "adm:tickets")
    async def cb_adm_tickets(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        await _send_open_tickets(cb.from_user.id, cb.from_user)
        await cb.answer()

    @dp.callback_query(F.data == "adm:promos")
    async def cb_adm_promos(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        await cb.message.answer(_promos_text(), parse_mode="HTML", reply_markup=_promos_kb())
        await cb.answer()

    @dp.callback_query(F.data == "adm:promo_log")
    async def cb_adm_promo_log(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        await cb.message.answer(_promo_log_text(), parse_mode="HTML", reply_markup=_promos_kb())
        await cb.answer()

    @dp.callback_query(F.data == "adm:sales")
    async def cb_adm_sales(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        await cb.message.answer(_recent_sales_text(), parse_mode="HTML", reply_markup=_treasury_kb_for(cb.from_user))
        await cb.answer()

    @dp.callback_query(F.data == "adm:treasury")
    async def cb_adm_treasury(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        snap = await treasury.get_status_snapshot()
        await cb.message.answer(treasury.format_treasury_html(snap), parse_mode="HTML", reply_markup=_treasury_kb_for(cb.from_user))
        await cb.answer()

    @dp.callback_query(F.data == "adm:keys_help")
    async def cb_adm_keys_help(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        plans_list = ", ".join(k for k in PLANS if k != "trial")
        await cb.message.answer(
            "🔑 <b>Управление ключами:</b>\n\n"
            "• Создать ключ: <code>/genkey [тариф] [дни] [кредиты]</code>\n"
            f"  Тарифы: <code>{plans_list}</code>\n"
            "  Пример: <code>/genkey pro 30 500</code> или <code>/genkey byok</code>\n"
            "• Заблокировать ключ: <code>/ban SL-XXXX-XXXX-XXXX</code>\n"
            "• Отобрать безлимит (BYOK): <code>/revoke_byok all</code> или <code>/revoke_byok @user</code>",
            parse_mode="HTML",
            reply_markup=_admin_menu_kb(),
        )
        await cb.answer()

    @dp.callback_query(F.data == "adm:dl_help")
    async def cb_adm_dl_help(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        dl = resolve_download_links(db)
        win_v = ("Telegram-файл" if dl["win_file_id"] else dl["win_setup"])
        mac_v = ("Telegram-файл" if dl["mac_file_id"] else f"{dl['mac_arm_dmg']} (Intel: {dl['mac_intel_dmg']})")
        await cb.message.answer(
            "📥 <b>Сборки для скачивания (Win / macOS):</b>\n\n"
            f"• Windows: <code>{html.escape(win_v)}</code>\n"
            f"• macOS: <code>{html.escape(mac_v)}</code>\n\n"
            "• Задать ссылку: <code>/set_win https://...</code> или <code>/set_mac https://...</code>\n"
            "• Задать файл (до 50 МБ): пришлите файл с подписью <code>/set_win</code> или <code>/set_mac</code>\n"
            "• Очистить: <code>/set_win clear</code> / <code>/set_mac clear</code>",
            parse_mode="HTML",
            reply_markup=_admin_menu_kb(),
        )
        await cb.answer()

    def _channel_status_panel() -> tuple[str, InlineKeyboardMarkup]:
        ch = resolve_required_channel(db)
        if ch["active"]:
            st_badge = "🟢 АКТИВНА (бот, Mini App и приложение на ПК — для новых и уже зарегистрированных)"
        elif ch["enabled"]:
            st_badge = "🟡 ВКЛЮЧЕНА, НО ID КАНАЛА ЕЩЁ НЕ ПРИВЯЗАН"
        else:
            st_badge = "🔴 ВЫКЛЮЧЕНА"
        cid_view = f"<code>{html.escape(ch['chat_id'])}</code>" if ch["chat_id"] else "<i>не привязан</i>"
        txt = (
            "📢 <b>Обязательная подписка на ТГК</b>\n\n"
            f"• Статус: <b>{st_badge}</b>\n"
            f"• Канал: <b>{html.escape(ch['title'])}</b>\n"
            f"• ID канала: {cid_view}\n"
            f"• Ссылка: <code>{html.escape(ch['url'])}</code>\n\n"
            "<b>Как привязать приватный канал за 10 секунд:</b>\n"
            "1️⃣ Добавьте <b>@no_itmo_bot</b> в администраторы канала (достаточно базовых прав) — бот сам поймает ID канала и активирует проверку.\n"
            "2️⃣ Если бот уже был админом — просто <b>перешлите любой пост</b> из канала сюда или в @no_itmo_bot.\n\n"
            "<b>Команды:</b>\n"
            "• <code>/set_channel -100... [https://t.me/+...]</code>\n"
            "• <code>/set_channel https://t.me/+...</code> — сменить ссылку\n"
            "• <code>/set_channel on</code> / <code>/set_channel off</code> — вкл/выкл\n"
            "• <code>/set_channel clear</code> — сбросить ID"
        )
        toggle_lbl = "🔴 Выключить проверку" if ch["enabled"] else "🟢 Включить проверку"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=toggle_lbl, callback_data="adm:ch_toggle")],
                [
                    InlineKeyboardButton(text="🔄 Проверить права бота", callback_data="adm:ch_probe"),
                    InlineKeyboardButton(text="← Меню", callback_data="adm:menu"),
                ],
            ]
        )
        return txt, kb

    @dp.callback_query(F.data == "adm:channel")
    async def cb_adm_channel(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        txt, kb = _channel_status_panel()
        await cb.message.answer(txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
        await cb.answer()

    @dp.callback_query(F.data == "adm:ch_toggle")
    async def cb_adm_ch_toggle(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        cur = resolve_required_channel(db)
        db.set_setting("req_channel_enabled", "0" if cur["enabled"] else "1")
        txt, kb = _channel_status_panel()
        await cb.message.answer(txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
        await cb.answer("Переключено!")

    @dp.callback_query(F.data == "adm:ch_probe")
    async def cb_adm_ch_probe(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        ch = resolve_required_channel(db)
        if not ch["chat_id"]:
            await cb.answer("ID канала ещё не привязан. Добавьте @no_itmo_bot в админы канала или перешлите пост.", show_alert=True)
            return
        ok, info = await _probe_user_bot_channel_access(ch["chat_id"], cb.from_user.id)
        if ok:
            await cb.answer(f"✅ Бот видит канал! Ваш статус: {info}", show_alert=True)
        else:
            await cb.answer(f"⚠️ Нет доступа к каналу: {info[:150]}", show_alert=True)

    @dp.message(Command("channel"))
    async def cmd_channel(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        txt, kb = _channel_status_panel()
        await msg.answer(txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)

    @dp.message(Command("set_channel"))
    async def cmd_set_channel(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        args = (msg.text or "").split()[1:]
        if not args:
            txt, kb = _channel_status_panel()
            await msg.answer(txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        first = args[0].strip()
        low = first.lower()
        if low in ("on", "1", "true", "enable"):
            db.set_setting("req_channel_enabled", "1")
            txt, kb = _channel_status_panel()
            await msg.answer("🟢 Обязательная подписка включена.\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        if low in ("off", "0", "false", "disable"):
            db.set_setting("req_channel_enabled", "0")
            txt, kb = _channel_status_panel()
            await msg.answer("🔴 Обязательная подписка выключена.\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        if low in ("clear", "reset", "none"):
            db.set_setting("req_channel_id", "")
            db.set_setting("req_channel_title", "")
            txt, kb = _channel_status_panel()
            await msg.answer("🗑 ID канала сброшен.\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        if first.startswith("https://") or first.startswith("http://") or first.startswith("t.me/"):
            url_val = first if first.startswith("http") else f"https://{first}"
            db.set_setting("req_channel_url", url_val)
            txt, kb = _channel_status_panel()
            await msg.answer("✅ Ссылка на канал обновлена.\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        if first.lstrip("-").isdigit() or first.startswith("@"):
            explicit_u = ""
            if len(args) >= 2 and (args[1].startswith("http") or args[1].startswith("t.me/")):
                explicit_u = args[1].strip()
            bound = await sync_required_channel_binding(db, first, explicit_url=explicit_u)
            cid_bound = bound["channel"]["chat_id"]
            ok, info = await _probe_user_bot_channel_access(cid_bound, msg.from_user.id)
            url_warn = (
                "\n⚠️ <b>Ссылка на канал не определилась автоматически</b> (дайте боту право «Приглашать по ссылке» или отправьте <code>/set_channel https://t.me/+...</code>)."
                if bound["needs_manual_url"]
                else (f"\n🔗 Ссылка обновлена автоматически: <code>{html.escape(bound['channel']['url'])}</code>" if bound["url_synced"] else "")
            )
            probe_note = (
                f"✅ <b>@no_itmo_bot видит участников канала!</b> (ваш статус: <code>{html.escape(info)}</code>){url_warn}"
                if ok
                else f"⚠️ <b>ID сохранён, но @no_itmo_bot пока не видит канал</b> (<code>{html.escape(info)}</code>).{url_warn}\nДобавьте <b>@no_itmo_bot</b> в администраторы канала!"
            )
            txt, kb = _channel_status_panel()
            await msg.answer(probe_note + "\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        await msg.answer(
            "Использование:\n"
            "• <code>/set_channel -1001234567890 [https://t.me/+...]</code>\n"
            "• <code>/set_channel https://t.me/+...</code>\n"
            "• <code>/set_channel on</code> / <code>off</code> / <code>clear</code>",
            parse_mode="HTML",
        )

    @dp.callback_query(F.data == "adm:ch_switch_apply")
    async def cb_adm_ch_switch_apply(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        raw_pend = db.get_setting("pending_req_channel") or ""
        try:
            cand = json.loads(raw_pend) if raw_pend else None
        except Exception:
            cand = None
        if not isinstance(cand, dict) or not cand.get("chat_id"):
            await cb.answer("Запрос на переключение уже устарел.", show_alert=True)
            return
        bound = await sync_required_channel_binding(
            db,
            str(cand["chat_id"]),
            title=str(cand.get("title") or ""),
            explicit_url=str(cand.get("url") or ""),
        )
        url_warn = (
            "\n⚠️ <b>Внимание:</b> ссылка на новый канал не подтянулась автоматически — задайте её командой <code>/set_channel https://t.me/+...</code>."
            if bound["needs_manual_url"]
            else ""
        )
        txt, kb = _channel_status_panel()
        await cb.message.answer(
            f"✅ <b>Обязательный канал переключён на «{html.escape(bound['channel']['title'])}»!</b>{url_warn}\n\n{txt}",
            parse_mode="HTML",
            reply_markup=kb,
            disable_web_page_preview=True,
        )
        await cb.answer("Канал переключён!")

    @dp.callback_query(F.data == "adm:ch_switch_keep")
    async def cb_adm_ch_switch_keep(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("Только для владельца.", show_alert=True)
            return
        db.set_setting("pending_req_channel", "")
        await cb.answer("Оставлен текущий канал.")
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    @dp.my_chat_member()
    async def on_admin_bot_channel_membership(event: ChatMemberUpdated) -> None:
        chat_type = str(getattr(event.chat.type, "value", event.chat.type)).lower()
        if chat_type not in ("channel", "supergroup"):
            return
        new_st = str(getattr(event.new_chat_member.status, "value", event.new_chat_member.status)).lower()
        if new_st not in ("administrator", "creator"):
            return
        actor_id = int(event.from_user.id) if event.from_user else 0
        actor_uname = str(getattr(event.from_user, "username", "") or "") if event.from_user else ""
        if not is_admin_user(db, actor_id, actor_uname):
            return
        cid_str = str(event.chat.id)
        ctitle = str(event.chat.title or "NO ITMO")[:120]
        user_bot_ok, _st = await probe_user_bot_is_channel_admin(cid_str)
        if user_bot_ok:
            cur = resolve_required_channel(db)
            old_alive = False
            if cur["chat_id"] and cur["chat_id"] != cid_str:
                old_alive, _ = await probe_user_bot_is_channel_admin(cur["chat_id"])
            if not old_alive:
                bound = await sync_required_channel_binding(db, cid_str, title=ctitle)
                url_warn = (
                    "\n⚠️ Задайте ссылку на канал командой <code>/set_channel https://t.me/+...</code>."
                    if bound["needs_manual_url"]
                    else ""
                )
                await notify_admin_text(
                    "✅ <b>Новый канал обязательной подписки подключён!</b>\n\n"
                    f"• Канал: <b>{html.escape(bound['channel']['title'])}</b>\n"
                    f"• ID: <code>{html.escape(bound['channel']['chat_id'])}</code>\n"
                    f"• Ссылка: <code>{html.escape(bound['channel']['url'])}</code>{url_warn}",
                    db=db,
                )
        else:
            await notify_admin_text(
                "ℹ️ <b>Вы добавили админ-бота в канал</b>\n\n"
                f"• Канал: <b>{html.escape(ctitle)}</b> (<code>{html.escape(cid_str)}</code>)\n\n"
                "Проверка подписок работает через пользовательского бота — добавьте в администраторы этого канала <b>@no_itmo_bot</b> "
                "(или перешлите сюда любой пост после добавления).",
                db=db,
            )

    @dp.message(Command("staff"))
    async def cmd_staff(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        owners = get_admin_tg_ids(db)
        mods = get_mod_tg_ids(db)
        lines = ["👥 <b>Доступ к админ-боту (числовые TG ID)</b>\n", "<b>Владельцы (owner):</b>"]
        for oid in owners:
            u = db.get_tg_user(oid)
            lines.append("• " + _format_tg_actor(oid, (u or {}).get("username", ""), (u or {}).get("first_name", "")))
        lines.append("\n<b>Помощники (mod):</b>")
        if mods:
            for mid in mods:
                u = db.get_tg_user(mid)
                lines.append("• " + _format_tg_actor(mid, (u or {}).get("username", ""), (u or {}).get("first_name", "")))
        else:
            lines.append("• <i>пока нет</i>")
        lines.append("\nУдалить кэшированный ID из БД: <code>/staff_revoke TG_ID</code>")
        await msg.answer("\n".join(lines), parse_mode="HTML")

    @dp.message(Command("staff_revoke"))
    async def cmd_staff_revoke(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        args = (msg.text or "").split()[1:]
        if not args or not args[0].isdigit():
            await msg.answer("Использование: <code>/staff_revoke 123456789</code>", parse_mode="HTML")
            return
        target_id = int(args[0])
        if target_id == msg.from_user.id:
            await msg.answer("⛔ Нельзя удалить собственный ID.")
            return
        ok = revoke_staff_tg_id(db, target_id)
        await msg.answer(
            f"✅ ID <code>{target_id}</code> удалён из кэшированного списка персонала в БД."
            if ok
            else f"ℹ️ ID <code>{target_id}</code> не найден в БД (проверьте переменные окружения).",
            parse_mode="HTML",
        )

    @dp.message(Command("stats"))
    async def cmd_stats(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        await msg.answer(await _stats_text(), parse_mode="HTML", reply_markup=_menu_kb_for(msg.from_user))

    @dp.message(Command("tickets"))
    async def cmd_tickets(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        await _send_open_tickets(msg.chat.id, msg.from_user)

    @dp.message(Command("reply"))
    async def cmd_reply_ticket(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        parts = (msg.text or "").split(maxsplit=2)
        if len(parts) < 3:
            await msg.answer("Использование: <code>/reply T-XXXX Текст ответа</code>", parse_mode="HTML")
            return
        code, reply_txt = parts[1].strip().lstrip("#"), parts[2].strip()
        updated = db.reply_ticket(code, reply_txt)
        if not updated:
            await msg.answer(f"Тикет #{html.escape(code)} не найден.")
            return
        ok, err = await deliver_ticket_reply_to_user(int(updated["tg_user_id"]), updated["code"], reply_txt)
        if ok:
            await msg.answer(f"✅ Ответ по тикету <b>#{updated['code']}</b> доставлен пользователю в @no_itmo_bot.", parse_mode="HTML")
        else:
            await msg.answer(f"⚠️ Ответ сохранён в БД, но ошибка доставки в пользовательский бот: {html.escape(err)}", parse_mode="HTML")

    @dp.callback_query(F.data.startswith("adm_t_reply:"))
    async def cb_adm_t_reply(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        code = cb.data.split(":", 1)[1].strip()
        t = db.get_ticket(code)
        if not t:
            await cb.answer("Тикет не найден.", show_alert=True)
            return
        admin_replying_ticket[cb.from_user.id] = t["code"]
        await cb.message.answer(
            f"✍️ Напишите ответ на тикет <b>#{t['code']}</b> следующим сообщением:",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="✕ Отмена", callback_data="adm_t_cancel")]]
            ),
        )
        await cb.answer()

    @dp.callback_query(F.data == "adm_t_cancel")
    async def cb_adm_t_cancel(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            return
        admin_replying_ticket.pop(cb.from_user.id, None)
        await cb.answer("Отменено.")

    @dp.callback_query(F.data.startswith("adm_t_close:"))
    async def cb_adm_t_close(cb: CallbackQuery) -> None:
        if not _is_staff(cb.from_user):
            await cb.answer("Нет доступа.", show_alert=True)
            return
        code = cb.data.split(":", 1)[1].strip()
        closed = db.close_ticket(code)
        if not closed:
            await cb.answer("Тикет не найден.", show_alert=True)
            return
        await cb.answer(f"Тикет #{closed['code']} закрыт.")
        try:
            await cb.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass

    async def _bridge_file_to_user_bot(doc_file_id: str, filename: str, actor_uid: int) -> tuple[str | None, str]:
        """Скачать файл из админ-бота и получить валидный file_id для пользовательского бота."""
        user_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not user_token:
            return None, "Не задан TELEGRAM_BOT_TOKEN."
        buf = io.BytesIO()
        try:
            finfo = await bot.get_file(doc_file_id)
            if not finfo.file_path:
                return None, "Не удалось получить путь файла в Telegram."
            await bot.download_file(finfo.file_path, destination=buf)
        except Exception as exc:
            return None, f"Не удалось скачать файл (для файлов >20 МБ используйте прямую ссылку https://...): {exc}"
        user_bot = Bot(token=user_token)
        try:
            sent = await user_bot.send_document(
                actor_uid,
                document=BufferedInputFile(buf.getvalue(), filename=filename or "NO_ITMO_v5.zip"),
                caption="⏳ Синхронизация сборки NO ITMO…",
                disable_notification=True,
            )
            fid = sent.document.file_id if sent.document else None
            try:
                await user_bot.delete_message(actor_uid, sent.message_id)
            except Exception:
                pass
            return fid, ("OK" if fid else "Telegram не вернул file_id.")
        except Exception as exc:
            return None, f"Не удалось передать файл в пользовательский бот: {exc}"
        finally:
            await user_bot.session.close()

    async def _handle_set_download(msg: Message, os_key: str) -> None:
        if not await _require_owner_msg(msg):
            return
        label = "Windows" if os_key == "win" else "macOS"
        fid_key = f"dl_{os_key}_file_id"
        url_key = f"dl_{os_key}_url"
        raw = (msg.text or msg.caption or "").strip()
        args = raw.split(maxsplit=1)
        arg = args[1].strip() if len(args) > 1 else ""

        doc = msg.document or (msg.reply_to_message.document if msg.reply_to_message else None)
        if arg.lower() == "clear":
            db.set_setting(fid_key, "")
            db.set_setting(url_key, "")
            await msg.answer(f"🗑 Сборка для <b>{label}</b> очищена.", parse_mode="HTML")
            return
        if doc is not None:
            status_msg = await msg.answer(f"⏳ Переношу <code>{html.escape(doc.file_name or 'archive')}</code> в основной бот…", parse_mode="HTML")
            bridged_fid, err = await _bridge_file_to_user_bot(doc.file_id, doc.file_name or f"NO_ITMO_{os_key}.zip", msg.from_user.id)
            if not bridged_fid:
                await status_msg.edit_text(f"❌ {html.escape(err)}", parse_mode="HTML")
                return
            db.set_setting(fid_key, bridged_fid)
            db.set_setting(url_key, "")
            await status_msg.edit_text(
                f"✅ Файл <code>{html.escape(doc.file_name or 'archive')}</code> сохранён для <b>{label}</b>!\n"
                "Теперь @no_itmo_bot сам выдаст его пользователям по кнопке «Скачать».",
                parse_mode="HTML",
            )
            return
        if arg.startswith(("http://", "https://")):
            db.set_setting(url_key, arg)
            db.set_setting(fid_key, "")
            await msg.answer(f"✅ Ссылка для <b>{label}</b> сохранена:\n<code>{html.escape(arg)}</code>", parse_mode="HTML")
            return
        await msg.answer(
            f"Использование для <b>{label}</b>:\n"
            f"• Ссылка (рекомендуется для .zip > 20 МБ): <code>/set_{os_key} https://...</code>\n"
            f"• Или пришлите файл (до 20 МБ) с подписью <code>/set_{os_key}</code>\n"
            f"• Очистить: <code>/set_{os_key} clear</code>",
            parse_mode="HTML",
        )

    @dp.message(Command("set_win"))
    async def cmd_set_win(msg: Message) -> None:
        await _handle_set_download(msg, "win")

    @dp.message(Command("set_mac"))
    async def cmd_set_mac(msg: Message) -> None:
        await _handle_set_download(msg, "mac")

    @dp.message(F.document, F.caption.startswith("/set_win"))
    async def doc_set_win(msg: Message) -> None:
        await _handle_set_download(msg, "win")

    @dp.message(F.document, F.caption.startswith("/set_mac"))
    async def doc_set_mac(msg: Message) -> None:
        await _handle_set_download(msg, "mac")

    @dp.message(Command("treasury", "finance", "balance", "money"))
    async def cmd_treasury(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        snap = await treasury.get_status_snapshot()
        await msg.answer(treasury.format_treasury_html(snap), parse_mode="HTML", reply_markup=_treasury_kb_for(msg.from_user))

    @dp.message(Command("split_now"))
    async def cmd_split_now(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        actions = await treasury.run_pending_splits(force=True)
        txt = (
            "✅ <b>Авто-сплит выполнен:</b>\n" + "\n".join(f"• {a}" for a in actions)
            if actions
            else "ℹ️ Нечего распределять (или автовыплаты/контракт не настроены в .env)."
        )
        await msg.answer(txt, parse_mode="HTML")

    @dp.callback_query(F.data == "admin_split_now")
    async def cb_admin_split_now(cb: CallbackQuery) -> None:
        if not _is_owner(cb.from_user):
            await cb.answer("⛔ Вывод и авто-сплит доступны только владельцу.", show_alert=True)
            return
        actions = await treasury.run_pending_splits(force=True)
        snap = await treasury.get_status_snapshot()
        note = (
            "\n\n⚡ <b>Результат сплита:</b>\n" + "\n".join(f"• {a}" for a in actions)
            if actions
            else "\n\nℹ️ Нет сумм к автовыплате (или шлюз/контракт не настроен)."
        )
        await cb.message.answer(treasury.format_treasury_html(snap) + note, parse_mode="HTML", reply_markup=_treasury_kb())
        await cb.answer("Готово!")

    @dp.message(Command("genkey"))
    async def cmd_genkey(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        args = (msg.text or "").split()[1:]
        plan = args[0] if args and args[0] in PLANS else "pro"
        days = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
        credits = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
        lic = db.create_license(plan, days=days, credits=credits, note="admin")
        await msg.answer(_format_admin_license_card(lic), parse_mode="HTML")

    @dp.message(Command("ban"))
    async def cmd_ban(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        args = (msg.text or "").split()[1:]
        if not args:
            await msg.answer("Использование: <code>/ban SL-XXXX-XXXX-XXXX</code>", parse_mode="HTML")
            return
        ok = db.set_status(args[0], "banned")
        await msg.answer("🚫 Ключ заблокирован." if ok else "Ключ не найден.")

    @dp.message(Command("revoke_byok"))
    async def cmd_revoke_byok(msg: Message) -> None:
        if not await _require_owner_msg(msg):
            return
        args = (msg.text or "").split()[1:]
        if not args:
            await msg.answer(
                "Использование:\n"
                "• <code>/revoke_byok all</code> — отобрать безлимит у всех\n"
                "• <code>/revoke_byok @username</code> или <code>/revoke_byok SL-XXXX-XXXX-XXXX</code>",
                parse_mode="HTML",
            )
            return
        target = None if args[0].strip().lower() in ("all", "*", "все") else args[0].strip()
        revoked = db.revoke_unlimited_subscriptions(target=target)
        if not revoked:
            await msg.answer("ℹ️ Активных безлимитных (BYOK) подписок по этому запросу не найдено.")
            return
        lines = [f"✅ <b>Отобрано безлимитных подписок: {len(revoked)}</b>\n"]
        for it in revoked:
            who = f"@{html.escape(it['tg_username'])}" if it["tg_username"] else f"ID {it['tg_user_id'] or '-'}"
            st = f"оставлен {it['new_plan']} ({it['credits_left']}F/{it['pro_credits_left']}P/{it['ultra_credits_left']}U)" if it["kept_non_byok_plan"] else "сброшен (0 решений, истёк)"
            lines.append(f"• {who} · <code>{html.escape(it['license_key'])}</code> → {st}")
        await msg.answer("\n".join(lines), parse_mode="HTML")

    @dp.message(Command("promo_free"))
    async def cmd_promo_free(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        role = _role(msg.from_user)
        args = (msg.text or "").split()[1:]
        if len(args) < 2:
            plans_list = ", ".join(k for k in PLANS if k != "trial" and (role == "owner" or k != "byok"))
            await msg.answer(
                "🎟 <b>Создать промокод на бесплатную подписку / пакет:</b>\n"
                "<code>/promo_free КОД ТАРИФ [ЛИМИТ=1] [ДНЕЙ=0]</code>\n\n"
                f"Тарифы: <code>{plans_list}</code>\n"
                "Примеры:\n"
                "• <code>/promo_free ITMO100 starter 50</code> (50 раз, бесплатно «Старт»)\n"
                "• <code>/promo_free VIPPRO pro 5</code> (5 раз, бесплатно «Pro Ultra»)",
                parse_mode="HTML",
            )
            return
        code_s = args[0]
        plan_s = args[1].lower()
        if role != "owner" and plan_s == "byok":
            await msg.answer("⛔ Промокод на безлимитный тариф BYOK может создать только владелец.")
            return
        max_u = int(args[2]) if len(args) > 2 and args[2].isdigit() else 1
        days_v = int(args[3]) if len(args) > 3 and args[3].isdigit() else 0
        actor_uname = str(getattr(msg.from_user, "username", "") or "").strip().lstrip("@")
        actor_note = f"by @{actor_uname}" if actor_uname else f"by ID {msg.from_user.id}"
        try:
            pr = db.create_promo_code(
                code_s,
                kind="free_plan",
                plan_code=plan_s,
                max_uses=max_u,
                days_valid=days_v,
                note=actor_note,
            )
        except ValueError as exc:
            await msg.answer(f"❌ {exc}")
            return
        lim_s = "∞" if pr["max_uses"] == 0 else str(pr["max_uses"])
        await msg.answer(
            f"✅ Промокод <code>{pr['code']}</code> создан!\n"
            f"• Тип: <b>Бесплатный тариф ({PLANS[pr['plan_code']]['title']})</b>\n"
            f"• Лимит активаций: <b>{lim_s}</b>",
            parse_mode="HTML",
        )
        if role == "mod":
            who = _format_tg_actor(msg.from_user.id, actor_uname, str(getattr(msg.from_user, "first_name", "") or ""))
            await notify_admin_text(
                f"🎟 <b>Помощник создал промокод</b>\n"
                f"• Кто: {who}\n"
                f"• Код: <code>{pr['code']}</code> → <b>{PLANS[pr['plan_code']]['title']}</b> (лимит: {lim_s})",
                db=db,
            )

    @dp.message(Command("promo_sale"))
    async def cmd_promo_sale(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        role = _role(msg.from_user)
        args = (msg.text or "").split()[1:]
        if len(args) < 2 or not args[1].isdigit():
            await msg.answer(
                "🎟 <b>Создать промокод на скидку (%):</b>\n"
                "<code>/promo_sale КОД ПРОЦЕНТ [ЛИМИТ=10] [ТАРИФ=all] [ДНЕЙ=0]</code>\n\n"
                "Примеры:\n"
                "• <code>/promo_sale SALE30 30 100</code> (-30% на любой тариф, 100 раз)\n"
                "• <code>/promo_sale FRIENDS 20 0</code> (-20% безлимит активаций)",
                parse_mode="HTML",
            )
            return
        code_s = args[0]
        pct = int(args[1])
        max_u = int(args[2]) if len(args) > 2 and args[2].isdigit() else 10
        plan_s = "" if (len(args) <= 3 or args[3].lower() in ("all", "*")) else args[3].lower()
        if role != "owner" and plan_s == "byok":
            await msg.answer("⛔ Скидку на тариф BYOK может создать только владелец.")
            return
        days_v = int(args[4]) if len(args) > 4 and args[4].isdigit() else 0
        actor_uname = str(getattr(msg.from_user, "username", "") or "").strip().lstrip("@")
        actor_note = f"by @{actor_uname}" if actor_uname else f"by ID {msg.from_user.id}"
        try:
            pr = db.create_promo_code(
                code_s,
                kind="discount",
                discount_pct=pct,
                plan_code=plan_s,
                max_uses=max_u,
                days_valid=days_v,
                note=actor_note,
            )
        except ValueError as exc:
            await msg.answer(f"❌ {exc}")
            return
        lim_s = "∞" if pr["max_uses"] == 0 else str(pr["max_uses"])
        scope_s = PLANS[pr["plan_code"]]["title"] if pr["plan_code"] in PLANS else "любой тариф"
        await msg.answer(
            f"✅ Промокод <code>{pr['code']}</code> создан!\n"
            f"• Скидка: <b>-{pr['discount_pct']}%</b> ({scope_s})\n"
            f"• Лимит активаций: <b>{lim_s}</b>",
            parse_mode="HTML",
        )
        if role == "mod":
            who = _format_tg_actor(msg.from_user.id, actor_uname, str(getattr(msg.from_user, "first_name", "") or ""))
            await notify_admin_text(
                f"🎟 <b>Помощник создал скидочный промокод</b>\n"
                f"• Кто: {who}\n"
                f"• Код: <code>{pr['code']}</code> → <b>-{pr['discount_pct']}%</b> ({html.escape(scope_s)}, лимит: {lim_s})",
                db=db,
            )

    @dp.message(Command("promos"))
    async def cmd_promos(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        await msg.answer(_promos_text(), parse_mode="HTML", reply_markup=_promos_kb())

    @dp.message(Command("promo_log"))
    async def cmd_promo_log(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        args = (msg.text or "").split()[1:]
        code_arg = args[0].strip() if args else None
        await msg.answer(_promo_log_text(code_arg), parse_mode="HTML", reply_markup=_promos_kb())

    @dp.message(Command("sales", "orders"))
    async def cmd_sales(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        await msg.answer(_recent_sales_text(), parse_mode="HTML", reply_markup=_treasury_kb_for(msg.from_user))

    @dp.message(Command("promo_del"))
    async def cmd_promo_del(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            return
        role = _role(msg.from_user)
        args = (msg.text or "").split()[1:]
        if not args:
            await msg.answer("Использование: <code>/promo_del КОД</code>", parse_mode="HTML")
            return
        ok = db.deactivate_promo_code(args[0])
        await msg.answer(
            f"🗑 Промокод <code>{html.escape(args[0].upper())}</code> отключён." if ok else "Промокод не найден.",
            parse_mode="HTML",
        )
        if ok and role == "mod":
            actor_uname = str(getattr(msg.from_user, "username", "") or "").strip().lstrip("@")
            who = _format_tg_actor(msg.from_user.id, actor_uname, str(getattr(msg.from_user, "first_name", "") or ""))
            await notify_admin_text(
                f"🗑 <b>Помощник отключил промокод</b> <code>{html.escape(args[0].upper())}</code>\n• Кто: {who}",
                db=db,
            )

    @dp.message(F.chat.type == "private")
    async def on_admin_text(msg: Message) -> None:
        if not msg.from_user or not _is_staff(msg.from_user):
            await msg.answer("⛔ Доступ только для администрации NO ITMO.")
            return
        actor_uid = msg.from_user.id
        fwd_ch = _extract_forwarded_channel(msg)
        if fwd_ch is not None and actor_uid not in admin_replying_ticket:
            if not _is_owner(msg.from_user):
                await msg.answer("⛔ Привязка обязательного канала доступна только владельцу.")
                return
            cid, ctitle = fwd_ch
            bound = await sync_required_channel_binding(db, str(cid), title=ctitle)
            cid_bound = bound["channel"]["chat_id"]
            ok, info = await _probe_user_bot_channel_access(cid_bound, actor_uid)
            url_warn = (
                "\n⚠️ <b>Ссылка на канал не определилась автоматически</b> — отправьте <code>/set_channel https://t.me/+...</code> (или дайте @no_itmo_bot право «Приглашать по ссылке»)."
                if bound["needs_manual_url"]
                else (f"\n🔗 Ссылка обновлена автоматически: <code>{html.escape(bound['channel']['url'])}</code>" if bound["url_synced"] else "")
            )
            probe_note = (
                f"✅ <b>Канал привязан и проверен!</b> Автоподписка активна (ваш статус: <code>{html.escape(info)}</code>).{url_warn}"
                if ok
                else f"⚠️ <b>Канал «{html.escape(bound['channel']['title'])}» (<code>{cid_bound}</code>) сохранён</b>, но @no_itmo_bot пока не администратор канала (<code>{html.escape(info)}</code>).{url_warn}\nДобавьте <b>@no_itmo_bot</b> в администраторы канала!"
            )
            txt, kb = _channel_status_panel()
            await msg.answer(probe_note + "\n\n" + txt, parse_mode="HTML", reply_markup=kb, disable_web_page_preview=True)
            return
        if actor_uid in admin_replying_ticket:
            if msg.text and msg.text.startswith("/"):
                admin_replying_ticket.pop(actor_uid, None)
                return
            t_code = admin_replying_ticket.pop(actor_uid)
            reply_txt = (msg.text or msg.caption or "").strip()
            if reply_txt:
                updated = db.reply_ticket(t_code, reply_txt)
                if updated:
                    ok, err = await deliver_ticket_reply_to_user(int(updated["tg_user_id"]), updated["code"], reply_txt)
                    if ok:
                        await msg.answer(
                            f"✅ Ответ по тикету <b>#{updated['code']}</b> доставлен пользователю в @no_itmo_bot.",
                            parse_mode="HTML",
                        )
                    else:
                        await msg.answer(
                            f"⚠️ Ответ сохранён в БД, но ошибка доставки: {html.escape(err)}",
                            parse_mode="HTML",
                        )
            return
        await msg.answer(_home_html_for(msg.from_user), parse_mode="HTML", reply_markup=_menu_kb_for(msg.from_user))

    # Фоновый мониторинг баланса OpenRouter -> алерт владельцам в админ-бот (< $5 по умолчанию)
    async def balance_watchdog() -> None:
        alerted = False
        first_check = True
        while True:
            await asyncio.sleep(60 if first_check else 600)
            first_check = False
            admin_ids = get_admin_tg_ids(db)
            if not admin_ids:
                continue
            bal = await router.fetch_openrouter_credits()
            if bal is None or bal.get("remaining") is None:
                continue
            rem_usd = float(bal["remaining"])
            if rem_usd < low_balance_usd and not alerted:
                alerted = True
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="💳 Пополнить OpenRouter", url="https://openrouter.ai/settings/credits")]
                    ]
                )
                for aid in admin_ids:
                    try:
                        await bot.send_message(
                            aid,
                            f"⚠️ <b>На OpenRouter мало токенов: ${rem_usd:.2f}</b> (порог &lt; ${low_balance_usd:g})\n"
                            "Пополните баланс OpenRouter, чтобы запросы не остановились.",
                            parse_mode="HTML",
                            reply_markup=kb,
                        )
                    except Exception:
                        pass
            elif rem_usd >= low_balance_usd:
                alerted = False

    watchdog_task = asyncio.create_task(balance_watchdog())
    try:
        log.info("Админ-бот NO ITMO запущен.")
        await dp.start_polling(bot, handle_signals=handle_signals)
    finally:
        watchdog_task.cancel()
        await bot.session.close()
        if owns_router:
            await router.close()
        if owns_db:
            db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    asyncio.run(run_admin_bot())
