#!/usr/bin/env python3
"""PC 반자동 응모 도우미 - 자체 테스트.

실행: python3 tests/selftest.py
- 노션 파싱/URL 추출/필터/정렬
- 폼 필드 매칭 (전화번호 1칸 vs 3칸 분할 포함)
- 실제 Chromium(설치된 경우)으로 입력 확인 — 제출/클릭이 일어나지 않는지 검증
- 웹 API 핸들러
- 비밀 파일/토큰 미포함, ZIP 내용 검증
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import browser_helper as bh          # noqa: E402
import notion_client as nc           # noqa: E402
import web_ui                        # noqa: E402

PROFILE = {
    "name": "홍길동",
    "phone": "010-1234-5678",
    "email": "hong@example.com",
    "birth": "1990-01-01",
    "age_group": "30대",
    "gender": "남성",
    "region": "서울특별시",
    "district": "강남구",
    "address": "",
    "job": "교사",
    "org": "테스트초등학교",
}


# ---------------------------------------------------------------------------
# 도우미 함수
# ---------------------------------------------------------------------------
def desc(mark, label="", name="", id="", placeholder="", type="text", tag="input",
         maxlength=None, value="", options=None, selected_index=None,
         index=0, parent_id=0, aria=""):
    return {
        "mark": mark, "tag": tag, "type": type, "name": name, "id": id,
        "placeholder": placeholder, "aria": aria, "title": "", "autocomplete": "",
        "maxlength": maxlength, "label": label, "value": value,
        "selectedIndex": selected_index, "options": options, "index": index,
        "parentId": parent_id, "required": False,
    }


def page_fixture(pid="p1", title="테스트 경품", mech="", deadline="2026-12-02",
                 checked=False, link=None):
    props = {
        "응모제목": {"type": "title", "title": [{"plain_text": title}]},
        "메커니즘": {"type": "rich_text", "rich_text": [{"plain_text": mech}]},
        "마감일": {"type": "date", "date": {"start": deadline} if deadline else None},
        "링크": {"type": "url", "url": link},
        "발견시각": {"type": "date", "date": {"start": "2026-11-30"}},
        "발견자": {"type": "select", "select": {"name": "엽"}},
        "메인.엽": {"type": "checkbox", "checkbox": checked},
        "서브.연": {"type": "checkbox", "checkbox": False},
    }
    return {"id": pid, "properties": props, "url": "https://www.notion.so/" + pid}


def planned(plans):
    return {p["key"]: p["value"] for p in plans}


# ---------------------------------------------------------------------------
# 1. 노션 파싱
# ---------------------------------------------------------------------------
class TestNotionParsing(unittest.TestCase):
    def test_basic_fields(self):
        row = nc.parse_row(page_fixture(mech="설명입니다", link="https://a.example/x"))
        self.assertEqual(row["title"], "테스트 경품")
        self.assertEqual(row["mechanism"], "설명입니다")
        self.assertEqual(row["deadline"], "2026-12-02")
        self.assertEqual(row["link"], "https://a.example/x")
        self.assertEqual(row["found_by"], "엽")

    def test_dday_labels(self):
        today = dt.date(2026, 11, 30)
        self.assertEqual(nc.dday_info("2026-11-30", today), (0, "D-DAY"))
        self.assertEqual(nc.dday_info("2026-12-03", today), (3, "D-3"))
        self.assertEqual(nc.dday_info("2026-11-29", today)[1], "D+1")
        self.assertEqual(nc.dday_info("2026-11-28", today)[1], "D+2")
        self.assertEqual(nc.dday_info(None)[1], "마감일 없음")

    def test_checked_map(self):
        row = nc.parse_row(page_fixture(checked=True))
        self.assertTrue(row["checked"]["메인.엽"])
        self.assertTrue(row["checked_self"])
        self.assertFalse(row["checked"]["서브.연"])

    def test_tags_ai_ban(self):
        row = nc.parse_row(page_fixture(
            title="설문 이벤트",
            mech="isurvey.panel.co.kr 에서 AI 대리응답 금지. 직접 참여."))
        self.assertIn("AI금지", row["tags"])

    def test_tags_survey_login_hold(self):
        row = nc.parse_row(page_fixture(
            title="만족도 조사",
            mech="네이버 로그인 후 네이버폼 설문. 본문 확인 못해 응모 보류."))
        for tag in ("설문", "로그인", "보류"):
            self.assertIn(tag, row["tags"])

    def test_summary_truncates(self):
        long = "가" * 300
        s = nc.summarize(long, limit=50)
        self.assertLessEqual(len(s), 51)
        self.assertTrue(s.endswith("…"))

    def test_sort_rows_none_last(self):
        rows = [{"deadline": None, "title": "B"},
                {"deadline": "2026-12-05", "title": "C"},
                {"deadline": "2026-12-01", "title": "A"}]
        self.assertEqual([r["title"] for r in nc.sort_rows(rows)], ["A", "C", "B"])

    def test_normalize_db_id(self):
        self.assertEqual(nc.normalize_db_id("https://www.notion.so/41827dbea66981b992cef0fd004ef7dd?v=1"),
                         "41827dbe-a669-81b9-92ce-f0fd004ef7dd")
        self.assertEqual(nc.normalize_db_id("41827DBE-A669-81B9-92CE-F0FD004EF7DD"),
                         "41827dbe-a669-81b9-92ce-f0fd004ef7dd")

    def test_query_payload_shape(self):
        p = nc.build_query_payload("메인.엽", 50)
        self.assertEqual(p["filter"], {"property": "메인.엽", "checkbox": {"equals": False}})
        self.assertEqual(p["sorts"], [{"property": "마감일", "direction": "ascending"}])
        self.assertEqual(p["page_size"], 50)

    def test_token_mask(self):
        masked = nc.mask_token("ntn_" + "abcdefghijklmnopqrstuvwxyz")
        self.assertNotIn("ghijkl", masked)
        self.assertIn("…", masked)


# ---------------------------------------------------------------------------
# 2. URL 추출
# ---------------------------------------------------------------------------
class TestUrlExtraction(unittest.TestCase):
    def test_extract_order_and_dedupe(self):
        text = "A https://a.example/1 B https://b.example/2 A https://a.example/1"
        self.assertEqual(nc.extract_urls(text), ["https://a.example/1", "https://b.example/2"])

    def test_trailing_punctuation_stripped(self):
        urls = nc.extract_urls("참여: https://form.naver.com/response/abc, 마감 12/2.")
        self.assertEqual(urls[0], "https://form.naver.com/response/abc")

    def test_prefer_naver_form_over_instagram(self):
        text = ("릴스 https://www.instagram.com/reel/AAA/ 그리고 설문 "
                "https://form.naver.com/response/BBB")
        self.assertEqual(nc.pick_best_url(text), "https://form.naver.com/response/BBB")

    def test_prefer_survey_homepage(self):
        text = "공지 https://survey.gg.go.kr/app/onvy/qestnnm.do?onvySn=548"
        self.assertTrue(nc.pick_best_url(text).startswith("https://survey.gg.go.kr"))

    def test_ignore_notion_and_images(self):
        text = "노션 https://www.notion.so/abc 이미지 https://x.example/a.png"
        self.assertIsNone(nc.pick_best_url(text))

    def test_fallback_to_link(self):
        self.assertEqual(nc.pick_best_url("설명만 있음", "https://cafe.naver.com/x/1"),
                         "https://cafe.naver.com/x/1")

    def test_no_url_at_all(self):
        self.assertIsNone(nc.pick_best_url("텍스트만"))

    def test_best_url_prefers_form_when_row_link_is_cafe(self):
        row = nc.parse_row(page_fixture(
            mech="설문 https://form.naver.com/response/ZZZ",
            link="https://cafe.naver.com/f-e/cafes/1/articles/2"))
        self.assertEqual(row["best_url"], "https://form.naver.com/response/ZZZ")


# ---------------------------------------------------------------------------
# 3. 노션 클라이언트 (가짜 HTTP)
# ---------------------------------------------------------------------------
class FakeResp:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, req, timeout=None):
        self.calls.append(req)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return FakeResp(item)


class TestNotionClient(unittest.TestCase):
    def test_query_pagination_and_payload(self):
        opener = FakeOpener([
            {"results": [page_fixture("p2", deadline="2026-12-05"),
                         page_fixture("p1", deadline="2026-12-01")],
             "has_more": True, "next_cursor": "c1"},
            {"results": [page_fixture("p3", deadline=None)],
             "has_more": False},
        ])
        c = nc.NotionClient("tok", "41827dbe-a669-81b9-92ce-f0fd004ef7dd", "메인.엽", opener=opener)
        rows = c.query_pending()
        self.assertEqual([r["id"] for r in rows], ["p1", "p2", "p3"])
        self.assertEqual(len(opener.calls), 2)
        payload = json.loads(opener.calls[0].data.decode())
        self.assertEqual(payload["filter"]["property"], "메인.엽")
        self.assertEqual(payload["filter"]["checkbox"], {"equals": False})
        payload2 = json.loads(opener.calls[1].data.decode())
        self.assertEqual(payload2["start_cursor"], "c1")
        self.assertEqual(opener.calls[0].get_header("Notion-version"), "2022-06-28")

    def test_set_checked_verifies(self):
        opener = FakeOpener([{"id": "p1", "properties": {"메인.엽": {"type": "checkbox", "checkbox": True}}}])
        c = nc.NotionClient("tok", opener=opener)
        self.assertTrue(c.set_checked("p1", "메인.엽", True))
        self.assertEqual(opener.calls[0].method, "PATCH")
        body = json.loads(opener.calls[0].data.decode())
        self.assertEqual(body["properties"]["메인.엽"]["checkbox"], True)

    def test_auth_error_message(self):
        err = urllib.error.HTTPError("u", 401, "no", {}, None)
        c = nc.NotionClient("bad", opener=FakeOpener([err]))
        with self.assertRaises(nc.NotionError) as ctx:
            c.get_db()
        self.assertIn("토큰", str(ctx.exception))

    def test_not_found_message(self):
        err = urllib.error.HTTPError("u", 404, "no", {}, None)
        c = nc.NotionClient("tok", opener=FakeOpener([err]))
        with self.assertRaises(nc.NotionError) as ctx:
            c.get_db()
        self.assertIn("연결", str(ctx.exception))

    def test_rate_limit_retry(self):
        err = urllib.error.HTTPError("u", 429, "slow", {"Retry-After": "0.1"}, None)
        opener = FakeOpener([err, {"results": [], "has_more": False}])
        c = nc.NotionClient("tok", opener=opener)
        old = nc.time.sleep
        nc.time.sleep = lambda s: None
        try:
            self.assertEqual(c.query_pending(), [])
        finally:
            nc.time.sleep = old
        self.assertEqual(len(opener.calls), 2)

    def test_verify_returns_columns(self):
        db = {"title": [{"plain_text": "경품 DB"}],
              "properties": {"메인.엽": {"type": "checkbox"},
                             "서브.연": {"type": "checkbox"},
                             "마감일": {"type": "date"}}}
        c = nc.NotionClient("tok", opener=FakeOpener([db]))
        info = c.verify()
        self.assertEqual(info["title"], "경품 DB")
        self.assertEqual(info["columns"], ["메인.엽", "서브.연"])


# ---------------------------------------------------------------------------
# 4. 폼 필드 매칭 (핵심)
# ---------------------------------------------------------------------------
class TestFieldMatching(unittest.TestCase):
    def test_single_phone_keeps_format(self):
        plans, _ = bh.plan_fills([desc("m1", label="휴대폰 번호")], PROFILE)
        self.assertEqual(planned(plans), {"phone": "010-1234-5678"})

    def test_single_phone_maxlength_11_uses_digits(self):
        plans, _ = bh.plan_fills([desc("m1", label="연락처", maxlength=11)], PROFILE)
        self.assertEqual(planned(plans), {"phone": "01012345678"})

    def test_split_phone_explicit_tel1_2_3(self):
        descs = [desc("a", label="휴대폰 번호", name="tel1", maxlength=3, index=0),
                 desc("b", label="휴대폰 번호", name="tel2", maxlength=4, index=1),
                 desc("c", label="휴대폰 번호", name="tel3", maxlength=4, index=2)]
        plans, _ = bh.plan_fills(descs, PROFILE)
        self.assertEqual(planned(plans), {"phone1": "010", "phone2": "1234", "phone3": "5678"})

    def test_split_phone_explicit_phone1_2_3_no_label(self):
        descs = [desc("a", name="phone1", maxlength=3, index=0),
                 desc("b", name="phone2", maxlength=4, index=1),
                 desc("c", name="phone3", maxlength=4, index=2)]
        plans, _ = bh.plan_fills(descs, PROFILE)
        self.assertEqual(planned(plans), {"phone1": "010", "phone2": "1234", "phone3": "5678"})

    def test_split_phone_structural_344(self):
        descs = [desc("a", maxlength=3, index=0, parent_id=7),
                 desc("b", maxlength=4, index=1, parent_id=7),
                 desc("c", maxlength=4, index=2, parent_id=7)]
        plans, _ = bh.plan_fills(descs, PROFILE)
        self.assertEqual(planned(plans), {"phone1": "010", "phone2": "1234", "phone3": "5678"})

    def test_split_phone_with_dash_between_still_adjacent(self):
        # "-" 글자는 입력 칸이 아니므로 index는 0,1,2로 이어진다
        descs = [desc("a", maxlength=3, index=0, parent_id=3),
                 desc("b", maxlength=4, index=1, parent_id=3),
                 desc("c", maxlength=4, index=2, parent_id=3)]
        self.assertEqual(sum(len(v) for v in planned(bh.plan_fills(descs, PROFILE)[0]).values()), 11)

    def test_birth_split_422_not_phone(self):
        descs = [desc("y", label="생년", maxlength=4, index=0, parent_id=5),
                 desc("m", label="월", maxlength=2, index=1, parent_id=5),
                 desc("d", label="일", maxlength=2, index=2, parent_id=5)]
        plans, _ = bh.plan_fills(descs, PROFILE)
        got = planned(plans)
        self.assertEqual(got, {"birth1": "1990", "birth2": "01", "birth3": "01"})
        self.assertFalse(any(k.startswith("phone") for k in got))

    def test_birth_single_date_input(self):
        plans, _ = bh.plan_fills([desc("m1", label="생년월일", type="date")], PROFILE)
        self.assertEqual(planned(plans), {"birth": "1990-01-01"})

    def test_birth_single_text_maxlength_8(self):
        plans, _ = bh.plan_fills([desc("m1", label="생년월일", maxlength=8)], PROFILE)
        self.assertEqual(planned(plans), {"birth": "19900101"})

    def test_email_not_address(self):
        plans, _ = bh.plan_fills([desc("m1", label="이메일 주소")], PROFILE)
        self.assertEqual(planned(plans), {"email": "hong@example.com"})

    def test_name_variants(self):
        for label in ("이름", "성명", "성함", "신청자 이름"):
            plans, _ = bh.plan_fills([desc("m1", label=label)], PROFILE)
            self.assertEqual(planned(plans).get("name"), "홍길동", label)

    def test_id_and_nickname_not_name(self):
        for label, name in (("아이디", "userId"), ("닉네임", "nickname")):
            plans, _ = bh.plan_fills([desc("m1", label=label, name=name)], PROFILE)
            self.assertEqual(plans, [], label)

    def test_skip_filled_unless_overwrite(self):
        d = [desc("m1", label="이름", value="기존값")]
        plans, skipped = bh.plan_fills(d, PROFILE, overwrite=False)
        self.assertEqual(plans, [])
        self.assertTrue(skipped)
        plans2, _ = bh.plan_fills(d, PROFILE, overwrite=True)
        self.assertEqual(planned(plans2), {"name": "홍길동"})

    def test_gender_select(self):
        d = [desc("g", label="성별", tag="select", type="select",
                  options=[{"value": "", "text": "선택"}, {"value": "M", "text": "남성"},
                           {"value": "F", "text": "여성"}], selected_index=0)]
        plans, _ = bh.plan_fills(d, PROFILE)
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["method"], "select")
        self.assertEqual(plans[0]["option_label"], "남성")

    def test_age_select(self):
        d = [desc("a", label="연령대", tag="select", type="select", selected_index=0,
                  options=[{"value": "", "text": "선택"}] +
                          [{"value": str(n), "text": f"{n}0대"} for n in range(1, 7)])]
        plans, _ = bh.plan_fills(d, PROFILE)
        self.assertEqual(plans[0]["option_label"], "30대")

    def test_phone_prefix_select(self):
        d = [desc("p", label="휴대폰", tag="select", type="select", selected_index=0,
                  options=[{"value": "", "text": "선택"}, {"value": "010", "text": "010"},
                           {"value": "011", "text": "011"}])]
        plans, _ = bh.plan_fills(d, PROFILE)
        self.assertEqual(plans[0]["option_label"], "010")

    def test_region_select_province(self):
        d = [desc("r", label="거주지역", tag="select", type="select", selected_index=0,
                  options=[{"value": "", "text": "선택"}, {"value": "서울", "text": "서울특별시"},
                           {"value": "경기", "text": "경기도"}])]
        plans, _ = bh.plan_fills(d, PROFILE)
        self.assertEqual(plans[0]["option_label"], "서울특별시")

    def test_address_combines_region(self):
        plans, _ = bh.plan_fills([desc("m1", label="주소")], PROFILE)
        self.assertEqual(planned(plans), {"address": "서울특별시 강남구"})

    def test_survey_opinion_not_filled(self):
        d = [desc("m1", label="이름", name="name", placeholder="의견을 적어 주세요")]
        self.assertEqual(bh.plan_fills(d, PROFILE)[0], [])

    def test_blocked_input_types(self):
        for t in ("checkbox", "radio", "submit", "button", "password", "file", "hidden"):
            d = [desc("m1", label="이름", type=t)]
            self.assertEqual(bh.plan_fills(d, PROFILE)[0], [], t)

    def test_unknown_field_ignored(self):
        for label in ("검색어", "쿠폰번호", "인증번호", "추천인"):
            self.assertEqual(bh.plan_fills([desc("m1", label=label, name="x")], PROFILE)[0], [], label)

    def test_plan_keys_are_safe(self):
        descs = [desc("1", label="이름"), desc("2", label="휴대폰 번호"),
                 desc("3", label="이메일"), desc("4", label="성별", tag="select", type="select",
                                                 options=[{"value": "남", "text": "남성"}])]
        plans, _ = bh.plan_fills(descs, PROFILE)
        self.assertTrue(plans)
        for p in plans:
            self.assertIn(p["key"], bh.SAFE_KEYS)
            self.assertIn(p["method"], ("fill", "select"))

    def test_assert_safe_plan_rejects_answer(self):
        with self.assertRaises(AssertionError):
            bh.assert_safe_plan([{"key": "설문답변", "method": "fill", "dtype": "text"}])
        with self.assertRaises(AssertionError):
            bh.assert_safe_plan([{"key": "name", "method": "click", "dtype": "text"}])

    def test_phone_groups(self):
        self.assertEqual(bh.phone_groups("010-1234-5678"), ["010", "1234", "5678"])
        self.assertEqual(bh.phone_groups("+82 10-1234-5678"), ["010", "1234", "5678"])
        self.assertEqual(bh.phone_groups("02-123-4567"), ["02", "123", "4567"])

    def test_masking(self):
        self.assertEqual(bh.mask_value("phone", "010-1234-5678"), "010-****-5678")
        self.assertNotIn("hong", bh.mask_value("email", "hong@example.com"))


class TestShortcutPolling(unittest.TestCase):
    def test_alt_f_polling_fills_profile(self):
        tmp = tempfile.TemporaryDirectory()
        s = bh.BrowserSession(Path(tmp.name) / "profile", watch=False)
        s._profile_cache = PROFILE

        class P:
            url = "https://example.com/form"

            def evaluate(self, expr, arg=None):
                return None

        s._pages = lambda: [P()]
        old_take, old_fill = bh.take_fill_request, bh.fill_page
        calls = []
        bh.take_fill_request = lambda page: True
        bh.fill_page = lambda page, profile, overwrite=False: (calls.append(profile) or
            {"filled_count": 3, "filled": [], "skipped": [], "errors": []})
        try:
            s._poll_shortcuts()
        finally:
            bh.take_fill_request, bh.fill_page = old_take, old_fill
        self.assertEqual(calls[0]["name"], "홍길동")
        self.assertTrue(any("Alt+F" in e["message"] for e in s.events))
        tmp.cleanup()

    def test_polling_without_profile_does_nothing(self):
        tmp = tempfile.TemporaryDirectory()
        s = bh.BrowserSession(Path(tmp.name) / "profile", watch=False)
        s._profile_cache = {}

        class P:
            url = "https://example.com/form"

            def evaluate(self, expr, arg=None):
                return None

        s._pages = lambda: [P()]
        old = bh.take_fill_request
        bh.take_fill_request = lambda page: True
        try:
            s._poll_shortcuts()
        finally:
            bh.take_fill_request = old
        self.assertTrue(any("기본정보가 없습니다" in e["message"] for e in s.events))
        tmp.cleanup()


# ---------------------------------------------------------------------------
# 5. 안전 경계 정적 검사
# ---------------------------------------------------------------------------
class TestSafetyStatic(unittest.TestCase):
    def test_no_click_or_press_in_fill_logic(self):
        src = (ROOT / "browser_helper.py").read_text(encoding="utf-8")
        py_part = src.split("JS_SHORTCUT = ", 1)[0]
        for bad in (".click(", ".press(", ".type(", "keyboard.", "requestSubmit", "dispatchEvent"):
            self.assertNotIn(bad, py_part, bad)

    def test_shortcut_requires_trusted_user_key(self):
        js = bh.JS_SHORTCUT
        self.assertIn("e.isTrusted === false", js)
        self.assertIn("isTyping", js)
        self.assertIn("SUBMIT_WORDS", js)
        self.assertNotIn("window.__pmhPick", js)
        self.assertNotIn("window.__pmhCheckConsents", js)
        self.assertIn("3px solid", js)
        self.assertIn("data-pmh-badge", js)
        self.assertIn("ArrowDown", js)
        self.assertIn("ArrowUp", js)
        self.assertIn("e.altKey", js)
        self.assertIn("k === 'f'", js)
        self.assertIn("k === 'a'", js)
        self.assertIn("CONSENT_WORDS", js)

    def test_submit_and_radio_are_blocked_for_filling(self):
        for t in ("submit", "radio", "checkbox", "password"):
            self.assertIn(t, bh.BLOCKED_TYPES)

    def test_only_allowed_fill_methods(self):
        src = (ROOT / "browser_helper.py").read_text(encoding="utf-8")
        self.assertNotIn('"method": "click"', src)
        self.assertIn('loc.fill(', src)
        self.assertIn('loc.select_option(', src)

    def test_js_collect_never_sets_values(self):
        js = bh.JS_COLLECT
        self.assertNotIn(".value =" , js)
        self.assertNotIn(".click()", js)
        self.assertNotIn(".submit()", js)

    def test_ui_has_control_shortcuts_and_banner(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("cheatsheet", html)
        self.assertIn("Alt", html)
        self.assertIn("Enter", html)
        self.assertIn("k === \"r\"", html)
        self.assertIn("프로필", html)
        self.assertIn("완료 포함", html)


# ---------------------------------------------------------------------------
# 6. 실제 브라우저 (Chromium)
# ---------------------------------------------------------------------------
BROWSER_HTML = """
<!doctype html><meta charset="utf-8">
<form id="f" onsubmit="window.__submitted = true; return false;">
  <label for="nm">이름</label><input id="nm" name="name">
  <label for="em">이메일</label><input id="em" name="email" type="email">
  <label for="t1">휴대폰 번호</label>
  <input id="t1" name="tel1" maxlength="3"> -
  <input id="t2" name="tel2" maxlength="4"> -
  <input id="t3" name="tel3" maxlength="4">
  <label>성별
    <select id="gd" name="gender">
      <option value="">선택</option><option value="M">남성</option><option value="F">여성</option>
    </select>
  </label>
  <label for="op">하고 싶은 말</label><textarea id="op" name="opinion"></textarea>
  <label><input type="checkbox" id="cb" name="agree"> 개인정보 동의</label>
  <label><input type="radio" name="sat" value="5"> 매우 만족</label>
  <button type="submit" id="go">제출</button>
