"""모닝 브리핑 페이지 회귀 테스트.

실행: .venv-test/bin/python -m pytest tests -q
(Supabase는 stub으로 대체하므로 네트워크·자격증명 없이 돈다.)
"""

import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import app.briefing as briefing_mod  # noqa: E402
import app.supabase_db as supabase_db  # noqa: E402
from app.main import app  # noqa: E402

BRIEFING_DATE = "2026-11-20"
DATA_FILE = ROOT / "data" / "briefings" / f"{BRIEFING_DATE}.json"

client = TestClient(app)


@pytest.fixture(autouse=True)
def stub_supabase(monkeypatch):
    """홈/아카이브/API 라우트가 외부 Supabase를 호출하지 않도록 대체한다."""
    monkeypatch.setattr(supabase_db, "get_articles_by_date", lambda target_date: [])
    monkeypatch.setattr(supabase_db, "get_available_dates", lambda limit=30: [])
    monkeypatch.setattr(
        supabase_db,
        "get_stats",
        lambda: {"total_articles": 0, "summarized": 0, "unsummarized": 0, "sources": []},
    )


# ── 기존 화면이 깨지지 않았는지 ──

def test_home_page_ok():
    res = client.get("/")
    assert res.status_code == 200
    assert "AI 뉴스레터" in res.text


def test_news_archive_ok():
    res = client.get("/news")
    assert res.status_code == 200
    assert "뉴스 아카이브" in res.text


def test_api_articles_ok():
    res = client.get("/api/articles")
    assert res.status_code == 200
    body = res.json()
    assert body["date"] and "articles" in body and isinstance(body["total"], int)


def test_health_ok():
    assert client.get("/health").json()["status"] == "ok"


# ── /briefing ──

def _expect_page_shows(html, key):
    """해당 키의 브리핑 화면(히어로 제목)이 렌더링됐는지 확인한다."""
    view = briefing_mod.load_briefing(key)
    assert view is not None
    assert f'{view["date_label"]} 피클’s {view["edition_label"]} 브리핑' in html


def test_briefing_default_page_renders():
    res = client.get("/briefing")
    assert res.status_code == 200
    assert "/briefing" in res.text
    # 기본값은 가장 최신 브리핑(모닝/이브닝 무관)
    latest = briefing_mod.latest_date()
    assert latest
    _expect_page_shows(res.text, latest)


def test_briefing_title_and_nav_use_pickle_brand():
    """화면 제목(<title>·히어로)과 상단 메뉴가 '피클’s 모닝 브리핑'으로 표시된다."""
    html = client.get(f"/briefing?date={BRIEFING_DATE}").text
    assert "2026년 11월 20일 (금) 피클’s 모닝 브리핑" in html
    assert 'class="hero-title" id="briefingTitle"' in html
    assert ">피클’s 모닝 브리핑</a>" in html
    assert "피클’s 모닝 브리핑 · 매일 오전 10시" in html
    assert ">모닝 브리핑</a>" not in html


def test_briefing_explicit_date_renders():
    res = client.get(f"/briefing?date={BRIEFING_DATE}")
    assert res.status_code == 200
    assert "2026년 11월 20일 (금)" in res.text
    assert "<title>2026년 11월 20일 (금) 피클’s 모닝 브리핑 — AI 뉴스레터</title>" in res.text


def test_briefing_unknown_date_falls_back_to_latest():
    res = client.get("/briefing?date=2020-01-01")
    assert res.status_code == 200
    latest = briefing_mod.latest_date()
    assert latest
    _expect_page_shows(res.text, latest)


def test_briefing_invalid_date_does_not_crash():
    res = client.get("/briefing?date=not-a-date")
    assert res.status_code == 200


def test_briefing_shows_four_sections():
    res = client.get(f"/briefing?date={BRIEFING_DATE}")
    for title in ("AI·주식", "국내 부동산", "삼프로TV·경제방송", "링크드인 AI 피드"):
        assert title in res.text


def test_briefing_cards_have_scrap_button_and_original_link():
    res = client.get(f"/briefing?date={BRIEFING_DATE}")
    html = res.text
    assert 'class="news-card briefing-card' in html
    assert 'class="scrap-btn"' in html
    assert "fetch('/api/scrap'" in html
    assert "원문 보기" in html


