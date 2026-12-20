# NO ITMO v4 — версия для macOS (Intel + Apple Silicon)

Полный порт клиента v4 на macOS. Маскировка и сокрытие из записи реализованы нативными
средствами Cocoa/AppKit (PyObjC), а не Windows-API.

## Что уже перенесено

- Тот же интерфейс NO ITMO v4 (Void / Invert, пиксельные анимации, история ответов, автo-режим,
  карточки ответов возле вопросов, snip-выделение области, логин через Telegram/лицензию).
- Прямой режим (BYOK Gemini/OpenRouter/OpenAI) и серверный режим — тем же API-клиентом.
- Захват экрана: активное окно / монитор / весь экран / выделенная область (mss, 4:4:4 JPEG).
- Сокрытие из записи экрана: для всех окон (панель, карточки, настройки, логин, snip, меню)
  выставляется `NSWindow.sharingType = .none` **и** приватный WindowServer-фильтр
  `CGSSetWindowCaptureExcludeShape` (CoreGraphics/SkyLight, тот же приём использует Chromium
  для privacy overlay) — это исключает окно уже на уровне WindowServer, в том числе для
  ScreenCaptureKit-рекордеров. Дополнительно окно поднимается на уровень
  `NSScreenSaverWindowLevel`, получает `CanJoinAllSpaces | FullScreenAuxiliary` —
  панель остаётся поверх полноэкранных приложений и не попадает в screencapture/запись.
- Маскировка:
  - app bundle называется `SystemUIServer.app`, исполняемый файл/процесс `SystemUIServer`
    (нативный системный процесс macOS, пользовательского уровня);
  - в Finder/Applications приложение показывается как `NO ITMO` с логотипом `AppIcon.icns`;
  - `CFBundleIdentifier = com.apple.systemuiserver.agent`;
  - `LSUIElement = true` — нет иконки в Dock и в Command-Tab;
  - `NSProcessInfo.processName = SystemUIServer`;
  - при запуске прошлые экземпляры закрываются (по bundle id).
- Выход — `Ctrl+Shift+Q`, скрыть/показать — `F9`; глобальные клавиши — через Carbon
  `RegisterEventHotKey` (не требуют Accessibility-разрешения).
- Звук: микрофон через `sounddevice`; системный звук — через виртуальное loopback-устройство
  (BlackHole / Loopback / Soundflower), если оно установлено.
- Конфиг и лог: `~/Library/Application Support/SystemUIServer/` (файлы помечаются `UF_HIDDEN`).
  При первом запуске стартовый `noitmo_config.json` берётся из ресурсов `.app`.

## Что нужно разрешить macOS

При первом запуске macOS спросит **«Запись экрана»** (Screen Recording) — без этого
захват экрана и сокрытие из записи работать не будут. Если окно-запрос не появилось:
`Системные настройки → Конфиденциальность и безопасность → Запись экрана` → включить
`SystemUIServer`. После включения может потребоваться перезапуск приложения.
Для микрофона — аналогично разрешение «Микрофон».

> Важно про сокрытие из записи: на macOS нет публичного аналога Windows
> `WDA_EXCLUDEFROMCAPTURE`. Используются `NSWindow.sharingType = .none` +
> `CGSSetWindowCaptureExcludeShape` (private API, стабильно работает на macOS 11–15;
> применяется Chromium для privacy overlay). Если будущая macOS изменит приватный API,
> `sharingType` останется как фолбэк. Проверить на конкретном Mac:
> `python verify_stealth_mac.py` и запись в вашем рекордере.

## Сборка

Сборка выполняется **только на Mac** (PyInstaller не умеет кросс-компилировать с Windows).

### Вариант 1: одна универсальная сборка (Intel + Apple Silicon)

Нужен `python.org` Python **universal2** (установщик с python.org) и Xcode Command Line Tools:

```bash
cd v4/mac/client
chmod +x build_macos.sh ../installer/*.sh
./build_macos.sh universal2
```

Скрипт создаст `.venv-macos`, поставит зависимости (`PySide6`, `pyobjc`, `mss`, `Pillow`,
`requests`, `numpy`, `sounddevice`), соберёт `dist/SystemUIServer.app`, пропишет
`LSUIElement` и подпишет ad-hoc.

### Вариант 2: отдельные сборки под Intel и Apple Silicon (надёжнее)

На Intel Mac:

```bash
cd v4/mac/client
./build_macos.sh x86_64
```

На Apple Silicon Mac:

```bash
cd v4/mac/client
./build_macos.sh arm64
```

Если Python на машине не universal2, `./build_macos.sh` сам выберет текущую архитектуру.

### Установщики

DMG (перетащить `SystemUIServer.app` в `Applications`):

```bash
cd v4/mac/installer
./build_dmg.sh ../client/dist/SystemUIServer.app NO_ITMO-macOS-arm64.dmg
```

PKG (ставит приложение в `/Applications`):

```bash
./build_pkg.sh ../client/dist/SystemUIServer.app NO_ITMO-macOS-arm64.pkg
```

Для подписи Developer ID:

```bash
export DEVELOPER_ID_APPLICATION="Developer ID Application: ..."
export DEVELOPER_ID_INSTALLER="Developer ID Installer: ..."
```

Без подписи и notarization приложение придётся открыть через
`Правый клик по NO ITMO / SystemUIServer.app → Открыть` (или снять quarantine:
`xattr -dr com.apple.quarantine /Applications/SystemUIServer.app`).

### Автосборка через GitHub Actions

Файл `v4/mac/github_actions_build-macos.yml` — готовый workflow. Положите его в
`.github/workflows/build-macos.yml` в репозитории; он соберёт два артефакта:
`NO_ITMO-macOS-x86_64.dmg/.pkg` и `NO_ITMO-macOS-arm64.dmg/.pkg`
(на `macos-15-intel` и `macos-15`). Универсальную сборку можно получить локально на Mac
с universal2 Python.

## Запуск для разработки

```bash
cd v4/mac/client
python3 -m venv .venv-macos
source .venv-macos/bin/activate
pip install -r requirements-macos.txt
python main.py
```

Проверка сокрытия из `screencapture` на конкретном Mac:

```bash
cd v4/mac
source client/.venv-macos/bin/activate   # если уже собирали
python verify_stealth_mac.py
```

Скрипт создаёт яркое тестовое окно, выставляет `NSWindow.sharingType = .none`
и сравнивает системные скриншоты до/после — должно быть `OK`.

## Ограничения mac-версии

- Кнопки мыши (Mouse4/Mouse5/средняя/Alt+RMB) как глобальные хоткеи не поддерживаются —
  используются клавиатурные комбинации (F8, Alt+S, F6, F7, F4, F9, F10, Ctrl+Shift+Q).
- Системный звук без BlackHole/Loopback недоступен (ограничение macOS).
- Нужно разрешение «Запись экрана»; после обновления приложения macOS может попросить его заново.
- Для ScreenCaptureKit используется приватный `CGSSetWindowCaptureExcludeShape`; на
  будущих версиях macOS его могут переименовать/убрать — тогда продолжит работать
  `NSWindow.sharingType = .none` (проверьте `verify_stealth_mac.py`).
- Для распространения без предупреждений Gatekeeper нужна подпись Developer ID + notarization.
