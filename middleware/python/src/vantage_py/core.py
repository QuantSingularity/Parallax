"""
Vantage core - wires together OTel tracing, structured logging, and Prometheus metrics.
Single import, three lines of config.
"""

import logging
import time
from typing import Any, Callable, Optional

from .config import VantageConfig
from .logger import _init as _init_logger
from .logger import get_logger
from .metrics import HTTP_REQUEST_DURATION, HTTP_REQUESTS_IN_FLIGHT, HTTP_REQUESTS_TOTAL

try:
    # OpenTelemetry
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (
        OTLPSpanExporter as GrpcExporter,
    )
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter as HttpExporter,
    )
    from opentelemetry.instrumentation.logging import LoggingInstrumentor
    from opentelemetry.sdk.resources import SERVICE_NAME, SERVICE_VERSION, Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    _HAS_OTEL = True
except ImportError:
    _HAS_OTEL = False

try:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    _HAS_FASTAPI = True
except ImportError:
    _HAS_FASTAPI = False

try:
    from opentelemetry.instrumentation.flask import FlaskInstrumentor

    _HAS_FLASK = True
except ImportError:
    _HAS_FLASK = False

try:
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    _HAS_SQLALCHEMY = True
except ImportError:
    _HAS_SQLALCHEMY = False

try:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    _HAS_HTTPX = True
except ImportError:
    _HAS_HTTPX = False

try:
    from prometheus_client import start_http_server

    _HAS_PROMETHEUS = True
except ImportError:
    _HAS_PROMETHEUS = False


def _resolve_route_template(request: Any) -> str:
    """Return the matched route's path template (e.g. "/items/{item_id}").

    BaseHTTPMiddleware runs in its own task, so the route the inner app matched
    is not written back to ``request.scope``. We instead re-match the request
    against the app's routers to recover the template, falling back to the raw
    path if no route matches (e.g. 404s). Using the template - not the raw path -
    keeps Prometheus label cardinality bounded.
    """
    try:
        from starlette.routing import Match

        app = request.scope.get("app")
        routes = getattr(app, "routes", None) or []
        for route in routes:
            try:
                match, _ = route.matches(request.scope)
            except Exception:
                continue
            if match == Match.FULL:
                return getattr(route, "path", None) or request.url.path
    except Exception:
        pass
    return request.url.path