def test_nav_has_briefing_link_on_home():
    html = client.get("/").text
    assert 'href="/briefing"' in html


def test_briefing_data_file_is_valid():
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    assert data["date"] == BRIEFING_DATE
    keys = [s["key"] for s in data["sections"]]
    # 기본 4섹션은 고정 순서, 그 뒤 추가 섹션(예: jobs 채용 공고)은 허용
    assert keys[:4] == ["ai_stock", "realestate", "broadcast", "linkedin"]

    counts = {s["key"]: len(s["items"]) for s in data["sections"]}
    assert all(count > 0 for count in counts.values())

    for section in data["sections"]:
        for item in section["items"]:
            assert item["title"].strip()
            assert item["url"].startswith("https://")
            assert item["source_name"].strip()
            assert item["summary"].strip()


def test_briefing_loader_normalizes_view():
    view = briefing_mod.load_briefing(BRIEFING_DATE)
    assert view is not None
    assert view["date_label"] == "2026년 11월 20일 (금)"
    assert view["total"] > 0
    assert view["section_count"] >= 4
    first = view["sections"][0]["cards"][0]
    assert first["time_label"]
    briefing_mod.available_dates()
    # 최신 브리핑이 요청 날짜 이후로 넘어가지 않는지
    assert briefing_mod.available_dates()[0] >= BRIEFING_DATE


def test_briefing_latest_date_is_returned():
    assert briefing_mod.latest_date() == briefing_mod.available_dates()[0]


def test_briefing_empty_state_without_data(monkeypatch, tmp_path):
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    res = client.get("/briefing")
    assert res.status_code == 200
    assert "아직 피클’s 모닝 브리핑이 없습니다" in res.text


# ── 스크랩 연동 ──

def test_scrap_endpoint_accepts_briefing_item(monkeypatch):
    calls = {}

    def fake_enqueue(url, title, source_name, content=None):
        calls["url"] = url
        calls["title"] = title
        calls["source_name"] = source_name
        return 42

    monkeypatch.setattr(supabase_db, "mark_article_scrapped", lambda url: False)
    monkeypatch.setattr(supabase_db, "enqueue_scrap", fake_enqueue)
    monkeypatch.setattr(supabase_db, "get_article_full_text", lambda url: None)

    payload = {
        "title": "Darwin, 수학·과학 추론 오픈 모델 세계 1위",
        "url": "https://www.linkedin.com/feed/update/urn:li:groupPost:30900014-7529367880153628673/",
        "source_name": "LinkedIn",
    }
    res = client.post("/api/scrap", json=payload)
    assert res.status_code == 200
    assert res.json()["queued"] is True
    assert calls == payload


def test_scrap_endpoint_rejects_bad_url(monkeypatch):
    monkeypatch.setattr(supabase_db, "mark_article_scrapped", lambda url: False)
    monkeypatch.setattr(supabase_db, "enqueue_scrap", lambda url, title, source, content=None: 1)
    res = client.post("/api/scrap", json={"title": "x", "url": "not-a-url", "source_name": "y"})
    assert res.status_code == 400


# ── obsidian_agent 본문 추출 실패 폴백 ──

def test_obsidian_agent_fallback_note():
    sys.path.insert(0, str(ROOT))
    import obsidian_agent  # noqa: E402

    body = obsidian_agent._fallback_body(
        "테스트 제목", "https://example.com/a", "LinkedIn"
    )
    assert "본문 자동 추출 실패" in body
    assert "https://example.com/a" in body
    assert "LinkedIn" in body


def test_obsidian_scrap_writes_fallback_note_for_login_wall(monkeypatch, tmp_path):
    """본문 추출 실패(링크드인 로그인 벽)에도 에러 없이 기본 노트를 남긴다."""
    sys.path.insert(0, str(ROOT))
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "OBSIDIAN_BASE_DIR", tmp_path)
    monkeypatch.setattr(obsidian_agent.trafilatura, "fetch_url", lambda url: None)
    monkeypatch.setattr(obsidian_agent, "_summarize_article", lambda *a, **k: None)

    flask_client = obsidian_agent.app.test_client()
    res = flask_client.post(
        "/scrap",
        json={
            "title": "Darwin 오픈 모델 1위",
            "url": "https://www.linkedin.com/feed/update/urn:li:activity:1/",
            "source_name": "LinkedIn",
        },
    )

    assert res.status_code == 200
    body = res.get_json()
    assert body["status"] == "ok"
    assert body["full_text"] is False

    files = list((tmp_path / "AI Newsletter").glob("*.md"))
    assert len(files) == 1
    note = files[0].read_text(encoding="utf-8")
    assert "Darwin 오픈 모델 1위" in note
    assert "본문 자동 추출 실패" in note
    assert "urn:li:activity:1" in note


