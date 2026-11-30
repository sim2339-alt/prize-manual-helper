"""PC 브라우저를 열어 '내 기본정보'만 채워 주는 도우미.

중요한 원칙
-----------
1. 설문 문항(객관식·주관식·만족도)의 답을 고르지 않는다.
2. 라디오/체크박스/제출 버튼을 누르지 않는다. Enter 키도 보내지 않는다.
3. 오직 아래 기본정보 칸만 채운다.
   이름, 전화번호(1칸 또는 3칸 분할), 이메일, 생년월일(1칸 또는 3칸 분할),
   연령대, 성별, 거주지(시·도 / 시·군·구), 주소, 직업, 소속.
4. 이미 값이 들어 있는 칸은 [덮어쓰기] 옵션이 켜지지 않는 한 건드리지 않는다.
5. [기본정보 다시 채우기]는 '지금 열려 있는 탭'의 현재 화면을 그 자리에서 다시
   스캔한다. 설문 마지막 페이지에서 전화번호를 받는 경우에도 동작한다.
"""
from __future__ import annotations

import queue
import re
import threading
import time
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# 채우면 안 되는 입력 종류
BLOCKED_TYPES = {
    "hidden", "submit", "button", "reset", "image", "file", "password",
    "checkbox", "radio", "search", "color", "range", "time", "week", "month",
    "datetime-local", "datetime",
}
FILL_TAGS = {"input", "textarea", "select"}
TEXT_TYPES = {"text", "tel", "email", "number", "url", "date", ""}

# 이 키들만 채운다. (설문 답변 키는 존재하지 않는다)
SAFE_KEYS = {
    "name", "phone", "phone1", "phone2", "phone3",
    "birth", "birth1", "birth2", "birth3",
    "email", "age", "gender", "region", "region2", "address", "job", "org",
}

KEY_PATTERNS = {
    "email": [r"이메일", r"메일주소", r"email", r"e\-?mail"],
    "phone": [r"휴대폰", r"휴대전화", r"핸드폰", r"전화번호", r"연락처", r"전화",
              r"phonenumber", r"telno", r"phone(?![a-z])", r"tel(?![a-z])",
              r"hp(?![a-z])", r"mobile", r"cell"],
    "birth": [r"생년월일", r"생일", r"출생", r"birth", r"생년"],
    "gender": [r"성별", r"gender", r"sex(?![a-z])"],
    "age": [r"연령", r"나이", r"age(?![a-z])"],
    "name": [r"이름", r"성명", r"성함", r"예금주", r"신청자명", r"참가자명",
             r"fullname", r"name(?![a-z0-9])"],
    "region2": [r"시군구", r"군구", r"읍면동", r"구군", r"district", r"county"],
    "region": [r"거주지", r"거주지역", r"사는곳", r"지역", r"시도", r"도시",
               r"region", r"city", r"province"],
    "address": [r"상세주소", r"도로명", r"주소", r"address", r"street"],
    "job": [r"직업", r"job(?![a-z])", r"occupation"],
    "org": [r"소속", r"직장", r"회사", r"학교", r"기관", r"organization", r"company"],
}
KEY_PRIORITY = ["email", "phone", "birth", "gender", "age", "name",
                "region2", "region", "address", "job", "org"]

NEGATIVE_PATTERNS = {
    "name": [r"아이디", r"닉네임", r"추천인", r"검색", r"파일", r"제목", r"url"],
    "email": [r"수신", r"추천", r"보내는"],
    "phone": [r"인증번호", r"인증코드", r"비밀번호", r"쿠폰", r"아이디또는전화번호", r"아이디/전화번호"],
    "region": [r"관심", r"선호", r"희망", r"방문", r"출발", r"도착", r"배송", r"희망지역"],
    "address": [r"이메일", r"메일", r"웹", r"url", r"링크", r"배송", r"관심", r"선호"],
    "age": [r"권장", r"연령별"],
    "org": [r"추천"],
}

# 설문 답변으로 오인될 수 있는 단어가 라벨에 있으면 아예 건드리지 않는다.
SURVEY_WORDS = [r"의견", r"답변", r"응답", r"만족", r"이유", r"건의", r"문의",
                r"제목", r"한마디", r"소감", r"후기", r"설문내용", r"질문"]

PHONE_WORD = (r"(?:휴대폰|휴대전화|핸드폰|전화번호|연락처|전화|"
              r"(?<![a-z])(?:tel|phone|hp|mobile|cell)(?![a-z0-9]))")