class Vantage:
    """
    Vantage auto-instrumentation for Python services.

    Three-line integration:
        vantage = Vantage(service_name="my-service", environment="production",
                          otel_endpoint="http://otel:4317")
        vantage.instrument(app)   # FastAPI / Flask / Starlette

    Or from environment variables:
        vantage = Vantage.from_env()
        vantage.instrument(app)
    """

    def __init__(
        self,
        service_name: str,
        environment: str = "development",
        otel_endpoint: str = "http://localhost:4317",
        version: str = "0.1.0",
        sample_rate: float = 1.0,
        fluentd_host: Optional[str] = None,
        fluentd_port: int = 24224,
        log_level: str = "INFO",
        log_format: str = "json",
        metrics_port: Optional[int] = None,
    ):
        self.config = VantageConfig(
            service_name=service_name,
            environment=environment,
            version=version,
            otel_endpoint=otel_endpoint,
            fluentd_host=fluentd_host or "",
            fluentd_port=fluentd_port,
            sample_rate=sample_rate,
            log_level=log_level,
            log_format=log_format,
            metrics_port=metrics_port or 0,
        )
        self._tracer_provider: Optional[Any] = None
        self._setup()

    @classmethod
    def from_env(cls) -> "Vantage":
        """Create Vantage from VANTAGE_* environment variables."""
        cfg = VantageConfig.from_env()
        return cls(
            service_name=cfg.service_name,
            environment=cfg.environment,
            version=cfg.version,
            otel_endpoint=cfg.otel_endpoint,
            fluentd_host=cfg.fluentd_host,
            fluentd_port=cfg.fluentd_port,
            sample_rate=cfg.sample_rate,
            log_level=cfg.log_level,
            log_format=cfg.log_format,
            metrics_port=cfg.metrics_port,
        )

    def _setup(self) -> None:
        cfg = self.config

        # 1 ── Initialise structured logger
        _init_logger(cfg)
        self._logger = get_logger("vantage")

        # 2 ── Setup OpenTelemetry tracing
        if _HAS_OTEL:
            self._setup_tracing()
        else:
            self._logger.warning(
                "opentelemetry packages not installed - tracing disabled. "
                "Run: pip install vantage-py[tracing]"
            )

        # 3 ── Start Prometheus metrics server (if metrics_port set)
        if _HAS_PROMETHEUS and cfg.metrics_port:
            try:
                start_http_server(cfg.metrics_port)
                self._logger.info(
                    f"Prometheus metrics server started on :{cfg.metrics_port}"
                )
            except OSError:
                pass  # Port already in use (e.g., FastAPI /metrics route handles it)

        self._logger.info(
            "Vantage initialised",
            extra={
                "service": cfg.service_name,
                "environment": cfg.environment,
                "version": cfg.version,
                "tracing": _HAS_OTEL,
                "otel_endpoint": cfg.otel_endpoint,
            },
        )

    def _setup_tracing(self) -> None:
        cfg = self.config
        resource = Resource.create(
            {
                SERVICE_NAME: cfg.service_name,
                SERVICE_VERSION: cfg.version,
                "deployment.environment": cfg.environment,
            }
        )

        sampler = ParentBased(TraceIdRatioBased(cfg.sample_rate))
        provider = TracerProvider(resource=resource, sampler=sampler)

        # Exporter - gRPC or HTTP
        endpoint = cfg.otel_endpoint.replace("http://", "").replace("https://", "")
        try:
            if cfg.use_grpc:
                exporter = GrpcExporter(endpoint=endpoint, insecure=True)
            else:
                exporter = HttpExporter(endpoint=cfg.otel_http)
            provider.add_span_processor(BatchSpanProcessor(exporter))
        except Exception as e:
            self._logger.warning(
                f"Could not connect to OTel collector: {e} - spans will not be exported"
            )

        trace.set_tracer_provider(provider)
        self._tracer_provider = provider

        # Inject trace IDs into log records
        if _HAS_OTEL:
            LoggingInstrumentor().instrument(set_logging_format=False)

    def instrument(self, app: Any, db_engine: Any = None) -> Any:
        """
        Auto-instrument a web framework application.

        Supports: FastAPI, Flask, Starlette.
        Also instruments: SQLAlchemy (if db_engine provided), httpx.

        Parameters
        ----------
        app       : FastAPI / Flask / Starlette application instance
        db_engine : Optional SQLAlchemy engine for query tracing

        Returns
        -------
        The same app instance (for chaining).
        """
        cfg = self.config

        # ── Framework instrumentation ──────────────────────────────────────────
        app_type = type(app).__name__

        if _HAS_FASTAPI and app_type in ("FastAPI", "Starlette"):
            FastAPIInstrumentor.instrument_app(app)
            self._add_fastapi_middleware(app)
            self._logger.info(f"FastAPI/Starlette instrumented: {cfg.service_name}")

        elif _HAS_FLASK and app_type == "Flask":
            FlaskInstrumentor().instrument_app(app)
            self._add_flask_hooks(app)
            self._logger.info(f"Flask instrumented: {cfg.service_name}")

        # ── SQLAlchemy instrumentation ─────────────────────────────────────────
        if db_engine is not None and _HAS_SQLALCHEMY:
            SQLAlchemyInstrumentor().instrument(engine=db_engine)
            self._logger.info("SQLAlchemy instrumented")

        # ── httpx instrumentation ──────────────────────────────────────────────
        if _HAS_HTTPX:
            HTTPXClientInstrumentor().instrument()

        return app

    def _add_fastapi_middleware(self, app: Any) -> None:
        """Add Prometheus + request logging ASGI middleware."""
        from starlette.middleware.base import BaseHTTPMiddleware
        from starlette.requests import Request
        from starlette.responses import Response

        service = self.config.service_name
        logger = self._logger

        class VantageMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next: Callable) -> Response:
                # Use the route TEMPLATE (e.g. "/items/{item_id}") rather than the
                # raw path (e.g. "/items/abc") as the metric label. Raw paths cause
                # unbounded label cardinality - one Prometheus time series per URL.
                route = _resolve_route_template(request)
                method = request.method

                HTTP_REQUESTS_IN_FLIGHT.labels(service=service).inc()
                start = time.perf_counter()

                try:
                    response = await call_next(request)
                    status = str(response.status_code)
                except Exception:
                    HTTP_REQUESTS_IN_FLIGHT.labels(service=service).dec()
                    HTTP_REQUESTS_TOTAL.labels(
                        method=method, route=route, status="500", service=service
                    ).inc()
                    raise

                elapsed = time.perf_counter() - start
                HTTP_REQUESTS_IN_FLIGHT.labels(service=service).dec()
                HTTP_REQUESTS_TOTAL.labels(
                    method=method, route=route, status=status, service=service
                ).inc()
                HTTP_REQUEST_DURATION.labels(
                    method=method, route=route, service=service
                ).observe(elapsed)

                logger.info(
                    f"{method} {route} → {status}",
                    extra={
                        "http.method": method,
                        "http.route": route,
                        "http.status_code": response.status_code,
                        "http.duration_ms": round(elapsed * 1000, 2),
                    },
                )
                return response

        app.add_middleware(VantageMiddleware)

        # Expose /metrics endpoint
        if _HAS_PROMETHEUS:
            from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
            from starlette.responses import Response as StarletteResponse

            async def metrics_endpoint(request: Request):
                return StarletteResponse(
                    generate_latest(), media_type=CONTENT_TYPE_LATEST
                )

            app.add_route("/metrics", metrics_endpoint)

    def _add_flask_hooks(self, app: Any) -> None:
        """Add before/after request hooks to Flask for Prometheus metrics."""
        import flask

        service = self.config.service_name
        logger = self._logger

        @app.before_request
        def before():
            flask.g.vantage_start = time.perf_counter()
            HTTP_REQUESTS_IN_FLIGHT.labels(service=service).inc()

        @app.after_request
        def after(response):
            elapsed = time.perf_counter() - getattr(
                flask.g, "vantage_start", time.perf_counter()
            )
            # Prefer the route rule template (e.g. "/items/<item_id>") over the
            # raw path to keep Prometheus label cardinality bounded.
            route = (
                flask.request.url_rule.rule
                if flask.request.url_rule is not None
                else flask.request.path
            )
            method = flask.request.method
            status = str(response.status_code)

            HTTP_REQUESTS_IN_FLIGHT.labels(service=service).dec()
            HTTP_REQUESTS_TOTAL.labels(
                method=method, route=route, status=status, service=service
            ).inc()
            HTTP_REQUEST_DURATION.labels(
                method=method, route=route, service=service
            ).observe(elapsed)

            logger.info(
                f"{method} {route} → {status}",
                extra={"http.duration_ms": round(elapsed * 1000, 2)},
            )
            return response

    def get_tracer(self, name: Optional[str] = None) -> Any:
        """Get an OTel tracer for manual span creation."""
        if _HAS_OTEL:
            return trace.get_tracer(name or self.config.service_name)
        return _NoopTracer()

    def get_logger(self, name: str = "vantage") -> logging.Logger:
        """Get a structured logger."""
        return get_logger(name)

    def track_business_event(
        self,
        event_type: str,
        status: str = "success",
        value: Optional[float] = None,
        metric_name: str = "value",
    ) -> None:
        """Track a custom business event in Prometheus."""
        from .metrics import track_business_event as _track

        _track(event_type, self.config.service_name, status, value, metric_name)

    def shutdown(self) -> None:
        """Flush all pending spans and logs."""
        if self._tracer_provider and _HAS_OTEL:
            self._tracer_provider.shutdown()
        self._logger.info("Vantage shutdown complete")


class _NoopTracer:
    """No-op tracer used when OTel is not installed."""

    def start_as_current_span(self, name, *args, **kwargs):
        from contextlib import contextmanager

        @contextmanager
        def _noop():
            yield _NoopSpan()

        return _noop()

    def start_span(self, name, *args, **kwargs):
        return _NoopSpan()


class _NoopSpan:
    def set_attribute(self, *a, **kw):
        pass

    def add_event(self, *a, **kw):
        pass

    def record_exception(self, *a, **kw):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass
