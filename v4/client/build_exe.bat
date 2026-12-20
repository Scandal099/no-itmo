@echo off
rem Build standalone RuntimeBroker.exe (PyInstaller onefile, windowed) for v4 client.
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "RuntimeBroker" ^
  --icon "..\..\packaging\RuntimeBroker.ico" ^
  --version-file "..\..\packaging\version_info.txt" ^
  --add-data "assets;assets" ^
  --exclude-module tests --exclude-module unittest --exclude-module pydoc --exclude-module doctest ^
  main.py
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)
echo Built: %~dp0dist\RuntimeBroker.exe
pause
