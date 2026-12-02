"""Settings and logging.

Every value comes from the environment, so the same code runs locally and in
the scheduled job with nothing to edit.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import structlog


@dataclass(frozen=True)
class Settings:
    """Where the features are read from and where the scores are written."""

    feature_db: Path
    database_url: str | None
    log_format: str

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            feature_db=Path(
                os.environ.get("MODELS_FEATURE_DB", "analytics/data/dephealth.duckdb")
            ),
            # absent while fitting, required only to write the scores
            database_url=os.environ.get("MODELS_DATABASE_URL"),
            log_format=os.environ.get("MODELS_LOG_FORMAT", "json"),
        )


class _StderrLogger:
    """Writes one event per line to standard error.

    Standard output carries the measurements a caller parses, so nothing but
    data may go there. The stream is read at the moment of writing rather than
    bound once, because a test harness replaces it between tests.
    """

    def msg(self, event: str) -> None:
        print(event, file=sys.stderr)

    log = debug = info = warning = warn = error = critical = exception = fatal = msg


def configure_logging(log_format: str = "json", level: int = logging.INFO) -> None:
    """One event per line, JSON where a collector reads it."""

    renderer: structlog.typing.Processor = (
        structlog.processors.JSONRenderer()
        if log_format == "json"
        else structlog.dev.ConsoleRenderer()
    )
    structlog.configure(
        logger_factory=lambda *_: _StderrLogger(),
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        cache_logger_on_first_use=True,
    )
