"""FastAPI local dashboard application for Job Radar."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from job_radar.collectors.pipeline import run_manual_scan
from job_radar.config import get_db_path, get_exports_dir, load_settings
from job_radar.database import JobRepository, LockBusyError, init_db, open_connection
from job_radar.dossier import (
    build_dossier_router,
    test_dossier_connection,
    write_dossier_portal_config,
)
from job_radar.exports import export_atom, export_csv, export_json, export_rss
from job_radar.security.certs import ensure_local_certificates, get_cert_status
from job_radar.security.tokens import ensure_dossier_token, rotate_dossier_token

_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def create_dashboard_app(db_path: Path | None = None) -> FastAPI:
    app = FastAPI(title="Job Radar Dashboard", version="0.1.0")
    templates = Jinja2Templates(directory=str(_TEMPLATES_DIR))

    def _get_conn():
        resolved = init_db(db_path or get_db_path())
        return open_connection(resolved)

    # Also mount /dossier/* on localhost dashboard app for local testing
    app.include_router(build_dossier_router(db_path))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ─── Screens ─────────────────────────────────────────────────────────────

    @app.get("/", response_class=HTMLResponse)
    def overview_page(request: Request) -> HTMLResponse:
        conn = _get_conn()
        try:
            repo = JobRepository(conn)
            stats = repo.get_overview_stats()
            recent_scans = repo.list_recent_scans(limit=10)
            sources = repo.list_sources()
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "overview.html",
            {
                "active_tab": "overview",
                "stats": stats,
                "recent_scans": recent_scans,
                "sources": sources,
            },
        )

    @app.get("/jobs", response_class=HTMLResponse)
    def jobs_page(
        request: Request,
        category: str = Query(default=""),
        city: str = Query(default=""),
        remote_only: bool = Query(default=False),
        india_only: bool = Query(default=False),
        experience_max: str = Query(default=""),
        posted_within_days: str = Query(default=""),
        min_score: str = Query(default=""),
        company: str = Query(default=""),
        source: str = Query(default=""),
        status: str = Query(default=""),
        q: str = Query(default=""),
    ) -> HTMLResponse:
        exp_val = float(experience_max) if experience_max.strip() else None
        days_val = int(posted_within_days) if posted_within_days.strip() else None
        score_val = float(min_score) if min_score.strip() else None

        conn = _get_conn()
        try:
            repo = JobRepository(conn)
            jobs = repo.query_jobs(
                category=category.strip() or None,
                city=city.strip() or None,
                remote_only=remote_only,
                india_only=india_only,
                experience_max=exp_val,
                posted_within_days=days_val,
                min_score=score_val,
                company=company.strip() or None,
                source=source.strip() or None,
                status=status.strip() or None,
                search_text=q.strip() or None,
                limit=150,
            )
            sources_list = sorted(
                {s["adapter"] for s in repo.list_sources() if s.get("adapter")}
            )
        finally:
            conn.close()

        return templates.TemplateResponse(
            request,
            "jobs.html",
            {
                "active_tab": "jobs",
                "jobs": jobs,
                "sources_list": sources_list,
                "filters": {
                    "category": category,
                    "city": city,
                    "remote_only": remote_only,
                    "india_only": india_only,
                    "experience_max": experience_max,
                    "posted_within_days": posted_within_days,
                    "min_score": min_score,
                    "company": company,
                    "source": source,
                    "status": status,
                    "q": q,
                },
            },
        )

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def job_detail_page(request: Request, job_id: int) -> HTMLResponse:
        conn = _get_conn()
        try:
            repo = JobRepository(conn)
            job = repo.get_job_detail(job_id)
        finally:
            conn.close()
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        return templates.TemplateResponse(
            request,
            "job_detail.html",
            {"active_tab": "jobs", "job": job},
        )

    @app.get("/saved", response_class=HTMLResponse)
    def saved_page(request: Request) -> HTMLResponse:
        conn = _get_conn()
        try:
            repo = JobRepository(conn)
            saved_jobs = repo.query_jobs(saved_only=True, exclude_expired=False, limit=200)
            dismissed_jobs = repo.query_jobs(dismissed_only=True, exclude_expired=False, limit=200)
        finally:
            conn.close()
        return templates.TemplateResponse(
            request,
            "saved.html",
            {
                "active_tab": "saved",
                "saved_jobs": saved_jobs,
                "dismissed_jobs": dismissed_jobs,
            },
        )

    @app.get("/dossier-setup", response_class=HTMLResponse)
    def dossier_page(request: Request) -> HTMLResponse:
        cfg = load_settings()
        token = ensure_dossier_token()
        cert_status = get_cert_status()
        if not cert_status.exists:
            cert_status = ensure_local_certificates(extra_hosts=[cfg.dossier.dossier_target_host])

        config_path = get_exports_dir() / "dossier-job-radar.json"
        if not config_path.exists():
            write_dossier_portal_config(config_path, cfg.dossier)

        feed_url = (
            f"https://{cfg.dossier.dossier_target_host}:{cfg.dossier.feed_https_port}/dossier/feed.xml"
        )

        conn = _get_conn()
        try:
            repo = JobRepository(conn)
            d_stats = repo.get_dossier_stats()
            matched_preview = len(repo.query_jobs(india_only=True, limit=500))
        finally:
            conn.close()

        return templates.TemplateResponse(
            request,
            "dossier.html",
            {
                "active_tab": "dossier",
                "cfg": cfg.dossier,
                "feed_url": feed_url,
                "config_path": str(config_path),
                "cert_status": cert_status,
                "token": token,
                "token_masked": f"{token[:6]}...{token[-4:]}" if len(token) > 10 else "***",
                "d_stats": d_stats,
                "matched_preview": matched_preview,
            },
        )

    # ─── Interactive Actions ─────────────────────────────────────────────────

    @app.post("/jobs/{job_id}/save")
    def action_save_job(job_id: int, next_url: str = Form(default="/jobs")) -> RedirectResponse:
        conn = _get_conn()
        try:
            JobRepository(conn).save_job(job_id)
        finally:
            conn.close()
        return RedirectResponse(url=next_url, status_code=303)

    @app.post("/jobs/{job_id}/unsave")
    def action_unsave_job(job_id: int, next_url: str = Form(default="/saved")) -> RedirectResponse:
        conn = _get_conn()
        try:
            JobRepository(conn).unsave_job(job_id)
        finally:
            conn.close()
        return RedirectResponse(url=next_url, status_code=303)

    @app.post("/jobs/{job_id}/dismiss")
    def action_dismiss_job(job_id: int, next_url: str = Form(default="/jobs")) -> RedirectResponse:
        conn = _get_conn()
        try:
            JobRepository(conn).dismiss_job(job_id)
        finally:
            conn.close()
        return RedirectResponse(url=next_url, status_code=303)

    @app.post("/jobs/{job_id}/restore")
    def action_restore_job(job_id: int, next_url: str = Form(default="/saved")) -> RedirectResponse:
        conn = _get_conn()
        try:
            JobRepository(conn).restore_job(job_id)
        finally:
            conn.close()
        return RedirectResponse(url=next_url, status_code=303)

    @app.post("/api/scan")
    async def api_trigger_scan() -> JSONResponse:
        try:
            summary = await asyncio.to_thread(run_manual_scan, db_path=db_path)
            return JSONResponse(
                {
                    "ok": True,
                    "scan_id": summary.scan_id,
                    "status": summary.status,
                    "jobs_discovered": summary.jobs_discovered,
                    "jobs_new": summary.jobs_new,
                    "jobs_updated": summary.jobs_updated,
                    "sources_succeeded": summary.sources_succeeded,
                    "sources_failed": summary.sources_failed,
                }
            )
        except LockBusyError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=409)

    # ─── Exports ─────────────────────────────────────────────────────────────

    @app.get("/api/export/{fmt}")
    def api_export(
        fmt: str,
        category: str = Query(default=""),
        city: str = Query(default=""),
        remote_only: bool = Query(default=False),
        india_only: bool = Query(default=False),
        min_score: float | None = Query(default=None),
        q: str = Query(default=""),
        limit: int = Query(default=500, ge=1, le=5000),
    ) -> Response:
        conn = _get_conn()
        try:
            jobs = JobRepository(conn).query_jobs(
                category=category.strip() or None,
                city=city.strip() or None,
                remote_only=remote_only,
                india_only=india_only,
                min_score=min_score,
                search_text=q.strip() or None,
                limit=limit,
            )
        finally:
            conn.close()

        fmt_lower = fmt.lower()
        if fmt_lower == "csv":
            return Response(
                content=export_csv(jobs),
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="job-radar-jobs.csv"'},
            )
        if fmt_lower == "json":
            return Response(
                content=export_json(jobs),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": 'attachment; filename="job-radar-jobs.json"'},
            )
        if fmt_lower == "rss":
            return Response(
                content=export_rss(jobs),
                media_type="application/rss+xml; charset=utf-8",
            )
        if fmt_lower == "atom":
            return Response(
                content=export_atom(jobs),
                media_type="application/atom+xml; charset=utf-8",
            )
        raise HTTPException(status_code=400, detail=f"Unsupported export format: {fmt}")

    # ─── Dossier Setup API ───────────────────────────────────────────────────

    @app.post("/api/dossier/generate-config")
    def api_dossier_generate_config() -> JSONResponse:
        cfg = load_settings()
        path = write_dossier_portal_config(dossier_cfg=cfg.dossier)
        return JSONResponse({"ok": True, "path": str(path)})

    @app.get("/api/dossier/download-config")
    def api_dossier_download_config() -> FileResponse:
        path = get_exports_dir() / "dossier-job-radar.json"
        if not path.exists():
            write_dossier_portal_config(path)
        return FileResponse(
            path=str(path),
            filename="dossier-job-radar.json",
            media_type="application/json",
        )

    @app.post("/api/dossier/rotate-token")
    def api_dossier_rotate_token() -> JSONResponse:
        new_token = rotate_dossier_token()
        return JSONResponse({"ok": True, "token": new_token})

    @app.post("/api/dossier/test-feed")
    async def api_dossier_test_feed(
        keywords: str = Query(default=""),
        place: str = Query(default=""),
    ) -> JSONResponse:
        cfg = load_settings()
        local_http = f"http://{cfg.app.dashboard_host}:{cfg.app.dashboard_port}"
        res = await asyncio.to_thread(
            test_dossier_connection,
            feed_base_url=local_http,
            keywords=keywords,
            place=place,
            country="in",
        )
        return JSONResponse(
            {
                "ok": res.ok,
                "feed_url": res.feed_url,
                "auth_enforced": res.auth_enforced,
                "auth_succeeded": res.auth_succeeded,
                "rss_valid": res.rss_valid,
                "items_returned": res.items_returned,
                "guids_unique": res.guids_unique,
                "dossier_reachable": res.dossier_reachable,
                "dossier_status": res.dossier_status,
                "message": res.message,
                "sample_titles": res.sample_titles,
            }
        )

    @app.post("/api/dossier/test-https")
    async def api_dossier_test_https() -> JSONResponse:
        cfg = load_settings()
        https_base = f"https://127.0.0.1:{cfg.dossier.feed_https_port}"
        res = await asyncio.to_thread(
            test_dossier_connection,
            feed_base_url=https_base,
            country="in",
        )
        return JSONResponse(
            {
                "ok": res.ok,
                "https_ok": res.https_ok,
                "feed_url": res.feed_url,
                "auth_enforced": res.auth_enforced,
                "auth_succeeded": res.auth_succeeded,
                "rss_valid": res.rss_valid,
                "items_returned": res.items_returned,
                "dossier_reachable": res.dossier_reachable,
                "dossier_status": res.dossier_status,
                "message": res.message,
            }
        )

    @app.get("/api/jobs")
    def api_list_jobs(
        category: str | None = None,
        limit: int = Query(default=50, ge=1, le=500),
    ) -> dict[str, Any]:
        conn = _get_conn()
        try:
            jobs = JobRepository(conn).query_jobs(category=category, limit=limit)
        finally:
            conn.close()
        return {"count": len(jobs), "jobs": jobs}

    return app
