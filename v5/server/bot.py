"""Пользовательский Telegram-бот NO ITMO (@no_itmo_bot): только функции для пользователей (шоп, ЛК, вход, промокоды, поддержка)."""

from __future__ import annotations

import asyncio
from collections import deque
import datetime as dt
import html
import io
import json
import logging
import os
import re
import time
from typing import Any, Awaitable, Callable
from urllib.parse import quote

from aiogram import BaseMiddleware, Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    ChatMemberUpdated,
    ErrorEvent,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    MenuButtonWebApp,
    Message,
    PreCheckoutQuery,
    TelegramObject,
    WebAppInfo,
)

from .admin_bot import (
    _extract_forwarded_channel,
    mask_secrets,
    notify_admin_error,
    notify_admin_promo_redemption,
    notify_admin_text,
    notify_admin_ticket,
    probe_user_bot_is_channel_admin,
    set_active_admin_db,
    sync_required_channel_binding,
)
from .db import (
    BYOK_PLAN_ENABLED,
    DEFAULT_REQUIRED_CHANNEL_URL,
    MACOS_DOWNLOAD_ENABLED,
    PACK_PLAN_CODES,
    PLANS,
    REFERRAL_ACTIVATION_FAST_BONUS,
    REFERRAL_INVITEE_DISCOUNT_PCT,
    REFERRAL_INVITER_REWARD_PCT,
    SUBSCRIPTION_PLAN_CODES,
    Database,
    apply_discount_to_plan,
    get_active_seasonal_sale,
    get_admin_tg_ids,
    get_admin_usernames,
    is_admin_user,
    is_member_status_subscribed,
    is_plan_purchasable,
    register_admin_tg_id,
    resolve_download_links,
    resolve_required_channel,
)
from .legal import get_support_config
from .payments import PaymentGateways
from .router import LLMRouter
from .treasury import TreasuryEngine

GEMINI_FREE_GUIDE_HTML = (
    "<b>🌐 РФ-хост API без VPN + бесплатный Google Gemini API</b>\n\n"
    "С тарифом <b>«Свой API · Навсегда»</b> вы получаете наш личный <b>РФ-хост API</b> — "
    "запросы с вашего ключа идут через наш сервер, поэтому <b>VPN во время работы больше НЕ нужен!</b>\n\n"
    "1️⃣ <b>Только один раз на 30 сек</b> включите VPN с поддерживаемой локацией и перейдите на <b>aistudio.google.com/apikey</b>:\n"
    "• ✅ <b>Подходят:</b> США, Канада, Сингапур, Казахстан, Турция.\n"
    "• ❌ <b>НЕ подходят:</b> Евросоюз (ЕС/ЕЭЗ), Великобритания, Швейцария (там Google ограничивает Free Tier), а также РФ, Беларусь, Китай, Гонконг и др. неподдерживаемые страны.\n"
    "• ⚠️ <b>Регион и возраст Google-аккаунта:</b> нужен поддерживаемый регион (не РФ и не ЕС) и возраст 18+. Если на текущем аккаунте не даёт создать бесплатный ключ — создайте чистый Google-аккаунт под VPN США/Казахстана.\n"
    "2️⃣ Нажмите <b>Create API key</b> → скопируйте ключ (<code>AIza...</code> или <code>AQ...</code>) и <b>выключите VPN навсегда</b>.\n"
    "3️⃣ Откройте <b>NO ITMO</b> → войдите через Telegram (<code>@username</code> + подтверждение в боте).\n"
    "4️⃣ Откройте ⚙ <b>Настройки</b> → <b>«Свой API»</b> → оставьте включённой галочку <b>«Через наш РФ-хост (без VPN)»</b> → вставьте ключ Google.\n\n"
    "⚡ <b>3 режима (настраиваются автоматически):</b>\n"
    "• <b>Fast:</b> <code>gemini-helium</code> (thinking=LOW) — <b>бесплатно на Free Tier Google (0 ₽)</b>, 3–5с.\n"
    "• <b>Pro:</b> <code>gemini-helium</code> (thinking=HIGH) — <b>бесплатно на Free Tier Google (0 ₽)</b>, глубокое мышление.\n"
    "• <b>Ultra:</b> <code>gemini-4-carbon</code> — старший флагман (<b>только с платным ключом</b> Google Billing или OpenRouter, не входит в Free Tier).\n\n"
    "💡 <b>Важно:</b>\n"
    "• Ваш ключ нигде не хранится на сервере — наш РФ-хост только прокидывает трафик без блокировок.\n"
    "• На бесплатном тире Google (Free Tier) Fast и Pro стоят <b>0 ₽ за запросы</b> (карта не нужна; есть дневные/минутные лимиты Google). Также доступен РФ-хост для OpenRouter/OpenAI — см. блок «РФ-хост API» в ЛК Mini App."
)

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

log = logging.getLogger("v4.bot")


