"""Telegram-бот продаж StudyLens AI: @CryptoBot (USDT/TON), Telegram Stars, ключи, HWID, алерты."""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os

import aiohttp
from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LabeledPrice,
    MenuButtonWebApp,
    Message,
    PreCheckoutQuery,
    WebAppInfo,
)

from .db import PACK_PLAN_CODES, PLANS, SUBSCRIPTION_PLAN_CODES, Database
from .router import LLMRouter

GEMINI_FREE_GUIDE_HTML = (
    "<b>🌐 РФ-хост API без VPN + бесплатный Google Gemini API</b>\n\n"
    "С тарифом <b>«Свой API · Навсегда»</b> вы получаете наш личный <b>РФ-хост API</b> — "
    "запросы с вашего ключа идут через наш сервер, поэтому <b>VPN во время работы больше НЕ нужен!</b>\n\n"
    "1️⃣ <b>Только один раз на 30 сек</b> включите VPN (чтобы открыть сайт Google) и перейдите на <b>aistudio.google.com/apikey</b>.\n"
    "2️⃣ Нажмите <b>Create API key</b> → скопируйте ключ (<code>AIza...</code> или <code>AQ...</code>) и <b>выключите VPN навсегда</b>.\n"
    "3️⃣ Откройте <b>NO ITMO</b> → войдите через Telegram (<code>@username</code> + подтверждение в боте).\n"
    "4️⃣ Откройте ⚙ <b>Настройки</b> → <b>«Свой API»</b> → оставьте включённой галочку <b>«Через наш РФ-хост (без VPN)»</b> → вставьте ключ Google.\n\n"
    "⚡ <b>3 режима (настраиваются автоматически):</b>\n"
    "• <b>Fast:</b> <code>gemini-helium</code> (быстрый отклик 3–5с).\n"
    "• <b>Pro:</b> <code>gemini-helium</code> (глубокое мышление HIGH).\n"
    "• <b>Ultra:</b> <code>gemini-4-carbon</code> (флагман для матана, кода и ГОСТов).\n\n"
    "💡 <b>Важно:</b>\n"
    "• Ваш ключ нигде не хранится на сервере — наш РФ-хост только прокидывает трафик без блокировок.\n"
    "• Стоит <b>0 ₽ за запросы</b> на бесплатном тире Google (также доступен РФ-хост для OpenRouter/OpenAI — см. вкладку «Хост API» в Mini App)."
)

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

log = logging.getLogger("v3.bot")


class CryptoBotClient:
    """Клиент Crypto Pay API (@CryptoBot / @CryptoTestnetBot)."""

    def __init__(self, token: str, *, testnet: bool = False):
        self.token = token.strip()
        self.base = "https://testnet-pay.crypt.bot/api" if testnet else "https://pay.crypt.bot/api"

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    async def create_invoice(self, amount_usdt: float, description: str, payload: str) -> dict:
        headers = {"Crypto-Pay-API-Token": self.token, "User-Agent": "NO-ITMO/3.0"}
        body = {
            "currency_type": "fiat",
            "fiat": "USD",
            "accepted_assets": "USDT,TON,USDC,BTC",
            "amount": f"{amount_usdt:.2f}",
            "description": description[:1024],
            "payload": payload[:4096],
            "expires_in": 3600,
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self.base}/createInvoice", headers=headers, json=body, timeout=15) as resp:
                data = await resp.json()
                if not data.get("ok"):
                    raise RuntimeError(str(data.get("error") or data))
                return data["result"]

    async def get_invoice_status(self, invoice_id: str) -> str:
        headers = {"Crypto-Pay-API-Token": self.token, "User-Agent": "NO-ITMO/3.0"}
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{self.base}/getInvoices",
                headers=headers,
                params={"invoice_ids": str(invoice_id)},
                timeout=15,
            ) as resp:
                data = await resp.json()
                items = (data.get("result") or {}).get("items") or []
                return str(items[0].get("status", "unknown")) if items else "unknown"


