@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Prize Manual Helper - Auto Update

echo ============================================================
echo   Updating Prize Manual Helper from GitHub...
echo ============================================================

if exist ".git" (
  git pull origin main
  if errorlevel 1 goto :zip_update
  echo.
  echo [OK] Updated via git pull!
  pause
  exit /b 0
)

:zip_update
powershell -NoProfile -ExecutionPolicy Bypass -Command "& {
  $ErrorActionPreference = 'Stop';
  $url = 'https://github.com/sim2339-alt/prize-manual-helper/archive/refs/heads/main.zip';
  $zip = Join-Path $env:TEMP 'pmh_update.zip';
  $ext = Join-Path $env:TEMP 'pmh_update_ext';
  if (Test-Path $ext) { Remove-Item $ext -Recurse -Force }
  Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing;
  Expand-Archive -Path $zip -DestinationPath $ext -Force;
  $src = Get-ChildItem $ext -Directory | Select-Object -First 1;
  Get-ChildItem $src.FullName -Force | Where-Object { $_.Name -notin @('notion_secret.json','profiles.json','profile.json','browser_profile','.venv') } | ForEach-Object {
    Copy-Item $_.FullName -Destination (Get-Location) -Recurse -Force
  };
  Remove-Item $zip -Force -ErrorAction SilentlyContinue;
  Remove-Item $ext -Recurse -Force -ErrorAction SilentlyContinue;
}"
if errorlevel 1 goto :err
echo.
echo [OK] Update complete! Your profiles and Notion token were kept.
echo Run run.bat to start.
pause
exit /b 0

:err
echo.
echo [ERROR] Download failed.
echo If the repo is Private, make it Public on GitHub Settings
echo (no personal data or secrets are stored in the repo).
pause
exit /b 1
