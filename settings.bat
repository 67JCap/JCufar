@echo off
rem Interactive settings menu for JCufar (Telegram and search rules).
setlocal
cd /d "%~dp0"
title JCufar - settings
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py menu
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