def test_obsidian_queue_item_completes_without_full_text(monkeypatch, tmp_path):
    """큐 항목도 본문 추출 실패 시 기본 노트로 완료 처리한다(영구 실패 방지)."""
    sys.path.insert(0, str(ROOT))
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "OBSIDIAN_BASE_DIR", tmp_path)
    monkeypatch.setattr(obsidian_agent.trafilatura, "fetch_url", lambda url: None)
    monkeypatch.setattr(obsidian_agent, "_summarize_article", lambda *a, **k: None)

    statuses = []
    monkeypatch.setattr(
        obsidian_agent,
        "_update_queue_status",
        lambda queue_id, ok, msg=None: statuses.append((queue_id, ok, msg)),
    )

    obsidian_agent._process_queue_item(
        {
            "id": 7,
            "article_url": "https://www.youtube.com/watch?v=qu5RoRs0beQ",
            "title": "앤트로픽 상장 첫날 17% 상승",
            "source_name": "삼프로TV",
            "created_at": "2026-11-20T01:00:00+00:00",
        }
    )

    assert statuses == [(7, True, None)]
    files = list((tmp_path / "AI Newsletter").glob("*.md"))
    assert files and files[0].name == "26.11.20(Fri).md"
    assert "삼프로TV" in files[0].read_text(encoding="utf-8")


# ── Obsidian 소스별 폴더 라우팅 ──

@pytest.mark.parametrize(
    "source_name, folder",
    [
        ("Instinct 브리핑", "Instinct Briefing"),
        ("피클 브리핑 · 서울경제", "Pickle Briefing"),
        ("AI타임스", "AI Newsletter"),
    ],
)
def test_obsidian_routes_by_source(monkeypatch, tmp_path, source_name, folder):
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "OBSIDIAN_BASE_DIR", tmp_path)
    from datetime import datetime as _dt

    name = obsidian_agent._write_to_obsidian(
        "제목", "https://example.com/x", source_name, "본문", None, _dt(2026, 11, 20, 1, 0)
    )
    assert name == "26.11.20(Fri).md"
    assert (tmp_path / folder / name).exists()


def test_obsidian_newest_entry_goes_on_top(monkeypatch, tmp_path):
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "OBSIDIAN_BASE_DIR", tmp_path)
    from datetime import datetime as _dt

    when = _dt(2026, 11, 20, 1, 0)
    obsidian_agent._write_to_obsidian("첫번째", "https://e.com/1", "AI타임스", "a", None, when)
    obsidian_agent._write_to_obsidian("두번째", "https://e.com/2", "AI타임스", "b", None, when)
    note = (tmp_path / "AI Newsletter" / "26.11.20(Fri).md").read_text(encoding="utf-8")
    assert note.startswith("---\ndate: 26.11.20(Fri)")
    assert note.index("두번째") < note.index("첫번째")


# ── mkcert 인증서 해석 (IP 변경 시 크래시 루프 방지) ──

def _touch_pair(directory, ip):
    (directory / f"{ip}+1.pem").write_text("c")
    (directory / f"{ip}+1-key.pem").write_text("k")


def test_ssl_cert_exact_ip(monkeypatch, tmp_path):
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "MKCERT_DIR", tmp_path)
    _touch_pair(tmp_path, "10.0.0.5")
    cert, key = obsidian_agent._resolve_ssl_cert("10.0.0.5")
    assert cert.name == "10.0.0.5+1.pem" and key.name == "10.0.0.5+1-key.pem"


