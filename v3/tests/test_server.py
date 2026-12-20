"""Тесты бэкенда StudyLens AI v3: БД лицензий, HWID, лимиты, CryptoBot webhook, SSE + fallback."""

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

V3_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(V3_ROOT))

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
        self.db.create_payment("inv-p50", "cryptobot", 7001, "pack50", 1.7, "USDT")
        after_p50 = self.db.complete_payment("inv-p50")["license"]
        self.assertEqual(after_p50["license_key"], opt["license_key"])
        self.assertEqual(after_p50["credits_left"], 240)
        self.assertEqual(after_p50["pro_credits_left"], 30)
        self.assertEqual(after_p50["plan"], "standard")

        # 3. Докуп пакета 10 Ultra (Carbon) добавляет 10 ultra_credits_left
        self.db.create_payment("inv-ultra", "cryptobot", 7001, "pack_ultra", 3.5, "USDT")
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