def _fmt_date(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M")


def _main_menu(has_trial: bool, has_byok: bool = False, webapp_url: str = "") -> InlineKeyboardMarkup:
    rows = []
    if webapp_url.startswith("https://"):
        rows.append([InlineKeyboardButton(text="⚡ Открыть NO ITMO App", web_app=WebAppInfo(url=webapp_url))])
    if not has_trial:
        rows.append([InlineKeyboardButton(text="🎁 Бесплатный тест (12 решений)", callback_data="trial")])
    rows.append([InlineKeyboardButton(text="📅 Подписки на 30 дней (от 250 ₽)", callback_data="cat:subs")])
    rows.append([InlineKeyboardButton(text="📦 Пакеты решений по штукам (от 139 ₽)", callback_data="cat:packs")])
    rows.append([InlineKeyboardButton(text="🔓 Свой API навсегда — 2500 ₽ (+ РФ-хост без VPN)", callback_data="plan:byok")])
    rows.append(
        [
            InlineKeyboardButton(text="🔑 Мой ключ", callback_data="my_key"),
            InlineKeyboardButton(text="🔄 Сбросить ПК", callback_data="reset_hwid"),
        ]
    )
    if has_byok:
        rows.append([InlineKeyboardButton(text="🌐 РФ-хост API и гайд без VPN", callback_data="byok_guide")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _cat_keyboard(codes: tuple[str, ...]) -> InlineKeyboardMarkup:
    rows = []
    for code in codes:
        p = PLANS[code]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{p['title']} — {p['price_rub']} ₽ (${p['price_usdt']:g} / {p['price_stars']}⭐)",
                    callback_data=f"plan:{code}",
                )
            ]
        )
    rows.append([InlineKeyboardButton(text="← Главное меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _plan_spec_lines(code: str) -> list[str]:
    p = PLANS[code]
    ultra_c = int(p.get("ultra_credits", 0))
    total = int(p["credits"]) + int(p["pro_credits"]) + ultra_c
    lines = [f"<b>{p['title']}</b> — <b>{p['price_rub']} ₽</b> (${p['price_usdt']:g} / {p['price_stars']}⭐)"]
    if code == "byok":
        lines.extend(
            [
                "• <b>Навсегда</b> открывает режим «Свой API» + <b>наш РФ-хост API без VPN</b> (до 2 ПК)",
                "• Подключайте свой бесплатный ключ <b>Google Gemini</b> (0 ₽ за запросы) или OpenRouter/OpenAI — <b>работает в РФ без VPN</b>",
                "• В комплекте вкладка «Хост API» с адресами прокси и пошаговым гайдом",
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
    router = router or LLMRouter()
    crypto = CryptoBotClient(
        os.getenv("CRYPTOBOT_TOKEN", ""),
        testnet=os.getenv("CRYPTOBOT_TESTNET", "false").lower() == "true",
    )
    admin_id = int(os.getenv("ADMIN_TG_ID", "0") or 0)
    low_balance_usd = float(os.getenv("OPENROUTER_LOW_BALANCE_USD", "15.0") or 15.0)
    download_url = os.getenv("CLIENT_DOWNLOAD_URL", "").strip()
    api_url = os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
    webapp_url = os.getenv("WEBAPP_URL", "").strip() or (f"{api_url}/app" if api_url.startswith("https://") else "")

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
        )

    def _welcome_html() -> str:
        return (
            "<b>NO ITMO</b> — 1-bit AI-ассистент по экрану с карточками ответов возле заданий и сверкой по ГОСТам.\n\n"
            "• Работает в РФ напрямую, без VPN\n"
            "• Подписки <b>100 / 220 / 500</b> решений, пакеты по штукам и <b>«Свой API навсегда»</b> с гайдом бесплатного Gemini\n"
            "• Откройте <b>NO ITMO App</b> ниже — красивый личный кабинет, ключ в 1 клик и мгновенная оплата\n\n"
            "<i>maked by scandal099</i>"
        )

    def _license_card(lic: dict) -> str:
        dl = f"\nСкачать программу: {download_url}" if download_url else ""
        srv = f"\nСервер: <code>{api_url}</code>" if api_url else ""
        exp_str = "Навсегда ♾" if lic.get("is_lifetime") else _fmt_date(lic["expires_at"])
        byok_line = "\n🌐 Свой API + РФ-хост без VPN: <b>Открыт навсегда ✓</b>" if lic.get("allow_byok") else ""
        ultra_left = int(lic.get("ultra_credits_left", 0))
        ultra_line = f"\n🔥 Ultra (Gemini 4 Carbon): <b>{ultra_left}</b>" if ultra_left > 0 else ""
        footer_hint = (
            "Войдите в NO ITMO по своему Telegram @username (или по ключу выше). "
            "РФ-хост API без VPN и гайд доступны во вкладке «Хост API» внутри NO ITMO App."
            if lic.get("allow_byok")
            else "Войдите в NO ITMO просто по своему Telegram @username (подтверждение придёт сюда в бота) — VPN не нужен."
        )
        return (
            f"🔑 <b>Ваш ключ:</b> <code>{lic['license_key']}</code>\n"
            f"📦 Тариф: <b>{PLANS.get(lic['plan'], {}).get('title', lic['plan'])}</b>\n"
            f"⚡ Fast (Helium быстро): <b>{lic['credits_left']}</b>\n"
            f"🧠 Pro (Helium глубокий): <b>{lic['pro_credits_left']}</b>"
            f"{ultra_line}\n"
            f"⏳ Действует до: <b>{exp_str}</b>"
            f"{byok_line}{srv}{dl}\n\n"
            f"{footer_hint}"
        )

    def _remember_user(u) -> int:
        if not u:
            return 0
        db.upsert_tg_user(u.id, getattr(u, "username", "") or "", getattr(u, "first_name", "") or "")
        return int(u.id)

    @dp.message(Command("start"))
    async def cmd_start(msg: Message) -> None:
        uid = _remember_user(msg.from_user)
        parts = (msg.text or "").split(maxsplit=1)
        arg = parts[1].strip() if len(parts) > 1 else ""
        if arg.startswith("login_"):
            req_id = arg[len("login_") :].strip()
            req_row = db.get_tg_auth_request(req_id)
            if req_row and req_row["status"] == "pending":
                dev_label = str(req_row.get("device_name") or "ПК").replace("<", "").replace(">", "")[:60]
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="✅ Подтвердить вход", callback_data=f"auth_ok:{req_id}"),
                            InlineKeyboardButton(text="❌ Отклонить", callback_data=f"auth_no:{req_id}"),
                        ]
                    ]
                )
                await _send_clean(
                    uid,
                    "<b>🔐 Запрос входа в NO ITMO</b>\n\n"
                    f"💻 Устройство: <b>{dev_label}</b>\n"
                    f"🔢 Код проверки: <code>{req_row['code']}</code>\n\n"
                    "Подтвердите вход в десктоп-приложение:",
                    reply_markup=kb,
                    delete_user_msg=msg,
                )
                return
        await _send_clean(uid, _welcome_html(), reply_markup=_menu_for(uid), delete_user_msg=msg)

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
        dev_name = str((data or {}).get("request", {}).get("device_name") or "ПК")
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

    @dp.callback_query(F.data == "back_main")
    async def cb_back(cb: CallbackQuery) -> None:
        uid = _remember_user(cb.from_user)
        await _edit_or_clean(cb, _welcome_html(), reply_markup=_menu_for(uid))
        await cb.answer()

    @dp.callback_query(F.data == "trial")
    async def cb_trial(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        if db.has_used_trial(uid):
            await cb.answer("Триал уже использован.", show_alert=True)
            return
        lic = db.create_license("trial", tg_user_id=uid)
        await _edit_or_clean(
            cb,
            "🎉 <b>Тестовый доступ активирован!</b>\n\n" + _license_card(lic),
            reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))),
        )
        await cb.answer()

    @dp.callback_query(F.data == "my_key")
    async def cb_my_key(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        lic = db.get_user_license(uid)
        if not lic:
            await cb.answer("У вас пока нет ключа. Возьмите бесплатный тест или выберите тариф.", show_alert=True)
            return
        await _edit_or_clean(
            cb,
            _license_card(lic),
            reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))),
        )
        await cb.answer()

    @dp.callback_query(F.data == "byok_guide")
    async def cb_byok_guide(cb: CallbackQuery) -> None:
        uid = cb.from_user.id
        if not _user_has_byok(uid) and uid != admin_id:
            await cb.answer("Гайд открывается после покупки тарифа «Свой API навсегда» (2500 ₽).", show_alert=True)
            return
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="← Главное меню", callback_data="back_main")]])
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

    @dp.callback_query(F.data.in_({"plans", "cat:subs"}))
    async def cb_cat_subs(cb: CallbackQuery) -> None:
        lines = ["<b>📅 Подписки на 30 дней (без VPN в РФ):</b>\n"]
        for code in SUBSCRIPTION_PLAN_CODES:
            p = PLANS[code]
            ultra_c = int(p.get("ultra_credits", 0))
            total = int(p["credits"]) + int(p["pro_credits"]) + ultra_c
            u_str = f" + {ultra_c} Ultra Carbon" if ultra_c > 0 else ""
            lines.append(
                f"• <b>{p['title']}</b> — <b>{p['price_rub']} ₽</b> (${p['price_usdt']:g} / {p['price_stars']}⭐)\n"
                f"  {total} решений ({p['credits']} Fast + {p['pro_credits']} Pro{u_str}), до {p['max_devices']} ПК"
            )
        await _edit_or_clean(cb, "\n".join(lines), reply_markup=_cat_keyboard(SUBSCRIPTION_PLAN_CODES))
        await cb.answer()

    @dp.callback_query(F.data == "cat:packs")
    async def cb_cat_packs(cb: CallbackQuery) -> None:
        lines = ["<b>📦 Пакеты по штукам (срок 180 дн., добавляются на ваш ключ):</b>\n"]
        for code in PACK_PLAN_CODES:
            p = PLANS[code]
            if code == "pack_ultra":
                desc = f"+{p.get('ultra_credits', 10)} Ultra-разборов на флагмане Gemini 4 Carbon"
            else:
                desc = f"{p['credits']} Fast (Helium) + {p['pro_credits']} Pro (Helium HIGH)"
            lines.append(
                f"• <b>{p['title']}</b> — <b>{p['price_rub']} ₽</b> (${p['price_usdt']:g} / {p['price_stars']}⭐)\n"
                f"  {desc}"
            )
        await _edit_or_clean(cb, "\n".join(lines), reply_markup=_cat_keyboard(PACK_PLAN_CODES))
        await cb.answer()

    @dp.callback_query(F.data.startswith("plan:"))
    async def cb_plan_detail(cb: CallbackQuery) -> None:
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p:
            await cb.answer("Тариф не найден.", show_alert=True)
            return
        back_cb = "cat:packs" if p.get("is_pack") else ("back_main" if code == "byok" else "cat:subs")
        kb_rows = []
        if crypto.enabled:
            kb_rows.append(
                [InlineKeyboardButton(text=f"💳 Оплатить ${p['price_usdt']:g} (~{p['price_rub']} ₽ · USDT/TON)", callback_data=f"pay_crypto:{code}")]
            )
        if p["price_stars"] > 0:
            kb_rows.append(
                [InlineKeyboardButton(text=f"⭐ Оплатить {p['price_stars']} Telegram Stars", callback_data=f"pay_stars:{code}")]
            )
        kb_rows.append([InlineKeyboardButton(text="← Назад", callback_data=back_cb)])
        await _edit_or_clean(
            cb,
            "\n".join(_plan_spec_lines(code)) + "\n\nВыберите способ оплаты:",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        )
        await cb.answer()

    @dp.callback_query(F.data.startswith("pay_crypto:"))
    async def cb_pay_crypto(cb: CallbackQuery) -> None:
        code = cb.data.split(":", 1)[1] if cb.data else "starter"
        p = PLANS.get(code)
        if not p or not crypto.enabled:
            await cb.answer("Крипто-оплата не настроена.", show_alert=True)
            return
        try:
            inv = await crypto.create_invoice(
                p["price_usdt"],
                f"NO ITMO — {p['title']}",
                payload=f"{cb.from_user.id}:{code}",
            )
        except Exception as exc:
            await cb.answer(f"Ошибка создания счёта: {exc}", show_alert=True)
            return
        inv_id = str(inv["invoice_id"])
        pay_url = inv.get("bot_invoice_url") or inv.get("pay_url") or ""
        db.create_payment(inv_id, "cryptobot", cb.from_user.id, code, p["price_usdt"], "USDT")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💸 Перейти к оплате в @CryptoBot", url=pay_url)],
                [InlineKeyboardButton(text="✅ Проверить оплату", callback_data=f"check_inv:{inv_id}")],
                [InlineKeyboardButton(text="← Главное меню", callback_data="back_main")],
            ]
        )
        await _edit_or_clean(
            cb,
            f"Счёт #{inv_id} на <b>${p['price_usdt']:g}</b> (USDT/TON/USDC) создан.\n"
            "После оплаты нажмите <b>«Проверить оплату»</b> — ключ придёт мгновенно.",
            reply_markup=kb,
        )
        await cb.answer()

    @dp.callback_query(F.data.startswith("check_inv:"))
    async def cb_check_inv(cb: CallbackQuery) -> None:
        inv_id = cb.data.split(":", 1)[1] if cb.data else ""
        try:
            status = await crypto.get_invoice_status(inv_id)
        except Exception as exc:
            await cb.answer(f"Не удалось проверить: {exc}", show_alert=True)
            return
        if status != "paid":
            await cb.answer("Оплата ещё не поступила. Подождите 5–10 секунд и нажмите снова.", show_alert=True)
            return
        completed = db.complete_payment(inv_id)
        uid = cb.from_user.id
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
        if not p or not cb.message:
            await cb.answer("Тариф не найден.", show_alert=True)
            return
        uid = cb.from_user.id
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
            title=f"NO ITMO — {p['title']}",
            description=desc,
            payload=f"stars:{uid}:{code}",
            currency="XTR",
            prices=[LabeledPrice(label=p["title"], amount=int(p["price_stars"]))],
        )
        db.add_bot_message(uid, inv_msg.message_id)
        await cb.answer()

    @dp.pre_checkout_query()
    async def on_pre_checkout(query: PreCheckoutQuery) -> None:
        await query.answer(ok=True)

    @dp.message(F.successful_payment)
    async def on_stars_paid(msg: Message) -> None:
        sp = msg.successful_payment
        if not sp or not msg.from_user:
            return
        uid = msg.from_user.id
        parts = (sp.invoice_payload or "").split(":")
        code = parts[2] if len(parts) >= 3 and parts[2] in PLANS else "starter"
        inv_id = sp.telegram_payment_charge_id or f"stars-{uid}-{msg.message_id}"
        db.create_payment(inv_id, "stars", uid, code, sp.total_amount, "XTR")
        completed = db.complete_payment(inv_id)
        lic = completed["license"] if completed else db.get_user_license(uid)
        if lic:
            text = "✅ <b>Оплата Stars получена!</b>\n\n" + _license_card(lic)
            if code == "byok":
                text += "\n\n" + GEMINI_FREE_GUIDE_HTML
            await _send_clean(uid, text, reply_markup=_menu_for(uid, has_trial=True, has_byok=bool(lic.get("allow_byok"))))

    # -------------------------------------------------------------- Admin commands

    @dp.message(Command("stats"))
    async def cmd_stats(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id != admin_id:
            return
        s = db.stats_summary()
        bal = await router.fetch_openrouter_credits()
        bal_line = f"\nOpenRouter баланс: <b>${bal['remaining']:.2f}</b>" if bal else ""
        await msg.answer(
            f"📊 <b>Статистика</b>\n"
            f"Ключей всего / активных: <b>{s['total_keys']} / {s['active_keys']}</b>\n"
            f"Запросов за 24ч: <b>{s['requests_24h']}</b> (средн. {s['avg_ms_24h']} мс)\n"
            f"Выручка: <b>${s['revenue_usdt']:.2f} USDT</b> · <b>{s['revenue_stars']}⭐</b>"
            f"{bal_line}",
            parse_mode="HTML",
        )

    @dp.message(Command("genkey"))
    async def cmd_genkey(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id != admin_id:
            return
        args = (msg.text or "").split()[1:]
        plan = args[0] if args and args[0] in PLANS else "pro"
        days = int(args[1]) if len(args) > 1 and args[1].isdigit() else None
        credits = int(args[2]) if len(args) > 2 and args[2].isdigit() else None
        lic = db.create_license(plan, days=days, credits=credits, note="admin")
        await msg.answer(_license_card(lic), parse_mode="HTML")

    @dp.message(Command("ban"))
    async def cmd_ban(msg: Message) -> None:
        if not msg.from_user or msg.from_user.id != admin_id:
            return
        args = (msg.text or "").split()[1:]
        if not args:
            await msg.answer("Использование: /ban SL-XXXX-XXXX-XXXX")
            return
        ok = db.set_status(args[0], "banned")
        await msg.answer("Заблокирован." if ok else "Ключ не найден.")

    # Любые случайные сообщения в личке бота удаляем, оставляя 1 чистое актуальное меню
    @dp.message(F.chat.type == "private")
    async def on_any_stray_message(msg: Message) -> None:
        if not msg.from_user:
            return
        uid = _remember_user(msg.from_user)
        if msg.text and msg.text.startswith("/") and uid == admin_id:
            return
        await _send_clean(uid, _welcome_html(), reply_markup=_menu_for(uid), delete_user_msg=msg)

    # Фоновый мониторинг баланса OpenRouter -> алерт админу
    async def balance_watchdog() -> None:
        alerted = False
        while True:
            await asyncio.sleep(900)
            if not admin_id:
                continue
            bal = await router.fetch_openrouter_credits()
            if bal is None:
                continue
            if bal["remaining"] < low_balance_usd and not alerted:
                alerted = True
                try:
                    await bot.send_message(
                        admin_id,
                        f"⚠️ <b>Низкий баланс OpenRouter: ${bal['remaining']:.2f}</b>\n"
                        "Пополните кредиты в USDC, чтобы запросы не остановились.",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
            elif bal["remaining"] >= low_balance_usd * 1.5:
                alerted = False

    watchdog_task = asyncio.create_task(balance_watchdog())
    try:
        if webapp_url.startswith("https://"):
            try:
                await bot.set_chat_menu_button(
                    menu_button=MenuButtonWebApp(text="NO ITMO App", web_app=WebAppInfo(url=webapp_url))
                )
                log.info("Установлена кнопка Mini App: %s", webapp_url)
            except Exception as exc:
                log.warning("Не удалось установить MenuButtonWebApp: %s", exc)
        log.info("Telegram-бот запущен.")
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
    asyncio.run(run_bot())
