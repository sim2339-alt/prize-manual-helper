"""PC 반자동 응모 도우미 - 로컬 웹 조종판.

브라우저에서 http://127.0.0.1:8766 을 열어
  노션 보류/완료 목록 확인 → 해당 페이지 열기 → 선택한 프로필의 기본정보만 채우기
  → (사용자가 직접 설문 작성·제출) → [노션 완료 체크]
를 한 화면에서 처리한다.

여러 명의 프로필(profiles.json)을 두고 각 프로필마다 노션 담당자 열을 연결할 수 있다.
이 서버는 127.0.0.1 에서만 열리고, 모든 API 호출에는 화면에 심어 둔
일회성 토큰(X-PMH-Token)이 필요하다. 외부에서 접근할 수 없다.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import browser_helper as bh
import notion_client as nc

BASE_DIR = Path(__file__).resolve().parent
INDEX_PATH = BASE_DIR / "static" / "index.html"
VERSION = "1.1.0"

PROFILE_FIELDS = ("name", "phone", "email", "birth", "age", "age_group",
                  "gender", "region", "district", "address", "job", "org",
                  "naver_id", "naver_pw")


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# 프로필 파일
# ---------------------------------------------------------------------------
def load_profile(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _clean(value) -> str:
    if value is None:
        return ""
    return re.sub(r"[\r\n\t]+", " ", str(value)).strip()[:200]


def validate_profile(data: dict) -> dict:
    if not isinstance(data, dict):
        raise ApiError("기본정보 형식이 올바르지 않습니다.")
    out = {}
    for key in PROFILE_FIELDS:
        if key == "naver_pw":
            v = data.get(key, "")
            out[key] = "" if v is None else str(v).replace("\r", "").replace("\n", "")[:200]
        else:
            out[key] = _clean(data.get(key, ""))
    phone = out["phone"]
    if phone:
        digits = re.sub(r"\D", "", phone)
        if digits.startswith("82"):
            digits = "0" + digits[2:]
        if not 9 <= len(digits) <= 11:
            raise ApiError("전화번호는 숫자 9~11자리로 입력해 주세요. 예: 010-1234-5678")
        out["phone_digits"] = digits
    email = out["email"]
    if email and not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise ApiError("이메일 주소 형식이 올바르지 않습니다.")
    birth = out["birth"]
    if birth:
        m = re.match(r"^(\d{4})[-./]?(\d{2})[-./]?(\d{2})$", birth)
        if not m:
            raise ApiError("생년월일은 1990-01-01 형식으로 입력해 주세요.")
        out["birth"] = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    gender = out.get("gender", "")
    if gender and gender not in ("남성", "여성"):
        out["gender"] = "남성" if gender.startswith("남") else ("여성" if gender.startswith("여") else gender)
    return out


def profile_summary(p: dict) -> str:
    if not p:
        return "아직 입력 안 됨"
    bits = []
    if p.get("name"):
        bits.append(p["name"])
    if p.get("phone"):
        d = re.sub(r"\D", "", p["phone"])
        bits.append(f"{d[:3]}-****-{d[-4:]}" if len(d) >= 7 else "전화번호 있음")
    if p.get("district") or p.get("region"):
        bits.append(p.get("district") or p.get("region"))
    return " · ".join(bits) or "저장됨"


def _new_profile_id(profiles: list[dict]) -> str:
    used = {p.get("id") for p in profiles}
    i = 1
    while f"p{i}" in used:
        i += 1
    return f"p{i}"


def normalize_profiles(data, default_column: str = nc.DEFAULT_COLUMN) -> dict:
    """profiles.json 내용을 검증해 {active, profiles:[...]} 로 정리한다."""
    if isinstance(data, list):
        raw, active = data, ""
    elif isinstance(data, dict) and isinstance(data.get("profiles"), list):
        raw, active = data["profiles"], _clean(data.get("active"))
    elif isinstance(data, dict) and any(k in data for k in PROFILE_FIELDS):
        raw, active = [data], _clean(data.get("id"))
    else:
        raw, active = [], ""
    if len(raw) > 50:
        raise ApiError("프로필은 최대 50개까지 저장할 수 있습니다.")
    out = []
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            continue
        clean = validate_profile(item)
        clean.pop("phone_digits", None)
        pid = _clean(item.get("id")) or f"p{i}"
        clean["id"] = re.sub(r"[^A-Za-z0-9_-]", "", pid)[:32] or f"p{i}"
        clean["label"] = _clean(item.get("label")) or clean.get("name") or f"프로필 {i}"
        clean["notion_column"] = _clean(item.get("notion_column")) or default_column
        out.append(clean)
    # id 중복 제거
    seen = set()
    for i, p in enumerate(out, 1):
        base = p["id"]
        if base in seen:
            p["id"] = f"{base}{i}"
        seen.add(p["id"])
    ids = [p["id"] for p in out]
    if not active or active not in ids:
        active = ids[0] if ids else ""
    return {"active": active, "profiles": out}


def load_profiles(path: Path, legacy_path: Path | None = None,
                  default_column: str = nc.DEFAULT_COLUMN) -> dict:
    if path.exists():
        try:
            return normalize_profiles(json.loads(path.read_text(encoding="utf-8")), default_column)
        except Exception:
            return {"active": "", "profiles": []}
    if legacy_path is not None and legacy_path.exists():
        legacy = load_profile(legacy_path)
        if legacy:
            legacy = dict(legacy)
            legacy.setdefault("id", "p1")
            legacy.setdefault("label", default_column)
            legacy.setdefault("notion_column", default_column)
            return normalize_profiles({"active": "p1", "profiles": [legacy]}, default_column)
    return {"active": "", "profiles": []}


def save_profiles(data, path: Path, default_column: str = nc.DEFAULT_COLUMN) -> dict:
    clean = normalize_profiles(data, default_column)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return clean


# ---------------------------------------------------------------------------
# 앱
# ---------------------------------------------------------------------------
class App:
    def __init__(self, base_dir: Path = BASE_DIR, notion_factory=None,
                 browser_factory=None, watch_default: bool = True,
                 shortcut_default: bool = True):
        self.base_dir = Path(base_dir)
        self.secret_path = self.base_dir / "notion_secret.json"
        self.profile_path = self.base_dir / "profile.json"
        self.profiles_path = self.base_dir / "profiles.json"
        self.token = secrets.token_urlsafe(24)
        self._notion_factory = notion_factory or self._default_notion
        self._browser_factory = browser_factory or self._default_browser
        self._notion = None
        self._notion_key = None
        self._browser = None
        self._browser_lock = threading.Lock()
        self._cache = None  # (ts, column, include_completed, rows, columns, db_title)
        self._known_columns: list[str] = []
        self._db_title: str | None = None
        self._log: list[dict] = []
        self.watch_default = watch_default
        self.shortcut_default = shortcut_default
        self._migrate_legacy_profile()

    # ---- 공통 ------------------------------------------------------------
    @staticmethod
    def _default_notion(secret: dict):
        return nc.NotionClient(secret.get("token", ""), secret.get("db_id") or nc.DEFAULT_DB_ID,
                               secret.get("column") or nc.DEFAULT_COLUMN)

    def _default_browser(self):
        return bh.BrowserSession(self.base_dir / "browser_profile",
                                 watch=self.watch_default, shortcut=self.shortcut_default)

    def _migrate_legacy_profile(self) -> None:
        if self.profiles_path.exists() or not self.profile_path.exists():
            return
        legacy = load_profile(self.profile_path)
        if not legacy:
            return
        column = nc.load_secret(self.secret_path).get("column") or nc.DEFAULT_COLUMN
        legacy = dict(legacy)
        legacy.update({"id": "p1", "label": column, "notion_column": column})
        try:
            save_profiles({"active": "p1", "profiles": [legacy]}, self.profiles_path, column)
            self.log("기존 profile.json 을 profiles.json 으로 옮겼습니다.")
        except ApiError:
            pass

    def log(self, message: str) -> None:
        self._log.append({"time": time.strftime("%H:%M:%S"), "message": message})
        self._log[:] = self._log[-80:]

    def activity(self) -> list[dict]:
        events = list(self._log[-40:])
        if self._browser is not None:
            events.extend(self._browser.events[-20:])
        events.sort(key=lambda e: e.get("time", ""))
        return events[-40:]

    def secret(self) -> dict:
        return nc.load_secret(self.secret_path)

    def notion(self):
        secret = self.secret()
        key = (secret.get("token"), secret.get("db_id"), secret.get("column"))
        if not secret.get("token"):
            raise ApiError("노션 API 토큰이 아직 저장되지 않았습니다. 위쪽 [노션 연결]에서 저장해 주세요.", 401)
        if self._notion is None or self._notion_key != key:
            self._notion = self._notion_factory(secret)
            self._notion_key = key
        return self._notion

    def browser(self, create: bool = True):
        with self._browser_lock:
            if self._browser is None and create:
                self._browser = self._browser_factory()
                self._browser.watch = self.watch_default
                self._browser.shortcut = self.shortcut_default
            return self._browser

    # ---- 프로필 ----------------------------------------------------------
    def profiles_doc(self) -> dict:
        column = self.secret().get("column") or nc.DEFAULT_COLUMN
        return load_profiles(self.profiles_path, self.profile_path, column)

    def profiles(self) -> dict:
        doc = self.profiles_doc()
        items = []
        for p in doc["profiles"]:
            items.append({
                "id": p["id"], "label": p.get("label") or p.get("name") or p["id"],
                "notion_column": p.get("notion_column") or nc.DEFAULT_COLUMN,
                "summary": profile_summary(p),
                "name": p.get("name", ""), "phone": p.get("phone", ""),
                "email": p.get("email", ""), "birth": p.get("birth", ""),
                "age": p.get("age", ""), "age_group": p.get("age_group", ""),
                "gender": p.get("gender", ""), "region": p.get("region", ""),
                "district": p.get("district", ""), "address": p.get("address", ""),
                "job": p.get("job", ""), "org": p.get("org", ""),
            })
        return {"ok": True, "active": doc["active"], "profiles": items}

    def active_profile(self) -> dict:
        doc = self.profiles_doc()
        for p in doc["profiles"]:
            if p["id"] == doc["active"]:
                return p
        return doc["profiles"][0] if doc["profiles"] else {}

    def active_column(self) -> str:
        p = self.active_profile()
        return (p.get("notion_column") or self.secret().get("column")
                or nc.DEFAULT_COLUMN)

    def save_profiles_api(self, body: dict) -> dict:
        column = self.secret().get("column") or nc.DEFAULT_COLUMN
        doc = save_profiles(body, self.profiles_path, column)
        self._cache = None
        active = self.active_profile()
        if active.get("notion_column"):
            secret = self.secret()
            if secret.get("token"):
                nc.save_secret(secret["token"], secret.get("db_id") or nc.DEFAULT_DB_ID,
                               active["notion_column"], self.secret_path)
                self._notion = None
                self._notion_key = None
        self.log(f"프로필 저장 · {len(doc['profiles'])}개")
        return self.profiles()

    def set_active_profile(self, body: dict) -> dict:
        pid = _clean(body.get("id"))
        doc = self.profiles_doc()
        if pid not in [p["id"] for p in doc["profiles"]]:
            raise ApiError("선택한 프로필을 찾지 못했습니다.")
        doc["active"] = pid
        saved = save_profiles(doc, self.profiles_path,
                              self.secret().get("column") or nc.DEFAULT_COLUMN)
        self._cache = None
        active = self.active_profile()
        secret = self.secret()
        if secret.get("token") and active.get("notion_column"):
            nc.save_secret(secret["token"], secret.get("db_id") or nc.DEFAULT_DB_ID,
                           active["notion_column"], self.secret_path)
            self._notion = None
            self._notion_key = None
        b = self.browser(create=False)
        if b is not None and b._thread and b._thread.is_alive():
            b.submit("profile", timeout=10, profile=active)
        self.log(f"프로필 전환 · {active.get('label') or pid} · 담당자 열 '{active.get('notion_column')}'")
        return {"ok": True, **saved}

    def save_profile(self, payload: dict) -> dict:
        """현재 활성 프로필의 기본정보만 수정한다(예전 /api/profile 호환)."""
        doc = self.profiles_doc()
        if doc["profiles"]:
            active = self.active_profile()
            merged = dict(active)
            merged.update({k: payload.get(k, merged.get(k, "")) for k in PROFILE_FIELDS})
            doc["profiles"] = [merged if p["id"] == active["id"] else p for p in doc["profiles"]]
        else:
            merged = dict(payload)
            merged.update({"id": "p1", "label": _clean(payload.get("label")) or "기본 프로필",
                           "notion_column": self.secret().get("column") or nc.DEFAULT_COLUMN})
            doc = {"active": "p1", "profiles": [merged]}
        saved = save_profiles(doc, self.profiles_path,
                              self.secret().get("column") or nc.DEFAULT_COLUMN)
        active = self.active_profile()
        self.log("기본정보를 저장했습니다.")
        return {"profile": {k: active.get(k, "") for k in PROFILE_FIELDS},
                "summary": profile_summary(active), "active": saved["active"]}

    # ---- 상태 ------------------------------------------------------------
    def state(self) -> dict:
        secret = self.secret()
        prof = self.active_profile()
        columns = list(self._known_columns)
        db_title = self._db_title
        if self._cache:
            columns = self._cache[4]
            db_title = self._cache[5]
        column = self.active_column()
        if column and column not in columns:
            columns = list(columns) + [column]
        b = self._browser
        browser_running = bool(b and b._thread and b._thread.is_alive())
        return {
            "ok": True,
            "version": VERSION,
            "notion": {
                "saved": bool(secret.get("token")),
                "token_masked": nc.mask_token(secret.get("token", "")) if secret.get("token") else "",
                "db_id": secret.get("db_id") or nc.DEFAULT_DB_ID,
                "column": column,
                "columns": columns,
                "db_title": db_title,
            },
            "profile": {
                "saved": bool(prof),
                "summary": profile_summary(prof),
                "ready": bool(prof.get("name") or prof.get("phone")),
                "active": prof.get("id", ""),
                "label": prof.get("label", ""),
            },
            "profiles": [
                {"id": p["id"], "label": p.get("label") or p["id"],
                 "column": p.get("notion_column") or nc.DEFAULT_COLUMN,
                 "summary": profile_summary(p)}
                for p in self.profiles_doc()["profiles"]
            ],
            "browser": {
                "running": browser_running,
                "watch": bool(b.watch) if b else self.watch_default,
                "shortcut": bool(b.shortcut) if b else self.shortcut_default,
                "tabs": [],
            },
            "activity": self.activity(),
        }

    # ---- 노션 ------------------------------------------------------------
    def save_notion(self, body: dict) -> dict:
        token = _clean(body.get("token", ""))
        prev_secret = self.secret()
        token_changed = bool(token and token != prev_secret.get("token", ""))
        if not token:
            token = prev_secret.get("token", "")
            if not token:
                raise ApiError("노션 API 토큰을 입력해 주세요.")
        if body.get("db_id"):
            db_id = _clean(body.get("db_id"))
        elif token_changed:
            db_id = nc.DEFAULT_DB_ID
        else:
            db_id = _clean(prev_secret.get("db_id") or nc.DEFAULT_DB_ID)
        column = _clean(body.get("column") or "") or ("" if token_changed else self.active_column()) or nc.DEFAULT_COLUMN
        try:
            client = self._notion_factory({"token": token, "db_id": db_id, "column": column})
            info = client.verify()
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        except ValueError as e:
            raise ApiError(str(e), 400) from None
        nc.save_secret(token, info.get("db_id") or db_id, info["column"], self.secret_path)
        self._known_columns = list(info["columns"])
        self._db_title = info["title"]
        doc = self.profiles_doc()
        if doc["profiles"]:
            for p in doc["profiles"]:
                if p["id"] == doc["active"]:
                    p["notion_column"] = info["column"]
            save_profiles(doc, self.profiles_path, info["column"])
        self._notion = None
        self._notion_key = None
        self._cache = None
        self.log(f"노션 연결 완료 · {info['title']} · 담당자 열 '{info['column']}'")
        return {"ok": True, "db_title": info["title"], "columns": info["columns"],
                "column": info["column"], "token_masked": nc.mask_token(token)}

    def columns(self) -> dict:
        try:
            client = self.notion()
            info = client.verify()
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._known_columns = list(info["columns"])
        self._db_title = info["title"]
        return {"ok": True, "columns": info["columns"], "column": info["column"],
                "db_title": info["title"]}

    def rows(self, refresh: bool = False, include_completed: bool = False) -> dict:
        client = self.notion()
        column = self.active_column()
        now = time.time()
        key = (column, bool(include_completed))
        if (not refresh and self._cache and self._cache[0] > now - 45
                and (self._cache[1], self._cache[2]) == key):
            ts, _, _, rows, columns, db_title = self._cache
            return {"ok": True, "rows": rows, "column": column, "columns": columns,
                    "db_title": db_title, "cached": True, "fetched_at": int(ts),
                    "include_completed": bool(include_completed)}
        try:
            columns = client.checkbox_columns()
            if column not in columns and columns:
                column = nc.DEFAULT_COLUMN if nc.DEFAULT_COLUMN in columns else columns[0]
                secret = self.secret()
                if secret.get("token"):
                    nc.save_secret(secret["token"], secret.get("db_id") or nc.DEFAULT_DB_ID,
                                   column, self.secret_path)
                client.column = column
            if include_completed:
                rows = client.query_all(column)
                pending = [r for r in rows if not r.get("checked_self")]
                done = [r for r in rows if r.get("checked_self")]
                done.sort(key=lambda r: (r.get("deadline") or "0000-00-00", r.get("title") or ""),
                          reverse=True)
                rows = pending + done
            else:
                rows = client.query_pending(column)
            db_title = client.db_title()
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._known_columns = list(columns)
        self._db_title = db_title
        self._cache = (now, column, bool(include_completed), rows, columns, db_title)
        self.log(f"노션 목록 · {'완료 포함' if include_completed else '미완료'} {len(rows)}건"
                 f" · '{column}'")
        return {"ok": True, "rows": rows, "column": column, "columns": columns,
                "db_title": db_title, "cached": False, "fetched_at": int(now),
                "include_completed": bool(include_completed)}

    def done(self, body: dict) -> dict:
        page_id = _clean(body.get("page_id", ""))
        value = bool(body.get("value", True))
        if not page_id:
            raise ApiError("행 ID가 없습니다.")
        client = self.notion()
        column = self.active_column()
        try:
            actual = client.set_checked(page_id, column, value)
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._cache = None
        self.log(("노션 완료 체크" if actual else "노션 체크 해제")
                 + f" · {self.active_profile().get('label', '')} · {page_id[:8]}…")
        return {"ok": True, "checked": actual, "page_id": page_id, "column": column}

    def set_link(self, body: dict) -> dict:
        page_id = _clean(body.get("page_id", ""))
        url = _clean(body.get("url", ""))
        if not page_id:
            raise ApiError("행 ID가 없습니다.")
        client = self.notion()
        try:
            saved = client.set_link(page_id, url)
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._cache = None
        self.log(f"노션 링크 수정 · {page_id[:8]}… · {saved or '(비움)'}")
        return {"ok": True, "page_id": page_id, "url": saved}

    def edit_row(self, body: dict) -> dict:
        page_id = _clean(body.get("page_id", ""))
        if not page_id:
            raise ApiError("행 ID가 없습니다.")
        client = self.notion()
        try:
            saved = client.update_row(
                page_id,
                link=body.get("link") if "link" in body else None,
                deadline=body.get("deadline") if "deadline" in body else None,
                mechanism=body.get("mechanism") if "mechanism" in body else None,
            )
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._cache = None
        self.log(f"노션 행 수정 · {page_id[:8]}…")
        return {"ok": True, "page_id": page_id, **saved}

    def delete_row(self, body: dict) -> dict:
        page_id = _clean(body.get("page_id", ""))
        if not page_id:
            raise ApiError("행 ID가 없습니다.")
        client = self.notion()
        try:
            archived = client.archive_page(page_id)
        except nc.NotionError as e:
            raise ApiError(str(e), 400) from None
        self._cache = None
        self.log(f"노션 행 삭제 · {page_id[:8]}…")
        return {"ok": True, "page_id": page_id, "archived": archived}

    # ---- 브라우저 --------------------------------------------------------
    def _profile_or_error(self) -> dict:
        profile = self.active_profile()
        if not profile:
            raise ApiError("먼저 [프로필]을 만들고 기본정보를 저장해 주세요.")
        return profile

    def open_row(self, body: dict) -> dict:
        page_id = _clean(body.get("page_id", ""))
        url = _clean(body.get("url", ""))
        include = bool(body.get("include_completed"))
        row = None
        if page_id:
            rows = self.rows(refresh=False, include_completed=include)["rows"]
            row = next((r for r in rows if r["id"] == page_id), None)
            if row is None:
                rows = self.rows(refresh=True, include_completed=True)["rows"]
                row = next((r for r in rows if r["id"] == page_id), None)
        if not url:
            if row is None:
                raise ApiError("해당 행을 목록에서 찾지 못했습니다. 새로고침 후 다시 시도해 주세요.")
            url = row.get("best_url") or row.get("link") or ""
        if not url:
            raise ApiError("이 행에는 참여 URL이 없습니다. 노션에서 '링크' 또는 '메커니즘'을 확인해 주세요.")
        try:
            url = bh.safe_url(url)
        except ValueError as e:
            raise ApiError(str(e), 400) from None
        profile = self.active_profile()
        existing = self.browser(create=False)
        if existing is not None and getattr(existing, "_thread", None) and existing._thread.is_alive():
            existing.close()
            self._browser = None
            time.sleep(0.2)
        browser = self.browser()
        result = browser.open_and_fill(url, profile, overwrite=bool(body.get("overwrite")))
        if not result.get("ok"):
            raise ApiError(result.get("error") or "브라우저를 열지 못했습니다.", 500)
        self.log(f"열기 · {(row or {}).get('title', url)[:40]} · {result.get('filled_count', 0)}칸")
        return {"ok": True, "url": result.get("url") or url, "title": result.get("title") or "",
                "filled": result.get("filled", []), "skipped": result.get("skipped", []),
                "filled_count": result.get("filled_count", 0),
                "skipped_count": result.get("skipped_count", 0),
                "errors": result.get("errors", []),
                "profile_ready": bool(profile.get("name") or profile.get("phone")),
                "profile_label": profile.get("label", ""),
                "row_title": (row or {}).get("title", ""),
                "tabs": result.get("tabs", [])}

    def refill(self, body: dict) -> dict:
        profile = self._profile_or_error()
        browser = self.browser(create=False)
        if browser is None or not (browser._thread and browser._thread.is_alive()):
            raise ApiError("브라우저가 열려 있지 않습니다. 먼저 목록에서 [열기]를 눌러 주세요.")
        idx = body.get("page_index")
        if idx is not None and idx != "":
            try:
                idx = int(idx)
            except (TypeError, ValueError):
                idx = None
        else:
            idx = None
        browser.submit("profile", timeout=10, profile=profile)
        result = browser.fill_active(profile, overwrite=bool(body.get("overwrite")), page_index=idx)
        if not result.get("ok"):
            raise ApiError(result.get("error") or "다시 채우기에 실패했습니다.", 500)
        self.log(f"기본정보 다시 채우기 · {profile.get('label', '')} · "
                 f"{result.get('filled_count', 0)}칸")
        return {"ok": True, "url": result.get("url", ""), "filled": result.get("filled", []),
                "skipped": result.get("skipped", []), "filled_count": result.get("filled_count", 0),
                "skipped_count": result.get("skipped_count", 0), "errors": result.get("errors", [])}

    def set_watch(self, body: dict) -> dict:
        enabled = bool(body.get("enabled"))
        self.watch_default = enabled
        browser = self.browser(create=False)
        if browser is not None and browser._thread and browser._thread.is_alive():
            browser.submit("watch", timeout=10, enabled=enabled)
        return {"ok": True, "watch": enabled}

    def set_shortcut(self, body: dict) -> dict:
        enabled = bool(body.get("enabled"))
        self.shortcut_default = enabled
        browser = self.browser(create=False)
        if browser is not None:
            browser.shortcut = enabled
            if browser._thread and browser._thread.is_alive():
                browser.submit("shortcut", timeout=10, enabled=enabled)
        return {"ok": True, "shortcut": enabled}

    def browser_status(self) -> dict:
        b = self.browser(create=False)
        if b is None:
            return {"ok": True, "running": False, "tabs": [], "watch": self.watch_default,
                    "shortcut": self.shortcut_default}
        if not (b._thread and b._thread.is_alive()):
            return {"ok": True, "running": False, "tabs": [], "watch": b.watch,
                    "shortcut": b.shortcut}
        res = b.status()
        res.setdefault("ok", True)
        res["running"] = True
        return res

    def close_browser(self) -> dict:
        b = self.browser(create=False)
        if b is None:
            return {"ok": True}
        b.close()
        self.log("브라우저를 닫았습니다.")
        return {"ok": True}


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "PrizeManualHelper/" + VERSION
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> App:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt, *args):
        pass

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        return host in ("127.0.0.1", "localhost", "")

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _auth_ok(self) -> bool:
        return self.headers.get("X-PMH-Token") == self.app.token

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 2_000_000:
            raise ApiError("요청이 너무 큽니다.", 413)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            raise ApiError("JSON 형식이 올바르지 않습니다.", 400) from None
        if not isinstance(data, dict):
            raise ApiError("JSON 객체가 필요합니다.", 400)
        return data

    def do_GET(self):  # noqa: N802
        if not self._host_ok():
            self._json(403, {"ok": False, "error": "로컬 주소로만 접속할 수 있습니다."})
            return
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            self._serve_index()
            return
        if not self._auth_ok():
            self._json(403, {"ok": False, "error": "접속 토큰이 올바르지 않습니다. 화면을 새로고침해 주세요."})
            return
        try:
            if path == "/api/state":
                self._json(200, self.app.state())
            elif path == "/api/profiles":
                self._json(200, self.app.profiles())
            elif path == "/api/profile":
                active = self.app.active_profile()
                self._json(200, {"ok": True,
                                 "profile": {k: active.get(k, "") for k in PROFILE_FIELDS}})
            elif path == "/api/columns":
                self._json(200, self.app.columns())
            elif path == "/api/rows":
                q = self.path.split("?", 1)[1] if "?" in self.path else ""
                refresh = "refresh=1" in q
                completed = "completed=1" in q
                self._json(200, self.app.rows(refresh=refresh, include_completed=completed))
            elif path == "/api/browser":
                self._json(200, self.app.browser_status())
            elif path == "/api/activity":
                self._json(200, {"ok": True, "activity": self.app.activity()})
            elif path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
            else:
                self._json(404, {"ok": False, "error": "없는 주소입니다."})
        except ApiError as e:
            self._json(e.status, {"ok": False, "error": str(e)})
        except Exception as e:  # pragma: no cover
            self.app.log("서버 오류: " + type(e).__name__)
            self._json(500, {"ok": False, "error": f"서버 오류: {e}"})

    def do_POST(self):  # noqa: N802
        if not self._host_ok():
            self._json(403, {"ok": False, "error": "로컬 주소로만 접속할 수 있습니다."})
            return
        if not self._auth_ok():
            self._json(403, {"ok": False, "error": "접속 토큰이 올바르지 않습니다. 화면을 새로고침해 주세요."})
            return
        path = self.path.split("?", 1)[0]
        try:
            body = self._body()
            if path == "/api/notion":
                self._json(200, self.app.save_notion(body))
            elif path == "/api/profiles":
                self._json(200, self.app.save_profiles_api(body))
            elif path == "/api/profiles/active":
                self._json(200, self.app.set_active_profile(body))
            elif path == "/api/profile":
                saved = self.app.save_profile(body)
                self._json(200, {"ok": True, **saved})
            elif path == "/api/open":
                self._json(200, self.app.open_row(body))
            elif path == "/api/refill":
                self._json(200, self.app.refill(body))
            elif path == "/api/done":
                self._json(200, self.app.done(body))
            elif path == "/api/link":
                self._json(200, self.app.set_link(body))
            elif path == "/api/edit":
                self._json(200, self.app.edit_row(body))
            elif path == "/api/delete":
                self._json(200, self.app.delete_row(body))
            elif path == "/api/watch":
                self._json(200, self.app.set_watch(body))
            elif path == "/api/shortcut":
                self._json(200, self.app.set_shortcut(body))
            elif path == "/api/browser/close":
                self._json(200, self.app.close_browser())
            else:
                self._json(404, {"ok": False, "error": "없는 주소입니다."})
        except ApiError as e:
            self._json(e.status, {"ok": False, "error": str(e)})
        except Exception as e:  # pragma: no cover
            self.app.log("서버 오류: " + type(e).__name__)
            traceback.print_exc()
            self._json(500, {"ok": False, "error": f"서버 오류: {e}"})

    def _serve_index(self):
        try:
            html = INDEX_PATH.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._send(500, "static/index.html 파일이 없습니다.".encode("utf-8"),
                       "text/plain; charset=utf-8")
            return
        html = html.replace("__PMH_TOKEN__", self.app.token).replace("__PMH_VERSION__", VERSION)
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")


def make_server(app: App, host: str = "127.0.0.1", port: int = 8766) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.app = app  # type: ignore[attr-defined]
    httpd.daemon_threads = True
    return httpd


def main() -> None:
    parser = argparse.ArgumentParser(description="PC 반자동 응모 도우미")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--no-browser", action="store_true", help="웹 브라우저를 자동으로 열지 않음")
    args = parser.parse_args()

    app = App(watch_default=True, shortcut_default=True)
    httpd = make_server(app, "127.0.0.1", args.port)
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    print("=" * 58)
    print("  PC 반자동 응모 도우미")
    print(f"  {url}")
    print("  · 설문 답변 선택/제출은 절대 자동으로 하지 않습니다.")
    print("  · 숫자키 1~9·Alt+F·Alt+A 는 본인이 누를 때만 동작합니다.")
    print("  · 이 창을 닫으면 도우미가 종료됩니다.")
    print("=" * 58, flush=True)
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        b = app.browser(create=False)
        if b is not None:
            b.close()
        httpd.server_close()
        print("종료했습니다.")


if __name__ == "__main__":
    main()
