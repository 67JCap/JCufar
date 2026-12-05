@echo off
rem Show whether JCufar is running, the state of every rule and the last errors.
setlocal
cd /d "%~dp0"
title JCufar - status
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py status
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