def test_ssl_cert_falls_back_to_existing_when_mkcert_missing(monkeypatch, tmp_path):
    import obsidian_agent  # noqa: E402
    import shutil

    monkeypatch.setattr(obsidian_agent, "MKCERT_DIR", tmp_path)
    monkeypatch.setattr(obsidian_agent, "_MKCERT_CANDIDATES", ())
    monkeypatch.setattr(shutil, "which", lambda name: None)
    _touch_pair(tmp_path, "192.168.0.10")
    cert, key = obsidian_agent._resolve_ssl_cert("192.168.0.8")
    assert cert.name == "192.168.0.10+1.pem" and key.name == "192.168.0.10+1-key.pem"


def test_ssl_cert_mkcert_succeeds_without_files_falls_back(monkeypatch, tmp_path):
    """mkcert가 0으로 종료했지만 파일을 만들지 않으면 기존 인증서로 대체한다(크래시 루프 방지)."""
    import obsidian_agent  # noqa: E402
    import shutil
    import subprocess

    monkeypatch.setattr(obsidian_agent, "MKCERT_DIR", tmp_path)
    monkeypatch.setattr(shutil, "which", lambda name: "/fake/mkcert")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: None)
    _touch_pair(tmp_path, "192.168.0.10")
    cert, _ = obsidian_agent._resolve_ssl_cert("192.168.0.8")
    assert cert.name == "192.168.0.10+1.pem"


def test_ssl_cert_none_when_nothing_available(monkeypatch, tmp_path):
    import obsidian_agent  # noqa: E402
    import shutil

    monkeypatch.setattr(obsidian_agent, "MKCERT_DIR", tmp_path)
    monkeypatch.setattr(obsidian_agent, "_MKCERT_CANDIDATES", ())
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert obsidian_agent._resolve_ssl_cert("192.168.0.8") is None


# ── /instinct-briefing 날짜별 표시 ──

def _briefing_row(title, url, collected_utc, category="AI 뉴스·주식"):
    return supabase_db.ArticleRow(
        id=abs(hash(url)) % 10000, title=title, url=url,
        source_name=supabase_db.BRIEFING_SOURCE_NAME, category=category,
        published_at=collected_utc, collected_at=collected_utc, summary_ko="요약",
    )


@pytest.fixture
def instinct_rows(monkeypatch):
    from datetime import datetime as _dt

    rows = [
        # UTC 2026-11-20 23:30 = KST 11-21 08:30 → 11-21
        _briefing_row("오늘 항목", "https://e.com/today", _dt(2026, 11, 20, 23, 30)),
        # UTC 2026-11-20 00:30 = KST 11-20 09:30 → 11-20
        _briefing_row("어제 항목", "https://e.com/yday", _dt(2026, 11, 20, 0, 30)),
    ]
    from datetime import timedelta as _td

    def _day(r):
        return (r.collected_at + _td(hours=9)).date().isoformat()

    monkeypatch.setattr(
        supabase_db, "get_briefing_dates", lambda limit=5000: sorted({_day(r) for r in rows}, reverse=True)
    )
    monkeypatch.setattr(
        supabase_db, "get_briefing_items_for_day", lambda day, limit=500: [r for r in rows if _day(r) == day]
    )
    return rows


def test_instinct_briefing_defaults_to_latest_kst_day(instinct_rows):
    html = client.get("/instinct-briefing").text
    assert "2026년 11월 21일 토요일" in html
    assert "오늘 항목" in html and "어제 항목" not in html
    assert 'href="/instinct-briefing?date=2026-11-20"' in html


def test_instinct_briefing_date_param_filters(instinct_rows):
    html = client.get("/instinct-briefing?date=2026-11-20").text
    assert "2026년 11월 20일 금요일" in html
    assert "어제 항목" in html and "오늘 항목" not in html


def test_instinct_briefing_unknown_date_falls_back(instinct_rows):
    html = client.get("/instinct-briefing?date=1999-01-01").text
    assert "오늘 항목" in html


def test_instinct_briefing_empty(monkeypatch):
    monkeypatch.setattr(supabase_db, "get_briefing_dates", lambda limit=5000: [])
    monkeypatch.setattr(supabase_db, "get_briefing_items_for_day", lambda day, limit=500: [])
    res = client.get("/instinct-briefing")
    assert res.status_code == 200
    assert "아직 적재된 브리핑 항목이 없습니다" in res.text


# ── Supabase 타임스탬프 파싱 (Python 3.9: 소수점 5자리 등) ──