</form>
<div id="step2"></div>
<iframe id="fr" srcdoc="&lt;label for='i1'&gt;이메일&lt;/label&gt;&lt;input id='i1' name='email_iframe'&gt;"></iframe>
"""

SHORTCUT_HTML = """
<!doctype html><meta charset="utf-8">
<form id="f" onsubmit="window.__submitted = true; return false;">
  <div id="q1"><p>1. 성별</p>
    <label><input type="radio" name="g" value="m" id="g_m"> 남성</label>
    <label><input type="radio" name="g" value="f" id="g_f"> 여성</label>
    <label><input type="radio" name="g" value="n" id="g_n"> 기타</label>
  </div>
  <div id="q2"><p>2. 관심 분야 (복수 선택)</p>
    <label><input type="checkbox" id="i1"> 뉴스</label>
    <label><input type="checkbox" id="i2"> 스포츠</label>
  </div>
  <div id="q3"><p>3. 개인정보</p>
    <label><input type="checkbox" id="consent"> 개인정보 수집·이용에 동의합니다</label>
    <label><input type="checkbox" id="marketing"> 마케팅 정보 수신 동의</label>
  </div>
  <div id="q4"><p>4. 안내</p>
    <label><input type="checkbox" id="fake"> 제출 확인</label>
  </div>
  <input id="memo" type="text" placeholder="메모">
  <button type="submit" id="go">제출</button>
