"""Dual-listener runner: localhost dashboard (HTTP) + LAN/Docker Dossier feed (HTTPS)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import uvicorn

from job_radar.config import get_db_path, load_settings
from job_radar.dashboard.app import create_dashboard_app
from job_radar.dossier.router import create_dossier_feed_app
from job_radar.security.certs import ensure_local_certificates
from job_radar.security.tokens import ensure_dossier_token


async def serve_dashboard_and_dossier_async(
    *,
    host: str | None = None,
    port: int | None = None,
    enable_https_feed: bool = True,
    https_host: str | None = None,
    https_port: int | None = None,
    db_path: Path | None = None,
) -> None:
    cfg = load_settings()
    dash_host = host or cfg.app.dashboard_host
    dash_port = port or cfg.app.dashboard_port
    feed_host = https_host or cfg.dossier.feed_bind_host
    feed_port = https_port or cfg.dossier.feed_https_port

    ensure_dossier_token()
    dashboard_app = create_dashboard_app(db_path=db_path or get_db_path())

    servers: list[uvicorn.Server] = []

    dash_config = uvicorn.Config(
        dashboard_app,
        host=dash_host,
        port=dash_port,
        log_level="info",
        access_log=False,
    )
    servers.append(uvicorn.Server(dash_config))

    if enable_https_feed:
        cert_status = ensure_local_certificates(extra_hosts=[cfg.dossier.dossier_target_host])
        if not cert_status.keys_acl_ok:
            raise PermissionError(
                f"Refusing to start HTTPS server with insecure private key ACL: {cert_status.keys_acl_message}"
            )
        dossier_app = create_dossier_feed_app(db_path=db_path or get_db_path())
        feed_config = uvicorn.Config(
            dossier_app,
            host=feed_host,
            port=feed_port,
            ssl_certfile=cert_status.server_cert_path,
            ssl_keyfile=cert_status.server_key_path,
            log_level="info",
            access_log=False,
        )
        servers.append(uvicorn.Server(feed_config))

    await asyncio.gather(*(s.serve() for s in servers))


def run_dashboard_server(
    *,
    host: str | None = None,
    port: int | None = None,
    enable_https_feed: bool = True,
    https_port: int | None = None,
) -> None:
    asyncio.run(
        serve_dashboard_and_dossier_async(
            host=host,
            port=port,
            enable_https_feed=enable_https_feed,
            https_port=https_port,
        )
    )
