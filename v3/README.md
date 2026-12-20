# StudyLens AI v3 — Коммерческая версия (Клиент PySide6 + Прокси-сервер + Telegram-бот)

> Старая версия в корне `itmofucker2` полностью сохранена без изменений.

## Почему НЕ Cloudflare Workers для РФ
В РФ провайдеры применяют DPI-троттлинг **16 КБ** на IP-адреса Cloudflare и блокируют `*.workers.dev`. Скриншот весит 60–150 КБ — через Cloudflare он будет обрываться у пользователей без VPN.

Решение в `v3`:
- **Для бесплатных первых тестов ($0):** **Hugging Face Spaces (Docker, 2 vCPU / 16 GB RAM бесплатно)** — работает из РФ напрямую без VPN (`https://<space>.hf.space`), а сам сервер ходит в OpenRouter / Google Gemini 4 Hydrogen без геоблоков!
- **Для продаж (высокая нагрузка, 24/7):** любой **EU VPS (Финляндия / Нидерланды, €4–6/мес)** с `docker compose up -d` + `Caddy` (авто-HTTPS Let's Encrypt напрямую на IP VPS, без Cloudflare).

---

## Модели по умолчанию (Точность + Скорость + Цена)
На сервере настроены 3 режима с автоматическим фолбэком:
1. **`⚡ Быстро`:** `google/gemini-3.5-flash-lite` (фолбэк `qwen/qwen3-vl-flash`) — ~1–2.5 сек, < \$0.001/запрос.
2. **`🎯 Баланс` (по умолчанию):** **`google/gemini-4-hydrogen`** (`reasoning: low`) — ~2–3.5 сек, высокая точность на математике/коде/OCR, ~\$0.004/запрос (фолбэк `qwen/qwen3-vl-plus`).
3. **`🧠 Pro / Перепроверить`:** **`google/gemini-4-hydrogen`** (`reasoning: medium`) — ~3.5–6 сек, глубокая проверка сложных задач (фолбэк `google/gemini-3.8-flash`).

## Мастер-промпт и сверка с ГОСТами
В системный промпт (и в `v3/server/prompts.py`, и в `v3/client/src/prompts.py`) добавлен обязательный блок **«ГОСТ-СВЕРКА»**: модель сверяет условия и каждый вариант с действующими российскими стандартами (ЕСКД, СПДС, ГОСТ 8.417, ГОСТ 2.105, ГОСТ Р 7.0.5, ГОСТ 7.32, ГОСТ Р 7.0.97, ГОСТ 12.0.xxx, ГОСТ Р ИСО 9001 и др.), учитывает редакцию стандарта, отбрасывает варианты, противоречащие ГОСТу, и указывает в пояснениях, с каким ГОСТом/пунктом сверялась. Если предмет не связан со стандартами, ГОСТы искусственно не притягиваются.

В прямом режиме (`connection_mode: "direct"`) новый промпт уже внутри exe. В серверном режиме нужно обновить и передеплоить сервер (`v3/server/`) — именно он формирует промпт для модели.

---

## Вариант А: Бесплатный запуск сервера на Hugging Face Spaces ($0)

1. Создайте бесплатный Space на [huggingface.co/new-space](https://huggingface.co/new-space) → SDK: **Docker (Blank)**, Hardware: **CPU Basic (Free)**.
2. Загрузите туда содержимое папки `v3/server/` (`Dockerfile`, `requirements.txt`, `*.py`).
3. В **Settings → Variables and secrets** добавьте:
   - `OPENROUTER_API_KEY` *(или бесплатный `GEMINI_API_KEY` из Google AI Studio для $0 тестов)*
   - `DB_PATH` = `/tmp/studylens.db`
   - `BOOTSTRAP_KEYS` = `SL-TEST-0001:pro:500` *(ключ для тестов, не слетает после перезапуска Space)*
   - `ADMIN_SECRET` = любая длинная строка
4. После сборки получите адрес `https://<ваш-ник>-<space>.hf.space`.
   *(Чтобы Space не засыпал через 48ч простоя, добавьте бесплатный пинг `/v1/health` раз в 30 минут в UptimeRobot).*
5. В клиенте (`v3/client/run.bat`) откройте `⚙ Настройки` → вставьте URL вашего Space и ключ `SL-TEST-0001` → **Активировать**.

---

## Вариант Б: Продакшн-деплой на EU VPS + Telegram-бот оплаты криптой

1. Купите VPS в Финляндии/Нидерландах (€4–6/мес) и направьте A-запись домена `api.your-domain.com` **напрямую на IP VPS** (без прокси Cloudflare).
2. Скопируйте `v3/server/` на сервер, создайте `.env` из `.env.example`:
   - `OPENROUTER_API_KEY` (пополняется напрямую в **USDC** в кабинете OpenRouter)
   - `TELEGRAM_BOT_TOKEN` (от `@BotFather`)
   - `CRYPTOBOT_TOKEN` (от `@CryptoBot → Crypto Pay → Create App`, принимает USDT/TON/USDC/BTC)
   - `ADMIN_TG_ID` (ваш Telegram ID для `/stats`, `/genkey`, `/ban` и алертов о низком балансе OpenRouter)
3. Впишите домен в `Caddyfile` и запустите:
   ```bash
   docker compose up -d --build
   ```
4. В `@CryptoBot` укажите Webhook URL: `https://api.your-domain.com/v1/webhooks/cryptobot`.

---

## Локальный запуск (для разработки и тестов на этом ПК)

**Сервер:**
```powershell
cd v3
python -m uvicorn server.api:app --host 127.0.0.1 --port 8080
```

**Клиент (новый дизайн на PySide6):**
```powershell
cd v3\client
python main.py
```
Или двойной клик по `v3\client\run.bat`.

### Готовый exe и архив для других людей
- `v3\client\dist\RuntimeBroker.exe` — standalone-сборка (PyInstaller onefile, windowed), не требует Python.
- `v3\release\NO_ITMO_v3\` — готовая папка: `RuntimeBroker.exe`, `noitmo_config.json`, `README.txt`.
- `v3\NO_ITMO_v3_RuntimeBroker_by_Scandal099.zip` — этот же комплект одним архивом для отправки.
- При каждом запуске exe автоматически закрывает все прошлые экземпляры приложения (включая запущенные из других папок/из исходников) и запускает один новый.
- Пересобрать exe: `v3\client\build_exe.bat`.

### Горячие клавиши клиента
- `F8` — решить активное окно (чёткий 4:4:4 скрин без мусора рабочего стола)
- `Alt+S` — выделить конкретную задачу/формулу мышкой
- `F6` — авто-режим
- `F7` — свернуть в компактную капсулу / развернуть
- `F4` — клики сквозь текст ответа
- `F9` — скрыть в трей / показать
- `F10` — очистить ответы и карточки

### Сокрытие из захвата экрана
Все окна клиента — основная панель, карточки ответов, окно настроек и оверлей выделения зоны — исключаются из захвата через `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` и не попадают на скриншоты, в OBS/демонстрацию экрана. Для прозрачных Qt-окон (`WA_TranslucentBackground`, `WS_EX_LAYERED`) используется обход ошибки Windows `ERROR_NOT_ENOUGH_MEMORY`: бит layered временно снимается на время вызова, затем возвращается. Настройка `ui.exclude_from_capture` включена по умолчанию (`true`), её можно переключить в окне настроек на вкладке «Захват и точность».

### Маскировка под системный процесс
- `run.bat` запускает клиент как **`RuntimeBroker.exe`** (копия `pythonw.exe`), без консольного окна; в Диспетчере задач процесс виден под системным именем.
- Окно имеет заголовок `RuntimeBroker`, стиль `WS_EX_TOOLWINDOW` — его нет на панели задач и в Alt+Tab.
- `AppUserModelID` — `Microsoft.Windows.RuntimeBroker`.
- Иконка в трее по умолчанию скрыта (`ui.tray_icon: false`). Выход — глобальная клавиша `Ctrl+Shift+Q` (настраивается в `hotkeys.quit`), показать/скрыть — `F9`.
- `noitmo_config.json` и `noitmo.log` помечаются атрибутом «Скрытый».
