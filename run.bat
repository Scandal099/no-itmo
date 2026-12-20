@echo off
rem Запуск именно этой версии (itmofucker2): локальный exe, иначе из исходников
rem через pythonw. Установленный в LocalAppData старый RuntimeBroker.exe не берём,
rem чтобы не запустить предыдущую версию.
cd /d "%~dp0"
if exist "%~dp0RuntimeBroker.exe" (
    start "" "%~dp0RuntimeBroker.exe"
) else (
    start "" pythonw "%~dp0main.py"
)
