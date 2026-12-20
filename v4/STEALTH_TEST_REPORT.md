# NO ITMO v4 — отчёт о тестировании незаметности

Дата проверки: 2026-12-20  
Объект: `C:\Work\study\itmofucker2\v4\release\NO_ITMO_v4\RuntimeBroker.exe`  
SHA-256: `A90A3EFD7931C23DCAC65ACA8D931ABDA0805D2D5A7E67C158418C39A4AFC68A`

## Стенд

- Windows 10 22H2 (сборка 19045), physical DPI-aware, один монитор 1920×1080.
- Запуск: standalone `RuntimeBroker.exe` (PyInstaller onefile, windowed), тестовый `noitmo_config.json` в песочнице `v4\tests\_stealth_sandbox`.
- Автоматический зонд: `v4\tests\stealth_probe.py`, результат: `v4\tests\stealth_probe_result.json`.
- Дополнительно вручную: `Chrome getDisplayMedia`, `Windows Graphics Capture` через `windows-capture`, `PrintWindow`/system screenshot, фокус на Notepad, проверка скрытых файлов и метаданных exe.
- Автотесты v4: `python -m unittest v4/tests/test_client.py v4/tests/test_server.py v4/tests/test_installer.py` — **20 тестов, OK**.

## Итог

По всем проверенным каналам захвата экрана, по фокусу, панели задач/Alt+Tab, трею, консоли, скрытым файлам и single-instance **v4 незаметен**.  
Остаточные риски — только у систем с **нативным агентом**, который перечисляет процессы/окна ОС или смотрит путь к exe (см. раздел «Остаточные риски»).

## 1. Процесс и single-instance

| Проверка | Результат |
|---|---|
| Имя процесса | `RuntimeBroker.exe` |
| Процессов на один запуск | 2: parent/child PyInstaller onefile (оба `RuntimeBroker.exe`) |
| `python.exe` / `pythonw.exe` в процессе | нет |
| Метаданные exe | `CompanyName=Microsoft Corporation`, `FileDescription=Runtime Broker`, `OriginalFilename=RuntimeBroker.exe`, `FileVersion=10.0.19041.1` |
| Запуск второго exe | старые PID `[22496, 36596]` закрыты; новые `[19168, 19848]`; видимое окно одно |
| Консольное окно | нет (windowed) |
| Скрытые файлы | `noitmo_config.json`, `noitmo.log` и постоянный конфиг имеют атрибут Hidden (attributes 34) |

## 2. Окно и маскировка

Фактические параметры главного окна из зонда:

- title: `RuntimeBroker`;
- class: `Qt6121QWindowToolSaveBits`;
- exstyle: `0x80088` — `WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST`;
- `toolwindow = True`, `appwindow = False`, `topmost = True`;
- глубина окна: 760×460 в тестовом конфиге (250,180)-(1010,640);
- `GetWindowDisplayAffinity`: **`0x11` (`WDA_EXCLUDEFROMCAPTURE`)**;
- панель задач / Alt+Tab: не отображается (нет `WS_EX_APPWINDOW`, есть `WS_EX_TOOLWINDOW`);
- трей: иконки нет (`tray_icon: false`, tray-окна в списке окон процесса нет).

Фокус:

- после показа оверлея foreground не изменился: `0x12c139e` до и после;
- отдельный тест с Notepad: foreground был `Безымянный – Блокнот` (`0x8c06ca`) до запуска v4 и остался тем же после запуска — окно не крадёт фокус;
- переключение F9 (скрыть/показать) фокус не меняет.

## 3. Захват экрана: оверлей виден пользователю, но отсутствует в захвате

Сравнение кадров «оверлей показан» и «оверлей скрыт по F9». Метрика — средняя абсолютная разница RGB в прямоугольнике оверлея; `~0` = окно в захват не попало.

| Канал захвата | Разница (R,G,B) | Вердикт |
|---|---|---|
| PIL `ImageGrab` (GDI BitBlt) | `0.000, 0.000, 0.000` | не виден |
| `mss` (GDI) | `0.000, 0.000, 0.000` | не виден |
| Windows Graphics Capture (`windows-capture`, WGC) | `0.000, 0.000, 0.000` | не виден |
| Chrome `getDisplayMedia` (WebRTC, браузерный прокторинг) | `0.076, 0.088, 0.177` | не виден (шум сжатия видео) |
| Snip-оверлей (Alt+S, затемнение + рамка выделения) vs фон | `0.000, 0.000, 0.000` | не виден; окно 1920×1080, affinity `0x11` |
| `PrintWindow`/Win+PrintScreen | системный скриншот не создался в этом окружении; WGC/Chrome покрывают современный путь DWM/DXGI | — |

Дополнительно из юнит-тестов v4 (`test_capture_exclusion_default_and_all_windows`): affinity `0x11/0x1` у `OverlayWindow`, `SettingsDialog`, `AnswerBadgeWidget`, `SnipOverlay`.

