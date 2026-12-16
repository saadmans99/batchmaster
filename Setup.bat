@echo off
rem One-time setup: creates the .venv environment and installs Batchmaster into it.
cd /d "%~dp0"
title Batchmaster setup
echo Setting up Batchmaster in %CD%
echo.
if exist ".venv\Scripts\python.exe" goto install
where python >/dev/null 2>nul
if errorlevel 1 (
  echo Python was not found. Install Python 3.10 or newer from https://www.python.org/downloads/
  echo and tick "Add python.exe to PATH" in the installer, then run this file again.
  pause
  exit /b 1
)
echo Creating the virtual environment (.venv) ...
python -m venv .venv
if errorlevel 1 (
  echo Could not create the virtual environment.
  pause
  exit /b 1
)
:install
echo Installing the dependency (psutil) and Batchmaster ...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -q -e .
if errorlevel 1 goto failed
".venv\Scripts\python.exe" -m batchmaster --version
echo.
echo Setup finished. Double-click "Start Batchmaster.bat" to start.
pause
exit /b 0
:failed
echo.
echo Installation failed (see the messages above). Check your internet connection and try again.
pause
exit /b 1
