"""
Structured JSON logger with:
- Automatic trace/span ID injection (correlates logs ↔ traces in Grafana)
- Fluentd forwarding
- OpenTelemetry log bridge
"""

import json
import logging
import socket
import sys
from datetime import datetime, timezone
from typing import Any, Dict, Optional

try:
    from opentelemetry import trace

    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False

try:
    import fluent.handler

    _HAS_FLUENT = True
except ImportError:
    _HAS_FLUENT = False


class VantageFormatter(logging.Formatter):
    """JSON formatter that injects trace context into every log record."""

    def __init__(self, service_name: str, environment: str, version: str):
        super().__init__()
        self.service_name = service_name
        self.environment = environment
        self.version = version
        self.hostname = socket.gethostname()

    def format(self, record: logging.LogRecord) -> str:
        # Base structured log
        log: Dict[str, Any] = {
            "@timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
            "service": self.service_name,
            "environment": self.environment,
            "version": self.version,
            "host": self.hostname,
            "file": f"{record.pathname}:{record.lineno}",
        }

        # Inject OTel trace/span IDs for log-trace correlation
        if _HAS_OTEL:
            ctx = trace.get_current_span().get_span_context()
            if ctx.is_valid:
                log["trace_id"] = format(ctx.trace_id, "032x")
                log["span_id"] = format(ctx.span_id, "016x")

        # Merge extra fields from logger.info("msg", extra={"key": "val"})
        for key, val in record.__dict__.items():
            if key not in (
                "args",
                "created",
                "exc_info",
                "exc_text",
                "filename",
                "funcName",
                "levelname",
                "levelno",
                "lineno",
                "message",
                "module",
                "msecs",
                "msg",
                "name",
                "pathname",
                "process",
                "processName",
                "relativeCreated",
                "stack_info",
                "thread",
                "threadName",
            ):
                log[key] = val

        # Attach exception info
        if record.exc_info:
            log["exception"] = self.formatException(record.exc_info)

        return json.dumps(log, default=str)


def _build_logger(
    name: str,
    service_name: str,
    environment: str,
    version: str,
    level: str,
    log_format: str,
    fluentd_host: Optional[str] = None,
    fluentd_port: int = 24224,
) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.handlers.clear()
    logger.propagate = False

    formatter = VantageFormatter(service_name, environment, version)

    if log_format == "json":
        # Stdout handler — JSON structured logs
        stdout_handler = logging.StreamHandler(sys.stdout)
        stdout_handler.setFormatter(formatter)
        logger.addHandler(stdout_handler)
    else:
        # Plain text for local dev
        plain = logging.StreamHandler(sys.stdout)
        plain.setFormatter(
            logging.Formatter("[%(asctime)s] %(levelname)s %(name)s — %(message)s")
        )
        logger.addHandler(plain)

    # Fluentd handler — forwards to Fluentd TCP input
    if fluentd_host and _HAS_FLUENT:
        try:
            tag = f"vantage.{service_name}"
            fluent_handler = fluent.handler.FluentHandler(
                tag,
                host=fluentd_host,
                port=fluentd_port,
                nanosecond_precision=True,
            )
            fluent_handler.setFormatter(
                fluent.handler.FluentRecordFormatter(
                    {
                        "level": "%(levelname)s",
                        "message": "%(message)s",
                        "logger": "%(name)s",
                        "service": service_name,
                        "environment": environment,
                    }
                )
            )
            logger.addHandler(fluent_handler)
        except Exception:
            pass  # Fluentd not available — stdout only

    return logger


# Module-level cache
_loggers: Dict[str, logging.Logger] = {}
_config = None


def _init(cfg) -> None:
    global _config
    _config = cfg


def get_logger(name: str = "vantage") -> logging.Logger:
    """
    Get a structured logger.

    Usage::

        from vantage_py import get_logger
        logger = get_logger(__name__)
        logger.info("Order processed", extra={"order_id": "o_123", "amount": 99.99})
    """
    global _config
    if name not in _loggers:
        if _config:
            _loggers[name] = _build_logger(
                name=name,
                service_name=_config.service_name,
                environment=_config.environment,
                version=_config.version,
                level=_config.log_level,
                log_format=_config.log_format,
                fluentd_host=_config.fluentd_host,
                fluentd_port=_config.fluentd_port,
            )
        else:
            # Fallback before Vantage.init()
            _loggers[name] = logging.getLogger(name)
    return _loggers[name]