@pytest.mark.parametrize(
    "raw",
    ["2026-11-20T09:30:51.08673+00:00", "2026-11-20T09:30:51.1+00:00", "2026-11-20T09:30:51Z",
     "2026-11-20T09:30:51.123456789+00:00"],
)
def test_parse_dt_handles_supabase_fraction_digits(raw):
    dt = supabase_db._parse_dt(raw)
    assert dt is not None and (dt.hour, dt.minute, dt.second) == (9, 30, 51)


def test_agent_queue_uses_created_at_with_5_digit_fraction(monkeypatch, tmp_path):
    import obsidian_agent  # noqa: E402

    monkeypatch.setattr(obsidian_agent, "OBSIDIAN_BASE_DIR", tmp_path)
    monkeypatch.setattr(obsidian_agent, "_extract_content", lambda url: None)
    monkeypatch.setattr(obsidian_agent, "_update_queue_status", lambda *a, **k: None)
    obsidian_agent._process_queue_item({
        "id": 1, "article_url": "https://e.com/x", "title": "t", "source_name": "AI타임스",
        # UTC 11-19 20:00 → KST 11-20 05:00
        "created_at": "2026-11-19T20:00:00.08673+00:00",
    })
    assert (tmp_path / "AI Newsletter" / "26.11.20(Fri).md").exists()


# ── 이브닝 브리핑 (data/briefings/YYYY-MM-DD-evening.json) ──

EVENING_KEY = "2026-12-02-evening"
MORNING_KEY = "2026-12-02"
# 2026-12-02는 수요일
EVENING_LABEL = "2026년 12월 2일 (수)"


def _write_briefing(directory, key, *, date=None, edition=None, with_items=True):
    """테스트용 브리핑 JSON을 만든다. date/edition을 생략하면 파일 키만으로 판단해야 한다."""
    data = {"headline": f"{key} 헤드라인", "notes": ["테스트 브리핑"]}
    if date:
        data["date"] = date
    if edition:
        data["edition"] = edition
    if with_items:
        data["sections"] = [
            {
                "key": "ai_stock",
                "items": [
                    {
                        "title": f"{key} 주요 기사",
                        "url": "https://example.com/evening",
                        "source_name": "한국경제",
                        "summary": "요약입니다.",
                        "published_at": "2026-12-02T18:00:00+09:00",
                    }
                ],
            }
        ]
    else:
        data["sections"] = []
    path = directory / f"{key}.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.fixture
def evening_dir(tmp_path, monkeypatch):
    """모닝·이브닝이 섞인 브리핑 디렉터리."""
    _write_briefing(tmp_path, "2026-11-30")
    _write_briefing(tmp_path, "2026-12-01")
    _write_briefing(tmp_path, MORNING_KEY)
    _write_briefing(tmp_path, EVENING_KEY)
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    return tmp_path


@pytest.fixture
def evening_only_dir(tmp_path, monkeypatch):
    """모닝 없이 이브닝만 있는 날짜."""
    _write_briefing(tmp_path, "2026-12-01")
    _write_briefing(tmp_path, EVENING_KEY)
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    return tmp_path


def test_available_dates_includes_evening(evening_dir):
    assert briefing_mod.available_dates() == [
        EVENING_KEY,
        MORNING_KEY,
        "2026-12-01",
        "2026-11-30",
    ]


def test_latest_date_is_evening_same_day(evening_dir):
    """같은 날짜에서는 이브닝이 모닝보다 최신이다."""
    assert briefing_mod.latest_date() == EVENING_KEY


def test_load_evening_briefing_labels(evening_dir):
    view = briefing_mod.load_briefing(EVENING_KEY)
    assert view is not None
    assert view["key"] == EVENING_KEY
    assert view["date"] == MORNING_KEY
    assert view["date_label"] == EVENING_LABEL
    assert view["edition"] == "evening"
    assert view["edition_label"] == "이브닝"
    assert view["edition_schedule"] == "매일 오후 6시"
    assert view["total"] == 1
    # 게시 시각은 키의 날짜 부분(YYYY-MM-DD)과 비교해야 한다
    assert view["sections"][0]["cards"][0]["time_label"] == "18:00"


