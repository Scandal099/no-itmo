"""Платёжные шлюзы NO ITMO v4: Platega (СБП QR / карты РФ -> USDT), CrystalPay (СБП -> автовывод USDT по API) и @CryptoBot."""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import secrets
from typing import Any

import aiohttp

log = logging.getLogger("v4.payments")


class PlategaClient:
    """Клиент Platega.io — приём СБП QR (метод 2, от 4%) и карт РФ (метод 10) без ИП/СЗ, вывод в USDT."""

    BASE_URL = "https://app.platega.io"

    def __init__(
        self,
        merchant_id: str,
        secret_key: str,
        *,
        payment_method: int = 2,
        return_url: str = "",
        failed_url: str = "",
    ):
        self.merchant_id = merchant_id.strip()
        self.secret_key = secret_key.strip()
        self.payment_method = int(payment_method or 2)
        self.return_url = return_url.strip()
        self.failed_url = failed_url.strip() or self.return_url

    @classmethod
    def from_env(cls) -> PlategaClient:
        bot_url = os.getenv("TELEGRAM_BOT_URL", "https://t.me/no_itmo_bot").strip()
        return cls(
            merchant_id=os.getenv("PLATEGA_MERCHANT_ID", ""),
            secret_key=os.getenv("PLATEGA_SECRET_KEY", ""),
            payment_method=int(os.getenv("PLATEGA_PAYMENT_METHOD", "2") or 2),
            return_url=os.getenv("PLATEGA_RETURN_URL", bot_url),
            failed_url=os.getenv("PLATEGA_FAILED_URL", bot_url),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.merchant_id and self.secret_key)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-MerchantId": self.merchant_id,
            "X-Secret": self.secret_key,
            "User-Agent": "NO-ITMO/4.0",
        }

    def verify_webhook_headers(self, merchant_header: str | None, secret_header: str | None) -> bool:
        if not self.enabled or not merchant_header or not secret_header:
            return False
        ok_m = hmac.compare_digest(self.merchant_id, merchant_header.strip())
        ok_s = hmac.compare_digest(self.secret_key, secret_header.strip())
        return ok_m and ok_s

    async def create_invoice(
        self,
        amount_rub: float,
        description: str,
        payload: str,
        *,
        payment_method: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "paymentMethod": int(payment_method or self.payment_method),
            "paymentDetails": {
                "amount": round(float(amount_rub), 2),
                "currency": "RUB",
            },
            "description": description[:255],
            "payload": payload[:255],
        }
        if self.return_url:
            body["returnUrl"] = self.return_url
        if self.failed_url:
            body["failedUrl"] = self.failed_url

        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.BASE_URL}/transaction/process",
                headers=self._headers(),
                json=body,
                timeout=15,
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(data, dict):
                    raise RuntimeError(f"Platega HTTP {resp.status}: {data}")
                tx_id = str(data.get("transactionId") or data.get("id") or "")
                pay_url = str(data.get("redirect") or data.get("paymentUrl") or data.get("url") or "")
                if not tx_id or not pay_url:
                    raise RuntimeError(f"Platega не вернул ссылку оплаты: {data}")
                return {
                    "invoice_id": tx_id,
                    "pay_url": pay_url,
                    "raw": data,
                }

    async def get_invoice_status(self, invoice_id: str) -> str:
        """Возвращает нормализованный статус: 'paid' | 'pending' | 'canceled' | 'unknown'."""
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{self.BASE_URL}/transaction/{invoice_id}",
                headers=self._headers(),
                timeout=15,
            ) as resp:
                if resp.status >= 400:
                    return "unknown"
                data = await resp.json(content_type=None)
                st = str((data or {}).get("status") or "").upper()
                if st in ("CONFIRMED", "PAID", "SUCCESS"):
                    return "paid"
                if st in ("CANCELED", "CANCELLED", "EXPIRED", "FAILED"):
                    return "canceled"
                return "pending" if st else "unknown"


