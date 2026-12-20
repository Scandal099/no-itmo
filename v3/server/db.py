"""SQLite (WAL) хранилище лицензий, привязок устройств (HWID), крипто-платежей и лимитов."""

from __future__ import annotations

import json
import secrets
import sqlite3
import string
import threading
import time
from pathlib import Path
from typing import Any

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
    # --- Пакеты решений по штукам (180 дней, суммируются на текущий ключ) ---
    "pack50": {
        "title": "Пакет 50 решений",
        "category": "pack",
        "price_rub": 139,
        "price_usdt": 1.7,
        "price_stars": 85,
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
        "price_rub": 269,
        "price_usdt": 3.2,
        "price_stars": 160,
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
        "price_rub": 599,
        "price_usdt": 7.0,
        "price_stars": 360,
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
        "price_rub": 290,
        "price_usdt": 3.5,
        "price_stars": 175,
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

        with self._lock, self._conn:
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
                if not self.has_used_trial(uid):
                    lic = self.create_license("trial", tg_user_id=uid)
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
        self, license_key: str, hwid: str, *, min_interval_sec: float = 0.6
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Проверить право на РФ-хост API (allow_byok=1) + HWID без списания кредитов."""
        key = license_key.strip().upper()
        hwid = hwid.strip()[:128]
        now_mono = time.monotonic()
        with self._lock, self._conn:
            last_req = self._byok_buckets.get(key, 0.0)
            if min_interval_sec > 0 and now_mono - last_req < min_interval_sec:
                return False, "Слишком частые запросы к BYOK-хосту. Подождите секунду.", None
            ok, err, lic = self.activate_device(key, hwid)
            if not ok or lic is None:
                return False, err, None
            if not lic.get("allow_byok"):
                return False, "РФ-хост API доступен только на тарифе «Свой API · Навсегда» (2500 ₽).", lic
            self._byok_buckets[key] = now_mono
            return True, "OK", lic

    def has_used_trial(self, tg_user_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM licenses WHERE tg_user_id = ? LIMIT 1",
                (int(tg_user_id),),
            ).fetchone()
            return row is not None

    def grant_plan_to_tg_user(self, tg_user_id: int, plan: str) -> dict[str, Any]:
        """Создать новый ключ или продлить/пополнить существующий ключ пользователя Telegram."""
        spec = PLANS[plan]
        now = time.time()
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT * FROM licenses WHERE tg_user_id = ? AND status = 'active' ORDER BY created_at DESC LIMIT 1",
                (int(tg_user_id),),
            ).fetchone()
            if existing is None:
                return self.create_license(plan, tg_user_id=tg_user_id)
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

    def set_status(self, license_key: str, status: str) -> bool:
        key = license_key.strip().upper()
        with self._lock, self._conn:
            cur = self._conn.execute(
                "UPDATE licenses SET status = ? WHERE license_key = ?", (status, key)
            )
            return cur.rowcount > 0

    # ------------------------------------------------------------------ devices / HWID

    def activate_device(
        self, license_key: str, hwid: str, device_name: str = ""
    ) -> tuple[bool, str, dict[str, Any] | None]:
        key = license_key.strip().upper()
        hwid = hwid.strip()[:128]
        if not key or not hwid:
            return False, "Не указан ключ или идентификатор устройства.", None
        now = time.time()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM licenses WHERE license_key = ?", (key,)
            ).fetchone()
            if row is None:
                return False, "Ключ не найден. Проверьте правильность ввода.", None
            if row["status"] != "active":
                return False, "Ключ заблокирован. Обратитесь в поддержку.", None
            if now > float(row["expires_at"]):
                return False, "Срок действия подписки истёк. Продлите доступ в боте.", None

            dev = self._conn.execute(
                "SELECT 1 FROM devices WHERE license_key = ? AND hwid = ?", (key, hwid)
            ).fetchone()
            if dev is not None:
                self._conn.execute(
                    "UPDATE devices SET last_seen = ?, device_name = ? WHERE license_key = ? AND hwid = ?",
                    (now, device_name[:80], key, hwid),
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
                    (key, hwid, device_name[:80], now, now),
                )
            return True, "OK", self.get_license(key)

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

            ok, err, lic = self.activate_device(key, hwid)
            if not ok or lic is None:
                return False, err, None

            if mode == "ultra":
                if int(lic.get("ultra_credits_left") or 0) <= 0:
                    return (
                        False,
                        "Закончились Ultra-запросы (Gemini 4 Carbon). Докупите пакет «10 Ultra» (290 ₽) или тариф Pro Ultra в @no_itmo_bot.",
                        lic,
                    )
                self._conn.execute(
                    "UPDATE licenses SET ultra_credits_left = ultra_credits_left - 1 WHERE license_key = ? AND ultra_credits_left > 0",
                    (key,),
                )
            elif mode == "pro":
                if int(lic["pro_credits_left"]) <= 0:
                    return (
                        False,
                        "Закончились Pro-запросы (Helium HIGH). Переключитесь на Fast или пополните тариф в @no_itmo_bot.",
                        lic,
                    )
                self._conn.execute(
                    "UPDATE licenses SET pro_credits_left = pro_credits_left - 1 WHERE license_key = ? AND pro_credits_left > 0",
                    (key,),
                )
            else:
                if int(lic["credits_left"]) <= 0:
                    return False, "Закончились Fast-запросы по тарифу. Пополните баланс в @no_itmo_bot.", lic
                self._conn.execute(
                    "UPDATE licenses SET credits_left = credits_left - 1 WHERE license_key = ? AND credits_left > 0",
                    (key,),
                )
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
        self, invoice_id: str, provider: str, tg_user_id: int, plan: str, amount: float, currency: str
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO payments
                (invoice_id, provider, tg_user_id, plan, amount, currency, status, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (str(invoice_id), provider, int(tg_user_id), plan, float(amount), currency, time.time()),
            )

    def complete_payment(self, invoice_id: str) -> dict[str, Any] | None:
        """Идемпотентно подтвердить оплату и выдать/продлить ключ. Возвращает данные или None если уже обработано."""
        inv = str(invoice_id)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT * FROM payments WHERE invoice_id = ?", (inv,)
            ).fetchone()
            if row is None or row["status"] == "paid":
                return None
            lic = self.grant_plan_to_tg_user(int(row["tg_user_id"]), str(row["plan"]))
            self._conn.execute(
                "UPDATE payments SET status = 'paid', license_key = ?, paid_at = ? WHERE invoice_id = ?",
                (lic["license_key"], time.time(), inv),
            )
            return {
                "invoice_id": inv,
                "tg_user_id": int(row["tg_user_id"]),
                "plan": str(row["plan"]),
                "amount": float(row["amount"]),
                "currency": str(row["currency"]),
                "license": lic,
            }

    def stats_summary(self) -> dict[str, Any]:
        now = time.time()
        day_ago = now - 86400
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
            paid_usdt = self._conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND currency='USDT'"
            ).fetchone()[0]
            paid_stars = self._conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE status='paid' AND currency='XTR'"
            ).fetchone()[0]
            return {
                "total_keys": int(total_keys),
                "active_keys": int(active_keys),
                "requests_24h": int(reqs_24h),
                "avg_ms_24h": int(round(avg_ms or 0)),
                "revenue_usdt": round(float(paid_usdt), 2),
                "revenue_stars": int(paid_stars),
            }
