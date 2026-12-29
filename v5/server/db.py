"""SQLite (WAL) хранилище лицензий, привязок устройств (HWID), крипто-платежей и лимитов."""

from __future__ import annotations

import datetime as dt
import json
import os
import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path
from typing import Any

# Актуальные релизные установщики NO ITMO v5.0.0 (Windows / macOS) — GitHub Releases, прямые HTTPS-ссылки
DEFAULT_DOWNLOADS: dict[str, str] = {
    "win_setup": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO_v5_Setup.exe",
    "win_zip": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO_v5_RuntimeBroker_by_Scandal099.zip",
    "mac_arm_dmg": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO-macOS-arm64.dmg",
    "mac_arm_pkg": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO-macOS-arm64.pkg",
    "mac_intel_dmg": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO-macOS-x86_64.dmg",
    "mac_intel_pkg": "https://github.com/Scandal099/no-itmo/releases/download/v5.0.0/NO_ITMO-macOS-x86_64.pkg",
    "release_page": "https://github.com/Scandal099/no-itmo/releases/tag/v5.0.0",
}


def resolve_download_links(db: "Database") -> dict[str, str]:
    """Разрешить актуальные ссылки на установщики Win / macOS (приоритет: БД /set_win,/set_mac -> env -> GitHub v5.0.0)."""

    def _clean(u: str, *, ignore_stale_win_v4: bool = False) -> str:
        s = str(u or "").strip()
        if s and ("t.me/no_itmo_bot" in s.lower() and "?start=" not in s.lower()):
            return ""
        if ignore_stale_win_v4 and "github.com/scandal099/no-itmo/releases/download/v4." in s.lower():
            return ""
        return s

    win_custom = (
        _clean(db.get_setting("dl_win_url"), ignore_stale_win_v4=True)
        or _clean(os.getenv("CLIENT_DOWNLOAD_URL_WIN", ""), ignore_stale_win_v4=True)
        or _clean(os.getenv("CLIENT_DOWNLOAD_URL", ""), ignore_stale_win_v4=True)
    )
    mac_custom = _clean(db.get_setting("dl_mac_url")) or _clean(os.getenv("CLIENT_DOWNLOAD_URL_MAC", ""))
    return {
        "win_setup": win_custom or DEFAULT_DOWNLOADS["win_setup"],
        "win_zip": DEFAULT_DOWNLOADS["win_zip"],
        "mac_custom": mac_custom,
        "mac_arm_dmg": mac_custom or DEFAULT_DOWNLOADS["mac_arm_dmg"],
        "mac_arm_pkg": DEFAULT_DOWNLOADS["mac_arm_pkg"],
        "mac_intel_dmg": DEFAULT_DOWNLOADS["mac_intel_dmg"],
        "mac_intel_pkg": DEFAULT_DOWNLOADS["mac_intel_pkg"],
        "release_page": DEFAULT_DOWNLOADS["release_page"],
        "win_file_id": (db.get_setting("dl_win_file_id") or os.getenv("CLIENT_WIN_FILE_ID", "")).strip(),
        "mac_file_id": (db.get_setting("dl_mac_file_id") or os.getenv("CLIENT_MAC_FILE_ID", "")).strip(),
    }


DEFAULT_REQUIRED_CHANNEL_URL = "https://t.me/+Cl1HqDoYP38zMmUy"
DEFAULT_ADMIN_USERNAMES: tuple[str, ...] = ("miniscandal",)
DEFAULT_MOD_USERNAMES: tuple[str, ...] = ("microscandal", "ssokurov")


def get_admin_usernames() -> set[str]:
    """Telegram @username дополнительных создателей/админов (нижний регистр без @)."""
    raw = os.getenv("ADMIN_TG_USERNAMES", "").strip()
    out = {u.strip().lstrip("@").lower() for u in DEFAULT_ADMIN_USERNAMES if u.strip()}
    if raw:
        for part in raw.replace(";", ",").split(","):
            u = part.strip().lstrip("@").lower()
            if u:
                out.add(u)
    return out


def get_mod_usernames() -> set[str]:
    """Telegram @username помощников/модераторов с ограниченными безопасными правами в админ-боте."""
    raw = os.getenv("ADMIN_MOD_USERNAMES", "").strip()
    owners = get_admin_usernames()
    out = {u.strip().lstrip("@").lower() for u in DEFAULT_MOD_USERNAMES if u.strip()}
    if raw:
        for part in raw.replace(";", ",").split(","):
            u = part.strip().lstrip("@").lower()
            if u:
                out.add(u)
    return out - owners


def register_admin_tg_id(db: "Database | None", uid: int) -> None:
    """Сохранить числовой tg_user_id дополнительного создателя в SQLite settings."""
    try:
        n_uid = int(uid or 0)
    except (TypeError, ValueError):
        return
    if db is None or n_uid <= 0:
        return
    try:
        raw = db.get_setting("extra_admin_tg_ids") or "[]"
        ids = json.loads(raw)
        if not isinstance(ids, list):
            ids = []
    except Exception:
        ids = []
    norm = sorted({int(x) for x in ids if str(x).lstrip("-").isdigit() and int(x) > 0} | {n_uid})
    db.set_setting("extra_admin_tg_ids", json.dumps(norm))


def register_mod_tg_id(db: "Database | None", uid: int) -> None:
    """Сохранить числовой tg_user_id помощника (модератора) в SQLite settings."""
    try:
        n_uid = int(uid or 0)
    except (TypeError, ValueError):
        return
    if db is None or n_uid <= 0:
        return
    try:
        raw = db.get_setting("extra_mod_tg_ids") or "[]"
        ids = json.loads(raw)
        if not isinstance(ids, list):
            ids = []
    except Exception:
        ids = []
    norm = sorted({int(x) for x in ids if str(x).lstrip("-").isdigit() and int(x) > 0} | {n_uid})
    db.set_setting("extra_mod_tg_ids", json.dumps(norm))


def revoke_staff_tg_id(db: "Database | None", uid: int) -> bool:
    """Удалить числовой tg_user_id из кэшированных extra_admin_tg_ids / extra_mod_tg_ids в БД."""
    try:
        n_uid = int(uid or 0)
    except (TypeError, ValueError):
        return False
    if db is None or n_uid <= 0:
        return False
    removed = False
    for key in ("extra_admin_tg_ids", "extra_mod_tg_ids"):
        try:
            raw = db.get_setting(key) or "[]"
            ids = json.loads(raw)
            if not isinstance(ids, list):
                continue
        except Exception:
            continue
        cur = [int(x) for x in ids if str(x).lstrip("-").isdigit() and int(x) > 0]
        if n_uid in cur:
            nxt = sorted({x for x in cur if x != n_uid})
            db.set_setting(key, json.dumps(nxt))
            removed = True
    return removed


def get_admin_tg_ids(db: "Database | None" = None) -> list[int]:
    """Уникальный список числовых Telegram ID всех создателей/админов (ADMIN_TG_ID + ADMIN_TG_IDS + БД + @miniscandal)."""
    found: list[int] = []
    seen: set[int] = set()

    def _add(val: Any) -> None:
        try:
            n = int(str(val or "").strip())
        except ValueError:
            return
        if n > 0 and n not in seen:
            seen.add(n)
            found.append(n)

    _add(os.getenv("ADMIN_TG_ID", "0"))
    raw_extra = os.getenv("ADMIN_TG_IDS", "").strip()
    if raw_extra:
        for part in raw_extra.replace(";", ",").split(","):
            _add(part)

    if db is not None:
        try:
            raw_db = db.get_setting("extra_admin_tg_ids") or "[]"
            parsed = json.loads(raw_db)
            if isinstance(parsed, list):
                for item in parsed:
                    _add(item)
        except Exception:
            pass
        for uname in sorted(get_admin_usernames()):
            u_row = db.find_tg_user(uname)
            if u_row and u_row.get("tg_user_id"):
                _add(u_row["tg_user_id"])
    return found


def get_mod_tg_ids(db: "Database | None" = None) -> list[int]:
    """Уникальный список числовых Telegram ID помощников (ограниченный доступ, без прав владельца)."""
    owner_set = set(get_admin_tg_ids(db))
    found: list[int] = []
    seen: set[int] = set()

    def _add(val: Any) -> None:
        try:
            n = int(str(val or "").strip())
        except ValueError:
            return
        if n > 0 and n not in owner_set and n not in seen:
            seen.add(n)
            found.append(n)

    raw_extra = os.getenv("ADMIN_MOD_TG_IDS", "").strip()
    if raw_extra:
        for part in raw_extra.replace(";", ",").split(","):
            _add(part)

    if db is not None:
        try:
            raw_db = db.get_setting("extra_mod_tg_ids") or "[]"
            parsed = json.loads(raw_db)
            if isinstance(parsed, list):
                for item in parsed:
                    _add(item)
        except Exception:
            pass
        for uname in sorted(get_mod_usernames()):
            u_row = db.find_tg_user(uname)
            if u_row and u_row.get("tg_user_id"):
                _add(u_row["tg_user_id"])
    return found


def is_admin_user(db: "Database | None", uid: int | None, username: str | None = None) -> bool:
    """Проверить, является ли пользователь создателем/владельцем (полные права)."""
    try:
        n_uid = int(uid or 0)
    except (TypeError, ValueError):
        return False
    if n_uid <= 0:
        return False
    uname = str(username or "").strip().lstrip("@").lower()
    if uname and uname in get_admin_usernames():
        register_admin_tg_id(db, n_uid)
        return True
    return n_uid in get_admin_tg_ids(db)


def is_mod_user(db: "Database | None", uid: int | None, username: str | None = None) -> bool:
    """Проверить, является ли пользователь помощником/модератором (только безопасные функции в админ-боте)."""
    try:
        n_uid = int(uid or 0)
    except (TypeError, ValueError):
        return False
    if n_uid <= 0:
        return False
    if is_admin_user(db, n_uid, username):
        return False
    uname = str(username or "").strip().lstrip("@").lower()
    if uname and uname in get_mod_usernames():
        register_mod_tg_id(db, n_uid)
        return True
    return n_uid in get_mod_tg_ids(db)


def get_staff_role(db: "Database | None", uid: int | None, username: str | None = None) -> str | None:
    """Роль пользователя в админ-боте: 'owner' (владелец), 'mod' (помощник без опасных прав) или None."""
    if is_admin_user(db, uid, username):
        return "owner"
    if is_mod_user(db, uid, username):
        return "mod"
    return None


def resolve_required_channel(db: "Database") -> dict[str, Any]:
    """Разрешить настройки обязательной подписки на ТГК (БД /set_channel -> env -> дефолт)."""
    raw_enabled = (db.get_setting("req_channel_enabled") or os.getenv("REQUIRED_CHANNEL_ENABLED", "1")).strip().lower()
    enabled = raw_enabled not in ("0", "false", "off", "no")
    chat_id = (db.get_setting("req_channel_id") or os.getenv("REQUIRED_CHANNEL_ID", "")).strip()
    url = (
        db.get_setting("req_channel_url")
        or os.getenv("REQUIRED_CHANNEL_URL", "")
        or DEFAULT_REQUIRED_CHANNEL_URL
    ).strip()
    title = (
        db.get_setting("req_channel_title")
        or os.getenv("REQUIRED_CHANNEL_TITLE", "")
        or "NO ITMO"
    ).strip()
    return {
        "enabled": enabled,
        "chat_id": chat_id,
        "url": url,
        "title": title,
        "active": bool(enabled and chat_id),
    }


def is_member_status_subscribed(status: str, is_member: bool | None = None) -> bool:
    """Определить, считается ли статус Telegram ChatMember активной подпиской на канал."""
    st = str(status or "").strip().lower()
    if "." in st:
        st = st.rsplit(".", 1)[-1]
    if st in ("creator", "administrator", "member"):
        return True
    if st == "restricted":
        return bool(is_member) if is_member is not None else False
    return False


# Временное переключение тарифа «Свой API · Навсегда» (2500 ₽) — False скрывает его везде и синхронизирует витрину/документы
BYOK_PLAN_ENABLED: bool = False
# Временное переключение выдачи сборок macOS в боте и Mini App — False скрывает macOS и оставляет только Windows v5
MACOS_DOWNLOAD_ENABLED: bool = False


def is_plan_purchasable(code: str) -> bool:
    """Доступен ли тариф к покупке/отображению в Шопе, Mini App и на /tariffs."""
    if code == "trial" or code not in PLANS:
        return False
    if code == "byok" and not BYOK_PLAN_ENABLED:
        return False
    return bool(PLANS[code].get("enabled", True))


