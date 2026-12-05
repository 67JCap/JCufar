@echo off
rem Remove the autostart of JCufar (scheduled task and/or Startup-folder shortcut).
setlocal
cd /d "%~dp0"
title JCufar - remove autostart
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0autostart_uninstall.ps1"
set "RC=%ERRORLEVEL%"
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
