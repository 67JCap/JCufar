@echo off
rem Check the installation and rules.yaml. Makes no requests to the site.
setlocal
cd /d "%~dp0"
title JCufar - check
set "RC=1"
if not exist ".venv\Scripts\python.exe" goto :no_venv
".venv\Scripts\python.exe" main.py check
set "RC=%ERRORLEVEL%"
goto :end

:no_venv
echo [ERROR] The program is not installed yet. Run install.bat first.

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
