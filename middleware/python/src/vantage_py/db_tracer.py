"""
Vantage DB Tracer
=================
Context-manager and decorator for manually tracing DB operations
when not using SQLAlchemy auto-instrumentation.

Works with: asyncpg, psycopg2, motor, pymongo, redis, etc.

Usage
-----
    from vantage_py.db_tracer import trace_db

    # As a context manager
    with trace_db("SELECT", table="users") as span:
        result = db.execute("SELECT * FROM users WHERE id = $1", user_id)

    # As an async context manager
    async with trace_db("INSERT", table="orders") as span:
        await db.execute("INSERT INTO orders ...", ...)

    # As a decorator
    @trace_db("QUERY", table="products")
    async def fetch_products(db, category):
        return await db.fetch("SELECT * FROM products WHERE category=$1", category)
"""

import functools
import time
from contextlib import asynccontextmanager, contextmanager
from typing import Optional

from .metrics import DB_ERRORS_TOTAL, DB_QUERY_DURATION

try:
    from opentelemetry import trace
    from opentelemetry.trace import StatusCode

    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False

_SERVICE_NAME = "unknown"


def _set_service(name: str) -> None:
    global _SERVICE_NAME
    _SERVICE_NAME = name


class _DBSpan:
    """Thin wrapper that updates both OTel span and Prometheus metrics."""

    def __init__(self, operation: str, table: str, service: str, otel_span=None):
        self.operation = operation
        self.table = table
        self.service = service
        self._otel = otel_span
        self._start = time.perf_counter()
        self._error = False

    def set_attribute(self, key: str, value) -> "DBSpan":
        if self._otel and _HAS_OTEL:
            self._otel.set_attribute(key, value)
        return self

    def record_exception(self, exc: Exception) -> "DBSpan":
        self._error = True
        if self._otel and _HAS_OTEL:
            self._otel.record_exception(exc)
            self._otel.set_status(StatusCode.ERROR, str(exc))
        return self

    def _finish(self):
        elapsed = time.perf_counter() - self._start
        DB_QUERY_DURATION.labels(
            operation=self.operation,
            table=self.table,
            service=self.service,
        ).observe(elapsed)
        if self._error:
            DB_ERRORS_TOTAL.labels(
                operation=self.operation,
                service=self.service,
            ).inc()
        if self._otel and _HAS_OTEL:
            self._otel.end()


@contextmanager
def trace_db(
    operation: str,
    table: str = "unknown",
    service: Optional[str] = None,
    db_system: str = "postgresql",
):
    """
    Synchronous context manager for DB operation tracing.

    Parameters
    ----------
    operation : str
        SQL operation type: SELECT, INSERT, UPDATE, DELETE, etc.
    table : str
        Primary table being operated on.
    service : str, optional
        Service name for Prometheus labels. Defaults to global service name.
    db_system : str
        Database system identifier (postgresql, mysql, redis, mongodb).
    """
    svc = service or _SERVICE_NAME
    otel_span = None

    if _HAS_OTEL:
        tracer = trace.get_tracer("vantage.db")
        ctx = tracer.start_span(
            f"db.{operation.lower()}",
            attributes={
                "db.system": db_system,
                "db.operation": operation,
                "db.table": table,
            },
        )
        otel_span = ctx

    db_span = _DBSpan(operation, table, svc, otel_span)
    try:
        yield db_span
    except Exception as exc:
        db_span.record_exception(exc)
        raise
    finally:
        db_span._finish()


@asynccontextmanager
async def atrace_db(
    operation: str,
    table: str = "unknown",
    service: Optional[str] = None,
    db_system: str = "postgresql",
):
    """Async context manager for DB operation tracing."""
    svc = service or _SERVICE_NAME
    otel_span = None

    if _HAS_OTEL:
        tracer = trace.get_tracer("vantage.db")
        otel_span = tracer.start_span(
            f"db.{operation.lower()}",
            attributes={
                "db.system": db_system,
                "db.operation": operation,
                "db.table": table,
            },
        )

    db_span = _DBSpan(operation, table, svc, otel_span)
    try:
        yield db_span
    except Exception as exc:
        db_span.record_exception(exc)
        raise
    finally:
        db_span._finish()


def trace_query(
    operation: str = "QUERY", table: str = "unknown", db_system: str = "postgresql"
):
    """
    Decorator for tracing DB functions (sync and async).

    Usage::

        @trace_query("SELECT", table="users")
        async def get_user(db, user_id):
            return await db.fetchrow("SELECT * FROM users WHERE id=$1", user_id)
    """

    def decorator(fn):
        if _is_async(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                async with atrace_db(operation, table, db_system=db_system):
                    return await fn(*args, **kwargs)

            return async_wrapper
        else:

            @functools.wraps(fn)
            def sync_wrapper(*args, **kwargs):
                with trace_db(operation, table, db_system=db_system):
                    return fn(*args, **kwargs)

            return sync_wrapper

    return decorator


def _is_async(fn) -> bool:
    import asyncio

    return asyncio.iscoroutinefunction(fn)
