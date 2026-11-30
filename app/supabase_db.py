# Supabase 데이터 접근 계층
# httpx로 Supabase PostgREST API를 직접 호출한다.
# supabase-py의 HTTP/2 호환 문제를 우회하기 위해 http2=False로 강제.

import logging
import re
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional

import httpx
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)

TABLE = "ainewsletter_items"


def _base_url() -> str:
    return f"{os.getenv('SUPABASE_URL', '')}/rest/v1"


def _headers() -> dict:
    key = os.getenv("SUPABASE_ANON_KEY", "").strip()
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def _service_headers() -> dict:
    """쓰기 작업(INSERT/UPDATE/DELETE)에 사용 — service_role key 필요."""
    key = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "").strip()
    if not key:
        # fallback: anon key (로컬 개발 등 service key 미설정 시)
        key = os.getenv("SUPABASE_ANON_KEY", "").strip()
    return {
        "apikey": key,
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Prefer": "return=representation",
    }


def _client() -> httpx.Client:
    return httpx.Client(http2=False, timeout=30)


def _parse_dt(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(_normalize_iso(s)).replace(tzinfo=None)
    except Exception:
        return None


def _normalize_iso(s: str) -> str:
    """Python 3.9~3.10 fromisoformat은 소수점 3/6자리만 허용한다.
    Supabase는 '...:51.08673+00:00'처럼 끝자리 0을 생략하므로 6자리로 맞춘다."""
    s = s.replace("Z", "+00:00")
    m = re.match(r"^(.*T\d{2}:\d{2}:\d{2})\.(\d+)(.*)$", s)
    if m:
        s = f"{m.group(1)}.{m.group(2)[:6].ljust(6, '0')}{m.group(3)}"
    return s


@dataclass
class ArticleRow:
    """ainewsletter_items 행을 나타내는 데이터 클래스."""

    id: Optional[int] = None
    title: str = ""
    url: str = ""
    source_name: str = ""
    source_url: Optional[str] = None
    category: Optional[str] = None
    published_at: Optional[datetime] = None
    collected_at: Optional[datetime] = None
    description: Optional[str] = None
    summary_ko: Optional[str] = None
    is_summarized: bool = False
    is_scrapped: bool = False

    @classmethod
    def from_dict(cls, d: dict) -> "ArticleRow":
        return cls(
            id=d.get("id"),
            title=d.get("title", ""),
            url=d.get("url", ""),
            source_name=d.get("source_name", ""),
            source_url=d.get("source_url"),
            category=d.get("category"),
            published_at=_parse_dt(d.get("published_at")),
            collected_at=_parse_dt(d.get("collected_at")),
            description=d.get("description"),
            summary_ko=d.get("summary_ko"),
            is_summarized=d.get("is_summarized", False),
            is_scrapped=d.get("is_scrapped", False),
        )


def url_exists(url: str) -> bool:
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={"url": f"eq.{url}", "select": "id", "limit": "1"},
        )
        resp.raise_for_status()
        return len(resp.json()) > 0


def save_article(data: dict) -> Optional[ArticleRow]:
    with _client() as c:
        resp = c.post(
            f"{_base_url()}/{TABLE}",
            headers=_service_headers(),
            json=data,
        )
        resp.raise_for_status()
        result = resp.json()
        return ArticleRow.from_dict(result[0]) if result else None


def get_articles_by_date(target_date: date) -> List[ArticleRow]:
    kst_offset = timedelta(hours=9)
    start_utc = datetime.combine(target_date, datetime.min.time()) - kst_offset
    end_utc = start_utc + timedelta(days=1)

    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={
                "collected_at": f"gte.{start_utc.isoformat()}",
                "and": f"(collected_at.lt.{end_utc.isoformat()})",
                "order": "collected_at.desc",
                "select": "*",
            },
        )
        resp.raise_for_status()
        return [ArticleRow.from_dict(row) for row in resp.json()]



def get_available_dates(limit: int = 30) -> List[str]:
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={
                "select": "collected_at",
                "order": "collected_at.desc",
                "limit": str(limit * 50),
            },
        )
        resp.raise_for_status()

    kst_offset = timedelta(hours=9)
    seen: set = set()
    dates: List[str] = []

    for row in resp.json():
        dt_utc = _parse_dt(row.get("collected_at"))
        if dt_utc is None:
            continue
        date_str = (dt_utc + kst_offset).date().isoformat()
        if date_str not in seen:
            seen.add(date_str)
            dates.append(date_str)
        if len(dates) >= limit:
            break

    return dates