def test_load_morning_briefing_stays_morning(evening_dir):
    view = briefing_mod.load_briefing(MORNING_KEY)
    assert view["edition"] == "morning"
    assert view["edition_label"] == "모닝"
    assert view["edition_schedule"] == "매일 오전 10시"
    assert view["date_label"] == EVENING_LABEL


def test_evening_edition_from_filename_without_json_field(evening_dir):
    """JSON에 date/edition 필드가 없어도 파일 키로 날짜·에디션을 판단한다."""
    view = briefing_mod.load_briefing(EVENING_KEY)
    assert view["edition"] == "evening"
    assert view["date"] == MORNING_KEY


def test_evening_json_date_suffix_is_normalized(tmp_path, monkeypatch):
    """JSON date에 -evening이 붙어 있어도 날짜 라벨은 날짜만 쓴다."""
    _write_briefing(tmp_path, EVENING_KEY, date=EVENING_KEY)
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    view = briefing_mod.load_briefing(EVENING_KEY)
    assert view["date"] == MORNING_KEY
    assert view["date_label"] == EVENING_LABEL


def test_json_edition_field_wins_over_filename(tmp_path, monkeypatch):
    _write_briefing(tmp_path, "2026-12-03", edition="evening")
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    view = briefing_mod.load_briefing("2026-12-03")
    assert view["edition"] == "evening"
    assert view["edition_label"] == "이브닝"


def test_load_briefing_rejects_bad_keys(evening_dir):
    assert briefing_mod.load_briefing("not-a-date") is None
    assert briefing_mod.load_briefing("2026-12-02-evening-extra") is None
    assert briefing_mod.load_briefing("") is None


def test_resolve_key_prefers_morning_then_evening(evening_dir):
    dates = briefing_mod.available_dates()
    # 날짜만 주어지면 모닝 우선
    assert briefing_mod.resolve_key(MORNING_KEY, dates) == MORNING_KEY
    assert briefing_mod.resolve_key(EVENING_KEY, dates) == EVENING_KEY
    # 모닝이 없으면 이브닝으로 연결
    assert briefing_mod.resolve_key(MORNING_KEY, [EVENING_KEY]) == EVENING_KEY
    # 없는 날짜·잘못된 형식·다른 에디션 누락은 None
    assert briefing_mod.resolve_key("2020-01-01", dates) is None
    assert briefing_mod.resolve_key("not-a-date", dates) is None
    assert briefing_mod.resolve_key(EVENING_KEY, [MORNING_KEY]) is None


def test_date_option_label_hides_key_suffix(evening_dir):
    assert briefing_mod.date_option(EVENING_KEY)["label"] == "2026-12-02 이브닝"
    assert briefing_mod.date_option(EVENING_KEY)["key"] == EVENING_KEY
    assert briefing_mod.date_option(MORNING_KEY)["label"] == "2026-12-02 모닝"


def test_briefing_route_renders_evening(evening_dir):
    html = client.get(f"/briefing?date={EVENING_KEY}").text
    assert f"<title>{EVENING_LABEL} 피클’s 이브닝 브리핑 — AI 뉴스레터</title>" in html
    assert f"{EVENING_LABEL} 피클’s 이브닝 브리핑" in html
    assert "피클’s 이브닝 브리핑 · 매일 오후 6시" in html
    assert f"{EVENING_KEY} 주요 기사" in html


def test_briefing_route_evening_chips_and_active_state(evening_dir):
    html = client.get(f"/briefing?date={EVENING_KEY}").text
    # 칩 라벨은 보기 좋게, href는 정확한 키
    assert ">2026-12-02 이브닝</a>" in html
    assert ">2026-12-02 모닝</a>" in html
    assert f'href="/briefing?date={EVENING_KEY}"' in html
    assert f'href="/briefing?date={MORNING_KEY}"' in html
    # 현재 보고 있는 이브닝 칩만 active
    active = html.split('class="date-chip active"')
    assert len(active) == 2
    assert f'aria-current="page"' in html


def test_briefing_route_shows_morning_badge_for_morning(evening_dir):
    html = client.get(f"/briefing?date={MORNING_KEY}").text
    assert "피클’s 모닝 브리핑 · 매일 오전 10시" in html
    assert f"{EVENING_LABEL} 피클’s 모닝 브리핑" in html


