@echo off
rem Ask a running JCufar to stop (also the one started by autostart).
rem  stop.bat           - polite stop, waits up to 30 seconds
rem  stop.bat --force   - kills the process if it does not react
setlocal
cd /d "%~dp0"
title JCufar - stop
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py stop %*
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
