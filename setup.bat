@echo off
rem Установка зависимостей ITMO Helper.
cd /d "%~dp0"
python -m pip install -r requirements.txt
pause
