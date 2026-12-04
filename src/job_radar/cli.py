"""Job Radar CLI implemented with Typer and Rich."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from job_radar.adapters.email_alerts import EmailAlertAdapter
from job_radar.collectors.pipeline import (
    run_manual_scan,
    validate_configured_sources,
)
from job_radar.config import (
    get_data_dir,
    get_exports_dir,
    get_project_root,
    load_companies,
    load_profiles,
    load_settings,
)
from job_radar.dashboard.server import run_dashboard_server
from job_radar.database import JobRepository, LockBusyError, init_db, open_connection
from job_radar.dossier import test_dossier_connection, write_dossier_portal_config
from job_radar.exports import export_atom, export_csv, export_json, export_rss
from job_radar.logging_utils import configure_logging, redirect_headless_stdio
from job_radar.scheduler import run_startup_check
from job_radar.scoring import score_and_classify_job
from job_radar.security.certs import ensure_local_certificates, get_cert_status
from job_radar.security.tokens import ensure_dossier_token, rotate_dossier_token
from job_radar.security.windows_acl import verify_acl_restricted

app = typer.Typer(
    name="job-radar",
    help="Self-hosted Indian job discovery engine with native Dossier integration (Windows 11).",
    no_args_is_help=True,
)
sources_app = typer.Typer(help="Inspect and validate configured job sources.")
dossier_app = typer.Typer(help="Manage and verify Dossier integration.")
app.add_typer(sources_app, name="sources")
app.add_typer(dossier_app, name="dossier")

console = Console()


@app.callback()
def main_callback() -> None:
    configure_logging()


@app.command()
def startup() -> None:
    """Evaluate actual Windows boot time (IST >= 09:00) and run once-per-day startup scan."""
    import logging

    log_path = redirect_headless_stdio("startup.log")
    configure_logging(log_filename="startup.log")
    sched_logger = logging.getLogger("job_radar.scheduler")

    try:
        decision = run_startup_check()
    except Exception as exc:
        sched_logger.exception("Unhandled error in `job-radar startup`: %s", exc)
        console.print(f"[red]Startup check failed:[/red] {exc} (details logged to {log_path})")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold]Startup check[/bold]: action={decision.action} | "
        f"boot_ist={decision.boot_time_ist.strftime('%Y-%m-%d %H:%M:%S %Z')} | "
        f"date={decision.ist_date}"
    )
    console.print(decision.reason)
    if decision.action == "network_unavailable":
        raise typer.Exit(code=4)
    if decision.action == "failed":
        raise typer.Exit(code=2)
    if decision.scan_summary:
        s = decision.scan_summary
        console.print(
            f"Scan #{s.scan_id} ({s.status}): {s.jobs_discovered} discovered, "
            f"{s.jobs_new} new, {s.jobs_updated} updated, "
            f"{s.sources_succeeded}/{s.sources_total} sources succeeded."
        )
        if s.status == "failed":
            raise typer.Exit(code=2)


@app.command()
def scan(
    force: bool = typer.Option(False, "--force", help="Run manual scan ignoring startup schedule."),
) -> None:
    """Run a manual job discovery scan across all enabled sources."""
    try:
        summary = run_manual_scan(force=force)
    except LockBusyError as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise typer.Exit(code=3) from exc

    console.print(
        f"[bold]Scan #{summary.scan_id} ({summary.status})[/bold]: "
        f"{summary.jobs_discovered} discovered, {summary.jobs_new} new, "
        f"{summary.jobs_updated} updated, {summary.jobs_expired} expired "
        f"({summary.sources_succeeded}/{summary.sources_total} sources ok)."
    )
    if summary.errors:
        console.print(f"[yellow]Errors ({len(summary.errors)}):[/yellow]")
        for err in summary.errors[:10]:
            console.print(f"  - {err}")
    if summary.status == "failed":
        raise typer.Exit(code=2)


@app.command("import-emails")
def import_emails(
    path: Path = typer.Argument(..., exists=True, help="Path to a .eml file or directory of .eml files."),
) -> None:
    """Import job-alert emails (.eml) from portals without public APIs."""
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    cfg = load_settings()
    prof_cfg = load_profiles()
    ist_date = datetime.now(UTC).astimezone(ZoneInfo(cfg.app.timezone)).date().isoformat()
    resolved_db = init_db()
    conn = open_connection(resolved_db)
    try:
        repo = JobRepository(conn)
        adapter = EmailAlertAdapter(eml_path=path)
        scan_id = repo.create_scan_run(
            trigger_type="email_import",
            ist_date=ist_date,
            counts_as_daily_attempt=False,
            status="running",
        )
        res = asyncio.run(adapter.discover_jobs())
        new_count = 0
        upd_count = 0
        for job in res.jobs:
            scored = score_and_classify_job(job, prof_cfg)
            _, act = repo.upsert_job(scored, source_key=res.source_key, scan_id=scan_id)
            if act == "NEW":
                new_count += 1
            elif act == "UPDATED":
                upd_count += 1
        repo.finish_scan_run(
            scan_id,
            status="completed",
            sources_total=1,
            sources_succeeded=1,
            sources_failed=0,
            jobs_discovered=len(res.jobs),
            jobs_new=new_count,
            jobs_updated=upd_count,
            jobs_expired=0,
        )
        console.print(
            f"[green]Imported {len(res.jobs)} job(s)[/green] ({new_count} new, {upd_count} updated) from {path}."
        )
    finally:
        conn.close()


@app.command()
def status() -> None:
    """Show database, storage, and latest scan status."""
    cfg = load_settings()
    data_dir = get_data_dir()
    db_path = init_db()
    conn = open_connection(db_path)
    try:
        repo = JobRepository(conn)
        stats = repo.get_overview_stats()
    finally:
        conn.close()

    console.print("[bold]Job Radar Status[/bold]")
    console.print(f"  Data directory : {data_dir}")
    console.print(f"  SQLite DB      : {db_path}")
    console.print(f"  Dashboard URL  : http://{cfg.app.dashboard_host}:{cfg.app.dashboard_port}")
    console.print(f"  Total active   : {stats['total_jobs']} (New 24h: {stats['new_today']}, Saved: {stats['saved_count']})")
    console.print(
        f"  Categories     : SDE={stats['by_category'].get('sde', 0)}, "
        f"AI/ML={stats['by_category'].get('aiml', 0)}, "
        f"DataScience={stats['by_category'].get('datascience', 0)}"
    )
    if stats["last_scan"]:
        ls = stats["last_scan"]
        console.print(
            f"  Last scan      : #{ls['id']} [{ls['trigger_type']}] {ls['status']} on {ls['ist_date']} "
            f"({ls['jobs_discovered']} discovered, {ls['jobs_new']} new)"
        )
    else:
        console.print("  Last scan      : None yet")


@sources_app.callback(invoke_without_command=True)
def sources_list(ctx: typer.Context) -> None:
    """List configured companies (enabled and disabled) and source health."""
    if ctx.invoked_subcommand is not None:
        return
    reg = load_companies()
    table = Table(title=f"Configured Job Sources ({len(reg.companies)} boards)")
    table.add_column("Company")
    table.add_column("Provider")
    table.add_column("Board ID")
    table.add_column("Country")
    table.add_column("Enabled")
    table.add_column("Last Checked")
    table.add_column("Notes")
    for c in reg.companies:
        table.add_row(
            c.name,
            c.ats_provider,
            c.board_identifier,
            c.country,
            "yes" if c.enabled else "no (disabled)",
            c.date_last_checked,
            c.notes or "",
        )
    console.print(table)


@sources_app.command("validate")
def sources_validate() -> None:
    """Validate all enabled configured company boards against live public endpoints."""
    report = asyncio.run(validate_configured_sources())
    results = report["results"]
    disabled = report["disabled"]
    provider_summary = report["provider_summary"]

    table = Table(title=f"Live Source Validation ({report['checked_at']})")
    table.add_column("Source Key")
    table.add_column("Company")
    table.add_column("Status")
    table.add_column("HTTP")
    table.add_column("Jobs")
    table.add_column("Message")

    failed = 0
    for r in results:
        if r["status"] != "healthy":
            failed += 1
        table.add_row(
            str(r["source_key"]),
            str(r.get("company") or ""),
            str(r["status"]),
            str(r.get("http_status") or ""),
            str(r.get("jobs_found", 0)),
            str(r.get("message") or ""),
        )
    console.print(table)

    summary_table = Table(title="Summary by Provider")
    summary_table.add_column("Provider")
    summary_table.add_column("Total")
    summary_table.add_column("Healthy")
    summary_table.add_column("Failed")
    summary_table.add_column("Jobs Found")
    for prov, counts in sorted(provider_summary.items()):
        summary_table.add_row(
            prov,
            str(counts["total"]),
            str(counts["healthy"]),
            str(counts["failed"]),
            str(counts["jobs_found"]),
        )
    console.print(summary_table)

    if disabled:
        console.print(f"[yellow]Disabled sources ({len(disabled)}):[/yellow]")
        for d in disabled:
            console.print(f"  - {d['name']} ({d['ats_provider']}:{d['board_identifier']}): {d['reason']}")

    if failed > 0:
        console.print(f"[yellow]{failed} source(s) failed validation.[/yellow]")
        raise typer.Exit(code=1)


@app.command()
def dashboard(
    host: str | None = typer.Option(None, help="Override localhost bind address."),
    port: int | None = typer.Option(None, help="Override dashboard port (default 8765)."),
    https_port: int | None = typer.Option(None, help="Override Dossier HTTPS port (default 8443)."),
    no_https: bool = typer.Option(False, "--no-https", help="Disable the LAN/Docker HTTPS Dossier feed listener."),
) -> None:
    """Launch the local FastAPI dashboard and authenticated Dossier HTTPS feed."""
    cfg = load_settings()
    h = host or cfg.app.dashboard_host
    p = port or cfg.app.dashboard_port
    hp = https_port or cfg.dossier.feed_https_port
    console.print(f"[green]Dashboard listening on[/green] http://{h}:{p}")
    if not no_https:
        console.print(
            f"[green]Dossier HTTPS feed listening on[/green] "
            f"https://{cfg.dossier.feed_bind_host}:{hp}/dossier/feed.xml "
            f"(target: https://{cfg.dossier.dossier_target_host}:{hp}/dossier/feed.xml)"
        )
    run_dashboard_server(
        host=h,
        port=p,
        enable_https_feed=not no_https,
        https_port=hp,
    )


@app.command("export")
def export_cmd(
    fmt: str = typer.Option(..., "--format", "-f", help="Export format: csv, json, rss, atom"),
    output: Path | None = typer.Option(None, "--output", "-o", help="Optional output file path."),
    category: str | None = typer.Option(None, help="Filter by profile category (sde, aiml, datascience)."),
    india_only: bool = typer.Option(False, "--india-only", help="Export only India-eligible postings."),
    min_score: float | None = typer.Option(None, help="Minimum relevance score."),
    limit: int = typer.Option(500, help="Maximum jobs to export."),
) -> None:
    """Export normalized job postings as CSV, JSON, RSS 2.0, or Atom."""
    fmt_l = fmt.strip().lower()
    if fmt_l not in {"csv", "json", "rss", "atom"}:
        console.print(f"[red]Unsupported format: {fmt}[/red]. Choose csv, json, rss, or atom.")
        raise typer.Exit(code=2)

    db_path = init_db()
    conn = open_connection(db_path)
    try:
        jobs = JobRepository(conn).query_jobs(
            category=category,
            india_only=india_only,
            min_score=min_score,
            limit=limit,
        )
    finally:
        conn.close()

    if fmt_l == "csv":
        content = export_csv(jobs)
        default_name = "jobs.csv"
    elif fmt_l == "json":
        content = export_json(jobs)
        default_name = "jobs.json"
    elif fmt_l == "rss":
        content = export_rss(jobs)
        default_name = "feed.xml"
    else:
        content = export_atom(jobs)
        default_name = "atom.xml"

    target = output or (get_exports_dir() / default_name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    console.print(f"[green]Exported {len(jobs)} job(s)[/green] to {target}")


@dossier_app.command("status")
def dossier_status() -> None:
    """Show Dossier integration configuration, TLS certificates, and feed stats."""
    cfg = load_settings().dossier
    token = ensure_dossier_token()
    cert = get_cert_status()
    if not cert.exists:
        cert = ensure_local_certificates(extra_hosts=[cfg.dossier_target_host])
    config_file = get_exports_dir() / "dossier-job-radar.json"

    db_path = init_db()
    conn = open_connection(db_path)
    try:
        stats = JobRepository(conn).get_dossier_stats()
    finally:
        conn.close()

    from job_radar.config import get_secrets_dir

    token = ensure_dossier_token()
    token_file = get_secrets_dir() / "dossier_feed_token.txt"
    token_acl_ok, token_acl_msg = (
        verify_acl_restricted(token_file) if token_file.exists() else (True, "env override")
    )

    console.print("[bold]Dossier Integration Status[/bold]")
    console.print(f"  Feed URL (Dossier) : https://{cfg.dossier_target_host}:{cfg.feed_https_port}/dossier/feed.xml")
    console.print(f"  Portal Config JSON : {config_file} (exists={config_file.exists()})")
    console.print(f"  CA Certificate     : {cert.ca_cert_path}")
    console.print(f"  Server Cert Valid  : {cert.is_valid_now} (SANs: {', '.join(cert.san_dns)})")
    console.print(f"  Key ACL Restricted : {cert.keys_acl_ok} ({cert.keys_acl_message})")
    console.print(f"  Bearer Token       : configured (len={len(token)}, ****{token[-4:]}) | ACL={token_acl_ok} ({token_acl_msg})")
    console.print(f"  Jobs Served        : {stats['total_jobs_served']} ({stats['total_requests']} requests)")


@dossier_app.command("config")
def dossier_config(
    output: Path | None = typer.Option(None, "--output", "-o", help="Output path for portal JSON."),
    rotate_token: bool = typer.Option(False, "--rotate-token", help="Rotate bearer token."),
) -> None:
    """Generate exports/dossier-job-radar.json, harden key/token ACLs, and ensure TLS certs."""
    from job_radar.config import get_certs_dir, get_secrets_dir
    from job_radar.security.windows_acl import restrict_to_current_user

    cfg = load_settings().dossier
    secrets_dir = get_secrets_dir()
    restrict_to_current_user(secrets_dir)
    token_file = secrets_dir / "dossier_feed_token.txt"
    if token_file.exists():
        restrict_to_current_user(token_file)

    certs_dir = get_certs_dir()
    for key_name in ("job-radar-ca.key", "job-radar-server.key"):
        kp = certs_dir / key_name
        if kp.exists():
            restrict_to_current_user(kp)

    if rotate_token:
        rotate_dossier_token()
    else:
        ensure_dossier_token()
    cert = ensure_local_certificates(extra_hosts=[cfg.dossier_target_host])
    out_path = write_dossier_portal_config(output_path=output, dossier_cfg=cfg)
    console.print(f"[green]Generated Dossier portal config[/green]: {out_path}")
    console.print(f"CA certificate ready at: {cert.ca_cert_path}")
    console.print(f"Private key ACL status: {cert.keys_acl_ok} ({cert.keys_acl_message})")


@dossier_app.command("test")
def dossier_test(
    url: str | None = typer.Option(None, "--url", help="Override feed base URL (e.g. https://127.0.0.1:8443)."),
    keywords: str = typer.Option("", help="Optional test keywords."),
) -> None:
    """Test the authenticated Dossier feed endpoint (TLS, bearer auth, RSS 2.0, GUID uniqueness)."""
    res = test_dossier_connection(feed_base_url=url, keywords=keywords)
    console.print(json.dumps(res.__dict__, indent=2))
    if not res.ok:
        raise typer.Exit(code=1)


def _run_powershell_script(script_name: str) -> int:
    if sys.platform != "win32":
        console.print("[red]Windows Task Scheduler scripts are supported on Windows 11 only.[/red]")
        return 1
    script_path = get_project_root() / "scripts" / script_name
    if not script_path.exists():
        console.print(f"[red]Script not found:[/red] {script_path}")
        return 1
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script_path)],
        check=False,
    )
    return proc.returncode


@app.command("install-startup")
def install_startup() -> None:
    """Register the Windows Task Scheduler task for startup-triggered daily scans."""
    code = _run_powershell_script("install_startup.ps1")
    if code != 0:
        raise typer.Exit(code=code)


@app.command("uninstall-startup")
def uninstall_startup() -> None:
    """Unregister the Windows Task Scheduler task for Job Radar."""
    code = _run_powershell_script("uninstall_startup.ps1")
    if code != 0:
        raise typer.Exit(code=code)


if __name__ == "__main__":
    app()
