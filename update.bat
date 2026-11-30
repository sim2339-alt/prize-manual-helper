@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title Prize Manual Helper - Auto Update

echo ============================================================
echo   Updating Prize Manual Helper from GitHub...
echo ============================================================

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

%PY_EXE% -c "import io, os, shutil, urllib.request, zipfile; url='https://github.com/sim2339-alt/prize-manual-helper/archive/refs/heads/main.zip'; skip={'notion_secret.json','profiles.json','profile.json','browser_profile','.venv','.git'}; print('Downloading...'); data=urllib.request.urlopen(url, timeout=30).read(); z=zipfile.ZipFile(io.BytesIO(data)); top=z.namelist()[0].split('/')[0]+'/'; cnt=0
for m in z.infolist():
 if m.is_dir(): continue
 rel=m.filename[len(top):]
 if not rel or rel.split('/')[0] in skip: continue
 dst=os.path.join('.', *rel.split('/'))
 os.makedirs(os.path.dirname(dst) or '.', exist_ok=True)
 with open(dst, 'wb') as f: f.write(z.read(m.filename))
 cnt+=1
print(f'[OK] Updated {cnt} files!')"
if errorlevel 1 (
  echo.
  echo [ERROR] Update failed. Check internet connection or GitHub visibility.
  pause
  exit /b 1
)
echo.
echo Done! Your profiles and Notion token were kept.
echo Run run.bat to start.
pause
