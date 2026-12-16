@echo off
rem Starts the Batchmaster server and opens the dashboard in your browser.
rem Keep this window open while you use Batchmaster; close it (or click "Stop server" on the page) to stop.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Batchmaster is not set up yet: double-click Setup.bat first.
  pause
  exit /b 1
)
set "PATH=%~dp0.venv\Scripts;%PATH%"
title Batchmaster server - keep this window open (close it to stop the server)
".venv\Scripts\python.exe" -m batchmaster serve --open %*
echo.
pause
