"""Structured logging setup that never logs secrets and supports headless pythonw.exe."""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from job_radar.config import get_logs_dir

_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/-]+=*", re.IGNORECASE)


class RedactingFilter(logging.Filter):
    """Redact bearer tokens if accidentally interpolated into log messages."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = _TOKEN_RE.sub(r"\1[REDACTED]", record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    _TOKEN_RE.sub(r"\1[REDACTED]", a) if isinstance(a, str) else a
                    for a in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: _TOKEN_RE.sub(r"\1[REDACTED]", v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def redirect_headless_stdio(log_filename: str = "startup.log") -> Path:
    """Ensure stdout/stderr are backed by a persistent log file when running under pythonw.exe."""
    log_path = get_logs_dir() / log_filename
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:
        fh = open(log_path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        if sys.stdout is None:
            sys.stdout = fh
        if sys.stderr is None:
            sys.stderr = fh
    return log_path


def configure_logging(
    level: int = logging.INFO,
    *,
    log_to_file: bool = True,
    log_filename: str = "job_radar.log",
) -> logging.Logger:
    logger = logging.getLogger("job_radar")
    if logger.handlers:
        logger.setLevel(level)
        return logger

    logger.setLevel(level)
    formatter = logging.Formatter(
        fmt="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )
    redactor = RedactingFilter()

    if sys.stderr is not None:
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(redactor)
        logger.addHandler(stream_handler)

    if log_to_file:
        log_file = get_logs_dir() / log_filename
        file_handler = RotatingFileHandler(
            log_file, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(redactor)
        logger.addHandler(file_handler)

    return logger