def test_date_picker_value_is_plain_date(evening_dir):
    """<input type="date">는 -evening을 받지 못하므로 날짜만 넣는다."""
    html = client.get(f"/briefing?date={EVENING_KEY}").text
    assert f'value="{MORNING_KEY}"' in html
    assert f'value="{EVENING_KEY}"' not in html


def test_briefing_route_sibling_toggle(evening_dir):
    html = client.get(f"/briefing?date={EVENING_KEY}").text
    assert f'href="/briefing?date={MORNING_KEY}" class="btn btn-ghost btn-sm">모닝 브리핑 보기' in html
    html = client.get(f"/briefing?date={MORNING_KEY}").text
    assert f'href="/briefing?date={EVENING_KEY}" class="btn btn-ghost btn-sm">이브닝 브리핑 보기' in html


def test_briefing_route_date_only_resolves_to_evening_when_no_morning(evening_only_dir):
    html = client.get(f"/briefing?date={MORNING_KEY}").text
    assert f"{EVENING_LABEL} 피클’s 이브닝 브리핑" in html


def test_briefing_route_default_is_evening_latest(evening_only_dir):
    html = client.get("/briefing").text
    assert f"{EVENING_LABEL} 피클’s 이브닝 브리핑" in html


def test_briefing_route_unknown_evening_falls_back_to_latest(evening_dir):
    html = client.get("/briefing?date=2026-12-09-evening").text
    assert f"{EVENING_LABEL} 피클’s 이브닝 브리핑" in html


def test_briefing_route_invalid_evening_key_does_not_crash(evening_dir):
    res = client.get("/briefing?date=2026-12-02-Evening")
    assert res.status_code == 200
    res = client.get("/briefing?date=evening")
    assert res.status_code == 200


def test_briefing_empty_evening_shows_key_in_hint(tmp_path, monkeypatch):
    _write_briefing(tmp_path, EVENING_KEY, with_items=False)
    monkeypatch.setattr(briefing_mod, "BRIEFING_DIRS", (str(tmp_path),))
    html = client.get(f"/briefing?date={EVENING_KEY}").text
    assert "브리핑이 비어 있습니다" in html
    assert f"data/briefings/{EVENING_KEY}.json" in html


# ── 요약 → 출처·문맥별 bullet 렌더링 (as_bullets 필터) ──

def test_as_bullets_splits_prose_by_sentence():
    """마커 없는 산문은 문장 단위로 나누되 소수점·수치는 건드리지 않는다."""
    from app.main import as_bullets

    text = (
        "코스피는 5,113.64로 개장했습니다. 09:16에는 5,209.96까지 낙폭을 줄였습니다. "
        "코스닥은 2.34% 내린 690.70이었습니다."
    )
    items = as_bullets(text)
    assert items == [
        "코스피는 5,113.64로 개장했습니다.",
        "09:16에는 5,209.96까지 낙폭을 줄였습니다.",
        "코스닥은 2.34% 내린 690.70이었습니다.",
    ]


def test_as_bullets_splits_bullet_markers_and_drops_them():
    """'•' 마커가 있으면 그 기준으로 나누고 마커는 결과에서 뺀다(중복 방지)."""
    from app.main import as_bullets

    text = "• [조선일보] 첫 문장입니다. 둘째 문장입니다.\n• [연합뉴스] 다른 출처 문장입니다."
    items = as_bullets(text)
    assert items == [
        "[조선일보] 첫 문장입니다. 둘째 문장입니다.",
        "[연합뉴스] 다른 출처 문장입니다.",
    ]
    assert all(not item.startswith("•") for item in items)


def test_as_bullets_merges_short_fragment():
    """15자 미만 조각은 앞 항목에 붙여 한 줄짜리 어색한 bullet을 만들지 않는다."""
    from app.main import as_bullets

    items = as_bullets("첫 문장은 충분히 깁니다. 짧음.")
    assert items == ["첫 문장은 충분히 깁니다. 짧음."]


