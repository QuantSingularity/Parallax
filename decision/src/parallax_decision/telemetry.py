"""Vantage instrumentation, when it is installed and configured."""

import os
from typing import Optional


def instrument(app) -> None:
    if not os.getenv("VANTAGE_SERVICE_NAME"):
        return
    from vantage_py import Vantage

    Vantage().instrument(app)


def current_trace_id() -> Optional[str]:
    try:
        from opentelemetry import trace
    except ImportError:
        return None
    context = trace.get_current_span().get_span_context()
    return format(context.trace_id, "032x") if context.is_valid else None
