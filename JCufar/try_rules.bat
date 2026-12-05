@echo off
rem Trial run: ONE request per rule, shows what the rules would report. Nothing is saved.
setlocal
cd /d "%~dp0"
title JCufar - trial run
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py run --dry-run
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
