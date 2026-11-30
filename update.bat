@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Prize Manual Helper - Auto Update

set "PY_EXE="
if exist ".venv\Scripts\python.exe" set "PY_EXE=.venv\Scripts\python.exe"
if not defined PY_EXE (
  where python >nul 2>&1 && set "PY_EXE=python"
)
if not defined PY_EXE (
  where py >nul 2>&1 && set "PY_EXE=py -3"
)
if not defined PY_EXE (
  echo [ERROR] Python not found. Run run.bat once first.
  pause
  exit /b 1
)

%PY_EXE% updater.py