def compact(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").lower())


def norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").lower()).strip()


def field_text(d: dict) -> str:
    parts = [d.get(k) or "" for k in ("label", "aria", "placeholder", "title", "name", "id", "autocomplete")]
    return norm_space(" ".join(parts))


def field_compact(d: dict) -> str:
    return compact(field_text(d))


def has_survey_word(d: dict) -> bool:
    c = field_compact(d)
    return any(re.search(p, c) for p in SURVEY_WORDS)


def classify(d: dict) -> str | None:
    """입력 칸 하나를 기본정보 키로 분류한다. 해당 없으면 None."""
    if (d.get("tag") not in FILL_TAGS) or (d.get("type") in BLOCKED_TYPES):
        return None
    c = field_compact(d)
    if not c:
        return None
    best, best_score = None, 0
    for key, patterns in KEY_PATTERNS.items():
        negs = NEGATIVE_PATTERNS.get(key, [])
        if any(re.search(n, c) for n in negs):
            continue
        score = sum(1 for p in patterns if re.search(p, c))
        if not score:
            continue
        if score > best_score:
            best, best_score = key, score
        elif score == best_score and best is not None \
                and KEY_PRIORITY.index(key) < KEY_PRIORITY.index(best):
            best = key
    return best


def phone_digits(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("82"):
        d = "0" + d[2:]
    return d


def phone_groups(phone: str) -> list[str] | None:
    d = phone_digits(phone)
    if len(d) == 11:
        return [d[:3], d[3:7], d[7:]]
    if len(d) == 10:
        return [d[:3], d[3:6], d[6:]]
    if len(d) == 9:
        return [d[:2], d[2:5], d[5:]]
    if len(d) > 6:
        return [d[:3], d[3:-4], d[-4:]]
    return None


def phone_part_hint(d: dict) -> int | None:
    """전화번호 1/2/3번째 칸 힌트를 찾는다."""
    c = field_compact(d)
    if not re.search(PHONE_WORD, c):
        return None
    m = re.search(PHONE_WORD + r"(?:번호|no)?[^0-9]{0,2}([123])(?![0-9])", c)
    if m:
        return int(m.group(1))
    if re.search(r"앞자리|첫자리|앞번호", c):
        return 1
    if re.search(r"중간자리|가운데자리|중간번호", c):
        return 2
    if re.search(r"뒷자리|뒤자리|끝자리|마지막자리|뒷번호", c):
        return 3
    if re.search(PHONE_WORD, c):
        m = re.search(PHONE_WORD + r"(?:_|-)?\s*([123])$", norm_space(field_text(d)))
        if m:
            return int(m.group(1))
    return None


def _is_blank(d: dict) -> bool:
    if d.get("tag") == "select":
        idx = d.get("selectedIndex")
        if idx is not None and idx > 0:
            return False
        return True
    return not str(d.get("value") or "").strip()


def detect_split_groups(descs: list[dict]) -> dict[str, tuple[str, int]]:
    """전화번호 3칸(그리고 생년월일 3칸)을 찾아 mark -> (종류, 순번)으로 돌려준다."""
    out: dict[str, tuple[str, int]] = {}

    # 1) 이름/아이디에 tel1, phone2, hp3 처럼 명시된 경우
    for d in descs:
        if d.get("tag") not in FILL_TAGS or d.get("type") in BLOCKED_TYPES:
            continue
        part = phone_part_hint(d)
        if part:
            out[d["mark"]] = ("phone", part)

    # 2) maxlength가 3·4·4 인 연속 3칸 (같은 부모 안에서 나란히)
    runs: list[list[dict]] = []
    cur: list[dict] = []
    for d in descs:
        ok = (d.get("tag") in ("input", "textarea")
              and d.get("type") in TEXT_TYPES
              and _is_blank(d)
              and (d.get("maxlength") in (2, 3, 4)
                   or (d.get("maxlength") is None and d.get("type") == "tel")))
        if ok and (not cur or (d.get("index") == cur[-1].get("index", -99) + 1
                               and d.get("parentId") == cur[-1].get("parentId"))):
            cur.append(d)
        else:
            if len(cur) >= 3:
                runs.append(cur)
            cur = [d] if ok else []
    if len(cur) >= 3:
        runs.append(cur)

    for run in runs:
        for w in range(len(run) - 2):
            tri = run[w:w + 3]
            if any(d["mark"] in out for d in tri):
                continue
            text = compact(" ".join(field_text(d) for d in tri))
            lens = tuple(d.get("maxlength") for d in tri)
            if re.search(r"년|월|일|yyyy|mm|dd|생년|birth", text) or lens == (4, 2, 2):
                continue  # 생년월일 3칸은 전화번호로 보지 않는다
            if lens in ((3, 4, 4), (3, 3, 4), (2, 3, 4), (2, 4, 4)):
                for n, d in enumerate(tri, 1):
                    out[d["mark"]] = ("phone", n)
            elif all(d.get("type") == "tel" and d.get("maxlength") is None for d in tri):
                for n, d in enumerate(tri, 1):
                    out[d["mark"]] = ("phone", n)
    return out


def detect_birth_split(descs: list[dict]) -> dict[str, tuple[str, int]]:
    """생년월일 3칸(년/월/일)을 찾는다. (4,2,2) 연속 또는 라벨에 년·월·일."""
    out: dict[str, tuple[str, int]] = {}
    for d in descs:
        if d.get("tag") not in FILL_TAGS or d.get("type") in BLOCKED_TYPES:
            continue
        c = field_compact(d)
        if not re.search(r"생년|생일|출생|birth", c):
            continue
        if re.search(r"생년월일|생일전체|birthdate|dateofbirth", c):
            continue
        if re.search(r"(월|month|mm)", c) and not re.search(r"생년월", c):
            out[d["mark"]] = ("birth", 2)
        elif re.search(r"(일|day|dd)", c):
            out[d["mark"]] = ("birth", 3)
        else:
            out[d["mark"]] = ("birth", 1)

    # (4,2,2) 연속 3칸
    run: list[dict] = []
    def flush(items):
        if len(items) == 3 and tuple(x.get("maxlength") for x in items) == (4, 2, 2) \
                and all(_is_blank(x) for x in items):
            for n, x in enumerate(items, 1):
                out.setdefault(x["mark"], ("birth", n))

    for d in descs:
        ok = (d.get("tag") == "input" and d.get("type") in TEXT_TYPES
              and d.get("maxlength") in (2, 4) and _is_blank(d))
        if ok and (not run or (d.get("index") == run[-1].get("index", -99) + 1
                               and d.get("parentId") == run[-1].get("parentId"))):
            run.append(d)
        else:
            flush(run)
            run = [d] if ok else []
    flush(run)
    return out


def _option_match(d: dict, candidates: list[str]) -> dict | None:
    """select 옵션 중 후보와 가장 잘 맞는 것을 고른다."""
    opts = d.get("options") or []
    cands = [compact(c) for c in candidates if c]
    if not cands:
        return None
    for exact in (True, False):
        for o in opts:
            t = compact(o.get("text"))
            v = compact(o.get("value"))
            if not t:
                continue
            for c in cands:
                if exact and (t == c or v == c):
                    return o
                if not exact and (c in t or t in c or c in v):
                    return o
    return None


GENDER_ALIASES = {
    "남성": ["남성", "남자", "남", "male", "m"],
    "여성": ["여성", "여자", "여", "female", "f"],
}


def _value_for(key: str, d: dict, profile: dict) -> str | None:
    """기본정보 키에 해당하는 값을 폼 칸 모양에 맞춰 만든다."""
    if key == "name":
        return (profile.get("name") or "").strip() or None
    if key == "phone":
        phone = (profile.get("phone") or "").strip()
        if not phone:
            return None
        digits = phone_digits(phone)
        if d.get("type") == "number" or d.get("maxlength") == 11:
            return digits or None
        return phone
    if key == "email":
        return (profile.get("email") or "").strip() or None
    if key == "birth":
        birth = (profile.get("birth") or "").strip()
        if not birth:
            return None
        m = re.match(r"(\d{4})\D?(\d{2})\D?(\d{2})", birth)
        if not m:
            return None
        y, mo, da = m.groups()
        ml = d.get("maxlength")
        if d.get("type") == "date" or ml in (10, 12):
            return f"{y}-{mo}-{da}"
        if ml == 8:
            return f"{y}{mo}{da}"
        if ml == 6:
            return f"{y[2:]}{mo}{da}"
        return f"{y}-{mo}-{da}"
    if key == "age":
        age = (profile.get("age") or "").strip()
        if age:
            return age
        group = (profile.get("age_group") or "").strip()
        return group or None
    if key == "gender":
        return (profile.get("gender") or "").strip() or None
    if key in ("region", "region2"):
        district = (profile.get("district") or "").strip()
        region = (profile.get("region") or "").strip()
        if key == "region2":
            return district or None
        # "거주지" 한 칸이면 구/시를 우선, 선택지에 맞는 값은 select 단계에서 재조정
        return district or region or None
    if key == "address":
        address = (profile.get("address") or "").strip()
        if address:
            return address
        r = (profile.get("region") or "").strip()
        dd = (profile.get("district") or "").strip()
        combo = " ".join(x for x in (r, dd) if x)
        return combo or None
    if key == "job":
        return (profile.get("job") or "").strip() or None
    if key == "org":
        return (profile.get("org") or "").strip() or None
    return None


def mask_value(key: str, value: str) -> str:
    value = value or ""
    if key == "phone":
        d = phone_digits(value)
        if len(d) >= 7:
            return f"{d[:3]}-****-{d[-4:]}"
        return "****"
    if key == "email":
        if "@" in value:
            local, domain = value.split("@", 1)
            return (local[:2] + "***@" + domain) if local else "***@" + domain
        return "***"
    if key == "birth":
        return value[:4] + "-**-**" if len(value) >= 4 else "****"
    return value


def plan_fills(descs: list[dict], profile: dict,
               overwrite: bool = False) -> tuple[list[dict], list[dict]]:
    """스캔 결과 -> (채울 목록, 건너뛴 목록). 절대 제출/선택 동작을 만들지 않는다."""
    plans: list[dict] = []
    skipped: list[dict] = []
    split = detect_split_groups(descs)
    birth_split = detect_birth_split(descs)
    groups = phone_groups(profile.get("phone") or "")
    birth = (profile.get("birth") or "").strip()
    bm = re.match(r"(\d{4})\D?(\d{2})\D?(\d{2})", birth)

    for d in descs:
        if d.get("tag") not in FILL_TAGS or d.get("type") in BLOCKED_TYPES:
            continue
        if has_survey_word(d):
            continue
        mark = d["mark"]
        kind = split.get(mark) or birth_split.get(mark)
        key = classify(d)
        if kind is None and key is None:
            continue

        if not _is_blank(d) and not overwrite:
            skipped.append({"label": (d.get("label") or d.get("placeholder") or key or "")[:40],
                            "key": key or (kind[0] if kind else ""),
                            "reason": "이미 입력됨"})
            continue

        method = "select" if d.get("tag") == "select" else "fill"
        entry = {"mark": mark, "dtype": d.get("type"), "tag": d.get("tag"),
                 "label": (d.get("label") or d.get("placeholder") or "")[:50],
                 "method": method}

        if kind and kind[0] == "phone":
            n = kind[1]
            if not groups:
                continue
            val = groups[n - 1]
            entry.update(key=f"phone{n}", value=val, value_masked=mask_value(f"phone{n}", val))
            if method == "select":
                opt = _option_match(d, [val, val.lstrip("0")])
                if not opt:
                    continue
                entry.update(option_label=opt["text"], option_value=opt["value"])
        elif kind and kind[0] == "birth":
            n = kind[1]
            if not bm:
                continue
            val = bm.group(n)
            entry.update(key=f"birth{n}", value=val, value_masked=mask_value(f"birth{n}", val))
            if method == "select":
                opt = _option_match(d, [val, val.lstrip("0")])
                if not opt:
                    continue
                entry.update(option_label=opt["text"], option_value=opt["value"])
        else:
            if key not in SAFE_KEYS:
                continue
            val = _value_for(key, d, profile)
            if not val:
                continue
            if method == "select":
                cands = [val]
                if key == "gender":
                    cands = GENDER_ALIASES.get(val, [val])
                elif key == "age":
                    cands = [val, val.replace("대", ""), val + "대"]
                elif key in ("region", "region2"):
                    cands = [val, profile.get("region") or "", profile.get("district") or ""]
                elif key == "phone" and groups:
                    cands = [groups[0], val]
                elif key == "birth" and bm:
                    cands = [bm.group(1), val]
                opt = _option_match(d, cands)
                if not opt:
                    skipped.append({"label": entry["label"], "key": key,
                                    "reason": "선택지에 맞는 값 없음"})
                    continue
                entry.update(key=key, value=val, value_masked=val,
                             option_label=opt["text"], option_value=opt["value"])
            else:
                entry.update(key=key, value=val, value_masked=mask_value(key, val))

        plans.append(entry)

    assert_safe_plan(plans)
    return plans, skipped


def assert_safe_plan(plans: list[dict]) -> None:
    """안전 경계를 코드로 강제한다. 위반 시 즉시 예외."""
    for p in plans:
        if p.get("key") not in SAFE_KEYS:
            raise AssertionError(f"허용되지 않은 키: {p.get('key')}")
        if p.get("method") not in ("fill", "select"):
            raise AssertionError(f"허용되지 않은 동작: {p.get('method')}")
        if p.get("dtype") in BLOCKED_TYPES:
            raise AssertionError(f"채우면 안 되는 입력 종류: {p.get('dtype')}")


# 브라우저 안에서 입력 칸을 수집하는 스크립트 (값을 바꾸지 않고 data-pmh-mark만 붙임)
JS_COLLECT = r"""
(prefix) => {
  const out = [];
  const parentIds = new WeakMap();
  let pseq = 0;
  const norm = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const els = Array.from(document.querySelectorAll('input,textarea,select'));
  let i = 0;
  for (const el of els) {
    const tag = el.tagName.toLowerCase();
    let type = (el.getAttribute('type') || '').toLowerCase();
    if (!type) type = tag === 'textarea' ? 'textarea' : (tag === 'select' ? 'select' : 'text');
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') continue;
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) continue;
    if (el.disabled || el.readOnly) continue;
    let label = '';
    if (el.id) {
      try {
        const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (l) label = norm(l.innerText);
      } catch (e) {}
    }
    if (!label) { const p = el.closest('label'); if (p) label = norm(p.innerText); }
    if (!label) {
      const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
      if (ids.length) label = norm(ids.map(id => { const n = document.getElementById(id); return n ? n.innerText : ''; }).join(' '));
    }
    if (!label) {
      let prev = el.previousElementSibling, depth = 0;
      while (prev && depth < 3 && !label) {
        const t = norm(prev.innerText);
        if (t && t.length <= 60) label = t;
        prev = prev.previousElementSibling; depth++;
      }
    }
    if (!label) {
      let cur = el.parentElement, up = 0;
      while (cur && cur !== document.body && up < 5 && !label) {
        const inputs = cur.querySelectorAll('input,textarea,select').length;
        if (inputs <= 3) {
          const hd = cur.querySelector('h1,h2,h3,h4,[role=heading],strong,legend,.title,.question_title,[class*=title],[class*=Title]');
          if (hd) {
            const t = norm(hd.innerText);
            if (t && t.length <= 120) { label = t; break; }
          }
          const clone = cur.cloneNode(true);
          clone.querySelectorAll('input,textarea,select,button,script,style,option').forEach(n => n.remove());
          const t = norm(clone.innerText);
          if (t && t.length <= 100) { label = t; break; }
        }
        cur = cur.parentElement; up++;
      }
    }
    if (!label) {
      const cell = el.closest('td,th,li');
      if (cell) { const t = norm(cell.innerText); if (t && t.length <= 40) label = t; }
    }
    const par = el.parentElement;
    if (par && !parentIds.has(par)) parentIds.set(par, pseq++);
    const mark = prefix + i;
    try { el.setAttribute('data-pmh-mark', mark); } catch (e) {}
    out.push({
      mark, tag, type,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      aria: el.getAttribute('aria-label') || '',
      title: el.getAttribute('title') || '',
      autocomplete: el.getAttribute('autocomplete') || '',
      maxlength: (el.maxLength && el.maxLength > 0 && el.maxLength < 1000) ? el.maxLength : null,
      label: label.slice(0, 100),
      value: (el.value || ''),
      selectedIndex: (tag === 'select') ? el.selectedIndex : null,
      options: (tag === 'select') ? Array.from(el.options).map(o => ({value: o.value, text: norm(o.textContent)})).slice(0, 150) : null,
      index: i,
      parentId: par ? parentIds.get(par) : -1,
      required: !!el.required
    });
    i++;
  }
  return out;
}
"""

MARK_PREFIX = "pmh_"


def fill_page(page, profile: dict, overwrite: bool = False) -> dict:
    """현재 페이지(모든 iframe 포함)를 지금 이 순간 다시 스캔해 기본정보만 채운다."""
    report = {"ok": True, "url": getattr(page, "url", ""), "title": "",
              "filled": [], "skipped": [], "fields_seen": 0, "frames": 0, "errors": []}
    try:
        report["title"] = page.title()
    except Exception:
        pass
    try:
        host = (urllib.parse.urlparse(report["url"] or "").hostname or "").lower()
    except Exception:
        host = ""
    if host == "nid.naver.com" or host.endswith(".nid.naver.com"):
        _handle_naver_login(page, profile, report, overwrite=overwrite)
        return report
    try:
        frames = list(page.frames)
    except Exception:
        frames = []
    for n, frame in enumerate(frames, 1):
        try:
            descs = frame.evaluate(JS_COLLECT, f"{MARK_PREFIX}f{n}_")
        except Exception as e:
            report["errors"].append(f"프레임 {n} 스캔 실패: {type(e).__name__}")
            continue
        if not descs:
            continue
        report["frames"] += 1
        report["fields_seen"] += len(descs)
        plans, skipped = plan_fills(descs, profile, overwrite=overwrite)
        report["skipped"].extend(skipped)
        for p in plans:
            try:
                loc = frame.locator(f'[data-pmh-mark="{p["mark"]}"]')
                if p["method"] == "select":
                    try:
                        loc.select_option(label=p["option_label"], timeout=3000)
                    except Exception:
                        loc.select_option(value=p["option_value"], timeout=3000)
                else:
                    loc.fill(p["value"], timeout=3000)
                report["filled"].append({"key": p["key"], "label": p["label"],
                                         "method": p["method"], "value": p["value_masked"]})
            except Exception as e:
                report["errors"].append(f"{p.get('label') or p.get('key')} 칸 입력 실패: {type(e).__name__}")
    report["filled_count"] = len(report["filled"])
    report["skipped_count"] = len(report["skipped"])
    _handle_naver_login(page, profile, report, overwrite=overwrite)
    return report


def safe_url(url: str) -> str:
    p = urllib.parse.urlparse((url or "").strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("http/https 주소만 열 수 있습니다.")
    return url.strip()


# ---------------------------------------------------------------------------
# 키보드 접근성 보조 (숫자키 보기 선택 · 문항 이동 · Alt+F / Alt+A)
# ---------------------------------------------------------------------------
JS_SHORTCUT = r"""
(function () {
  if (window.__pmhShortcutInstalled) return;
  window.__pmhShortcutInstalled = true;
  const LS = 'pmh_kbd_shortcut';
  const BLUE = '#2563eb';
  let enabled = true;
  try { enabled = localStorage.getItem(LS) !== 'off'; } catch (e) {}
  window.__pmhShortcutEnabled = enabled;
  let groups = [];
  let active = null;
  let savedStyle = null;
  let badges = [];
  let tipEl = null;
  let gid = 0;
  const SEL = 'input[type=radio],input[type=checkbox],[role=radio],[role=checkbox],[role=option],button[aria-pressed],button[aria-checked]';
  const SUBMIT_WORDS = /(제출|완료|다음|이전|신청|보내기|저장|로그인|회원가입|닫기|취소|확인)/;
  const CONSENT_WORDS = /(개인정보|약관|동의|수집|이용|제공|위탁)/;
  const CONSENT_NO = /(거부|동의하지|미동의|아니오|아니요|선택\s*안\s*함|마케팅|광고성|정보수신)/;
  const OPT_NON_CONSENT = /(비동의|동의\s*하지\s*않|동의\s*안\s*함|미동의|거부|거절|반대|disagree|do\s*not\s*agree)/i;
  const OPT_CONSENT = /(동의|agree)/i;

  function isTyping(el) {
    if (!el) return false;
    if (el.isContentEditable) return true;
    const tag = (el.tagName || '').toLowerCase();
    if (tag === 'textarea' || tag === 'select') return true;
    if (tag === 'input') {
      const t = (el.type || 'text').toLowerCase();
      return !['radio', 'checkbox', 'button', 'submit', 'reset', 'image', 'file', 'color', 'range'].includes(t);
    }
    return false;
  }
  function visible(el) {
    try {
      if (!el.getClientRects().length) return false;
      const r = el.getBoundingClientRect();
      if (r.width < 2 && r.height < 2) return false;
      const s = getComputedStyle(el);
      return !(s.display === 'none' || s.visibility === 'hidden' || s.opacity === '0');
    } catch (e) { return false; }
  }
  function labelOf(el) {
    try {
      if (el.id) {
        const l = document.querySelector('label[for="' + CSS.escape(el.id) + '"]');
        if (l) return l;
      }
      return el.closest('label');
    } catch (e) { return null; }
  }
  function textOf(el) {
    let t = '';
    const l = labelOf(el);
    if (l) t = l.innerText || '';
    if (!t) t = el.getAttribute('aria-label') || '';
    if (!t) {
      const p = el.closest('li,td,[role=radio],[role=checkbox],[role=option]');
      if (p) t = p.innerText || '';
    }
    if (!t) {
      let prev = el.previousElementSibling;
      if (prev) t = prev.innerText || '';
    }
    return (t || '').replace(/\[\d\]\s*/g, '').replace(/\s+/g, ' ').trim().slice(0, 160);
  }
  function commonAncestor(a, b) {
    const anc = new Set();
    let n = a;
    while (n) { anc.add(n); n = n.parentElement; }
    n = b;
    while (n) { if (anc.has(n)) return n; n = n.parentElement; }
    return document.body;
  }
  function collect() {
    const found = [];
    document.querySelectorAll(SEL).forEach(function (el) {
      if (el.closest && el.closest('[data-pmh-badge],[data-pmh-pill]')) return;
      if (el.tagName === 'INPUT' && !['radio', 'checkbox'].includes((el.type || '').toLowerCase())) return;
      if (el.disabled) return;
      const lbl = labelOf(el);
      if (!visible(el) && !(lbl && visible(lbl))) return;
      const t = textOf(el);
      if (SUBMIT_WORDS.test(t)) return;
      found.push({ el: el, text: t });
    });
    const map = new Map();
    found.forEach(function (o) {
      const el = o.el;
      let key, box = null;
      if (el.tagName === 'INPUT' && el.type === 'radio' && el.name) {
        key = 'r:' + ((el.form && el.form.id) || '') + ':' + el.name;
      } else {
        let p = el.parentElement, k = null;
        for (let i = 0; i < 5 && p; i++) {
          if (p !== document.body && p.parentElement) {
            let n = 0;
            try { n = p.querySelectorAll(SEL).length; } catch (e) {}
            if (n >= 2) { k = p; break; }
          }
          p = p.parentElement;
        }
        if (k) {
          if (!k.__pmhGid) k.__pmhGid = 'c' + (++gid);
          key = 'c:' + k.__pmhGid; box = k;
        } else {
          key = 's:' + (el.id || ('x' + (++gid)));
        }
      }
      if (!map.has(key)) map.set(key, { key: key, opts: [], box: box });
      const g = map.get(key);
      g.opts.push(o);
      if (box) g.box = box;
    });
    const arr = Array.from(map.values()).filter(function (g) { return g.opts.length; });
    arr.forEach(function (g) {
      if (!g.box) {
        let a = g.opts[0].el;
        for (let i = 1; i < g.opts.length; i++) a = commonAncestor(a, g.opts[i].el);
        g.box = a;
      }
      if (g.opts.length === 1) {
        g.box = labelOf(g.opts[0].el) || g.opts[0].el.parentElement || g.opts[0].el;
      }
      g.multi = g.opts.some(function (o) {
        return (o.el.tagName === 'INPUT' && o.el.type === 'checkbox') ||
               (o.el.getAttribute && o.el.getAttribute('role') === 'checkbox');
      });
      const hasConsent = g.opts.some(function (o) { return OPT_CONSENT.test(o.text) && !OPT_NON_CONSENT.test(o.text); });
      const hasNonConsent = g.opts.some(function (o) { return OPT_NON_CONSENT.test(o.text); });
      if (hasConsent && hasNonConsent) {
        g.opts.sort(function (a, b) {
          const ra = OPT_NON_CONSENT.test(a.text) ? 1 : (OPT_CONSENT.test(a.text) ? 0 : 2);
          const rb = OPT_NON_CONSENT.test(b.text) ? 1 : (OPT_CONSENT.test(b.text) ? 0 : 2);
          return ra - rb;
        });
      }
      g.top = Math.min.apply(null, g.opts.map(function (o) {
        try { return o.el.getBoundingClientRect().top; } catch (e) { return 1e9; }
      }));
    });
    arr.sort(function (a, b) { return a.top - b.top; });
    return arr;
  }
  function clearVisual() {
    if (savedStyle && savedStyle.el) {
      try {
        savedStyle.el.style.outline = savedStyle.outline;
        savedStyle.el.style.outlineOffset = savedStyle.offset;
        savedStyle.el.style.background = savedStyle.bg;
        savedStyle.el.style.borderRadius = savedStyle.radius;
      } catch (e) {}
    }
    savedStyle = null;
    badges.forEach(function (b) { try { b.remove(); } catch (e) {} });
    badges = [];
  }
  function showTip(msg, ms) {
    if (!tipEl) {
      tipEl = document.createElement('div');
      tipEl.setAttribute('data-pmh-tip', '1');
      tipEl.style.cssText = 'position:fixed;left:50%;bottom:20px;transform:translateX(-50%);z-index:2147483647;' +
        'background:#1e293b;color:#fff;padding:8px 14px;border-radius:8px;font:600 12px/1.45 system-ui,sans-serif;' +
        'box-shadow:0 8px 24px rgba(0,0,0,.25);pointer-events:none;opacity:0;transition:opacity .18s';
    }
    if (!tipEl.isConnected) document.documentElement.appendChild(tipEl);
    tipEl.textContent = msg;
    tipEl.style.opacity = '1';
    clearTimeout(tipEl.__t);
    tipEl.__t = setTimeout(function () { tipEl.style.opacity = '0'; }, ms || 1300);
  }
  window.__pmhNotify = showTip;

  function updatePill() {
    let p = document.querySelector('[data-pmh-pill]');
    if (!p) {
      p = document.createElement('div');
      p.setAttribute('data-pmh-pill', '1');
      p.style.cssText = 'position:fixed;right:14px;bottom:14px;z-index:2147483646;cursor:pointer;' +
        'padding:6px 10px;border-radius:999px;font:700 11px/1.2 system-ui,sans-serif;' +
        'box-shadow:0 6px 18px rgba(0,0,0,.18);user-select:none';
      p.addEventListener('click', function (e) {
        e.stopPropagation();
        window.__pmhSetShortcut(!enabled);
      });
      document.documentElement.appendChild(p);
    }
    p.textContent = '⌨ 1~9 보기 선택 ' + (enabled ? 'ON' : 'OFF');
    p.style.background = enabled ? BLUE : '#94a3b8';
    p.style.color = '#fff';
    p.title = '숫자키로 보기 선택 · Alt+F 기본정보 · Alt+A 동의 체크 (클릭하면 켬/끔)';
  }
  function setActive(g, scroll) {
    if (!enabled) { active = g || active; clearVisual(); return; }
    clearVisual();
    active = g || null;
    if (!g) return;
    const box = g.box;
    if (box && box !== document.body && box !== document.documentElement) {
      savedStyle = {
        el: box, outline: box.style.outline, offset: box.style.outlineOffset,
        bg: box.style.background, radius: box.style.borderRadius
      };
      box.style.outline = '3px solid ' + BLUE;
      box.style.outlineOffset = '2px';
      box.style.background = 'rgba(37,99,235,.06)';
      box.style.borderRadius = box.style.borderRadius || '8px';
    }
    g.opts.slice(0, 9).forEach(function (o, i) {
      const host = labelOf(o.el) || o.el;
      const b = document.createElement('span');
      b.setAttribute('data-pmh-badge', '1');
      b.textContent = '[' + (i + 1) + ']';
      b.style.cssText = 'display:inline-block;margin-right:5px;padding:0 4px;border-radius:4px;' +
        'background:' + BLUE + ';color:#fff;font:800 10.5px/1.6 system-ui,sans-serif;vertical-align:middle';
      try {
        if (host.tagName === 'INPUT' && host.parentElement) host.parentElement.insertBefore(b, host);
        else host.insertBefore(b, host.firstChild);
        badges.push(b);
      } catch (e) {}
    });
    if (scroll && box && box.scrollIntoView) {
      try { box.scrollIntoView({ behavior: 'smooth', block: 'center' }); } catch (e) {}
    }
  }
  function refresh() {
    if (!enabled) { clearVisual(); return; }
    const prev = active && active.box;
    clearVisual();
    groups = collect();
    if (!groups.length) { setActive(null); return; }
    let g = groups.find(function (x) { return x.box === prev; });
    if (!g) g = groups.find(function (x) { return x.opts.some(function (o) { return o.el === document.activeElement; }); });
    if (!g) {
      g = groups.find(function (x) {
        try { return x.box.getBoundingClientRect().bottom > 4; } catch (e) { return false; }
      }) || groups[0];
    }
    setActive(g);
  }
  function clickOption(o) {
    const el = o.el;
    const label = labelOf(el);
    try {
      if (label && el.tagName === 'INPUT') label.click();
      else el.click();
    } catch (e) { try { el.click(); } catch (e2) {} }
  }
  let nextTimer = null;
  function cancelNextAuto(silent) {
    if (nextTimer) { clearInterval(nextTimer); nextTimer = null; if (!silent) showTip('다음 이동을 취소했습니다.', 1000); }
  }
  function findNextButton() {
    const btns = Array.from(document.querySelectorAll('button,input[type=button],input[type=submit],a[role=button]'));
    return btns.find(function (b) {
      if (b.disabled || !visible(b)) return false;
      const t = (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
      if (!t || t.length > 20) return false;
      if (/(제출|완료|응모|신청|보내기|저장|종료|닫기|취소|로그인)/.test(t)) return false;
      return /^(다음|다음\s*페이지|다음으로|시작하기|next)(\s*[>›»])?$/i.test(t);
    }) || null;
  }
  function hasEmptyTextInputs() {
    const ins = Array.from(document.querySelectorAll('input,textarea'));
    return ins.some(function (el) {
      if (el.disabled || el.readOnly || !visible(el)) return false;
      const t = (el.type || 'text').toLowerCase();
      if (['hidden','radio','checkbox','button','submit','reset','image','file'].includes(t)) return false;
      return !(el.value || '').trim();
    });
  }
  function allGroupsAnswered() {
    return groups.every(function (g) {
      return g.opts.some(function (o) {
        return o.el.tagName === 'INPUT' ? o.el.checked : (o.el.getAttribute('aria-checked') === 'true' || o.el.getAttribute('aria-pressed') === 'true');
      });
    });
  }
  function maybeAutoNext() {
    if (!enabled) return;
    const btn = findNextButton();
    if (!btn) return;
    if (hasEmptyTextInputs()) return;
    if (groups.length && !allGroupsAnswered()) return;
    cancelNextAuto(true);
    let sec = 2;
    showTip('누를 게 없어 ' + sec + '초 뒤 [다음]으로 넘어갑니다… (Esc 취소)', 1200);
    nextTimer = setInterval(function () {
      sec--;
      if (sec > 0) {
        showTip('누를 게 없어 ' + sec + '초 뒤 [다음]으로 넘어갑니다… (Esc 취소)', 1200);
      } else {
        cancelNextAuto(true);
        const b = findNextButton();
        if (b) b.click();
      }
    }, 1000);
  }
  function pick(n) {
    if (!enabled) return false;
    if (!active || !document.contains(active.box)) refresh();
    if (!active) return false;
    const o = active.opts[n - 1];
    if (!o) return false;
    clickOption(o);
    try {
      const host = labelOf(o.el) || o.el;
      host.style.boxShadow = '0 0 0 4px rgba(37,99,235,.35)';
      setTimeout(function () { host.style.boxShadow = ''; }, 450);
    } catch (e) {}
    if (!active.multi) {
      const idx = groups.indexOf(active);
      const next = groups[idx + 1];
      if (next) setActive(next, true); else { setActive(active); maybeAutoNext(); }
    } else {
      setActive(active);
    }
    return true;
  }
  function move(delta) {
    if (!enabled) return false;
    if (!groups.length) refresh();
    if (!groups.length) return false;
    let i = active ? groups.indexOf(active) : -1;
    if (i < 0) i = 0;
    const ni = Math.max(0, Math.min(groups.length - 1, i + delta));
    if (ni === i && delta !== 0) return false;
    setActive(groups[ni], true);
    return true;
  }
  function checkConsents() {
    let n = 0;
    const seenBox = new Set();
    document.querySelectorAll('input[type=checkbox],[role=checkbox]').forEach(function (cb) {
      if (cb.disabled || !visible(cb)) return;
      const done = cb.tagName === 'INPUT' ? cb.checked : cb.getAttribute('aria-checked') === 'true';
      if (done) return;
      const t = (textOf(cb) + ' ' + (cb.getAttribute('aria-label') || '')).replace(/\s+/g, ' ');
      if (!CONSENT_WORDS.test(t) || CONSENT_NO.test(t)) return;
      clickOption({ el: cb });
      seenBox.add(cb.closest('section,fieldset,form,[role=listitem],div') || cb);
      n++;
    });
    // 네이버폼 등 라디오/커스텀 버튼형 "동의합니다" 처리
    document.querySelectorAll('input[type=radio],[role=radio],button,[role=button]').forEach(function (el) {
      if (el.disabled || !visible(el)) return;
      if (el.closest && el.closest('[data-pmh-badge],[data-pmh-pill]')) return;
      const t = (textOf(el) || el.innerText || '').replace(/\s+/g, ' ').trim();
      if (!t || t.length > 30) return;
      if (!/^(?:✓\s*)?(동의합니다|동의함|동의)$/.test(t)) return;
      if (CONSENT_NO.test(t)) return;
      const done = el.tagName === 'INPUT' ? el.checked
        : (el.getAttribute('aria-checked') === 'true' || el.getAttribute('aria-pressed') === 'true'
           || /\b(checked|selected|active|is_selected|on)\b/i.test(el.className || ''));
      if (done) return;
      const card = el.closest('[role=listitem],fieldset,section,form,div[class]') || el.parentElement;
      const cardText = card ? (card.innerText || '').slice(0, 300) : '';
      if (cardText && /(마케팅|광고성|정보수신)/.test(cardText) && !/(개인정보|수집|제공|이용|위탁)/.test(cardText)) return;
      if (card && seenBox.has(card)) return;
      if (card) seenBox.add(card);
      clickOption({ el: el });
      n++;
    });
    return n;
  }
  function onKey(e) {
    if (e.isTrusted === false) return;
    if (e.key === 'Escape') { cancelNextAuto(false); return; }
    if (e.altKey && !e.ctrlKey && !e.metaKey && (e.key === 'Enter' || e.key.toLowerCase() === 'n')) {
      e.preventDefault();
      cancelNextAuto(true);
      const b = findNextButton();
      if (b) { showTip('[다음] 이동!', 700); b.click(); }
      else showTip('화면에 [다음] 버튼이 없습니다.', 1000);
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey) {
      const k = (e.key || '').toLowerCase();
      if (k === 'f') {
        e.preventDefault(); e.stopPropagation();
        window.__pmhFillReq = Date.now();
        showTip('선택한 프로필의 기본정보를 채우는 중…', 1800);
        return;
      }
      if (k === 'a') {
        e.preventDefault(); e.stopPropagation();
        const n = checkConsents();
        showTip(n ? ('동의 체크 ' + n + '개 완료') : '체크할 동의 항목을 찾지 못했습니다', 2000);
        return;
      }
    }
    if (!enabled) return;
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    if (isTyping(e.target) || isTyping(document.activeElement)) return;
    if (e.key >= '1' && e.key <= '9') {
      if (pick(Number(e.key))) { e.preventDefault(); e.stopPropagation(); }
      return;
    }
    if (e.key === 'ArrowDown') { if (move(1)) { e.preventDefault(); e.stopPropagation(); } return; }
    if (e.key === 'ArrowUp') { if (move(-1)) { e.preventDefault(); e.stopPropagation(); } return; }
  }
  window.__pmhSetShortcut = function (on) {
    enabled = !!on;
    window.__pmhShortcutEnabled = enabled;
    try { localStorage.setItem(LS, enabled ? 'on' : 'off'); } catch (e) {}
    if (enabled) refresh(); else clearVisual();
    updatePill();
  };
  window.__pmhTakeFillRequest = function () {
    const t = window.__pmhFillReq || 0;
    window.__pmhFillReq = 0;
    return t;
  };
  document.addEventListener('keydown', onKey, true);
  document.addEventListener('focusin', function (e) {
    if (isTyping(e.target)) clearVisual();
  }, true);
  document.addEventListener('focusout', function () {
    if (enabled) setTimeout(function () { if (!isTyping(document.activeElement)) refresh(); }, 60);
  }, true);
  document.addEventListener('click', function (e) {
    if (!enabled) return;
    if (e.target && e.target.closest && e.target.closest(SEL)) setTimeout(refresh, 60);
  }, true);
  function enableSelection() {
    try {
      if (!document.getElementById('pmh-unlock-select')) {
        const st = document.createElement('style');
        st.id = 'pmh-unlock-select';
        st.textContent = 'html,body,body *{ -webkit-user-select:text !important; -moz-user-select:text !important; user-select:text !important; }';
        (document.head || document.documentElement).appendChild(st);
      }
    } catch (e) {}
  }
  ['selectstart', 'copy', 'contextmenu', 'dragstart'].forEach(function (ev) {
    document.addEventListener(ev, function (e) { e.stopPropagation(); }, true);
  });
  function start() {
    enableSelection();
    updatePill();
    if (enabled) refresh();
    if (enabled && !groups.length && !hasEmptyTextInputs() && findNextButton()) {
      setTimeout(maybeAutoNext, 500);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
"""


def _handle_naver_login(page, profile: dict, report: dict, overwrite: bool = False) -> None:
    """네이버 로그인 화면(nid.naver.com)에서만 IP 보안 체크 해제 및 저장된 네이버 ID/PW를 채운다."""
    try:
        u = urllib.parse.urlparse(getattr(page, "url", "") or "")
        host = (u.hostname or "").lower()
    except Exception:
        return
    if not (host == "nid.naver.com" or host.endswith(".nid.naver.com")):
        return
    try:
        ip_off = page.evaluate("""() => {
            const cb = document.querySelector('input#ip_on, input[name="ip_on"], input[id*="ip_on"]');
            if (cb && cb.checked) {
                const lbl = document.querySelector('label[for="' + cb.id + '"]') || cb;
                lbl.click();
                return true;
            }
            return false;
        }""")
        if ip_off:
            report.setdefault("notes", []).append("네이버 IP 보안 체크 해제")
    except Exception:
        pass
    nid = (profile.get("naver_id") or "").strip()
    npw = (profile.get("naver_pw") or "").strip()
    if nid:
        try:
            loc = page.locator('input#id, input[name="id"]').first
            if loc.count() and (overwrite or not (loc.input_value(timeout=1000) or "").strip()):
                loc.fill(nid, timeout=2000)
                report["filled"].append({"key": "naver_id", "label": "네이버 아이디", "method": "fill", "value": mask_value("name", nid)})
        except Exception:
            pass
    if npw:
        try:
            loc = page.locator('input#pw, input[name="pw"]').first
            if loc.count() and (overwrite or not (loc.input_value(timeout=1000) or "").strip()):
                loc.fill(npw, timeout=2000)
                report["filled"].append({"key": "naver_pw", "label": "네이버 비밀번호", "method": "fill", "value": "****"})
        except Exception:
            pass
    report["filled_count"] = len(report["filled"])


def install_shortcut(page) -> int:
    """이미 열린 페이지(모든 iframe)에 키보드 보조 스크립트를 주입한다."""
    n = 0
    for frame in getattr(page, "frames", []):
        try:
            frame.evaluate(JS_SHORTCUT)
            n += 1
        except Exception:
            pass
    return n


def set_shortcut(page, enabled: bool) -> None:
    for frame in page.frames:
        try:
            frame.evaluate("(on) => { if (window.__pmhSetShortcut) window.__pmhSetShortcut(on); }",
                           bool(enabled))
        except Exception:
            pass


def take_fill_request(page) -> bool:
    """Alt+F 로 들어온 '기본정보 채우기' 요청이 있는지 확인하고 지운다."""
    for frame in page.frames:
        try:
            v = frame.evaluate("() => (window.__pmhTakeFillRequest ? window.__pmhTakeFillRequest() : 0)")
        except Exception:
            continue
        if v:
            return True
    return False


def _human_error(e: Exception) -> str:
    text = str(e)
    if "Executable doesn't exist" in text or "playwright install" in text:
        return "Chromium이 설치되어 있지 않습니다. run.bat(또는 run.sh)을 다시 실행해 주세요."
    if "Target page, context or browser has been closed" in text:
        return "브라우저 창이 닫혔습니다. [브라우저 열기]를 다시 눌러 주세요."
    if "Opening in existing browser session" in text:
        return "이미 열려 있는 브라우저 프로필입니다. 잠시 뒤 다시 시도해 주세요."
    return f"브라우저 오류: {text[:200]}"


class BrowserSession:
    """Playwright 영구 프로필 브라우저를 백그라운드 스레드에서 계속 띄워 둔다."""

    def __init__(self, user_data_dir: str | Path | None = None,
                 headless: bool = False, watch: bool = True, shortcut: bool = True):
        self.user_data_dir = Path(user_data_dir) if user_data_dir else BASE_DIR / "browser_profile"
        self.headless = headless
        self.watch = watch
        self.shortcut = shortcut
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._ctx = None
        self._error: str | None = None
        self._opened_origins: set[str] = set()
        self._watch_last = 0.0
        self._shortcut_last = 0.0
        self._watch_passes: dict[str, int] = {}
        self._profile_cache: dict = {}
        self.shortcut = True
        self.events: list[dict] = []

    # ---- 바깥에서 쓰는 API -------------------------------------------------
    def start(self, timeout: float = 90) -> dict:
        with self._start_lock:
            if self._thread and self._thread.is_alive():
                return {"ok": True}
            self._error = None
            self._stop.clear()
            self._ready.clear()
            self._thread = threading.Thread(target=self._loop, name="pmh-browser", daemon=True)
            self._thread.start()
        if not self._ready.wait(timeout):
            return {"ok": False, "error": "브라우저를 여는 데 시간이 너무 오래 걸립니다."}
        if self._error:
            return {"ok": False, "error": self._error}
        return {"ok": True}

    def submit(self, action: str, timeout: float = 90, **kwargs) -> dict:
        state = self.start()
        if not state.get("ok"):
            return state
        job = {"action": action, "kwargs": kwargs,
               "event": threading.Event(), "result": None}
        self._q.put(job)
        if not job["event"].wait(timeout):
            return {"ok": False, "error": "브라우저 응답이 없습니다. 창이 닫혔는지 확인해 주세요."}
        return job["result"] or {"ok": False, "error": "알 수 없는 오류"}

    def open_and_fill(self, url: str, profile: dict, overwrite: bool = False) -> dict:
        return self.submit("open", timeout=120, url=safe_url(url),
                           profile=profile, overwrite=overwrite)

    def fill_active(self, profile: dict, overwrite: bool = False,
                    page_index: int | None = None) -> dict:
        return self.submit("fill", timeout=90, profile=profile,
                           overwrite=overwrite, page_index=page_index)

    def tabs(self) -> dict:
        return self.submit("tabs", timeout=30)

    def set_watch(self, enabled: bool) -> dict:
        return self.submit("watch", timeout=20, enabled=bool(enabled))

    def status(self) -> dict:
        if not self._thread or not self._thread.is_alive():
            return {"running": False, "watch": self.watch, "tabs": [], "events": self.events[-20:]}
        return self.submit("status", timeout=20)

    def close(self, timeout: float = 15) -> dict:
        if not self._thread or not self._thread.is_alive():
            return {"ok": True}
        res = self.submit("stop", timeout=timeout)
        self._thread.join(timeout=5)
        return res

    # ---- 내부 --------------------------------------------------------------
    def _note(self, message: str) -> None:
        self.events.append({"time": time.strftime("%H:%M:%S"), "message": message})
        self.events[:] = self.events[-60:]

    def _pages(self) -> list:
        if not self._ctx:
            return []
        try:
            return [p for p in self._ctx.pages if not p.is_closed()]
        except Exception:
            return []

    def _loop(self) -> None:
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                self.user_data_dir.mkdir(parents=True, exist_ok=True)
                try:
                    self._ctx = pw.chromium.launch_persistent_context(
                        str(self.user_data_dir), headless=self.headless,
                        no_viewport=True, args=["--start-maximized"])
                except Exception:
                    self._ctx = pw.chromium.launch_persistent_context(
                        str(self.user_data_dir), headless=self.headless)
                self._ctx.add_init_script(JS_SHORTCUT)
                self._ready.set()
                while not self._stop.is_set():
                    try:
                        job = self._q.get(timeout=0.5)
                    except queue.Empty:
                        if self.watch and time.monotonic() - self._watch_last > 2.0:
                            self._watch_last = time.monotonic()
                            try:
                                self._watch_tick()
                            except Exception as e:
                                self._note("자동 채우기 확인 실패: " + _human_error(e))
                        if time.monotonic() - self._shortcut_last > 0.4:
                            self._shortcut_last = time.monotonic()
                            try:
                                self._poll_shortcuts()
                            except Exception:
                                pass
                        continue
                    if job["action"] == "stop":
                        job["result"] = {"ok": True}
                        job["event"].set()
                        break
                    try:
                        job["result"] = self._dispatch(job["action"], **job["kwargs"])
                    except Exception as e:
                        job["result"] = {"ok": False, "error": _human_error(e)}
                    job["event"].set()
        except Exception as e:
            self._error = _human_error(e)
            self._ready.set()
        finally:
            try:
                if self._ctx:
                    self._ctx.close()
            except Exception:
                pass
            self._ctx = None

    def _dispatch(self, action: str, **kw) -> dict:
        if action == "status":
            return {"ok": True, "running": True, "watch": self.watch,
                    "shortcut": self.shortcut,
                    "tabs": self._tab_list(), "events": self.events[-30:]}
        if action == "tabs":
            return {"ok": True, "tabs": self._tab_list(), "watch": self.watch,
                    "shortcut": self.shortcut}
        if action == "watch":
            self.watch = bool(kw.get("enabled"))
            self._note("자동 다시 채우기 " + ("켬" if self.watch else "끔"))
            return {"ok": True, "watch": self.watch}
        if action == "shortcut":
            self.shortcut = bool(kw.get("enabled"))
            for page in self._pages():
                set_shortcut(page, self.shortcut)
            self._note("키보드 보조 " + ("켬" if self.shortcut else "끔"))
            return {"ok": True, "shortcut": self.shortcut}
        if action == "profile":
            self._profile_cache = kw.get("profile") or {}
            if self._profile_cache.get("label"):
                self._note("프로필 전환: " + str(self._profile_cache.get("label")))
            return {"ok": True}
        if action == "open":
            url = safe_url(kw.get("url") or "")
            pages = self._pages()
            page = None
            for p in reversed(pages):
                if p.url == url:
                    page = p
                    break
            if page is None:
                page = next((p for p in pages if p.url in ("about:blank", "")), None)
                if page is None:
                    page = self._ctx.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=60000)
                try:
                    page.wait_for_timeout(1200)
                except Exception:
                    pass
            else:
                try:
                    page.bring_to_front()
                except Exception:
                    pass
            self._profile_cache = kw.get("profile") or {}
            origin = urllib.parse.urlparse(page.url).scheme + "://" + urllib.parse.urlparse(page.url).netloc
            self._opened_origins.add(origin)
            try:
                install_shortcut(page)
                set_shortcut(page, self.shortcut)
            except Exception:
                pass
            self._watch_passes[page.url] = 0
            report = fill_page(page, kw.get("profile") or {}, overwrite=bool(kw.get("overwrite")))
            self._note(f"페이지 열기: {url[:80]} · {report['filled_count']}칸 채움")
            return {"ok": True, **report, "tabs": self._tab_list()}
        if action == "fill":
            pages = self._pages()
            if not pages:
                return {"ok": False, "error": "열려 있는 브라우저 탭이 없습니다. 먼저 [열기]를 눌러 주세요."}
            idx = kw.get("page_index")
            if idx is None:
                page = pages[-1]
            else:
                idx = int(idx)
                if idx < 0 or idx >= len(pages):
                    return {"ok": False, "error": "선택한 탭을 찾지 못했습니다. 탭 목록을 새로고침해 주세요."}
                page = pages[idx]
            try:
                page.bring_to_front()
            except Exception:
                pass
            self._profile_cache = kw.get("profile") or {}
            report = fill_page(page, self._profile_cache, overwrite=bool(kw.get("overwrite")))
            self._watch_passes[page.url] = 0
            self._note(f"다시 채우기: {page.url[:80]} · {report['filled_count']}칸 채움")
            return {"ok": True, **report, "tabs": self._tab_list()}
        return {"ok": False, "error": f"알 수 없는 동작: {action}"}

    def _tab_list(self) -> list[dict]:
        out = []
        for i, p in enumerate(self._pages()):
            try:
                title = p.title()
            except Exception:
                title = ""
            out.append({"index": i, "title": (title or "")[:80], "url": p.url})
        return out

    def _watch_tick(self) -> None:
        """도우미로 연 사이트에서 새로 나타난 기본정보 칸을 조용히 채운다."""
        if not self.watch:
            return
        pages = self._pages()
        if not pages:
            return
        page = pages[-1]
        try:
            u = urllib.parse.urlparse(page.url)
        except Exception:
            return
        if u.scheme not in ("http", "https"):
            return
        origin = u.scheme + "://" + u.netloc
        if origin not in self._opened_origins:
            return
        passes = self._watch_passes.get(page.url, 0)
        if passes >= 3:
            return
        report = fill_page(page, self._profile_cache or {}, overwrite=False)
        if report["filled"]:
            self._watch_passes[page.url] = passes + 1
            names = ", ".join(x["label"] or x["key"] for x in report["filled"][:4])
            self._note(f"새로 나타난 칸 자동 채움: {names}")

    def _poll_shortcuts(self) -> None:
        """페이지 안에서 Alt+F 가 눌렸는지 확인해 기본정보를 다시 채운다."""
        for page in self._pages():
            try:
                u = urllib.parse.urlparse(page.url)
            except Exception:
                continue
            if u.scheme not in ("http", "https"):
                continue
            if self.shortcut:
                install_shortcut(page)
            if not take_fill_request(page):
                continue
            profile = self._profile_cache or {}
            if not (profile.get("name") or profile.get("phone")):
                self._note("Alt+F: 선택된 프로필에 기본정보가 없습니다.")
                return
            report = fill_page(page, profile, overwrite=False)
            self._note(f"Alt+F 기본정보 채움 · {report['filled_count']}칸")
            try:
                page.evaluate("(n) => window.__pmhNotify && window.__pmhNotify(n, 2200)",
                              f"기본정보 {report['filled_count']}칸 채움")
            except Exception:
                pass
            return
