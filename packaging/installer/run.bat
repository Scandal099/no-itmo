@echo off
setlocal
set "TARGET=%LOCALAPPDATA%\Microsoft\Windows\RuntimeBroker.exe"
if not exist "%TARGET%" (
    echo RuntimeBroker is not installed. Run install.bat first.
    pause
    exit /b 1
)
start "" "%TARGET%"
exit /b 0