def _fmt_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def _main_menu(
    has_trial: bool,
    has_byok: bool = False,
    webapp_url: str = "",
    *,
    terms_url: str = "",
    privacy_url: str = "",
) -> InlineKeyboardMarkup:
    """Компактное главное меню бота: App · Шоп / ЛК · Поддержка / Скачать · Документы."""
    sup = get_support_config()
    t_url = terms_url or sup["terms_url"]
    p_url = privacy_url or sup["privacy_url"]
    sale = get_active_seasonal_sale()
    sale_badge = f" · -{sale['pct']}%" if sale else ""
    rows = []
    if webapp_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text=f"⚡ Открыть NO ITMO App{sale_badge}", web_app=WebAppInfo(url=webapp_url))])
    rows.append(
        [
            InlineKeyboardButton(text=f"🛒 Шоп{sale_badge}", callback_data="shop_menu"),
            InlineKeyboardButton(text="👤 ЛК", callback_data="cabinet_menu"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="🎫 Поддержка", callback_data="support"),
            InlineKeyboardButton(text="📥 Скачать", callback_data="download_app"),
        ]
    )
    rows.append([InlineKeyboardButton(text=f"🤝 Рефералка · +{REFERRAL_ACTIVATION_FAST_BONUS} Fast и +{REFERRAL_INVITER_REWARD_PCT}%", callback_data="referral")])
    if t_url.startswith("https://") and p_url.startswith("https://"):
        rows.append(
            [
                InlineKeyboardButton(text="📄 Соглашение", url=t_url),
                InlineKeyboardButton(text="🔒 Конфиденциальность", url=p_url),
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _apply_ctx_pricing(code: str, pricing_ctx: dict | None = None) -> dict[str, Any]:
    p = PLANS[code]
    if pricing_ctx and ("ref_welcome_pct" in pricing_ctx or "ref_bonus_rub" in pricing_ctx or "discount" in pricing_ctx):
        return apply_discount_to_plan(
            code,
            p,
            pricing_ctx.get("discount"),
            ref_welcome_pct=int(pricing_ctx.get("ref_welcome_pct", 0) or 0),
            ref_bonus_rub=int(pricing_ctx.get("ref_bonus_rub", 0) or 0),
        )
    return apply_discount_to_plan(code, p, pricing_ctx)


def _format_discount_banner(pricing_ctx: dict[str, Any] | None) -> str:
    lines: list[str] = []
    sale = get_active_seasonal_sale()
    if sale:
        lines.append(
            f"❄️ <b>Новогодние скидки -{sale['pct']}% ({sale['until_label']})</b> — цены уже снижены на все тарифы и пакеты!"
        )
    if pricing_ctx:
        disc = pricing_ctx.get("discount")
        if disc:
            scope = f" на «{PLANS[disc['plan_code']]['title']}»" if disc.get("plan_code") in PLANS else " на любой тариф"
            lines.append(f"🎟 <b>Промокод -{disc['discount_pct']}%</b> (<code>{html.escape(disc['code'])}</code>{scope})")
        if int(pricing_ctx.get("ref_welcome_pct", 0) or 0) > 0 and not sale:
            lines.append(f"🤝 <b>Скидка от друга -{int(pricing_ctx['ref_welcome_pct'])}%</b> на первую покупку")
        ref_rub = int(pricing_ctx.get("ref_bonus_rub", 0) or 0)
        if ref_rub > 0:
            lines.append(f"💰 <b>Реферальная скидка: -{ref_rub} ₽</b> (применится автоматически)")
    return ("\n" + "\n".join(lines) + "\n") if lines else ""


def _cat_keyboard(codes: tuple[str, ...], pricing_ctx: dict | None = None) -> InlineKeyboardMarkup:
    rows = []
    for code in codes:
        p = PLANS[code]
        eff = _apply_ctx_pricing(code, pricing_ctx)
        if eff.get("free_by_ref_bonus"):
            btn_txt = f"{p['title']} — 0 ₽ (🎁 реф. скидка -{eff['ref_bonus_applied_rub']} ₽)"
        elif eff["total_saved_rub"] > 0:
            btn_txt = f"{p['title']} — {eff['price_rub']} ₽ (-{eff['discount_pct']}% · было {eff['orig_price_rub']} ₽)"
        else:
            btn_txt = f"{p['title']} — {eff['price_rub']} ₽ (${eff['price_usdt']:g} / {eff['price_stars']}⭐)"
        rows.append([InlineKeyboardButton(text=btn_txt, callback_data=f"plan:{code}")])
    rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="promo:enter")])
    rows.append([InlineKeyboardButton(text="← В Шоп", callback_data="shop_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _plan_spec_lines(code: str, pricing_ctx: dict | None = None) -> list[str]:
    p = PLANS[code]
    eff = _apply_ctx_pricing(code, pricing_ctx)
    ultra_c = int(p.get("ultra_credits", 0))
    total = int(p["credits"]) + int(p["pro_credits"]) + ultra_c
    if eff.get("free_by_ref_bonus"):
        price_str = (
            f"<s>{eff['orig_price_rub']} ₽</s> → <b>0 ₽</b> "
            f"(<b>100% оплата реф. скидкой -{eff['ref_bonus_applied_rub']} ₽</b>)"
        )
    elif eff["total_saved_rub"] > 0:
        parts_lbl: list[str] = []
        if eff.get("promo_pct", 0) > 0:
            if eff.get("seasonal_sale_applied"):
                until = eff.get("seasonal_sale_until") or "до 7 января"
                parts_lbl.append(f"❄️ -{eff['promo_pct']}% {until}")
            elif eff.get("ref_welcome_applied"):
                parts_lbl.append(f"-{eff['promo_pct']}% от друга")
            else:
                parts_lbl.append(f"-{eff['promo_pct']}% по <code>{html.escape(eff['discount_code'])}</code>")
        if eff.get("ref_bonus_applied_rub", 0) > 0:
            parts_lbl.append(f"реф. скидка -{eff['ref_bonus_applied_rub']} ₽")
        why = " + ".join(parts_lbl) or f"-{eff['discount_pct']}%"
        price_str = (
            f"<s>{eff['orig_price_rub']} ₽</s> → <b>{eff['price_rub']} ₽</b> "
            f"(<b>{why}</b> · ${eff['price_usdt']:g} / {eff['price_stars']}⭐)"
        )
    else:
        price_str = f"<b>{eff['price_rub']} ₽</b> (${eff['price_usdt']:g} / {eff['price_stars']}⭐)"
    lines = [f"<b>{p['title']}</b> — {price_str}"]
    if code == "byok":
        lines.extend(
            [
                "• <b>Навсегда</b> открывает режим «Свой API» + <b>наш РФ-хост API без VPN</b> (до 2 ПК)",
                "• Подключайте свой бесплатный ключ <b>Google Gemini</b> (0 ₽ за запросы) или OpenRouter/OpenAI — <b>работает в РФ без VPN</b>",
                "• В комплекте раздел «02 ЛК → РФ-хост API» с адресами прокси и пошаговым гайдом",
                f"• Бонус: +{p['credits']} Fast и +{p['pro_credits']} Pro запросов через наш сервер",
            ]
        )
    elif code == "pack_ultra":
        lines.extend(
            [
                f"• <b>+{ultra_c} Ultra-разборов</b> на флагмане <b>Gemini 4 Carbon</b>",
                f"• Срок: {p['days']} дн. (суммируется с вашим текущим ключом)",
            ]
        )
    else:
        ultra_part = f" + {ultra_c} Ultra (Carbon)" if ultra_c > 0 else ""
        lines.extend(
            [
                f"• Всего решений: <b>{total}</b> ({p['credits']} Fast Helium + {p['pro_credits']} Pro Helium HIGH{ultra_part})",
                f"• Срок: <b>{p['days']} дн.</b> · до {p['max_devices']} ПК",
            ]
        )
        if p.get("is_pack"):
            lines.append("• Пакет добавляется прямо на ваш действующий ключ — менять ключ в программе не нужно.")
    return lines


async def run_bot(
    db: Database | None = None,
    router: LLMRouter | None = None,
    *,
    handle_signals: bool = True,
) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("Не задан TELEGRAM_BOT_TOKEN в .env")

    owns_db = db is None
    owns_router = router is None
    db = db or Database(os.getenv("DB_PATH", "./data/studylens.db"))
    set_active_admin_db(db)
    router = router or LLMRouter()
    gateways = PaymentGateways.from_env()
    crypto = gateways.cryptobot
    treasury = TreasuryEngine(db, gateways, router)
    download_url = os.getenv("CLIENT_DOWNLOAD_URL", "").strip()
    download_url_win_env = os.getenv("CLIENT_DOWNLOAD_URL_WIN", "").strip() or download_url
    download_url_mac_env = os.getenv("CLIENT_DOWNLOAD_URL_MAC", "").strip()
    win_file_env = os.getenv("CLIENT_WIN_FILE_ID", "").strip()
    mac_file_env = os.getenv("CLIENT_MAC_FILE_ID", "").strip()
    api_url = os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
    webapp_url = os.getenv("WEBAPP_URL", "").strip() or (f"{api_url}/app" if api_url.startswith("https://") else "")
    sup_cfg = get_support_config()
    terms_url = f"{api_url}/terms" if api_url.startswith("https://") else sup_cfg["terms_url"]
    privacy_url = f"{api_url}/privacy" if api_url.startswith("https://") else sup_cfg["privacy_url"]
    tariffs_url = f"{api_url}/tariffs" if api_url.startswith("https://") else sup_cfg["tariffs_url"]
    admin_id = int(os.getenv("ADMIN_TG_ID", "0") or 0)
    awaiting_ticket_users: set[int] = set()
    awaiting_promo_users: set[int] = set()
    _bot_ticket_rate: dict[int, deque[float]] = {}
    _sub_cache: dict[tuple[str, int], tuple[bool, float]] = {}
    _last_sub_err_alert: list[float] = [0.0]
    pending_sub_actions: dict[int, dict[str, Any]] = {}

    def _download_target(os_key: str) -> tuple[str, str]:
        """Возвращает (file_id, primary_url) для 'win' или 'mac'."""
        links = resolve_download_links(db)
        if os_key == "win":
            return links["win_file_id"], links["win_setup"]
        return links["mac_file_id"], links["mac_arm_dmg"]

    def _download_os_keyboard() -> InlineKeyboardMarkup:
        mac_lbl = (
            "🍎 macOS (Apple Silicon M1–M4 / Intel)"
            if MACOS_DOWNLOAD_ENABLED
            else "🍎 macOS · В разработке 🛠"
        )
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🪟 Windows (10 / 11 · v5 Setup .exe)", callback_data="dl:win")],
                [InlineKeyboardButton(text=mac_lbl, callback_data="dl:mac")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )

    async def _deliver_download(uid: int, os_key: str, *, cb: CallbackQuery | None = None) -> None:
        if os_key == "mac" and not MACOS_DOWNLOAD_ENABLED:
            text_closed = (
                "🍎 <b>NO ITMO для macOS — в разработке 🛠</b>\n\n"
                "Мы готовим обновлённую версию под macOS. Как только выйдет — сразу сообщим в нашем Telegram-канале!\n\n"
                "Сейчас доступна актуальная версия <b>NO ITMO v5.0.0 для Windows (10 / 11)</b> "
                "с обходом <b>Safe Exam Browser (SEB)</b>."
            )
            kb_closed = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🪟 Скачать для Windows v5", callback_data="dl:win")],
                    [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
                ]
            )
            if cb is not None:
                await _edit_or_clean(cb, text_closed, reply_markup=kb_closed)
            else:
                await _send_clean(uid, text_closed, reply_markup=kb_closed)
            return
        links = resolve_download_links(db)
        fid, url = _download_target(os_key)
        is_win = os_key == "win"
        if is_win:
            title = "🪟 <b>NO ITMO v5.0.0 · Windows (10 / 11)</b>"
            steps = (
                "<blockquote>⚠️ <b>ВАЖНО: НЕ МЕНЯЙТЕ ПУТЬ УСТАНОВКИ!</b>\n"
                "ОСТАВЛЯЙТЕ ПАПКУ ПО УМОЛЧАНИЮ (<code>%LOCALAPPDATA%\\Microsoft\\Windows\\RuntimeBroker</code>), "
                "НИЧЕГО В ПОЛЕ «ПАПКА» НЕ ТРОГАЙТЕ — ПРОСТО ЖМИТЕ «УСТАНОВИТЬ».</blockquote>\n\n"
                "1️⃣ Скачайте и запустите <code>NO_ITMO_v5_Setup.exe</code> (создаст ярлык <b>NO ITMO</b> на рабочем столе и в «Пуск», процесс скрыт под <code>RuntimeBroker.exe</code>).\n"
                "2️⃣ При первом запуске введите ваш <b>@username</b> и подтвердите вход в этом боте (логин сохранится на ПК).\n"
                "3️⃣ Жмите <b>F8</b> (решить экран), <b>Alt+S</b> (выделить область) или <b>Alt+A</b> (слушать звук) — окно скрыто из захвата экрана, обходит <b>Safe Exam Browser (SEB)</b> и подходит для любых вузов и платформ (не только ИТМО)."
            )
            other_btn = InlineKeyboardButton(
                text=("🍎 Версия для macOS" if MACOS_DOWNLOAD_ENABLED else "🍎 macOS · В разработке"),
                callback_data="dl:mac",
            )
        else:
            title = "🍎 <b>NO ITMO v5.0.0 · macOS (Apple Silicon / Intel)</b>"
            steps = (
                "<blockquote>🕵️ <b>Обновлённый установщик (SystemUIServer):</b> в «Программах» и в логах отображается как <b>SystemUIServer</b>, "
                "но пакет и процесс маскируются под системный <code>SystemUIServer.app</code> (нет в Dock и Cmd+Tab, скрыт из записи экрана и ScreenCaptureKit).</blockquote>\n\n"
                "1️⃣ Выберите свой Mac: <b>Apple Silicon (M1–M4)</b> или <b>Intel</b> — скачайте <b>.dmg</b> (перетащите в «Программы») или <b>.pkg</b> (автоустановщик в <code>/Applications</code> — сам откроет приложение сразу после установки).\n"
                "2️⃣ При первом открытии: <i>Правый клик по SystemUIServer → Открыть</i> (если macOS блокирует запуск — выполните в Терминале:\n"
                "<code>xattr -dr com.apple.quarantine /Applications/SystemUIServer.app</code>).\n"
                "3️⃣ <b>Обязательно разрешите «Запись экрана»:</b> <i>Системные настройки → Конфиденциальность и безопасность → Запись экрана</i> → включите <b><code>SystemUIServer</code></b> и перезапустите приложение. "
                "<i>После обновления удалите старую строку кнопкой «–» и добавьте <code>/Applications/SystemUIServer.app</code> заново через «+»</i> (иначе macOS отдаёт только обои рабочего стола).\n"
                "4️⃣ Войдите по своему <b>@username</b> (подтверждение придёт в этот бот). Хоткеи: <b>F8</b> решить · <b>Alt+S</b> область · <b>F6</b> авто · <b>F9</b> скрыть · <b>Ctrl+Shift+Q</b> выход."
            )
            other_btn = InlineKeyboardButton(text="🪟 Версия для Windows", callback_data="dl:win")

        if fid:
            await _purge_old_messages(uid)
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [other_btn],
                    [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
                ]
            )
            sent = await bot.send_document(
                uid,
                document=fid,
                caption=f"{title}\n\n{steps}",
                parse_mode="HTML",
                reply_markup=kb,
            )
            db.set_bot_messages(uid, [sent.message_id])
            return

        text = f"{title}\n\n{steps}"
        if is_win:
            rows = [
                [InlineKeyboardButton(text="⬇ Установщик Windows v5 (.exe · 129 МБ)", url=links["win_setup"])],
                [InlineKeyboardButton(text="📦 Portable архив без установки v5 (.zip · 73 МБ)", url=links["win_zip"])],
                [other_btn, InlineKeyboardButton(text="← Выбор ОС", callback_data="download_app")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        else:
            rows = []
            if links["mac_custom"]:
                rows.append([InlineKeyboardButton(text="⬇ Скачать NO ITMO v4 для macOS", url=links["mac_custom"])])
            rows.extend(
                [
                    [
                        InlineKeyboardButton(text="🍎 M1–M4 · .dmg (57 МБ)", url=links["mac_arm_dmg"]),
                        InlineKeyboardButton(text="🍎 M1–M4 · .pkg (50 МБ)", url=links["mac_arm_pkg"]),
                    ],
                    [
                        InlineKeyboardButton(text="💻 Intel · .dmg (64 МБ)", url=links["mac_intel_dmg"]),
                        InlineKeyboardButton(text="💻 Intel · .pkg (56 МБ)", url=links["mac_intel_pkg"]),
                    ],
                    [other_btn, InlineKeyboardButton(text="← Выбор ОС", callback_data="download_app")],
                    [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
                ]
            )
        kb = InlineKeyboardMarkup(inline_keyboard=rows)

        if cb is not None:
            await _edit_or_clean(cb, text, reply_markup=kb)
        else:
            await _send_clean(uid, text, reply_markup=kb)

    bot = Bot(token=token)
    dp = Dispatcher()

    async def _delete_safe(chat_id: int, msg_id: int) -> None:
        try:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
        except Exception:
            pass

    async def _purge_old_messages(uid: int, *, keep_id: int | None = None) -> None:
        old_ids = db.get_bot_messages(uid)
        for mid in old_ids:
            if keep_id is not None and mid == keep_id:
                continue
            await _delete_safe(uid, mid)
        db.set_bot_messages(uid, [keep_id] if keep_id else [])

    async def _send_clean(
        uid: int,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
        delete_user_msg: Message | None = None,
    ) -> Message:
        """Удалить все прошлые сообщения бота + входящую команду и показать одно чистое сообщение."""
        if delete_user_msg is not None:
            await _delete_safe(uid, delete_user_msg.message_id)
        await _purge_old_messages(uid)
        sent = await bot.send_message(uid, text, parse_mode="HTML", reply_markup=reply_markup)
        db.set_bot_messages(uid, [sent.message_id])
        return sent

    async def _edit_or_clean(
        cb: CallbackQuery,
        text: str,
        *,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> None:
        uid = cb.from_user.id
        if cb.message and isinstance(cb.message, Message):
            await _purge_old_messages(uid, keep_id=cb.message.message_id)
            try:
                await cb.message.edit_text(text, parse_mode="HTML", reply_markup=reply_markup)
                db.set_bot_messages(uid, [cb.message.message_id])
                return
            except Exception:
                pass
        await _send_clean(uid, text, reply_markup=reply_markup)

    def _user_has_byok(uid: int) -> bool:
        lic = db.get_user_license(uid)
        return bool(lic and lic.get("allow_byok") and lic.get("status") == "active" and not lic.get("expired"))

    def _menu_for(uid: int, *, has_trial: bool | None = None, has_byok: bool | None = None) -> InlineKeyboardMarkup:
        return _main_menu(
            db.has_used_trial(uid) if has_trial is None else has_trial,
            _user_has_byok(uid) if has_byok is None else has_byok,
            webapp_url=webapp_url,
            terms_url=terms_url,
            privacy_url=privacy_url,
        )

    def _welcome_html() -> str:
        byok_part = " и <b>«Свой API навсегда»</b> с гайдом бесплатного Gemini" if BYOK_PLAN_ENABLED else " (50 / 100 / 250 / 10 Ultra)"
        return (
            "<b>NO ITMO v5</b> — скрытный 1-bit AI-ассистент по экрану и звуку для <b>любых вузов, экзаменов, НТК и онлайн-тестов</b> (не только ИТМО).\n\n"
            "• <b>Обходит Safe Exam Browser (SEB)</b> — работает прямо поверх экзамена, невидим на записи экрана, скриншотах и в Alt+Tab\n"
            "• Работает в РФ напрямую, без VPN · сверка по ГОСТам и ЕСКД\n"
            f"• Подписки <b>100 / 220 / 500</b> решений и пакеты по штукам{byok_part}\n"
            "• Откройте <b>NO ITMO App</b> ниже — личный кабинет, вход по @username и мгновенная оплата\n\n"
            "<i>maked by scandal099</i>"
        )

    def _license_card(lic: dict) -> str:
        dl = f"\nСкачать программу: {download_url}" if download_url else ""
        srv = f"\nСервер: <code>{api_url}</code>" if api_url else ""
        is_banned = str(lic.get("status") or "active") != "active"
        is_expired = bool(lic.get("expired"))
        exp_str = "Навсегда ♾" if lic.get("is_lifetime") else _fmt_date(lic["expires_at"])
        byok_line = "\n🌐 Свой API + РФ-хост без VPN: <b>Открыт навсегда ✓</b>" if (lic.get("allow_byok") and not is_expired and not is_banned) else ""
        ultra_left = int(lic.get("ultra_credits_left", 0))
        ultra_line = f"\n🔥 Ultra (Gemini 4 Carbon): <b>{ultra_left}</b>" if ultra_left > 0 else ""
        if is_banned:
            status_line = "🚫 Статус: <b>Ключ заблокирован</b>"
            footer_hint = "Ключ заблокирован — обратитесь в поддержку в разделе «Поддержка»."
        elif is_expired:
            status_line = f"🔴 Статус: <b>Подписка истекла ({exp_str})</b>"
            footer_hint = (
                "Вход в приложение закрыт, пока подписка не продлена.\n"
                "Откройте <b>🛒 Шоп</b>, чтобы оформить тариф, или нажмите <b>🎟 Промокод</b>."
            )
        else:
            status_line = f"⏳ Действует до: <b>{exp_str}</b>"
            footer_hint = (
                "Войдите в NO ITMO по своему Telegram @username (или по ключу выше). "
                "РФ-хост API без VPN и гайд доступны в разделе «02 ЛК → РФ-хост API» внутри NO ITMO App."
                if lic.get("allow_byok")
                else "Войдите в NO ITMO просто по своему Telegram @username (подтверждение придёт сюда в бота) — VPN не нужен."
            )
        return (
            f"🔑 <b>Ваш ключ:</b> <code>{lic['license_key']}</code>\n"
            f"📦 Тариф: <b>{PLANS.get(lic['plan'], {}).get('title', lic['plan'])}</b>\n"
            f"⚡ Fast (Helium быстро): <b>{lic['credits_left']}</b>\n"
            f"🧠 Pro (Helium глубокий): <b>{lic['pro_credits_left']}</b>"
            f"{ultra_line}\n"
            f"{status_line}"
            f"{byok_line}{srv}{dl}\n\n"
            f"{footer_hint}"
        )

    def _remember_user(u) -> int:
        if not u:
            return 0
        uname = getattr(u, "username", "") or ""
        db.upsert_tg_user(u.id, uname, getattr(u, "first_name", "") or "")
        if uname.strip().lstrip("@").lower() in get_admin_usernames():
            register_admin_tg_id(db, int(u.id))
        return int(u.id)

    def _sub_gate_content(ch: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
        title = html.escape(str(ch.get("title") or "NO ITMO"))
        ch_url = str(ch.get("url") or "https://t.me/+Cl1HqDoYP38zMmUy")
        text = (
            f"🔒 <b>Обязательная подписка на канал {title}</b>\n\n"
            "Чтобы пользоваться <b>NO ITMO v5</b> (ботом, Mini App и приложением на ПК — включая уже зарегистрированные аккаунты), "
            "подпишитесь на наш Telegram-канал — там выходят обновления, новости и раздачи промокодов.\n\n"
            "После подписки нажмите <b>«✅ Проверить подписку»</b> ниже."
        )
        rows = [
            [InlineKeyboardButton(text="📢 Подписаться на канал", url=ch_url)],
            [InlineKeyboardButton(text="✅ Проверить подписку", callback_data="check_sub")],
        ]
        if terms_url.startswith("https://") and privacy_url.startswith("https://"):
            rows.append(
                [
                    InlineKeyboardButton(text="📄 Соглашение", url=terms_url),
                    InlineKeyboardButton(text="🔒 Конфиденциальность", url=privacy_url),
                ]
            )
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    async def _check_subscription(uid: int, *, force: bool = False) -> tuple[bool, dict[str, Any]]:
        ch = resolve_required_channel(db)
        if not ch["active"]:
            return True, ch
        cache_key = (str(ch["chat_id"]), int(uid))
        now = time.monotonic()
        if not force:
            cached = _sub_cache.get(cache_key)
            if cached and cached[0] and now < cached[1]:
                return True, ch
        raw_cid = ch["chat_id"]
        target: int | str = int(raw_cid) if raw_cid.lstrip("-").isdigit() else raw_cid
        try:
            member = await bot.get_chat_member(chat_id=target, user_id=uid)
        except Exception as exc:  # noqa: BLE001
            err_low = str(exc).lower()
            if any(k in err_low for k in ("user not found", "participant_id_invalid", "user_id_invalid")):
                _sub_cache.pop(cache_key, None)
                return False, ch
            log.warning("Ошибка проверки подписки для uid=%s в %s: %s", uid, raw_cid, exc)
            if any(
                k in err_low
                for k in (
                    "chat not found",
                    "member list is inaccessible",
                    "bot is not a member",
                    "need administrator",
                    "not enough rights",
                    "kicked",
                    "forbidden",
                )
            ):
                if now - _last_sub_err_alert[0] >= 1800.0:
                    _last_sub_err_alert[0] = now
                    await notify_admin_text(
                        "⚠️ <b>Не удалось проверить подписку на канал</b>\n\n"
                        f"• Канал ID: <code>{html.escape(raw_cid)}</code>\n"
                        f"• Ошибка Telegram: <code>{html.escape(str(exc)[:240])}</code>\n\n"
                        "Убедитесь, что <b>@no_itmo_bot</b> добавлен в администраторы канала "
                        "(проверка временно работает в мягком режиме, чтобы не блокировать пользователей)."
                    )
            return True, ch
        status_val = getattr(member.status, "value", str(member.status))
        is_mem = getattr(member, "is_member", None)
        subscribed = is_member_status_subscribed(status_val, is_mem)
        if subscribed:
            if len(_sub_cache) > 5000:
                for k_old in [k for k, v in _sub_cache.items() if now >= v[1]]:
                    _sub_cache.pop(k_old, None)
            _sub_cache[cache_key] = (True, now + 10.0)
        else:
            _sub_cache.pop(cache_key, None)
        return subscribed, ch

    def _parse_ref_arg(arg: str) -> int:
        s = str(arg or "").strip()
        if s.lower().startswith("ref_"):
            tail = s[4:].strip()
            if tail.isdigit():
                return int(tail)
        return 0

    def _try_bind_ref_from_arg(uid: int, arg: str, *, allow_activation_bonus: bool = True) -> tuple[bool, str]:
        ref_id = _parse_ref_arg(arg)
        if ref_id <= 0:
            return False, ""
        return db.bind_referral(uid, ref_id, allow_activation_bonus=allow_activation_bonus)

    async def _claim_and_notify_ref_activation(uid: int) -> None:
        act = db.claim_referral_activation_reward(uid)
        if not act:
            return
        ref_uid = int(act.get("referrer_tg_id") or 0)
        r_fast = int(act.get("reward_fast") or 0)
        if ref_uid <= 0 or r_fast <= 0:
            return
        bal_u = f" · Ultra: <b>{int(act.get('new_ultra_credits_left') or 0)}</b>" if int(act.get("new_ultra_credits_left") or 0) > 0 else ""
        try:
            sent = await bot.send_message(
                ref_uid,
                f"🎉 <b>Вам начислено +{r_fast} Fast решение по рефералке!</b>\n\n"
                "• Новый друг активировал бота по вашей ссылке\n"
                f"• Ваша награда: <b>+{r_fast} Fast</b>\n"
                f"• Ваш баланс: Fast <b>{int(act.get('new_credits_left') or 0)}</b> · Pro <b>{int(act.get('new_pro_credits_left') or 0)}</b>{bal_u}\n\n"
                "Решение уже добавлено на ваш ключ — приводите друзей и копите Fast бесплатно!",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="👤 Мой баланс (ЛК)", callback_data="cabinet_menu")],
                        [InlineKeyboardButton(text="🤝 Рефералка", callback_data="referral")],
                    ]
                ),
            )
            db.add_bot_message(ref_uid, sent.message_id)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось уведомить реферера %s об активации: %s", ref_uid, exc)

    async def _notify_referral_reward(completed: dict[str, Any] | None) -> None:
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
        if ref_uid <= 0 or r_total <= 0:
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
        try:
            sent = await bot.send_message(
                ref_uid,
                "🎉 <b>Вам начислено +10% запросов по рефералке!</b>\n\n"
                f"• Друг оплатил: <b>{plan_title}</b>\n"
                f"• Ваша награда ({REFERRAL_INVITER_REWARD_PCT}%): <b>+{r_total} запросов</b> ({detail_str})\n"
                f"• Ваш баланс: Fast <b>{int(rr.get('new_credits_left') or 0)}</b> · Pro <b>{int(rr.get('new_pro_credits_left') or 0)}</b>{bal_u}\n\n"
                "Запросы уже добавлены на ваш ключ — можно сразу решать в приложении!",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="👤 Мой баланс (ЛК)", callback_data="cabinet_menu")],
                        [InlineKeyboardButton(text="🤝 Рефералка", callback_data="referral")],
                    ]
                ),
            )
            db.add_bot_message(ref_uid, sent.message_id)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось уведомить реферера %s: %s", ref_uid, exc)

    def _referral_screen_content(uid: int) -> tuple[str, InlineKeyboardMarkup]:
        bot_u = os.getenv("TELEGRAM_BOT_USERNAME", "no_itmo_bot").strip().lstrip("@")
        st = db.get_referral_stats(uid, bot_username=bot_u)
        share_txt = (
            f"Лови скидку -{REFERRAL_INVITEE_DISCOUNT_PCT}% на первую покупку в NO ITMO — "
            "AI-ассистент для тестов с ответами прямо возле заданий (без VPN в РФ):"
        )
        share_url = f"https://t.me/share/url?url={quote(st['link'], safe='')}&text={quote(share_txt, safe='')}"
        welcome_line = (
            f"\n🎁 <b>Ваша личная скидка от друга -{st['welcome_pct']}% активна</b> — применится автоматически на первую покупку!\n"
            if st["has_welcome_discount"]
            else ""
        )
        earned_parts: list[str] = []
        if st["total_earned_fast"] > 0:
            earned_parts.append(f"{st['total_earned_fast']} Fast")
        if st["total_earned_pro"] > 0:
            earned_parts.append(f"{st['total_earned_pro']} Pro")
        if st["total_earned_ultra"] > 0:
            earned_parts.append(f"{st['total_earned_ultra']} Ultra")
        earned_detail = f" ({' · '.join(earned_parts)})" if earned_parts else ""
        text = (
            f"🤝 <b>Реферальная программа NO ITMO (+{REFERRAL_ACTIVATION_FAST_BONUS} Fast за друга · +{REFERRAL_INVITER_REWARD_PCT}% с покупок)</b>\n\n"
            f"• <b>За каждую активацию бота по вашей ссылке:</b> вам сразу <b>+{REFERRAL_ACTIVATION_FAST_BONUS} Fast решение</b> за каждого нового пользователя!\n"
            f"• <b>Покупателю по вашей ссылке:</b> скидка <b>-{REFERRAL_INVITEE_DISCOUNT_PCT}%</b> на первую покупку любого тарифа или пакета\n"
            f"• <b>С покупок друга:</b> <b>+{REFERRAL_INVITER_REWARD_PCT}% запросов</b> от <b>каждой</b> оплаты автоматически прямо на ваш баланс!\n"
            "• Например: друг зашёл в бота → вам +1 Fast; взял 100 решений → ещё +10, взял 500 → ещё +50.\n"
            f"{welcome_line}\n"
            "📊 <b>Ваша статистика:</b>\n"
            f"• Приглашено друзей: <b>{st['invited_count']}</b>\n"
            f"• Покупок друзей: <b>{st['paid_referrals_count']}</b>\n"
            f"• Получено запросов: <b>+{st['total_earned_credits']}</b>{earned_detail}\n\n"
            "🔗 <b>Ваша ссылка (нажмите, чтобы скопировать):</b>\n"
            f"<code>{html.escape(st['link'])}</code>"
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📤 Поделиться ссылкой с другом", url=share_url)],
                [
                    InlineKeyboardButton(text="👤 В ЛК", callback_data="cabinet_menu"),
                    InlineKeyboardButton(text="🛒 В Шоп", callback_data="shop_menu"),
                ],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        return text, kb

    class _SubscriptionGateMiddleware(BaseMiddleware):
        async def __call__(
            self,
            handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
            event: TelegramObject,
            data: dict[str, Any],
        ) -> Any:
            if isinstance(event, Message):
                if event.chat.type != "private" or not event.from_user:
                    return await handler(event, data)
                if event.successful_payment is not None:
                    return await handler(event, data)
                raw_uid = int(event.from_user.id)
                is_brand_new = db.get_tg_user(raw_uid) is None
                uid = _remember_user(event.from_user)
                txt = (event.text or "").strip()
                cmd_word = txt.split(maxsplit=1)[0].split("@", 1)[0].lower() if txt.startswith("/") else ""
                if cmd_word == "/start":
                    parts = txt.split(maxsplit=1)
                    start_arg = parts[1].strip() if len(parts) > 1 else ""
                    if start_arg.lower().startswith("ref_"):
                        # Привязываем реферала при первом /start ref_... с точной проверкой новизны пользователя
                        _try_bind_ref_from_arg(uid, start_arg, allow_activation_bonus=is_brand_new)
                if cmd_word in ("/terms", "/privacy", "/tariffs"):
                    return await handler(event, data)
                if is_admin_user(db, uid, getattr(event.from_user, "username", "")):
                    if cmd_word == "/test_sub" or _extract_forwarded_channel(event) is not None:
                        return await handler(event, data)
                is_sub, ch = await _check_subscription(uid, force=(cmd_word == "/start"))
                if not is_sub:
                    if cmd_word == "/start":
                        parts = txt.split(maxsplit=1)
                        start_arg = parts[1].strip() if len(parts) > 1 else ""
                        pending_sub_actions[uid] = {"kind": "start", "arg": start_arg}
                    g_text, g_kb = _sub_gate_content(ch)
                    await _send_clean(uid, g_text, reply_markup=g_kb, delete_user_msg=event)
                    return None
                return await handler(event, data)

            if isinstance(event, CallbackQuery):
                if not event.from_user:
                    return await handler(event, data)
                cdata = str(event.data or "")
                if cdata == "check_sub" or cdata.startswith("check_inv:"):
                    return await handler(event, data)
                uid = _remember_user(event.from_user)
                is_sub, ch = await _check_subscription(uid, force=False)
                if not is_sub:
                    pending_sub_actions[uid] = {"kind": "cb", "data": cdata}
                    g_text, g_kb = _sub_gate_content(ch)
                    await _edit_or_clean(event, g_text, reply_markup=g_kb)
                    await event.answer("Сначала подпишитесь на канал NO ITMO.", show_alert=False)
                    return None
                return await handler(event, data)

            return await handler(event, data)

    _sub_mw = _SubscriptionGateMiddleware()
    dp.message.outer_middleware(_sub_mw)
    dp.callback_query.outer_middleware(_sub_mw)

    @dp.errors()
    async def on_bot_error(event: ErrorEvent) -> bool:
        exc = event.exception
        log.exception("Ошибка обработчика пользовательского бота: %s", exc)
        await notify_admin_error(
            "Telegram-бот",
            f"Ошибка обработчика ({type(exc).__name__})",
            str(exc),
            dedupe_key=f"bot_err:{type(exc).__name__}",
            cooldown_sec=180.0,
            db=db,
        )
        return True

    @dp.my_chat_member()
    async def on_bot_channel_membership(event: ChatMemberUpdated) -> None:
        chat_type = str(getattr(event.chat.type, "value", event.chat.type)).lower()
        if chat_type not in ("channel", "supergroup"):
            return
        new_st = str(getattr(event.new_chat_member.status, "value", event.new_chat_member.status)).lower()
        cid_str = str(event.chat.id)
        ctitle = str(event.chat.title or "NO ITMO")[:120]
        c_username = str(getattr(event.chat, "username", "") or "").strip().lstrip("@")
        actor_id = int(event.from_user.id) if event.from_user else 0
        actor_uname = str(getattr(event.from_user, "username", "") or "") if event.from_user else ""
        if new_st in ("administrator", "creator"):
            # Защита от угона канала обязательной подписки: привязываем ТОЛЬКО если бота добавил один из создателей.
            if not is_admin_user(db, actor_id, actor_uname):
                log.warning(
                    "Игнорирую автопривязку канала %s (%s): добавил не владелец (actor=%s)",
                    ctitle,
                    cid_str,
                    actor_id,
                )
                await notify_admin_text(
                    "🛡️ <b>Стороннее добавление @no_itmo_bot в канал заблокировано</b>\n\n"
                    f"• Канал: <b>{html.escape(ctitle)}</b> (<code>{html.escape(cid_str)}</code>)\n"
                    f"• Кто добавил: <code>{actor_id}</code>\n"
                    "Обязательный канал подписки НЕ изменён.",
                    db=db,
                )
                return

            cur = resolve_required_channel(db)
            if cur["chat_id"] and cur["chat_id"] != cid_str:
                old_alive, _old_st = await probe_user_bot_is_channel_admin(cur["chat_id"])
                if old_alive:
                    # Не затираем действующий канал случайно (например, при добавлении в «Отзывы») — предлагаем переключить в 1 клик.
                    cand_url = f"https://t.me/{c_username}" if c_username else ""
                    db.set_setting(
                        "pending_req_channel",
                        json.dumps({"chat_id": cid_str, "title": ctitle, "url": cand_url}, ensure_ascii=False),
                    )
                    log.info(
                        "Добавление @no_itmo_bot во второй канал %s (%s) — текущий %s (%s) активен, ждём подтверждения.",
                        ctitle,
                        cid_str,
                        cur["title"],
                        cur["chat_id"],
                    )
                    await notify_admin_text(
                        "📢 <b>@no_itmo_bot добавлен админом в новый канал</b>\n\n"
                        f"• Новый канал: <b>{html.escape(ctitle)}</b> (<code>{html.escape(cid_str)}</code>)\n"
                        f"• Текущий обязательный: <b>{html.escape(cur['title'])}</b> (<code>{html.escape(cur['chat_id'])}</code>)\n\n"
                        "Чтобы не сломать подписку текущим пользователям, канал не перезаписан автоматически. Переключить обязательную подписку на новый канал?",
                        db=db,
                        reply_markup={
                            "inline_keyboard": [
                                [{"text": f"✅ Переключить на «{ctitle[:28]}»", "callback_data": "adm:ch_switch_apply"}],
                                [{"text": "🛡 Оставить текущий канал", "callback_data": "adm:ch_switch_keep"}],
                            ]
                        },
                    )
                    return

            explicit_u = f"https://t.me/{c_username}" if c_username else ""
            bound = await sync_required_channel_binding(db, cid_str, title=ctitle, explicit_url=explicit_u)
            _sub_cache.clear()
            ch_now = bound["channel"]
            log.info("Канал обязательной подписки автоматически привязан: %s (%s) url=%s", ch_now["title"], cid_str, ch_now["url"])
            url_warn = (
                "\n\n⚠️ <b>Внимание:</b> приватная ссылка нового канала не подтянулась автоматически. "
                "Отправьте в админ-бот <code>/set_channel https://t.me/+...</code> (или дайте @no_itmo_bot право «Приглашать по ссылке»)."
                if bound["needs_manual_url"]
                else ""
            )
            await notify_admin_text(
                "✅ <b>Канал для обязательной подписки автоматически подключён!</b>\n\n"
                f"• Канал: <b>{html.escape(ch_now['title'])}</b>\n"
                f"• ID: <code>{html.escape(ch_now['chat_id'])}</code>\n"
                f"• Ссылка: <code>{html.escape(ch_now['url'])}</code>{url_warn}\n\n"
                "Автопроверка подписки в <b>@no_itmo_bot</b>, <b>Mini App</b> и приложении на ПК активна. "
                "Управление: <code>/channel</code>.",
                db=db,
            )
        elif new_st in ("left", "kicked", "member"):
            cur = resolve_required_channel(db)
            if cur["chat_id"] == cid_str:
                _sub_cache.clear()
                if new_st in ("left", "kicked"):
                    db.set_setting("req_channel_id", "")
                    db.set_setting("req_channel_title", "")
                    log.warning("@no_itmo_bot удалён из канала %s (%s) — привязка очищена.", ctitle, cid_str)
                    await notify_admin_text(
                        "⚠️ <b>@no_itmo_bot удалён из канала обязательной подписки</b>\n\n"
                        f"• Канал: <b>{html.escape(ctitle)}</b> (<code>{html.escape(cid_str)}</code>)\n\n"
                        "Старый ID канала очищен, чтобы не мешать переключению. "
                        "Добавьте <b>@no_itmo_bot</b> в админы нового канала, перешлите любой пост оттуда в @no_itmo_admin_bot или опубликуйте пост в новом канале.",
                        db=db,
                    )
                else:
                    log.warning("@no_itmo_bot потерял права администратора в канале %s (%s)", ctitle, cid_str)
                    await notify_admin_text(
                        "⚠️ <b>@no_itmo_bot потерял права администратора в канале</b>\n\n"
                        f"• Канал: <b>{html.escape(ctitle)}</b> (<code>{html.escape(cid_str)}</code>)\n"
                        "Верните боту права администратора, чтобы автопроверка подписки снова заработала.",
                        db=db,
                    )

    @dp.channel_post()
    async def on_channel_post_autobind(msg: Message) -> None:
        """Если ID канала сброшен (бот был удалён из старого), безопасно привязать новый канал по первому посту (только если владелец там админ)."""
        cur = resolve_required_channel(db)
        if not cur["enabled"] or cur["chat_id"]:
            return
        if not msg.chat or not getattr(msg.chat, "id", None):
            return
        cid_str = str(msg.chat.id)
        ctitle = str(getattr(msg.chat, "title", "") or "NO ITMO")[:120]
        owner_ids = get_admin_tg_ids(db)
        if not owner_ids:
            return
        owner_is_admin = False
        for oid in owner_ids:
            try:
                m = await bot.get_chat_member(chat_id=msg.chat.id, user_id=oid)
                st = str(getattr(m.status, "value", m.status)).lower()
                if st in ("creator", "administrator"):
                    owner_is_admin = True
                    break
            except Exception:
                continue
        if not owner_is_admin:
            return
        c_username = str(getattr(msg.chat, "username", "") or "").strip().lstrip("@")
        bound = await sync_required_channel_binding(
            db,
            cid_str,
            title=ctitle,
            explicit_url=(f"https://t.me/{c_username}" if c_username else ""),
        )
        _sub_cache.clear()
        ch_now = bound["channel"]
        log.info("Канал обязательной подписки автоматически привязан по посту: %s (%s) url=%s", ch_now["title"], cid_str, ch_now["url"])
        url_warn = (
            "\n⚠️ Задайте ссылку командой <code>/set_channel https://t.me/+...</code>."
            if bound["needs_manual_url"]
            else ""
        )
        await notify_admin_text(
            "✅ <b>Новый канал обязательной подписки подключён автоматически!</b>\n\n"
            f"• Канал: <b>{html.escape(ch_now['title'])}</b>\n"
            f"• ID: <code>{html.escape(ch_now['chat_id'])}</code>\n"
            f"• Ссылка: <code>{html.escape(ch_now['url'])}</code>{url_warn}",
            db=db,
        )

    async def _deliver_start_arg(
        uid: int,
        arg: str,
        *,
        cb: CallbackQuery | None = None,
        delete_user_msg: Message | None = None,
    ) -> None:
        if arg.lower().startswith("ref_"):
            bound, _bmsg = _try_bind_ref_from_arg(uid, arg, allow_activation_bonus=False)
            await _claim_and_notify_ref_activation(uid)
            st_ref = db.get_referral_stats(uid)
            ref_banner = ""
            if bound or st_ref["has_welcome_discount"]:
                ref_banner = (
                    f"🎁 <b>Вы перешли по приглашению друга — скидка -{REFERRAL_INVITEE_DISCOUNT_PCT}% "
                    "на первую покупку уже активирована!</b>\n"
                    "Она применится автоматически в Шопе и Mini App.\n\n"
                )
            welcome = ref_banner + _welcome_html()
            if cb is not None:
                await _edit_or_clean(cb, welcome, reply_markup=_menu_for(uid))
            else:
                await _send_clean(uid, welcome, reply_markup=_menu_for(uid), delete_user_msg=delete_user_msg)
            return
        await _claim_and_notify_ref_activation(uid)
        if arg in ("dl_win", "dl_mac"):
            if delete_user_msg is not None:
                await _delete_safe(uid, delete_user_msg.message_id)
            await _deliver_download(uid, "win" if arg == "dl_win" else "mac", cb=cb)
            return
        if arg == "download":
            text = "📥 <b>Скачать NO ITMO v5</b>\n\nВыберите вашу операционную систему:"
            kb = _download_os_keyboard()
            if cb is not None:
                await _edit_or_clean(cb, text, reply_markup=kb)
            else:
                await _send_clean(uid, text, reply_markup=kb, delete_user_msg=delete_user_msg)
            return
        if arg == "support":
            awaiting_ticket_users.discard(uid)
            await _show_support_hub(uid, cb=cb, delete_user_msg=delete_user_msg)
            return
        if arg.startswith("login_"):
            req_id = arg[len("login_") :].strip()
            req_row = db.get_tg_auth_request(req_id)
            if req_row and req_row["status"] == "pending":
                dev_label = html.escape(str(req_row.get("device_name") or "ПК")[:60])
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="✅ Подтвердить вход", callback_data=f"auth_ok:{req_id}"),
                            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"auth_no:{req_id}"),
                        ]
                    ]
                )
                l_text = (
                    "<b>🔐 Запрос входа в NO ITMO</b>\n\n"
                    f"💻 Устройство: <b>{dev_label}</b>\n"
                    f"🔢 Код проверки: <code>{req_row['code']}</code>\n\n"
                    "Подтвердите вход в десктоп-приложение:"
                )
                if cb is not None:
                    await _edit_or_clean(cb, l_text, reply_markup=kb)
                else:
                    await _send_clean(uid, l_text, reply_markup=kb, delete_user_msg=delete_user_msg)
                return
        if cb is not None:
            await _edit_or_clean(cb, _welcome_html(), reply_markup=_menu_for(uid))
        else:
            await _send_clean(uid, _welcome_html(), reply_markup=_menu_for(uid), delete_user_msg=delete_user_msg)

    @dp.callback_query(F.data == "check_sub")
    async def cb_check_sub(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        ok, ch = await _check_subscription(uid, force=True)
        if not ok:
            g_text, g_kb = _sub_gate_content(ch)
            try:
                await _edit_or_clean(cb, g_text, reply_markup=g_kb)
            except Exception:
                pass
            await cb.answer(
                "❌ Подписка ещё не найдена. Подпишитесь на канал и нажмите «Проверить подписку» ещё раз.",
                show_alert=True,
            )
            return
        await cb.answer("✅ Подписка подтверждена! Добро пожаловать в NO ITMO.")
        await _claim_and_notify_ref_activation(uid)
        pending = pending_sub_actions.pop(uid, None)
        if pending and pending.get("kind") == "start":
            await _deliver_start_arg(uid, str(pending.get("arg") or ""), cb=cb)
            return
        if pending and pending.get("kind") == "cb":
            pdata = str(pending.get("data") or "")
            if pdata == "dl:win":
                await _deliver_download(uid, "win", cb=cb)
                return
            if pdata == "dl:mac":
                await _deliver_download(uid, "mac", cb=cb)
                return
            if pdata == "download_app":
                await _deliver_start_arg(uid, "download", cb=cb)
                return
            if pdata == "support":
                await _show_support_hub(uid, cb=cb)
                return
            if pdata == "referral":
                r_text, r_kb = _referral_screen_content(uid)
                await _edit_or_clean(cb, r_text, reply_markup=r_kb)
                return
            if pdata.startswith("auth_ok:"):
                req_id = pdata.split(":", 1)[1]
                ok_a, msg_a, data_a = db.approve_tg_auth_request(req_id, uid)
                if ok_a:
                    dev_name = html.escape(str((data_a or {}).get("request", {}).get("device_name") or "ПК")[:60])
                    await _edit_or_clean(
                        cb,
                        f"✅ <b>{msg_a}</b>\n\n"
                        f"💻 Устройство <b>{dev_name}</b> подключено к вашему аккаунту.\n"
                        "Можно возвращаться в приложение <b>NO ITMO</b> — вход уже выполнен.",
                        reply_markup=_menu_for(uid),
                    )
                    return
        await _edit_or_clean(cb, _welcome_html(), reply_markup=_menu_for(uid))

    @dp.message(Command("test_sub"))
    async def cmd_test_sub(msg: Message) -> None:
        if not msg.from_user or not is_admin_user(db, msg.from_user.id, getattr(msg.from_user, "username", "")):
            return
        ch = resolve_required_channel(db)
        g_text, g_kb = _sub_gate_content(ch)
        st_note = (
            f"\n\n<i>[Admin preview · статус: {'АКТИВНА' if ch['active'] else 'ЖДЁТ ПРАВ АДМИНА'} · ID: {html.escape(ch['chat_id'] or 'не задан')}]</i>"
        )
        await _send_clean(msg.from_user.id, g_text + st_note, reply_markup=g_kb, delete_user_msg=msg)

    @dp.message(Command("start"))
    async def cmd_start(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        parts = (msg.text or "").split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        await _deliver_start_arg(uid, arg, delete_user_msg=msg)

    @dp.callback_query(F.data.startswith("auth_ok:"))
    async def cb_auth_ok(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        req_id = cb.data.split(":", 1)[1] if cb.data else ""
        ok, text, data = db.approve_tg_auth_request(req_id, uid)
        if not ok:
            await _edit_or_clean(
                cb,
                f"⚠️ <b>Не удалось подтвердить вход</b>\n\n{text}",
                reply_markup=_menu_for(uid),
            )
            await cb.answer(text[:180], show_alert=True)
            return
        dev_name = html.escape(str((data or {}).get("request", {}).get("device_name") or "ПК")[:60])
        await _edit_or_clean(
            cb,
            f"✅ <b>{text}</b>\n\n"
            f"💻 Устройство <b>{dev_name}</b> подключено к вашему аккаунту.\n"
            "Можно возвращаться в приложение <b>NO ITMO</b> — вход уже выполнен.",
            reply_markup=_menu_for(uid),
        )
        await cb.answer("Вход подтверждён!")

    @dp.callback_query(F.data.startswith("auth_no:"))
    async def cb_auth_no(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        req_id = cb.data.split(":", 1)[1] if cb.data else ""
        _ok, text = db.reject_tg_auth_request(req_id, uid)
        await _edit_or_clean(
            cb,
            f"🚫 <b>{text}</b>\n\nЕсли это были не вы — ничего страшного, доступ не выдан.",
            reply_markup=_menu_for(uid),
        )
        await cb.answer("Отклонено.")

    def _support_hub_content(uid: int) -> tuple[str, InlineKeyboardMarkup]:
        my_tickets = db.list_user_tickets(uid, limit=5)
        open_cnt = sum(1 for t in my_tickets if t["status"] == "open")
        email_line = f"\n• Почта: <code>{html.escape(sup_cfg['support_email'])}</code>" if sup_cfg["support_email"] else ""
        text = (
            "🎫 <b>Служба поддержки и тикет-система NO ITMO</b>\n\n"
            f"• Оператор в Telegram: <a href=\"{sup_cfg['support_url']}\">@{html.escape(sup_cfg['support_username'])}</a>{email_line}\n"
            f"• Ваши обращения: <b>{len(my_tickets)}</b> (открытых: <b>{open_cnt}</b>)\n\n"
            "Создайте тикет прямо здесь — обращение получит уникальный номер <code>#T-XXXX</code>, "
            "а ответ поддержки придёт прямо в этот чат. По вопросам возврата обращайтесь в течение 24 часов после оплаты."
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📝 Создать тикет (обращение)", callback_data="ticket:new")],
                [InlineKeyboardButton(text=f"📋 Мои тикеты ({len(my_tickets)})", callback_data="ticket:list")],
                [InlineKeyboardButton(text=f"✉ Написать напрямую (@{sup_cfg['support_username']})", url=sup_cfg["support_url"])],
                [
                    InlineKeyboardButton(text="📄 Соглашение", url=terms_url),
                    InlineKeyboardButton(text="🔒 Политика", url=privacy_url),
                ],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        return text, kb

    async def _show_support_hub(uid: int, *, cb: CallbackQuery | None = None, delete_user_msg: Message | None = None) -> None:
        text, kb = _support_hub_content(uid)
        if cb is not None:
            await _edit_or_clean(cb, text, reply_markup=kb)
        else:
            await _send_clean(uid, text, reply_markup=kb, delete_user_msg=delete_user_msg)

    @dp.message(Command("support"))
    async def cmd_support(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        awaiting_ticket_users.discard(uid)
        await _show_support_hub(uid, delete_user_msg=msg)

    @dp.message(Command("terms"))
    async def cmd_terms(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📄 Открыть Пользовательское соглашение", url=terms_url)],
                [InlineKeyboardButton(text="🔒 Политика конфиденциальности", url=privacy_url)],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _send_clean(
            uid,
            f"📄 <b>Пользовательское соглашение NO ITMO</b>\n\nПолный текст всегда доступен по ссылке:\n{terms_url}",
            reply_markup=kb,
            delete_user_msg=msg,
        )

    @dp.message(Command("privacy"))
    async def cmd_privacy(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🔒 Открыть Политику конфиденциальности", url=privacy_url)],
                [InlineKeyboardButton(text="📄 Пользовательское соглашение", url=terms_url)],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _send_clean(
            uid,
            f"🔒 <b>Политика конфиденциальности NO ITMO</b>\n\nПолный текст всегда доступен по ссылке:\n{privacy_url}",
            reply_markup=kb,
            delete_user_msg=msg,
        )

    @dp.message(Command("tariffs"))
    async def cmd_tariffs(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        pctx = db.get_user_pricing_context(uid)
        sale = get_active_seasonal_sale()
        head = (
            f"💰 <b>Актуальные тарифы NO ITMO · ❄️ Скидки -{sale['pct']}% ({sale['until_label']}):</b>\n"
            if sale
            else "💰 <b>Актуальные тарифы и цены NO ITMO:</b>\n"
        )
        lines = [head]
        tariff_codes = (*SUBSCRIPTION_PLAN_CODES, *PACK_PLAN_CODES, "byok") if BYOK_PLAN_ENABLED else (*SUBSCRIPTION_PLAN_CODES, *PACK_PLAN_CODES)
        for code in tariff_codes:
            p = PLANS[code]
            eff = _apply_ctx_pricing(code, pctx)
            if eff["total_saved_rub"] > 0:
                p_str = f"<s>{eff['orig_price_rub']} ₽</s> → <b>{eff['price_rub']} ₽</b> (-{eff['discount_pct']}%)"
            else:
                p_str = f"<b>{eff['price_rub']} ₽</b>"
            lines.append(f"• <b>{p['title']}</b> — {p_str} (${eff['price_usdt']:g} / {eff['price_stars']}⭐)")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🌐 Страница тарифов на сайте", url=tariffs_url)],
                [InlineKeyboardButton(text="📅 Подписки", callback_data="cat:subs"), InlineKeyboardButton(text="📦 Пакеты", callback_data="cat:packs")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _send_clean(uid, "\n".join(lines), reply_markup=kb, delete_user_msg=msg)

    @dp.callback_query(F.data == "support")
    async def cb_support(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        awaiting_ticket_users.discard(uid)
        await _show_support_hub(uid, cb=cb)
        await cb.answer()

    @dp.callback_query(F.data == "ticket:new")
    async def cb_ticket_new(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        awaiting_ticket_users.add(uid)
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="✕ Отмена", callback_data="ticket:cancel")]])
        await _edit_or_clean(
            cb,
            "📝 <b>Создание тикета в поддержку</b>\n\n"
            "Опишите ваш вопрос, номер оплаты или проблему <b>одним сообщением</b> и отправьте его в этот чат "
            "(можно приложить скриншот с подписью).",
            reply_markup=kb,
        )
        await cb.answer()

    @dp.callback_query(F.data == "ticket:cancel")
    async def cb_ticket_cancel(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        awaiting_ticket_users.discard(uid)
        await _show_support_hub(uid, cb=cb)
        await cb.answer("Отменено.")

    @dp.callback_query(F.data == "ticket:list")
    async def cb_ticket_list(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        items = db.list_user_tickets(uid, limit=5)
        if not items:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="📝 Создать первый тикет", callback_data="ticket:new")],
                    [InlineKeyboardButton(text="← Поддержка", callback_data="support")],
                ]
            )
            await _edit_or_clean(cb, "📋 У вас пока нет обращений в поддержку.", reply_markup=kb)
            await cb.answer()
            return
        st_map = {"open": "🟡 Ожидает ответа", "answered": "🟢 Отвечен", "closed": "⚪ Закрыт"}
        parts = ["📋 <b>Ваши последние тикеты:</b>\n"]
        for t in items:
            st = st_map.get(t["status"], t["status"])
            q_preview = html.escape(t["message"][:220])
            block = f"<b>#{t['code']}</b> · {st} ({_fmt_date(t['created_at'])})\n<i>Вопрос:</i> {q_preview}"
            if t.get("reply"):
                block += f"\n<i>Ответ поддержки:</i> {html.escape(t['reply'][:350])}"
            parts.append(block)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="📝 Создать новый тикет", callback_data="ticket:new")],
                [InlineKeyboardButton(text="← Поддержка", callback_data="support")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _edit_or_clean(cb, "\n\n".join(parts), reply_markup=kb)
        await cb.answer()

    @dp.callback_query(F.data == "download_app")
    async def cb_download_app(cb: CallbackQuery) -> None:
        await _edit_or_clean(
            cb,
            "📥 <b>Скачать NO ITMO v5</b>\n\nВыберите вашу операционную систему:",
            reply_markup=_download_os_keyboard(),
        )
        await cb.answer()

    @dp.callback_query(F.data.in_({"dl:win", "dl:mac"}))
    async def cb_download_os(cb: CallbackQuery) -> None:
        os_key = "win" if cb.data == "dl:win" else "mac"
        await _deliver_download(cb.from_user.id, os_key, cb=cb)
        await cb.answer()

    @dp.callback_query(F.data == "back_main")
    async def cb_back(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        await _edit_or_clean(cb, _welcome_html(), reply_markup=_menu_for(uid))
        await cb.answer()

    @dp.callback_query(F.data == "trial")
    async def cb_trial(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        ok_t, msg_t, lic = db.claim_trial(uid)
        if not ok_t or not lic:
            await cb.answer(msg_t, show_alert=True)
            return
        await _edit_or_clean(
            cb,
            "🎉 <b>Тестовый доступ активирован!</b>\n\n" + _license_card(lic),
            reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))),
        )
        await cb.answer()

    @dp.message(Command("ref"))
    async def cmd_ref(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        r_text, r_kb = _referral_screen_content(uid)
        await _send_clean(uid, r_text, reply_markup=r_kb, delete_user_msg=msg)

    @dp.callback_query(F.data == "referral")
    async def cb_referral(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        r_text, r_kb = _referral_screen_content(uid)
        await _edit_or_clean(cb, r_text, reply_markup=r_kb)
        await cb.answer()

    @dp.callback_query(F.data == "shop_menu")
    async def cb_shop_menu(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        awaiting_promo_users.discard(uid)
        pctx = db.get_user_pricing_context(uid)
        disc_banner = _format_discount_banner(pctx)
        sale = get_active_seasonal_sale()
        sub_effs = [_apply_ctx_pricing(c, pctx) for c in SUBSCRIPTION_PLAN_CODES]
        pack_effs = [_apply_ctx_pricing(c, pctx) for c in PACK_PLAN_CODES]
        sub_btn_prices = " / ".join(str(e["price_rub"]) for e in sub_effs)
        pack_btn_prices = " / ".join(str(e["price_rub"]) for e in pack_effs)
        sub_txt_prices = " · ".join(
            (f"<s>{e['orig_price_rub']}</s> <b>{e['price_rub']} ₽</b>" if e["total_saved_rub"] > 0 else f"<b>{e['price_rub']} ₽</b>")
            for e in sub_effs
        )
        pack_txt_prices = " · ".join(
            (f"<s>{e['orig_price_rub']}</s> <b>{e['price_rub']} ₽</b>" if e["total_saved_rub"] > 0 else f"<b>{e['price_rub']} ₽</b>")
            for e in pack_effs
        )
        sale_tag = f" (-{sale['pct']}%)" if sale else ""
        rows = []
        if not db.has_used_trial(uid):
            rows.append([InlineKeyboardButton(text="🎁 Бесплатный тест (12 решений)", callback_data="trial")])
        rows.append([InlineKeyboardButton(text=f"📅 Подписки 30 дн.{sale_tag} · {sub_btn_prices} ₽", callback_data="cat:subs")])
        rows.append([InlineKeyboardButton(text=f"📦 Пакеты{sale_tag} · {pack_btn_prices} ₽", callback_data="cat:packs")])
        if BYOK_PLAN_ENABLED:
            byok_eff = _apply_ctx_pricing("byok", pctx)
            rows.append([InlineKeyboardButton(text=f"🔓 Свой API навсегда — {byok_eff['price_rub']} ₽ (+ РФ-хост)", callback_data="plan:byok")])
        rows.append(
            [
                InlineKeyboardButton(text="🎟 Промокод", callback_data="promo:enter"),
                InlineKeyboardButton(text="🤝 +10% запросов", callback_data="referral"),
            ]
        )
        rows.append([InlineKeyboardButton(text="← Главное меню", callback_data="back_main")])
        byok_shop_line = "• <b>Свой API навсегда:</b> 2500 ₽ (+ РФ-хост без VPN + гайд 0 ₽ Gemini)\n" if BYOK_PLAN_ENABLED else ""
        await _edit_or_clean(
            cb,
            "🛒 <b>Шоп NO ITMO</b>\n"
            f"{disc_banner}\n"
            f"• <b>Подписки на 30 дней</b> (100 / 220 / 500 реш.):\n  {sub_txt_prices}\n"
            f"• <b>Пакеты по штукам</b> (50 / 100 / 250 / 10 Ultra):\n  {pack_txt_prices}\n"
            f"{byok_shop_line}\n"
            "Выберите категорию или введите промокод:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
        await cb.answer()

    @dp.callback_query(F.data.in_({"cabinet_menu", "my_key"}))
    async def cb_my_key(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        lic = db.get_user_license(uid)
        ref_st = db.get_referral_stats(uid)
        has_byok = bool(lic and lic.get("allow_byok") and lic.get("status") == "active" and not lic.get("expired"))
        kb_rows = []
        if has_byok:
            kb_rows.append([InlineKeyboardButton(text="🌐 РФ-хост API и гайд без VPN", callback_data="byok_guide")])
        elif BYOK_PLAN_ENABLED:
            kb_rows.append([InlineKeyboardButton(text="🌐 РФ-хост API (открыть в Шопе · 2500 ₽)", callback_data="plan:byok")])
        if lic:
            kb_rows.append(
                [
                    InlineKeyboardButton(text="🔄 Сбросить ПК", callback_data="reset_hwid"),
                    InlineKeyboardButton(text="📥 Скачать", callback_data="download_app"),
                ]
            )
            text = "👤 <b>Личный кабинет NO ITMO</b>\n\n" + _license_card(lic)
        else:
            kb_rows.append([InlineKeyboardButton(text="🎁 Бесплатный тест (12 решений)", callback_data="trial")])
            kb_rows.append([InlineKeyboardButton(text="📥 Скачать приложение", callback_data="download_app")])
            text = (
                "👤 <b>Личный кабинет NO ITMO</b>\n\n"
                "У вас пока нет активного тарифа.\n"
                "Активируйте бесплатный тест на 12 решений или выберите тариф в Шопе."
            )
        if ref_st["total_earned_credits"] > 0 or ref_st["has_welcome_discount"] or ref_st["invited_count"] > 0:
            ref_parts: list[str] = []
            if ref_st["total_earned_credits"] > 0:
                ref_parts.append(f"получено <b>+{ref_st['total_earned_credits']} запросов</b>")
            if ref_st["has_welcome_discount"]:
                ref_parts.append(f"скидка от друга <b>-{ref_st['welcome_pct']}%</b>")
            if ref_st["invited_count"] > 0:
                ref_parts.append(f"приглашено друзей: <b>{ref_st['invited_count']}</b>")
            text += "\n\n🤝 <b>Рефералка:</b> " + " · ".join(ref_parts)
        ref_btn_lbl = f"🤝 Рефералка (+{ref_st['total_earned_credits']} запр.)" if ref_st["total_earned_credits"] > 0 else "🤝 Рефералка · +10% запр."
        kb_rows.append(
            [
                InlineKeyboardButton(text=ref_btn_lbl, callback_data="referral"),
                InlineKeyboardButton(text="🎟 Промокод", callback_data="promo:enter"),
            ]
        )
        kb_rows.append(
            [
                InlineKeyboardButton(text="🛒 В Шоп", callback_data="shop_menu"),
                InlineKeyboardButton(text="← Меню", callback_data="back_main"),
            ]
        )
        await _edit_or_clean(cb, text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows))
        await cb.answer()

    @dp.callback_query(F.data == "byok_guide")
    async def cb_byok_guide(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        if not _user_has_byok(uid):
            await cb.answer("Режим «Свой API» временно отключён.", show_alert=True)
            return
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="← В ЛК", callback_data="cabinet_menu")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _edit_or_clean(cb, GEMINI_FREE_GUIDE_HTML, reply_markup=kb)
        await cb.answer()

    @dp.callback_query(F.data == "reset_hwid")
    async def cb_reset_hwid(cb: CallbackQuery) -> None:
        lic = db.get_user_license(cb.from_user.id)
        if not lic:
            await cb.answer("Ключ не найден.", show_alert=True)
            return
        ok, text = db.reset_devices(lic["license_key"], cooldown_sec=24 * 3600)
        await cb.answer(text, show_alert=True)

    async def _apply_promo_for_user(uid: int, raw_code: str, *, delete_user_msg: Message | None = None) -> None:
        ok, msg_txt, res = db.redeem_promo_code(uid, raw_code)
        if not ok or not res:
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="🎟 Попробовать другой код", callback_data="promo:enter")],
                    [InlineKeyboardButton(text="🛒 В Шоп", callback_data="shop_menu"), InlineKeyboardButton(text="← Меню", callback_data="back_main")],
                ]
            )
            await _send_clean(uid, f"❌ <b>{html.escape(msg_txt)}</b>", reply_markup=kb, delete_user_msg=delete_user_msg)
            return
        try:
            u_obj = delete_user_msg.from_user if delete_user_msg and delete_user_msg.from_user else None
            await notify_admin_promo_redemption(
                tg_user_id=uid,
                result=res,
                source="Бот",
                username=str(getattr(u_obj, "username", "") or "") if u_obj else "",
                first_name=str(getattr(u_obj, "first_name", "") or "") if u_obj else "",
                db=db,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось уведомить админа о промокоде: %s", exc)
        if res["kind"] == "free_plan":
            lic = res["license"]
            text = f"🎉 <b>{html.escape(msg_txt)}</b>\n\n" + _license_card(lic)
            if res.get("plan") == "byok":
                text += "\n\n" + GEMINI_FREE_GUIDE_HTML
            await _send_clean(
                uid,
                text,
                reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))),
                delete_user_msg=delete_user_msg,
            )
            return
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="🛒 Перейти в Шоп со скидкой", callback_data="shop_menu")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _send_clean(uid, f"🎟 <b>{html.escape(msg_txt)}</b>", reply_markup=kb, delete_user_msg=delete_user_msg)

    @dp.callback_query(F.data == "promo:enter")
    async def cb_promo_enter(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        awaiting_ticket_users.discard(uid)
        awaiting_promo_users.add(uid)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="← Отмена", callback_data="shop_menu")],
            ]
        )
        await _edit_or_clean(
            cb,
            "🎟 <b>Активация промокода</b>\n\n"
            "Отправьте промокод ответным сообщением — на бесплатную подписку или на скидку:",
            reply_markup=kb,
        )
        await cb.answer()

    @dp.message(Command("promo"))
    async def cmd_promo(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        parts = (msg.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip():
            awaiting_ticket_users.discard(uid)
            awaiting_promo_users.add(uid)
            kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="← Отмена", callback_data="shop_menu")]])
            await _send_clean(
                uid,
                "🎟 <b>Активация промокода</b>\n\nОтправьте промокод в чат (или командой <code>/promo КОД</code>):",
                reply_markup=kb,
                delete_user_msg=msg,
            )
            return
        awaiting_promo_users.discard(uid)
        await _apply_promo_for_user(uid, parts[1].strip(), delete_user_msg=msg)

    @dp.callback_query(F.data.in_({"plans", "cat:subs"}))
    async def cb_cat_subs(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        pctx = db.get_user_pricing_context(uid)
        sale = get_active_seasonal_sale()
        lines = ["<b>📅 Подписки на 30 дней (без VPN в РФ):</b>"]
        if sale:
            lines.append(f"❄️ <i>Новогодняя скидка -{sale['pct']}% ({sale['until_label']}) уже применена!</i>")
        lines.append("")
        for code in SUBSCRIPTION_PLAN_CODES:
            p = PLANS[code]
            eff = _apply_ctx_pricing(code, pctx)
            ultra_c = int(p.get("ultra_credits", 0))
            total = int(p["credits"]) + int(p["pro_credits"]) + ultra_c
            u_str = f" + {ultra_c} Ultra Carbon" if ultra_c > 0 else ""
            if eff.get("free_by_ref_bonus"):
                p_str = f"<s>{eff['orig_price_rub']} ₽</s> → <b>0 ₽</b> (реф. скидка)"
            elif eff["total_saved_rub"] > 0:
                p_str = f"<s>{eff['orig_price_rub']} ₽</s> → <b>{eff['price_rub']} ₽</b> (-{eff['discount_pct']}%)"
            else:
                p_str = f"<b>{eff['price_rub']} ₽</b>"
            lines.append(
                f"• <b>{p['title']}</b> — {p_str} (${eff['price_usdt']:g} / {eff['price_stars']}⭐)\n"
                f"  {total} решений ({p['credits']} Fast + {p['pro_credits']} Pro{u_str}), до {p['max_devices']} ПК"
            )
        await _edit_or_clean(cb, "\n".join(lines), reply_markup=_cat_keyboard(SUBSCRIPTION_PLAN_CODES, pctx))
        await cb.answer()

    @dp.callback_query(F.data == "cat:packs")
    async def cb_cat_packs(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        pctx = db.get_user_pricing_context(uid)
        sale = get_active_seasonal_sale()
        lines = ["<b>📦 Пакеты по штукам (срок 180 дн., добавляются на ваш ключ):</b>"]
        if sale:
            lines.append(f"❄️ <i>Новогодняя скидка -{sale['pct']}% ({sale['until_label']}) уже применена!</i>")
        lines.append("")
        for code in PACK_PLAN_CODES:
            p = PLANS[code]
            eff = _apply_ctx_pricing(code, pctx)
            if code == "pack_ultra":
                desc = f"+{p.get('ultra_credits', 10)} Ultra-разборов на флагмане Gemini 4 Carbon"
            else:
                desc = f"{p['credits']} Fast (Helium) + {p['pro_credits']} Pro (Helium HIGH)"
            if eff.get("free_by_ref_bonus"):
                p_str = f"<s>{eff['orig_price_rub']} ₽</s> → <b>0 ₽</b> (реф. скидка)"
            elif eff["total_saved_rub"] > 0:
                p_str = f"<s>{eff['orig_price_rub']} ₽</s> → <b>{eff['price_rub']} ₽</b> (-{eff['discount_pct']}%)"
            else:
                p_str = f"<b>{eff['price_rub']} ₽</b>"
            lines.append(
                f"• <b>{p['title']}</b> — {p_str} (${eff['price_usdt']:g} / {eff['price_stars']}⭐)\n"
                f"  {desc}"
            )
        await _edit_or_clean(cb, "\n".join(lines), reply_markup=_cat_keyboard(PACK_PLAN_CODES, pctx))
        await cb.answer()

    @dp.callback_query(F.data.startswith("plan:"))
    async def cb_plan_detail(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code):
            await cb.answer("Этот тариф временно отключён.", show_alert=True)
            return
        pctx = db.get_user_pricing_context(uid)
        eff = _apply_ctx_pricing(code, pctx)
        back_cb = "cat:packs" if p.get("is_pack") else ("shop_menu" if code == "byok" else "cat:subs")
        kb_rows = []
        if eff.get("free_by_ref_bonus"):
            kb_rows.append(
                [
                    InlineKeyboardButton(
                        text=f"🎁 Забрать за 0 ₽ (списать {eff['ref_bonus_applied_rub']} ₽ скидки)",
                        callback_data=f"pay_ref_bonus:{code}",
                    )
                ]
            )
        else:
            kb_rows.append([InlineKeyboardButton(text=f"🏦 Оплатить {eff['price_rub']} ₽ (СБП)", callback_data=f"pay_sbp:{code}")])
            if crypto.enabled:
                kb_rows.append(
                    [InlineKeyboardButton(text=f"💳 Оплатить ${eff['price_usdt']:g} (~{eff['price_rub']} ₽ · USDT/TON)", callback_data=f"pay_crypto:{code}")]
                )
            if eff["price_stars"] > 0:
                kb_rows.append(
                    [InlineKeyboardButton(text=f"⭐ Оплатить {eff['price_stars']} Telegram Stars", callback_data=f"pay_stars:{code}")]
                )
        kb_rows.append([InlineKeyboardButton(text="🎟 Ввести промокод", callback_data="promo:enter")])
        kb_rows.append([InlineKeyboardButton(text="← Назад", callback_data=back_cb)])
        await _edit_or_clean(
            cb,
            "\n".join(_plan_spec_lines(code, pctx)) + "\n\nВыберите способ оплаты:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )
        await cb.answer()

    @dp.callback_query(F.data.startswith("pay_ref_bonus:"))
    async def cb_pay_ref_bonus(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        if not is_plan_purchasable(code):
            await cb.answer("Этот тариф временно отключён.", show_alert=True)
            return
        ok, msg_txt, completed = db.redeem_plan_with_referral_bonus(uid, code)
        if not ok or not completed:
            await cb.answer(msg_txt[:180], show_alert=True)
            return
        lic = completed["license"]
        text = f"🎁 <b>{html.escape(msg_txt)}</b>\n\n" + _license_card(lic)
        if code == "byok":
            text += "\n\n" + GEMINI_FREE_GUIDE_HTML
        await _edit_or_clean(cb, text, reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))))
        await cb.answer("Готово!")

    @dp.callback_query(F.data.startswith("pay_sbp:"))
    async def cb_pay_sbp(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code):
            await cb.answer("Этот тариф временно отключён.", show_alert=True)
            return
        eff = db.price_plan_for_user(uid, code)
        if eff.get("free_by_ref_bonus"):
            await cb_pay_ref_bonus(cb)
            return
        eff_rub = int(eff["price_rub"])
        tag = f" (-{eff['discount_pct']}%)" if eff["discount_pct"] > 0 else ""
        if gateways.platega.enabled:
            try:
                inv = await gateways.platega.create_invoice(
                    float(eff_rub),
                    f"NO ITMO — {p['title']}{tag}",
                    payload=f"{uid}:{code}",
                    payment_method=2,
                )
            except Exception as exc:
                await cb.answer(f"Ошибка создания счёта СБП: {exc}", show_alert=True)
                return
            inv_id = str(inv["invoice_id"])
            pay_url = str(inv["pay_url"])
            db.create_payment(
                inv_id,
                "platega",
                uid,
                code,
                float(eff_rub),
                "RUB",
                ref_bonus_used=int(eff["ref_bonus_applied_rub"]),
                paid_rub_equiv=eff_rub,
            )
            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text=f"🏦 Перейти к оплате {eff_rub} ₽ (СБП)", url=pay_url)],
                    [InlineKeyboardButton(text="✅ Проверить оплату", callback_data=f"check_inv:{inv_id}")],
                    [InlineKeyboardButton(text="← Выбрать другой способ", callback_data=f"plan:{code}")],
                ]
            )
            await _edit_or_clean(
                cb,
                f"🏦 <b>Счёт СБП #{inv_id} создан</b>\n\n"
                f"• Тариф: <b>{p['title']}</b>\n"
                f"• К оплате: <b>{eff_rub} ₽{tag}</b> (СБП QR / приложение банка)\n\n"
                "После оплаты нажмите <b>«Проверить оплату»</b> — доступ активируется автоматически.",
                reply_markup=kb,
            )
            await cb.answer()
            return

        # Заглушка на время подключения и модерации платёжной системы СБП (реальная транзакция не проводится)
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="← Выбрать другой способ оплаты", callback_data=f"plan:{code}")],
                [InlineKeyboardButton(text="← В Шоп", callback_data="shop_menu")],
            ]
        )
        await _edit_or_clean(
            cb,
            "🏦 <b>Оплата через СБП</b>\n\n"
            f"• Тариф: <b>{p['title']}</b>\n"
            f"• Стоимость: <b>{eff_rub} ₽{tag}</b>\n"
            "• Способ оплаты: <b>СБП (Система быстрых платежей)</b>\n\n"
            "⏳ <b>Оплата через СБП временно недоступна.</b>\n"
            "Платёжная система сейчас проходит подключение и скоро станет доступна. "
            "Вы можете выбрать другой способ оплаты.",
            reply_markup=kb,
        )
        await cb.answer("Оплата через СБП временно недоступна.", show_alert=False)

    @dp.callback_query(F.data.startswith("pay_crypto:"))
    async def cb_pay_crypto(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code) or not crypto.enabled:
            await cb.answer("Этот тариф или крипто-оплата временно недоступны.", show_alert=True)
            return
        eff = db.price_plan_for_user(uid, code)
        if eff.get("free_by_ref_bonus"):
            await cb_pay_ref_bonus(cb)
            return
        eff_usdt = float(eff["price_usdt"])
        eff_rub = int(eff["price_rub"])
        tag = f" (-{eff['discount_pct']}%)" if eff["discount_pct"] > 0 else ""
        try:
            inv = await crypto.create_invoice(
                eff_usdt,
                f"NO ITMO — {p['title']}{tag}",
                payload=f"{uid}:{code}",
            )
        except Exception as exc:
            await cb.answer(f"Ошибка создания счёта: {exc}", show_alert=True)
            return
        inv_id = str(inv["invoice_id"])
        pay_url = inv.get("bot_invoice_url") or inv.get("pay_url") or ""
        db.create_payment(
            inv_id,
            "cryptobot",
            uid,
            code,
            eff_usdt,
            "USDT",
            ref_bonus_used=int(eff["ref_bonus_applied_rub"]),
            paid_rub_equiv=eff_rub,
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💸 Перейти к оплате в @CryptoBot", url=pay_url)],
                [InlineKeyboardButton(text="✅ Проверить оплату", callback_data=f"check_inv:{inv_id}")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _edit_or_clean(
            cb,
            f"Счёт #{inv_id} на <b>${eff_usdt:g}{tag}</b> (USDT/TON/USDC) создан.\n"
            "После оплаты нажмите <b>«Проверить оплату»</b> — ключ придёт мгновенно.",
            reply_markup=kb,
        )
        await cb.answer()

    @dp.callback_query(F.data.startswith("check_inv:"))
    async def cb_check_inv(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        inv_id = cb.data.split(":", 1)[1] if cb.data else ""
        pay_row = db.get_payment(inv_id)
        if not pay_row or int(pay_row.get("tg_user_id") or 0) != uid:
            await cb.answer("Счёт не найден или принадлежит другому пользователю.", show_alert=True)
            return
        prov = str(pay_row["provider"])
        if pay_row.get("status") == "paid":
            status = "paid"
        else:
            try:
                if prov == "platega":
                    status = await gateways.platega.get_invoice_status(inv_id)
                elif prov == "crystalpay":
                    status = await gateways.crystalpay.get_invoice_status(inv_id)
                else:
                    status = await crypto.get_invoice_status(inv_id)
            except Exception as exc:
                await cb.answer(f"Не удалось проверить: {exc}", show_alert=True)
                return
        if status != "paid":
            await cb.answer("Оплата ещё не поступила. Подождите 5–10 секунд и нажмите снова.", show_alert=True)
            return
        completed = db.complete_payment(inv_id, expected_provider=prov)
        if completed is not None:
            await treasury.on_payment_completed(completed, provider=prov)
            await _notify_referral_reward(completed)
        lic = completed["license"] if completed else db.get_user_license(uid)
        if lic:
            text = "✅ <b>Оплата получена!</b>\n\n" + _license_card(lic)
            if completed and completed.get("plan") == "byok":
                text += "\n\n" + GEMINI_FREE_GUIDE_HTML
            await _edit_or_clean(cb, text, reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))))
        await cb.answer("Готово!")

    @dp.callback_query(F.data.startswith("pay_stars:"))
    async def cb_pay_stars(cb: CallbackQuery) -> None:
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p or not is_plan_purchasable(code) or not cb.message:
            await cb.answer("Этот тариф временно отключён.", show_alert=True)
            return
        uid = _remember_user(cb.from_user)
        eff = db.price_plan_for_user(uid, code)
        if eff.get("free_by_ref_bonus"):
            await cb_pay_ref_bonus(cb)
            return
        tag = f" (-{eff['discount_pct']}%)" if eff["discount_pct"] > 0 else ""
        desc = (
            "Бессрочный доступ «Свой API» + РФ-хост без VPN (до 2 ПК) + гайд бесплатного Google Gemini API"
            if code == "byok"
            else (
                f"+{p.get('ultra_credits', 10)} Ultra-разборов Gemini 4 Carbon ({p['days']} дн.)"
                if code == "pack_ultra"
                else (
                    f"{p['credits']} Fast + {p['pro_credits']} Pro + {p['ultra_credits']} Ultra ({p['days']} дн.)"
                    if p.get("ultra_credits", 0) > 0
                    else f"{p['credits']} Fast + {p['pro_credits']} Pro решений ({p['days']} дн.)"
                )
            )
        )
        await _purge_old_messages(uid)
        inv_msg = await bot.send_invoice(
            chat_id=uid,
            title=f"NO ITMO — {p['title']}{tag}",
            description=desc,
            payload=f"stars:{uid}:{code}:{int(eff['ref_bonus_applied_rub'])}:{int(eff['price_rub'])}",
            currency="XTR",
            prices=[LabeledPrice(label=p["title"], amount=int(eff["price_stars"]))],
        )
        db.add_bot_message(uid, inv_msg.message_id)
        await cb.answer()

    @dp.pre_checkout_query()
    async def on_pre_checkout(query: PreCheckoutQuery) -> None:
        parts = (query.invoice_payload or "").split(":")
        uid = query.from_user.id if query.from_user else 0
        valid_payload = (
            str(query.currency or "").upper() == "XTR"
            and len(parts) >= 3
            and parts[0] == "stars"
            and parts[1].isdigit()
            and int(parts[1]) == uid
            and parts[2] in PLANS
            and parts[2] != "trial"
        )
        if not valid_payload:
            await query.answer(ok=False, error_message="Некорректный счёт. Создайте новый платёж в Шопе.")
            return
        code = parts[2]
        if not is_plan_purchasable(code):
            await query.answer(ok=False, error_message="Этот тариф временно недоступен для покупки.")
            return
        if db.is_user_banned(uid):
            await query.answer(ok=False, error_message="Аккаунт заблокирован. Обратитесь в поддержку.")
            return
        eff = db.price_plan_for_user(uid, code)
        expected_stars = int(eff.get("price_stars") or 0)
        if expected_stars > 0 and int(query.total_amount or 0) < expected_stars:
            await query.answer(
                ok=False,
                error_message="Цена или скидка по этому счёту изменилась. Создайте новый счёт в Шопе.",
            )
            return
        await query.answer(ok=True)

    @dp.message(F.successful_payment)
    async def on_stars_paid(msg: Message) -> None:
        sp = msg.successful_payment
        if not sp or not msg.from_user:
            return
        uid = _remember_user(msg.from_user)
        parts = (sp.invoice_payload or "").split(":")
        if (
            str(sp.currency or "").upper() != "XTR"
            or len(parts) < 3
            or parts[0] != "stars"
            or not parts[1].isdigit()
            or int(parts[1]) != uid
            or parts[2] not in PLANS
            or parts[2] == "trial"
        ):
            log.error("Отклонён некорректный successful_payment Stars: uid=%s payload=%r cur=%r", uid, sp.invoice_payload, sp.currency)
            await notify_admin_error(
                "Оплата Stars",
                "Некорректный payload при оплате Stars",
                f"uid={uid} cur={sp.currency} amt={sp.total_amount} payload={sp.invoice_payload}",
                dedupe_key=f"stars_bad_payload:{uid}",
                cooldown_sec=60.0,
                db=db,
            )
            return
        code = parts[2]
        ref_used = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 0
        paid_rub_eq = int(parts[4]) if len(parts) >= 5 and parts[4].isdigit() else 0
        inv_id = sp.telegram_payment_charge_id or f"stars-{uid}-{msg.message_id}"
        db.create_payment(
            inv_id,
            "stars",
            uid,
            code,
            sp.total_amount,
            "XTR",
            ref_bonus_used=ref_used,
            paid_rub_equiv=paid_rub_eq,
        )
        completed = db.complete_payment(inv_id, expected_provider="stars")
        if completed is not None:
            await treasury.on_payment_completed(completed, provider="stars")
            await _notify_referral_reward(completed)
        lic = completed["license"] if completed else db.get_user_license(uid)
        if lic:
            text = "✅ <b>Оплата Stars получена!</b>\n\n" + _license_card(lic)
            if code == "byok":
                text += "\n\n" + GEMINI_FREE_GUIDE_HTML
            await _send_clean(uid, text, reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))))

    # Любые случайные сообщения в личке пользовательского бота удаляем (кроме ввода промокода или тикета)
    @dp.message(F.chat.type == "private")
    async def on_any_stray_message(msg: Message) -> None:
        if not msg.from_user:
            return
        uid = _remember_user(msg.from_user)

        # 0. Владелец переслал пост из канала -> мгновенно привязываем ID, название и ссылку канала
        if is_admin_user(db, uid, getattr(msg.from_user, "username", "")):
            fwd_ch = _extract_forwarded_channel(msg)
            if fwd_ch is not None:
                cid, ctitle = fwd_ch
                bound = await sync_required_channel_binding(db, str(cid), title=ctitle)
                _sub_cache.clear()
                ch_now = bound["channel"]
                url_warn = (
                    "\n⚠️ <b>Ссылка на канал не определилась автоматически</b> — отправьте в админ-бот <code>/set_channel https://t.me/+...</code>."
                    if bound["needs_manual_url"]
                    else f"\n• Ссылка: <code>{html.escape(ch_now['url'])}</code>"
                )
                try:
                    m = await bot.get_chat_member(chat_id=int(ch_now["chat_id"]) if ch_now["chat_id"].lstrip("-").isdigit() else ch_now["chat_id"], user_id=uid)
                    st = getattr(m.status, "value", str(m.status))
                    note = (
                        f"✅ <b>Канал «{html.escape(ch_now['title'])}» (<code>{html.escape(ch_now['chat_id'])}</code>) подключён и проверен!</b>{url_warn}\n\n"
                        f"Ваш статус в канале: <code>{html.escape(str(st))}</code>.\n"
                        "Обязательная подписка в боте, Mini App и приложении на ПК теперь <b>АКТИВНА</b>."
                    )
                except Exception as exc:  # noqa: BLE001
                    note = (
                        f"⚠️ <b>ID канала «{html.escape(ch_now['title'])}» (<code>{html.escape(ch_now['chat_id'])}</code>) сохранён</b>, "
                        f"но бот пока не видит участников (<code>{html.escape(mask_secrets(str(exc))[:180])}</code>).{url_warn}\n\n"
                        "Добавьте <b>@no_itmo_bot</b> в администраторы канала, и проверка заработает автоматически."
                    )
                await _send_clean(uid, note, reply_markup=_menu_for(uid), delete_user_msg=msg)
                return

        # 1. Пользователь вводит промокод
        if uid in awaiting_promo_users:
            awaiting_promo_users.discard(uid)
            raw_promo = (msg.text or "").strip()
            if raw_promo and not raw_promo.startswith("/"):
                await _apply_promo_for_user(uid, raw_promo, delete_user_msg=msg)
                return
            await _delete_safe(uid, msg.message_id)
            return

        # 2. Пользователь отправляет текст/скриншот нового тикета -> уведомление летит в отдельный админ-бот
        if uid in awaiting_ticket_users:
            awaiting_ticket_users.discard(uid)
            now_m = time.monotonic()
            if len(_bot_ticket_rate) > 5000:
                for k_old in [k for k, dq in _bot_ticket_rate.items() if not dq or now_m - dq[-1] > 3600.0]:
                    _bot_ticket_rate.pop(k_old, None)
            dq_t = _bot_ticket_rate.setdefault(uid, deque())
            while dq_t and now_m - dq_t[0] > 3600.0:
                dq_t.popleft()
            if dq_t and now_m - dq_t[-1] < 20.0:
                await _send_clean(
                    uid,
                    "⏳ Подождите 20 секунд перед отправкой следующего обращения.",
                    reply_markup=_menu_for(uid),
                    delete_user_msg=msg,
                )
                return
            if len(dq_t) >= 5:
                await _send_clean(
                    uid,
                    "⏳ Достигнут лимит обращений (5 в час). Дождитесь ответа по открытым тикетам.",
                    reply_markup=_menu_for(uid),
                    delete_user_msg=msg,
                )
                return
            ticket_text = (msg.text or msg.caption or "").strip()
            if not ticket_text and msg.photo:
                ticket_text = "[Приложен скриншот без текста]"
            if not ticket_text:
                await _show_support_hub(uid, delete_user_msg=msg)
                return
            dq_t.append(now_m)
            uname = getattr(msg.from_user, "username", "") or ""
            ticket = db.create_ticket(uid, uname, ticket_text)
            photo_bytes: bytes | None = None
            if msg.photo:
                try:
                    finfo = await bot.get_file(msg.photo[-1].file_id)
                    if finfo.file_path:
                        buf = io.BytesIO()
                        await bot.download_file(finfo.file_path, destination=buf)
                        photo_bytes = buf.getvalue()
                except Exception as exc:
                    log.warning("Не удалось выгрузить фото тикета #%s: %s", ticket["code"], exc)

            await notify_admin_ticket(
                ticket,
                lic=db.get_user_license(uid),
                source="Бот",
                photo_bytes=photo_bytes,
                db=db,
            )

            await _send_clean(
                uid,
                f"✅ <b>Тикет #{ticket['code']} создан!</b>\n\n"
                "Ваше обращение передано в службу поддержки. Ответ придёт прямо в этот чат.\n"
                f"Прямой контакт поддержки: <a href=\"{sup_cfg['support_url']}\">@{html.escape(sup_cfg['support_username'])}</a>",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="📋 Мои тикеты", callback_data="ticket:list")],
                        [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
                    ]
                ),
                delete_user_msg=msg,
            )
            return

        await _send_clean(uid, _welcome_html(), reply_markup=_menu_for(uid), delete_user_msg=msg)

    try:
        if webapp_url.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="NO ITMO App", web_app=WebAppInfo(url=webapp_url))
                )
                log.info("Установлена кнопка Mini App: %s", webapp_url)
            except Exception as exc:
                log.warning("Не удалось установить MenuButtonWebApp: %s", exc)
        # Автоочистка временной метки plategatest из описания/about бота в Telegram (если осталась после модерации)
        try:
            for lang in ("", "ru"):
                kw_lang = {"language_code": lang} if lang else {}
                cur_desc = str(getattr(await bot.get_my_description(**kw_lang), "description", "") or "")
                if "plategatest" in cur_desc.lower():
                    cleaned_desc = re.sub(r"[\s·|—–-]*\(?\bplategatest\b\)?", "", cur_desc, flags=re.IGNORECASE).strip()
                    await bot.set_my_description(description=cleaned_desc, **kw_lang)
                    log.info("Очищена метка plategatest из description бота (lang=%r).", lang)
                cur_short = str(getattr(await bot.get_my_short_description(**kw_lang), "short_description", "") or "")
                if "plategatest" in cur_short.lower():
                    cleaned_short = re.sub(r"[\s·|—–-]*\(?\bplategatest\b\)?", "", cur_short, flags=re.IGNORECASE).strip()
                    await bot.set_my_short_description(short_description=cleaned_short, **kw_lang)
                    log.info("Очищена метка plategatest из short_description бота (lang=%r).", lang)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось проверить/очистить описание бота: %s", exc)
        # Автопроверка при старте: если бот был удалён из привязанного канала (например, старого),
        # очищаем зависший req_channel_id и уведомляем владельца; если канал живой — подтягиваем актуальную ссылку.
        try:
            ch_boot = resolve_required_channel(db)
            if ch_boot["enabled"] and ch_boot["chat_id"]:
                ok_adm, st_adm = await probe_user_bot_is_channel_admin(ch_boot["chat_id"])
                low_adm = str(st_adm or "").lower()
                if not ok_adm and any(
                    k in low_adm for k in ("kicked", "left", "chat not found", "forbidden", "bot is not a member")
                ):
                    old_title = ch_boot["title"]
                    old_cid = ch_boot["chat_id"]
                    db.set_setting("req_channel_id", "")
                    db.set_setting("req_channel_title", "")
                    _sub_cache.clear()
                    log.warning("Старт бота: старый канал %s (%s) недоступен (%s) — привязка очищена.", old_title, old_cid, st_adm)
                    await notify_admin_text(
                        "⚠️ <b>Очищена битая привязка канала обязательной подписки</b>\n\n"
                        f"• Старый канал: <b>{html.escape(old_title)}</b> (<code>{html.escape(old_cid)}</code>)\n"
                        f"• Причина: <code>{html.escape(str(st_adm)[:160])}</code>\n\n"
                        "Чтобы сразу привязать новый канал (ID + ссылка подтянутся сами):\n"
                        "1️⃣ Перешлите любой пост из нового канала сюда или в @no_itmo_bot,\n"
                        "2️⃣ Либо опубликуйте любой пост в новом канале (если @no_itmo_bot уже там админ).",
                        db=db,
                    )
                elif ok_adm and (not db.get_setting("req_channel_url") or ch_boot["url"] == DEFAULT_REQUIRED_CHANNEL_URL):
                    await sync_required_channel_binding(db, ch_boot["chat_id"], title=ch_boot["title"])
        except Exception as exc:  # noqa: BLE001
            log.debug("Ошибка стартовой самопроверки канала: %s", mask_secrets(str(exc)))
        log.info("Пользовательский Telegram-бот запущен.")
        await dp.start_polling(bot, handle_signals=handle_signals)
    finally:
        await bot.session.close()
        if owns_router:
            await router.close()
        if owns_db:
            db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    asyncio.run(run_bot())
