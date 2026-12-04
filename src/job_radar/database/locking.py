"""Cross-platform (Windows msvcrt + POSIX fcntl fallback) exclusive process lock."""

from __future__ import annotations

import contextlib
import datetime as dt
import os
import sys
from pathlib import Path

from job_radar.config import get_locks_dir


class LockBusyError(RuntimeError):
    """Raised when another Job Radar scan process holds the exclusive execution lock."""


class ProcessLock:
    """Exclusive non-blocking OS file lock for scan serialization."""

    def __init__(self, lock_path: Path | None = None) -> None:
        self.lock_path = lock_path or (get_locks_dir() / "scan.lock")
        self._fd: int | None = None

    def acquire(self) -> None:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise LockBusyError(
                        f"Another Job Radar scan is already running (lock: {self.lock_path})."
                    ) from exc
            else:
                import fcntl

                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as exc:
                    raise LockBusyError(
                        f"Another Job Radar scan is already running (lock: {self.lock_path})."
                    ) from exc

            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            payload = f"pid={os.getpid()} acquired_at={dt.datetime.now(dt.UTC).isoformat()}\n"
            os.write(fd, payload.encode("utf-8"))
            self._fd = fd
        except Exception:
            os.close(fd)
            raise

    def release(self) -> None:
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if sys.platform == "win32":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                with contextlib.suppress(OSError):
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def __enter__(self) -> ProcessLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()
