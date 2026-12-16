@echo off
rem Runs the automated test suite (about 40 seconds).
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Batchmaster is not set up yet: double-click Setup.bat first.
  pause
  exit /b 1
)
title Batchmaster tests
echo Running the automated tests (about 40 seconds) ...
".venv\Scripts\python.exe" -m unittest discover -s tests -t .
echo.
if errorlevel 1 (echo SOME TESTS FAILED - see above.) else (echo ALL TESTS PASSED.)
pause