class CrystalPayClient:
    """Клиент CrystalPay API v2 — приём СБП/карт без ИП + программный автовывод в USDT по API."""

    BASE_URL = "https://api.crystalpay.io/v2"

    def __init__(
        self,
        auth_login: str,
        auth_secret: str,
        salt: str = "",
        *,
        callback_url: str = "",
        redirect_url: str = "",
    ):
        self.auth_login = auth_login.strip()
        self.auth_secret = auth_secret.strip()
        self.salt = salt.strip()
        self.callback_url = callback_url.strip()
        self.redirect_url = redirect_url.strip()

    @classmethod
    def from_env(cls) -> CrystalPayClient:
        pub_url = os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
        default_cb = f"{pub_url}/v1/webhooks/crystalpay" if pub_url.startswith("https://") else ""
        bot_url = os.getenv("TELEGRAM_BOT_URL", "https://t.me/no_itmo_bot").strip()
        return cls(
            auth_login=os.getenv("CRYSTALPAY_LOGIN", ""),
            auth_secret=os.getenv("CRYSTALPAY_SECRET", ""),
            salt=os.getenv("CRYSTALPAY_SALT", ""),
            callback_url=os.getenv("CRYSTALPAY_CALLBACK_URL", default_cb),
            redirect_url=os.getenv("CRYSTALPAY_REDIRECT_URL", bot_url),
        )

    @property
    def enabled(self) -> bool:
        return bool(self.auth_login and self.auth_secret)

    @property
    def can_payout(self) -> bool:
        return bool(self.auth_login and self.auth_secret and self.salt)

    def sign_webhook(self, invoice_id: str) -> str:
        """SHA-1 подпись входящего webhook CrystalPay v2: sha1('{id}:{salt}')."""
        return hashlib.sha1(f"{invoice_id}:{self.salt}".encode("utf-8")).hexdigest()

    def verify_webhook(self, data: dict[str, Any]) -> bool:
        if not self.salt:
            return False
        inv_id = str(data.get("id") or "")
        sig = str(data.get("signature") or "").strip().lower()
        if not inv_id or not sig:
            return False
        expected = self.sign_webhook(inv_id).lower()
        return hmac.compare_digest(expected, sig)

    def sign_payoff_create(self, amount: float | str, method: str, wallet: str) -> str:
        """SHA-1 подпись payoff/create: sha1('{amount}:{method}:{wallet}:{salt}')."""
        return hashlib.sha1(f"{amount}:{method}:{wallet}:{self.salt}".encode("utf-8")).hexdigest()

    def sign_payoff_submit(self, payoff_id: str) -> str:
        """SHA-1 подпись payoff/submit: sha1('{id}:{salt}')."""
        return hashlib.sha1(f"{payoff_id}:{self.salt}".encode("utf-8")).hexdigest()

    async def create_invoice(
        self,
        amount_rub: float,
        description: str,
        extra: str,
        *,
        lifetime_min: int = 60,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "auth_login": self.auth_login,
            "auth_secret": self.auth_secret,
            "amount": round(float(amount_rub), 2),
            "amount_currency": "RUB",
            "type": "purchase",
            "lifetime": int(lifetime_min),
            "description": description[:255],
            "extra": extra[:255],
        }
        if self.callback_url:
            body["callback_url"] = self.callback_url
        if self.redirect_url:
            body["redirect_url"] = self.redirect_url

        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.BASE_URL}/invoice/create/",
                json=body,
                headers={"User-Agent": "NO-ITMO/4.0"},
                timeout=15,
            ) as resp:
                data = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(data, dict) or data.get("error"):
                    raise RuntimeError(f"CrystalPay: {data.get('errors') if isinstance(data, dict) else data}")
                inv_id = str(data.get("id") or "")
                pay_url = str(data.get("url") or "")
                if not inv_id or not pay_url:
                    raise RuntimeError(f"CrystalPay не вернул ссылку оплаты: {data}")
                return {
                    "invoice_id": inv_id,
                    "pay_url": pay_url,
                    "raw": data,
                }

    async def get_invoice_status(self, invoice_id: str) -> str:
        """Возвращает нормализованный статус: 'paid' | 'pending' | 'canceled' | 'unknown'."""
        body = {
            "auth_login": self.auth_login,
            "auth_secret": self.auth_secret,
            "id": str(invoice_id),
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.BASE_URL}/invoice/info/",
                json=body,
                headers={"User-Agent": "NO-ITMO/4.0"},
                timeout=15,
            ) as resp:
                if resp.status >= 400:
                    return "unknown"
                data = await resp.json(content_type=None)
                if not isinstance(data, dict) or data.get("error"):
                    return "unknown"
                st = str(data.get("state") or "").lower()
                if st == "payed":
                    return "paid"
                if st in ("failed", "unavailable"):
                    return "canceled"
                return "pending" if st else "unknown"

    async def create_and_submit_payoff(
        self,
        amount: float,
        wallet: str,
        *,
        method: str = "USDTTRC",
        subtract_from: str = "amount",
        amount_currency: str = "USD",
    ) -> dict[str, Any]:
        """Создать и сразу подтвердить автоматическую криптовыплату на кошелёк (API v2 payoff)."""
        if not self.can_payout:
            raise RuntimeError("Для автовывода CrystalPay нужны CRYSTALPAY_LOGIN, CRYSTALPAY_SECRET и CRYSTALPAY_SALT.")
        amt_str = f"{round(float(amount), 2):.2f}"
        create_body = {
            "auth_login": self.auth_login,
            "auth_secret": self.auth_secret,
            "signature": self.sign_payoff_create(amt_str, method, wallet),
            "amount": amt_str,
            "amount_currency": amount_currency,
            "method": method,
            "wallet": wallet,
            "subtract_from": subtract_from,
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{self.BASE_URL}/payoff/create/",
                json=create_body,
                headers={"User-Agent": "NO-ITMO/4.0"},
                timeout=20,
            ) as resp:
                created = await resp.json(content_type=None)
                if resp.status >= 400 or not isinstance(created, dict) or created.get("error"):
                    raise RuntimeError(f"CrystalPay payoff/create: {created}")
                payoff_id = str(created.get("id") or "")
                if not payoff_id:
                    raise RuntimeError(f"CrystalPay не вернул payoff id: {created}")

            submit_body = {
                "auth_login": self.auth_login,
                "auth_secret": self.auth_secret,
                "signature": self.sign_payoff_submit(payoff_id),
                "id": payoff_id,
            }
            async with session.post(
                f"{self.BASE_URL}/payoff/submit/",
                json=submit_body,
                headers={"User-Agent": "NO-ITMO/4.0"},
                timeout=20,
            ) as resp2:
                submitted = await resp2.json(content_type=None)
                if resp2.status >= 400 or not isinstance(submitted, dict) or submitted.get("error"):
                    raise RuntimeError(f"CrystalPay payoff/submit ({payoff_id}): {submitted}")
                return {
                    "payoff_id": payoff_id,
                    "method": method,
                    "wallet": wallet,
                    "amount": float(amt_str),
                    "raw": submitted,
                }


