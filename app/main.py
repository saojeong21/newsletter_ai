# FastAPI 애플리케이션 진입점
# Supabase 연동, 스케줄러 시작/종료, 라우터 등록을 담당한다.
# 실행: uvicorn app.main:app --reload

import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

load_dotenv()

# 로깅 설정 — 앱 시작 전에 먼저 구성
log_level = os.getenv("LOG_LEVEL", "INFO").upper()
logging.basicConfig(
    level=getattr(logging, log_level, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

import app.supabase_db as supabase_db
from app.briefing import (
    available_dates as briefing_available_dates,
    date_option as briefing_date_option,
    load_briefing,
    resolve_key as briefing_resolve_key,
    sibling_key as briefing_sibling_key,
)
from app.scheduler import is_collecting, run_collection_now, start_scheduler, stop_scheduler

# 템플릿 및 정적 파일 경로
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")
STATIC_DIR = os.path.join(BASE_DIR, "static")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("AI 뉴스레터 서버 시작 중...")
    try:
        start_scheduler()
    except Exception as e:
        logger.warning(f"스케줄러 시작 건너뜀 (serverless 환경): {e}")
    logger.info("서버 시작 완료")

    yield

    logger.info("서버 종료 중...")
    stop_scheduler()
    logger.info("서버 종료 완료")


# FastAPI 앱 인스턴스 생성
app = FastAPI(
    title="AI 뉴스레터",
    description="매일 아침 국내외 주요 AI 뉴스를 자동 수집하여 한국어로 요약 제공",
    version="2.0.0",
    lifespan=lifespan,
)

# 보안 헤더 미들웨어
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=()"
        return response

app.add_middleware(SecurityHeadersMiddleware)

# 정적 파일 마운트 (로컬 개발 환경에서만 사용, Vercel은 CDN에서 직접 서빙)
if os.path.isdir(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# Jinja2 템플릿 엔진 설정
templates = Jinja2Templates(directory=TEMPLATES_DIR)


# ─────────────────────────────────────────────
# 요약 텍스트 → bullet 리스트 (Jinja 필터: as_bullets)
# ─────────────────────────────────────────────
# 요약은 지금까지 한 덩어리 산문(또는 '•' 줄)이라 카드에서 문단 하나로 보였다.
# 이 필터는 글자를 고치지 않고 줄 경계만 찾아 리스트 항목으로 나눈다(순수 서식 변환).
#   1) '•' 같은 불릿 마커가 있으면 그 마커에서 나눈다(마커·앞뒤 공백 제거)
#   2) 마커 없이 줄바꿈만 있으면 줄 단위로 나눈다
#   3) 둘 다 없는 산문이면 문장 종결(. ! ? 。 ？！) 뒤에서 나눈다
# 너무 짧은 조각(15자 미만)은 앞 항목에 붙여 한 줄짜리 어색한 bullet을 만들지 않는다.
_BULLET_LINE = re.compile(r"(?m)^[ \t]*(?:[•●▪◦]\s*|[-*–—]\s+|\d{1,3}[.)]\s+)")
_BULLET_INLINE = re.compile(r"\s+[•●▪◦]\s*")
_SENTENCE_END = re.compile(r"(?<=[.!?。？！])\s+")
_MIN_BULLET_LEN = 15


def as_bullets(text, min_len: int = _MIN_BULLET_LEN):
    """요약 텍스트를 bullet 항목 리스트로 나눈다. 내용은 바꾸지 않는다."""
    if not text:
        return []
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return []

    if _BULLET_LINE.search(raw) or _BULLET_INLINE.search(raw) or "•" in raw:
        # 마커 기준 분리 (사용자가 이미 나눠 둔 구조를 존중하고 짧은 조각도 합치지 않는다)
        pieces = []
        for part in _BULLET_LINE.split(raw):
            pieces.extend(_BULLET_INLINE.split(part))
        items = [p.strip() for p in pieces if p and p.strip()]
    elif "\n" in raw:
        items = [p.strip() for p in raw.split("\n") if p.strip()]
    else:
        # 마커도 줄바꿈도 없는 산문 → 문장 단위 분리 후 짧은 조각 병합
        items = []
        pending = ""
        for part in _SENTENCE_END.split(raw):
            piece = part.strip()
            if not piece:
                continue
            piece = (pending + " " + piece).strip() if pending else piece
            pending = ""
            if items and len(piece) < min_len:
                items[-1] = f"{items[-1]} {piece}"
            elif len(piece) < min_len:
                pending = piece  # 첫 조각이 짧으면 다음 조각과 붙인다
            else:
                items.append(piece)
        if pending:
            if items:
                items[-1] = f"{items[-1]} {pending}"
            else:
                items.append(pending)

    return items


templates.env.filters["as_bullets"] = as_bullets


# ─────────────────────────────────────────────
# 유틸리티 함수
# ─────────────────────────────────────────────

def _parse_date_param(date_str: Optional[str]) -> date:
    if date_str:
        try:
            return datetime.strptime(date_str, "%Y-%m-%d").date()
        except ValueError:
            pass
    return date.today()


# ─────────────────────────────────────────────
# 웹 UI 라우터 (HTML)
# ─────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse, summary="오늘의 AI 뉴스 홈")
async def home(
    request: Request,
    date: Optional[str] = None,
):
    target_date = _parse_date_param(date)
    articles = supabase_db.get_articles_by_date(target_date)
    # Instinct 브리핑 카드는 전용 페이지(/instinct-briefing)에서만 보이도록 홈에서는 제외
    articles = [a for a in articles if a.source_name != supabase_db.BRIEFING_SOURCE_NAME]
    available_dates = supabase_db.get_available_dates()

    today_str = datetime.today().strftime("%Y-%m-%d")
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "articles": articles,
            "selected_date": target_date.isoformat(),
            "today": today_str,
            "available_dates": available_dates,
            "article_count": len(articles),
        },
    )


@app.get("/news", response_class=HTMLResponse, summary="날짜별 뉴스 아카이브")
async def news_archive(
    request: Request,
    date: Optional[str] = None,
):
    target_date = _parse_date_param(date)
    articles = supabase_db.get_articles_by_date(target_date)
    # 홈과 마찬가지로 Instinct 브리핑 카드는 아카이브에서도 제외 (전용 페이지에서만 표시)
    articles = [a for a in articles if a.source_name != supabase_db.BRIEFING_SOURCE_NAME]
    available_dates = supabase_db.get_available_dates()

    return templates.TemplateResponse(
        "news.html",
        {
            "request": request,
            "articles": articles,
            "selected_date": target_date.isoformat(),
            "available_dates": available_dates,
            "article_count": len(articles),
        },
    )


@app.get("/instinct-briefing", response_class=HTMLResponse, summary="Instinct 브리핑")
async def instinct_briefing(
    request: Request,
    date: Optional[str] = None,
):
    """POST /api/briefing으로 적재된 Instinct 브리핑 항목을 카테고리 섹션별 카드로 보여준다.

    ?date=YYYY-MM-DD (KST 적재일) 로 날짜를 고른다. 없거나 해당 날짜 항목이 없으면 최신 날짜.
    """
    # 날짜 목록은 collected_at만 가볍게 조회하고, 항목은 선택한 날짜 범위로 DB에서 거른다
    dates = supabase_db.get_briefing_dates()

    selected = None
    if date:
        try:
            selected = datetime.strptime(date, "%Y-%m-%d").date().isoformat()
        except ValueError:
            selected = None
    if selected not in dates:
        selected = dates[0] if dates else None

    articles = supabase_db.get_briefing_items_for_day(selected) if selected else []
    newer_date = older_date = None
    if selected:
        idx = dates.index(selected)
        newer_date = dates[idx - 1] if idx > 0 else None
        older_date = dates[idx + 1] if idx + 1 < len(dates) else None

    # ── 카드 분류: 오늘의 요약 / 카테고리 요약 / 일반 + 아침·저녁 에디션 ──
    # 판별 근거 (브리핑 에이전트의 기존 POST 규약, 별도 필드 불필요):
    #   URL 프래그먼트  #daily-YYYY-MM-DD         → 아침 오늘의 요약
    #                   #daily-YYYY-MM-DD-<slug>   → 아침 카테고리 요약
    #                   #evening-YYYY-MM-DD(-<slug>) → 저녁 (동일)
    #   제목 "(M/D 아침|저녁)" 꼬리표 → 요약 카드의 보조 판별
    #   일반 카드(실제 기사 URL)는 적재 시각(KST) 14시 기준으로 아침/저녁 추정
    # 프래그먼트 슬러그 → 카테고리 (요약 카드의 category 필드가 비어 있어도 섹션에 연결되도록)
    SLUG_TO_CATEGORY = {
        "feed": "LinkedIn AI 피드",
        "ai": "AI 뉴스·주식",
        "realestate": "국내 부동산",
        "sampro": "삼프로TV",
        "jobs": "채용 공고",
    }

    def _classify(a):
        frag = a.url.split("#", 1)[1] if a.url and "#" in a.url else ""
        m = re.match(r"^(daily|evening)-\d{4}-\d{2}-\d{2}(?:-(.+))?$", frag)
        if m:
            edition = "evening" if m.group(1) == "evening" else "morning"
            kind = "section_summary" if m.group(2) else "daily_summary"
            return kind, edition, m.group(2)
        title = (a.title or "").strip()
        tm = re.search(r"\(\d{1,2}/\d{1,2}\s*(아침|저녁)\)\s*$", title)
        if tm and "요약" in title:
            kind = "daily_summary" if title.startswith("오늘의 요약") else "section_summary"
            return kind, ("evening" if tm.group(1) == "저녁" else "morning"), None
        ref = a.collected_at or a.published_at
        kst_hour = (ref.hour + 9) % 24 if ref else 10
        return "item", ("morning" if kst_hour < 14 else "evening"), None

    EDITION_META = [
        ("evening", {"icon": "🌆", "label": "저녁 에디션", "time": "18:00"}),
        ("morning", {"icon": "🌅", "label": "아침 에디션", "time": "10:00"}),
    ]

    daily_summaries = {}  # edition -> card (articles는 최신순이라 첫 번째가 최신)
    buckets = {key: {} for key, _ in EDITION_META}  # edition -> category_title -> {"summary": card|None, "items": []}
    for a in articles:
        kind, edition, slug = _classify(a)
        if kind == "daily_summary":
            daily_summaries.setdefault(edition, a)
            continue
        # 카테고리 요약은 URL 슬러그가 정확한 분류 근거 (category 필드 누락 시에도 동작)
        if kind == "section_summary" and slug:
            cat_title = SLUG_TO_CATEGORY.get(slug, a.category or "기타")
        else:
            cat_title = a.category or "기타"
        bucket = buckets[edition].setdefault(cat_title, {"summary": None, "items": []})
        if kind == "section_summary":
            if bucket["summary"] is None:
                bucket["summary"] = a
        else:
            bucket["items"].append(a)

    # 에디션별 섹션 조립 (카테고리 고정 순서 + 기타 맨 뒤)
    editions = []
    pill_counts: dict = {}
    for ed_key, meta in EDITION_META:
        grouped = buckets[ed_key]
        sections = []
        for no, cat in enumerate(supabase_db.BRIEFING_CATEGORIES, start=1):
            bucket = grouped.pop(cat["title"], None)
            if bucket and (bucket["items"] or bucket["summary"]):
                sections.append({**cat, "no": no, "count": len(bucket["items"]),
                                 "summary": bucket["summary"], "cards": bucket["items"]})
                pill_counts[cat["key"]] = pill_counts.get(cat["key"], 0) + len(bucket["items"])
        for title in sorted(grouped):  # '기타' 및 정의 외 카테고리
            bucket = grouped[title]
            if not (bucket["items"] or bucket["summary"]):
                continue
            sections.append({
                "key": "etc", "title": title, "icon": "🗂️", "color": "#64748b",
                "no": len(sections) + 1, "count": len(bucket["items"]),
                "summary": bucket["summary"], "cards": bucket["items"],
            })
            pill_counts["etc"] = pill_counts.get("etc", 0) + len(bucket["items"])
        if sections:
            editions.append({"key": ed_key, **meta, "sections": sections,
                             "count": sum(s["count"] for s in sections)})

    # 필터 탭은 에디션을 가로질러 카테고리별로 표시
    pills = []
    for no, cat in enumerate(supabase_db.BRIEFING_CATEGORIES, start=1):
        if pill_counts.get(cat["key"]):
            pills.append({"key": cat["key"], "no": no, "title": cat["title"], "count": pill_counts[cat["key"]]})
    if pill_counts.get("etc"):
        pills.append({"key": "etc", "no": len(pills) + 1, "title": "기타", "count": pill_counts["etc"]})

    summary_heroes = [
        {"edition": ed_key, "icon": meta["icon"], "label": meta["label"], "card": daily_summaries[ed_key]}
        for ed_key, meta in EDITION_META
        if ed_key in daily_summaries
    ]

    # 선택된 KST 날짜를 라벨로 표시
    date_label = None
    if selected:
        kst = datetime.strptime(selected, "%Y-%m-%d")
        weekdays_ko = ["월", "화", "수", "목", "금", "토", "일"]
        date_label = f"{kst.year}년 {kst.month}월 {kst.day}일 {weekdays_ko[kst.weekday()]}요일"

    return templates.TemplateResponse(
        "instinct_briefing.html",
        {
            "request": request,
            "summary_heroes": summary_heroes,
            "editions": editions,
            "pills": pills,
            "date_label": date_label,
            "selected_date": selected or "",
            "available_dates": dates,
            "newer_date": newer_date,
            "older_date": older_date,
            "today": (datetime.utcnow() + timedelta(hours=9)).strftime("%Y-%m-%d"),
            "article_count": len(articles),
            "section_count": sum(len(e["sections"]) for e in editions),
        },
    )


@app.get("/briefing", response_class=HTMLResponse, summary="피클 브리핑 (모닝·이브닝 / AI·주식 / 부동산 / 경제방송 / 링크드인)")
async def morning_briefing(
    request: Request,
    date: Optional[str] = None,
):
    """저장소의 data/briefings/*.json 을 읽어 브리핑 페이지를 렌더링한다.

    date는 'YYYY-MM-DD'(모닝) 또는 'YYYY-MM-DD-evening'(이브닝).
    날짜만 주어졌을 때 그날 모닝이 없고 이브닝만 있으면 이브닝으로 연결한다.
    """
    dates = briefing_available_dates()

    selected = briefing_resolve_key(date, dates) if date else None

    # 요청 날짜에 브리핑이 없으면 가장 최신 브리핑으로 대체
    if selected not in dates:
        selected = dates[0] if dates else None

    briefing = load_briefing(selected) if selected else None

    newer_date = None
    older_date = None
    sibling = None
    sibling_label = None
    if selected and selected in dates:
        idx = dates.index(selected)
        newer_date = dates[idx - 1] if idx > 0 else None
        older_date = dates[idx + 1] if idx + 1 < len(dates) else None

        # 같은 날짜에 모닝·이브닝이 모두 있으면 서로 오갈 수 있게 한다
        sibling = briefing_sibling_key(selected, dates)
        if sibling:
            sibling_label = "모닝" if briefing and briefing["edition"] == "evening" else "이브닝"

    return templates.TemplateResponse(
        "briefing.html",
        {
            "request": request,
            "briefing": briefing,
            "selected_date": selected or "",
            "available_dates": dates,
            "date_options": [briefing_date_option(d) for d in dates[:10]],
            "newer_date": newer_date,
            "older_date": older_date,
            "sibling_date": sibling,
            "sibling_label": sibling_label,
            # 날짜 선택기 max 값 — Vercel(UTC)에서도 한국 날짜 기준으로 계산한다
            "today": (datetime.utcnow() + timedelta(hours=9)).strftime("%Y-%m-%d"),
        },
    )


# ─────────────────────────────────────────────
# REST API 라우터 (JSON)
# ─────────────────────────────────────────────

@app.get("/health", summary="서버 헬스체크")
async def health_check():
    return {"status": "ok", "timestamp": datetime.utcnow().isoformat()}


@app.get("/debug", summary="배포 환경 디버그")
async def debug_info():
    """Vercel 배포 환경 진단용 엔드포인트."""
    db_test = None
    db_error = None
    try:
        client = supabase_db.get_client()
        result = client.table("ainewsletter_items").select("id").limit(1).execute()
        db_test = f"OK (rows: {len(result.data)})"
    except Exception as e:
        db_error = f"{type(e).__name__}: {str(e)[:300]}"

    return {
        "base_dir": BASE_DIR,
        "templates_dir_exists": os.path.isdir(TEMPLATES_DIR),
        "static_dir_exists": os.path.isdir(STATIC_DIR),
        "supabase_url_set": bool(os.getenv("SUPABASE_URL")),
        "supabase_key_set": bool(os.getenv("SUPABASE_ANON_KEY")),
        "openrouter_key_set": bool(os.getenv("OPENROUTER_API_KEY")),
        "db_test": db_test,
        "db_error": db_error,
    }


@app.get("/api/articles", summary="기사 목록 조회 (JSON)")
async def get_articles(date: Optional[str] = None):
    target_date = _parse_date_param(date)
    articles = supabase_db.get_articles_by_date(target_date)

    return {
        "date": target_date.isoformat(),
        "total": len(articles),
        "articles": [
            {
                "id": a.id,
                "title": a.title,
                "url": a.url,
                "source_name": a.source_name,
                "published_at": a.published_at.isoformat() if a.published_at else None,
                "collected_at": a.collected_at.isoformat() if a.collected_at else None,
                "summary_ko": a.summary_ko,
                "is_summarized": a.is_summarized,
            }
            for a in articles
        ],
    }


@app.post("/api/collect", summary="뉴스 수집 수동 트리거")
async def trigger_collection():
    if is_collecting():
        raise HTTPException(
            status_code=409,
            detail="이미 수집이 진행 중입니다. 완료 후 다시 시도하세요.",
        )

    from app.scheduler import _async_collection_pipeline

    try:
        result = await _async_collection_pipeline()
        return {"status": "completed", "result": result}
    except Exception as e:
        logger.error(f"수집 오류: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))



def _verify_cron_secret(request: Request):
    """Vercel Cron Secret 인증 헬퍼. CRON_SECRET 환경변수가 설정된 경우 검증한다."""
    cron_secret = os.getenv("CRON_SECRET", "")
    if cron_secret:
        auth_header = request.headers.get("authorization", "")
        if auth_header != f"Bearer {cron_secret}":
            raise HTTPException(status_code=401, detail="Unauthorized")


@app.get("/api/cron/collect", summary="Vercel Cron — 매일 오전 7시(KST) RSS 수집")
async def cron_collect(request: Request):
    """Vercel Cron Job에서 호출 (UTC 22:00 = KST 07:00). RSS 수집만 실행한다."""
    _verify_cron_secret(request)

    import asyncio
    from app.crawler import fetch_all_feeds

    try:
        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(None, fetch_all_feeds)
        logger.info(f"크론 수집 완료: {result}")
        return {"status": "completed", "result": result}
    except Exception as e:
        logger.error(f"크론 수집 오류: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))



@app.get("/api/stats", summary="수집 통계 조회")
async def get_stats():
    return supabase_db.get_stats()


@app.post("/api/scrap", summary="기사 스크랩 요청 (큐 추가)")
async def scrap_article(request: Request):
    """기사를 스크랩 상태로 마킹하고 Obsidian 저장 큐에 추가한다."""
    data = await request.json()
    url = (data.get("url") or "").strip()
    title = (data.get("title") or "").strip()
    source_name = (data.get("source_name") or "").strip()

    if not url or not (url.startswith("http://") or url.startswith("https://")):
        raise HTTPException(status_code=400, detail="유효하지 않은 URL입니다")

    try:
        # 원문 전문이 저장된 항목(Instinct 브리핑 등)은 큐에 함께 실어 보낸다.
        # full_text 컬럼 마이그레이션 전이라도 스크랩은 동작해야 하므로 조회 실패는 무시한다.
        try:
            full_text = supabase_db.get_article_full_text(url)
        except Exception:
            full_text = None
        supabase_db.mark_article_scrapped(url)
        queue_id = supabase_db.enqueue_scrap(url, title, source_name, content=full_text)
        return {
            "status": "ok",
            "queued": queue_id is not None,
            "message": "스크랩이 예약되었습니다. MacBook이 켜져 있으면 곧 Obsidian에 저장됩니다.",
        }
    except Exception as e:
        logger.error(f"스크랩 오류: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/scrap/pending", summary="미처리 스크랩 큐 조회 (에이전트용)")
async def get_pending_scraps(request: Request):
    """obsidian_agent가 폴링하는 엔드포인트."""
    _verify_cron_secret(request)
    items = supabase_db.get_pending_scraps()
    return {"items": items}


@app.post("/api/scrap/done", summary="스크랩 처리 완료 보고 (에이전트용)")
async def mark_scrap_done(request: Request):
    """obsidian_agent가 처리 완료 후 호출."""
    _verify_cron_secret(request)
    data = await request.json()
    queue_id = data.get("id")
    success = data.get("success", True)
    error_message = data.get("error_message")

    if not queue_id:
        raise HTTPException(status_code=400, detail="id 필수")

    supabase_db.complete_scrap(queue_id, success, error_message)
    return {"status": "ok"}


@app.post("/api/briefing", summary="Instinct 아침 브리핑 항목 추가 (에이전트용)")
async def add_briefing(request: Request):
    """Instinct 에이전트가 생성한 아침 브리핑 항목을 기사로 적재한다.

    body: {
        "date": "2026-11-21",           # 선택(참고용)
        "items": [
            {"title": str, "url": str, "summary": str, "fulltext": str?},
            ...
        ]
    }
    항목은 source_name="Instinct 브리핑"으로 저장되어 홈/아카이브 카드에 자연스럽게 표시된다.
    """
    _verify_cron_secret(request)
    data = await request.json()
    items = data.get("items")
    if not isinstance(items, list) or not items:
        raise HTTPException(status_code=400, detail="items 배열이 필요합니다")
    if len(items) > 100:
        raise HTTPException(status_code=400, detail="items는 한 번에 최대 100개까지 가능합니다")

    inserted = 0
    skipped: list = []
    errors: list = []
    for raw in items:
        title = (raw.get("title") or "").strip()
        url = (raw.get("url") or "").strip()
        summary = (raw.get("summary") or "").strip()
        fulltext = (raw.get("fulltext") or "").strip() or None
        category = (raw.get("category") or "").strip() or None  # 보낸 값을 그대로 저장 (미정의 값도 유지)
        if not title or not (url.startswith("http://") or url.startswith("https://")):
            skipped.append(url or title or "(제목 없음)")
            continue
        try:
            if supabase_db.url_exists(url):
                skipped.append(url)
                continue
            row = supabase_db.save_briefing_item(
                title=title,
                url=url,
                summary=summary,
                full_text=fulltext,
                source_url=data.get("source_url"),
                category=category,
            )
            if row:
                inserted += 1
        except Exception as e:
            logger.error(f"브리핑 항목 저장 실패: {url} — {e}")
            errors.append(url)

    return {"status": "ok", "inserted": inserted, "skipped": skipped, "errors": errors}


@app.post("/api/briefing/category", summary="브리핑 항목 카테고리 백필 (에이전트용)")
async def backfill_briefing_category(request: Request):
    """이미 저장된 Instinct 브리핑 항목의 category를 갱신한다.

    body: {
        "updates": [
            {"url": str, "category": str},   # 보낸 값을 그대로 저장, null이면 미분류
            ...
        ]
    }
    """
    _verify_cron_secret(request)
    data = await request.json()
    updates = data.get("updates")
    if not isinstance(updates, list) or not updates:
        raise HTTPException(status_code=400, detail="updates 배열이 필요합니다")
    if len(updates) > 200:
        raise HTTPException(status_code=400, detail="updates는 한 번에 최대 200개까지 가능합니다")

    updated = 0
    skipped: list = []
    for raw in updates:
        url = (raw.get("url") or "").strip()
        category = raw.get("category")
        category = (category or "").strip() or None if isinstance(category, str) or category is None else None
        if not url:
            skipped.append("(url 없음)")
            continue
        try:
            updated += supabase_db.set_briefing_category(url, category)
        except Exception as e:
            logger.error(f"카테고리 백필 실패: {url} — {e}")
            skipped.append(url)

    return {"status": "ok", "updated": updated, "skipped": skipped}


@app.post("/api/briefing/update", summary="브리핑 항목 내용 정정 (에이전트용)")
async def update_briefing(request: Request):
    """이미 저장된 Instinct 브리핑 항목의 제목/요약/원문을 URL 기준으로 갱신한다.

    body: {
        "updates": [
            {"url": str, "title": str?, "summary": str?, "fulltext": str?},
            ...
        ]
    }
    url은 필수이며, 나머지 필드 중 하나 이상이 있어야 한다. 없는 필드는 기존 값을 유지한다.
    """
    _verify_cron_secret(request)
    data = await request.json()
    updates = data.get("updates")
    if not isinstance(updates, list) or not updates:
        raise HTTPException(status_code=400, detail="updates 배열이 필요합니다")
    if len(updates) > 200:
        raise HTTPException(status_code=400, detail="updates는 한 번에 최대 200개까지 가능합니다")

    updated = 0
    skipped: list = []
    for raw in updates:
        url = (raw.get("url") or "").strip()
        if not url:
            skipped.append("(url 없음)")
            continue

        fields: dict = {}
        title = (raw.get("title") or "").strip()
        if title:
            fields["title"] = title
        summary = (raw.get("summary") or "").strip()
        if summary:
            # save_briefing_item과 동일한 규칙: summary_ko에 전체, description에는 200자 미리보기
            fields["summary_ko"] = summary
            fields["description"] = (summary[:200] + "...") if len(summary) > 200 else summary
        fulltext = (raw.get("fulltext") or "").strip()
        if fulltext:
            fields["full_text"] = fulltext

        if not fields:
            skipped.append(url)
            continue
        try:
            updated += supabase_db.update_briefing_item(url, fields)
        except Exception as e:
            logger.error(f"브리핑 항목 정정 실패: {url} — {e}")
            skipped.append(url)

    return {"status": "ok", "updated": updated, "skipped": skipped}