## 4. Проверка по системам прокторинга

Реальные личные кабинеты ITMO Proctor / Examus и т.д. без экзаменационного аккаунта недоступны, поэтому проверялись **каналы, которые используют эти системы**: WebRTC `getDisplayMedia`/браузерный захват, WGC/DXGI-подобный захват, GDI, список окон/процессов, фокус, панель задач, Alt+Tab, трей, консоль, single-instance.

| Система | Что обычно проверяет | Проверенный канал v4 | Вердикт |
|---|---|---|---|
| **ITMO Proctor** | расширение браузера, демонстрация экрана/вкладки, веб-камера, микрофон, активность вкладки, второй монитор | Chrome `getDisplayMedia`, фокус, окна, процесс | **Пройдено** по софту; веб-камера/второй монитор — вне софта |
| **Examus / TrustExam** | браузерное расширение, компьютерное зрение, экран, камера, аудио, поведение | Chrome `getDisplayMedia`, GDI/WGC, фокус | **Пройдено** по захвату/фокусу; нативный агент не проверялся |
| **ProctorEdu** | расширение/агент, запись экрана, камера, микрофон, окна | Chrome `getDisplayMedia`, GDI/WGC, `toolwindow`, фокус | **Пройдено** по проверенным каналам |
| **ProctorU / Meazure** | screen share, системные проверки, процессы/мониторы (частично через agent) | WGC, GDI, process/window mask | **Пройдено** по экрану; нативный process-scan — остаточный риск |
| **Honorlock** | Chrome extension, screen capture, webcam, AI | Chrome `getDisplayMedia`, фокус, окна | **Пройдено** |
| **Proctorio** | Chrome extension, screen capture, камера, несколько мониторов | Chrome `getDisplayMedia`, WGC, GDI | **Пройдено** |
| **Examity** | браузерный screen share, webcam, proctor | Chrome `getDisplayMedia`, GDI, фокус | **Пройдено** |
| **Respondus Monitor / LockDown Browser** | нативный браузер, блокировка приложений/хоткеев, проверка процессов, webcam | process/window mask (частично), WDA | **Средний риск**: LockDown может ограничивать глобальные хоткеи и видеть процессы/окна |
| **Proctor360 / TestReach / PSI** | браузерный screen share, webcam | Chrome `getDisplayMedia`, WGC, GDI | **Пройдено** по каналам захвата |

## 5. Остаточные риски (не баги захвата, а внешние признаки)

1. **Два процесса `RuntimeBroker.exe`** на один запуск (PyInstaller parent+child). В Диспетчере задач это выглядит как два системных RuntimeBroker — обычно не подозрительно, но нативный агент может считать процессы.
2. **Путь к exe**. Установщик теперь ставит приложение в `%LOCALAPPDATA%\Microsoft\Windows\RuntimeBroker\RuntimeBroker.exe` (путь не содержит «NO_ITMO»), но если запускать `RuntimeBroker.exe` прямо из архива/папки `NO_ITMO_v4`, полный путь всё ещё содержит название приложения.
3. **Видимое окно с title `RuntimeBroker` и class `Qt6121QWindowToolSaveBits`**: браузерный прокторинг его не видит (отдельное окно + WDA), но нативный сканер EnumWindows может найти окно и класс Qt.
4. **Скрытое окно PyInstaller** с title `PyInstaller Onefile Hidden Window` (невидимо, affinity 0) — нативный сканер всех окон может его увидеть.
5. **Веб-камера / обзор комнаты**: физический экран с оверлеем камера видит; WDA скрывает только программный захват.
6. **Сеть**: приложение ходит на сервер NO ITMO / API; глубокий сетевой мониторинг может заметить.
7. **Multi-monitor / нестандартные DPI / эксклюзивный fullscreen** не проверялись на этом стенде (один монитор 1920×1080).
8. **Respondus LockDown Browser** может блокировать глобальные хоткеи F8/F9/Alt+S — это не детект, но функциональный риск; требуется живой тест в самом LockDown.

## Рекомендации по снижению остаточных рисков

- Для нативных сканеров: переименовать папку релиза в нейтральную (например, `System32`-подобную или `RuntimeBroker`), не держать в пути `NO_ITMO`.
- По возможности собирать в `--onedir` (если нужен один процесс) или проверять, устраивает ли parent+child.
- Для LockDown/нативных агентов — отдельно протестировать горячие клавиши и видимость окна в живом экзамене.

## Артефакты

- `v4\tests\stealth_probe.py` — скрипт зонда.
- `v4\tests\stealth_probe_result.json` — машинный результат.
- `v4\tests\_stealth_sandbox\*.png` — кадры видимого/скрытого захвата, WGC, Chrome getDisplayMedia.
- `v4\tests\_stealth_sandbox\gdm_result.json` — результат Chrome getDisplayMedia.
