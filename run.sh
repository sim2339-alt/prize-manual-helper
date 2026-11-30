#!/usr/bin/env bash
# PC 반자동 응모 도우미 - macOS / Linux 실행기
set -e
cd "$(dirname "$0")"

echo "============================================================"
echo "  PC 반자동 응모 도우미를 준비합니다."
echo "============================================================"

PY=""
if command -v python3 >/dev/null 2>&1; then
  PY="python3"
elif command -v python >/dev/null 2>&1; then
  PY="python"
fi
if [ -z "$PY" ]; then
  echo "[안내] Python 3.10 이상이 필요합니다. https://www.python.org/downloads/"
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] 전용 Python 환경을 만듭니다..."
  "$PY" -m venv .venv
fi

VPY=".venv/bin/python"

if [ ! -f ".venv/.pmh_ready" ]; then
  echo "[2/3] 필요한 프로그램을 설치합니다. 처음 한 번만 몇 분 걸립니다..."
  "$VPY" -m pip install --upgrade pip
  "$VPY" -m pip install -r requirements.txt
  "$VPY" -m playwright install chromium
  touch .venv/.pmh_ready
fi

echo "[3/3] 도우미를 시작합니다. 잠시 뒤 브라우저가 열립니다..."
echo
exec "$VPY" web_ui.py "$@"
