"""
Vantage Python Middleware
=========================
Auto-instruments any Python service (FastAPI, Flask, Django, plain ASGI/WSGI)
with traces, structured logs, and Prometheus metrics using a single import
and three lines of config.

Usage (FastAPI)
---------------
    from vantage_py import Vantage

    vantage = Vantage(
        service_name="payment-service",
        environment="production",
        otel_endpoint="http://otel-collector:4317",
    )
    vantage.instrument(app)  # app is your FastAPI/Flask/Starlette instance

Usage (plain Python)
--------------------
    from vantage_py import Vantage

    vantage = Vantage.from_env()   # reads VANTAGE_* env vars
    logger  = vantage.get_logger("my-module")
    tracer  = vantage.get_tracer()

    with tracer.start_as_current_span("my-operation") as span:
        span.set_attribute("user.id", user_id)
        logger.info("Processing request", extra={"user_id": user_id})

    vantage.track_business_event("payment_processed", labels={"currency": "USD"})
"""

from .config import VantageConfig
from .core import Vantage
from .db_tracer import atrace_db, trace_db, trace_query
from .logger import get_logger
from .metrics import track_business_event

__all__ = [
    "Vantage",
    "VantageConfig",
    "get_logger",
    "track_business_event",
    "trace_db",
    "atrace_db",
    "trace_query",
]
__version__ = "0.1.0"
