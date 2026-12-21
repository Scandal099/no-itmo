@echo off
rem Build standalone RuntimeBroker onedir (single process, windowed) for v4 client.
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean RuntimeBroker.spec
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)
echo Built: %~dp0dist\RuntimeBroker\RuntimeBroker.exe
pause
