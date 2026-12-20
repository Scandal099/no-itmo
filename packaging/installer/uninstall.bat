@echo off
setlocal
title RuntimeBroker Uninstall - maked by Scandal099
set "TARGET_DIR=%LOCALAPPDATA%\Microsoft\Windows"
set "TARGET=%TARGET_DIR%\RuntimeBroker.exe"
echo.
echo  RuntimeBroker uninstall  ^|  maked by Scandal099
echo.
choice /C YN /N /M "Remove RuntimeBroker and its settings (config.json, API key)? [Y/N]: "
if errorlevel 2 exit /b 0
taskkill /F /IM RuntimeBroker.exe /FI "EXECUTABLEPATH EQ %TARGET%" >nul 2>&1
timeout /t 1 /nobreak >nul
attrib -h -s "%TARGET_DIR%\config.json" >nul 2>&1
attrib -h -s "%TARGET_DIR%\RuntimeBroker.log" >nul 2>&1
del /F /Q "%TARGET%" >nul 2>&1
del /F /Q "%TARGET_DIR%\config.json" >nul 2>&1
del /F /Q "%TARGET_DIR%\RuntimeBroker.log" >nul 2>&1
del /F /Q "%TARGET_DIR%\RuntimeBroker.log.1" >nul 2>&1
echo [OK] RuntimeBroker removed. maked by Scandal099
timeout /t 2 /nobreak >nul
exit /b 0