# Каталог тарифов (цены в RUB / USDT / Telegram Stars легко менять в одном месте).
PLANS: dict[str, dict[str, Any]] = {
    "trial": {
        "title": "Триал · 24 часа",
        "category": "trial",
        "price_rub": 0,
        "price_usdt": 0.0,
        "price_stars": 0,
        "days": 1,
        "credits": 10,
        "pro_credits": 2,
        "ultra_credits": 0,
        "max_devices": 1,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": False,
        "is_lifetime": False,
    },
    # --- Подписки на 30 дней (100 / 220 / 500 решений: Fast Helium + Pro Helium HIGH + Ultra Carbon) ---
    # Курс Telegram Stars: 0.6 ⭐ / ₽ (1 ⭐ ≈ 1.67 ₽ -> 2500 ₽ = 1500 ⭐, 250 ₽ = 150 ⭐).
    "starter": {
        "title": "Старт · 100 решений (30 дн.)",
        "category": "sub",
        "price_rub": 250,
        "price_usdt": 3.0,
        "price_stars": 150,
        "days": 30,
        "credits": 90,
        "pro_credits": 10,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": False,
        "is_lifetime": False,
    },
    "standard": {
        "title": "Оптимум · 220 решений (30 дн.)",
        "category": "sub",
        "price_rub": 500,
        "price_usdt": 6.0,
        "price_stars": 300,
        "days": 30,
        "credits": 195,
        "pro_credits": 25,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": False,
        "is_lifetime": False,
    },
    "pro": {
        "title": "Pro Ultra · 500 решений (30 дн.)",
        "category": "sub",
        "price_rub": 1500,
        "price_usdt": 18.0,
        "price_stars": 900,
        "days": 30,
        "credits": 440,
        "pro_credits": 45,
        "ultra_credits": 15,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "argon",
        "is_pack": False,
        "is_lifetime": False,
    },
    # --- Пакеты решений по штукам (180 дней, суммируются на текущий ключ; дороже за 1 шт., чем подписки) ---
    "pack50": {
        "title": "Пакет 50 решений",
        "category": "pack",
        "price_rub": 199,
        "price_usdt": 2.5,
        "price_stars": 120,
        "days": 180,
        "credits": 45,
        "pro_credits": 5,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": True,
        "is_lifetime": False,
    },
    "pack100": {
        "title": "Пакет 100 решений",
        "category": "pack",
        "price_rub": 349,
        "price_usdt": 4.2,
        "price_stars": 210,
        "days": 180,
        "credits": 90,
        "pro_credits": 10,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": True,
        "is_lifetime": False,
    },
    "pack250": {
        "title": "Пакет 250 решений",
        "category": "pack",
        "price_rub": 749,
        "price_usdt": 9.0,
        "price_stars": 450,
        "days": 180,
        "credits": 225,
        "pro_credits": 25,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "hydrogen",
        "is_pack": True,
        "is_lifetime": False,
    },
    "pack_ultra": {
        "title": "Пакет 10 Ultra (Carbon)",
        "category": "pack",
        "price_rub": 390,
        "price_usdt": 4.7,
        "price_stars": 235,
        "days": 180,
        "credits": 0,
        "pro_credits": 0,
        "ultra_credits": 10,
        "max_devices": 2,
        "allow_byok": False,
        "pro_tier": "argon",
        "is_pack": True,
        "is_lifetime": False,
    },
    # --- Доступ к своему API навсегда (BYOK Lifetime + РФ-хост без VPN + гайд бесплатного Gemini) ---
    "byok": {
        "title": "Свой API · Навсегда",
        "category": "byok",
        "price_rub": 2500,
        "price_usdt": 30.0,
        "price_stars": 1500,
        "days": 36500,
        "credits": 15,
        "pro_credits": 3,
        "ultra_credits": 0,
        "max_devices": 2,
        "allow_byok": True,
        "pro_tier": "hydrogen",
        "is_pack": False,
        "is_lifetime": True,
    },
}

SUBSCRIPTION_PLAN_CODES = ("starter", "standard", "pro")
PACK_PLAN_CODES = ("pack50", "pack100", "pack250", "pack_ultra")
_PLAN_RANK = {"trial": 0, "starter": 1, "standard": 2, "pro": 3, "byok": 4}

REFERRAL_INVITEE_DISCOUNT_PCT = 10  # Скидка -10% приглашённому другу на первую покупку
REFERRAL_INVITER_REWARD_PCT = 10    # Бонус +10% запросов от каждой покупки друга прямо на баланс пригласившего
REFERRAL_ACTIVATION_FAST_BONUS = 1  # Бонус +1 Fast-решение за каждую активацию бота новым другом по реф-ссылке

# Новогодняя акция -50%: с 28.12.2026 00:00 МСК по 07.01.2027 23:59:59 МСК
_MSK_TZ = dt.timezone(dt.timedelta(hours=3))
SEASONAL_SALE_PCT = 50
SEASONAL_SALE_CODE = "NY2027"
SEASONAL_SALE_TITLE = "НОВОГОДНИЕ СКИДКИ"
SEASONAL_SALE_UNTIL_LABEL = "до 7 января"
SEASONAL_SALE_START_TS = dt.datetime(2026, 12, 28, 0, 0, 0, tzinfo=_MSK_TZ).timestamp()
SEASONAL_SALE_END_TS = dt.datetime(2027, 1, 7, 23, 59, 59, tzinfo=_MSK_TZ).timestamp()


def get_active_seasonal_sale(now: float | None = None) -> dict[str, Any] | None:
    """Вернуть параметры активной сезонной акции (-50% до 7 января) либо None, если акция не активна."""
    raw_en = os.getenv("SEASONAL_SALE_ENABLED", "1").strip().lower()
    if raw_en in ("0", "false", "off", "no"):
        return None
    ts = float(time.time() if now is None else now)
    if SEASONAL_SALE_START_TS <= ts <= SEASONAL_SALE_END_TS:
        return {
            "active": True,
            "pct": int(SEASONAL_SALE_PCT),
            "code": SEASONAL_SALE_CODE,
            "title": SEASONAL_SALE_TITLE,
            "until_label": SEASONAL_SALE_UNTIL_LABEL,
            "starts_at": SEASONAL_SALE_START_TS,
            "ends_at": SEASONAL_SALE_END_TS,
        }
    return None


def compute_referral_credit_reward(plan_code: str, *, pct: int = REFERRAL_INVITER_REWARD_PCT) -> dict[str, int]:
    """Посчитать награду +10% запросов (Fast / Pro / Ultra) пригласившему за покупку тарифа/пакета."""
    spec = PLANS.get(plan_code)
    if not spec or plan_code == "trial":
        return {"fast": 0, "pro": 0, "ultra": 0, "total": 0}
    f_base = max(0, int(spec.get("credits", 0) or 0))
    p_base = max(0, int(spec.get("pro_credits", 0) or 0))
    u_base = max(0, int(spec.get("ultra_credits", 0) or 0))
    total_base = f_base + p_base + u_base
    if total_base <= 0 or pct <= 0:
        return {"fast": 0, "pro": 0, "ultra": 0, "total": 0}
    target_total = max(1, int(round(total_base * (pct / 100.0))))
    r_ultra = max(1, int(round(u_base * (pct / 100.0)))) if u_base > 0 else 0
    r_pro = max(1, int(round(p_base * (pct / 100.0)))) if p_base > 0 else 0
    if f_base > 0:
        r_fast = max(1, target_total - r_pro - r_ultra)
    else:
        r_fast = 0
        if p_base > 0 and u_base == 0:
            r_pro = max(1, target_total)
        elif u_base > 0 and p_base == 0:
            r_ultra = max(1, target_total)
    return {"fast": r_fast, "pro": r_pro, "ultra": r_ultra, "total": r_fast + r_pro + r_ultra}


def apply_discount_to_plan(
    plan_code: str,
    spec: dict[str, Any],
    discount: dict[str, Any] | None,
    *,
    ref_welcome_pct: int = 0,
    ref_bonus_rub: int = 0,
    seasonal_sale: dict[str, Any] | None = None,
    include_seasonal: bool = True,
) -> dict[str, Any]:
    """Посчитать итоговую цену тарифа с учётом сезонной акции (-50%), промокода, реф.-скидки -10% и реф.-баланса."""
    base_rub = int(spec["price_rub"])
    base_usdt = float(spec["price_usdt"])
    base_stars = int(spec["price_stars"])
    pct = 0
    d_code = ""
    ref_welcome_applied = False
    seasonal_sale_applied = False
    sale = seasonal_sale if seasonal_sale is not None else (get_active_seasonal_sale() if include_seasonal else None)
    sale_pct = max(0, min(99, int((sale or {}).get("pct") or 0))) if (sale and sale.get("active", True)) else 0
    sale_until = str((sale or {}).get("until_label") or "")

    if discount and base_rub > 0:
        target = str(discount.get("plan_code") or "").strip()
        cand_pct = int(discount.get("discount_pct") or 0)
        if 1 <= cand_pct <= 99 and (not target or target == plan_code):
            pct = cand_pct
            d_code = str(discount.get("code") or "").strip().upper()

    # Сезонная новогодняя скидка (-50% до 7 января) применяется автоматически, если не перекрыта большим промокодом
    if base_rub > 0 and plan_code != "trial" and sale_pct > pct:
        pct = sale_pct
        d_code = str((sale or {}).get("code") or SEASONAL_SALE_CODE)
        seasonal_sale_applied = True

    # Реферальная приветственная скидка -10% применяется, если не перекрыта более крупной скидкой/акцией
    rw_pct = max(0, min(99, int(ref_welcome_pct or 0)))
    if base_rub > 0 and rw_pct > pct:
        pct = rw_pct
        d_code = "REF10"
        ref_welcome_applied = True
        seasonal_sale_applied = False

    if pct > 0:
        factor = (100 - pct) / 100.0
        after_pct_rub = max(1, int(round(base_rub * factor)))
    else:
        after_pct_rub = base_rub

    bonus_avail = max(0, int(ref_bonus_rub or 0))
    bonus_applied = min(bonus_avail, after_pct_rub) if base_rub > 0 else 0
    final_rub = max(0, after_pct_rub - bonus_applied)
    free_by_ref_bonus = bool(base_rub > 0 and bonus_applied > 0 and final_rub == 0)

    if base_rub <= 0:
        final_usdt, final_stars = base_usdt, base_stars
    elif free_by_ref_bonus:
        final_usdt, final_stars = 0.0, 0
    elif final_rub < base_rub:
        ratio = final_rub / float(base_rub)
        final_usdt = max(0.1, round(base_usdt * ratio, 2))
        final_stars = max(1, int(round(base_stars * ratio)))
    else:
        final_usdt, final_stars = base_usdt, base_stars

    total_saved_rub = max(0, base_rub - final_rub)
    effective_pct = int(round((total_saved_rub / float(base_rub)) * 100)) if (base_rub > 0 and total_saved_rub > 0) else 0
    if not d_code and bonus_applied > 0:
        d_code = f"РЕФ -{bonus_applied}₽"

    return {
        "price_rub": final_rub,
        "price_usdt": final_usdt,
        "price_stars": final_stars,
        "orig_price_rub": base_rub,
        "orig_price_usdt": base_usdt,
        "orig_price_stars": base_stars,
        "discount_pct": effective_pct,
        "promo_pct": pct,
        "discount_code": d_code,
        "ref_welcome_applied": ref_welcome_applied,
        "seasonal_sale_applied": seasonal_sale_applied,
        "seasonal_sale_pct": sale_pct if seasonal_sale_applied else 0,
        "seasonal_sale_until": sale_until if seasonal_sale_applied else "",
        "ref_bonus_applied_rub": bonus_applied,
        "free_by_ref_bonus": free_by_ref_bonus,
        "total_saved_rub": total_saved_rub,
    }

_KEY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # без 0/O/1/I чтобы не путать при вводе


def generate_license_key(prefix: str = "SL") -> str:
    parts = ["".join(secrets.choice(_KEY_ALPHABET) for _ in range(4)) for _ in range(3)]
    return f"{prefix}-" + "-".join(parts)