class CryptoBotClient:
    """Клиент Crypto Pay API (@CryptoBot / @CryptoTestnetBot): приём и автосплит USDT/TON/USDC."""

    def __init__(self, token: str, *, testnet: bool = False):
        self.token = token.strip()
        self.base = "https://testnet-pay.crypt.bot/api" if testnet else "https://pay.crypt.bot/api"

    @classmethod
    def from_env(cls) -> CryptoBotClient:
        return cls(
            os.getenv("CRYPTOBOT_TOKEN", ""),
            testnet=os.getenv("CRYPTOBOT_TESTNET", "false").lower() == "true",
        )

    @property
    def enabled(self) -> bool:
        return bool(self.token)

    def _headers(self) -> dict[str, str]:
        return {"Crypto-Pay-API-Token": self.token, "User-Agent": "NO-ITMO/4.0"}

    async def create_invoice(self, amount_usdt: float, description: str, payload: str) -> dict[str, Any]:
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
            async with session.post(f"{self.base}/createInvoice", headers=self._headers(), json=body, timeout=15) as resp:
                data = await resp.json()
                if not data.get("ok"):
                    raise RuntimeError(str(data.get("error") or data))
                return data["result"]

    async def get_invoice_status(self, invoice_id: str) -> str:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"{self.base}/getInvoices",
                headers=self._headers(),
                params={"invoice_ids": str(invoice_id)},
                timeout=15,
            ) as resp:
                data = await resp.json()
                items = (data.get("result") or {}).get("items") or []
                return str(items[0].get("status", "unknown")) if items else "unknown"

    async def get_balances(self) -> dict[str, float]:
        if not self.enabled:
            return {}
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{self.base}/getBalance", headers=self._headers(), timeout=15) as resp:
                data = await resp.json()
                if not data.get("ok"):
                    return {}
                out: dict[str, float] = {}
                for row in data.get("result") or []:
                    code = str(row.get("currency_code") or "").upper()
                    try:
                        out[code] = float(row.get("available") or 0.0)
                    except (TypeError, ValueError):
                        pass
                return out

    async def transfer(
        self,
        tg_user_id: int,
        amount: float,
        *,
        asset: str = "USDT",
        spend_id: str | None = None,
        comment: str = "",
    ) -> dict[str, Any]:
        """Мгновенный перевод (0% комиссия) с баланса CryptoBot-приложения на Telegram ID владельца / резерва."""
        if not self.enabled:
            raise RuntimeError("CRYPTOBOT_TOKEN не задан.")
        body: dict[str, Any] = {
            "user_id": int(tg_user_id),
            "asset": asset.upper(),
            "amount": f"{round(float(amount), 4):.4f}".rstrip("0").rstrip("."),
            "spend_id": (spend_id or f"noitmo-{secrets.token_hex(8)}")[:64],
        }
        if comment:
            body["comment"] = comment[:1024]
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{self.base}/transfer", headers=self._headers(), json=body, timeout=15) as resp:
                data = await resp.json()
                if not data.get("ok"):
                    raise RuntimeError(f"CryptoBot transfer: {data.get('error') or data}")
                return data["result"]


class PaymentGateways:
    """Единый реестр всех подключённых платёжных шлюзов."""

    def __init__(
        self,
        *,
        platega: PlategaClient | None = None,
        crystalpay: CrystalPayClient | None = None,
        cryptobot: CryptoBotClient | None = None,
    ):
        self.platega = platega or PlategaClient.from_env()
        self.crystalpay = crystalpay or CrystalPayClient.from_env()
        self.cryptobot = cryptobot or CryptoBotClient.from_env()

    @classmethod
    def from_env(cls) -> PaymentGateways:
        return cls(
            platega=PlategaClient.from_env(),
            crystalpay=CrystalPayClient.from_env(),
            cryptobot=CryptoBotClient.from_env(),
        )

    @property
    def primary_sbp_provider(self) -> str | None:
        """Какой шлюз использовать по умолчанию для кнопки «СБП / Карта РФ»."""
        pref = os.getenv("SBP_PROVIDER", "").strip().lower()
        if pref == "crystalpay" and self.crystalpay.enabled:
            return "crystalpay"
        if pref == "platega" and self.platega.enabled:
            return "platega"
        if self.platega.enabled:
            return "platega"
        if self.crystalpay.enabled:
            return "crystalpay"
        return None
