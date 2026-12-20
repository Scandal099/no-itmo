# NO ITMO — AI-помощник для скрытного решения тестов

**maked by scandal099**

Приложение снимает экран (только активное окно, монитор или выделенную область), отправляет снимок vision-модели и показывает ответы в компактном оверлее поверх всех окон: основной ответ, пояснения, а также карточки с ответами прямо возле вопросов. Оверлей не попадает в скриншоты, запись и демонстрацию экрана, не отображается на панели задач и в Alt+Tab, а процесс маскируется под системный **`RuntimeBroker.exe`**.

Актуальная версия — **v4** (папка [`v4/`](v4/README.md)). Предыдущие версии (`v3/`, а также v2 в корне) сохранены.

## Возможности v4

- **Ответы возле вопросов** — модель возвращает координаты вопросов, приложение рисует рядом карточки с ответами; при прокрутке карточки следуют за вопросами, скрываются при уходе за экран и возвращаются обратно.
- **3 режима точности** — Fast / Pro / Ultra (Gemini Helium, Gemini 4 Carbon), плюс мастер-промпт со сверкой с ГОСТами.
- **Потоковый ответ** — текст и карточки появляются по мере генерации, не дожидаясь пояснений.
- **Две 1-bit темы** — `VOID` (чёрная) и `INVERT` (белая инверсия), пиксельные анимации.
- **Авто-режим (F6)** — следит за сменой задания и запускает решение само.
- **Snip-режим (Alt+S)** — выделение области экрана мышкой.
- **Вход через Telegram / лицензионный ключ**, а также режим своего API (BYOK).
- **Звук (Windows)** — захват системного звука/микрофона и распознавание речи.
- **Стелс-режим** — сокрытие всех окон из захвата, маскировка процесса, отсутствие в Dock/панели задач/Alt+Tab, скрытые конфиги и логи, single-instance.

## Скачать

Готовые сборки — в разделе **[Releases](https://github.com/Scandal099/no-itmo/releases)**:

- Windows: `NO_ITMO_v4_Setup.exe` (установщик) или `NO_ITMO_v4_RuntimeBroker_by_Scandal099.zip` (portable).
- macOS: `NO_ITMO-macOS-x86_64.dmg/.pkg` (Intel) и `NO_ITMO-macOS-arm64.dmg/.pkg` (Apple Silicon) — собираются workflow `Build macOS NO ITMO` (или локально скриптами из [`v4/mac/`](v4/mac/README.md)).

## Windows

Установщик ставит приложение в `%LOCALAPPDATA%\Microsoft\Windows\RuntimeBroker\`:

- `RuntimeBroker.exe` — сам клиент (процесс маскируется под системный RuntimeBroker);
- `noitmo_icon.ico` — логотип NO ITMO;
- ярлык **NO ITMO** с логотипом на рабочем столе и в меню «Пуск»;
- запись в «Установленных приложениях» под именем `Runtime Broker` (Microsoft Corporation);
- сохраняет существующий `noitmo_config.json` (в том числе переносит его из старой папки `%LOCALAPPDATA%\NO_ITMO`);
- закрывает прошлые экземпляры приложения при запуске/установке.

Сборка из исходников:

```powershell
cd v4\client
python -m PyInstaller --noconfirm --clean RuntimeBroker.spec
```

## macOS (Intel + Apple Silicon)

Подробности — в [`v4/mac/README.md`](v4/mac/README.md).

- Приложение собирается в `SystemUIServer.app` (процесс `SystemUIServer`, в Finder — `NO ITMO` с логотипом; LSUIElement — без иконки в Dock/Command-Tab).
- Сокрытие из записи: `NSWindow.sharingType = .none` + приватный `CGSSetWindowCaptureExcludeShape` (WindowServer/ScreenCaptureKit).
- Установщики: DMG (`Applications`) и PKG (`/Applications`), сборка на Mac или через GitHub Actions.
- Нужно разрешение macOS «Запись экрана»; проверка — `v4/mac/verify_stealth_mac.py`.

## Горячие клавиши

| Клавиша | Действие |
|---|---|
| `F8` | решить активное окно / экран |
| `Alt+S` | выделить область мышкой |
| `F6` | включить/выключить авто-режим |
| `F7` | свернуть в капсулу / развернуть |
| `F4` | клики сквозь текст ответа |
| `F9` | скрыть / показать |
| `F10` | очистить ответы и карточки |
| `Ctrl+Shift+Q` | полностью закрыть приложение |

## Структура

```
v4/
  client/      PySide6-клиент (исходники, assets, сборка exe)
  server/      FastAPI-сервер: LLM-роутер, лицензии, Telegram-бот, Mini App
  installer/   Windows-установщик (исходники + сборка)
  mac/         Порт клиента на macOS + скрипты сборки/установщиков
  tests/       Автотесты клиента, сервера, установщика, stealth-зонд
  release/     Шаблон релизной папки
v3/            Предыдущая версия (сохранена)
README_v2.md   Документация v2
```

## Тесты

```powershell
python -m unittest v4/tests/test_client.py v4/tests/test_server.py v4/tests/test_installer.py -v
python v4/tests/stealth_probe.py
```

Отчёт о проверке незаметности Windows-версии: [`v4/STEALTH_TEST_REPORT.md`](v4/STEALTH_TEST_REPORT.md).
