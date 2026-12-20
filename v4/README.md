# NO ITMO v4 — Полный релиз (Клиент PySide6 + Сервер FastAPI + Telegram-бот + Mini App)

> Предыдущие версии (`v2` в корне и `v3/`) сохранены без изменений.

## Что лежит в папке `v4`

- **`v4/release/NO_ITMO_v4/`** — полностью готовая папка для запуска и раздачи:
  - `RuntimeBroker.exe` — standalone-клиент `NO ITMO v4.0.0` (не требует Python, маскируется под системный процесс, скрыт из захвата экрана);
  - `noitmo_config.json` — чистый стартовый конфиг (подключён к live-серверу, 3 режима, РФ-хост BYOK);
  - `README.txt` — краткая инструкция для пользователя.
- **`v4/NO_ITMO_v4_RuntimeBroker_by_Scandal099.zip`** — готовый релизный архив для отправки покупателям.
- **`v4/NO_ITMO_v4_Setup.exe`** — Windows-установщик: ставит клиент в `%LOCALAPPDATA%\Microsoft\Windows\RuntimeBroker\RuntimeBroker.exe`, сохраняет существующий конфиг (в том числе из старой папки `%LOCALAPPDATA%\NO_ITMO`), создаёт ярлык **NO ITMO** с логотипом на рабочем столе и в меню «Пуск», регистрирует удаление в «Установленных приложениях» под именем `Runtime Broker` (Microsoft Corporation). При запуске установщик закрывает старый экземпляр из целевой/старой папки, а после установки может сразу запустить приложение.
- **`v4/mac/`** — полный порт клиента на macOS (Intel + Apple Silicon): сокрытие окон через `NSWindow.sharingType = .none` + `CGSSetWindowCaptureExcludeShape`, маскировка `SystemUIServer.app` (процесс `SystemUIServer`, в Finder — `NO ITMO` с логотипом), сборка `.app`, DMG/PKG-установщики и GitHub Actions workflow. Подробности — в `v4/mac/README.md`.
- **`v4/client/`** — исходники PySide6-клиента (`src/`, встроенные шрифты и 1-bit ассеты `assets/`, `RuntimeBroker.spec`, `build_exe.bat`, `run.bat`, готовый `RuntimeBroker.exe`).
- **`v4/server/`** — исходники бэкенда (`api.py`, `bot.py`, `db.py`, `payments.py`, `treasury.py`, `router.py`, `prompts.py`, `contracts/NoItmoSplitter.sol`, `contracts/DEPLOY_AND_PAYMENT_GUIDE.md`, `webapp/` 1-bit Telegram Mini App, `amvera.yaml`, `Dockerfile`).
- **`v4/assets/`** — брендовые аватарки и баннеры для бота и группы.
- **`v4/tests/`** — автотесты клиента и сервера (`test_client.py`, `test_server.py`).

## Ключевые возможности v4

1. **Две чистые ЧБ 1-bit темы:** `VOID // 1-BIT` (чёрная) и `INVERT // 1-BIT` (белая инверсия), с пиксельным появлением, перебором символов и стабильным размером окна.
2. **3 режима точности:**
   - **Fast** — `google/gemini-helium` (`thinking=LOW`), 3–5 сек;
   - **Pro** — `google/gemini-helium` (`thinking=HIGH`), глубокое мышление + ГОСТ-сверка;
   - **Ultra** — `google/gemini-4-carbon`, старший флагман.
3. **Вход через Telegram без пароля + РФ-хост API без VPN:** вход по `@username` с подтверждением в `@no_itmo_bot`, а также прокси-хост `/byok/gemini`, `/byok/openrouter`, `/byok/openai` для тарифа «Свой API · Навсегда».
4. **Интерактивные хоткеи (клавиатура + мышь):** клик на действие → нажатие любой клавиши или кнопки мыши (`Mouse4`, `Mouse5`, `MouseMid`, `Alt+RMB`) с подавлением навигации браузера.
5. **Авто-режим (F6) с настройками и живым таймером:** умный режим (при смене задания) или таймер каждые N сек, пауза после ответа, чувствительность и обратный отсчёт секунд прямо на панели.
6. **Стабильные плавающие карточки ответов возле заданий** (с индивидуальным крестиком `×`) + **выпадающее меню истории** до 25 прошлых ответов.
7. **Стелс-режим:** скрытие всех окон из захвата экрана (`WDA_EXCLUDEFROMCAPTURE`), отсутствие в Alt+Tab и на панели задач, обычный курсор-стрелка без ладоней и стрелок ресайза.

## Команды

- Пересобрать `RuntimeBroker.exe`:
  ```powershell
  cd v4\client
  python -m PyInstaller --noconfirm --clean RuntimeBroker.spec
  ```
- Запустить тесты `v4`:
  ```powershell
  python -m unittest v4/tests/test_client.py v4/tests/test_server.py -v
  ```

maked by scandal099
