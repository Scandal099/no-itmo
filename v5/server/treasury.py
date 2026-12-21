"""Движок авто-сплита выручки и пополнения API-резерва NO ITMO v4.

После каждой подтверждённой оплаты (Platega СБП/карта, CrystalPay СБП/карта, CryptoBot, Stars):
1. Фиксирует точный сплит в SQLite (`treasury_ledger`):
   - `api_reserve_usd` (по умолчанию 20% с подписок/пакетов, 2% с BYOK) -> резерв под OpenRouter;
   - `owner_profit_usd` (80% / 98%) -> чистая прибыль владельца.
2. По настройкам в `.env` автоматически отправляет деньги:
   - CrystalPay API (`CRYSTALPAY_AUTO_PAYOUT=true`) -> `payoff/create` + `payoff/submit` в USDT
     на `API_RESERVE_WALLET` (например, адрес криптокарты для OpenRouter Auto Top-Up) и `OWNER_WALLET`;
   - CryptoBot API (`CRYPTOBOT_AUTO_SPLIT=true`) -> мгновенный 0% `transfer` на TG ID резерва и владельца;
   - On-chain смарт-контракт `NoItmoSplitter.sol` на Base (`SPLITTER_CONTRACT_ADDRESS` + `SPLITTER_RPC_URL`) ->
     проверяет баланс USDC на контракте и вызывает `distribute()` (`0xe4fc6b6d`), если настроен `SPLITTER_CALLER_PRIVATE_KEY`.
3. Следит за живым балансом OpenRouter (`GET /api/v1/credits`) и присылает отчёт/алерт админу в Telegram.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any

import aiohttp

from .db import PLANS, Database, get_admin_tg_ids
from .payments import PaymentGateways
from .router import LLMRouter

log = logging.getLogger("v4.treasury")

# Проверенные Keccak-256 селекторы контракта NoItmoSplitter.sol и ERC-20 USDC
SELECTOR_BALANCE_OF = "70a08231"   # balanceOf(address)
SELECTOR_DISTRIBUTE = "0xe4fc6b6d"  # distribute()
DEFAULT_BASE_USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


def compute_revenue_split(
    plan_code: str,
    amount: float,
    currency: str,
    *,
    api_share_pct: float | None = None,
    byok_api_share_pct: float | None = None,
    rub_per_usd: float | None = None,
    star_usd: float | None = None,
) -> dict[str, float]:
    """Посчитать сумму в USD и точную разбивку (API-резерв vs чистая прибыль владельца)."""
    rub_rate = float(rub_per_usd if rub_per_usd is not None else os.getenv("TREASURY_RUB_PER_USD", "90.0") or 90.0)
    xtr_rate = float(star_usd if star_usd is not None else os.getenv("TREASURY_STAR_USD", "0.013") or 0.013)
    base_pct = float(api_share_pct if api_share_pct is not None else os.getenv("TREASURY_API_SHARE_PCT", "20.0") or 20.0)
    byok_pct = float(
        byok_api_share_pct if byok_api_share_pct is not None else os.getenv("TREASURY_BYOK_API_SHARE_PCT", "2.0") or 2.0
    )

    cur = (currency or "USD").strip().upper()
    amt = max(0.0, float(amount or 0.0))
    if cur in ("USDT", "USDC", "USD"):
        gross_usd = amt
    elif cur == "RUB":
        gross_usd = amt / max(1.0, rub_rate)
    elif cur in ("XTR", "STARS"):
        gross_usd = amt * max(0.001, xtr_rate)
    else:
        plan_spec = PLANS.get(plan_code) or {}
        gross_usd = float(plan_spec.get("price_usdt") or amt)

    share_pct = byok_pct if plan_code == "byok" else base_pct
    share_pct = max(0.0, min(50.0, share_pct))
    api_usd = round(gross_usd * (share_pct / 100.0), 4)
    owner_usd = round(max(0.0, gross_usd - api_usd), 4)
    return {
        "gross_usd": round(gross_usd, 4),
        "api_share_pct": round(share_pct, 2),
        "api_reserve_usd": api_usd,
        "owner_profit_usd": owner_usd,
    }


async def fetch_erc20_balance(
    rpc_url: str,
    token_address: str,
    holder_address: str,
    *,
    decimals: int = 6,
) -> float | None:
    """Прочитать баланс ERC-20 токена (USDC) на смарт-контракте через чистый JSON-RPC (без web3)."""
    if not rpc_url or not token_address or not holder_address:
        return None
    addr_hex = holder_address.strip().lower().removeprefix("0x").rjust(64, "0")
    call_data = f"0x{SELECTOR_BALANCE_OF}{addr_hex}"
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "eth_call",
        "params": [{"to": token_address.strip(), "data": call_data}, "latest"],
    }
    try:
        async with aiohttp.ClientSession() as session:
            async with session.post(rpc_url.strip(), json=body, timeout=12) as resp:
                data = await resp.json(content_type=None)
        raw = str((data or {}).get("result") or "")
        if not raw.startswith("0x"):
            return None
        val_int = int(raw, 16)
        return round(val_int / (10 ** int(decimals)), 4)
    except Exception as exc:  # noqa: BLE001
        log.warning("Не удалось прочитать баланс ERC-20 %s: %s", holder_address, exc)
        return None


async def call_splitter_distribute_onchain(
    *,
    rpc_url: str,
    contract_address: str,
    private_key: str,
    chain_id: int = 8453,
) -> str:
    """Подписать и отправить EIP-1559 транзакцию `NoItmoSplitter.distribute()` на Base/Polygon.

    Требует установленный пакет `eth-account` (указан опционально в requirements.txt).
    """
    try:
        from eth_account import Account  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Для on-chain подписи установите пакет `eth-account` (`pip install eth-account`).") from exc

    acct = Account.from_key(private_key.strip())

    async def _rpc(session: aiohttp.ClientSession, method: str, params: list[Any]) -> Any:
        async with session.post(
            rpc_url.strip(),
            json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
            timeout=15,
        ) as resp:
            data = await resp.json(content_type=None)
        if not isinstance(data, dict) or data.get("error"):
            raise RuntimeError(f"RPC {method}: {data}")
        return data["result"]

    async with aiohttp.ClientSession() as session:
        nonce_hex = await _rpc(session, "eth_getTransactionCount", [acct.address, "pending"])
        gas_price_hex = await _rpc(session, "eth_gasPrice", [])
        gas_price = int(gas_price_hex, 16)
        est_hex = await _rpc(
            session,
            "eth_estimateGas",
            [{"from": acct.address, "to": contract_address.strip(), "data": SELECTOR_DISTRIBUTE}],
        )
        gas_limit = max(90_000, int(int(est_hex, 16) * 1.25))
        max_priority = max(1_000_000, min(gas_price, 100_000_000))  # 0.001..0.1 gwei для Base L2
        max_fee = max(gas_price * 2, max_priority * 2)

        tx = {
            "type": 2,
            "chainId": int(chain_id),
            "nonce": int(nonce_hex, 16),
            "to": contract_address.strip(),
            "value": 0,
            "data": SELECTOR_DISTRIBUTE,
            "gas": gas_limit,
            "maxFeePerGas": max_fee,
            "maxPriorityFeePerGas": max_priority,
        }
        signed = acct.sign_transaction(tx)
        raw_hex = "0x" + signed.raw_transaction.hex().removeprefix("0x")
        tx_hash = await _rpc(session, "eth_sendRawTransaction", [raw_hex])
        return str(tx_hash)


class TreasuryEngine:
    """Координатор авто-сплита, выплат в крипту, on-chain контракта и контроля баланса OpenRouter."""

    def __init__(
        self,
        db: Database,
        gateways: PaymentGateways | None = None,
        router: LLMRouter | None = None,
    ):
        self.db = db
        self.gateways = gateways or PaymentGateways.from_env()
        self.router = router
        self._split_lock = asyncio.Lock()

    def _cfg(self) -> dict[str, Any]:
        return {
            "min_payout_usd": float(os.getenv("TREASURY_MIN_PAYOUT_USD", "10.0") or 10.0),
            "api_reserve_wallet": os.getenv("API_RESERVE_WALLET", "").strip(),
            "owner_wallet": os.getenv("OWNER_WALLET", "").strip(),
            "crystalpay_auto_payout": os.getenv("CRYSTALPAY_AUTO_PAYOUT", "false").lower() == "true",
            "crystalpay_method": os.getenv("CRYSTALPAY_PAYOUT_METHOD", "USDTTRC").strip() or "USDTTRC",
            "cryptobot_auto_split": os.getenv("CRYPTOBOT_AUTO_SPLIT", "false").lower() == "true",
            "cryptobot_api_tg_id": int(os.getenv("CRYPTOBOT_API_RESERVE_TG_ID", "0") or 0),
            "cryptobot_owner_tg_id": int(os.getenv("CRYPTOBOT_OWNER_TG_ID", "0") or 0),
            "splitter_rpc": os.getenv("SPLITTER_RPC_URL", "https://mainnet.base.org").strip(),
            "splitter_contract": os.getenv("SPLITTER_CONTRACT_ADDRESS", "").strip(),
            "splitter_token": os.getenv("SPLITTER_TOKEN_ADDRESS", DEFAULT_BASE_USDC).strip(),
            "splitter_decimals": int(os.getenv("SPLITTER_TOKEN_DECIMALS", "6") or 6),
            "splitter_chain_id": int(os.getenv("SPLITTER_CHAIN_ID", "8453") or 8453),
            "splitter_pk": os.getenv("SPLITTER_CALLER_PRIVATE_KEY", "").strip(),
            "low_balance_usd": float(os.getenv("OPENROUTER_LOW_BALANCE_USD", "5.0") or 5.0),
            "admin_tg_id": int(os.getenv("ADMIN_TG_ID", "0") or 0),
            "bot_token": os.getenv("ADMIN_BOT_TOKEN", "").strip() or os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        }

    async def on_payment_completed(
        self,
        completed: dict[str, Any],
        *,
        provider: str = "",
        notify_admin: bool = True,
    ) -> dict[str, Any]:
        """Записать продажу в казначейство, выполнить авто-сплит (если настроен) и уведомить админа."""
        inv_id = str(completed["invoice_id"])
        plan = str(completed["plan"])
        amount = float(completed["amount"])
        currency = str(completed["currency"])
        prov = provider or str(completed.get("provider") or "unknown")

        split = compute_revenue_split(plan, amount, currency)
        recorded = self.db.record_treasury_entry(
            invoice_id=inv_id,
            provider=prov,
            plan=plan,
            gross_amount=amount,
            gross_currency=currency,
            gross_usd=split["gross_usd"],
            api_share_pct=split["api_share_pct"],
            api_reserve_usd=split["api_reserve_usd"],
            owner_profit_usd=split["owner_profit_usd"],
        )
        actions: list[str] = []
        if recorded:
            actions = await self.run_pending_splits(force=False)

        or_bal = await self.router.fetch_openrouter_credits() if self.router else None
        if notify_admin and recorded:
            await self._notify_admin_sale(
                completed=completed,
                provider=prov,
                split=split,
                actions=actions,
                or_bal=or_bal,
            )

        return {
            "recorded": recorded,
            "split": split,
            "actions": actions,
            "openrouter_credits": or_bal,
        }

    async def run_pending_splits(self, *, force: bool = False) -> list[str]:
        """Выполнить отложенные автовыплаты (CrystalPay API / CryptoBot transfer / Base Smart Contract)."""
        async with self._split_lock:
            c = self._cfg()
            min_usd = 0.5 if force else c["min_payout_usd"]
            actions: list[str] = []

            # 1. CrystalPay программный автовывод в USDT на 2 кошелька (API-резерв + личный)
            if c["crystalpay_auto_payout"] and self.gateways.crystalpay.can_payout:
                for bucket, wallet in (("api", c["api_reserve_wallet"]), ("owner", c["owner_wallet"])):
                    if not wallet:
                        continue
                    pending_ids, pending_usd = self.db.get_pending_treasury_bucket(bucket, provider="crystalpay")
                    if pending_usd >= min_usd and pending_ids:
                        try:
                            res = await self.gateways.crystalpay.create_and_submit_payoff(
                                pending_usd,
                                wallet,
                                method=c["crystalpay_method"],
                            )
                            ref = f"crystalpay:{res['payoff_id']}"
                            self.db.mark_treasury_bucket_sent(pending_ids, bucket, ref)
                            actions.append(f"CrystalPay {bucket}: ${pending_usd:.2f} -> {wallet[:10]}... ({res['payoff_id']})")
                        except Exception as exc:  # noqa: BLE001
                            log.warning("Автовывод CrystalPay (%s) не выполнен: %s", bucket, exc)
                            actions.append(f"CrystalPay {bucket} ошибка: {exc}")

            # 2. CryptoBot мгновенный 0% сплит на 2 Telegram ID (резерв API + владелец)
            if c["cryptobot_auto_split"] and self.gateways.cryptobot.enabled:
                for bucket, tg_dest in (("api", c["cryptobot_api_tg_id"]), ("owner", c["cryptobot_owner_tg_id"])):
                    if tg_dest <= 0:
                        continue
                    pending_ids, pending_usd = self.db.get_pending_treasury_bucket(bucket, provider="cryptobot")
                    if pending_usd >= min_usd and pending_ids:
                        try:
                            # Детерминированный spend_id по набору pending_ids гарантирует идемпотентность в CryptoBot
                            spend_id = f"noitmo-{bucket}-{pending_ids[0]}-{pending_ids[-1]}-{len(pending_ids)}"
                            res = await self.gateways.cryptobot.transfer(
                                tg_dest,
                                pending_usd,
                                asset="USDT",
                                spend_id=spend_id,
                                comment=f"NO ITMO v4 auto-split ({bucket})",
                            )
                            ref = f"cryptobot:{res.get('transfer_id') or spend_id}"
                            self.db.mark_treasury_bucket_sent(pending_ids, bucket, ref)
                            actions.append(f"CryptoBot {bucket}: ${pending_usd:.2f} -> TG {tg_dest}")
                        except Exception as exc:  # noqa: BLE001
                            log.warning("Автосплит CryptoBot (%s) не выполнен: %s", bucket, exc)
                            actions.append(f"CryptoBot {bucket} ошибка: {exc}")

            # 3. On-chain триггер смарт-контракта NoItmoSplitter.sol (Base USDC -> 20% API / 80% Owner)
            if c["splitter_contract"] and c["splitter_rpc"]:
                bal = await fetch_erc20_balance(
                    c["splitter_rpc"],
                    c["splitter_token"],
                    c["splitter_contract"],
                    decimals=c["splitter_decimals"],
                )
                if bal is not None and bal >= min_usd and c["splitter_pk"]:
                    try:
                        tx_hash = await call_splitter_distribute_onchain(
                            rpc_url=c["splitter_rpc"],
                            contract_address=c["splitter_contract"],
                            private_key=c["splitter_pk"],
                            chain_id=c["splitter_chain_id"],
                        )
                        # Отмечаем pending-записи Platega/on-chain как распределённые контрактом
                        for bucket in ("api", "owner"):
                            p_ids, _ = self.db.get_pending_treasury_bucket(bucket, provider="platega")
                            if p_ids:
                                self.db.mark_treasury_bucket_sent(p_ids, bucket, f"base:{tx_hash}")
                        actions.append(f"NoItmoSplitter.distribute() on-chain: ${bal:.2f} USDC (tx {tx_hash[:12]}...)")
                    except Exception as exc:  # noqa: BLE001
                        log.warning("Ошибка вызова NoItmoSplitter.distribute(): %s", exc)
                        actions.append(f"Splitter on-chain ошибка: {exc}")

            return actions

    async def get_status_snapshot(self) -> dict[str, Any]:
        c = self._cfg()
        summary = self.db.treasury_summary()
        or_bal = await self.router.fetch_openrouter_credits() if self.router else None
        splitter_usdc = (
            await fetch_erc20_balance(
                c["splitter_rpc"],
                c["splitter_token"],
                c["splitter_contract"],
                decimals=c["splitter_decimals"],
            )
            if c["splitter_contract"]
            else None
        )
        return {
            "summary": summary,
            "openrouter_credits": or_bal,
            "splitter_contract": c["splitter_contract"],
            "splitter_usdc_balance": splitter_usdc,
            "gateways": {
                "platega": self.gateways.platega.enabled,
                "crystalpay": self.gateways.crystalpay.enabled,
                "crystalpay_auto_payout": c["crystalpay_auto_payout"] and self.gateways.crystalpay.can_payout,
                "cryptobot": self.gateways.cryptobot.enabled,
                "cryptobot_auto_split": c["cryptobot_auto_split"] and self.gateways.cryptobot.enabled,
            },
            "wallets": {
                "api_reserve_set": bool(c["api_reserve_wallet"]),
                "owner_set": bool(c["owner_wallet"]),
            },
        }

    def format_treasury_html(self, snap: dict[str, Any]) -> str:
        c = self._cfg()
        s = snap["summary"]
        or_bal = snap.get("openrouter_credits")
        if or_bal:
            used_val = float(or_bal.get("used", or_bal.get("usage", 0.0)))
            low_warn = " ⚠️ <b>МАЛО ТОКЕНОВ!</b>" if or_bal["remaining"] < c["low_balance_usd"] else ""
            or_line = f"<b>${or_bal['remaining']:.2f}</b> (использовано ${used_val:.2f}){low_warn}"
        else:
            or_line = "<i>не удалось получить</i>"
        gw = snap["gateways"]
        active_gw = [
            name
            for flag, name in (
                (gw["platega"], "Platega СБП"),
                (gw["crystalpay"], "CrystalPay СБП"),
                (gw["cryptobot"], "@CryptoBot"),
            )
            if flag
        ]
        gw_str = ", ".join(active_gw) if active_gw else "только Telegram Stars"
        lines = [
            "💰 <b>NO ITMO v5 · Казначейство и авто-сплит</b>\n",
            f"• Подключённые шлюзы: <b>{gw_str}</b>",
            f"• Всего продаж в реестре: <b>{s['entries_count']}</b> на <b>${s['total_gross_usd']:.2f}</b>",
            f"• Резерв API (OpenRouter): <b>${s['api_total_usd']:.2f}</b> "
            f"(отправлено ${s['api_sent_usd']:.2f} · ждёт ${s['api_pending_usd']:.2f})",
            f"• Чистая прибыль тебе: <b>${s['owner_total_usd']:.2f}</b> "
            f"(отправлено ${s['owner_sent_usd']:.2f} · ждёт ${s['owner_pending_usd']:.2f})",
            f"• Баланс OpenRouter сейчас: {or_line}",
        ]
        if snap.get("splitter_contract"):
            sb = snap.get("splitter_usdc_balance")
            sb_str = f"<b>${sb:.2f} USDC</b>" if sb is not None else "—"
            lines.append(f"• Смарт-контракт <code>{snap['splitter_contract'][:10]}...</code>: {sb_str}")
        return "\n".join(lines)

    async def _notify_admin_sale(
        self,
        *,
        completed: dict[str, Any],
        provider: str,
        split: dict[str, float],
        actions: list[str],
        or_bal: dict[str, float] | None,
    ) -> None:
        c = self._cfg()
        admin_ids = get_admin_tg_ids(self.db)
        if not admin_ids or not c["bot_token"]:
            return
        plan = str(completed["plan"])
        plan_title = (PLANS.get(plan) or {}).get("title") or plan
        lines = [
            f"💵 <b>Новая продажа ({provider})</b>",
            f"• Тариф: <b>{plan_title}</b>",
            f"• Оплачено: <b>{completed['amount']:g} {completed['currency']}</b> (~${split['gross_usd']:.2f})",
            f"• Сплит ({split['api_share_pct']:g}% / {100 - split['api_share_pct']:g}%): "
            f"API-резерв <b>+${split['api_reserve_usd']:.2f}</b> · Тебе <b>+${split['owner_profit_usd']:.2f}</b>",
        ]
        if actions:
            lines.append("• Авто-сплит: " + "; ".join(actions))
        if or_bal is not None:
            warn = " ⚠️ МАЛО ТОКЕНОВ — ПОРА ПОПОЛНИТЬ!" if or_bal["remaining"] < c["low_balance_usd"] else ""
            lines.append(f"• OpenRouter остаток: <b>${or_bal['remaining']:.2f}</b>{warn}")

        tg_base = os.getenv("TELEGRAM_API_BASE", "https://api.telegram.org").strip().rstrip("/")
        reply_markup = (
            {
                "inline_keyboard": [
                    [{"text": "💳 Пополнить OpenRouter (Base USDC / Карта)", "url": "https://openrouter.ai/settings/credits"}]
                ]
            }
            if (or_bal is not None and or_bal["remaining"] < c["low_balance_usd"])
            else None
        )
        try:
            async with aiohttp.ClientSession() as session:
                for aid in admin_ids:
                    body: dict[str, Any] = {
                        "chat_id": aid,
                        "text": "\n".join(lines),
                        "parse_mode": "HTML",
                    }
                    if reply_markup is not None:
                        body["reply_markup"] = reply_markup
                    try:
                        await session.post(
                            f"{tg_base}/bot{c['bot_token']}/sendMessage",
                            json=body,
                            timeout=10,
                        )
                    except Exception as exc:  # noqa: BLE001
                        log.debug("Не удалось отправить отчёт админу %s: %s", aid, exc)
        except Exception as exc:  # noqa: BLE001
            log.debug("Не удалось отправить отчёт админу: %s", exc)