def get_stats() -> dict:
    with _client() as c:
        total_resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers={**_headers(), "Prefer": "count=exact"},
            params={"select": "id", "limit": "1"},
        )
        total_resp.raise_for_status()
        total = int(total_resp.headers.get("content-range", "0/0").split("/")[-1])

        summarized_resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers={**_headers(), "Prefer": "count=exact"},
            params={"select": "id", "summary_ko": "not.is.null", "limit": "1"},
        )
        summarized_resp.raise_for_status()
        summarized = int(summarized_resp.headers.get("content-range", "0/0").split("/")[-1])

        sources_resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={"select": "source_name"},
        )
        sources_resp.raise_for_status()

    source_counts: dict = {}
    for row in sources_resp.json():
        name = row["source_name"]
        source_counts[name] = source_counts.get(name, 0) + 1

    return {
        "total_articles": total,
        "summarized": summarized,
        "unsummarized": total - summarized,
        "sources": [{"name": k, "count": v} for k, v in source_counts.items()],
    }


def get_client():
    """디버그 엔드포인트 호환용 — 직접 테스트 쿼리 실행."""
    class _FakeClient:
        def table(self, name):
            return self
        def select(self, *a, **kw):
            return self
        def limit(self, n):
            return self
        def execute(self):
            # 실제 연결 테스트
            with _client() as c:
                resp = c.get(
                    f"{_base_url()}/{TABLE}",
                    headers=_headers(),
                    params={"select": "id", "limit": "1"},
                )
                resp.raise_for_status()
                return type("R", (), {"data": resp.json()})()
    return _FakeClient()


def mark_article_scrapped(article_url: str) -> bool:
    """Mark an article as scrapped by URL. Returns True if updated."""
    with _client() as c:
        resp = c.patch(
            f"{_base_url()}/{TABLE}",
            headers=_service_headers(),
            params={"url": f"eq.{article_url}"},
            json={"is_scrapped": True},
        )
        resp.raise_for_status()
        return len(resp.json()) > 0


SCRAP_QUEUE_TABLE = "scrap_queue"


def enqueue_scrap(article_url: str, title: str, source_name: str, content: Optional[str] = None) -> Optional[int]:
    """Add a scrap request to the queue. Returns queue item id.

    content가 있으면(예: Instinct 브리핑 항목의 원문 전문) 큐에 함께 저장해
    에이전트가 본문 재수집 없이 사용할 수 있게 한다.
    """
    # Skip if already pending or done for this URL
    with _client() as c:
        existing = c.get(
            f"{_base_url()}/{SCRAP_QUEUE_TABLE}",
            headers=_service_headers(),
            params={
                "article_url": f"eq.{article_url}",
                "status": "in.(pending,processing,done)",
                "select": "id",
                "limit": "1",
            },
        )
        existing.raise_for_status()
        if existing.json():
            return None  # Already queued or done

        payload = {
            "article_url": article_url,
            "title": title,
            "source_name": source_name,
        }
        if content:
            payload["content"] = content
        resp = c.post(
            f"{_base_url()}/{SCRAP_QUEUE_TABLE}",
            headers=_service_headers(),
            json=payload,
        )
        resp.raise_for_status()
        result = resp.json()
        return result[0]["id"] if result else None


def get_pending_scraps(limit: int = 20) -> List[dict]:
    """Return pending scrap queue items."""
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{SCRAP_QUEUE_TABLE}",
            headers=_service_headers(),
            params={
                "status": "eq.pending",
                "order": "created_at.asc",
                "limit": str(limit),
                "select": "id,article_url,title,source_name,content",
            },
        )
        resp.raise_for_status()
        return resp.json()


def get_article_full_text(article_url: str) -> Optional[str]:
    """ainewsletter_items.full_text 조회 (없으면 None)."""
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={"url": f"eq.{article_url}", "select": "full_text", "limit": "1"},
        )
        resp.raise_for_status()
        rows = resp.json()
        return rows[0].get("full_text") if rows else None


BRIEFING_SOURCE_NAME = "Instinct 브리핑"

# /instinct-briefing 페이지 섹션 정의 (표시 순서대로). category 컬럼에는 title 문자열이 그대로 저장된다.
BRIEFING_CATEGORIES = [
    {"key": "linkedin", "title": "LinkedIn AI 피드", "icon": "💼", "color": "#0a66c2"},
    {"key": "ai_news", "title": "AI 뉴스·주식", "icon": "📈", "color": "#6366f1"},
    {"key": "realestate", "title": "국내 부동산", "icon": "🏠", "color": "#10b981"},
    {"key": "sampro", "title": "삼프로TV", "icon": "🎬", "color": "#f59e0b"},
    {"key": "jobs", "title": "채용 공고", "icon": "📋", "color": "#f43f5e"},
]
BRIEFING_CATEGORY_TITLES = [c["title"] for c in BRIEFING_CATEGORIES]


