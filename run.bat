@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Prize Manual Helper

echo ============================================================
echo   Starting Prize Manual Helper...
echo ============================================================

set "PY="
where py >nul 2>nul && set "PY=py -3"
if defined PY goto :have_py
where python >nul 2>nul && set "PY=python"
if defined PY goto :have_py

echo.
echo [INFO] Python 3.10+ is required.
echo Opening download page. Please check Add Python to PATH.
start "" "https://www.python.org/downloads/"
echo After installation, double-click run.bat again.
pause
exit /b 1

:have_py
if exist ".venv\Scripts\python.exe" goto :have_venv
echo [1/3] Creating Python virtual environment...
%PY% -m venv .venv
if errorlevel 1 goto :error

:have_venv
set "VPY=.venv\Scripts\python.exe"
if exist ".venv\.pmh_ready" goto :run_app
echo [2/3] Installing dependencies and Chromium (first run only)...
"%VPY%" -m pip install --upgrade pip
if errorlevel 1 goto :error
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 goto :error
"%VPY%" -m playwright install chromium
if errorlevel 1 goto :error
echo ready>".venv\.pmh_ready"

:run_app
echo [3/3] Starting web UI... Browser will open shortly.
echo.
"%VPY%" web_ui.py
goto :end

:error
echo.
echo [ERROR] Setup failed. Please check the messages above.
echo - Verify internet connection and run run.bat again.
echo - See README.md for troubleshooting.
pause
exit /b 1

:end
echo.
echo Helper stopped. You may close this window.
pause
endlocal
