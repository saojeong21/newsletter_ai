# 브리핑 데이터 로더
# 저장소의 data/briefings/*.json 파일을 읽어 /briefing 화면에 필요한 형태로 변환한다.
#   모닝  : data/briefings/YYYY-MM-DD.json         (에디션 기본값 morning)
#   이브닝: data/briefings/YYYY-MM-DD-evening.json (에디션 evening)
# 브리핑 JSON을 커밋·푸시하면 Vercel 자동 배포로 화면이 갱신된다.

import json
import logging
import os
from datetime import datetime
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

APP_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.dirname(APP_DIR)

# Vercel 서버리스 번들에서는 includeFiles 경로에 따라 위치가 달라질 수 있어 두 곳을 모두 확인한다.
BRIEFING_DIRS = (
    os.path.join(REPO_DIR, "data", "briefings"),
    os.path.join(APP_DIR, "data", "briefings"),
)

# 브리핑 4개 섹션의 기본 정의 (JSON에 key만 있으면 나머지는 여기 값을 쓴다)
SECTION_DEFAULTS = [
    {"key": "ai_stock", "no": 1, "title": "AI·주식", "icon": "📈", "color": "#6366f1"},
    {"key": "realestate", "no": 2, "title": "국내 부동산", "icon": "🏠", "color": "#10b981"},
    {"key": "broadcast", "no": 3, "title": "삼프로TV·경제방송", "icon": "🎬", "color": "#f59e0b"},
    {"key": "linkedin", "no": 4, "title": "링크드인 AI 피드", "icon": "💼", "color": "#0ea5e9"},
]

WEEKDAYS_KO = ["월", "화", "수", "목", "금", "토", "일"]

# 파일 키 규칙: 'YYYY-MM-DD'(모닝) / 'YYYY-MM-DD-evening'(이브닝)
EVENING_SUFFIX = "-evening"
DATE_FORMAT = "%Y-%m-%d"
DEFAULT_EDITION = "morning"
EDITION_LABELS = {"morning": "모닝", "evening": "이브닝"}
EDITION_SCHEDULES = {"morning": "매일 오전 10시", "evening": "매일 오후 6시"}


def briefing_dir() -> Optional[str]:
    """브리핑 JSON 디렉터리 경로. 없으면 None."""
    for path in BRIEFING_DIRS:
        if os.path.isdir(path):
            return path
    return None


def parse_key(stem: str) -> Optional[Tuple[str, str]]:
    """브리핑 키를 (날짜, 에디션)으로 나눈다. 형식이 아니면 None.

    '2026-12-02'         → ('2026-12-02', 'morning')
    '2026-12-02-evening' → ('2026-12-02', 'evening')
    """
    if not stem:
        return None
    day = stem
    edition = DEFAULT_EDITION
    if stem.endswith(EVENING_SUFFIX):
        day = stem[: -len(EVENING_SUFFIX)]
        edition = "evening"
    try:
        datetime.strptime(day, DATE_FORMAT)
    except ValueError:
        return None
    return day, edition


def _sort_key(stem: str):
    """최신순 정렬 키. 같은 날짜라면 이브닝이 모닝보다 뒤(=더 최신)에 온다."""
    parsed = parse_key(stem)
    if not parsed:
        return ("", 0)
    day, edition = parsed
    return (day, 1 if edition == "evening" else 0)


def available_dates() -> List[str]:
    """브리핑이 있는 날짜 키 목록 (최신순). 모닝·이브닝 키를 모두 포함한다."""
    directory = briefing_dir()
    if not directory:
        return []

    dates: List[str] = []
    try:
        names = os.listdir(directory)
    except OSError as e:
        logger.error(f"브리핑 디렉터리 읽기 실패: {e}")
        return []

    for name in names:
        if not name.endswith(".json"):
            continue
        stem = name[:-5]
        if parse_key(stem) is None:
            continue
        dates.append(stem)

    return sorted(dates, key=_sort_key, reverse=True)


def latest_date() -> Optional[str]:
    dates = available_dates()
    return dates[0] if dates else None


def resolve_key(value: str, dates: Optional[List[str]] = None) -> Optional[str]:
    """URL 등에서 받은 날짜 값을 실제로 존재하는 브리핑 키로 해석한다.

    'YYYY-MM-DD'는 그날 모닝을 우선하고, 모닝이 없으면 이브닝으로 연결한다.
    형식이 아니거나 해당 브리핑이 없으면 None(호출 측에서 최신 브리핑으로 대체).
    """
    raw = (value or "").strip()
    if raw.endswith(".json"):
        raw = raw[: -len(".json")]
    day_edition = parse_key(raw)
    if not day_edition:
        return None

    day, edition = day_edition
    known = list(available_dates() if dates is None else dates)
    if raw in known:
        return raw
    if edition == DEFAULT_EDITION:
        evening = f"{day}{EVENING_SUFFIX}"
        if evening in known:
            return evening
    return None


def sibling_key(stem: str, dates: Optional[List[str]] = None) -> Optional[str]:
    """같은 날짜의 반대 에디션 키. 없으면 None."""
    parsed = parse_key(stem)
    if not parsed:
        return None
    day, edition = parsed
    other = day if edition == "evening" else f"{day}{EVENING_SUFFIX}"
    known = list(available_dates() if dates is None else dates)
    return other if other in known else None


def date_option(stem: str) -> Dict[str, str]:
    """날짜 칩 표시용 정보. 키는 그대로 두고 라벨만 보기 좋게 만든다."""
    day, edition = parse_key(stem) or (stem, DEFAULT_EDITION)
    return {
        "key": stem,
        "date": day,
        "edition": edition,
        "edition_label": EDITION_LABELS.get(edition, EDITION_LABELS[DEFAULT_EDITION]),
        "label": f"{day} {EDITION_LABELS.get(edition, EDITION_LABELS[DEFAULT_EDITION])}",
    }


