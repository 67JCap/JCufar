@echo off
rem Start monitoring in this window. Close it or press Ctrl+C to stop; stop.bat also works.
setlocal
cd /d "%~dp0"
title JCufar
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py run
set "RC=%ERRORLEVEL%"
echo.
echo JCufar has stopped - exit code %RC%. Details: logs\jcufar.log
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
