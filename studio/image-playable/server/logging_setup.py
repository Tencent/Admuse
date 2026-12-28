"""Unified logging setup (stdout + optional rotating file handler).

Skips creating logs/server.log during pytest runs or when ADCREATIVEBUDDY_LOG_FILE=0
so importing server modules has no filesystem side effects in tests.
"""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

from server.config import LOGS_DIR


def _file_logging_enabled() -> bool:
    if os.environ.get("PYTEST_CURRENT_TEST") or "pytest" in sys.modules:
        return False
    flag = (os.environ.get("ADCREATIVEBUDDY_LOG_FILE") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off", "none")


def setup_logging(level: str = "INFO") -> None:
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-5s [%(name)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()

    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    handlers: list[logging.Handler] = [stream]

    if _file_logging_enabled():
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        log_path = LOGS_DIR / "server.log"
        rotating = RotatingFileHandler(
            log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        rotating.setFormatter(fmt)
        handlers.append(rotating)

    for h in handlers:
        root.addHandler(h)

    for noisy in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logging.getLogger(noisy).handlers = list(handlers)