def test_briefing_lead_renders_as_bullets():
    """/briefing 섹션 lead가 <ul class="briefing-section-lead summary-bullets"> 목록으로 그려진다."""
    data = json.loads((ROOT / "data" / "briefings" / "2026-12-08.json").read_text(encoding="utf-8"))
    expected = {
        s["key"]: len([b for b in s["lead"].split("•") if b.strip()])
        for s in data["sections"] if s.get("lead")
    }
    assert expected and all(n >= 5 for n in expected.values())

    html = client.get("/briefing?date=2026-12-08").text
    assert 'class="briefing-section-lead summary-bullets"' in html
    assert '<p class="briefing-section-lead">' not in html
    assert len(re.findall(r"<li>", html)) >= sum(expected.values())
    # 마커 문자는 마크업이 그리므로 본문에 남기지 않는다
    assert "<li>•" not in html


def test_briefing_headline_renders_as_bullets():
    """/briefing 맨 위 '전체 요약'(headline)도 섹션 lead처럼 출처별 bullet 목록으로 그려진다."""
    for key in ("2026-12-08", "2026-12-08-evening"):
        data = json.loads((ROOT / "data" / "briefings" / f"{key}.json").read_text(encoding="utf-8"))
        expected = len([b for b in data["headline"].split("•") if b.strip()])
        assert 4 <= expected <= 6, key

        html = client.get(f"/briefing?date={key}").text
        assert html.count('<ul class="briefing-headline summary-bullets">') == 1, key
        assert '<p class="briefing-headline">' not in html, key
        block = re.search(r'<ul class="briefing-headline summary-bullets">(.*?)</ul>', html, re.S).group(1)
        assert len(re.findall(r"<li>", block)) == expected, key
        assert "<li>•" not in block, key


def test_briefing_headline_bullets_cite_sources_in_data():
    """headline bullet마다 출처 태그가 있고, 그 태그가 같은 JSON의 item 출처와 이어진다."""
    for key in ("2026-12-08", "2026-12-08-evening"):
        data = json.loads((ROOT / "data" / "briefings" / f"{key}.json").read_text(encoding="utf-8"))
        sources = {it.get("source_name") for s in data["sections"] for it in s["items"]}
        summaries = " ".join(it.get("summary") or "" for s in data["sections"] for it in s["items"])
        for bullet in [b.strip() for b in data["headline"].split("•") if b.strip()]:
            m = re.match(r"\[([^\]]+)\]\s*(\S.*)", bullet, re.S)
            assert m, f"{key}: 출처 태그 없음 → {bullet[:40]}"
            tag = m.group(1)
            assert f"[{tag}]" in summaries or tag in sources, f"{key}: 출처 불일치 [{tag}]"


def test_instinct_summary_renders_as_paragraph(monkeypatch):
    """DB 산문 요약(오늘의 요약·카테고리 요약)은 bullet이 아니라 한 문단 <p>로 그려진다."""
    from datetime import datetime as _dt

    prose = (
        "코스피는 2% 올라 5,300선을 회복했습니다. 외국인은 1조원을 순매도했습니다. "
        "코스닥은 3% 올라 729.53으로 마감했습니다."
    )
    rows = [
        supabase_db.ArticleRow(
            id=1, title="오늘의 요약 (12/8 아침)", url="https://e.com/#daily-2026-12-08",
            source_name=supabase_db.BRIEFING_SOURCE_NAME, category="AI 뉴스·주식",
            published_at=_dt(2026, 12, 8, 0, 30), collected_at=_dt(2026, 12, 8, 0, 30), summary_ko=prose,
        ),
        supabase_db.ArticleRow(
            id=2, title="1. AI·주식 요약 (12/8 아침)", url="https://e.com/#daily-2026-12-08-ai",
            source_name=supabase_db.BRIEFING_SOURCE_NAME, category="AI 뉴스·주식",
            published_at=_dt(2026, 12, 8, 0, 31), collected_at=_dt(2026, 12, 8, 0, 31), summary_ko=prose,
        ),
    ]
    monkeypatch.setattr(supabase_db, "get_briefing_dates", lambda limit=5000: ["2026-12-08"])
    monkeypatch.setattr(supabase_db, "get_briefing_items_for_day", lambda day, limit=500: rows)

    html = client.get("/instinct-briefing?date=2026-12-08").text
    # 오늘의 요약(hero)과 카테고리 요약 각각 산문 전체가 한 문단으로 유지된다
    assert html.count(f'<p class="summary-text">{prose}</p>') == 2
    assert "summary-bullets" not in html
    assert "<li>" not in html
    assert "코스피는 2% 올라 5,300선을 회복했습니다.</li>" not in html
