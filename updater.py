"""GitHub main 브랜치 최신 코드를 내려받아 현재 폴더에 덮어쓴다.

notion_secret.json, profiles.json, profile.json, browser_profile/, .venv/ 는 건드리지 않는다.
"""
from __future__ import annotations

import io
import os
import sys
import time
import urllib.request
import zipfile

REPO_ZIP_URL = "https://github.com/sim2339-alt/prize-manual-helper/archive/refs/heads/main.zip"
SKIP_TOP = {"notion_secret.json", "profiles.json", "profile.json", "browser_profile", ".venv", ".git"}


def main() -> int:
    print("============================================================")
    print("  Prize Manual Helper - Auto Update")
    print("============================================================")
    print("Downloading from GitHub...")
    try:
        req = urllib.request.Request(REPO_ZIP_URL, headers={"User-Agent": "prize-manual-helper-updater/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = r.read()
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        if not names:
            raise RuntimeError("Empty archive")
        top = names[0].split("/")[0] + "/"
        cnt = 0
        for m in z.infolist():
            if m.is_dir():
                continue
            rel = m.filename[len(top):]
            if not rel:
                continue
            first = rel.split("/")[0]
            if first in SKIP_TOP:
                continue
            dst = os.path.join(".", *rel.split("/"))
            parent = os.path.dirname(dst)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(dst, "wb") as f:
                f.write(z.read(m.filename))
            cnt += 1
        print(f"[OK] Update complete! ({cnt} files updated)")
        print("Your profiles and Notion token were kept.")
        print("Closing in 2 seconds...")
        time.sleep(2)
        return 0
    except Exception as e:
        print(f"[ERROR] Update failed: {e}")
        print("Check internet connection or GitHub repository visibility.")
        try:
            input("Press Enter to close...")
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    sys.exit(main())
