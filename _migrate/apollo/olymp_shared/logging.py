"""Structured logging setup shared by all apps."""

import logging

import structlog

QUIET_LOGGERS = ("httpx", "httpx2", "httpcore", "urllib3")


def configure_logging(level: str = "INFO", json: bool = True) -> None:
    """Configure structlog (and stdlib logging) once at app start."""
    log_level = logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
    logging.basicConfig(level=log_level, format="%(message)s")
    # HTTP client libraries log full request URLs at INFO/DEBUG. Some APIs put secrets
    # into the URL (Telegram: /bot<token>/...), so these loggers stay at WARNING always.
    for name in QUIET_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)

    renderer = structlog.processors.JSONRenderer() if json else structlog.dev.ConsoleRenderer()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(log_level),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
