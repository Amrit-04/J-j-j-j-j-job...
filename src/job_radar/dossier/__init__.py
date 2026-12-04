"""Dossier integration package."""

from job_radar.dossier.client_test import DossierTestResult, test_dossier_connection
from job_radar.dossier.config_gen import build_dossier_portal_config, write_dossier_portal_config
from job_radar.dossier.router import build_dossier_router, create_dossier_feed_app

__all__ = [
    "DossierTestResult",
    "build_dossier_portal_config",
    "build_dossier_router",
    "create_dossier_feed_app",
    "test_dossier_connection",
    "write_dossier_portal_config",
]