def save_briefing_item(
    title: str,
    url: str,
    summary: str,
    full_text: Optional[str] = None,
    source_url: Optional[str] = None,
    category: Optional[str] = None,
) -> Optional[ArticleRow]:
    """Instinct 아침 브리핑 항목을 ainewsletter_items에 저장한다.

    is_summarized=False로 두어 'AI 요약' 배지는 기존 OpenRouter 파이프라인
    산출물에만 붙게 한다. summary_ko에는 브리핑 요약을 그대로 담는다.
    """
    now = datetime.utcnow().isoformat()
    data = {
        "title": title,
        "url": url,
        "source_name": BRIEFING_SOURCE_NAME,
        "source_url": source_url,
        "published_at": now,
        "collected_at": now,
        "description": (summary[:200] + "...") if summary and len(summary) > 200 else (summary or None),
        "summary_ko": summary or None,
        "is_summarized": False,
        "full_text": full_text,
        "category": category,
    }
    return save_article(data)


def get_briefing_items(limit: int = 100) -> List[ArticleRow]:
    """Instinct 브리핑 항목을 최신순으로 가져온다."""
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={
                "source_name": f"eq.{BRIEFING_SOURCE_NAME}",
                "order": "collected_at.desc",
                "limit": str(limit),
                "select": "*",
            },
        )
        resp.raise_for_status()
        return [ArticleRow.from_dict(row) for row in resp.json()]


def get_briefing_dates(limit: int = 5000) -> List[str]:
    """Instinct 브리핑이 있는 KST 날짜 목록 (최신순). collected_at만 조회해 가볍게 처리한다."""
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params={
                "source_name": f"eq.{BRIEFING_SOURCE_NAME}",
                "order": "collected_at.desc",
                "limit": str(limit),
                "select": "collected_at",
            },
        )
        resp.raise_for_status()
    days = {
        (dt + timedelta(hours=9)).date().isoformat()
        for dt in (_parse_dt(r.get("collected_at")) for r in resp.json())
        if dt is not None
    }
    return sorted(days, reverse=True)


def get_briefing_items_for_day(day: str, limit: int = 500) -> List[ArticleRow]:
    """KST 날짜(YYYY-MM-DD)에 적재된 Instinct 브리핑 항목 (최신순)."""
    start_utc = datetime.strptime(day, "%Y-%m-%d") - timedelta(hours=9)
    end_utc = start_utc + timedelta(days=1)
    with _client() as c:
        resp = c.get(
            f"{_base_url()}/{TABLE}",
            headers=_headers(),
            params=[
                ("source_name", f"eq.{BRIEFING_SOURCE_NAME}"),
                ("collected_at", f"gte.{start_utc.isoformat()}"),
                ("collected_at", f"lt.{end_utc.isoformat()}"),
                ("order", "collected_at.desc"),
                ("limit", str(limit)),
                ("select", "*"),
            ],
        )
        resp.raise_for_status()
        return [ArticleRow.from_dict(row) for row in resp.json()]


def update_briefing_item(url: str, fields: dict) -> int:
    """Instinct 브리핑 행의 지정 필드만 갱신한다 (카드 내용 정정용). 갱신된 행 수를 반환."""
    if not fields:
        return 0
    with _client() as c:
        resp = c.patch(
            f"{_base_url()}/{TABLE}",
            headers=_service_headers(),
            params={"url": f"eq.{url}", "source_name": f"eq.{BRIEFING_SOURCE_NAME}"},
            json=fields,
        )
        resp.raise_for_status()
        rows = resp.json()
        return len(rows) if isinstance(rows, list) else 0


def set_briefing_category(url: str, category: Optional[str]) -> int:
    """Instinct 브리핑 행의 category를 갱신한다 (백필용). 갱신된 행 수를 반환."""
    with _client() as c:
        resp = c.patch(
            f"{_base_url()}/{TABLE}",
            headers=_service_headers(),
            params={"url": f"eq.{url}", "source_name": f"eq.{BRIEFING_SOURCE_NAME}"},
            json={"category": category},
        )
        resp.raise_for_status()
        rows = resp.json()
        return len(rows) if isinstance(rows, list) else 0


def complete_scrap(queue_id: int, success: bool, error_message: Optional[str] = None) -> None:
    """Mark a scrap queue item as done or failed."""
    payload = {
        "status": "done" if success else "failed",
        "processed_at": datetime.utcnow().isoformat(),
    }
    if error_message:
        payload["error_message"] = error_message[:500]

    with _client() as c:
        resp = c.patch(
            f"{_base_url()}/{SCRAP_QUEUE_TABLE}",
            headers=_service_headers(),
            params={"id": f"eq.{queue_id}"},
            json=payload,
        )
        resp.raise_for_status()
