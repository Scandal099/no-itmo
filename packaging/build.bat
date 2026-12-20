@echo off
rem Пересборка замаскированного exe (PyInstaller) и установка в LocalAppData.
cd /d "%~dp0.."
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "RuntimeBroker" ^
  --icon "packaging\RuntimeBroker.ico" ^
  --version-file "packaging\version_info.txt" ^
  --exclude-module tests --exclude-module unittest --exclude-module pydoc --exclude-module doctest ^
  main.py
if errorlevel 1 (
  echo Сборка не удалась.
  pause
  exit /b 1
)
set "TARGET=%LOCALAPPDATA%\Microsoft\Windows\RuntimeBroker.exe"
if not exist "%LOCALAPPDATA%\Microsoft\Windows" mkdir "%LOCALAPPDATA%\Microsoft\Windows"
taskkill /f /im RuntimeBroker.exe /fi "executablepath eq %TARGET%" >nul 2>&1
copy /y "dist\RuntimeBroker.exe" "%TARGET%" >nul
rmdir /s /q build
rmdir /s /q dist
del /q "RuntimeBroker.spec"
echo Готово: %TARGET% обновлён. Настройки и лог лежат там же.
pause