def _format_time(published_at: str, briefing_date: str) -> str:
    """게시 시각 표시값. 브리핑 날짜와 같은 날이면 HH:MM, 아니면 MM/DD HH:MM."""
    if not published_at:
        return ""
    try:
        dt = datetime.fromisoformat(published_at)
    except ValueError:
        return published_at
    if dt.date().isoformat() == briefing_date:
        return dt.strftime("%H:%M")
    return dt.strftime("%m/%d %H:%M")


def _date_label(day: str) -> str:
    try:
        dt = datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        return day
    return f"{dt.year}년 {dt.month}월 {dt.day}일 ({WEEKDAYS_KO[dt.weekday()]})"


def _normalize_item(raw: dict, section_key: str, briefing_date: str, index: int) -> dict:
    tags = raw.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    published_at = raw.get("published_at") or ""
    return {
        "id": raw.get("id") or f"{briefing_date}-{section_key}-{index + 1}",
        "section_key": section_key,
        "title": raw.get("title", ""),
        "url": raw.get("url", ""),
        "source_name": raw.get("source_name", ""),
        "author": raw.get("author", ""),
        "summary": raw.get("summary", ""),
        "tags": tags,
        "note": raw.get("note", ""),
        "highlight": bool(raw.get("highlight")),
        "datetime_attr": published_at,
        "time_label": raw.get("posted_label") or _format_time(published_at, briefing_date),
    }


def _build_section(definition: dict, raw: dict, briefing_date: str) -> dict:
    items = [
        _normalize_item(item, definition["key"], briefing_date, i)
        for i, item in enumerate(raw.get("items") or [])
    ]
    return {
        **definition,
        "title": raw.get("title") or definition["title"],
        "icon": raw.get("icon") or definition["icon"],
        "color": raw.get("color") or definition["color"],
        "lead": raw.get("lead", ""),
        "cards": items,
        "count": len(items),
    }


def build_view(data: dict, key: Optional[str] = None) -> dict:
    """JSON 원본을 화면 렌더링용 구조로 변환한다.

    key는 파일 키('2026-12-02' / '2026-12-02-evening'). 에디션 판단에 쓰고,
    날짜 라벨·시각 표시는 키의 날짜 부분(YYYY-MM-DD)을 기준으로 계산한다.
    """
    parsed_key = parse_key(key) if key else None
    key_day = parsed_key[0] if parsed_key else ""
    key_edition = parsed_key[1] if parsed_key else DEFAULT_EDITION

    # JSON의 date 필드에 -evening 접미사가 붙어 있어도 날짜 부분만 쓴다
    raw_date = str(data.get("date") or "").strip()
    parsed_date = parse_key(raw_date)
    briefing_date = (parsed_date[0] if parsed_date else raw_date) or key_day

    # 에디션: JSON의 edition 값이 우선, 없으면 파일 키, 그것도 없으면 morning
    edition = str(data.get("edition") or "").strip().lower()
    if edition not in EDITION_LABELS:
        edition = key_edition
    edition_label = EDITION_LABELS[edition]

    raw_sections = data.get("sections") or []
    by_key = {s.get("key"): s for s in raw_sections}

    sections = [
        _build_section(default, by_key.pop(default["key"], {}), briefing_date)
        for default in SECTION_DEFAULTS
    ]

    # JSON에 정의된 추가 섹션이 있으면 뒤에 붙인다 (4개 고정이지만 확장 여지 유지)
    extra_no = len(SECTION_DEFAULTS)
    for raw in raw_sections:
        section_key = raw.get("key")
        if not section_key or section_key not in by_key:
            continue
        extra_no += 1
        definition = {
            "key": section_key,
            "no": raw.get("no", extra_no),
            "title": raw.get("title", section_key),
            "icon": raw.get("icon", "•"),
            "color": raw.get("color", "#6b7280"),
        }
        sections.append(_build_section(definition, raw, briefing_date))

    total = sum(s["count"] for s in sections)
    highlights = sum(1 for s in sections for item in s["cards"] if item["highlight"])
    filled = sum(1 for s in sections if s["count"] > 0)

    return {
        "key": key or briefing_date,
        "date": briefing_date,
        "date_label": _date_label(briefing_date),
        "headline": data.get("headline", ""),
        "coverage": data.get("coverage", ""),
        "edition": edition,
        "edition_label": edition_label,
        "edition_schedule": EDITION_SCHEDULES[edition],
        "notes": data.get("notes") or [],
        "generated_at": data.get("generated_at", ""),
        "sections": sections,
        "total": total,
        "highlight_count": highlights,
        "section_count": filled,
    }


def load_briefing(day: str) -> Optional[dict]:
    """지정 키('YYYY-MM-DD' 또는 'YYYY-MM-DD-evening')의 브리핑을 읽어 화면용 구조로 반환한다."""
    key = (day or "").strip()
    if key.endswith(".json"):
        key = key[: -len(".json")]
    directory = briefing_dir()
    if not directory or not key or parse_key(key) is None:
        return None

    path = os.path.join(directory, f"{key}.json")
    if not os.path.isfile(path):
        return None

    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        logger.error(f"브리핑 파일 읽기 실패 ({path}): {e}")
        return None

    if not isinstance(data, dict):
        logger.error(f"브리핑 파일 형식 오류 ({path}): 최상위가 객체가 아닙니다")
        return None

    data.setdefault("date", parse_key(key)[0])
    return build_view(data, key)
