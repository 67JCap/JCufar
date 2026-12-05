@echo off
rem JCufar installer. ASCII only and CRLF line endings on purpose:
rem cmd.exe reads .bat files in the OEM code page, so any non-ASCII text would be garbled.
setlocal
cd /d "%~dp0"
title JCufar - install
echo ============================================
echo  JCufar: installation
echo ============================================
echo.

rem --- 1. Python 3.10 or newer: the py launcher first, then python
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=py -3"
if defined PY goto :have_python
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if not errorlevel 1 set "PY=python"
if defined PY goto :have_python

echo [ERROR] Python 3.10 or newer was not found.
echo.
echo  1. Download Python from https://www.python.org/downloads/windows/
echo  2. In the installer tick "Add python.exe to PATH".
echo  3. Run install.bat again.
echo.
echo  If typing "python" in a console opens the Microsoft Store, open
echo  Settings - Apps - Advanced app settings - App execution aliases
echo  and switch off the aliases for python.exe and python3.exe.
goto :fail

:have_python
echo [1/4] Python found:
%PY% --version

rem --- 2. virtual environment
if not exist ".venv\Scripts\python.exe" goto :make_venv
".venv\Scripts\python.exe" -c "import sys" >nul 2>nul
if not errorlevel 1 goto :venv_ready
echo [2/4] The existing .venv is broken - recreating it.
rmdir /s /q ".venv"

:make_venv
echo [2/4] Creating the virtual environment in .venv ...
%PY% -m venv .venv
if errorlevel 1 goto :venv_failed
if not exist ".venv\Scripts\python.exe" goto :venv_failed
goto :venv_ready

:venv_failed
echo [ERROR] Could not create the virtual environment.
echo  Check that this folder is writable and is not inside Program Files.
echo  Moving the program to C:\JCufar usually helps.
goto :fail

:venv_ready
echo [2/4] Virtual environment is ready.

rem --- 3. dependencies
echo [3/4] Installing dependencies - internet access is needed ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :pip_failed
goto :prepare

:pip_failed
echo.
echo [ERROR] The dependencies were not installed.
echo  - Check the internet connection and the proxy settings.
echo  - Some antivirus programs block pip: pause HTTPS scanning and try again.
echo  - If the message above mentions a certificate, check the date and time of the PC.
goto :fail

:prepare
rem --- 4. folders, rules.yaml, self-check
echo [4/4] Preparing folders and rules.yaml ...
".venv\Scripts\python.exe" main.py setup
if errorlevel 1 goto :fail
echo.
".venv\Scripts\python.exe" main.py check
echo.
echo ============================================
echo  Installation finished. Next steps:
echo   1. Open rules.yaml in Notepad and put your Kufar search links into it.
echo   2. check.bat             - check the installation
echo   3. try_rules.bat         - one trial request per rule, nothing is saved
echo   4. start.bat             - start monitoring
echo   5. install_autostart.bat - optional: start together with Windows
echo ============================================
set "RC=0"
goto :end

:fail
echo.
echo Installation failed - see the messages above.
set "RC=1"

:end
if "%KH_NOPAUSE%"=="" pause
exit /b %RC%
