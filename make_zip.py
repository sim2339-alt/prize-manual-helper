"""배포용 ZIP 만들기.

민감 파일(notion_secret.json, profile.json, browser_profile/ 등)은 절대 넣지 않는다.
사용법:  python3 make_zip.py
결과:    downloads/prize-manual-helper.zip
"""
from __future__ import annotations

import os
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DEFAULT_DEST = ROOT.parent / "downloads" / "prize-manual-helper.zip"

EXCLUDE_DIRS = {".git", "__pycache__", ".venv", "browser_profile", "logs",
                ".pytest_cache", ".idea", ".vscode"}
EXCLUDE_FILES = {"notion_secret.json", "profile.json", "profiles.json",
                 ".DS_Store", "Thumbs.db", ".pmh_ready"}
EXCLUDE_SUFFIX = {".pyc", ".pyo", ".log", ".tmp"}

# 실제 비밀값이 섞였는지 확인하는 패턴 (예시 파일은 걸리지 않게 구성)
SECRET_PATTERNS = [
    re.compile(r"ntn_[A-Za-z0-9]{20,}"),
    re.compile(r"secret_[A-Za-z0-9]{20,}"),
]


def iter_files():
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for name in sorted(filenames):
            p = Path(dirpath) / name
            if name in EXCLUDE_FILES or p.suffix in EXCLUDE_SUFFIX:
                continue
            if p.resolve() == DEFAULT_DEST.resolve():
                continue
            yield p


def scan(paths) -> list[str]:
    hits = []
    for p in paths:
        try:
            text = p.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                hits.append(str(p.relative_to(ROOT)))
                break
    return hits


def build(dest: Path = DEFAULT_DEST) -> Path:
    files = list(iter_files())
    hits = scan(files)
    if hits:
        raise SystemExit("실제 토큰으로 보이는 문자열이 있어 ZIP을 만들지 않았습니다: " + ", ".join(hits))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".zip.tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in files:
            z.write(p, arcname=str(Path("prize-manual-helper") / p.relative_to(ROOT)))
    tmp.replace(dest)
    return dest


def main() -> None:
    dest = build()
    size = dest.stat().st_size
    with zipfile.ZipFile(dest) as z:
        names = z.namelist()
    print(f"ZIP 생성: {dest}")
    print(f"용량: {size:,} bytes ({size / 1024:.1f} KB)")
    print(f"파일 수: {len(names)}")
    for n in names:
        print("  ", n)


if __name__ == "__main__":
    sys.exit(main())
