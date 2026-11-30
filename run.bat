@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"
title PC 반자동 응모 도우미

echo ============================================================
echo   PC 반자동 응모 도우미를 준비합니다.
echo ============================================================

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo.
  echo [안내] Python 3.10 이상이 필요합니다.
  echo 지금 설치 페이지를 엽니다. "Add Python to PATH"를 꼭 체크해 주세요.
  start "" "https://www.python.org/downloads/"
  echo 설치가 끝나면 이 파일을 다시 더블클릭해 주세요.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 전용 Python 환경을 만듭니다...
  %PY% -m venv .venv
  if errorlevel 1 goto :error
)

set "VPY=.venv\Scripts\python.exe"

if not exist ".venv\.pmh_ready" (
  echo [2/3] 필요한 프로그램을 설치합니다. 처음 한 번만 몇 분 걸립니다...
  "%VPY%" -m pip install --upgrade pip
  if errorlevel 1 goto :error
  "%VPY%" -m pip install -r requirements.txt
  if errorlevel 1 goto :error
  "%VPY%" -m playwright install chromium
  if errorlevel 1 goto :error
  echo ready>".venv\.pmh_ready"
)

echo [3/3] 도우미를 시작합니다. 잠시 뒤 브라우저가 열립니다...
echo.
"%VPY%" web_ui.py
goto :end

:error
echo.
echo [오류] 설치 중 문제가 생겼습니다. 위 메시지를 확인해 주세요.
echo - 인터넷 연결을 확인한 뒤 다시 실행해 보세요.
echo - 계속 안 되면 이 폴더의 README.md 문제 해결 부분을 봐 주세요.
pause
exit /b 1

:end
echo.
echo 도우미가 종료되었습니다. 이 창을 닫아도 됩니다.
pause
endlocal
