@echo off
rem Start JCufar automatically when you log in to Windows (no console window).
setlocal
cd /d "%~dp0"
title JCufar - autostart
set "RC=1"
if not exist ".venv\Scripts\pythonw.exe" goto :no_venv
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart_install.ps1"
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