class Database:
    """Потокобезопасный слой SQLite в режиме WAL (держит сотни параллельных запросов)."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._init_schema()
        self._rate_buckets: dict[str, float] = {}
        self._byok_buckets: dict[str, float] = {}

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS licenses (
                    license_key TEXT PRIMARY KEY,
                    tg_user_id INTEGER,
                    plan TEXT NOT NULL,
                    credits_left INTEGER NOT NULL,
                    pro_credits_left INTEGER NOT NULL,
                    ultra_credits_left INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL NOT NULL,
                    max_devices INTEGER NOT NULL DEFAULT 2,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at REAL NOT NULL,
                    last_reset_at REAL NOT NULL DEFAULT 0,
                    note TEXT NOT NULL DEFAULT '',
                    allow_byok INTEGER NOT NULL DEFAULT 0,
                    pro_tier TEXT NOT NULL DEFAULT 'hydrogen'
                );
                CREATE INDEX IF NOT EXISTS idx_licenses_tg ON licenses(tg_user_id);

                CREATE TABLE IF NOT EXISTS devices (
                    license_key TEXT NOT NULL,
                    hwid TEXT NOT NULL,
                    device_name TEXT NOT NULL DEFAULT '',
                    first_seen REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (license_key, hwid),
                    FOREIGN KEY (license_key) REFERENCES licenses(license_key) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS payments (
                    invoice_id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    tg_user_id INTEGER NOT NULL,
                    plan TEXT NOT NULL,
                    amount REAL NOT NULL,
                    currency TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    license_key TEXT,
                    created_at REAL NOT NULL,
                    paid_at REAL
                );

                CREATE TABLE IF NOT EXISTS usage_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    license_key TEXT NOT NULL,
                    hwid TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    model TEXT NOT NULL,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    ok INTEGER NOT NULL DEFAULT 1,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_log(created_at);

                CREATE TABLE IF NOT EXISTS bot_chat_state (
                    tg_user_id INTEGER PRIMARY KEY,
                    msg_ids TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS tg_users (
                    tg_user_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    first_name TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_tg_users_username ON tg_users(username);

                CREATE TABLE IF NOT EXISTS tg_auth_requests (
                    request_id TEXT PRIMARY KEY,
                    code TEXT NOT NULL,
                    tg_user_id INTEGER,
                    username TEXT NOT NULL DEFAULT '',
                    hwid TEXT NOT NULL,
                    device_name TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'pending',
                    license_key TEXT,
                    error_msg TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_tg_auth_user ON tg_auth_requests(tg_user_id, status);

                CREATE TABLE IF NOT EXISTS treasury_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    invoice_id TEXT NOT NULL UNIQUE,
                    provider TEXT NOT NULL,
                    plan TEXT NOT NULL,
                    gross_amount REAL NOT NULL,
                    gross_currency TEXT NOT NULL,
                    gross_usd REAL NOT NULL,
                    api_share_pct REAL NOT NULL,
                    api_reserve_usd REAL NOT NULL,
                    owner_profit_usd REAL NOT NULL,
                    api_status TEXT NOT NULL DEFAULT 'pending',
                    owner_status TEXT NOT NULL DEFAULT 'pending',
                    api_tx_ref TEXT NOT NULL DEFAULT '',
                    owner_tx_ref TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_treasury_status ON treasury_ledger(provider, api_status, owner_status);

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL DEFAULT '',
                    updated_at REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS tickets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    code TEXT NOT NULL UNIQUE,
                    tg_user_id INTEGER NOT NULL,
                    username TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL,
                    reply TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_tickets_user ON tickets(tg_user_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status, created_at);

                CREATE TABLE IF NOT EXISTS promo_codes (
                    code TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    plan_code TEXT NOT NULL DEFAULT '',
                    discount_pct INTEGER NOT NULL DEFAULT 0,
                    max_uses INTEGER NOT NULL DEFAULT 1,
                    uses_count INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS promo_redemptions (
                    code TEXT NOT NULL,
                    tg_user_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'applied',
                    applied_at REAL NOT NULL,
                    PRIMARY KEY (code, tg_user_id)
                );

                CREATE TABLE IF NOT EXISTS user_discounts (
                    tg_user_id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL,
                    discount_pct INTEGER NOT NULL,
                    plan_code TEXT NOT NULL DEFAULT '',
                    applied_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS referrals (
                    referred_tg_id INTEGER PRIMARY KEY,
                    referrer_tg_id INTEGER NOT NULL,
                    welcome_used INTEGER NOT NULL DEFAULT 0,
                    activation_rewarded INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_referrals_referrer ON referrals(referrer_tg_id);

                CREATE TABLE IF NOT EXISTS referral_balances (
                    tg_user_id INTEGER PRIMARY KEY,
                    bonus_rub INTEGER NOT NULL DEFAULT 0,
                    total_earned_rub INTEGER NOT NULL DEFAULT 0,
                    total_spent_rub INTEGER NOT NULL DEFAULT 0,
                    paid_referrals_count INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS referral_rewards (
                    invoice_id TEXT PRIMARY KEY,
                    referrer_tg_id INTEGER NOT NULL,
                    referred_tg_id INTEGER NOT NULL,
                    plan TEXT NOT NULL,
                    purchase_rub INTEGER NOT NULL,
                    bonus_rub INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ref_rewards_referrer ON referral_rewards(referrer_tg_id);

                CREATE TABLE IF NOT EXISTS trial_claims (
                    tg_user_id INTEGER PRIMARY KEY,
                    claimed_at REAL NOT NULL
                );
                """
            )
            # Безопасная миграция уже существующей БД (добавляем новые колонки, если их ещё нет).
            cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(licenses)").fetchall()
            }
            if "allow_byok" not in cols:
                self._conn.execute("ALTER TABLE licenses ADD COLUMN allow_byok INTEGER NOT NULL DEFAULT 0")
            if "pro_tier" not in cols:
                self._conn.execute("ALTER TABLE licenses ADD COLUMN pro_tier TEXT NOT NULL DEFAULT 'hydrogen'")
            if "ultra_credits_left" not in cols:
                self._conn.execute("ALTER TABLE licenses ADD COLUMN ultra_credits_left INTEGER NOT NULL DEFAULT 0")
                self._conn.execute(
                    "UPDATE licenses SET ultra_credits_left = pro_credits_left WHERE pro_tier = 'argon' AND ultra_credits_left = 0 AND pro_credits_left > 0"
                )
            p_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(payments)").fetchall()
            }
            if "ref_bonus_used" not in p_cols:
                self._conn.execute("ALTER TABLE payments ADD COLUMN ref_bonus_used INTEGER NOT NULL DEFAULT 0")
            if "paid_rub_equiv" not in p_cols:
                self._conn.execute("ALTER TABLE payments ADD COLUMN paid_rub_equiv INTEGER NOT NULL DEFAULT 0")
            rb_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(referral_balances)").fetchall()
            }
            for col_name in ("total_earned_credits", "total_earned_fast", "total_earned_pro", "total_earned_ultra"):
                if col_name not in rb_cols:
                    self._conn.execute(f"ALTER TABLE referral_balances ADD COLUMN {col_name} INTEGER NOT NULL DEFAULT 0")
            rr_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(referral_rewards)").fetchall()
            }
            for col_name in ("reward_fast", "reward_pro", "reward_ultra", "reward_total"):
                if col_name not in rr_cols:
                    self._conn.execute(f"ALTER TABLE referral_rewards ADD COLUMN {col_name} INTEGER NOT NULL DEFAULT 0")
            ref_cols = {
                str(r["name"])
                for r in self._conn.execute("PRAGMA table_info(referrals)").fetchall()
            }
            if "activation_rewarded" not in ref_cols:
                self._conn.execute(
                    "ALTER TABLE referrals ADD COLUMN activation_rewarded INTEGER NOT NULL DEFAULT 0"
                )
                # Старые рефералы, привязанные до внедрения бонуса за активацию, помечаем обработанными
                self._conn.execute("UPDATE referrals SET activation_rewarded = 1")

    @staticmethod
    def _row_to_license(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["expired"] = time.time() > float(d["expires_at"])
        d["ultra_credits_left"] = int(d.get("ultra_credits_left") or 0)
        d["allow_byok"] = bool(d.get("allow_byok", 0))
        d["pro_tier"] = str(d.get("pro_tier") or "hydrogen")
        d["is_lifetime"] = (float(d["expires_at"]) - float(d.get("created_at", 0.0))) >= 3650 * 86400
        return d

    # ------------------------------------------------------------------ licenses

    def _create_license_unlocked(
        self,
        plan: str = "pro",
        *,
        tg_user_id: int | None = None,
        days: int | None = None,
        credits: int | None = None,
        pro_credits: int | None = None,
        ultra_credits: int | None = None,
        max_devices: int | None = None,
        allow_byok: bool | None = None,
        pro_tier: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        spec = PLANS.get(plan, PLANS["pro"])
        now = time.time()
        use_days = int(days if days is not None else spec["days"])
        use_credits = int(credits if credits is not None else spec["credits"])
        use_pro = int(pro_credits if pro_credits is not None else spec["pro_credits"])
        use_ultra = int(ultra_credits if ultra_credits is not None else spec.get("ultra_credits", 0))
        use_devs = int(max_devices if max_devices is not None else spec["max_devices"])
        use_byok = 1 if (allow_byok if allow_byok is not None else bool(spec.get("allow_byok", False))) else 0
        use_tier = str(pro_tier if pro_tier is not None else spec.get("pro_tier", "hydrogen"))
        expires_at = now + use_days * 86400

        for _ in range(10):
            key = generate_license_key()
            try:
                self._conn.execute(
                    """
                    INSERT INTO licenses
                    (license_key, tg_user_id, plan, credits_left, pro_credits_left, ultra_credits_left,
                     expires_at, max_devices, status, created_at, note, allow_byok, pro_tier)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
                    """,
                    (
                        key,
                        tg_user_id,
                        plan,
                        use_credits,
                        use_pro,
                        use_ultra,
                        expires_at,
                        use_devs,
                        now,
                        note,
                        use_byok,
                        use_tier,
                    ),
                )
                row = self._conn.execute(
                    "SELECT * FROM licenses WHERE license_key = ?", (key,)
                ).fetchone()
                return self._row_to_license(row)  # type: ignore[return-value]
            except sqlite3.IntegrityError:
                continue
        raise RuntimeError("Не удалось сгенерировать уникальный ключ")

    def create_license(
        self,
        plan: str = "pro",
        *,
        tg_user_id: int | None = None,
        days: int | None = None,
        credits: int | None = None,
        pro_credits: int | None = None,
        ultra_credits: int | None = None,
        max_devices: int | None = None,
        allow_byok: bool | None = None,
        pro_tier: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._conn:
            return self._create_license_unlocked(
                plan,
                tg_user_id=tg_user_id,
                days=days,
                credits=credits,
                pro_credits=pro_credits,
                ultra_credits=ultra_credits,
                max_devices=max_devices,
                allow_byok=allow_byok,
                pro_tier=pro_tier,
                note=note,
            )

    def get_license(self, license_key: str) -> dict[str, Any] | None:
        key = license_key.strip().upper()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM licenses WHERE license_key = ?", (key,)
            ).fetchone()
            lic = self._row_to_license(row)
            if lic is not None:
                devs = self._conn.execute(
                    "SELECT hwid, device_name, first_seen, last_seen FROM devices WHERE license_key = ?",
                    (key,),
                ).fetchall()
                lic["devices"] = [dict(r) for r in devs]
            return lic

    def get_user_license(self, tg_user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM licenses WHERE tg_user_id = ? ORDER BY created_at DESC LIMIT 1",
                (int(tg_user_id),),
            ).fetchone()
            lic = self._row_to_license(row)
            if lic is not None:
                devs = self._conn.execute(
                    "SELECT hwid, device_name, first_seen, last_seen FROM devices WHERE license_key = ?",
                    (lic["license_key"],),
                ).fetchall()
                lic["devices"] = [dict(r) for r in devs]
            return lic

    # ------------------------------------------------------------------ bot clean-chat state

    def get_bot_messages(self, tg_user_id: int) -> list[int]:
        with self._lock:
            row = self._conn.execute(
                "SELECT msg_ids FROM bot_chat_state WHERE tg_user_id = ?", (int(tg_user_id),)
            ).fetchone()
            if not row:
                return []
            try:
                raw = json.loads(row["msg_ids"])
                return [int(x) for x in raw if isinstance(x, int)]
            except Exception:
                return []

    def set_bot_messages(self, tg_user_id: int, msg_ids: list[int]) -> None:
        clean = [int(x) for x in msg_ids if int(x) > 0][-12:]
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO bot_chat_state (tg_user_id, msg_ids, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(tg_user_id) DO UPDATE SET msg_ids = excluded.msg_ids, updated_at = excluded.updated_at
                """,
                (int(tg_user_id), json.dumps(clean), time.time()),
            )

    def add_bot_message(self, tg_user_id: int, msg_id: int) -> None:
        ids = self.get_bot_messages(tg_user_id)
        if msg_id not in ids:
            ids.append(int(msg_id))
        self.set_bot_messages(tg_user_id, ids)

    # ------------------------------------------------------------------ telegram users & desktop TG-login

    def upsert_tg_user(self, tg_user_id: int, username: str = "", first_name: str = "") -> None:
        uid = int(tg_user_id)
        if uid <= 0:
            return
        uname = (username or "").strip().lstrip("@").lower()[:64]
        fname = (first_name or "").strip()[:80]
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO tg_users (tg_user_id, username, first_name, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(tg_user_id) DO UPDATE SET
                    username = CASE WHEN excluded.username != '' THEN excluded.username ELSE tg_users.username END,
                    first_name = CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE tg_users.first_name END,
                    updated_at = excluded.updated_at
                """,
                (uid, uname, fname, time.time()),
            )

    def get_tg_user(self, tg_user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT tg_user_id, username, first_name, updated_at FROM tg_users WHERE tg_user_id = ?",
                (int(tg_user_id),),
            ).fetchone()
            return dict(row) if row else None

    def find_tg_user(self, identifier: str) -> dict[str, Any] | None:
        raw = (identifier or "").strip().lstrip("@")
        if not raw:
            return None
        with self._lock:
            if raw.isdigit():
                row = self._conn.execute(
                    "SELECT tg_user_id, username, first_name, updated_at FROM tg_users WHERE tg_user_id = ?",
                    (int(raw),),
                ).fetchone()
                if row:
                    return dict(row)
            row = self._conn.execute(
                "SELECT tg_user_id, username, first_name, updated_at FROM tg_users WHERE username = ? ORDER BY updated_at DESC LIMIT 1",
                (raw.lower(),),
            ).fetchone()
            return dict(row) if row else None

    def create_tg_auth_request(
        self,
        *,
        tg_user_id: int | None,
        username: str,
        hwid: str,
        device_name: str = "",
        ttl_sec: int = 300,
    ) -> dict[str, Any]:
        now = time.time()
        req_id = secrets.token_urlsafe(12).replace("-", "").replace("_", "")[:16]
        code = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(4))
        uname = (username or "").strip().lstrip("@").lower()[:64]
        with self._lock, self._conn:
            # Чистим просроченные заявки старше 1 часа
            self._conn.execute("DELETE FROM tg_auth_requests WHERE expires_at < ?", (now - 3600,))
            self._conn.execute(
                """
                INSERT INTO tg_auth_requests
                (request_id, code, tg_user_id, username, hwid, device_name, status, created_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (req_id, code, tg_user_id, uname, hwid.strip()[:128], device_name.strip()[:80], now, now + ttl_sec),
            )
            row = self._conn.execute(
                "SELECT * FROM tg_auth_requests WHERE request_id = ?", (req_id,)
            ).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def get_tg_auth_request(self, request_id: str) -> dict[str, Any] | None:
        rid = (request_id or "").strip()
        if not rid:
            return None
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM tg_auth_requests WHERE request_id = ?", (rid,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            if d["status"] == "pending" and now > float(d["expires_at"]):
                self._conn.execute(
                    "UPDATE tg_auth_requests SET status = 'expired', error_msg = 'Время подтверждения истекло', resolved_at = ? WHERE request_id = ?",
                    (now, rid),
                )
                d["status"] = "expired"
                d["error_msg"] = "Время подтверждения истекло"
            return d

    def get_pending_tg_auth_requests(self, tg_user_id: int) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT request_id, code, device_name, hwid, created_at, expires_at
                FROM tg_auth_requests
                WHERE tg_user_id = ? AND status = 'pending' AND expires_at > ?
                ORDER BY created_at DESC
                LIMIT 5
                """,
                (int(tg_user_id), now),
            ).fetchall()
            return [dict(r) for r in rows]

    def approve_tg_auth_request(self, request_id: str, tg_user_id: int) -> tuple[bool, str, dict[str, Any] | None]:
        rid = (request_id or "").strip()
        uid = int(tg_user_id)
        now = time.time()
        with self._lock, self._conn:
            req = self.get_tg_auth_request(rid)
            if not req:
                return False, "Запрос на вход не найден или уже устарел.", None
            if req["status"] != "pending":
                return False, f"Запрос уже обработан ({req['status']}).", None
            if req["tg_user_id"] is not None and int(req["tg_user_id"]) != uid:
                return False, "Этот запрос на вход предназначен другому пользователю Telegram.", None

            lic = self.get_user_license(uid)
            auto_trial = False
            if lic is None:
                if not self._has_used_trial_unlocked(uid):
                    self._conn.execute(
                        "INSERT OR IGNORE INTO trial_claims (tg_user_id, claimed_at) VALUES (?, ?)",
                        (uid, now),
                    )
                    lic = self._create_license_unlocked("trial", tg_user_id=uid)
                    auto_trial = True
                else:
                    msg = "У вас нет активного тарифа. Оформите подписку или пакет в NO ITMO App."
                    self._conn.execute(
                        "UPDATE tg_auth_requests SET status = 'rejected', tg_user_id = ?, error_msg = ?, resolved_at = ? WHERE request_id = ?",
                        (uid, msg, now, rid),
                    )
                    return False, msg, None

            ok, err, activated = self.activate_device(lic["license_key"], req["hwid"], req.get("device_name", ""))
            if not ok or activated is None:
                self._conn.execute(
                    "UPDATE tg_auth_requests SET status = 'rejected', tg_user_id = ?, error_msg = ?, resolved_at = ? WHERE request_id = ?",
                    (uid, err, now, rid),
                )
                return False, err, None

            self._conn.execute(
                """
                UPDATE tg_auth_requests
                SET status = 'approved', tg_user_id = ?, license_key = ?, error_msg = '', resolved_at = ?
                WHERE request_id = ?
                """,
                (uid, activated["license_key"], now, rid),
            )
            return True, ("Вход подтверждён + начислено 12 бесплатных решений!" if auto_trial else "Вход на ПК подтверждён!"), {
                "request": self.get_tg_auth_request(rid),
                "license": activated,
                "auto_trial": auto_trial,
            }

    def reject_tg_auth_request(self, request_id: str, tg_user_id: int) -> tuple[bool, str]:
        rid = (request_id or "").strip()
        uid = int(tg_user_id)
        now = time.time()
        with self._lock, self._conn:
            req = self.get_tg_auth_request(rid)
            if not req or req["status"] != "pending":
                return False, "Запрос уже закрыт или истёк."
            if req["tg_user_id"] is not None and int(req["tg_user_id"]) != uid:
                return False, "Чужой запрос на вход."
            self._conn.execute(
                "UPDATE tg_auth_requests SET status = 'rejected', tg_user_id = ?, error_msg = 'Вход отклонён в Telegram', resolved_at = ? WHERE request_id = ?",
                (uid, now, rid),
            )
            return True, "Запрос на вход отклонён."

    def check_byok_proxy_access(
        self, license_key: str, hwid: str, *, max_per_window: int = 20, window_sec: float = 10.0
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Проверить право на РФ-хост API (allow_byok=1) + HWID без списания кредитов."""
        key = license_key.strip().upper()
        hwid = hwid.strip()[:128]
        now_mono = time.monotonic()
        with self._lock, self._conn:
            hits = self._byok_buckets.get(key)
            if not isinstance(hits, list):
                hits = []
            cutoff = now_mono - window_sec
            hits = [t for t in hits if t >= cutoff]
            if len(hits) >= max_per_window:
                self._byok_buckets[key] = hits
                return False, "Слишком частые запросы к BYOK-хосту. Подождите пару секунд.", None
            ok, err, lic = self._activate_device_unlocked(key, hwid)
            if not ok or lic is None:
                return False, err, None
            if not lic.get("allow_byok"):
                return False, "РФ-хост API доступен только на тарифе «Свой API · Навсегда» (2500 ₽).", lic
            hits.append(now_mono)
            self._byok_buckets[key] = hits
            return True, "OK", lic

    def _has_used_trial_unlocked(self, tg_user_id: int) -> bool:
        uid = int(tg_user_id)
        row = self._conn.execute(
            "SELECT 1 FROM trial_claims WHERE tg_user_id = ? LIMIT 1",
            (uid,),
        ).fetchone()
        if row is not None:
            return True
        row2 = self._conn.execute(
            "SELECT 1 FROM licenses WHERE tg_user_id = ? AND COALESCE(note, '') != 'referral_reward' LIMIT 1",
            (uid,),
        ).fetchone()
        return row2 is not None

    def has_used_trial(self, tg_user_id: int) -> bool:
        with self._lock:
            return self._has_used_trial_unlocked(tg_user_id)

    def claim_trial(self, tg_user_id: int) -> tuple[bool, str, dict[str, Any] | None]:
        """Атомарно выдать одноразовый бесплатный триал (защита от гонки параллельных запросов)."""
        uid = int(tg_user_id or 0)
        if uid <= 0:
            return False, "Некорректный пользователь Telegram.", None
        now = time.time()
        with self._lock, self._conn:
            if self._is_user_banned_unlocked(uid):
                return False, "Аккаунт заблокирован. Обратитесь в поддержку.", None
            if self._has_used_trial_unlocked(uid):
                return False, "Бесплатный тест уже был активирован.", None
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO trial_claims (tg_user_id, claimed_at) VALUES (?, ?)",
                (uid, now),
            )
            if cur.rowcount != 1:
                return False, "Бесплатный тест уже был активирован.", None
            existing_ref = self._conn.execute(
                "SELECT * FROM licenses WHERE tg_user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (uid,),
            ).fetchone()
            if existing_ref is not None:
                spec = PLANS["trial"]
                key = str(existing_ref["license_key"])
                new_fast = int(existing_ref["credits_left"]) + int(spec["credits"])
                new_pro = int(existing_ref["pro_credits_left"]) + int(spec["pro_credits"])
                new_exp = max(float(existing_ref["expires_at"]), now + int(spec["days"]) * 86400)
                self._conn.execute(
                    """
                    UPDATE licenses
                    SET credits_left = ?, pro_credits_left = ?, expires_at = ?
                    WHERE license_key = ?
                    """,
                    (new_fast, new_pro, new_exp, key),
                )
                row = self._conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone()
                return True, "Тестовый доступ активирован!", self._row_to_license(row)
            lic = self._create_license_unlocked("trial", tg_user_id=uid)
            return True, "Тестовый доступ активирован!", lic

    def _is_user_banned_unlocked(self, tg_user_id: int) -> bool:
        uid = int(tg_user_id or 0)
        if uid <= 0:
            return False
        row = self._conn.execute(
            "SELECT 1 FROM licenses WHERE tg_user_id = ? AND status != 'active' LIMIT 1",
            (uid,),
        ).fetchone()
        return row is not None

    def is_user_banned(self, tg_user_id: int) -> bool:
        with self._lock:
            return self._is_user_banned_unlocked(tg_user_id)

    def _grant_plan_unlocked(self, tg_user_id: int, plan: str) -> dict[str, Any]:
        """Внутренняя выдача/продление тарифа внутри уже открытой транзакции."""
        spec = PLANS[plan]
        now = time.time()
        uid = int(tg_user_id)
        if uid > 0 and self._is_user_banned_unlocked(uid):
            raise PermissionError("Аккаунт заблокирован. Обратитесь в поддержку.")
        existing = self._conn.execute(
            "SELECT * FROM licenses WHERE tg_user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if existing is None:
            return self._create_license_unlocked(plan, tg_user_id=uid if uid > 0 else None)
        key = existing["license_key"]
        cur_exp = float(existing["expires_at"])
        if spec.get("is_lifetime"):
            new_exp = max(cur_exp, now + int(spec["days"]) * 86400)
        elif spec.get("is_pack"):
            # Докуп пакета не режет существующий срок и гарантирует минимум срок пакета (180 дн.)
            new_exp = max(cur_exp, now + int(spec["days"]) * 86400)
        else:
            new_exp = max(now, cur_exp) + int(spec["days"]) * 86400
        new_credits = int(existing["credits_left"]) + int(spec["credits"])
        new_pro = int(existing["pro_credits_left"]) + int(spec["pro_credits"])
        new_ultra = int(existing["ultra_credits_left"] or 0) + int(spec.get("ultra_credits", 0))
        new_devs = max(int(existing["max_devices"]), int(spec["max_devices"]))
        new_byok = 1 if (bool(existing["allow_byok"]) or bool(spec.get("allow_byok"))) else 0
        cur_tier = str(existing["pro_tier"] or "hydrogen")
        new_tier = "argon" if (cur_tier == "argon" or spec.get("pro_tier") == "argon") else "hydrogen"
        cur_plan = str(existing["plan"])
        if spec.get("is_pack"):
            new_plan = cur_plan if cur_plan != "trial" else plan
        elif _PLAN_RANK.get(plan, 0) >= _PLAN_RANK.get(cur_plan, 0):
            new_plan = plan
        else:
            new_plan = cur_plan
        self._conn.execute(
            """
            UPDATE licenses
            SET plan = ?, credits_left = ?, pro_credits_left = ?, ultra_credits_left = ?,
                expires_at = ?, max_devices = ?, allow_byok = ?, pro_tier = ?
            WHERE license_key = ?
            """,
            (new_plan, new_credits, new_pro, new_ultra, new_exp, new_devs, new_byok, new_tier, key),
        )
        row = self._conn.execute(
            "SELECT * FROM licenses WHERE license_key = ?", (key,)
        ).fetchone()
        return self._row_to_license(row)  # type: ignore[return-value]

    def grant_plan_to_tg_user(self, tg_user_id: int, plan: str) -> dict[str, Any]:
        """Создать новый ключ или продлить/пополнить существующий ключ пользователя Telegram."""
        with self._lock, self._conn:
            return self._grant_plan_unlocked(tg_user_id, plan)

    def set_status(self, license_key: str, status: str) -> bool:
        key = license_key.strip().upper()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE licenses SET status = ? WHERE license_key = ?", (status, key)
            )
            return cur.rowcount > 0

    def list_licenses(self, *, limit: int = 200) -> list[dict[str, Any]]:
        """Список всех лицензий с привязанными Telegram-профилями и числом устройств."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT l.*, u.username AS tg_username, u.first_name AS tg_first_name,
                       (SELECT COUNT(*) FROM devices d WHERE d.license_key = l.license_key) AS devices_used
                FROM licenses l
                LEFT JOIN tg_users u ON l.tg_user_id = u.tg_user_id
                ORDER BY l.created_at DESC
                LIMIT ?
                """,
                (max(1, int(limit)),),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                lic = self._row_to_license(r)
                if lic is not None:
                    lic["tg_username"] = str(r["tg_username"] or "")
                    lic["tg_first_name"] = str(r["tg_first_name"] or "")
                    lic["devices_used"] = int(r["devices_used"] or 0)
                    out.append(lic)
            return out

    def revoke_unlimited_subscriptions(self, *, target: str | None = None) -> list[dict[str, Any]]:
        """Отобрать безлимитную/бессрочную подписку (allow_byok=1 / plan='byok' / lifetime) у всех или выбранного пользователя.

        Если у пользователя помимо byok есть купленный или активированный промокодом обычный тариф/пакет
        (например, pack250), он сохраняется с конечным сроком действия, а BYOK и бессрочность снимаются.
        Если кроме byok других тарифов не было — доступ сбрасывается в истёкший trial (без бана, можно купить/ввести промо).
        """
        raw_t = (target or "").strip()
        filt_key = raw_t.upper() if raw_t and raw_t.upper().startswith(("SL-", "NOITMO-")) else ""
        filt_uid: int | None = None
        if raw_t and not filt_key:
            u = self.find_tg_user(raw_t)
            if u:
                filt_uid = int(u["tg_user_id"])
            elif raw_t.lstrip("@").isdigit():
                filt_uid = int(raw_t.lstrip("@"))
            else:
                return []

        now = time.time()
        revoked: list[dict[str, Any]] = []
        with self._lock, self._conn:
            rows = self._conn.execute(
                """
                SELECT l.*, u.username AS tg_username, u.first_name AS tg_first_name
                FROM licenses l
                LEFT JOIN tg_users u ON l.tg_user_id = u.tg_user_id
                WHERE l.allow_byok = 1
                   OR l.plan = 'byok'
                   OR (l.expires_at - l.created_at) >= ?
                ORDER BY l.created_at DESC
                """,
                (3650 * 86400,),
            ).fetchall()

            for r in rows:
                key = str(r["license_key"])
                uid = int(r["tg_user_id"]) if r["tg_user_id"] is not None else None
                if filt_key and key != filt_key:
                    continue
                if filt_uid is not None and uid != filt_uid:
                    continue

                prev_plan = str(r["plan"])
                prev_byok = bool(r["allow_byok"])
                prev_fast = int(r["credits_left"])
                prev_pro = int(r["pro_credits_left"])
                prev_ultra = int(r["ultra_credits_left"] or 0)

                # Ищем последний не-byok оплаченный тариф или промокод на бесплатный не-byok тариф
                alt_plan: str | None = None
                alt_ts: float = now
                if uid and uid > 0:
                    pay_r = self._conn.execute(
                        """
                        SELECT plan, COALESCE(paid_at, created_at) AS ts
                        FROM payments
                        WHERE tg_user_id = ? AND status = 'paid' AND plan NOT IN ('byok', 'trial')
                        ORDER BY ts DESC LIMIT 1
                        """,
                        (uid,),
                    ).fetchone()
                    promo_r = self._conn.execute(
                        """
                        SELECT pc.plan_code AS plan, pr.applied_at AS ts
                        FROM promo_redemptions pr
                        JOIN promo_codes pc ON pc.code = pr.code
                        WHERE pr.tg_user_id = ? AND pc.kind = 'free_plan' AND pc.plan_code NOT IN ('', 'byok', 'trial')
                        ORDER BY pr.applied_at DESC LIMIT 1
                        """,
                        (uid,),
                    ).fetchone()
                    cands: list[tuple[float, str]] = []
                    if pay_r and str(pay_r["plan"]) in PLANS:
                        cands.append((float(pay_r["ts"] or now), str(pay_r["plan"])))
                    if promo_r and str(promo_r["plan"]) in PLANS:
                        cands.append((float(promo_r["ts"] or now), str(promo_r["plan"])))
                    if cands:
                        cands.sort(key=lambda x: x[0], reverse=True)
                        alt_ts, alt_plan = cands[0]

                if alt_plan is not None:
                    spec = PLANS[alt_plan]
                    days = min(int(spec.get("days", 30)), 365)
                    new_plan = alt_plan
                    new_exp = max(now, alt_ts) + days * 86400
                    new_fast, new_pro, new_ultra = prev_fast, prev_pro, prev_ultra
                else:
                    new_plan = "trial"
                    new_exp = now - 60.0
                    new_fast, new_pro, new_ultra = 0, 0, 0

                self._conn.execute(
                    """
                    UPDATE licenses
                    SET allow_byok = 0,
                        plan = ?,
                        credits_left = ?,
                        pro_credits_left = ?,
                        ultra_credits_left = ?,
                        expires_at = ?
                    WHERE license_key = ?
                    """,
                    (new_plan, new_fast, new_pro, new_ultra, new_exp, key),
                )
                self._byok_buckets.pop(key, None)
                revoked.append(
                    {
                        "license_key": key,
                        "tg_user_id": uid,
                        "tg_username": str(r["tg_username"] or ""),
                        "prev_plan": prev_plan,
                        "prev_allow_byok": prev_byok,
                        "new_plan": new_plan,
                        "new_allow_byok": False,
                        "credits_left": new_fast,
                        "pro_credits_left": new_pro,
                        "ultra_credits_left": new_ultra,
                        "expired": new_exp < now,
                        "kept_non_byok_plan": alt_plan is not None,
                    }
                )
        return revoked

    # ------------------------------------------------------------------ devices / HWID

    def _activate_device_unlocked(
        self, license_key: str, hwid: str, device_name: str = ""
    ) -> tuple[bool, str, dict[str, Any] | None]:
        key = license_key.strip().upper()
        hwid = hwid.strip()[:128]
        dev_name_clean = (device_name or "").strip()[:80]
        if not key or not hwid:
            return False, "Не указан ключ или идентификатор устройства.", None
        now = time.time()
        row = self._conn.execute(
            "SELECT * FROM licenses WHERE license_key = ?", (key,)
        ).fetchone()
        if row is None:
            return False, "Ключ не найден. Проверьте правильность ввода.", None
        if row["status"] != "active":
            return False, "Ключ заблокирован. Обратитесь в поддержку.", None
        if now > float(row["expires_at"]):
            return False, "Срок действия подписки истёк. Продлите тариф или введите промокод в @no_itmo_bot.", None

        dev = self._conn.execute(
            "SELECT 1 FROM devices WHERE license_key = ? AND hwid = ?", (key, hwid)
        ).fetchone()
        if dev is not None:
            if dev_name_clean:
                self._conn.execute(
                    "UPDATE devices SET last_seen = ?, device_name = ? WHERE license_key = ? AND hwid = ?",
                    (now, dev_name_clean, key, hwid),
                )
            else:
                self._conn.execute(
                    "UPDATE devices SET last_seen = ? WHERE license_key = ? AND hwid = ?",
                    (now, key, hwid),
                )
        else:
            count = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM devices WHERE license_key = ?", (key,)
                ).fetchone()[0]
            )
            max_devs = int(row["max_devices"])
            if count >= max_devs:
                return (
                    False,
                    f"Достигнут лимит устройств ({max_devs}). Сбросьте привязку ПК в Telegram-боте.",
                    None,
                )
            self._conn.execute(
                "INSERT INTO devices (license_key, hwid, device_name, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
                (key, hwid, dev_name_clean, now, now),
            )
        return True, "OK", self.get_license(key)

    def activate_device(
        self, license_key: str, hwid: str, device_name: str = ""
    ) -> tuple[bool, str, dict[str, Any] | None]:
        with self._lock, self._conn:
            return self._activate_device_unlocked(license_key, hwid, device_name)

    def reset_devices(self, license_key: str, *, cooldown_sec: float = 0.0) -> tuple[bool, str]:
        key = license_key.strip().upper()
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT last_reset_at FROM licenses WHERE license_key = ?", (key,)
            ).fetchone()
            if row is None:
                return False, "Ключ не найден."
            last_reset = float(row["last_reset_at"] or 0.0)
            if cooldown_sec > 0 and now - last_reset < cooldown_sec:
                hours = int((cooldown_sec - (now - last_reset)) // 3600) + 1
                return False, f"Сброс устройств доступен снова через ~{hours} ч."
            self._conn.execute("DELETE FROM devices WHERE license_key = ?", (key,))
            self._conn.execute(
                "UPDATE licenses SET last_reset_at = ? WHERE license_key = ?", (now, key)
            )
            return True, "Привязка устройств сброшена."

    # ------------------------------------------------------------------ quota / credits

    def consume_credit(
        self, license_key: str, hwid: str, mode: str, *, min_interval_sec: float = 1.2
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Проверить лицензию, rate-limit и списать 1 кредит (обычный или Pro)."""
        key = license_key.strip().upper()
        hwid = hwid.strip()[:128]
        now_mono = time.monotonic()

        with self._lock, self._conn:
            last_req = self._rate_buckets.get(key, 0.0)
            if min_interval_sec > 0 and now_mono - last_req < min_interval_sec:
                return False, "Слишком частые запросы. Подождите секунду.", None

            ok, err, lic = self._activate_device_unlocked(key, hwid)
            if not ok or lic is None:
                return False, err, None

            if mode == "ultra":
                if int(lic.get("ultra_credits_left") or 0) <= 0:
                    return (
                        False,
                        "Закончились Ultra-запросы (Gemini 4 Carbon). Докупите пакет «10 Ultra» (390 ₽) или тариф Pro Ultra в @no_itmo_bot.",
                        lic,
                    )
                cur = self._conn.execute(
                    "UPDATE licenses SET ultra_credits_left = ultra_credits_left - 1 WHERE license_key = ? AND ultra_credits_left > 0",
                    (key,),
                )
                if cur.rowcount != 1:
                    return (
                        False,
                        "Закончились Ultra-запросы (Gemini 4 Carbon). Докупите пакет «10 Ultra» (390 ₽) или тариф Pro Ultra в @no_itmo_bot.",
                        lic,
                    )
            elif mode == "pro":
                if int(lic["pro_credits_left"]) <= 0:
                    return (
                        False,
                        "Закончились Pro-запросы (Helium HIGH). Переключитесь на Fast или пополните тариф в @no_itmo_bot.",
                        lic,
                    )
                cur = self._conn.execute(
                    "UPDATE licenses SET pro_credits_left = pro_credits_left - 1 WHERE license_key = ? AND pro_credits_left > 0",
                    (key,),
                )
                if cur.rowcount != 1:
                    return (
                        False,
                        "Закончились Pro-запросы (Helium HIGH). Переключитесь на Fast или пополните тариф в @no_itmo_bot.",
                        lic,
                    )
            else:
                if int(lic["credits_left"]) <= 0:
                    return False, "Закончились Fast-запросы по тарифу. Пополните баланс в @no_itmo_bot.", lic
                cur = self._conn.execute(
                    "UPDATE licenses SET credits_left = credits_left - 1 WHERE license_key = ? AND credits_left > 0",
                    (key,),
                )
                if cur.rowcount != 1:
                    return False, "Закончились Fast-запросы по тарифу. Пополните баланс в @no_itmo_bot.", lic
            self._rate_buckets[key] = now_mono
            return True, "OK", self.get_license(key)

    def refund_credit(self, license_key: str, mode: str) -> None:
        """Вернуть кредит, если запрос к апстриму упал до получения ответа."""
        key = license_key.strip().upper()
        col = "ultra_credits_left" if mode == "ultra" else ("pro_credits_left" if mode == "pro" else "credits_left")
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE licenses SET {col} = {col} + 1 WHERE license_key = ?", (key,)
            )

    def log_usage(
        self, license_key: str, hwid: str, mode: str, model: str, elapsed_ms: int, ok: bool
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO usage_log (license_key, hwid, mode, model, elapsed_ms, ok, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (license_key.strip().upper(), hwid[:128], mode, model, int(elapsed_ms), 1 if ok else 0, time.time()),
            )

    # ------------------------------------------------------------------ payments

    def create_payment(
        self,
        invoice_id: str,
        provider: str,
        tg_user_id: int,
        plan: str,
        amount: float,
        currency: str,
        *,
        ref_bonus_used: int = 0,
        paid_rub_equiv: int = 0,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO payments
                (invoice_id, provider, tg_user_id, plan, amount, currency, status, created_at, ref_bonus_used, paid_rub_equiv)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    str(invoice_id),
                    provider,
                    int(tg_user_id),
                    plan,
                    float(amount),
                    currency,
                    time.time(),
                    max(0, int(ref_bonus_used or 0)),
                    max(0, int(paid_rub_equiv or 0)),
                ),
            )

    def get_payment(self, invoice_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM payments WHERE invoice_id = ?", (str(invoice_id),)
            ).fetchone()
            return dict(row) if row is not None else None

    @staticmethod
    def _estimate_paid_rub(plan: str, amount: float, currency: str, stored_rub: int) -> int:
        if stored_rub > 0:
            return int(stored_rub)
        cur = str(currency or "").strip().upper()
        if cur == "RUB":
            return max(0, int(round(float(amount))))
        spec = PLANS.get(plan) or {}
        base_rub = int(spec.get("price_rub", 0) or 0)
        if base_rub <= 0:
            return 0
        if cur == "USDT" and float(spec.get("price_usdt", 0) or 0) > 0:
            ratio = float(amount) / float(spec["price_usdt"])
            return max(0, int(round(base_rub * ratio)))
        if cur == "XTR" and int(spec.get("price_stars", 0) or 0) > 0:
            ratio = float(amount) / float(spec["price_stars"])
            return max(0, int(round(base_rub * ratio)))
        return base_rub

    def _grant_referral_credits_unlocked(
        self, referrer_tg_id: int, *, fast: int, pro: int, ultra: int, extend_active: bool = True
    ) -> dict[str, Any] | None:
        """Начислить реферальные запросы напрямую на лицензию пригласившего (или создать новый ключ, если его ещё нет)."""
        uid = int(referrer_tg_id or 0)
        if uid <= 0 or (fast <= 0 and pro <= 0 and ultra <= 0):
            return None
        if self._is_user_banned_unlocked(uid):
            return None
        now = time.time()
        min_exp = now + 30 * 86400
        existing = self._conn.execute(
            "SELECT * FROM licenses WHERE tg_user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if existing is None:
            return self._create_license_unlocked(
                "pack50",
                tg_user_id=uid,
                days=30,
                credits=max(0, int(fast)),
                pro_credits=max(0, int(pro)),
                ultra_credits=max(0, int(ultra)),
                allow_byok=False,
                pro_tier="argon" if ultra > 0 else "hydrogen",
                note="referral_reward",
            )
        key = str(existing["license_key"])
        new_fast = int(existing["credits_left"]) + max(0, int(fast))
        new_pro = int(existing["pro_credits_left"]) + max(0, int(pro))
        new_ultra = int(existing["ultra_credits_left"] or 0) + max(0, int(ultra))
        cur_exp = float(existing["expires_at"])
        if extend_active or cur_exp <= now:
            new_exp = max(cur_exp, min_exp)
        else:
            new_exp = cur_exp
        new_tier = "argon" if (str(existing["pro_tier"] or "") == "argon" or ultra > 0) else str(existing["pro_tier"] or "hydrogen")
        self._conn.execute(
            """
            UPDATE licenses
            SET credits_left = ?, pro_credits_left = ?, ultra_credits_left = ?, expires_at = ?, pro_tier = ?
            WHERE license_key = ?
            """,
            (new_fast, new_pro, new_ultra, new_exp, new_tier, key),
        )
        row = self._conn.execute("SELECT * FROM licenses WHERE license_key = ?", (key,)).fetchone()
        return self._row_to_license(row)

    def _complete_payment_unlocked(
        self, invoice_id: str, *, expected_provider: str | None = None
    ) -> dict[str, Any] | None:
        inv = str(invoice_id)
        now = time.time()
        row = self._conn.execute(
            "SELECT * FROM payments WHERE invoice_id = ?", (inv,)
        ).fetchone()
        if row is None or row["status"] == "paid":
            return None
        prov_str = str(row["provider"])
        if expected_provider and prov_str.strip().lower() != expected_provider.strip().lower():
            return None
        uid_int = int(row["tg_user_id"])
        plan_str = str(row["plan"])
        amt_val = float(row["amount"])
        cur_str = str(row["currency"])
        ref_bonus_used = max(0, int(row["ref_bonus_used"] or 0))
        paid_rub = self._estimate_paid_rub(plan_str, amt_val, cur_str, int(row["paid_rub_equiv"] or 0))

        # Атомарно переводим платёж в 'paid' (защита от двойного зачисления при многопроцессном доступе)
        cur_upd = self._conn.execute(
            "UPDATE payments SET status = 'paid', paid_at = ?, paid_rub_equiv = ? WHERE invoice_id = ? AND status != 'paid'",
            (now, paid_rub, inv),
        )
        if cur_upd.rowcount != 1:
            return None

        lic = self._grant_plan_unlocked(uid_int, plan_str)
        self._conn.execute(
            "UPDATE payments SET license_key = ? WHERE invoice_id = ?",
            (lic["license_key"], inv),
        )
        # Если на аккаунте была активная промо-скидка для этого тарифа — помечаем использованной
        promo_code_used = ""
        disc = self._conn.execute(
            "SELECT code, plan_code FROM user_discounts WHERE tg_user_id = ?",
            (uid_int,),
        ).fetchone()
        if disc is not None and (not disc["plan_code"] or disc["plan_code"] == plan_str):
            promo_code_used = str(disc["code"] or "")
            self._conn.execute("DELETE FROM user_discounts WHERE tg_user_id = ?", (uid_int,))
            self._conn.execute(
                "UPDATE promo_redemptions SET status = 'used' WHERE code = ? AND tg_user_id = ?",
                (disc["code"], uid_int),
            )

        # Списываем применённую бонусную реф.-скидку (если была использована в этом счёте)
        if ref_bonus_used > 0 and prov_str != "ref_bonus" and uid_int > 0:
            bal_row = self._conn.execute(
                "SELECT bonus_rub FROM referral_balances WHERE tg_user_id = ?", (uid_int,)
            ).fetchone()
            avail = int(bal_row["bonus_rub"]) if bal_row is not None else 0
            actual_deduct = min(avail, ref_bonus_used)
            if actual_deduct > 0:
                self._conn.execute(
                    """
                    UPDATE referral_balances
                    SET bonus_rub = bonus_rub - ?, total_spent_rub = total_spent_rub + ?, updated_at = ?
                    WHERE tg_user_id = ?
                    """,
                    (actual_deduct, actual_deduct, now, uid_int),
                )

        # Рефералка: гасим приветственную -10% другу на 1-й оплате и начисляем +10% ЗАПРОСОВ пригласившему прямо на его баланс!
        referral_reward: dict[str, Any] | None = None
        if uid_int > 0 and plan_str != "trial":
            ref_row = self._conn.execute(
                "SELECT referrer_tg_id, welcome_used FROM referrals WHERE referred_tg_id = ?",
                (uid_int,),
            ).fetchone()
            if ref_row is not None:
                referrer_id = int(ref_row["referrer_tg_id"])
                if int(ref_row["welcome_used"] or 0) == 0:
                    self._conn.execute(
                        "UPDATE referrals SET welcome_used = 1 WHERE referred_tg_id = ?",
                        (uid_int,),
                    )
                rew = compute_referral_credit_reward(plan_str)
                if (
                    referrer_id > 0
                    and referrer_id != uid_int
                    and prov_str != "ref_bonus"
                    and rew["total"] > 0
                    and not self._is_user_banned_unlocked(referrer_id)
                ):
                    cur_ins = self._conn.execute(
                        """
                        INSERT OR IGNORE INTO referral_rewards
                        (invoice_id, referrer_tg_id, referred_tg_id, plan, purchase_rub, bonus_rub,
                         reward_fast, reward_pro, reward_ultra, reward_total, created_at)
                        VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
                        """,
                        (
                            inv,
                            referrer_id,
                            uid_int,
                            plan_str,
                            paid_rub,
                            rew["fast"],
                            rew["pro"],
                            rew["ultra"],
                            rew["total"],
                            now,
                        ),
                    )
                    if cur_ins.rowcount == 1:
                        ref_lic = self._grant_referral_credits_unlocked(
                            referrer_id,
                            fast=rew["fast"],
                            pro=rew["pro"],
                            ultra=rew["ultra"],
                        )
                        self._conn.execute(
                            """
                            INSERT INTO referral_balances
                            (tg_user_id, bonus_rub, total_earned_rub, total_spent_rub, paid_referrals_count,
                             total_earned_credits, total_earned_fast, total_earned_pro, total_earned_ultra, updated_at)
                            VALUES (?, 0, 0, 0, 1, ?, ?, ?, ?, ?)
                            ON CONFLICT(tg_user_id) DO UPDATE SET
                                paid_referrals_count = paid_referrals_count + 1,
                                total_earned_credits = total_earned_credits + excluded.total_earned_credits,
                                total_earned_fast = total_earned_fast + excluded.total_earned_fast,
                                total_earned_pro = total_earned_pro + excluded.total_earned_pro,
                                total_earned_ultra = total_earned_ultra + excluded.total_earned_ultra,
                                updated_at = excluded.updated_at
                            """,
                            (referrer_id, rew["total"], rew["fast"], rew["pro"], rew["ultra"], now),
                        )
                        referral_reward = {
                            "referrer_tg_id": referrer_id,
                            "referred_tg_id": uid_int,
                            "plan": plan_str,
                            "plan_title": PLANS.get(plan_str, {}).get("title", plan_str),
                            "purchase_rub": paid_rub,
                            "reward_total": rew["total"],
                            "reward_fast": rew["fast"],
                            "reward_pro": rew["pro"],
                            "reward_ultra": rew["ultra"],
                            "new_credits_left": int(ref_lic["credits_left"]) if ref_lic else rew["fast"],
                            "new_pro_credits_left": int(ref_lic["pro_credits_left"]) if ref_lic else rew["pro"],
                            "new_ultra_credits_left": int(ref_lic.get("ultra_credits_left", 0)) if ref_lic else rew["ultra"],
                            "referrer_license_key": str(ref_lic["license_key"]) if ref_lic else "",
                        }

        tg_u = (
            self._conn.execute(
                "SELECT username, first_name FROM tg_users WHERE tg_user_id = ?",
                (uid_int,),
            ).fetchone()
            if uid_int > 0
            else None
        )
        return {
            "invoice_id": inv,
            "provider": prov_str,
            "tg_user_id": uid_int,
            "tg_username": str(tg_u["username"] or "") if tg_u else "",
            "tg_first_name": str(tg_u["first_name"] or "") if tg_u else "",
            "plan": plan_str,
            "amount": amt_val,
            "currency": cur_str,
            "paid_rub_equiv": paid_rub,
            "promo_code_used": promo_code_used,
            "license": lic,
            "referral_reward": referral_reward,
        }

    def complete_payment(
        self, invoice_id: str, *, expected_provider: str | None = None
    ) -> dict[str, Any] | None:
        """Идемпотентно подтвердить оплату, выдать ключ, списать скидки и начислить реф. 10% пригласившему."""
        with self._lock, self._conn:
            return self._complete_payment_unlocked(invoice_id, expected_provider=expected_provider)

    # ------------------------------------------------------------------ key-value app settings

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM app_settings WHERE key = ?", (str(key).strip(),)
            ).fetchone()
            return str(row["value"]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (str(key).strip(), str(value).strip(), time.time()),
            )

    # ------------------------------------------------------------------ promo codes (free plans & % discounts)

    def create_promo_code(
        self,
        code: str,
        *,
        kind: str,
        plan_code: str = "",
        discount_pct: int = 0,
        max_uses: int = 1,
        days_valid: int = 0,
        note: str = "",
    ) -> dict[str, Any]:
        c = "".join(ch for ch in str(code or "").strip().upper() if ch.isalnum() or ch in ("-", "_"))[:32]
        if len(c) < 2:
            raise ValueError("Промокод должен содержать минимум 2 символа (латиница/цифры/-/_).")
        k = str(kind or "").strip().lower()
        p_code = str(plan_code or "").strip().lower()
        pct = int(discount_pct or 0)
        if k == "free_plan":
            if p_code not in PLANS or p_code == "trial":
                valid = ", ".join(k_p for k_p in PLANS if k_p != "trial")
                raise ValueError(f"Укажите корректный тариф ({valid}).")
            pct = 100
        elif k == "discount":
            if not (1 <= pct <= 99):
                raise ValueError("Скидка должна быть от 1 до 99%.")
            if p_code and (p_code not in PLANS or p_code == "trial"):
                valid = ", ".join(k_p for k_p in PLANS if k_p != "trial")
                raise ValueError(f"Неизвестный тариф для скидки ({valid}).")
        else:
            raise ValueError("Тип промокода должен быть 'free_plan' или 'discount'.")

        m_uses = max(0, int(max_uses))
        now = time.time()
        exp = (now + int(days_valid) * 86400) if int(days_valid or 0) > 0 else 0.0
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO promo_codes (code, kind, plan_code, discount_pct, max_uses, uses_count, expires_at, active, note, created_at)
                VALUES (?, ?, ?, ?, ?, 0, ?, 1, ?, ?)
                ON CONFLICT(code) DO UPDATE SET
                    kind=excluded.kind,
                    plan_code=excluded.plan_code,
                    discount_pct=excluded.discount_pct,
                    max_uses=excluded.max_uses,
                    uses_count=0,
                    expires_at=excluded.expires_at,
                    active=1,
                    note=excluded.note
                """,
                (c, k, p_code, pct, m_uses, exp, str(note or "")[:200], now),
            )
            row = self._conn.execute("SELECT * FROM promo_codes WHERE code = ?", (c,)).fetchone()
            return dict(row)  # type: ignore[arg-type]

    def list_promo_codes(self, *, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM promo_codes"
            if active_only:
                sql += " WHERE active = 1"
            sql += " ORDER BY created_at DESC LIMIT 50"
            rows = self._conn.execute(sql).fetchall()
            return [dict(r) for r in rows]

    def deactivate_promo_code(self, code: str) -> bool:
        c = str(code or "").strip().upper()
        if not c:
            return False
        with self._lock, self._conn:
            cur = self._conn.execute("UPDATE promo_codes SET active = 0 WHERE code = ?", (c,))
            return cur.rowcount > 0

    def get_user_discount(self, tg_user_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT code, discount_pct, plan_code, applied_at FROM user_discounts WHERE tg_user_id = ?",
                (int(tg_user_id),),
            ).fetchone()
            return dict(row) if row is not None else None

    def clear_user_discount(self, tg_user_id: int) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM user_discounts WHERE tg_user_id = ?", (int(tg_user_id),))

    def redeem_promo_code(self, tg_user_id: int, raw_code: str) -> tuple[bool, str, dict[str, Any] | None]:
        """Активировать промокод: выдать бесплатный тариф либо закрепить % скидку за пользователем."""
        c = str(raw_code or "").strip().upper()
        if not c:
            return False, "Введите промокод.", None
        uid = int(tg_user_id)
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute("SELECT * FROM promo_codes WHERE code = ?", (c,)).fetchone()
            if row is None or not int(row["active"]):
                return False, "Промокод не найден или отключён.", None
            exp = float(row["expires_at"] or 0.0)
            if exp > 0 and now > exp:
                return False, "Срок действия промокода истёк.", None
            max_u = int(row["max_uses"] or 0)
            used = int(row["uses_count"] or 0)
            if max_u > 0 and used >= max_u:
                return False, "Лимит активаций этого промокода исчерпан.", None

            already = self._conn.execute(
                "SELECT 1 FROM promo_redemptions WHERE code = ? AND tg_user_id = ?",
                (c, uid),
            ).fetchone()
            if already is not None:
                return False, "Вы уже активировали этот промокод.", None

            kind = str(row["kind"])
            p_code = str(row["plan_code"] or "")
            pct = int(row["discount_pct"] or 0)

            if kind == "free_plan":
                spec = PLANS.get(p_code)
                if not spec or not is_plan_purchasable(p_code):
                    return False, "Тариф промокода временно недоступен.", None
                if self._is_user_banned_unlocked(uid):
                    return False, "Аккаунт заблокирован. Обратитесь в поддержку.", None
                cur_u = self._conn.execute(
                    "UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = ? AND active = 1 AND (max_uses <= 0 OR uses_count < max_uses)",
                    (c,),
                )
                if cur_u.rowcount != 1:
                    return False, "Лимит активаций этого промокода исчерпан.", None
                lic = self._grant_plan_unlocked(uid, p_code)
                self._conn.execute(
                    "INSERT INTO promo_redemptions (code, tg_user_id, status, applied_at) VALUES (?, ?, 'applied', ?)",
                    (c, uid, now),
                )
                return (
                    True,
                    f"Промокод {c} активирован! Бесплатно начислен тариф «{spec['title']}».",
                    {
                        "kind": "free_plan",
                        "code": c,
                        "plan": p_code,
                        "license": lic,
                        "uses_count": used + 1,
                        "max_uses": max_u,
                    },
                )

            if kind == "discount":
                cur_u = self._conn.execute(
                    "UPDATE promo_codes SET uses_count = uses_count + 1 WHERE code = ? AND active = 1 AND (max_uses <= 0 OR uses_count < max_uses)",
                    (c,),
                )
                if cur_u.rowcount != 1:
                    return False, "Лимит активаций этого промокода исчерпан.", None
                self._conn.execute(
                    "INSERT INTO promo_redemptions (code, tg_user_id, status, applied_at) VALUES (?, ?, 'pending', ?)",
                    (c, uid, now),
                )
                self._conn.execute(
                    """
                    INSERT INTO user_discounts (tg_user_id, code, discount_pct, plan_code, applied_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tg_user_id) DO UPDATE SET
                        code=excluded.code,
                        discount_pct=excluded.discount_pct,
                        plan_code=excluded.plan_code,
                        applied_at=excluded.applied_at
                    """,
                    (uid, c, pct, p_code, now),
                )
                disc_obj = {"code": c, "discount_pct": pct, "plan_code": p_code, "applied_at": now}
                if p_code and p_code in PLANS:
                    scope_txt = f"на тариф «{PLANS[p_code]['title']}»"
                else:
                    scope_txt = "на любой тариф"
                return (
                    True,
                    f"Промокод {c} активирован! Скидка -{pct}% {scope_txt} применится автоматически при оплате.",
                    {
                        "kind": "discount",
                        "code": c,
                        "discount_pct": pct,
                        "plan_code": p_code,
                        "discount": disc_obj,
                        "uses_count": used + 1,
                        "max_uses": max_u,
                    },
                )

            return False, "Неизвестный тип промокода.", None

    def list_promo_redemptions(
        self, *, code: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Список последних активаций промокодов с @username и именем пользователя."""
        clean_code = str(code or "").strip().upper()
        lim = max(1, min(100, int(limit)))
        with self._lock:
            if clean_code:
                rows = self._conn.execute(
                    """
                    SELECT pr.code, pr.tg_user_id, pr.status, pr.applied_at,
                           COALESCE(u.username, '') AS username,
                           COALESCE(u.first_name, '') AS first_name,
                           COALESCE(pc.kind, '') AS kind,
                           COALESCE(pc.plan_code, '') AS plan_code,
                           COALESCE(pc.discount_pct, 0) AS discount_pct
                    FROM promo_redemptions pr
                    LEFT JOIN tg_users u ON u.tg_user_id = pr.tg_user_id
                    LEFT JOIN promo_codes pc ON pc.code = pr.code
                    WHERE pr.code = ?
                    ORDER BY pr.applied_at DESC
                    LIMIT ?
                    """,
                    (clean_code, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT pr.code, pr.tg_user_id, pr.status, pr.applied_at,
                           COALESCE(u.username, '') AS username,
                           COALESCE(u.first_name, '') AS first_name,
                           COALESCE(pc.kind, '') AS kind,
                           COALESCE(pc.plan_code, '') AS plan_code,
                           COALESCE(pc.discount_pct, 0) AS discount_pct
                    FROM promo_redemptions pr
                    LEFT JOIN tg_users u ON u.tg_user_id = pr.tg_user_id
                    LEFT JOIN promo_codes pc ON pc.code = pr.code
                    ORDER BY pr.applied_at DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            return [dict(r) for r in rows]

    def list_recent_payments(self, *, limit: int = 15) -> list[dict[str, Any]]:
        """Список последних оплаченных покупок с @username, тарифом, суммой и USD-эквивалентом."""
        lim = max(1, min(100, int(limit)))
        rub_rate = max(1.0, float(os.getenv("TREASURY_RUB_PER_USD", "90.0") or 90.0))
        star_usd = max(0.001, float(os.getenv("TREASURY_STAR_USD", "0.013") or 0.013))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT p.invoice_id, p.provider, p.tg_user_id, p.plan, p.amount, p.currency,
                       p.license_key, p.created_at, p.paid_at,
                       COALESCE(u.username, '') AS username,
                       COALESCE(u.first_name, '') AS first_name,
                       tl.gross_usd AS ledger_usd
                FROM payments p
                LEFT JOIN tg_users u ON u.tg_user_id = p.tg_user_id
                LEFT JOIN treasury_ledger tl ON tl.invoice_id = p.invoice_id
                WHERE p.status = 'paid' AND p.amount > 0
                ORDER BY COALESCE(p.paid_at, p.created_at) DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d.get("ledger_usd") is not None:
                usd_v = float(d["ledger_usd"])
            else:
                cur = str(d.get("currency") or "").upper()
                amt = float(d.get("amount") or 0.0)
                if cur in ("USDT", "USDC", "USD"):
                    usd_v = amt
                elif cur == "RUB":
                    usd_v = amt / rub_rate
                elif cur in ("XTR", "STARS"):
                    usd_v = amt * star_usd
                else:
                    usd_v = amt
            d["usd_amount"] = round(usd_v, 2)
            out.append(d)
        return out

    # ------------------------------------------------------------------ referral system (10% invitee + 10% inviter)

    def bind_referral(
        self,
        referred_tg_id: int,
        referrer_tg_id: int,
        *,
        allow_activation_bonus: bool = True,
    ) -> tuple[bool, str]:
        """Привязать приглашённого пользователя к пригласившему и выдать скидку -10% на первую покупку."""
        uid = int(referred_tg_id or 0)
        ref = int(referrer_tg_id or 0)
        if uid <= 0 or ref <= 0:
            return False, "Некорректная реферальная ссылка."
        if uid == ref:
            return False, "Нельзя пригласить самого себя."
        now = time.time()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT referrer_tg_id FROM referrals WHERE referred_tg_id = ?", (uid,)
            ).fetchone()
            if existing is not None:
                return False, "Реферальная привязка уже выполнена ранее."
            # Защита от цикличной рефералки (A пригласил B, а B пытается пригласить A)
            reverse = self._conn.execute(
                "SELECT referrer_tg_id FROM referrals WHERE referred_tg_id = ? AND referrer_tg_id = ?",
                (ref, uid),
            ).fetchone()
            if reverse is not None:
                return False, "Взаимное приглашение недоступно."
            # Существующие покупатели не могут привязаться задним числом
            already_paid = self._conn.execute(
                "SELECT 1 FROM payments WHERE tg_user_id = ? AND status = 'paid' LIMIT 1",
                (uid,),
            ).fetchone()
            if already_paid is not None:
                return False, "Реферальная скидка -10% действует только для новых покупателей."
            # Бонус +1 Fast за активацию положен только за действительно нового пользователя (без прошлых лицензий/триалов)
            eligible_activation = bool(allow_activation_bonus)
            if eligible_activation:
                had_lic = self._conn.execute(
                    "SELECT 1 FROM licenses WHERE tg_user_id = ? LIMIT 1", (uid,)
                ).fetchone()
                had_trial = self._conn.execute(
                    "SELECT 1 FROM trial_claims WHERE tg_user_id = ? LIMIT 1", (uid,)
                ).fetchone()
                if had_lic is not None or had_trial is not None:
                    eligible_activation = False
            act_flag = 0 if eligible_activation else 1
            self._conn.execute(
                "INSERT INTO referrals (referred_tg_id, referrer_tg_id, welcome_used, activation_rewarded, created_at) VALUES (?, ?, 0, ?, ?)",
                (uid, ref, act_flag, now),
            )
            return True, f"Скидка -{REFERRAL_INVITEE_DISCOUNT_PCT}% от друга активирована на первую покупку!"

    def claim_referral_activation_reward(self, referred_tg_id: int) -> dict[str, Any] | None:
        """Идемпотентно начислить пригласившему +1 Fast-решение за первую активацию бота новым рефералом."""
        uid = int(referred_tg_id or 0)
        bonus_fast = int(REFERRAL_ACTIVATION_FAST_BONUS)
        if uid <= 0 or bonus_fast <= 0:
            return None
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT referrer_tg_id, activation_rewarded FROM referrals WHERE referred_tg_id = ?",
                (uid,),
            ).fetchone()
            if row is None or int(row["activation_rewarded"] or 0) != 0:
                return None
            ref_uid = int(row["referrer_tg_id"] or 0)
            if ref_uid <= 0 or ref_uid == uid or self._is_user_banned_unlocked(ref_uid):
                return None
            cur = self._conn.execute(
                "UPDATE referrals SET activation_rewarded = 1 WHERE referred_tg_id = ? AND activation_rewarded = 0",
                (uid,),
            )
            if cur.rowcount != 1:
                return None
            inv_key = f"ref_act:{uid}"
            ins = self._conn.execute(
                """
                INSERT OR IGNORE INTO referral_rewards
                (invoice_id, referrer_tg_id, referred_tg_id, plan, purchase_rub, bonus_rub,
                 reward_fast, reward_pro, reward_ultra, reward_total, created_at)
                VALUES (?, ?, ?, 'activation', 0, 0, ?, 0, 0, ?, ?)
                """,
                (inv_key, ref_uid, uid, bonus_fast, bonus_fast, now),
            )
            if ins.rowcount != 1:
                return None
            ref_lic = self._grant_referral_credits_unlocked(
                ref_uid, fast=bonus_fast, pro=0, ultra=0, extend_active=False
            )
            if ref_lic is None:
                return None
            self._conn.execute(
                """
                INSERT INTO referral_balances
                (tg_user_id, bonus_rub, total_earned_rub, total_spent_rub, paid_referrals_count,
                 total_earned_credits, total_earned_fast, total_earned_pro, total_earned_ultra, updated_at)
                VALUES (?, 0, 0, 0, 0, ?, ?, 0, 0, ?)
                ON CONFLICT(tg_user_id) DO UPDATE SET
                    total_earned_credits = total_earned_credits + excluded.total_earned_credits,
                    total_earned_fast = total_earned_fast + excluded.total_earned_fast,
                    updated_at = excluded.updated_at
                """,
                (ref_uid, bonus_fast, bonus_fast, now),
            )
            return {
                "referrer_tg_id": ref_uid,
                "referred_tg_id": uid,
                "reward_fast": bonus_fast,
                "reward_total": bonus_fast,
                "new_credits_left": int(ref_lic["credits_left"]),
                "new_pro_credits_left": int(ref_lic["pro_credits_left"]),
                "new_ultra_credits_left": int(ref_lic.get("ultra_credits_left") or 0),
            }

    def get_referral_stats(self, tg_user_id: int, *, bot_username: str = "no_itmo_bot") -> dict[str, Any]:
        """Статистика реферальной программы и персональная ссылка пользователя."""
        uid = int(tg_user_id or 0)
        bot_u = str(bot_username or "no_itmo_bot").strip().lstrip("@")
        with self._lock:
            invited_cnt = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM referrals WHERE referrer_tg_id = ?", (uid,)
                ).fetchone()[0]
            )
            bal = self._conn.execute(
                """
                SELECT bonus_rub, total_earned_rub, total_spent_rub, paid_referrals_count,
                       total_earned_credits, total_earned_fast, total_earned_pro, total_earned_ultra
                FROM referral_balances WHERE tg_user_id = ?
                """,
                (uid,),
            ).fetchone()
            me_ref = self._conn.execute(
                "SELECT referrer_tg_id, welcome_used FROM referrals WHERE referred_tg_id = ?",
                (uid,),
            ).fetchone()
        has_welcome = bool(me_ref is not None and int(me_ref["welcome_used"] or 0) == 0)
        return {
            "link": f"https://t.me/{bot_u}?start=ref_{uid}",
            "code": f"ref_{uid}",
            "invitee_pct": REFERRAL_INVITEE_DISCOUNT_PCT,
            "inviter_pct": REFERRAL_INVITER_REWARD_PCT,
            "activation_fast_bonus": REFERRAL_ACTIVATION_FAST_BONUS,
            "invited_count": invited_cnt,
            "paid_referrals_count": int(bal["paid_referrals_count"]) if bal else 0,
            "total_earned_credits": int(bal["total_earned_credits"]) if bal else 0,
            "total_earned_fast": int(bal["total_earned_fast"]) if bal else 0,
            "total_earned_pro": int(bal["total_earned_pro"]) if bal else 0,
            "total_earned_ultra": int(bal["total_earned_ultra"]) if bal else 0,
            "bonus_rub": 0,
            "total_earned_rub": int(bal["total_earned_rub"]) if bal else 0,
            "total_spent_rub": int(bal["total_spent_rub"]) if bal else 0,
            "has_welcome_discount": has_welcome,
            "welcome_pct": REFERRAL_INVITEE_DISCOUNT_PCT if has_welcome else 0,
            "referrer_tg_id": int(me_ref["referrer_tg_id"]) if me_ref is not None else None,
        }

    def get_user_pricing_context(self, tg_user_id: int) -> dict[str, Any]:
        """Единый контекст скидок пользователя (промокод + приветственная скидка -10% другу на первую покупку)."""
        uid = int(tg_user_id or 0)
        disc = self.get_user_discount(uid)
        with self._lock:
            me_ref = self._conn.execute(
                "SELECT welcome_used FROM referrals WHERE referred_tg_id = ?", (uid,)
            ).fetchone()
        return {
            "discount": disc,
            "ref_welcome_pct": REFERRAL_INVITEE_DISCOUNT_PCT if (me_ref is not None and int(me_ref["welcome_used"] or 0) == 0) else 0,
            "ref_bonus_rub": 0,
        }

    def price_plan_for_user(self, tg_user_id: int, plan_code: str) -> dict[str, Any]:
        """Посчитать итоговую цену конкретного тарифа для пользователя с учётом всех его скидок."""
        spec = PLANS[plan_code]
        ctx = self.get_user_pricing_context(tg_user_id)
        return apply_discount_to_plan(
            plan_code,
            spec,
            ctx["discount"],
            ref_welcome_pct=ctx["ref_welcome_pct"],
            ref_bonus_rub=ctx["ref_bonus_rub"],
        )

    def redeem_plan_with_referral_bonus(
        self, tg_user_id: int, plan_code: str
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Атомарно оплатить тариф 100% за счёт накопленной реферальной скидки (0 ₽ к доплате)."""
        uid = int(tg_user_id or 0)
        if uid <= 0 or plan_code not in PLANS or plan_code == "trial":
            return False, "Тариф не найден.", None
        now = time.time()
        with self._lock, self._conn:
            eff = self.price_plan_for_user(uid, plan_code)
            if not eff["free_by_ref_bonus"]:
                return False, "Накопленной реферальной скидки пока недостаточно для 100% оплаты этого тарифа.", None
            need_rub = int(eff["ref_bonus_applied_rub"])
            bal_row = self._conn.execute(
                "SELECT bonus_rub FROM referral_balances WHERE tg_user_id = ?", (uid,)
            ).fetchone()
            avail = int(bal_row["bonus_rub"]) if bal_row is not None else 0
            if avail < need_rub:
                return False, "Недостаточно бонусной скидки на балансе.", None
            if self._is_user_banned_unlocked(uid):
                return False, "Аккаунт заблокирован. Обратитесь в поддержку.", None
            cur_bal = self._conn.execute(
                """
                UPDATE referral_balances
                SET bonus_rub = bonus_rub - ?, total_spent_rub = total_spent_rub + ?, updated_at = ?
                WHERE tg_user_id = ? AND bonus_rub >= ?
                """,
                (need_rub, need_rub, now, uid, need_rub),
            )
            if cur_bal.rowcount != 1:
                return False, "Недостаточно бонусной скидки на балансе.", None
            inv_id = f"refbonus-{uid}-{plan_code}-{secrets.token_hex(4)}"
            self._conn.execute(
                """
                INSERT INTO payments
                (invoice_id, provider, tg_user_id, plan, amount, currency, status, created_at, ref_bonus_used, paid_rub_equiv)
                VALUES (?, 'ref_bonus', ?, ?, 0.0, 'RUB', 'pending', ?, ?, 0)
                """,
                (inv_id, uid, plan_code, now, need_rub),
            )
            completed = self._complete_payment_unlocked(inv_id)
            if not completed:
                return False, "Не удалось активировать тариф бонусной скидкой.", None
            return (
                True,
                f"Тариф «{PLANS[plan_code]['title']}» оплачен реферальной скидкой (-{need_rub} ₽)!",
                completed,
            )

    # ------------------------------------------------------------------ support tickets

    def create_ticket(self, tg_user_id: int, username: str, message: str) -> dict[str, Any]:
        now = time.time()
        clean_msg = (message or "").strip()[:3000]
        clean_user = (username or "").strip().lstrip("@")[:64]
        with self._lock, self._conn:
            for _ in range(10):
                code = "T-" + "".join(secrets.choice("23456789ABCDEFGHJKLMNPQRSTUVWXYZ") for _ in range(4))
                try:
                    self._conn.execute(
                        """
                        INSERT INTO tickets (code, tg_user_id, username, message, reply, status, created_at, updated_at)
                        VALUES (?, ?, ?, ?, '', 'open', ?, ?)
                        """,
                        (code, int(tg_user_id), clean_user, clean_msg, now, now),
                    )
                    row = self._conn.execute("SELECT * FROM tickets WHERE code = ?", (code,)).fetchone()
                    return dict(row)
                except sqlite3.IntegrityError:
                    continue
        raise RuntimeError("Не удалось сгенерировать номер тикета.")

    def get_ticket(self, code: str) -> dict[str, Any] | None:
        c = (code or "").strip().upper().lstrip("#")
        if not c:
            return None
        with self._lock:
            row = self._conn.execute("SELECT * FROM tickets WHERE code = ?", (c,)).fetchone()
            return dict(row) if row is not None else None

    def list_user_tickets(self, tg_user_id: int, *, limit: int = 8) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tickets WHERE tg_user_id = ? ORDER BY created_at DESC LIMIT ?",
                (int(tg_user_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_open_tickets(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tickets WHERE status = 'open' ORDER BY created_at ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
            return [dict(r) for r in rows]

    def reply_ticket(self, code: str, reply_text: str) -> dict[str, Any] | None:
        c = (code or "").strip().upper().lstrip("#")
        txt = (reply_text or "").strip()[:3500]
        if not c or not txt:
            return None
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE tickets SET reply = ?, status = 'answered', updated_at = ? WHERE code = ?",
                (txt, now, c),
            )
            if cur.rowcount <= 0:
                return None
            row = self._conn.execute("SELECT * FROM tickets WHERE code = ?", (c,)).fetchone()
            return dict(row) if row is not None else None

    def close_ticket(self, code: str) -> dict[str, Any] | None:
        c = (code or "").strip().upper().lstrip("#")
        if not c:
            return None
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE tickets SET status = 'closed', updated_at = ? WHERE code = ?",
                (now, c),
            )
            if cur.rowcount <= 0:
                return None
            row = self._conn.execute("SELECT * FROM tickets WHERE code = ?", (c,)).fetchone()
            return dict(row) if row is not None else None

    # ------------------------------------------------------------------ treasury / revenue split

    def record_treasury_entry(
        self,
        *,
        invoice_id: str,
        provider: str,
        plan: str,
        gross_amount: float,
        gross_currency: str,
        gross_usd: float,
        api_share_pct: float,
        api_reserve_usd: float,
        owner_profit_usd: float,
    ) -> bool:
        """Идемпотентно записать сплит выручки по оплаченному инвойсу. Возвращает True если новая запись."""
        now = time.time()
        with self._lock, self._conn:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO treasury_ledger (
                    invoice_id, provider, plan, gross_amount, gross_currency,
                    gross_usd, api_share_pct, api_reserve_usd, owner_profit_usd,
                    api_status, owner_status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'pending', ?, ?)
                """,
                (
                    str(invoice_id),
                    str(provider),
                    str(plan),
                    float(gross_amount),
                    str(gross_currency),
                    float(gross_usd),
                    float(api_share_pct),
                    float(api_reserve_usd),
                    float(owner_profit_usd),
                    now,
                    now,
                ),
            )
            return cur.rowcount > 0

    def get_pending_treasury_bucket(
        self, bucket: str, *, provider: str | None = None
    ) -> tuple[list[int], float]:
        """Вернуть (список id записей, суммарный USD) ожидающих вывода для 'api' или 'owner'."""
        col_amt = "api_reserve_usd" if bucket == "api" else "owner_profit_usd"
        col_st = "api_status" if bucket == "api" else "owner_status"
        with self._lock:
            if provider:
                rows = self._conn.execute(
                    f"SELECT id, {col_amt} AS amt FROM treasury_ledger WHERE {col_st} = 'pending' AND provider = ? ORDER BY id ASC",
                    (provider,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    f"SELECT id, {col_amt} AS amt FROM treasury_ledger WHERE {col_st} = 'pending' ORDER BY id ASC"
                ).fetchall()
        ids = [int(r["id"]) for r in rows]
        total = round(sum(float(r["amt"] or 0.0) for r in rows), 4)
        return ids, total

    def mark_treasury_bucket_sent(self, entry_ids: list[int], bucket: str, tx_ref: str) -> None:
        if not entry_ids:
            return
        col_st = "api_status" if bucket == "api" else "owner_status"
        col_ref = "api_tx_ref" if bucket == "api" else "owner_tx_ref"
        placeholders = ",".join("?" for _ in entry_ids)
        now = time.time()
        with self._lock, self._conn:
            self._conn.execute(
                f"UPDATE treasury_ledger SET {col_st} = 'sent', {col_ref} = ?, updated_at = ? WHERE id IN ({placeholders})",
                [str(tx_ref)[:160], now, *[int(i) for i in entry_ids]],
            )

    def treasury_summary(self) -> dict[str, Any]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS cnt,
                    COALESCE(SUM(gross_usd), 0) AS total_gross,
                    COALESCE(SUM(api_reserve_usd), 0) AS api_total,
                    COALESCE(SUM(CASE WHEN api_status='sent' THEN api_reserve_usd ELSE 0 END), 0) AS api_sent,
                    COALESCE(SUM(CASE WHEN api_status='pending' THEN api_reserve_usd ELSE 0 END), 0) AS api_pending,
                    COALESCE(SUM(owner_profit_usd), 0) AS owner_total,
                    COALESCE(SUM(CASE WHEN owner_status='sent' THEN owner_profit_usd ELSE 0 END), 0) AS owner_sent,
                    COALESCE(SUM(CASE WHEN owner_status='pending' THEN owner_profit_usd ELSE 0 END), 0) AS owner_pending
                FROM treasury_ledger
                """
            ).fetchone()
        return {
            "entries_count": int(row["cnt"] or 0),
            "total_gross_usd": round(float(row["total_gross"] or 0.0), 2),
            "api_total_usd": round(float(row["api_total"] or 0.0), 2),
            "api_sent_usd": round(float(row["api_sent"] or 0.0), 2),
            "api_pending_usd": round(float(row["api_pending"] or 0.0), 2),
            "owner_total_usd": round(float(row["owner_total"] or 0.0), 2),
            "owner_sent_usd": round(float(row["owner_sent"] or 0.0), 2),
            "owner_pending_usd": round(float(row["owner_pending"] or 0.0), 2),
        }

    def stats_summary(self) -> dict[str, Any]:
        now = time.time()
        day_ago = now - 86400
        rub_rate = max(1.0, float(os.getenv("TREASURY_RUB_PER_USD", "90.0") or 90.0))
        star_usd = max(0.001, float(os.getenv("TREASURY_STAR_USD", "0.013") or 0.013))
        with self._lock:
            total_keys = self._conn.execute("SELECT COUNT(*) FROM licenses").fetchone()[0]
            active_keys = self._conn.execute(
                "SELECT COUNT(*) FROM licenses WHERE status='active' AND expires_at > ?", (now,)
            ).fetchone()[0]
            reqs_24h = self._conn.execute(
                "SELECT COUNT(*) FROM usage_log WHERE created_at >= ?", (day_ago,)
            ).fetchone()[0]
            avg_ms = self._conn.execute(
                "SELECT AVG(elapsed_ms) FROM usage_log WHERE ok=1 AND created_at >= ?", (day_ago,)
            ).fetchone()[0]
            paid_orders = self._conn.execute(
                "SELECT COUNT(*) FROM payments WHERE status='paid' AND amount > 0"
            ).fetchone()[0]
            paid_rub = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency)='RUB'"
                ).fetchone()[0]
                or 0.0
            )
            paid_usdt = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency) IN ('USDT','USDC','USD')"
                ).fetchone()[0]
                or 0.0
            )
            paid_stars = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency) IN ('XTR','STARS')"
                ).fetchone()[0]
                or 0.0
            )
            paid_rub_24h = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency)='RUB' AND COALESCE(paid_at, created_at) >= ?",
                    (day_ago,),
                ).fetchone()[0]
                or 0.0
            )
            paid_usdt_24h = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency) IN ('USDT','USDC','USD') AND COALESCE(paid_at, created_at) >= ?",
                    (day_ago,),
                ).fetchone()[0]
                or 0.0
            )
            paid_stars_24h = float(
                self._conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND UPPER(currency) IN ('XTR','STARS') AND COALESCE(paid_at, created_at) >= ?",
                    (day_ago,),
                ).fetchone()[0]
                or 0.0
            )
            revenue_rub_usd = round(paid_rub / rub_rate, 2)
            revenue_stars_usd = round(paid_stars * star_usd, 2)
            revenue_usd_total = round(paid_usdt + (paid_rub / rub_rate) + (paid_stars * star_usd), 2)
            revenue_usd_24h = round(paid_usdt_24h + (paid_rub_24h / rub_rate) + (paid_stars_24h * star_usd), 2)
            return {
                "total_keys": int(total_keys),
                "active_keys": int(active_keys),
                "requests_24h": int(reqs_24h),
                "avg_ms_24h": int(round(avg_ms or 0)),
                "paid_orders": int(paid_orders),
                "revenue_rub": round(paid_rub, 2),
                "revenue_usdt": round(paid_usdt, 2),
                "revenue_stars": int(round(paid_stars)),
                "revenue_rub_usd": revenue_rub_usd,
                "revenue_stars_usd": revenue_stars_usd,
                "revenue_usd_total": revenue_usd_total,
                "revenue_usd_24h": revenue_usd_24h,
                "rub_per_usd": rub_rate,
                "star_usd": star_usd,
            }
