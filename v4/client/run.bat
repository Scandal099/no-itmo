@echo off
rem Launch v4 as RuntimeBroker.exe (system-like process name, no console window).
setlocal
cd /d "%~dp0"
for /f "delims=" %%P in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%P"
if not defined PYEXE (
    start "" pythonw "%~dp0main.py"
    exit /b 0
)
for %%D in ("%PYEXE%") do set "PYDIR=%%~dpD"
if not exist "%~dp0RuntimeBroker.exe" copy /y "%PYDIR%pythonw.exe" "%~dp0RuntimeBroker.exe" >nul
set "PATH=%PYDIR%;%PATH%"
start "" "%~dp0RuntimeBroker.exe" "%~dp0main.py"
