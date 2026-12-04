"""Authenticated query-aware RSS 2.0 endpoint for Dossier custom portal ingestion."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Response

from job_radar.config import get_db_path, load_settings
from job_radar.database import JobRepository, init_db, open_connection
from job_radar.exports import export_rss
from job_radar.security.tokens import ensure_dossier_token, verify_bearer_token

logger = logging.getLogger("job_radar.dossier")

_POSTED_WITHIN_DAYS: dict[str, int | None] = {
    "": None,
    "any": None,
    "day": 1,
    "1d": 1,
    "3days": 3,
    "week": 7,
    "month": 30,
}


def build_dossier_router(db_path: Path | None = None) -> APIRouter:
    router = APIRouter(prefix="/dossier", tags=["dossier"])

    @router.get("/health")
    def dossier_health() -> dict[str, str]:
        return {"status": "ok", "service": "job-radar-dossier-feed"}

    @router.get("/feed.xml")
    def dossier_feed(
        keywords: str = Query(default="", max_length=200),
        place: str = Query(default="", max_length=200),
        country: str = Query(default="", max_length=16),
        postedWithin: str = Query(default="", max_length=20),
        remoteOnly: str = Query(default="", max_length=16),
        category: str = Query(default="", max_length=32),
        minScore: float | None = Query(default=None, ge=0.0, le=100.0),
        limit: int | None = Query(default=None, ge=1, le=500),
        authorization: str | None = Header(default=None),
    ) -> Response:
        ensure_dossier_token()
        if not verify_bearer_token(authorization):
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: valid Authorization: Bearer <token> header required.",
                headers={"WWW-Authenticate": "Bearer"},
            )

        cfg = load_settings()
        effective_limit = limit or cfg.dossier.max_feed_items
        days = _POSTED_WITHIN_DAYS.get(postedWithin.strip().lower())
        is_remote_only = remoteOnly.strip().lower() in ("true", "1", "yes")
        country_clean = country.strip().lower()
        india_only = country_clean == "in"

        resolved_db = init_db(db_path or get_db_path())
        conn = open_connection(resolved_db)
        try:
            repo = JobRepository(conn)
            jobs = repo.query_jobs(
                category=category.strip() or None,
                city=place.strip() or None,
                remote_only=is_remote_only,
                india_only=india_only,
                posted_within_days=days,
                min_score=minScore,
                search_text=keywords.strip() or None,
                limit=effective_limit,
            )
            query_summary = (
                f"kw={keywords!r} place={place!r} country={country!r} "
                f"postedWithin={postedWithin!r} remoteOnly={is_remote_only}"
            )
            repo.log_dossier_request(
                query_summary=query_summary,
                jobs_returned=len(jobs),
                status_code=200,
            )
        finally:
            conn.close()

        feed_url = f"https://{cfg.dossier.dossier_target_host}:{cfg.dossier.feed_https_port}/dossier/feed.xml"
        xml_text = export_rss(
            jobs,
            title=cfg.dossier.portal_name,
            link=feed_url,
            description="Query-filtered Indian technology job postings from Job Radar.",
        )
        return Response(
            content=xml_text,
            media_type="application/rss+xml; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    return router


def create_dossier_feed_app(db_path: Path | None = None) -> FastAPI:
    """Minimal FastAPI app exposing ONLY the Dossier feed endpoints (for LAN/Docker HTTPS)."""
    app = FastAPI(
        title="Job Radar Dossier Feed",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.include_router(build_dossier_router(db_path))
    return app