</form>
"""


def _playwright_available():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
        return True
    except Exception:
        return False


class TestRealBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not _playwright_available():
            raise unittest.SkipTest("playwright 미설치")
        from playwright.sync_api import sync_playwright
        cls._pw = sync_playwright().start()
        try:
            cls._browser = cls._pw.chromium.launch(headless=True)
        except Exception as e:  # pragma: no cover
            cls._pw.stop()
            raise unittest.SkipTest(f"Chromium 실행 불가: {e}")

    @classmethod
    def tearDownClass(cls):
        try:
            cls._browser.close()
            cls._pw.stop()
        except Exception:
            pass

    def setUp(self):
        self.page = self._browser.new_page()
        self.page.set_content(BROWSER_HTML)
        self.page.evaluate("window.__clicked = false; document.getElementById('go').addEventListener('click', () => window.__clicked = true);")

    def tearDown(self):
        self.page.close()

    def test_fill_basic_and_split_phone(self):
        rep = bh.fill_page(self.page, PROFILE)
        self.assertTrue(rep["ok"])
        self.assertGreaterEqual(rep["filled_count"], 5)
        self.assertEqual(self.page.input_value("#nm"), "홍길동")
        self.assertEqual(self.page.input_value("#em"), "hong@example.com")
        self.assertEqual(self.page.input_value("#t1"), "010")
        self.assertEqual(self.page.input_value("#t2"), "1234")
        self.assertEqual(self.page.input_value("#t3"), "5678")
        self.assertEqual(self.page.input_value("#gd"), "M")
        self.assertEqual(self.page.input_value("#op"), "")
        self.assertFalse(self.page.is_checked("#cb"))
        self.assertFalse(self.page.evaluate("window.__submitted"))
        self.assertFalse(self.page.evaluate("window.__clicked"))

    def test_iframe_filled(self):
        bh.fill_page(self.page, PROFILE)
        frame = self.page.frame_locator("#fr")
        self.assertEqual(frame.locator("#i1").input_value(), "hong@example.com")

    def test_refill_after_next_step(self):
        bh.fill_page(self.page, PROFILE)
        self.page.evaluate("""
          document.getElementById('step2').innerHTML =
            '<label for="p2">전화번호</label><input id="p2" name="phone_final">';
        """)
        rep = bh.fill_page(self.page, PROFILE)
        self.assertEqual(self.page.input_value("#p2"), "010-1234-5678")
        self.assertGreaterEqual(rep["filled_count"], 1)
        self.assertFalse(self.page.evaluate("window.__submitted"))

    def test_existing_value_untouched(self):
        self.page.fill("#nm", "내가쓴이름")
        bh.fill_page(self.page, PROFILE, overwrite=False)
        self.assertEqual(self.page.input_value("#nm"), "내가쓴이름")
        bh.fill_page(self.page, PROFILE, overwrite=True)
        self.assertEqual(self.page.input_value("#nm"), "홍길동")

    # ---- 키보드 접근성 보조 ----
    def load_shortcut(self):
        self.page.set_content(SHORTCUT_HTML)
        bh.install_shortcut(self.page)
        self.page.evaluate("""
          window.__clicked = false;
          document.getElementById('go').addEventListener('click', () => window.__clicked = true);
        """)

    def test_shortcut_number_select_and_next_question(self):
        self.load_shortcut()
        self.assertEqual(self.page.evaluate("document.querySelector('#q1').style.outline"), "3px solid rgb(37, 99, 235)")
        self.page.keyboard.press("2")
        self.assertTrue(self.page.is_checked("#g_f"))
        self.assertFalse(self.page.is_checked("#g_m"))
        self.assertIn("3px", self.page.evaluate("document.querySelector('#q2').style.outline"))
        self.assertEqual(self.page.evaluate("document.querySelectorAll('[data-pmh-badge]').length"), 2)
        self.assertEqual(self.page.evaluate("document.querySelector('[data-pmh-badge]').textContent"), "[1]")
        self.assertFalse(self.page.evaluate("window.__submitted"))
        self.assertFalse(self.page.evaluate("window.__clicked"))

    def test_shortcut_arrow_moves_highlight(self):
        self.load_shortcut()
        self.page.keyboard.press("ArrowDown")
        self.assertIn("3px", self.page.evaluate("document.querySelector('#q2').style.outline"))
        self.page.keyboard.press("ArrowDown")
        self.assertIn("3px", self.page.evaluate("document.querySelector('#q3').style.outline"))
        self.page.keyboard.press("ArrowUp")
        self.assertIn("3px", self.page.evaluate("document.querySelector('#q2').style.outline"))

    def test_shortcut_disabled_while_typing(self):
        self.load_shortcut()
        self.page.focus("#memo")
        self.page.keyboard.press("1")
        self.assertFalse(self.page.is_checked("#g_m"))
        self.assertEqual(self.page.input_value("#memo"), "1")
        self.assertEqual(self.page.evaluate("document.querySelector('#q1').style.outline"), "")
        self.page.evaluate("document.getElementById('memo').blur()")
        self.page.wait_for_timeout(150)
        self.page.keyboard.press("1")
        self.assertTrue(self.page.is_checked("#g_m"))

    def test_shortcut_alt_a_checks_only_consent(self):
        self.load_shortcut()
        self.page.focus("#memo")
        self.page.keyboard.press("Alt+a")
        self.assertTrue(self.page.is_checked("#consent"))
        self.assertFalse(self.page.is_checked("#marketing"))
        self.assertFalse(self.page.is_checked("#i1"))
        self.assertFalse(self.page.is_checked("#g_m"))
        self.assertEqual(self.page.input_value("#memo"), "")
        self.assertFalse(self.page.evaluate("window.__submitted"))

    def test_shortcut_alt_f_requests_refill(self):
        self.load_shortcut()
        self.page.focus("#memo")
        self.page.keyboard.press("Alt+f")
        self.assertTrue(self.page.evaluate("window.__pmhFillReq > 0"))
        self.assertTrue(bh.take_fill_request(self.page))
        self.assertFalse(bh.take_fill_request(self.page))

    def test_shortcut_synthetic_event_ignored(self):
        self.load_shortcut()
        self.page.evaluate("document.dispatchEvent(new KeyboardEvent('keydown', {key: '1', bubbles: true}))")
        self.assertFalse(self.page.is_checked("#g_m"))
        self.assertFalse(self.page.is_checked("#g_f"))

    def test_shortcut_off_and_on_toggle(self):
        self.load_shortcut()
        self.page.evaluate("window.__pmhSetShortcut(false)")
        self.page.keyboard.press("1")
        self.assertFalse(self.page.is_checked("#g_m"))
        self.assertEqual(self.page.evaluate("document.querySelector('#q1').style.outline"), "")
        self.assertIn("OFF", self.page.evaluate("document.querySelector('[data-pmh-pill]').textContent"))
        self.page.evaluate("window.__pmhSetShortcut(true)")
        self.page.keyboard.press("2")
        self.assertTrue(self.page.is_checked("#g_f"))

    def test_shortcut_checkbox_multi_and_never_submits(self):
        self.load_shortcut()
        self.page.keyboard.press("1")   # q1 선택 후 q2로 이동
        self.page.keyboard.press("1")   # q2 첫 보기
        self.assertTrue(self.page.is_checked("#i1"))
        self.assertIn("3px", self.page.evaluate("document.querySelector('#q2').style.outline"))
        self.page.keyboard.press("2")
        self.assertTrue(self.page.is_checked("#i2"))
        self.assertFalse(self.page.evaluate("window.__submitted"))
        self.assertFalse(self.page.evaluate("window.__clicked"))

    def test_shortcut_never_touches_submit_like_option(self):
        self.load_shortcut()
        for key in ("1", "2", "3", "4", "5"):
            self.page.keyboard.press(key)
        self.assertFalse(self.page.is_checked("#fake"))
        self.assertFalse(self.page.evaluate("window.__submitted"))
        self.assertFalse(self.page.evaluate("window.__clicked"))


# ---------------------------------------------------------------------------
# 7. 웹 API
# ---------------------------------------------------------------------------
class FakeNotion:
    def __init__(self, secret=None):
        self.column = (secret or {}).get("column") or "메인.엽"
        self.checked = []
        self.queries = 0

    def verify(self):
        return {"title": "가짜 경품 DB", "columns": ["메인.엽", "서브.연"], "column": self.column}

    def checkbox_columns(self):
        return ["메인.엽", "서브.연", "서브.택"]

    def db_title(self):
        return "가짜 경품 DB"

    def query_pending(self, column=None):
        self.queries += 1
        self.last_column = column or self.column
        return [nc.parse_row(page_fixture("p1", title="설문 A", mech="네이버폼 설문",
                                          deadline="2026-12-01",
                                          link="https://form.naver.com/response/TEST")),
                nc.parse_row(page_fixture("p2", title="댓글 B", mech="인스타 댓글",
                                          deadline="2026-12-09",
                                          link="https://www.instagram.com/p/TEST"))]

    def query_all(self, column=None):
        self.last_column = column or self.column
        return [nc.parse_row(page_fixture("p3", title="완료 C", mech="설문 완료",
                                          deadline="2026-12-05", checked=True,
                                          link="https://form.naver.com/response/DONE"))] + self.query_pending(column)

    def set_checked(self, page_id, column=None, value=True):
        self.checked.append((page_id, column, value))
        return bool(value)


class _AliveThread:
    def is_alive(self):
        return True


class FakeBrowser:
    def __init__(self):
        self.events = []
        self.watch = True
        self.shortcut = True
        self._thread = _AliveThread()
        self.calls = []

    def open_and_fill(self, url, profile, overwrite=False):
        self.calls.append(("open", url, overwrite))
        return {"ok": True, "url": url, "title": "가짜 페이지",
                "filled": [{"key": "name", "label": "이름", "method": "fill", "value": "홍길동"}],
                "skipped": [], "filled_count": 1, "skipped_count": 0, "errors": [],
                "tabs": [{"index": 0, "title": "가짜 페이지", "url": url}]}

    def fill_active(self, profile, overwrite=False, page_index=None):
        self.calls.append(("fill", page_index, overwrite))
        return {"ok": True, "url": "https://form.naver.com/x",
                "filled": [{"key": "phone", "label": "휴대폰", "method": "fill", "value": "010-****-5678"}],
                "skipped": [], "filled_count": 1, "skipped_count": 0, "errors": []}

    def status(self):
        return {"ok": True, "running": True, "tabs": [], "watch": self.watch, "events": []}

    def submit(self, action, timeout=10, **kw):
        if action == "watch":
            self.watch = bool(kw.get("enabled"))
        return {"ok": True, "watch": self.watch}

    def close(self):
        self._thread = None
        return {"ok": True}


class TestWebApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = web_ui.App(base_dir=Path(cls.tmp.name),
                             notion_factory=lambda secret: FakeNotion(secret),
                             browser_factory=FakeBrowser)
        # 가짜 노션을 쓰더라도 비밀 파일 저장은 실제 파일로 일어난다
        cls.httpd = web_ui.make_server(cls.app, "127.0.0.1", 0)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        b = cls.app.browser(create=False)
        if b is not None:
            b.close()
        cls.tmp.cleanup()

    def call(self, path, method="GET", body=None, token=True, extra_headers=None):
        headers = {"X-PMH-Token": self.app.token} if token else {}
        headers.update(extra_headers or {})
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                raw = r.read()
                ctype = r.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            raw = e.read()
            ctype = e.headers.get("Content-Type", "")
            return e.code, (json.loads(raw) if "json" in ctype else raw.decode())
        return 200, (json.loads(raw) if "json" in ctype else raw.decode())

    def test_01_index_has_token(self):
        code, html = self.call("/", token=False)
        self.assertEqual(code, 200)
        self.assertIn(self.app.token, html)
        self.assertIn("PC 반자동 응모 도우미", html)
        self.assertNotIn("__PMH_TOKEN__", html)

    def test_02_state_requires_token(self):
        code, data = self.call("/api/state", token=False)
        self.assertEqual(code, 403)
        code, data = self.call("/api/state")
        self.assertEqual(code, 200)
        self.assertFalse(data["notion"]["saved"])

    def test_03_host_check(self):
        code, _ = self.call("/api/state", extra_headers={"Host": "evil.example"})
        self.assertEqual(code, 403)

    def test_04_save_notion(self):
        code, data = self.call("/api/notion", "POST",
                               {"token": "dummy-token-value", "column": "메인.엽"})
        self.assertEqual(code, 200)
        self.assertEqual(data["db_title"], "가짜 경품 DB")
        self.assertIn("메인.엽", data["columns"])
        secret_file = Path(self.tmp.name) / "notion_secret.json"
        self.assertTrue(secret_file.exists())
        saved = json.loads(secret_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["token"], "dummy-token-value")
        code, data = self.call("/api/state")
        self.assertTrue(data["notion"]["saved"])

    def test_05_profile_roundtrip(self):
        code, data = self.call("/api/profile", "POST", PROFILE)
        self.assertEqual(code, 200)
        self.assertEqual(data["profile"]["name"], "홍길동")
        code, data = self.call("/api/profile")
        self.assertEqual(data["profile"]["phone"], "010-1234-5678")

    def test_06_profile_validation(self):
        code, data = self.call("/api/profile", "POST", {"name": "홍길동", "phone": "123"})
        self.assertEqual(code, 400)
        code, data = self.call("/api/profile", "POST", {"name": "홍길동", "email": "bad"})
        self.assertEqual(code, 400)

    def test_07_rows(self):
        code, data = self.call("/api/rows?refresh=1")
        self.assertEqual(code, 200)
        self.assertEqual(len(data["rows"]), 2)
        self.assertEqual(data["rows"][0]["id"], "p1")
        self.assertEqual(data["column"], "메인.엽")
        code, data2 = self.call("/api/rows")
        self.assertTrue(data2["cached"])

    def test_08_open_and_refill(self):
        code, data = self.call("/api/open", "POST", {"page_id": "p1"})
        self.assertEqual(code, 200)
        self.assertEqual(data["filled_count"], 1)
        self.assertTrue(data["url"].startswith("http"))
        browser = self.app.browser(create=False)
        self.assertEqual(browser.calls[0][0], "open")
        code, data = self.call("/api/refill", "POST", {"page_index": 0, "overwrite": False})
        self.assertEqual(code, 200)
        self.assertEqual(data["filled_count"], 1)
        self.assertEqual(browser.calls[-1][0], "fill")

    def test_09_done_check(self):
        code, data = self.call("/api/done", "POST", {"page_id": "p1", "value": True})
        self.assertEqual(code, 200)
        self.assertTrue(data["checked"])
        fake = self.app.browser(create=False)
        self.assertIsNotNone(fake)
        notion = self.app.notion()
        self.assertIn(("p1", "메인.엽", True), notion.checked)

    def test_10_watch_toggle(self):
        code, data = self.call("/api/watch", "POST", {"enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(data["watch"])
        code, data = self.call("/api/watch", "POST", {"enabled": True})
        self.assertTrue(data["watch"])

    def test_11_bad_json(self):
        headers = {"X-PMH-Token": self.app.token, "Content-Type": "application/json"}
        req = urllib.request.Request(self.base + "/api/profile", data=b"{not json",
                                     method="POST", headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(ctx.exception.code, 400)

    def test_12_unknown_route(self):
        code, _ = self.call("/api/nope")
        self.assertEqual(code, 404)

    def test_13_profiles_multi_and_column(self):
        profiles = [
            {"id": "a", "label": "메인.엽", "notion_column": "메인.엽",
             "name": "홍길동", "phone": "010-1234-5678", "email": "hong@example.com"},
            {"id": "b", "label": "서브.택", "notion_column": "서브.택",
             "name": "김철수", "phone": "010-2222-3333", "email": "kim@example.com"},
        ]
        code, d = self.call("/api/profiles", "POST", {"active": "a", "profiles": profiles})
        self.assertEqual(code, 200)
        self.assertEqual(len(d["profiles"]), 2)
        code, d = self.call("/api/profiles/active", "POST", {"id": "b"})
        self.assertEqual(code, 200)
        self.assertEqual(d["active"], "b")
        code, st = self.call("/api/state")
        self.assertEqual(st["notion"]["column"], "서브.택")
        self.assertEqual(st["profile"]["label"], "서브.택")
        code, rows = self.call("/api/rows?refresh=1")
        self.assertEqual(code, 200)
        self.assertEqual(rows["column"], "서브.택")
        self.assertEqual(self.app.notion().last_column, "서브.택")

    def test_14_rows_include_completed(self):
        code, d = self.call("/api/rows?refresh=1&completed=1")
        self.assertEqual(code, 200)
        self.assertTrue(d["include_completed"])
        self.assertTrue(any(r["checked_self"] for r in d["rows"]))
        self.assertTrue(any(r["id"] == "p3" for r in d["rows"]))

    def test_15_shortcut_toggle(self):
        code, d = self.call("/api/shortcut", "POST", {"enabled": False})
        self.assertEqual(code, 200)
        self.assertFalse(d["shortcut"])
        code, st = self.call("/api/state")
        self.assertFalse(st["browser"]["shortcut"])
        code, d = self.call("/api/shortcut", "POST", {"enabled": True})
        self.assertTrue(d["shortcut"])

    def test_16_profile_switch_back(self):
        code, d = self.call("/api/profiles/active", "POST", {"id": "a"})
        self.assertEqual(code, 200)
        self.assertEqual(d["active"], "a")
        code, st = self.call("/api/state")
        self.assertEqual(st["notion"]["column"], "메인.엽")


# ---------------------------------------------------------------------------
# 8. 비밀 파일 / ZIP
# ---------------------------------------------------------------------------
class TestSecretsAndZip(unittest.TestCase):
    def _repo_files(self):
        skip = {".venv", "browser_profile", "__pycache__", ".git", "logs"}
        for dirpath, dirnames, filenames in os.walk(ROOT):
            dirnames[:] = [d for d in dirnames if d not in skip]
            for name in filenames:
                p = Path(dirpath) / name
                if p.suffix in (".pyc", ".zip"):
                    continue
                yield p

    def test_no_token_like_string(self):
        token_re = re.compile("ntn" + "_" + r"[A-Za-z0-9]{20,}")
        hits = []
        for p in self._repo_files():
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if token_re.search(text):
                hits.append(p.name)
        self.assertEqual(hits, [])

    def test_no_real_personal_data(self):
        markers = ["이신" + "엽", "sim" + "2339", "010" + "2489" + "2339", "2489" + "2339"]
        hits = []
        for p in self._repo_files():
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            check_text = text.replace("github.com/sim" + "2339-alt/prize-manual-helper", "") if p.name in ("update.bat", "updater.py") else text
            for m in markers:
                if m in check_text:
                    hits.append((p.name, m))
        self.assertEqual(hits, [])

    def test_gitignore_covers_secrets(self):
        text = (ROOT / ".gitignore").read_text(encoding="utf-8")
        for name in ("notion_secret.json", "profile.json", "profiles.json", "browser_profile/"):
            self.assertIn(name, text)

    def test_examples_exist_and_real_files_absent(self):
        self.assertTrue((ROOT / "notion_secret.example.json").exists())
        self.assertTrue((ROOT / "profile.example.json").exists())
        self.assertTrue((ROOT / "profiles.example.json").exists())
        self.assertFalse((ROOT / "notion_secret.json").exists())
        self.assertFalse((ROOT / "profile.json").exists())
        self.assertFalse((ROOT / "profiles.json").exists())

    def test_required_files_exist(self):
        for name in ("run.bat", "run.sh", "requirements.txt", "notion_client.py",
                     "browser_helper.py", "web_ui.py", "static/index.html",
                     "README.md", "tests/selftest.py", "make_zip.py",
                     "profiles.example.json"):
            self.assertTrue((ROOT / name).exists(), name)

    def test_zip_is_clean(self):
        zpath = ROOT.parent / "downloads" / "prize-manual-helper.zip"
        if not zpath.exists():
            self.skipTest("ZIP 아직 생성 전")
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            for banned in ("notion_secret.json", "profile.json", "profiles.json",
                           "browser_profile/", ".venv/"):
                self.assertFalse(any(n.endswith(banned) or banned in n for n in names), banned)
            self.assertTrue(any(n.endswith("run.bat") for n in names))
            self.assertTrue(any(n.endswith("web_ui.py") for n in names))
            token_re = re.compile("ntn" + "_" + r"[A-Za-z0-9]{20,}")
            for n in names:
                if n.endswith((".py", ".md", ".html", ".json", ".txt", ".bat", ".sh")):
                    text = z.read(n).decode("utf-8", "ignore")
                    self.assertIsNone(token_re.search(text), n)


# ---------------------------------------------------------------------------
def main():
    loader = unittest.TestLoader()
    suite = loader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    total = result.testsRun
    bad = len(result.failures) + len(result.errors)
    skipped = len(result.skipped)
    print()
    print(f"결과: 통과 {total - bad - skipped} / 전체 {total} (실패 {bad}, 건너뜀 {skipped})")
    sys.exit(0 if bad == 0 else 1)


if __name__ == "__main__":
    main()
