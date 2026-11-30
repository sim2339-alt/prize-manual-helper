"""노션 경품 DB 조회/체크 클라이언트.

표준 라이브러리(urllib.request)만 사용한다.
- 공용 경품 DB에서 담당자 체크박스가 비어 있는(=미완료) 행만 가져온다.
- 마감일 오름차순으로 정리하고 D-day/태그/요약을 붙인다.
- '메커니즘' 글에서 실제 설문·참여 URL을 뽑아 준다.
- 담당자 체크박스를 true/false로 바꾼다(PATCH).

토큰은 notion_secret.json 에만 저장하며, 이 파일은 .gitignore 대상이다.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
SECRET_PATH = BASE_DIR / "notion_secret.json"
NOTION_VERSION = "2022-06-28"
DEFAULT_DB_ID = "41827dbe-a669-81b9-92ce-f0fd004ef7dd"
DEFAULT_COLUMN = "메인.엽"

TITLE_PROP = "응모제목"
LINK_PROP = "링크"
MECHANISM_PROP = "메커니즘"
DEADLINE_PROP = "마감일"
FOUND_AT_PROP = "발견시각"
FOUND_BY_PROP = "발견자"

# 메커니즘/제목에 따라 화면에 붙이는 태그
TAG_RULES = [
    ("AI금지", [r"AI\s*대리", r"대리\s*응답\s*금지", r"isurvey\.panel", r"AI\s*금지", r"자동\s*응답\s*금지"]),
    ("보류", [r"보류", r"미응모", r"확정하지\s*못", r"참여\s*불가", r"재시도\s*불필요", r"중복\s*참여"]),
    ("로그인", [r"로그인", r"log\s*in"]),
    ("설문", [r"설문", r"네이버폼", r"form\.naver", r"survey", r"투표"]),
    ("댓글", [r"댓글"]),
    ("인증", [r"본인인증", r"문자\s*인증", r"휴대전화\s*인증"]),
]

_URL_RE = re.compile(r"https?://[^\s<>\"'\)\]\}]+", re.IGNORECASE)
_URL_TAIL = ".,;:!?。、·…’”\"'"


class NotionError(RuntimeError):
    """사용자에게 그대로 보여 줄 수 있는 노션 오류."""


# ---------------------------------------------------------------------------
# 비밀 파일
# ---------------------------------------------------------------------------
def load_secret(path: str | Path | None = None) -> dict:
    p = Path(path) if path else SECRET_PATH
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def save_secret(token: str, db_id: str = DEFAULT_DB_ID, column: str = DEFAULT_COLUMN,
                path: str | Path | None = None) -> Path:
    p = Path(path) if path else SECRET_PATH
    token = (token or "").strip()
    if not token:
        raise ValueError("노션 API 토큰이 비어 있습니다.")
    payload = {"token": token, "db_id": normalize_db_id(db_id), "column": column or DEFAULT_COLUMN}
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def mask_token(token: str) -> str:
    token = token or ""
    if len(token) <= 10:
        return "****"
    return token[:4] + "…" + token[-4:]


def normalize_db_id(db_id: str) -> str:
    """DB URL 또는 32자리 ID를 표준 UUID 형식으로 바꾼다."""
    raw = (db_id or "").strip()
    m = re.search(r"([0-9a-fA-F]{32})", raw.replace("-", ""))
    if not m:
        raise ValueError("노션 DB ID 형식이 올바르지 않습니다.")
    h = m.group(1).lower()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


# ---------------------------------------------------------------------------
# 속성 파싱
# ---------------------------------------------------------------------------
def _plain(rich) -> str:
    return "".join(x.get("plain_text", "") for x in (rich or []))


def prop_text(page: dict, name: str) -> str:
    p = (page.get("properties") or {}).get(name)
    if not p:
        return ""
    t = p.get("type")
    if t == "title":
        return _plain(p.get("title"))
    if t == "rich_text":
        return _plain(p.get("rich_text"))
    if t == "select":
        return ((p.get("select") or {}).get("name") or "")
    if t == "status":
        return ((p.get("status") or {}).get("name") or "")
    if t == "url":
        return p.get("url") or ""
    if t == "email":
        return p.get("email") or ""
    if t == "people":
        return ", ".join(x.get("name", "") for x in (p.get("people") or []))
    return ""


def prop_date(page: dict, name: str) -> str | None:
    p = (page.get("properties") or {}).get(name)
    if not p or p.get("type") != "date":
        return None
    d = p.get("date") or {}
    start = d.get("start")
    if not start:
        return None
    return str(start)[:10]


def dday_info(deadline: str | None, today: _dt.date | None = None) -> tuple[int | None, str]:
    if not deadline:
        return None, "마감일 없음"
    try:
        d = _dt.date.fromisoformat(str(deadline)[:10])
    except ValueError:
        return None, "마감일 확인 필요"
    today = today or _dt.date.today()
    days = (d - today).days
    if days < 0:
        return days, f"D+{-days}"
    if days == 0:
        return days, "D-DAY"
    return days, f"D-{days}"


def build_tags(title: str, mechanism: str) -> list[str]:
    text = f"{title or ''}\n{mechanism or ''}"
    tags = []
    for name, patterns in TAG_RULES:
        if any(re.search(p, text, re.IGNORECASE) for p in patterns):
            tags.append(name)
    return tags


def summarize(text: str, limit: int = 170) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def clean_url(url: str) -> str:
    return (url or "").strip().rstrip(_URL_TAIL)


def _platforms_in_url(u: str) -> list[str]:
    u = (u or "").lower()
    out = []
    if any(h in u for h in ("form.naver.com", "naver.me", "cafe.naver.com", "blog.naver.com", "naver.com")):
        out.append("네이버")
    if any(h in u for h in ("instagram.com", "instagr.am")):
        out.append("인스타")
    if any(h in u for h in ("kakao.com", "pf.kakao.com", "open.kakao.com", "kakaocorp")):
        out.append("카카오톡")
    if any(h in u for h in ("docs.google.com/forms", "forms.gle")):
        out.append("구글폼")
    return out


def detect_platforms(urls: list[str] | None = None, link: str = "",
                     title: str = "", mechanism: str = "") -> list[str]:
    """참여 링크·메커니즘·제목에 등장하는 플랫폼 목록을 순서대로 돌려준다."""
    found: list[str] = []
    for u in list(urls or []) + ([link] if link else []):
        for p in _platforms_in_url(u):
            if p not in found:
                found.append(p)
    text = f"{title or ''}\n{mechanism or ''}"
    for kw, p in (("네이버폼", "네이버"), ("네이버 폼", "네이버"), ("인스타", "인스타"),
                  ("카카오", "카카오톡"), ("구글폼", "구글폼"), ("구글 폼", "구글폼")):
        if kw in text and p not in found:
            found.append(p)
    if not found:
        found.append("외부폼")
    return found


def detect_platform(url: str = "", title: str = "", mechanism: str = "") -> str:
    return detect_platforms([url] if url else [], url, title, mechanism)[0]


def extract_urls(text: str) -> list[str]:
    """글 안의 http(s) URL을 등장 순서대로, 중복 없이 돌려준다."""
    out: list[str] = []
    for m in _URL_RE.finditer(text or ""):
        u = clean_url(m.group(0))
        if not u or u in out:
            continue
        out.append(u)
    return out


def score_url(url: str) -> int:
    """설문/참여 링크일수록 높은 점수. 노션·이미지 링크는 낮춘다."""
    u = (url or "").lower()
    score = 0
    for host, pts in (
        ("form.naver.com", 60),
        ("survey.", 45),
        ("isurvey", 45),
        ("docs.google.com/forms", 50),
        ("forms.gle", 45),
        ("talk.daegu", 35),
        ("qestnnr", 30),
        ("apply", 20),
        ("event", 15),
        ("vote", 15),
        ("poll", 15),
        ("instagram.com", 14),
        ("youtube.com", 12),
        ("naver.me", 15),
        ("cafe.naver.com", 10),
        ("blog.naver.com", 8),
        ("notion.so", -40),
        ("notion.site", -30),
    ):
        if host in u:
            score += pts
    if re.search(r"\.(png|jpe?g|gif|webp|svg|pdf)(\?|$)", u):
        score -= 50
    if re.search(r"(survey|form|qestn|apply|vote|poll|event)", u):
        score += 12
    return score


def pick_best_url(text: str, fallback: str | None = None) -> str | None:
    """메커니즘 글에서 실제 참여 URL 하나를 고른다."""
    urls = extract_urls(text)
    if urls:
        ranked = sorted(urls, key=lambda u: (-score_url(u), urls.index(u)))
        best = ranked[0]
        if score_url(best) >= 5:
            return best
    fb = clean_url(fallback) if fallback else None
    return fb or None


def _parse_text_deadline(text: str, today: _dt.date | None = None) -> str | None:
    """'11/30~12/11 · 400명' 같은 텍스트에서 마감일을 YYYY-MM-DD로 추출한다."""
    if not text:
        return None
    m_iso = re.findall(r"(20\d{2})[-./](\d{1,2})[-./](\d{1,2})", text)
    if m_iso:
        y, mo, da = map(int, m_iso[-1])
        try:
            return _dt.date(y, mo, da).isoformat()
        except ValueError:
            pass
    m_md = re.findall(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", text)
    if m_md:
        today = today or _dt.date.today()
        mo, da = map(int, m_md[-1])
        y = today.year + (1 if mo < today.month - 6 else 0)
        try:
            return _dt.date(y, mo, da).isoformat()
        except ValueError:
            pass
    return None


def _title_prop_value(page: dict) -> str:
    props = page.get("properties") or {}
    t = prop_text(page, TITLE_PROP)
    if t:
        return t
    t2 = prop_text(page, "이벤트명")
    if t2:
        return t2
    for name, p in props.items():
        if (p or {}).get("type") == "title":
            return prop_text(page, name)
    return ""


def parse_row(page: dict, column: str = DEFAULT_COLUMN, today: _dt.date | None = None) -> dict:
    props = page.get("properties") or {}
    title = _title_prop_value(page)
    link = clean_url(prop_text(page, LINK_PROP))
    mechanism = prop_text(page, MECHANISM_PROP) or prop_text(page, "메모")
    deadline = prop_date(page, DEADLINE_PROP) or _parse_text_deadline(prop_text(page, "마감일·모집현황"), today)
    days, label = dday_info(deadline, today)

    checked = {}
    for name, p in props.items():
        if (p or {}).get("type") == "checkbox":
            checked[name] = bool(p.get("checkbox"))

    urls = extract_urls(mechanism)
    best = clean_url(link) if (link and "cafe.naver.com" not in link.lower()) else (pick_best_url(mechanism, link) or link or None)
    platforms = detect_platforms(urls, link, title, mechanism)
    platform = platforms[0]
    created_at = prop_date(page, FOUND_AT_PROP) or (page.get("created_time") or "")[:10] or None
    return {
        "id": page.get("id"),
        "title": title or "(제목 없음)",
        "link": link,
        "mechanism": mechanism,
        "summary": summarize(mechanism),
        "deadline": deadline,
        "dday": days,
        "dday_label": label,
        "found_at": prop_date(page, FOUND_AT_PROP),
        "created_at": created_at,
        "found_by": prop_text(page, FOUND_BY_PROP),
        "tags": build_tags(title, mechanism),
        "platform": platform,
        "platforms": platforms,
        "urls": urls,
        "best_url": best,
        "checked": checked,
        "checked_self": bool(checked.get(column, False)),
        "notion_url": page.get("url") or "",
        "edited_at": page.get("last_edited_time") or "",
    }


def sort_rows(rows: list[dict]) -> list[dict]:
    """마감일 오름차순(마감일 없는 행은 뒤), 같은 날짜면 제목순."""
    def key(r):
        d = r.get("deadline") or "9999-99-99"
        return (d, r.get("title") or "")
    return sorted(rows, key=key)


def build_query_payload(column: str = DEFAULT_COLUMN, page_size: int = 100,
                        only_pending: bool = True, has_deadline_prop: bool = True) -> dict:
    if has_deadline_prop:
        sorts = [{"property": DEADLINE_PROP, "direction": "ascending"}]
    else:
        sorts = [{"timestamp": "created_time", "direction": "descending"}]
    payload = {
        "sorts": sorts,
        "page_size": min(int(page_size or 100), 100),
    }
    if only_pending:
        payload["filter"] = {"property": column, "checkbox": {"equals": False}}
    return payload


def _notion_error(code: int, raw: str) -> str:
    msg = ""
    try:
        msg = (json.loads(raw or "{}").get("message") or "").strip()
    except Exception:
        msg = (raw or "").strip()[:200]
    if code == 401:
        return "노션 토큰이 올바르지 않습니다. Integration 토큰을 다시 확인해 주세요."
    if code == 403:
        return "이 DB에 대한 권한이 없습니다. 노션 DB에서 ••• → 연결 → 해당 Integration을 추가해 주세요."
    if code == 404:
        return ("DB를 찾을 수 없습니다. ① DB ID가 맞는지 ② DB 화면 ••• → 연결(Connections)에 "
                "Integration이 추가되어 있는지 확인해 주세요.")
    if code == 429:
        return "노션 요청이 잠시 제한되었습니다. 잠시 뒤 다시 시도해 주세요."
    return f"노션 오류({code})" + (f": {msg}" if msg else "")


class NotionClient:
    def __init__(self, token: str, db_id: str = DEFAULT_DB_ID,
                 column: str = DEFAULT_COLUMN, timeout: int = 30, opener=None):
        self.token = (token or "").strip()
        self.db_id = normalize_db_id(db_id or DEFAULT_DB_ID)
        self.column = column or DEFAULT_COLUMN
        self.timeout = timeout
        self._opener = opener or urllib.request.urlopen
        self._has_deadline_prop = True

    @property
    def headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self.token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
            "User-Agent": "prize-manual-helper/1.0",
        }

    def _request(self, method: str, path: str, body: dict | None = None) -> dict:
        if not self.token:
            raise NotionError("노션 토큰이 없습니다. 먼저 토큰을 저장해 주세요.")
        url = "https://api.notion.com/v1/" + path.lstrip("/")
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        last_err: Exception | None = None
        for attempt in range(4):
            req = urllib.request.Request(url, data=data, method=method, headers=self.headers)
            try:
                with self._opener(req, timeout=self.timeout) as r:
                    raw = r.read()
                return json.loads(raw.decode("utf-8") or "{}")
            except urllib.error.HTTPError as e:
                raw = ""
                try:
                    raw = e.read().decode("utf-8", "replace")
                except Exception:
                    pass
                if e.code == 429:
                    wait = 1.0
                    try:
                        wait = float(e.headers.get("Retry-After") or 1.0)
                    except Exception:
                        pass
                    time.sleep(min(max(wait, 0.2), 8.0))
                    last_err = e
                    continue
                if 500 <= e.code < 600 and attempt < 3:
                    time.sleep(min(2 ** attempt, 8))
                    last_err = e
                    continue
                raise NotionError(_notion_error(e.code, raw)) from None
            except urllib.error.URLError as e:
                last_err = e
                if attempt < 2:
                    time.sleep(min(2 ** attempt, 5))
                    continue
                raise NotionError(f"노션 서버에 연결하지 못했습니다: {getattr(e, 'reason', e)}") from None
        raise NotionError(f"노션 요청에 실패했습니다: {last_err}")

    def discover_db(self) -> str | None:
        """토큰에 연결된 첫 번째 데이터베이스 ID를 찾는다."""
        try:
            res = self._request("POST", "search", {"filter": {"property": "object", "value": "database"}, "page_size": 10})
        except NotionError:
            return None
        for item in res.get("results") or []:
            if item.get("object") == "database" and item.get("id"):
                return normalize_db_id(item["id"])
        return None

    def get_db(self) -> dict:
        db = self._request("GET", f"databases/{self.db_id}")
        props = db.get("properties") or {}
        if props:
            self._has_deadline_prop = (props.get(DEADLINE_PROP) or {}).get("type") == "date"
        return db

    def db_title(self) -> str:
        db = self.get_db()
        return _plain(db.get("title")) or "(제목 없음)"

    def checkbox_columns(self) -> list[str]:
        db = self.get_db()
        return [name for name, p in (db.get("properties") or {}).items()
                if (p or {}).get("type") == "checkbox"]

    def query_pending(self, column: str | None = None, max_pages: int = 10) -> list[dict]:
        return self.query_rows(column, only_pending=True, max_pages=max_pages)

    def query_all(self, column: str | None = None, max_pages: int = 5) -> list[dict]:
        """완료/미완료를 모두 가져온다(표에서 상태를 보여 줄 때)."""
        return self.query_rows(column, only_pending=False, max_pages=max_pages)

    def query_rows(self, column: str | None = None, only_pending: bool = True,
                   max_pages: int = 10) -> list[dict]:
        column = column or self.column
        has_deadline = self._has_deadline_prop
        rows: list[dict] = []
        cursor = None
        for _ in range(max_pages):
            payload = build_query_payload(column, only_pending=only_pending, has_deadline_prop=has_deadline)
            if cursor:
                payload["start_cursor"] = cursor
            res = self._request("POST", f"databases/{self.db_id}/query", payload)
            for p in res.get("results") or []:
                rows.append(parse_row(p, column))
            if not res.get("has_more"):
                break
            cursor = res.get("next_cursor")
            if not cursor:
                break
        # 같은 행이 두 번 들어오는 경우 방지
        seen, unique = set(), []
        for r in rows:
            if r["id"] in seen:
                continue
            seen.add(r["id"])
            unique.append(r)
        return sort_rows(unique)

    def set_checked(self, page_id: str, column: str | None = None, value: bool = True) -> bool:
        column = column or self.column
        if not page_id:
            raise NotionError("행 ID가 없습니다.")
        res = self._request("PATCH", f"pages/{page_id}",
                            {"properties": {column: {"checkbox": bool(value)}}})
        p = (res.get("properties") or {}).get(column) or {}
        actual = bool(p.get("checkbox", False))
        if actual != bool(value):
            raise NotionError("노션에 체크 상태가 반영되지 않았습니다. 잠시 뒤 다시 시도해 주세요.")
        return actual

    def archive_page(self, page_id: str) -> bool:
        if not page_id:
            raise NotionError("행 ID가 없습니다.")
        res = self._request("PATCH", f"pages/{page_id}", {"archived": True})
        return bool(res.get("archived", True))

    def set_link(self, page_id: str, url: str) -> str:
        res = self.update_row(page_id, link=url)
        return res.get("link") or ""

    def update_row(self, page_id: str, *, link: Optional[str] = None,
                   deadline: Optional[str] = None, mechanism: Optional[str] = None) -> dict:
        if not page_id:
            raise NotionError("행 ID가 없습니다.")
        props: dict[str, Any] = {}
        if link is not None:
            clean = clean_url(link)
            if clean:
                p = urllib.parse.urlparse(clean)
                if p.scheme not in ("http", "https") or not p.netloc:
                    raise NotionError("http:// 또는 https:// 로 시작하는 올바른 주소를 입력해 주세요.")
            props[LINK_PROP] = {"url": clean or None}
        if not props:
            raise NotionError("수정할 내용이 없습니다.")
        if deadline is not None or mechanism is not None:
            db = self._request("GET", f"databases/{self.db_id}")
            db_props = db.get("properties") or {}
            if deadline is not None:
                d = (deadline or "").strip()
                if d and not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
                    raise NotionError("마감일은 YYYY-MM-DD 형식(예: 2026-12-05)으로 입력해 주세요.")
                dcol = DEADLINE_PROP if DEADLINE_PROP in db_props else (
                    "마감일·모집현황" if "마감일·모집현황" in db_props else None)
                if dcol:
                    if (db_props[dcol].get("type") == "date"):
                        props[dcol] = {"date": {"start": d} if d else None}
                    else:
                        props[dcol] = {"rich_text": [{"text": {"content": d}}] if d else []}
            if mechanism is not None:
                m = (mechanism or "").strip()
                mcol = MECH_PROP if MECH_PROP in db_props else ("메모" if "메모" in db_props else None)
                if mcol:
                    props[mcol] = {"rich_text": [{"text": {"content": m[:1900]}}] if m else []}
        res = self._request("PATCH", f"pages/{page_id}", {"properties": props})
        p = res.get("properties") or {}
        return {
            "link": ((p.get(LINK_PROP) or {}).get("url") or ""),
        }

    def verify(self) -> dict:
        """연결 확인: DB 제목과 담당자 열 목록을 돌려준다."""
        try:
            db = self.get_db()
        except NotionError as e:
            if "찾을 수 없습니다" in str(e):
                found = self.discover_db()
                if found and found != self.db_id:
                    self.db_id = found
                    db = self.get_db()
                else:
                    raise
            else:
                raise
        cols = [name for name, p in (db.get("properties") or {}).items()
                if (p or {}).get("type") == "checkbox"]
        if not cols:
            raise NotionError("이 노션 DB에 체크박스(완료 여부) 열이 없습니다.")
        if self.column not in cols:
            self.column = DEFAULT_COLUMN if DEFAULT_COLUMN in cols else cols[0]
        return {"title": _plain(db.get("title")), "columns": cols, "column": self.column, "db_id": self.db_id}
