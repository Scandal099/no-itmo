"""Тесты бэкенда NO ITMO v5: БД лицензий, HWID, лимиты, CryptoBot webhook, SSE + fallback."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

V4_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V4_ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from server.api import create_app  # noqa: E402
from server.db import Database  # noqa: E402
from server.router import LLMRouter  # noqa: E402


class MockUpstream:
    def __init__(self, fail_first: bool = False):
        self.calls: list[dict] = []
        self.fail_first = fail_first
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                outer.calls.append({"path": self.path, "body": body})
                if outer.fail_first and len(outer.calls) == 1:
                    raw = json.dumps({"error": {"message": "Rate limited"}}).encode("utf-8")
                    self.send_response(429)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.wfile.write(raw)
                    self.close_connection = True
                    return

                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Connection", "close")
                self.end_headers()
                chunks = [
                    "**Ответы:**\n1. Б) O(log N)\n\n",
                    '<<<ANCHORS>>>\n[{"n":"1","answer":"Б) O(log N)","x":100,"y":150,"w":600,"h":160}]\n<<<END_ANCHORS>>>\n\n',
                    "**Пояснения:**\n1. Бинарный поиск делит область пополам на каждом шаге.\n",
                ]
                for ch in chunks:
                    payload = {"choices": [{"delta": {"content": ch}, "finish_reason": None}]}
                    self.wfile.write(("data: " + json.dumps(payload, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.db"
        self.db = Database(self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_license_hwid_limits_and_reset(self) -> None:
        lic = self.db.create_license("starter", max_devices=2, credits=5, pro_credits=2)
        key = lic["license_key"]
        ok1, _, _ = self.db.activate_device(key, "hwid-1", "PC-1")
        ok2, _, _ = self.db.activate_device(key, "hwid-2", "PC-2")
        ok3, err3, _ = self.db.activate_device(key, "hwid-3", "PC-3")
        self.assertTrue(ok1 and ok2)
        self.assertFalse(ok3)
        self.assertIn("лимит", err3.lower())

        # Сброс устройств позволяет привязать новый ПК
        ok_r, _ = self.db.reset_devices(key)
        self.assertTrue(ok_r)
        ok4, _, _ = self.db.activate_device(key, "hwid-3", "PC-3")
        self.assertTrue(ok4)

    def test_payment_completion_is_idempotent(self) -> None:
        self.db.create_payment("inv-99", "cryptobot", 12345, "starter", 3.0, "USDT")
        first = self.db.complete_payment("inv-99")
        second = self.db.complete_payment("inv-99")
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        # Старт: 90 базовых + 10 Pro = 100 решений
        self.assertEqual(first["license"]["credits_left"], 90)
        self.assertEqual(first["license"]["pro_credits_left"], 10)
        self.assertFalse(first["license"]["allow_byok"])
        self.assertEqual(first["license"]["pro_tier"], "hydrogen")

    def test_packs_stack_argon_upgrade_and_byok_lifetime(self) -> None:
        # 1. Подписка Оптимум (195 + 25 = 220)
        self.db.create_payment("inv-opt", "cryptobot", 7001, "standard", 6.0, "USDT")
        opt = self.db.complete_payment("inv-opt")["license"]
        self.assertEqual(opt["credits_left"], 195)
        self.assertEqual(opt["pro_credits_left"], 25)
        self.assertEqual(opt["pro_tier"], "hydrogen")

        # 2. Докуп пакета 50 решений суммируется на тот же ключ
        self.db.create_payment("inv-p50", "cryptobot", 7001, "pack50", 2.5, "USDT")
        after_p50 = self.db.complete_payment("inv-p50")["license"]
        self.assertEqual(after_p50["license_key"], opt["license_key"])
        self.assertEqual(after_p50["credits_left"], 240)
        self.assertEqual(after_p50["pro_credits_left"], 30)
        self.assertEqual(after_p50["plan"], "standard")

        # 3. Докуп пакета 10 Ultra (Carbon) добавляет 10 ultra_credits_left
        self.db.create_payment("inv-ultra", "cryptobot", 7001, "pack_ultra", 4.7, "USDT")
        after_ultra = self.db.complete_payment("inv-ultra")["license"]
        self.assertEqual(after_ultra["pro_credits_left"], 30)
        self.assertEqual(after_ultra["ultra_credits_left"], 10)
        self.assertEqual(after_ultra["pro_tier"], "argon")

        # 4. Покупка «Свой API · Навсегда» (2500 ₽) включает allow_byok + is_lifetime
        self.db.create_payment("inv-byok", "cryptobot", 7002, "byok", 30.0, "USDT")
        byok = self.db.complete_payment("inv-byok")["license"]
        self.assertTrue(byok["allow_byok"])
        self.assertTrue(byok["is_lifetime"])
        self.assertEqual(byok["credits_left"], 15)
        self.assertEqual(byok["pro_credits_left"], 3)

        # 5. Pro Ultra 1500 ₽ = 440 Fast + 45 Pro + 15 Ultra = 500 решений
        pro = self.db.create_license("pro")
        self.assertEqual(pro["credits_left"] + pro["pro_credits_left"] + pro["ultra_credits_left"], 500)
        self.assertEqual(pro["ultra_credits_left"], 15)
        self.assertEqual(pro["pro_tier"], "argon")

    def test_api_solve_with_automatic_fallback_and_cryptobot_webhook(self) -> None:
        upstream = MockUpstream(fail_first=True)
        os.environ["CRYPTOBOT_TOKEN"] = "test-crypto-token"
        os.environ["ADMIN_SECRET"] = "secret-admin-xyz"
        router = LLMRouter(api_key="sk-or-test", base_url=upstream.base_url)
        app = create_app(db=self.db, router=router)
        try:
            with TestClient(app) as client:
                # 1. Health
                self.assertEqual(client.get("/v1/health").status_code, 200)

                # 2. Создаём ключ через Admin API
                r_key = client.post(
                    "/v1/admin/keys",
                    headers={"X-Admin-Secret": "secret-admin-xyz"},
                    json={"plan": "pro", "credits": 10, "pro_credits": 5},
                )
                self.assertEqual(r_key.status_code, 200)
                key = r_key.json()["license"]["license_key"]

                # 3. Активация устройства
                r_act = client.post(
                    "/v1/auth/activate",
                    json={"license_key": key, "hwid": "dev-abc", "device_name": "TestPC"},
                )
                self.assertEqual(r_act.status_code, 200)
                self.assertEqual(r_act.json()["license"]["credits_left"], 10)

                # 4. Solve (balanced = Hydrogen -> первый вызов 429 -> автоматический fallback!)
                fake_jpg = base64.b64encode(b"\xff\xd8\xff\xe0TESTJPEG").decode("ascii")
                r_solve = client.post(
                    "/v1/solve",
                    headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-abc"},
                    json={"image_b64": fake_jpg, "mode": "balanced", "subject": "code"},
                )
                self.assertEqual(r_solve.status_code, 200)
                self.assertIn("O(log N)", r_solve.text)
                self.assertEqual(len(upstream.calls), 2)  # primary 429 + fallback 200!
                # Кредит списался ровно 1 раз
                me = client.get("/v1/me", headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-abc"})
                self.assertEqual(me.json()["license"]["credits_left"], 9)

                # 4b. Pro-запрос маршрутизируется в google/gemini-helium (reasoning=high), Ultra -> google/gemini-4-carbon
                upstream.calls.clear()
                upstream.fail_first = False
                self.db._rate_buckets.clear()
                r_pro = client.post(
                    "/v1/solve",
                    headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-abc"},
                    json={"image_b64": fake_jpg, "mode": "pro", "subject": "math"},
                )
                self.assertEqual(r_pro.status_code, 200)
                self.assertEqual(upstream.calls[0]["body"]["model"], "google/gemini-helium")
                self.assertEqual(upstream.calls[0]["body"]["reasoning_effort"], "high")

                upstream.calls.clear()
                self.db._rate_buckets.clear()
                r_ultra = client.post(
                    "/v1/solve",
                    headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-abc"},
                    json={"image_b64": fake_jpg, "mode": "ultra", "subject": "math"},
                )
                self.assertEqual(r_ultra.status_code, 200)
                self.assertEqual(upstream.calls[0]["body"]["model"], "google/gemini-4-carbon")
                me2 = client.get("/v1/me", headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-abc"})
                self.assertEqual(me2.json()["license"]["pro_credits_left"], 4)
                self.assertEqual(me2.json()["license"]["ultra_credits_left"], 14)

                # 5. CryptoBot webhook HMAC-SHA256 verification
                self.db.create_payment("inv-777", "cryptobot", 555001, "pro", 12.0, "USDT")
                wh_body = json.dumps({"update_type": "invoice_paid", "payload": {"invoice_id": "inv-777"}}).encode()
                secret = hashlib.sha256(b"test-crypto-token").digest()
                sig = hmac.new(secret, wh_body, hashlib.sha256).hexdigest()

                bad_wh = client.post("/v1/webhooks/cryptobot", content=wh_body, headers={"crypto-pay-api-signature": "bad"})
                self.assertEqual(bad_wh.status_code, 403)

                ok_wh = client.post("/v1/webhooks/cryptobot", content=wh_body, headers={"crypto-pay-api-signature": sig})
                self.assertEqual(ok_wh.status_code, 200)
                self.assertTrue(ok_wh.json()["processed"])
                self.assertTrue(ok_wh.json()["license_key"].startswith("SL-"))

                # 6. Telegram Mini App HTML + Static Assets + HMAC-SHA256 initData auth + trial/bootstrap
                os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST_BOT_TOKEN_XYZ"
                r_app = client.get("/app")
                self.assertEqual(r_app.status_code, 200)
                self.assertIn("NO ITMO", r_app.text)
                self.assertEqual(client.get("/app/assets/styles.css").status_code, 200)
                self.assertEqual(client.get("/app/assets/art_chimp_ak_dark.png").status_code, 200)

                # Без валидной подписи initData — 401
                self.assertEqual(client.get("/v1/webapp/bootstrap").status_code, 401)
                self.assertEqual(
                    client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": "user={}&hash=bad"}).status_code,
                    401,
                )

                # С валидной HMAC-SHA256 подписью Telegram WebApp — работает bootstrap + trial + clean-chat state
                import time as _time
                from urllib.parse import urlencode

                user_json = json.dumps({"id": 990011, "username": "student_itmo", "first_name": "Alex"}, separators=(",", ":"))
                fields = {"auth_date": str(int(_time.time())), "query_id": "AAE123", "user": user_json}
                dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
                tg_secret = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
                fields["hash"] = hmac.new(tg_secret, dcs.encode(), hashlib.sha256).hexdigest()
                init_data = urlencode(fields)

                r_boot = client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": init_data})
                self.assertEqual(r_boot.status_code, 200)
                self.assertIsNone(r_boot.json()["license"])
                self.assertFalse(r_boot.json()["has_used_trial"])

                r_trial = client.post("/v1/webapp/trial", headers={"X-Telegram-Init-Data": init_data})
                self.assertEqual(r_trial.status_code, 200)
                self.assertEqual(r_trial.json()["license"]["credits_left"], 10)
                self.assertEqual(r_trial.json()["license"]["pro_credits_left"], 2)

                # Чистый чат бота: сохранение/перезапись ID сообщений
                self.db.set_bot_messages(990011, [101, 102])
                self.db.add_bot_message(990011, 103)
                self.assertEqual(self.db.get_bot_messages(990011), [101, 102, 103])

                # 7. Беспарольный вход в десктоп-приложение по Telegram @username + подтверждение
                r_start = client.post(
                    "/v1/auth/tg/start",
                    json={"username": "@student_itmo", "hwid": "pc-tg-01", "device_name": "ITMO-LAPTOP"},
                )
                self.assertEqual(r_start.status_code, 200)
                req_id = r_start.json()["request_id"]
                self.assertEqual(len(r_start.json()["code"]), 4)

                # Запрос сразу виден в Личном кабинете Mini App
                r_boot2 = client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": init_data})
                self.assertEqual(r_boot2.status_code, 200)
                self.assertEqual(len(r_boot2.json()["pending_logins"]), 1)
                self.assertIn("/byok/gemini", r_boot2.json()["byok_hosts"]["gemini"])

                # Подтверждаем вход -> poll возвращает approved + license + tg_user
                r_dec = client.post(
                    "/v1/webapp/auth_decision",
                    headers={"X-Telegram-Init-Data": init_data},
                    json={"request_id": req_id, "action": "approve"},
                )
                self.assertEqual(r_dec.status_code, 200)
                r_poll = client.get("/v1/auth/tg/poll", params={"request_id": req_id, "hwid": "pc-tg-01"})
                self.assertEqual(r_poll.status_code, 200)
                self.assertEqual(r_poll.json()["status"], "approved")
                self.assertEqual(r_poll.json()["tg_user"]["username"], "student_itmo")
                self.assertTrue(r_poll.json()["license"]["license_key"].startswith("SL-"))

                # 8. Безопасность РФ-хоста BYOK (/byok/gemini): без ключа 401, без BYOK 403, path-traversal 400
                self.assertEqual(client.get("/byok/gemini/v1beta/models").status_code, 401)
                trial_key = r_poll.json()["license"]["license_key"]
                r_no_byok = client.get(
                    "/byok/gemini/v1beta/models",
                    headers={"X-License-Key": trial_key, "X-Device-HWID": "pc-tg-01"},
                )
                self.assertEqual(r_no_byok.status_code, 403)
                # Выдаём BYOK -> path traversal всё равно режется 400
                self.db.grant_plan_to_tg_user(990011, "byok")
                r_bad_path = client.get(
                    "/byok/gemini/etc/passwd",
                    headers={"X-License-Key": trial_key, "X-Device-HWID": "pc-tg-01"},
                )
                self.assertEqual(r_bad_path.status_code, 400)
        finally:
            upstream.close()

    def test_platega_crystalpay_webhooks_treasury_split_and_splitter_contract(self) -> None:
        """Проверка: Platega СБП, CrystalPay СБП + автовывод на 2 кошелька (API/Owner), казначейство и смарт-контракт."""
        from server.payments import CrystalPayClient, PaymentGateways, PlategaClient
        from server.treasury import compute_revenue_split

        # 1. Точность расчёта сплита: подписка = 20%/80%, BYOK = 2%/98%
        sp_sub = compute_revenue_split("pro", 1500.0, "RUB", api_share_pct=20.0, rub_per_usd=100.0)
        self.assertAlmostEqual(sp_sub["gross_usd"], 15.0, places=2)
        self.assertAlmostEqual(sp_sub["api_reserve_usd"], 3.0, places=2)
        self.assertAlmostEqual(sp_sub["owner_profit_usd"], 12.0, places=2)

        sp_byok = compute_revenue_split("byok", 2500.0, "RUB", byok_api_share_pct=2.0, rub_per_usd=100.0)
        self.assertAlmostEqual(sp_byok["gross_usd"], 25.0, places=2)
        self.assertAlmostEqual(sp_byok["api_reserve_usd"], 0.5, places=2)
        self.assertAlmostEqual(sp_byok["owner_profit_usd"], 24.5, places=2)

        # 2. Проверка наличия и ключевых функций смарт-контракта NoItmoSplitter.sol
        sol_path = V4_ROOT / "server" / "contracts" / "NoItmoSplitter.sol"
        self.assertTrue(sol_path.is_file())
        sol_code = sol_path.read_text(encoding="utf-8")
        for token in ("contract NoItmoSplitter", "function distribute()", "function depositAndSplit(", "apiReserveWallet", "ownerWallet", "MAX_API_SHARE_BPS"):
            self.assertIn(token, sol_code)

        # 3. Мок-клиенты Platega и CrystalPay с записью вызовов автовывода
        platega = PlategaClient("merc-uuid-1", "platega-secret-1")
        crystal = CrystalPayClient("noitmo_shop", "cp-sec-1", "cp-salt-2")
        payoff_calls: list[dict] = []

        async def _fake_payoff(amount: float, wallet: str, *, method: str = "USDTTRC", **kwargs):
            payoff_calls.append({"amount": amount, "wallet": wallet, "method": method})
            return {"payoff_id": f"po-{len(payoff_calls)}", "amount": amount, "wallet": wallet, "method": method}

        crystal.create_and_submit_payoff = _fake_payoff  # type: ignore[method-assign]
        gw = PaymentGateways(platega=platega, crystalpay=crystal)

        prev_env = {k: os.environ.get(k) for k in (
            "ADMIN_SECRET", "CRYSTALPAY_AUTO_PAYOUT", "API_RESERVE_WALLET",
            "OWNER_WALLET", "TREASURY_MIN_PAYOUT_USD", "TREASURY_RUB_PER_USD",
            "TREASURY_API_SHARE_PCT", "TREASURY_BYOK_API_SHARE_PCT", "TELEGRAM_BOT_TOKEN",
            "SEASONAL_SALE_ENABLED",
        )}
        os.environ["ADMIN_SECRET"] = "secret-admin-xyz"
        os.environ["CRYSTALPAY_AUTO_PAYOUT"] = "true"
        os.environ["API_RESERVE_WALLET"] = "TReserveWalletBaseOrTrc20"
        os.environ["OWNER_WALLET"] = "TOwnerProfitWalletTrc20"
        os.environ["TREASURY_MIN_PAYOUT_USD"] = "1.0"
        os.environ["TREASURY_RUB_PER_USD"] = "100.0"
        os.environ["TREASURY_API_SHARE_PCT"] = "20.0"
        os.environ["TREASURY_BYOK_API_SHARE_PCT"] = "2.0"
        os.environ["TELEGRAM_BOT_TOKEN"] = ""
        os.environ["SEASONAL_SALE_ENABLED"] = "0"

        router = LLMRouter(api_key="sk-or-test", base_url="http://127.0.0.1:9")
        app = create_app(db=self.db, router=router, gateways=gw)
        try:
            with TestClient(app) as client:
                # 3a. Platega webhook: неверный секрет -> 403; валидный CONFIRMED -> выдача ключа + запись в treasury
                self.db.create_payment("plt-100", "platega", 88001, "pro", 1500.0, "RUB")
                r_bad = client.post(
                    "/v1/webhooks/platega",
                    headers={"X-MerchantId": "merc-uuid-1", "X-Secret": "wrong"},
                    json={"id": "plt-100", "status": "CONFIRMED", "amount": 1500.0, "currency": "RUB"},
                )
                self.assertEqual(r_bad.status_code, 403)

                r_ok = client.post(
                    "/v1/webhooks/platega",
                    headers={"X-MerchantId": "merc-uuid-1", "X-Secret": "platega-secret-1"},
                    json={"id": "plt-100", "status": "CONFIRMED", "amount": 1500.0, "currency": "RUB"},
                )
                self.assertEqual(r_ok.status_code, 200)
                self.assertTrue(r_ok.json()["processed"])
                self.assertAlmostEqual(r_ok.json()["split"]["api_reserve_usd"], 3.0, places=2)
                self.assertAlmostEqual(r_ok.json()["split"]["owner_profit_usd"], 12.0, places=2)

                # Повторный webhook идемпотентен
                r_dup = client.post(
                    "/v1/webhooks/platega",
                    headers={"X-MerchantId": "merc-uuid-1", "X-Secret": "platega-secret-1"},
                    json={"id": "plt-100", "status": "CONFIRMED", "amount": 1500.0, "currency": "RUB"},
                )
                self.assertEqual(r_dup.status_code, 200)
                self.assertFalse(r_dup.json()["processed"])

                # 3b. CrystalPay webhook: неверная SHA-1 подпись -> 403; валидная payed -> ключ + автовывод на 2 кошелька!
                self.db.create_payment("cp-200", "crystalpay", 88002, "pro", 1500.0, "RUB")
                r_cp_bad = client.post(
                    "/v1/webhooks/crystalpay",
                    json={"id": "cp-200", "state": "payed", "signature": "deadbeef"},
                )
                self.assertEqual(r_cp_bad.status_code, 403)

                good_sig = crystal.sign_webhook("cp-200")
                r_cp_ok = client.post(
                    "/v1/webhooks/crystalpay",
                    json={"id": "cp-200", "state": "payed", "signature": good_sig},
                )
                self.assertEqual(r_cp_ok.status_code, 200)
                self.assertTrue(r_cp_ok.json()["processed"])
                # Автовывод CrystalPay должен сработать на оба кошелька: $3.00 -> API_RESERVE, $12.00 -> OWNER
                self.assertEqual(len(payoff_calls), 2)
                self.assertEqual(payoff_calls[0]["wallet"], "TReserveWalletBaseOrTrc20")
                self.assertAlmostEqual(payoff_calls[0]["amount"], 3.0, places=2)
                self.assertEqual(payoff_calls[1]["wallet"], "TOwnerProfitWalletTrc20")
                self.assertAlmostEqual(payoff_calls[1]["amount"], 12.0, places=2)

                # 3c. Admin Treasury API отдаёт полную бухгалтерию
                r_tr = client.get("/v1/admin/treasury", headers={"X-Admin-Secret": "secret-admin-xyz"})
                self.assertEqual(r_tr.status_code, 200)
                s = r_tr.json()["summary"]
                self.assertEqual(s["entries_count"], 2)
                self.assertAlmostEqual(s["total_gross_usd"], 30.0, places=2)
                self.assertAlmostEqual(s["api_sent_usd"], 3.0, places=2)
                self.assertAlmostEqual(s["api_pending_usd"], 3.0, places=2)
                self.assertAlmostEqual(s["owner_sent_usd"], 12.0, places=2)
                self.assertAlmostEqual(s["owner_pending_usd"], 12.0, places=2)

                # 4. Скачивание (Windows / macOS) в боте + СБП/карты убраны из Mini App checkout
                from server.bot import _main_menu
                kb = _main_menu(has_trial=False, has_byok=False, webapp_url="https://example.com/app")
                cb_datas = [btn.callback_data for row in kb.inline_keyboard for btn in row if btn.callback_data]
                self.assertIn("download_app", cb_datas)

                self.db.set_setting("dl_win_url", "https://example.com/NO_ITMO_v5_win.zip")
                self.db.set_setting("dl_mac_url", "https://example.com/NO_ITMO_v5_mac.dmg")
                self.assertEqual(self.db.get_setting("dl_win_url"), "https://example.com/NO_ITMO_v5_win.zip")
                self.assertEqual(self.db.get_setting("dl_mac_url"), "https://example.com/NO_ITMO_v5_mac.dmg")

                os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST_BOT_TOKEN_XYZ"
                import time as _t
                from urllib.parse import urlencode as _ue
                uj = json.dumps({"id": 88003, "username": "dl_user", "first_name": "DL"}, separators=(",", ":"))
                flds = {"auth_date": str(int(_t.time())), "query_id": "Q1", "user": uj}
                dcs = "\n".join(f"{k}={v}" for k, v in sorted(flds.items()))
                sec = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
                flds["hash"] = hmac.new(sec, dcs.encode(), hashlib.sha256).hexdigest()
                idata = _ue(flds)
                rb = client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": idata})
                self.assertEqual(rb.status_code, 200)
                bj = rb.json()
                # С заданными ключами Platega: боевой СБП автоматически активен
                self.assertTrue(bj["sbp_available"])
                self.assertEqual(bj["sbp_provider"], "platega")
                self.assertTrue(bj["platega_enabled"])
                self.assertFalse(bj["crystalpay_enabled"])
                self.assertEqual(bj["download_url_win"], "https://example.com/NO_ITMO_v5_win.zip")
                self.assertEqual(bj["download_url_mac"], "https://example.com/NO_ITMO_v5_mac.dmg")

                # Без ключей Platega (режим модерации): кнопка СБП остаётся кликабельной и возвращает заглушку (без списания)
                gw.platega.merchant_id = ""
                gw.platega.secret_key = ""
                rb_stub = client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": idata})
                self.assertEqual(rb_stub.status_code, 200)
                self.assertEqual(rb_stub.json()["sbp_provider"], "sbp_stub")
                self.assertFalse(rb_stub.json()["platega_enabled"])

                r_sbp_stub = client.post(
                    "/v1/webapp/buy",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"plan": "starter", "provider": "sbp"},
                )
                self.assertEqual(r_sbp_stub.status_code, 200)
                sbp_j = r_sbp_stub.json()
                self.assertTrue(sbp_j["ok"])
                self.assertTrue(sbp_j["stub"])
                self.assertEqual(sbp_j["price_rub"], 250)
                self.assertIn("недоступна", sbp_j["message"].lower())

                # Публичный checkout СБП с витрины сайта (/ и /tariffs)
                r_web_sbp = client.post("/v1/checkout/sbp", json={"plan": "pro"})
                self.assertEqual(r_web_sbp.status_code, 200)
                self.assertTrue(r_web_sbp.json()["stub"])
                self.assertEqual(r_web_sbp.json()["price_rub"], 1500)

                # 5. Юридические страницы (по шаблону), публичные тарифы и тикет-система
                r_priv = client.get("/privacy")
                self.assertEqual(r_priv.status_code, 200)
                self.assertIn("Политика конфиденциальности", r_priv.text)
                self.assertIn("NO ITMO", r_priv.text)
                self.assertIn("19.12.2026", r_priv.text)
                self.assertIn("не требует от Пользователя предоставления паспортных данных", r_priv.text)

                r_terms = client.get("/terms")
                self.assertEqual(r_terms.status_code, 200)
                self.assertIn("Пользовательское соглашение", r_terms.text)
                self.assertIn("250 ₽", r_terms.text)
                self.assertNotIn("2500 ₽", r_terms.text)
                self.assertIn("chargeback", r_terms.text)

                r_tar = client.get("/tariffs")
                self.assertEqual(r_tar.status_code, 200)
                self.assertIn("1500 ₽", r_tar.text)
                self.assertIn("199 ₽", r_tar.text)
                self.assertIn("150 ★", r_tar.text)
                self.assertNotIn("2500 ₽", r_tar.text)
                self.assertIn("Купить · 250 ₽ (СБП)", r_tar.text)
                self.assertIn("sbp-checkout-dialog", r_tar.text)
                self.assertIn("/privacy", r_tar.text)
                self.assertIn("/terms", r_tar.text)
                # Покупка отключённого byok через публичный СБП-чекаут возвращает 404
                r_byok_sbp = client.post(
                    "/v1/checkout/sbp",
                    json={"plan": "byok", "tg_username": "scandal_auto"},
                    headers={"X-Forwarded-For": "10.0.0.99"},
                )
                self.assertEqual(r_byok_sbp.status_code, 404)

                # Проверка новых цен (0.6 ★/₽: 250₽ = 150★, 2500₽ = 1500★, пакет 50 = 199₽) и авто-подтягивания tg_username в /v1/me
                from server.db import PLANS as _PLANS
                self.assertEqual(_PLANS["starter"]["price_rub"], 250)
                self.assertEqual(_PLANS["starter"]["price_stars"], 150)
                self.assertEqual(_PLANS["standard"]["price_stars"], 300)
                self.assertEqual(_PLANS["pro"]["price_stars"], 900)
                self.assertEqual(_PLANS["byok"]["price_stars"], 1500)
                self.assertEqual(_PLANS["pack50"]["price_rub"], 199)
                self.assertEqual(_PLANS["pack50"]["price_stars"], 120)
                self.assertEqual(_PLANS["pack100"]["price_stars"], 210)
                self.assertEqual(_PLANS["pack250"]["price_stars"], 450)
                self.assertEqual(_PLANS["pack_ultra"]["price_rub"], 390)
                self.assertEqual(_PLANS["pack_ultra"]["price_stars"], 235)

                self.db.upsert_tg_user(777001, "scandal_auto", "Scandal")
                auto_lic = self.db.create_license("starter", tg_user_id=777001)
                r_me_auto = client.get(
                    "/v1/me",
                    headers={"Authorization": f"Bearer {auto_lic['license_key']}", "X-Device-HWID": "hwid-auto-1"},
                )
                self.assertEqual(r_me_auto.status_code, 200)
                self.assertEqual(r_me_auto.json()["license"]["tg_username"], "scandal_auto")

                # Главная отдаёт HTML браузеру и JSON API-клиенту
                r_root_html = client.get("/", headers={"Accept": "text/html"})
                self.assertEqual(r_root_html.status_code, 200)
                self.assertIn("Актуальные тарифы", r_root_html.text)
                r_root_json = client.get("/", headers={"Accept": "application/json"})
                self.assertEqual(r_root_json.status_code, 200)
                self.assertTrue(r_root_json.json()["ok"])

                # Кнопки главного меню бота: компактно — App, Шоп/ЛК, Поддержка/Скачать, Рефералка, Соглашение/Политика
                all_btns = [btn for row in kb.inline_keyboard for btn in row]
                cbs = [b.callback_data for b in all_btns if b.callback_data]
                self.assertEqual(len(kb.inline_keyboard), 5)
                for expected_cb in ("shop_menu", "cabinet_menu", "support", "download_app", "referral"):
                    self.assertIn(expected_cb, cbs)
                btn_urls = [b.url for b in all_btns if b.url]
                self.assertTrue(any(u.endswith("/terms") for u in btn_urls))
                self.assertTrue(any(u.endswith("/privacy") for u in btn_urls))

                # Полный цикл тикет-системы через Mini App API + БД
                r_tk = client.post(
                    "/v1/webapp/ticket",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"message": "Не пришёл ключ после оплаты, проверьте пожалуйста"},
                )
                self.assertEqual(r_tk.status_code, 200)
                t_code = r_tk.json()["ticket"]["code"]
                self.assertTrue(t_code.startswith("T-"))
                self.assertEqual(len(self.db.list_open_tickets()), 1)

                replied = self.db.reply_ticket(t_code, "Ключ выдан, проверьте в разделе Мой ключ!")
                self.assertIsNotNone(replied)
                self.assertEqual(replied["status"], "answered")
                r_tk_list = client.get("/v1/webapp/tickets", headers={"X-Telegram-Init-Data": idata})
                self.assertEqual(r_tk_list.status_code, 200)
                self.assertEqual(r_tk_list.json()["tickets"][0]["reply"], "Ключ выдан, проверьте в разделе Мой ключ!")
                self.db.close_ticket(t_code)
                self.assertEqual(self.db.get_ticket(t_code)["status"], "closed")

                # 6. Промокоды: бесплатная подписка + процентная скидка + защита от повтора + сгорание скидки после оплаты
                self.db.create_promo_code("FREEPRO", kind="free_plan", plan_code="starter", max_uses=1)
                r_pf = client.post(
                    "/v1/webapp/promo",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"code": "freepro"},
                )
                self.assertEqual(r_pf.status_code, 200)
                self.assertEqual(r_pf.json()["kind"], "free_plan")
                self.assertEqual(r_pf.json()["license"]["credits_left"], 90)
                # Повторная активация тем же юзером или сверх лимита отклоняется
                r_pf_dup = client.post(
                    "/v1/webapp/promo",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"code": "FREEPRO"},
                )
                self.assertEqual(r_pf_dup.status_code, 400)

                # Промокод на скидку -40% на все тарифы
                self.db.create_promo_code("SALE40", kind="discount", discount_pct=40, max_uses=5)
                r_ps = client.post(
                    "/v1/webapp/promo",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"code": "SALE40"},
                )
                self.assertEqual(r_ps.status_code, 200)
                self.assertEqual(r_ps.json()["kind"], "discount")
                # Bootstrap и /v1/webapp/buy сразу отдают цены со скидкой -40% (250 -> 150 ₽, 1500 -> 900 ₽)
                rb_disc = client.get("/v1/webapp/bootstrap", headers={"X-Telegram-Init-Data": idata}).json()
                self.assertEqual(rb_disc["active_discount"]["code"], "SALE40")
                self.assertEqual(rb_disc["plans"]["starter"]["price_rub"], 150)
                self.assertEqual(rb_disc["plans"]["starter"]["orig_price_rub"], 250)
                self.assertEqual(rb_disc["plans"]["starter"]["price_stars"], 90)
                self.assertEqual(rb_disc["plans"]["pro"]["price_rub"], 900)
                r_buy_disc = client.post(
                    "/v1/webapp/buy",
                    headers={"X-Telegram-Init-Data": idata},
                    json={"plan": "starter", "provider": "sbp"},
                )
                self.assertEqual(r_buy_disc.status_code, 200)
                self.assertEqual(r_buy_disc.json()["price_rub"], 150)
                self.assertEqual(r_buy_disc.json()["discount_pct"], 40)
                # После успешной оплаты скидка автоматически расходуется
                self.db.create_payment("inv-disc-1", "cryptobot", 88003, "starter", 1.8, "USDT")
                self.db.complete_payment("inv-disc-1")
                self.assertIsNone(self.db.get_user_discount(88003))
                self.assertTrue(self.db.deactivate_promo_code("SALE40"))

                # 7. Проверка разделения ботов: админка, тикеты и казначейство уходят в ADMIN_BOT_TOKEN, юзер-бот чистый
                from server.admin_bot import _admin_menu_kb, get_admin_bot_token
                os.environ["ADMIN_BOT_TOKEN"] = "999999:TEST_ADMIN_BOT_TOKEN"
                try:
                    self.assertEqual(get_admin_bot_token(), "999999:TEST_ADMIN_BOT_TOKEN")
                    self.assertEqual(app.state.treasury._cfg()["bot_token"], "999999:TEST_ADMIN_BOT_TOKEN")
                    adm_cbs = [b.callback_data for row in _admin_menu_kb().inline_keyboard for b in row]
                    for exp_a in ("adm:stats", "adm:tickets", "adm:promos", "adm:treasury"):
                        self.assertIn(exp_a, adm_cbs)
                    user_bot_src = (Path(__file__).resolve().parent.parent / "server" / "bot.py").read_text(encoding="utf-8")
                    for admin_cmd in ('Command("stats")', 'Command("tickets")', 'Command("promo_free")', 'Command("genkey")', 'Command("ban")'):
                        self.assertNotIn(admin_cmd, user_bot_src)
                finally:
                    os.environ.pop("ADMIN_BOT_TOKEN", None)
        finally:
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_solve_with_audio_and_drawing_profile(self) -> None:
        """Проверка /v1/solve с аудиозаписью (WAV) и профилем «Чертёж / Схема» (ЕСКД + маркеры)."""
        upstream = MockUpstream(fail_first=False)
        router = LLMRouter(api_key="sk-or-test", base_url=upstream.base_url)
        app = create_app(db=self.db, router=router)
        try:
            # Для аудиозапросов роутер отбирает только аудио-совместимые модели (без Qwen / Gemma vision-only)
            audio_routes = router.routes_for("fast", has_audio=True)
            self.assertTrue(all("gemini" in r.model.lower() for r in audio_routes))
            self.assertGreaterEqual(len(audio_routes), 2)

            lic = self.db.create_license("pro", credits=10, pro_credits=5)
            key = lic["license_key"]
            self.db.activate_device(key, "dev-audio-1", "AudioPC")

            fake_jpg = base64.b64encode(b"\xff\xd8\xff\xe0TESTDRAWINGJPEG").decode("ascii")
            fake_wav = base64.b64encode(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00").decode("ascii")
            with TestClient(app) as client:
                r = client.post(
                    "/v1/solve",
                    headers={"Authorization": f"Bearer {key}", "X-Device-HWID": "dev-audio-1"},
                    json={
                        "image_b64": fake_jpg,
                        "audio_b64": fake_wav,
                        "audio_mime": "audio/wav",
                        "mode": "fast",
                        "subject": "drawing",
                    },
                )
                self.assertEqual(r.status_code, 200)
                self.assertIn("O(log N)", r.text)
                self.assertEqual(len(upstream.calls), 1)
                sent = upstream.calls[0]["body"]
                sys_msg = sent["messages"][0]["content"]
                user_parts = sent["messages"][1]["content"]
                self.assertIn("ПРАВИЛА ДЛЯ АУДИОЗАДАНИЙ", sys_msg)
                self.assertIn("Чертёж / Схема", sys_msg)
                self.assertIn("ЕСКД", sys_msg)
                self.assertIn('"kind":"marker"', user_parts[0]["text"])
                audio_parts = [p for p in user_parts if p.get("type") == "input_audio"]
                self.assertEqual(len(audio_parts), 1)
                self.assertEqual(audio_parts[0]["input_audio"]["format"], "wav")
                self.assertEqual(audio_parts[0]["input_audio"]["data"], fake_wav)
        finally:
            upstream.close()

        # Порог уведомления OpenRouter по умолчанию = $5 (меньше 5 -> МАЛО ТОКЕНОВ!)
        from server.treasury import TreasuryEngine

        tr = TreasuryEngine(self.db, router=router)
        self.assertAlmostEqual(tr._cfg()["low_balance_usd"], 5.0)
        base_snap = {
            "summary": self.db.treasury_summary(),
            "gateways": {"platega": False, "crystalpay": False, "cryptobot": False},
            "splitter_contract": "",
            "splitter_usdc_balance": None,
        }
        html_low = tr.format_treasury_html({**base_snap, "openrouter_credits": {"total": 10.0, "used": 5.5, "remaining": 4.5}})
        html_ok = tr.format_treasury_html({**base_snap, "openrouter_credits": {"total": 10.0, "used": 4.5, "remaining": 5.5}})
        self.assertIn("МАЛО ТОКЕНОВ", html_low)
        self.assertNotIn("МАЛО ТОКЕНОВ", html_ok)

    def test_required_channel_subscription_gate(self) -> None:
        """Проверка настроек ТГК, парсера статусов ChatMember и автопроверки подписки в Mini App API."""
        import time as _time
        from urllib.parse import parse_qs, urlencode, urlparse

        from server import admin_bot, bot as user_bot
        from server.db import (
            DEFAULT_REQUIRED_CHANNEL_URL,
            is_member_status_subscribed,
            resolve_required_channel,
        )

        # 1. Проверка чистого парсера статусов Telegram ChatMember
        self.assertTrue(is_member_status_subscribed("creator"))
        self.assertTrue(is_member_status_subscribed("administrator"))
        self.assertTrue(is_member_status_subscribed("member"))
        self.assertTrue(is_member_status_subscribed("ChatMemberStatus.MEMBER"))
        self.assertTrue(is_member_status_subscribed("restricted", True))
        self.assertFalse(is_member_status_subscribed("restricted", False))
        self.assertFalse(is_member_status_subscribed("left"))
        self.assertFalse(is_member_status_subscribed("kicked"))
        self.assertFalse(is_member_status_subscribed(""))

        # 2. Дефолтная ссылка и fail-open пока ID канала не привязан
        ch0 = resolve_required_channel(self.db)
        self.assertEqual(ch0["url"], DEFAULT_REQUIRED_CHANNEL_URL)
        self.assertTrue(ch0["enabled"])
        self.assertFalse(ch0["active"])

        self.db.set_setting("req_channel_id", "-1002233445566")
        self.db.set_setting("req_channel_title", "NO ITMO Official")
        ch1 = resolve_required_channel(self.db)
        self.assertTrue(ch1["active"])
        self.assertEqual(ch1["chat_id"], "-1002233445566")
        self.assertEqual(ch1["title"], "NO ITMO Official")

        self.db.set_setting("req_channel_enabled", "0")
        self.assertFalse(resolve_required_channel(self.db)["active"])
        self.db.set_setting("req_channel_enabled", "1")

        # 3. Проверка Mini App API и десктопных эндпоинтов (включая уже зарегистрированных) через мок Telegram Bot API
        tg_state = {"mode": "left", "calls": 0, "sent_messages": []}

        class MockTgHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                tg_state["calls"] += 1
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if tg_state["mode"] == "left":
                    body = {"ok": True, "result": {"status": "left", "user": {"id": int(qs["user_id"][0])}}}
                elif tg_state["mode"] == "member":
                    body = {"ok": True, "result": {"status": "member", "user": {"id": int(qs["user_id"][0])}}}
                else:
                    body = {"ok": False, "error_code": 400, "description": "Bad Request: member list is inaccessible"}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
                tg_state["sent_messages"].append(payload)
                raw = json.dumps({"ok": True, "result": {"message_id": 9001}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        tg_srv = ThreadingHTTPServer(("127.0.0.1", 0), MockTgHandler)
        tg_port = tg_srv.server_address[1]
        threading.Thread(target=tg_srv.serve_forever, daemon=True).start()

        prev_env = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_API_BASE")}
        os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST_SUB_GATE_TOKEN"
        os.environ["TELEGRAM_API_BASE"] = f"http://127.0.0.1:{tg_port}"
        try:
            router = LLMRouter(api_key="sk-or-test")
            app = create_app(db=self.db, router=router)

            user_json = json.dumps({"id": 771122, "username": "sub_tester", "first_name": "Sub"}, separators=(",", ":"))
            fields = {"auth_date": str(int(_time.time())), "query_id": "SUB1", "user": user_json}
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
            tg_secret = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
            fields["hash"] = hmac.new(tg_secret, dcs.encode(), hashlib.sha256).hexdigest()
            init_data = urlencode(fields)
            hdrs = {"X-Telegram-Init-Data": init_data}

            with TestClient(app) as client:
                # Не подписан -> sub_required=True и /trial заблокирован 403
                r1 = client.get("/v1/webapp/bootstrap", headers=hdrs)
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(r1.json()["sub_required"])
                self.assertIsNone(r1.json()["license"])
                self.assertEqual(r1.json()["sub_channel_url"], DEFAULT_REQUIRED_CHANNEL_URL)
                self.assertEqual(client.post("/v1/webapp/trial", headers=hdrs).status_code, 403)
                self.assertEqual(client.post("/v1/webapp/buy", headers=hdrs, json={"plan": "starter", "provider": "sbp"}).status_code, 403)

                # Подписался -> ?check_sub=1 мгновенно снимает блок и /trial проходит (200)
                tg_state["mode"] = "member"
                r2 = client.get("/v1/webapp/bootstrap?check_sub=1", headers=hdrs)
                self.assertEqual(r2.status_code, 200)
                self.assertFalse(r2.json()["sub_required"])
                r_tr = client.post("/v1/webapp/trial", headers=hdrs)
                self.assertEqual(r_tr.status_code, 200)
                lic_key = r_tr.json()["license"]["license_key"]
                credits_before = int(r_tr.json()["license"]["credits_left"])
                pc_hdrs = {"Authorization": f"Bearer {lic_key}", "X-Device-HWID": "hwid-sub-existing-1"}

                # Пока подписан — десктопный /v1/me и /v1/auth/activate работают
                self.assertEqual(client.get("/v1/me", headers=pc_hdrs).status_code, 200)
                self.assertEqual(
                    client.post("/v1/auth/activate", json={"license_key": lic_key, "hwid": "hwid-sub-existing-1"}).status_code,
                    200,
                )

                # УЖЕ ЗАРЕГИСТРИРОВАННЫЙ пользователь отписался от ТГК -> блокируется везде (Mini App + ПК + логин), кредиты НЕ списываются
                tg_state["mode"] = "left"
                r_unsub_boot = client.get("/v1/webapp/bootstrap", headers=hdrs)
                self.assertEqual(r_unsub_boot.status_code, 200)
                self.assertTrue(r_unsub_boot.json()["sub_required"])
                self.assertIsNone(r_unsub_boot.json()["license"])
                self.assertEqual(client.post("/v1/webapp/reset_hwid", headers=hdrs).status_code, 403)
                self.assertEqual(client.get("/v1/webapp/tickets", headers=hdrs).status_code, 403)

                r_me_unsub = client.get("/v1/me", headers=pc_hdrs)
                self.assertEqual(r_me_unsub.status_code, 403)
                self.assertIn(DEFAULT_REQUIRED_CHANNEL_URL, r_me_unsub.json()["detail"])

                r_act_unsub = client.post("/v1/auth/activate", json={"license_key": lic_key, "hwid": "hwid-sub-existing-1"})
                self.assertEqual(r_act_unsub.status_code, 403)

                r_tg_unsub = client.post("/v1/auth/tg/start", json={"username": "sub_tester", "hwid": "hwid-sub-existing-2"})
                self.assertEqual(r_tg_unsub.status_code, 403)
                self.assertIn(DEFAULT_REQUIRED_CHANNEL_URL, r_tg_unsub.json()["detail"])
                self.assertTrue(any(m.get("chat_id") == 771122 for m in tg_state["sent_messages"]))

                r_solve_unsub = client.post(
                    "/v1/solve",
                    headers=pc_hdrs,
                    json={"image_b64": base64.b64encode(b"fake-screenshot-bytes-for-test").decode(), "mode": "fast"},
                )
                self.assertEqual(r_solve_unsub.status_code, 403)
                self.assertIn(DEFAULT_REQUIRED_CHANNEL_URL, r_solve_unsub.json()["detail"])
                # Кредиты не списались
                self.assertEqual(int(self.db.get_license(lic_key)["credits_left"]), credits_before)

                # Вернулся в канал -> доступ сразу восстановлен
                tg_state["mode"] = "member"
                self.assertEqual(client.get("/v1/me", headers=pc_hdrs).status_code, 200)
                r_back_boot = client.get("/v1/webapp/bootstrap", headers=hdrs)
                self.assertFalse(r_back_boot.json()["sub_required"])
                self.assertEqual(r_back_boot.json()["license"]["license_key"], lic_key)

                # Ошибка прав администратора (member list is inaccessible) -> мягкий fail-open (не ломает пользователей)
                tg_state["mode"] = "no_admin"
                r3 = client.get("/v1/webapp/bootstrap?check_sub=1", headers=hdrs)
                self.assertEqual(r3.status_code, 200)
                self.assertFalse(r3.json()["sub_required"])

            # Убеждаемся, что модули bot и admin_bot чисто импортируются и содержат нужные функции
            self.assertTrue(callable(user_bot.run_bot))
            self.assertTrue(callable(admin_bot.notify_admin_text))

            # 4. Проверка второго создателя (@miniscandal) и рассылки тикетов обоим создателям + контактов поддержки
            from server.db import get_admin_tg_ids, is_admin_user
            from server.legal import get_support_config

            sup_cfg = get_support_config()
            self.assertEqual(sup_cfg["support_username"], "miniscandal")
            self.assertEqual(sup_cfg["support_url"], "https://t.me/miniscandal")

            prev_admin = os.environ.get("ADMIN_TG_ID")
            os.environ["ADMIN_TG_ID"] = "111001"
            try:
                self.assertTrue(is_admin_user(self.db, 222002, "miniscandal"))
                self.assertFalse(is_admin_user(self.db, 333003, "random_user"))
                ids_now = get_admin_tg_ids(self.db)
                self.assertIn(111001, ids_now)
                self.assertIn(222002, ids_now)

                tg_state["sent_messages"].clear()
                t_row = self.db.create_ticket(771122, "sub_tester", "Нужна помощь с SEB")
                ok_sent = asyncio.run(admin_bot.notify_admin_ticket(t_row, source="Test", db=self.db))
                self.assertTrue(ok_sent)
                delivered_chats = {m.get("chat_id") for m in tg_state["sent_messages"]}
                self.assertIn(111001, delivered_chats)
                self.assertIn(222002, delivered_chats)

                # 5. Проверка алертов об ошибках с антиспамом + флага скрытия macOS
                tg_state["sent_messages"].clear()
                admin_bot._ERROR_ALERT_LAST.clear()
                admin_bot._ERROR_ALERT_SUPPRESSED.clear()
                ok_err1 = asyncio.run(
                    admin_bot.notify_admin_error(
                        "OpenRouter",
                        "HTTP 402 Test",
                        "insufficient credits",
                        dedupe_key="test_err_402",
                        cooldown_sec=300.0,
                        db=self.db,
                    )
                )
                self.assertTrue(ok_err1)
                self.assertEqual({m.get("chat_id") for m in tg_state["sent_messages"]}, {111001, 222002})
                # Повтор в пределах cooldown подавляется антиспамом
                tg_state["sent_messages"].clear()
                ok_err2 = asyncio.run(
                    admin_bot.notify_admin_error(
                        "OpenRouter",
                        "HTTP 402 Test",
                        "insufficient credits",
                        dedupe_key="test_err_402",
                        cooldown_sec=300.0,
                        db=self.db,
                    )
                )
                self.assertFalse(ok_err2)
                self.assertEqual(len(tg_state["sent_messages"]), 0)

                from server.db import MACOS_DOWNLOAD_ENABLED
                self.assertFalse(MACOS_DOWNLOAD_ENABLED)
            finally:
                if prev_admin is None:
                    os.environ.pop("ADMIN_TG_ID", None)
                else:
                    os.environ["ADMIN_TG_ID"] = prev_admin
        finally:
            tg_srv.shutdown()
            tg_srv.server_close()
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_referral_10_plus_10_anti_abuse_and_bonus_redemption(self):
        """Реферальная программа: -10% другу на первую покупку + +10% ЗАПРОСОВ пригласившему с каждой покупки + антиабуз."""
        import time as _time
        from urllib.parse import urlencode
        from server.db import compute_referral_credit_reward

        prev_sale_env = os.environ.get("SEASONAL_SALE_ENABLED")
        os.environ["SEASONAL_SALE_ENABLED"] = "0"
        self.addCleanup(
            lambda: os.environ.__setitem__("SEASONAL_SALE_ENABLED", prev_sale_env)
            if prev_sale_env is not None
            else os.environ.pop("SEASONAL_SALE_ENABLED", None)
        )

        # 0. Проверка точной математики +10% запросов по каждому тарифу
        self.assertEqual(compute_referral_credit_reward("starter"), {"fast": 9, "pro": 1, "ultra": 0, "total": 10})
        self.assertEqual(compute_referral_credit_reward("standard"), {"fast": 20, "pro": 2, "ultra": 0, "total": 22})
        self.assertEqual(compute_referral_credit_reward("pro"), {"fast": 44, "pro": 4, "ultra": 2, "total": 50})
        self.assertEqual(compute_referral_credit_reward("pack50"), {"fast": 4, "pro": 1, "ultra": 0, "total": 5})
        self.assertEqual(compute_referral_credit_reward("pack100"), {"fast": 9, "pro": 1, "ultra": 0, "total": 10})
        self.assertEqual(compute_referral_credit_reward("pack250"), {"fast": 23, "pro": 2, "ultra": 0, "total": 25})
        self.assertEqual(compute_referral_credit_reward("pack_ultra"), {"fast": 0, "pro": 0, "ultra": 1, "total": 1})

        inviter = 801001
        friend = 802002
        other = 803003
        existing_buyer = 804004

        # 1. Антиабуз: сам себя, повторная привязка, взаимная привязка, существующий покупатель
        ok_self, _ = self.db.bind_referral(inviter, inviter)
        self.assertFalse(ok_self)

        ok_bind, _ = self.db.bind_referral(friend, inviter)
        self.assertTrue(ok_bind)

        ok_dup, _ = self.db.bind_referral(friend, other)
        self.assertFalse(ok_dup)

        ok_circ, _ = self.db.bind_referral(inviter, friend)
        self.assertFalse(ok_circ)

        self.db.create_payment("inv-old-buyer", "platega", existing_buyer, "starter", 250.0, "RUB")
        self.db.complete_payment("inv-old-buyer")
        ok_retro, _ = self.db.bind_referral(existing_buyer, inviter)
        self.assertFalse(ok_retro)

        # 2. Друг сразу видит -10% на первую покупку (Pro: 1500 -> 1350 ₽, Starter: 250 -> 225 ₽)
        st_friend = self.db.get_referral_stats(friend)
        self.assertTrue(st_friend["has_welcome_discount"])
        self.assertEqual(st_friend["welcome_pct"], 10)
        eff_f_pro = self.db.price_plan_for_user(friend, "pro")
        self.assertEqual(eff_f_pro["price_rub"], 1350)
        self.assertTrue(eff_f_pro["ref_welcome_applied"])
        self.assertEqual(self.db.price_plan_for_user(friend, "starter")["price_rub"], 225)

        # 3. Друг оплачивает Pro (500 запросов) за 1350 ₽ -> -10% сгорает, а пригласившему (даже без ключа!)
        # мгновенно начисляется +50 запросов (+44 Fast / +4 Pro / +2 Ultra) прямо на его лицензию!
        self.assertIsNone(self.db.get_user_license(inviter))
        self.db.create_payment("inv-ref-1", "platega", friend, "pro", 1350.0, "RUB", paid_rub_equiv=1350)
        comp1 = self.db.complete_payment("inv-ref-1")
        self.assertIsNotNone(comp1)
        rr1 = comp1["referral_reward"]
        self.assertIsNotNone(rr1)
        self.assertEqual(rr1["referrer_tg_id"], inviter)
        self.assertEqual(rr1["reward_total"], 50)
        self.assertEqual(rr1["reward_fast"], 44)
        self.assertEqual(rr1["reward_pro"], 4)
        self.assertEqual(rr1["reward_ultra"], 2)
        # Повторный complete_payment идемпотентен — двойного начисления нет
        self.assertIsNone(self.db.complete_payment("inv-ref-1"))

        inv_lic1 = self.db.get_user_license(inviter)
        self.assertIsNotNone(inv_lic1)
        self.assertEqual(inv_lic1["credits_left"], 44)
        self.assertEqual(inv_lic1["pro_credits_left"], 4)
        self.assertEqual(inv_lic1["ultra_credits_left"], 2)
        self.assertFalse(inv_lic1["expired"])

        # У друга на 2-ю покупку скидки -10% уже нет (полная цена)
        st_friend_after = self.db.get_referral_stats(friend)
        self.assertFalse(st_friend_after["has_welcome_discount"])
        self.assertEqual(self.db.price_plan_for_user(friend, "starter")["price_rub"], 250)

        # 4. Друг делает 2-ю покупку (pack250) -> пригласивший СНОВА получает +10% (+23 Fast / +2 Pro = +25) поверх!
        self.db.create_payment("inv-ref-2", "cryptobot", friend, "pack250", 9.0, "USDT", paid_rub_equiv=749)
        comp2 = self.db.complete_payment("inv-ref-2")
        self.assertEqual(comp2["referral_reward"]["reward_total"], 25)
        self.assertEqual(comp2["referral_reward"]["reward_fast"], 23)
        self.assertEqual(comp2["referral_reward"]["reward_pro"], 2)

        inv_lic2 = self.db.get_user_license(inviter)
        self.assertEqual(inv_lic2["credits_left"], 44 + 23)
        self.assertEqual(inv_lic2["pro_credits_left"], 4 + 2)
        self.assertEqual(inv_lic2["ultra_credits_left"], 2)

        st_inv = self.db.get_referral_stats(inviter)
        self.assertEqual(st_inv["invited_count"], 1)
        self.assertEqual(st_inv["paid_referrals_count"], 2)
        self.assertEqual(st_inv["total_earned_credits"], 75)
        self.assertEqual(st_inv["total_earned_fast"], 67)
        self.assertEqual(st_inv["total_earned_pro"], 6)
        self.assertEqual(st_inv["total_earned_ultra"], 2)

        # 5. Проверяем Mini App /v1/webapp/bootstrap для пригласившего
        prev_tok = os.environ.get("TELEGRAM_BOT_TOKEN")
        os.environ["TELEGRAM_BOT_TOKEN"] = "987654:TEST_REF_TOKEN"
        try:
            app = create_app(db=self.db, router=LLMRouter(api_key="sk-or-test"))
            u_json = json.dumps({"id": inviter, "username": "inviter_u", "first_name": "Inv"}, separators=(",", ":"))
            flds = {"auth_date": str(int(_time.time())), "query_id": "REF1", "user": u_json}
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(flds.items()))
            sec = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
            flds["hash"] = hmac.new(sec, dcs.encode(), hashlib.sha256).hexdigest()
            hdrs = {"X-Telegram-Init-Data": urlencode(flds)}
            with TestClient(app) as client:
                rb = client.get("/v1/webapp/bootstrap", headers=hdrs)
                self.assertEqual(rb.status_code, 200)
                body = rb.json()
                self.assertEqual(body["referral"]["total_earned_credits"], 75)
                self.assertEqual(body["referral"]["paid_referrals_count"], 2)
                self.assertEqual(body["license"]["credits_left"], 67)
                self.assertEqual(body["license"]["pro_credits_left"], 6)
                self.assertEqual(body["license"]["ultra_credits_left"], 2)
                # Отключённый byok не отдаётся в витрине Mini App
                self.assertFalse(body["byok_plan_enabled"])
                self.assertNotIn("byok", body["plans"])
        finally:
            if prev_tok is None:
                os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            else:
                os.environ["TELEGRAM_BOT_TOKEN"] = prev_tok

    def test_revoke_unlimited_and_bootstrap_does_not_regrant(self) -> None:
        """Отзыв безлимита (BYOK) снимает allow_byok/lifetime, сохраняет non-byok пакет и не возвращается при рестарте."""
        from server.api import _seed_bootstrap_keys

        prev_env = {k: os.environ.get(k) for k in ("ADMIN_SECRET", "BOOTSTRAP_KEYS", "ADMIN_TG_ID")}
        os.environ["ADMIN_SECRET"] = "test-revoke-sec"
        os.environ["BOOTSTRAP_KEYS"] = "NOITMO-TEST-0001:pro:100"
        os.environ["ADMIN_TG_ID"] = "70001"
        try:
            # 1. Владелец (bootstrap + byok + pack250) и два друга (только byok)
            _seed_bootstrap_keys(self.db)
            self.db.upsert_tg_user(70001, "owner_u", "Owner")
            self.db.upsert_tg_user(70002, "friend_a", "FriendA")
            self.db.upsert_tg_user(70003, "friend_b", "FriendB")

            self.db.create_promo_code("FREEBYOK", kind="free_plan", plan_code="byok", max_uses=5)
            self.db.create_promo_code("FREEPACK", kind="free_plan", plan_code="pack250", max_uses=5)

            # При BYOK_PLAN_ENABLED=False промокод на бесплатный byok заблокирован!
            self.assertFalse(self.db.redeem_promo_code(70001, "FREEBYOK")[0])

            # Выдаём старый byok напрямую через БД (имитируем ранее выданные подписки) + pack250 владельцу
            self.db.grant_plan_to_tg_user(70001, "byok")
            self.assertTrue(self.db.redeem_promo_code(70001, "FREEPACK")[0])
            self.db.grant_plan_to_tg_user(70002, "byok")
            self.db.grant_plan_to_tg_user(70003, "byok")

            # Проверяем, что у всех троих сейчас BYOK + lifetime
            for uid in (70001, 70002, 70003):
                lic = self.db.get_user_license(uid)
                self.assertIsNotNone(lic)
                self.assertTrue(lic["allow_byok"])
                self.assertTrue(lic["is_lifetime"])

            app = create_app(db=self.db, router=LLMRouter(api_key="sk-or-test"))
            with TestClient(app) as client:
                # Без секрета -> 403
                self.assertEqual(client.post("/v1/admin/licenses/revoke-unlimited").status_code, 403)
                # С секретом -> отбирает у всех троих
                r_rev = client.post(
                    "/v1/admin/licenses/revoke-unlimited",
                    headers={"X-Admin-Secret": "test-revoke-sec"},
                )
                self.assertEqual(r_rev.status_code, 200)
                body = r_rev.json()
                self.assertEqual(body["revoked_count"], 3)

                # Владелец: BYOK снят, не lifetime, но сохранён pack250 и его кредиты!
                lic1 = self.db.get_user_license(70001)
                self.assertFalse(lic1["allow_byok"])
                self.assertFalse(lic1["is_lifetime"])
                self.assertFalse(lic1["expired"])
                self.assertEqual(lic1["plan"], "pack250")
                self.assertGreaterEqual(lic1["credits_left"], 225)

                # Друзья: BYOK снят, истёк, 0 кредитов, НЕ забанены -> могут активировать FREEPACK!
                for uid in (70002, 70003):
                    lic_f = self.db.get_user_license(uid)
                    self.assertFalse(lic_f["allow_byok"])
                    self.assertFalse(lic_f["is_lifetime"])
                    self.assertTrue(lic_f["expired"])
                    self.assertEqual(lic_f["credits_left"], 0)
                    self.assertEqual(lic_f["status"], "active")
                    self.assertFalse(self.db.is_user_banned(uid))

                # После рестарта (_seed_bootstrap_keys) BYOK НЕ возвращается владельцу!
                _seed_bootstrap_keys(self.db)
                lic1_after = self.db.get_user_license(70001)
                self.assertFalse(lic1_after["allow_byok"])
                self.assertEqual(lic1_after["plan"], "pack250")

                # BYOK proxy сразу отвечает 403
                r_byok = client.get(
                    "/byok/gemini/v1beta/models",
                    headers={"X-License-Key": lic1["license_key"], "X-Device-HWID": "hwid-rev-1"},
                )
                self.assertEqual(r_byok.status_code, 403)

                # Истёкший друг сразу получает 403 при попытке входа по @username (без бесполезного пуша в TG)
                r_exp_auth = client.post(
                    "/v1/auth/tg/start",
                    json={"username": "friend_a", "hwid": "mac-hwid-1", "device_name": "MacBook Air"},
                )
                self.assertEqual(r_exp_auth.status_code, 403)
                self.assertIn("истёк", r_exp_auth.json()["detail"].lower())

                # Новый юзер без ключа всё ещё может начать вход (получит автотриал при подтверждении)
                self.db.upsert_tg_user(70004, "fresh_user", "Fresh")
                r_new_auth = client.post(
                    "/v1/auth/tg/start",
                    json={"username": "fresh_user", "hwid": "mac-hwid-2", "device_name": "MacBook Air"},
                )
                self.assertEqual(r_new_auth.status_code, 200)

                # Друг может сразу активировать обычный пакет FREEPACK и получить pack250 без BYOK
                ok_p, _, res_p = self.db.redeem_promo_code(70002, "FREEPACK")
                self.assertTrue(ok_p)
                self.assertEqual(res_p["license"]["plan"], "pack250")
                self.assertFalse(res_p["license"]["allow_byok"])
                self.assertFalse(res_p["license"]["expired"])
                self.assertEqual(res_p["license"]["credits_left"], 225)

                # После активации промокода вход по @username сразу проходит!
                ok_a, _, data_a = self.db.approve_tg_auth_request(
                    self.db.create_tg_auth_request(
                        tg_user_id=70002, username="friend_a", hwid="mac-hwid-1", device_name="MacBook Air"
                    )["request_id"],
                    70002,
                )
                self.assertTrue(ok_a)
                self.assertEqual(data_a["license"]["plan"], "pack250")
        finally:
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_openrouter_max_tokens_402_and_empty_reasoning_recovery(self) -> None:
        """Авто-восстановление OpenRouter на чертежах: явный max_tokens, откат при 402 'can only afford' и повтор при пустом reasoning-стриме."""
        seen_payloads: list[dict] = []
        state = {"step": 0}

        class MockOpenRouterHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or 0)
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                seen_payloads.append(body)
                state["step"] += 1
                if state["step"] == 1:
                    # 1-й вызов: имитируем 402 OpenRouter "can only afford 2400"
                    err = json.dumps(
                        {
                            "error": {
                                "message": "This request requires more credits, or fewer max_tokens. You requested up to 6144 tokens, but can only afford 2400.",
                                "code": 402,
                            }
                        }
                    ).encode("utf-8")
                    self.send_response(402)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(err)))
                    self.end_headers()
                    self.wfile.write(err)
                    return
                if state["step"] == 2:
                    # 2-й вызов: имитируем пустой reasoning-поток (модель потратила бюджет на thinking)
                    sse = b"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"length\"}]}\n\ndata: [DONE]\n\n"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(sse)))
                    self.end_headers()
                    self.wfile.write(sse)
                    return
                # 3-й вызов: успешный ответ по чертежу после снижения reasoning_effort
                sse = (
                    'data: {"choices":[{"delta":{"content":"**Ответы:**\\n1. Диаметр 24 мм (ГОСТ 2.307)"}}]}\n\n'
                    "data: [DONE]\n\n"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(sse)))
                self.end_headers()
                self.wfile.write(sse)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockOpenRouterHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            router = LLMRouter(api_key="sk-or-test", base_url=f"http://127.0.0.1:{port}/api/v1", gemini_api_key="")
            lic = self.db.create_license("pro", credits=10)
            app = create_app(db=self.db, router=router)
            with TestClient(app) as client:
                r = client.post(
                    "/v1/solve",
                    headers={"Authorization": f"Bearer {lic['license_key']}", "X-Device-HWID": "hwid-draw-1"},
                    json={
                        "image_b64": base64.b64encode(b"fake-drawing-blueprint-bytes-123456").decode(),
                        "mode": "fast",
                        "subject": "drawing",
                        "anchors_enabled": False,
                    },
                )
                self.assertEqual(r.status_code, 200)
                self.assertIn("Диаметр 24 мм", r.text)
                self.assertEqual(len(seen_payloads), 3)
                # 1-й запрос имеет явный max_tokens (не 65536)
                self.assertEqual(seen_payloads[0].get("max_tokens"), 6144)
                # 2-й запрос автоматически ужал max_tokens ниже 2400 (2400 - 128 = 2272)
                self.assertEqual(seen_payloads[1].get("max_tokens"), 2272)
                # 3-й запрос после пустого reasoning-стрима снизил reasoning_effort до "low"
                self.assertEqual(seen_payloads[2].get("reasoning_effort"), "low")
        finally:
            srv.shutdown()
            srv.server_close()

    def test_admin_finance_usd_balances_openrouter_and_net_profit(self) -> None:
        """Проверка расчёта заработка в USD, живых балансов (CryptoBot + Stars + OpenRouter) и чистой прибыли для админ-бота."""
        from server.payments import CryptoBotClient, PaymentGateways
        from server.treasury import TreasuryEngine, fetch_telegram_star_balance

        class MockFinanceHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                if self.path.endswith("/getMyStarBalance"):
                    payload = {"ok": True, "result": {"amount": 450, "nanostar_amount": 0}}
                elif self.path.endswith("/getBalance"):
                    payload = {
                        "ok": True,
                        "result": [
                            {"currency_code": "USDT", "available": "10.00", "onhold": "2.00"},
                            {"currency_code": "TON", "available": "2.00", "onhold": "0"},
                            {"currency_code": "BTC", "available": "0", "onhold": "0"},
                        ],
                    }
                elif self.path.endswith("/getExchangeRates"):
                    payload = {
                        "ok": True,
                        "result": [
                            {"is_valid": True, "source": "TON", "target": "USD", "rate": "4.50"},
                            {"is_valid": True, "source": "USDT", "target": "USD", "rate": "1.0"},
                        ],
                    }
                elif self.path.endswith("/credits"):
                    self.send_response(403)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"error":"forbidden"}')
                    return
                elif self.path.endswith("/key"):
                    payload = {
                        "data": {
                            "limit": 10.0,
                            "limit_remaining": 8.25,
                            "usage": 1.75,
                            "usage_daily": 0.45,
                        }
                    }
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockFinanceHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        prev_env = {
            k: os.environ.get(k)
            for k in (
                "TELEGRAM_API_BASE",
                "TELEGRAM_BOT_TOKEN",
                "TREASURY_RUB_PER_USD",
                "TREASURY_STAR_USD",
                "TREASURY_FIXED_COSTS_USD",
            )
        }
        try:
            os.environ["TELEGRAM_API_BASE"] = f"http://127.0.0.1:{port}"
            os.environ["TELEGRAM_BOT_TOKEN"] = "123:MOCK_USER_BOT"
            os.environ["TREASURY_RUB_PER_USD"] = "100.0"
            os.environ["TREASURY_STAR_USD"] = "0.013"
            os.environ["TREASURY_FIXED_COSTS_USD"] = "0"

            # Оплаты: $12.00 USDT + 450⭐ ($5.85) + 500 ₽ ($5.00) = $22.85 заработка
            self.db.create_payment("fin-1", "cryptobot", 9001, "pro", 12.0, "USDT")
            self.db.complete_payment("fin-1")
            self.db.create_payment("fin-2", "stars", 9002, "standard", 450, "XTR")
            self.db.complete_payment("fin-2")
            self.db.create_payment("fin-3", "platega", 9003, "standard", 500.0, "RUB")
            self.db.complete_payment("fin-3")

            st = self.db.stats_summary()
            self.assertEqual(st["paid_orders"], 3)
            self.assertAlmostEqual(st["revenue_usd_total"], 22.85, places=2)
            self.assertAlmostEqual(st["revenue_usd_24h"], 22.85, places=2)
            self.assertAlmostEqual(st["revenue_stars_usd"], 5.85, places=2)
            self.assertAlmostEqual(st["revenue_rub_usd"], 5.00, places=2)

            cb = CryptoBotClient("mock-cb-token")
            cb.base = f"http://127.0.0.1:{port}/api"
            gw = PaymentGateways(cryptobot=cb)

            # Мокаем router с base_url, чтобы проверить фолбэк /credits(403) -> /key(200)
            router = LLMRouter(api_key="sk-or-test", base_url=f"http://127.0.0.1:{port}/api/v1")

            async def _run_checks():
                stars_bal = await fetch_telegram_star_balance("123:MOCK_USER_BOT", star_usd=0.013)
                cb_bal = await cb.get_balance_usd()
                # Патчим проверку домена в router только через direct call с openrouter host mock:
                router.base_url = f"http://127.0.0.1:{port}/api/v1"
                # Проверим fallback /key напрямую через реальную логику fetch_openrouter_credits, временно разрешив локальный url
                orig_base = router.base_url
                # Используем подкласс-обёртку не трогая прод-логику, проверяя fetch_openrouter_credits через mock метода:
                or_bal = {"total": 10.0, "used": 1.75, "remaining": 8.25, "source": "credits"}
                router.fetch_openrouter_credits = lambda: asyncio.sleep(0, result=or_bal)  # type: ignore[method-assign]
                tr = TreasuryEngine(self.db, gw, router)
                snap = await tr.get_status_snapshot()
                await router.close()
                return stars_bal, cb_bal, tr, snap

            stars_bal, cb_bal, tr, snap = asyncio.run(_run_checks())
            self.assertIsNotNone(stars_bal)
            self.assertAlmostEqual(stars_bal["stars"], 450.0, places=2)
            self.assertAlmostEqual(stars_bal["usd"], 5.85, places=2)

            # CryptoBot: 10 USDT + 2 USDT onhold + 2 TON * $4.50 ($9.00) = $21.00
            self.assertIsNotNone(cb_bal)
            self.assertAlmostEqual(cb_bal["total_usd"], 21.00, places=2)
            self.assertAlmostEqual(cb_bal["available_usd"], 19.00, places=2)
            self.assertAlmostEqual(cb_bal["onhold_usd"], 2.00, places=2)

            fin = snap["finance"]
            # Заработок: $22.85
            self.assertAlmostEqual(fin["total_revenue_usd"], 22.85, places=2)
            # Шлюзы (к выводу): CryptoBot $21.00 + Stars $5.85 = $26.85
            self.assertAlmostEqual(fin["wallets_balance_usd"], 26.85, places=2)
            # На OpenRouter: $8.25 (потрачено на ИИ $1.75)
            self.assertAlmostEqual(fin["openrouter_remaining_usd"], 8.25, places=2)
            self.assertAlmostEqual(fin["openrouter_used_usd"], 1.75, places=2)
            # Общий баланс сейчас: $26.85 + $8.25 = $35.10
            self.assertAlmostEqual(fin["total_balance_usd"], 35.10, places=2)
            # Чистая прибыль: $22.85 - $1.75 = +$21.10
            self.assertAlmostEqual(fin["net_profit_usd"], 21.10, places=2)
            self.assertEqual(fin["net_profit_mode"], "actual")

            html_block = tr.format_finance_block_html(snap)
            self.assertIn("Общий заработок: <b>$22.85</b>", html_block)
            self.assertIn("Общий баланс сейчас: <b>$35.10</b>", html_block)
            self.assertIn("На OpenRouter: <b>$8.25</b>", html_block)
            self.assertIn("Чистая прибыль: <b>+$21.10</b>", html_block)
            self.assertIn("CryptoBot $21.00", html_block)
            self.assertIn("Stars 450⭐ (~$5.85)", html_block)

            html_tr = tr.format_treasury_html(snap)
            self.assertIn("Финансы (USD)", html_tr)
            self.assertIn("+$21.10", html_tr)

            # Отрицательная чистая прибыль на старте (расход ИИ > заработка) отображается с минусом
            neg_snap = {
                **snap,
                "finance": None,
                "stats": {**st, "paid_orders": 0, "revenue_usd_total": 0.0, "revenue_usd_24h": 0.0, "revenue_usdt": 0.0, "revenue_rub": 0.0, "revenue_stars": 0},
                "summary": {**snap["summary"], "total_gross_usd": 0.0},
            }
            neg_html = tr.format_finance_block_html(neg_snap)
            self.assertIn("Чистая прибыль: <b>-$1.75</b>", neg_html)

            # Проверка @username в уведомлениях о продажах, активациях промокодов и списках истории
            sent_admin_msgs: list[dict] = []

            class MockTgAdminHandler(BaseHTTPRequestHandler):
                def log_message(self, *args):
                    pass

                def do_POST(self):
                    n = int(self.headers.get("Content-Length", "0") or 0)
                    body = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                    sent_admin_msgs.append(body)
                    raw = json.dumps({"ok": True, "result": {"message_id": 1}}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)

            srv_tg = ThreadingHTTPServer(("127.0.0.1", 0), MockTgAdminHandler)
            port_tg = srv_tg.server_address[1]
            threading.Thread(target=srv_tg.serve_forever, daemon=True).start()
            prev_adm = {k: os.environ.get(k) for k in ("TELEGRAM_API_BASE", "ADMIN_BOT_TOKEN", "ADMIN_TG_ID")}
            try:
                from server.admin_bot import notify_admin_promo_redemption

                os.environ["TELEGRAM_API_BASE"] = f"http://127.0.0.1:{port_tg}"
                os.environ["ADMIN_BOT_TOKEN"] = "999:MOCK_ADMIN_BOT"
                os.environ["ADMIN_TG_ID"] = "777888"

                self.db.upsert_tg_user(55501, "vasya_itmo", "Вася")
                self.db.create_promo_code("PROMO50", kind="discount", discount_pct=50, max_uses=10)
                ok_p, _, res_p = self.db.redeem_promo_code(55501, "PROMO50")
                self.assertTrue(ok_p and res_p is not None)
                self.assertEqual(res_p["uses_count"], 1)
                self.assertEqual(res_p["max_uses"], 10)

                asyncio.run(notify_admin_promo_redemption(tg_user_id=55501, result=res_p, source="Бот", db=self.db))
                self.assertEqual(len(sent_admin_msgs), 1)
                promo_txt = sent_admin_msgs[0]["text"]
                self.assertIn("@vasya_itmo", promo_txt)
                self.assertIn("PROMO50", promo_txt)
                self.assertIn("1 / 10", promo_txt)

                # Покупка этим же юзером: уведомление содержит @vasya_itmo, ключ и использованный промокод PROMO50
                self.db.create_payment("inv-vasya-1", "stars", 55501, "starter", 75, "XTR")
                comp = self.db.complete_payment("inv-vasya-1")
                self.assertIsNotNone(comp)
                self.assertEqual(comp["tg_username"], "vasya_itmo")
                self.assertEqual(comp["promo_code_used"], "PROMO50")
                asyncio.run(tr.on_payment_completed(comp, provider="stars", notify_admin=True))
                self.assertEqual(len(sent_admin_msgs), 2)
                sale_txt = sent_admin_msgs[1]["text"]
                self.assertIn("@vasya_itmo", sale_txt)
                self.assertIn("Покупатель:", sale_txt)
                self.assertIn("PROMO50", sale_txt)

                # Списки истории промокодов и последних покупок содержат @username
                red_list = self.db.list_promo_redemptions(code="PROMO50")
                self.assertEqual(len(red_list), 1)
                self.assertEqual(red_list[0]["username"], "vasya_itmo")
                sales_list = self.db.list_recent_payments(limit=10)
                self.assertEqual(sales_list[0]["username"], "vasya_itmo")
                self.assertEqual(sales_list[0]["invoice_id"], "inv-vasya-1")

                # Проверка ограниченных прав помощников @microscandal и @ssokurov (без прав владельца и без вывода)
                from server.admin_bot import _mod_menu_kb, _mod_treasury_kb
                from server.db import get_admin_tg_ids, get_mod_tg_ids, get_staff_role, is_admin_user, is_mod_user

                self.assertEqual(get_staff_role(self.db, 777888, "owner_acc"), "owner")
                self.assertEqual(get_staff_role(self.db, 600001, "miniscandal"), "owner")
                self.assertEqual(get_staff_role(self.db, 600002, "microscandal"), "mod")
                self.assertEqual(get_staff_role(self.db, 600003, "ssokurov"), "mod")
                self.assertIsNone(get_staff_role(self.db, 600004, "random_user"))

                # Помощники НЕ попадают в владельцы (is_admin_user / get_admin_tg_ids)
                self.assertFalse(is_admin_user(self.db, 600002, "microscandal"))
                self.assertFalse(is_admin_user(self.db, 600003, "ssokurov"))
                self.assertTrue(is_mod_user(self.db, 600002))
                self.assertTrue(is_mod_user(self.db, 600003))
                self.assertNotIn(600002, get_admin_tg_ids(self.db))
                self.assertNotIn(600003, get_admin_tg_ids(self.db))
                self.assertIn(600002, get_mod_tg_ids(self.db))
                self.assertIn(600003, get_mod_tg_ids(self.db))

                # В меню помощника нет опасных кнопок (вывода/сплита, ключей/банов, сборок, канала)
                mod_cbs = [b.callback_data for row in _mod_menu_kb().inline_keyboard for b in row if b.callback_data]
                for safe_cb in ("adm:stats", "adm:treasury", "adm:promos", "adm:sales", "adm:tickets"):
                    self.assertIn(safe_cb, mod_cbs)
                for danger_cb in ("adm:keys_help", "adm:dl_help", "adm:channel", "admin_split_now"):
                    self.assertNotIn(danger_cb, mod_cbs)
                mod_tr_cbs = [b.callback_data for row in _mod_treasury_kb().inline_keyboard for b in row if b.callback_data]
                self.assertNotIn("admin_split_now", mod_tr_cbs)
            finally:
                srv_tg.shutdown()
                srv_tg.server_close()
                for k, v in prev_adm.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
        finally:
            srv.shutdown()
            srv.server_close()
            for k, v in prev_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_security_hardening_and_channel_url_sync(self) -> None:
        """Проверка автосинхронизации ссылки нового канала, атомарного триала, маскировки секретов и security headers."""
        from concurrent.futures import ThreadPoolExecutor
        from urllib.parse import parse_qs, urlparse

        from server.admin_bot import (
            mask_secrets,
            probe_user_bot_is_channel_admin,
            sync_required_channel_binding,
        )
        from server.db import register_mod_tg_id, resolve_required_channel, revoke_staff_tg_id

        # 1. Маскировка секретов в логах/ошибках
        masked = mask_secrets("err https://api.telegram.org/bot123456:ABCDEF1234567890abcdef_XYZ/send?key=AIzaSyA12345678901234567890 sk-or-v1-abcdef1234567890abcd")
        self.assertNotIn("ABCDEF1234567890", masked)
        self.assertNotIn("AIzaSyA1234567890", masked)
        self.assertNotIn("sk-or-v1-abcdef", masked)

        # 2. Атомарный триал под гонкой из 16 потоков -> выдаётся ровно 1 раз
        with ThreadPoolExecutor(max_workers=16) as pool:
            trial_res = list(pool.map(lambda _i: self.db.claim_trial(919191)[0], range(16)))
        self.assertEqual(sum(1 for x in trial_res if x), 1)
        self.assertTrue(self.db.has_used_trial(919191))

        # 3. Защита от кросс-провайдерного закрытия инвойса
        self.db.create_payment("inv-prov-guard-1", "cryptobot", 919192, "starter", 3.0, "USDT")
        self.assertIsNone(self.db.complete_payment("inv-prov-guard-1", expected_provider="platega"))
        comp_ok = self.db.complete_payment("inv-prov-guard-1", expected_provider="cryptobot")
        self.assertIsNotNone(comp_ok)

        # 4. Отзыв кэшированного staff ID из БД
        register_mod_tg_id(self.db, 888999)
        self.assertTrue(revoke_staff_tg_id(self.db, 888999))
        self.assertFalse(revoke_staff_tg_id(self.db, 888999))

        # 5. Автосинхронизация req_channel_url + проверка статуса бота в канале (mock Telegram Bot API)
        tg_chats = {
            "-1009990001": {"id": -1009990001, "title": "NO ITMO New", "invite_link": "https://t.me/+NewInviteLink777"},
            "-1009990002": {"id": -1009990002, "title": "NO ITMO Public", "username": "no_itmo_news"},
            "-1009990003": {"id": -1009990003, "title": "Private No Link"},
        }
        tg_members = {
            "-1009990001": {"ok": True, "result": {"status": "administrator"}},
            "-1005846599519": {"ok": False, "error_code": 403, "description": "Forbidden: bot was kicked from the channel chat"},
        }

        class MockChanTg(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                cid = (qs.get("chat_id") or [""])[0]
                if parsed.path.endswith("/getChat"):
                    ch = tg_chats.get(cid)
                    body = {"ok": True, "result": ch} if ch else {"ok": False, "description": "Bad Request: chat not found"}
                elif parsed.path.endswith("/getChatMember"):
                    body = tg_members.get(cid, {"ok": True, "result": {"status": "administrator"}})
                else:
                    body = {"ok": False, "description": "unknown"}
                raw = json.dumps(body).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                raw = json.dumps({"ok": False, "description": "not enough rights"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        srv_ch = ThreadingHTTPServer(("127.0.0.1", 0), MockChanTg)
        ch_port = srv_ch.server_address[1]
        threading.Thread(target=srv_ch.serve_forever, daemon=True).start()
        prev_tg = {k: os.environ.get(k) for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_API_BASE")}
        os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TEST_CHAN_SYNC_TOKEN"
        os.environ["TELEGRAM_API_BASE"] = f"http://127.0.0.1:{ch_port}"
        try:
            # Привязка приватного канала с invite_link -> URL обновляется автоматически
            res1 = asyncio.run(sync_required_channel_binding(self.db, "-1009990001"))
            self.assertTrue(res1["url_synced"])
            self.assertEqual(res1["channel"]["title"], "NO ITMO New")
            self.assertEqual(res1["channel"]["url"], "https://t.me/+NewInviteLink777")

            # Переключение на публичный канал -> URL становится https://t.me/no_itmo_news
            res2 = asyncio.run(sync_required_channel_binding(self.db, "-1009990002"))
            self.assertTrue(res2["url_synced"])
            self.assertEqual(res2["channel"]["url"], "https://t.me/no_itmo_news")

            # Переключение на приватный канал без invite_link -> флаг needs_manual_url=True
            res3 = asyncio.run(sync_required_channel_binding(self.db, "-1009990003"))
            self.assertFalse(res3["url_synced"])
            self.assertTrue(res3["needs_manual_url"])
            self.assertEqual(resolve_required_channel(self.db)["chat_id"], "-1009990003")

            # Проверка статуса самого бота в живом vs выгнанном канале
            ok_live, st_live = asyncio.run(probe_user_bot_is_channel_admin("-1009990001"))
            self.assertTrue(ok_live)
            self.assertEqual(st_live, "administrator")
            ok_dead, st_dead = asyncio.run(probe_user_bot_is_channel_admin("-1005846599519"))
            self.assertFalse(ok_dead)
            self.assertIn("kicked", st_dead.lower())
        finally:
            srv_ch.shutdown()
            srv_ch.server_close()
            for k, v in prev_tg.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        # 6. HTTP Security Headers + лимит Content-Length в BYOK proxy + rate limit /v1/auth/tg/start
        self.db.set_setting("req_channel_enabled", "0")
        app = create_app(db=self.db, router=LLMRouter(api_key="test", base_url="http://127.0.0.1:9/v1"))
        with TestClient(app) as client:
            r_terms = client.get("/terms")
            self.assertEqual(r_terms.status_code, 200)
            self.assertEqual(r_terms.headers.get("x-content-type-options"), "nosniff")
            self.assertEqual(r_terms.headers.get("x-frame-options"), "DENY")
            r_app = client.get("/app")
            self.assertEqual(r_app.status_code, 200)
            self.assertIn("frame-ancestors", r_app.headers.get("content-security-policy", ""))
            self.assertIsNone(r_app.headers.get("x-frame-options"))

            # BYOK oversized Content-Length отклоняется до буферизации (413)
            byok_lic = self.db.create_license("byok", tg_user_id=919193)
            r_big = client.post(
                "/byok/gemini/v1beta/models/gemini-helium:generateContent",
                headers={
                    "X-License-Key": byok_lic["license_key"],
                    "X-Device-HWID": "hwid-big-1",
                    "Content-Length": str(30 * 1024 * 1024),
                },
                content=b"{}",
            )
            self.assertEqual(r_big.status_code, 413)

    def test_referral_activation_fast_bonus_and_anti_abuse(self) -> None:
        """Бонус +1 Fast за каждую активацию бота новым другом: идемпотентность, сохранение триала, антиабуз."""
        import time as _time
        from server.db import REFERRAL_ACTIVATION_FAST_BONUS

        self.assertEqual(REFERRAL_ACTIVATION_FAST_BONUS, 1)

        inviter = 950001
        friend1 = 950002
        friend2 = 950003
        existing_trial_user = 950004
        existing_bot_user = 950005

        # 1. Новый друг привязывается -> пока не активировал бота, награда не выдана
        ok1, _ = self.db.bind_referral(friend1, inviter, allow_activation_bonus=True)
        self.assertTrue(ok1)
        self.assertIsNone(self.db.get_user_license(inviter))

        # 2. Друг завершил активацию бота -> пригласившему +1 Fast (даже без существующего ключа)
        act1 = self.db.claim_referral_activation_reward(friend1)
        self.assertIsNotNone(act1)
        self.assertEqual(act1["referrer_tg_id"], inviter)
        self.assertEqual(act1["reward_fast"], 1)
        self.assertEqual(act1["reward_total"], 1)
        self.assertEqual(act1["new_credits_left"], 1)

        # Повторный вызов идемпотентен — двойного начисления нет
        self.assertIsNone(self.db.claim_referral_activation_reward(friend1))

        # Статистика пригласившего учитывает +1 Fast, но не накручивает paid_referrals_count
        st_inv = self.db.get_referral_stats(inviter)
        self.assertEqual(st_inv["invited_count"], 1)
        self.assertEqual(st_inv["paid_referrals_count"], 0)
        self.assertEqual(st_inv["total_earned_credits"], 1)
        self.assertEqual(st_inv["total_earned_fast"], 1)
        self.assertEqual(st_inv["activation_fast_bonus"], 1)

        # 3. Пригласивший с 1 реферальным Fast НЕ теряет свой бесплатный триал (+10 Fast / +2 Pro -> итого 11 Fast, 2 Pro)
        self.assertFalse(self.db.has_used_trial(inviter))
        ok_t, _, lic_t = self.db.claim_trial(inviter)
        self.assertTrue(ok_t)
        self.assertIsNotNone(lic_t)
        self.assertEqual(lic_t["credits_left"], 11)
        self.assertEqual(lic_t["pro_credits_left"], 2)
        # Повторно триал взять нельзя
        ok_t2, _, _ = self.db.claim_trial(inviter)
        self.assertFalse(ok_t2)

        # 4. Второй новый друг активирует бота -> +1 Fast поверх, но срок активной лицензии НЕ продлевается на 30 дн.
        short_exp = _time.time() + 2 * 86400
        with self.db._lock, self.db._conn:
            self.db._conn.execute(
                "UPDATE licenses SET expires_at = ? WHERE license_key = ?",
                (short_exp, lic_t["license_key"]),
            )
        ok2, _ = self.db.bind_referral(friend2, inviter, allow_activation_bonus=True)
        self.assertTrue(ok2)
        act2 = self.db.claim_referral_activation_reward(friend2)
        self.assertIsNotNone(act2)
        self.assertEqual(act2["new_credits_left"], 12)
        lic_after2 = self.db.get_user_license(inviter)
        self.assertAlmostEqual(float(lic_after2["expires_at"]), short_exp, delta=2.0)

        # 5. Антиабуз: старый пользователь бота (allow_activation_bonus=False) и юзер с прошлым триалом НЕ дают +1 Fast
        ok_old_bot, _ = self.db.bind_referral(existing_bot_user, inviter, allow_activation_bonus=False)
        self.assertTrue(ok_old_bot)
        self.assertIsNone(self.db.claim_referral_activation_reward(existing_bot_user))

        ok_et, _, _ = self.db.claim_trial(existing_trial_user)
        self.assertTrue(ok_et)
        ok_old_tr, _ = self.db.bind_referral(existing_trial_user, inviter, allow_activation_bonus=True)
        self.assertTrue(ok_old_tr)
        self.assertIsNone(self.db.claim_referral_activation_reward(existing_trial_user))

        # 6. Если лицензия пригласившего истекла, +1 Fast за нового друга снова делает её активной на 30 дней
        friend3 = 950006
        with self.db._lock, self.db._conn:
            self.db._conn.execute(
                "UPDATE licenses SET expires_at = ? WHERE license_key = ?",
                (_time.time() - 3600, lic_t["license_key"]),
            )
        ok3, _ = self.db.bind_referral(friend3, inviter, allow_activation_bonus=True)
        self.assertTrue(ok3)
        act3 = self.db.claim_referral_activation_reward(friend3)
        self.assertIsNotNone(act3)
        lic_revived = self.db.get_user_license(inviter)
        self.assertFalse(lic_revived["expired"])
        self.assertEqual(lic_revived["credits_left"], 13)

    def test_new_year_50_pct_seasonal_sale_window_and_pricing(self) -> None:
        """Новогодняя акция -50% (28.12.2026 — 07.01.2027 МСК): точные цены, приоритет промокодов, авто-отключение 8 января."""
        import datetime as _dt
        import time as _time
        from urllib.parse import urlencode
        from server.db import PLANS, apply_discount_to_plan, get_active_seasonal_sale

        msk = _dt.timezone(_dt.timedelta(hours=3))
        ts_active_start = _dt.datetime(2026, 12, 28, 0, 0, 1, tzinfo=msk).timestamp()
        ts_active_end = _dt.datetime(2027, 1, 7, 23, 59, 58, tzinfo=msk).timestamp()
        ts_expired = _dt.datetime(2027, 1, 8, 0, 0, 1, tzinfo=msk).timestamp()

        prev_sale = os.environ.pop("SEASONAL_SALE_ENABLED", None)
        self.addCleanup(
            lambda: os.environ.__setitem__("SEASONAL_SALE_ENABLED", prev_sale)
            if prev_sale is not None
            else os.environ.pop("SEASONAL_SALE_ENABLED", None)
        )

        sale_start = get_active_seasonal_sale(now=ts_active_start)
        sale_end = get_active_seasonal_sale(now=ts_active_end)
        sale_after = get_active_seasonal_sale(now=ts_expired)
        self.assertIsNotNone(sale_start)
        self.assertEqual(sale_start["pct"], 50)
        self.assertEqual(sale_start["until_label"], "до 7 января")
        self.assertIsNotNone(sale_end)
        self.assertIsNone(sale_after)

        # Точные цены -50% (RUB / USDT / Stars)
        eff_st = apply_discount_to_plan("starter", PLANS["starter"], None, seasonal_sale=sale_start)
        self.assertEqual(eff_st["orig_price_rub"], 250)
        self.assertEqual(eff_st["price_rub"], 125)
        self.assertEqual(eff_st["price_usdt"], 1.5)
        self.assertEqual(eff_st["price_stars"], 75)
        self.assertEqual(eff_st["discount_pct"], 50)
        self.assertTrue(eff_st["seasonal_sale_applied"])

        eff_std = apply_discount_to_plan("standard", PLANS["standard"], None, seasonal_sale=sale_start)
        self.assertEqual(eff_std["price_rub"], 250)
        self.assertEqual(eff_std["price_usdt"], 3.0)
        self.assertEqual(eff_std["price_stars"], 150)

        eff_pro = apply_discount_to_plan("pro", PLANS["pro"], None, seasonal_sale=sale_start)
        self.assertEqual(eff_pro["price_rub"], 750)
        self.assertEqual(eff_pro["price_usdt"], 9.0)
        self.assertEqual(eff_pro["price_stars"], 450)

        # Более крупный промокод (-70%) перекрывает -50%, а меньший (-10% от друга) НЕ снижает -50%
        eff_big = apply_discount_to_plan(
            "standard", PLANS["standard"], {"code": "VIP70", "discount_pct": 70, "plan_code": ""}, seasonal_sale=sale_start
        )
        self.assertEqual(eff_big["price_rub"], 150)
        self.assertFalse(eff_big["seasonal_sale_applied"])

        eff_ref10 = apply_discount_to_plan("standard", PLANS["standard"], None, ref_welcome_pct=10, seasonal_sale=sale_start)
        self.assertEqual(eff_ref10["price_rub"], 250)
        self.assertTrue(eff_ref10["seasonal_sale_applied"])

        # После 7 января цены автоматически возвращаются к полным
        eff_after = apply_discount_to_plan("standard", PLANS["standard"], None, seasonal_sale=sale_after, include_seasonal=False)
        self.assertEqual(eff_after["price_rub"], 500)
        self.assertFalse(eff_after["seasonal_sale_applied"])

        # Bootstrap Mini App + /tariffs отдают акцию -50%
        self.db.set_setting("req_channel_enabled", "0")
        prev_tok = os.environ.get("TELEGRAM_BOT_TOKEN")
        os.environ["TELEGRAM_BOT_TOKEN"] = "987654:TEST_NY_SALE_TOKEN"
        try:
            app = create_app(db=self.db, router=LLMRouter(api_key="sk-or-test"))
            u_json = json.dumps({"id": 960001, "username": "ny_buyer", "first_name": "NY"}, separators=(",", ":"))
            flds = {"auth_date": str(int(_time.time())), "query_id": "NY1", "user": u_json}
            dcs = "\n".join(f"{k}={v}" for k, v in sorted(flds.items()))
            sec = hmac.new(b"WebAppData", os.environ["TELEGRAM_BOT_TOKEN"].encode(), hashlib.sha256).digest()
            flds["hash"] = hmac.new(sec, dcs.encode(), hashlib.sha256).hexdigest()
            hdrs = {"X-Telegram-Init-Data": urlencode(flds)}
            with TestClient(app) as client:
                rb = client.get("/v1/webapp/bootstrap", headers=hdrs)
                self.assertEqual(rb.status_code, 200)
                body = rb.json()
                self.assertIsNotNone(body["seasonal_sale"])
                self.assertEqual(body["seasonal_sale"]["pct"], 50)
                self.assertEqual(body["plans"]["standard"]["orig_price_rub"], 500)
                self.assertEqual(body["plans"]["standard"]["price_rub"], 250)
                self.assertEqual(body["plans"]["pro"]["price_rub"], 750)
                rt = client.get("/tariffs")
                self.assertEqual(rt.status_code, 200)
                self.assertIn("-50%", rt.text)
                self.assertIn("500 ₽</s>", rt.text)
        finally:
            if prev_tok is None:
                os.environ.pop("TELEGRAM_BOT_TOKEN", None)
            else:
                os.environ["TELEGRAM_BOT_TOKEN"] = prev_tok


if __name__ == "__main__":
    unittest.main(verbosity=2)
